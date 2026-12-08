"""The operation step library (docs/02, "One step library, any engine"): one function per step of each template in
templates/, keyed by (template, step). The built-in engine (core/operations.py) calls them in the worker, in the job's
transaction; each returns a StepResult, or raises StepRefused for a step that cannot succeed by trying again. Any other
exception, and a 5xx, 409 or 412 problem, is retried as the template's retry block says.

Every step can run again: a worker that dies mid-step leaves its job to another worker, and the step starts from what its row
committed. A step that opens a request finds the one it opened before by its Idempotency-Key (StepContext.key), and a step that
waits reads the request ID from its own outputs. Steps change managed objects only through cmapi's request path (docs/02,
rule 1): the plan, the approval rules and the pull request, as for a person's request.
"""
from __future__ import annotations

import hashlib
import math
from typing import Any, Callable

from sqlalchemy import select

from cmapi.core.db.models import ChangeRequestRow, OperationStepRow
from cmapi.core.db.repo import AuditRepo, JobRepo, RequestRepo, SwitchRepo, fingerprint
from cmapi.core.errors import Problem
from cmapi.core.operations import WORKFLOWS_CLIENT, StepContext, StepRefused, StepResult
from cmapi.core.render.manifests import objects_of, own_quota

STEPS: dict[tuple[str, str], Callable[[StepContext], StepResult]] = {}
# Checks a template makes when a run is started, beyond its parameters' types: (ctx, parameters) -> None, or a Problem.
START_CHECKS: dict[str, Callable[[Any, dict[str, Any]], None]] = {}
RERENDER_REASON = "operation:tiers-rerender"
# A request's final states, as the step that waits on it ends (design.md, D7). synced is the request done. rejected, cancelled
# and timeout end on the approval path, a decision or its absence: the item is Skipped, and the report names the outcome.
# failed, superseded and reverted are the delivery's failures: the item is Failed. Every other state is open: wait.
REQUEST_SKIPPED = ("rejected", "cancelled", "timeout")
REQUEST_FAILED = ("failed", "superseded", "reverted")


def step(template: str, name: str) -> Callable[[Callable[[StepContext], StepResult]], Callable[[StepContext], StepResult]]:
    def deco(fn: Callable[[StepContext], StepResult]) -> Callable[[StepContext], StepResult]:
        STEPS[(template, name)] = fn
        return fn
    return deco


def wait_for_request(sc: StepContext, request_id: str) -> StepResult:
    """docs/02, rule 3: "a step that needs approval opens a cmapi request and polls it, and people approve in the PR"."""
    row = RequestRepo(sc.session).get(request_id)
    status = row.status
    if status == "synced":
        return StepResult.done(requestId=request_id, outcome=status)
    if status in REQUEST_SKIPPED:
        return StepResult.skipped(f"request {request_id} ended {status}", requestId=request_id, outcome=status)
    if status in REQUEST_FAILED:
        return StepResult.failed(f"request {request_id} ended {status}", requestId=request_id, outcome=status)
    return StepResult.wait(f"request {request_id} is {status}", requestId=request_id, outcome=status)


def _matches(labels: dict[str, str], selector: dict[str, Any] | None) -> bool:
    want = (selector or {}).get("matchLabels") or {}
    return all(labels.get(k) == v for k, v in want.items())


# --------------------------------------------------------------------------- tiers-rerender


def _check_rerender(ctx: Any, p: dict[str, Any]) -> None:
    for env in p["environments"]:
        ctx.cfg.tiers.resolve(env, p["tier"])            # TierError: 422 tier-unknown or tier-not-offered


START_CHECKS["tiers-rerender"] = _check_rerender


@step("tiers-rerender", "select-outdated")
def select_outdated(sc: StepContext) -> StepResult:
    """Each managed namespace on `tier`, in the environments and clusters asked for, whose rendered ResourceQuota carries a
    cmapi.net/tier-hash that is not the catalog's: what GET /api/v1/quotas shows as tierOutdated, read from the same watch
    cache. A cluster that cannot be read now is retried, never taken as having none (docs/02: nothing confirmed unread)."""
    ctx, p = sc.ctx, sc.parameters
    tier, envs = p["tier"], set(p["environments"])
    items, clusters, unread = [], [], []
    for cid in sorted(ctx.registry.clusters):
        st = ctx.registry.clusters[cid]
        policy = st.policy
        if policy is None or not policy.writes or policy.environment not in envs or not _matches(policy.labels,
                                                                                             p.get("clusterSelector")):
            continue
        cache = st.cache
        if st.status != "connected" or cache is None:
            unread.append(f"{cid} is {st.status}")
            continue
        if any(cache.state[kind].last_good is None for kind in ("Namespace", "ResourceQuota")):
            unread.append(f"{cid} has not listed its namespaces and quotas")
            continue
        clusters.append(cid)
        quotas: dict[str, list[dict[str, Any]]] = {}
        for q in cache.all("ResourceQuota"):
            quotas.setdefault(q["metadata"].get("namespace", ""), []).append(q)
        for ns in sorted(cache.all("Namespace"), key=lambda o: o["metadata"]["name"]):
            labels = ns["metadata"].get("labels") or {}
            name = ns["metadata"]["name"]
            if labels.get("cmapi.net/managed") != "true" or labels.get("cmapi.net/tier") != tier:
                continue
            rq = own_quota(quotas.get(name, []), name)
            if rq is None:
                continue                                 # nothing of the catalog is rendered there (an adopted quota, D9)
            rendered = (rq["metadata"].get("annotations") or {}).get("cmapi.net/tier-hash")
            if ctx.cfg.tiers.is_outdated(policy.environment, tier, rendered):
                items.append({"item": f"{cid}/{name}", "clusterId": cid, "namespace": name, "renderedHash": rendered})
    if unread:
        raise RuntimeError("cannot read every cluster asked for: " + "; ".join(unread))
    return StepResult.done(items=items, count=len(items), clusters=clusters,
                           catalogHash={env: ctx.cfg.tiers.resolve(env, tier).hash for env in sorted(envs)})


@step("tiers-rerender", "rerender-namespace")
def rerender_namespace(sc: StepContext) -> StepResult:
    """docs/02, "Changing a tier": "one ordinary update request per outdated namespace: the plan diff shows old and new values,
    increases go through the capacity check and reserve the delta, a decrease below current use is skipped and listed in the
    operation report, and the approval rules apply as for any quota change"."""
    ctx, s, item = sc.ctx, sc.session, sc.item
    cid, ns, tier = item["clusterId"], item["namespace"], sc.parameters["tier"]
    repo = RequestRepo(s)
    request_id = sc.previous.get("requestId")
    if request_id is None:
        mine = repo.by_idempotency(WORKFLOWS_CLIENT, sc.key)   # opened by a run of this step that did not record it
        request_id = mine.request_id if mine is not None else None
    if request_id is not None:
        return wait_for_request(sc, request_id)
    holder = repo.open_for(cid, ns)
    if holder is not None:
        # docs/07: "cmapi's per-object lock still answers 409 for a duplicate; the step treats 409 as wait and retry".
        return StepResult.wait(f"{holder.request_id} holds {ns}; waiting for it to end", holder=holder.request_id)
    files, _ = ctx.pipeline.read_folder(cid, ns)
    from cmapi.core.pipeline import folder_etag
    try:
        plan = ctx.pipeline.plan_namespace(sc.starter, cid, {"namespace": ns}, action="update",
                                           if_match=f'"{folder_etag(files)}"', reason=RERENDER_REASON,
                                           submitted_by=sc.actor)
    except Problem as exc:
        if exc.code == "no-change":
            return StepResult.skipped("Git already holds it rendered from the current catalog", outcome="current")
        raise
    if plan.spec is None or plan.spec.tier != tier:
        return StepResult.skipped(f"it is on tier {plan.spec.tier if plan.spec else None} now, not {tier}", outcome="moved")
    below = _below_use(ctx, plan, cid, ns)
    if below:
        return StepResult.skipped(f"the new quota is below what its pods request now: {', '.join(below)}",
                                  outcome="below-use", keys=below)
    row = ctx.pipeline.submit(sc.actor, plan, repo, JobRepo(s), idempotency_key=sc.key,
                              body_fingerprint=fingerprint({"operation": sc.key}),
                              justification=f"Operation {sc.operation.operation_id}: tiers-rerender of tier {tier}")
    return StepResult.wait(f"request {row.request_id} is {row.status}", requestId=row.request_id, outcome=row.status)


def _below_use(ctx: Any, plan: Any, cluster_id: str, ns: str) -> list[str]:
    """The sizable keys whose new hard value is below what the namespace's pods request now (the live quota's status.used)."""
    new = own_quota(objects_of(plan.files, "ResourceQuota"), ns)
    old = own_quota(objects_of(plan.prev, "ResourceQuota"), ns)
    live = own_quota([q for q in ctx.registry.cache(cluster_id).all("ResourceQuota")
                      if q["metadata"].get("namespace") == ns], ns)
    used = ((live or {}).get("status") or {}).get("used") or {}
    if new is None or not used:
        return []
    change = ctx.cfg.tiers.compare(plan.env, plan.spec.tier, ((old or {}).get("spec") or {}).get("hard") or {},
                                   plan.spec.tier, new["spec"]["hard"], used=used)
    return list(change.below_used)


# --------------------------------------------------------------------------- rebuild-verify


def _check_known_cluster(ctx: Any, p: dict[str, Any]) -> None:
    ctx.registry.get(p["cluster-id"])                    # 404 cluster-not-found


START_CHECKS["rebuild-verify"] = _check_known_cluster


@step("rebuild-verify", "list-folders")
def list_folders(sc: StepContext) -> StepResult:
    """Each namespace folder of the cluster on the default branch: clusters/<cluster>/namespaces/<ns>/."""
    cid = sc.parameters["cluster-id"]
    base = f"clusters/{cid}/namespaces/"
    from cmapi.core.git.base import GitUnavailable
    try:
        listed, sha = sc.ctx.git.list_folder(base)
    except GitUnavailable as exc:
        raise RuntimeError(f"git-unavailable: {exc}") from exc
    names = sorted({p[len(base):].split("/", 1)[0] for p in listed if p.startswith(base) and "/" in p[len(base):]})
    return StepResult.done(items=[{"item": n, "clusterId": cid, "namespace": n} for n in names], count=len(names), commit=sha)


@step("rebuild-verify", "verify-namespace")
def verify_namespace(sc: StepContext) -> StepResult:
    """The folder in Git against the live cluster, by the read that ends a request (#751): each label and annotation, each
    quota, LimitRange and grant. A difference is reported, never changed (read-only, docs/07)."""
    from cmapi.core.plan_read import read_plan
    from cmapi.jobs.watch_sync import _live, _rules

    ctx, item = sc.ctx, sc.item
    cid, ns = item["clusterId"], item["namespace"]
    files, sha = ctx.pipeline.read_folder(cid, ns)
    if not files:
        return StepResult.skipped("the folder holds no manifest", outcome="empty")
    # Every object read live from the API server through the cluster's reader, never from the watch cache, as the read that
    # ends a request does since #753 B4: a watch that missed an event would report a rebuilt cluster as matching.
    read = read_plan(_live(ctx.registry.cache(cid).client), ns, files, None, **_rules(ctx))
    differences = [d.view() for d in read.differences]
    return StepResult.done(outcome="match" if read.ok else "drift", compared=read.compared, commit=sha,
                           differences=differences[:50], differenceCount=len(differences))


# --------------------------------------------------------------------------- reconcile


@step("reconcile", "pause-auto-approval")
def pause_auto_approval(sc: StepContext) -> StepResult:
    """docs/01, "Database recovery": "After a restore the auto-approval kill switch starts paused". An admin resumes it
    (POST /api/v1/admin/auto-approval:resume) once the report is read."""
    from cmapi.core.observability import AUTO_PAUSED

    switches = SwitchRepo(sc.session)
    current = switches.value("auto-approval") or {}
    if current.get("paused"):
        return StepResult.skipped("auto-approval was paused already", reason=current.get("reason"))
    reason = f"operation {sc.operation.operation_id}: reconcile after a restore"
    switches.set("auto-approval", {"paused": True, "reason": reason}, sc.starter.username)
    AuditRepo(sc.session).record(sc.starter, "auto-approval.pause", "instance",
                                 {"reason": reason, "operationId": sc.operation.operation_id})
    AUTO_PAUSED.set(1)
    return StepResult.done(paused=True, reason=reason)


@step("reconcile", "find-unrecorded")
def find_unrecorded(sc: StepContext) -> StepResult:
    """Each bot branch and open pull request of every cluster (cmapi/<cluster>/...) whose request ID, its last segment as
    git_reconcile reads it, the database does not hold: the items that rebuild-requests takes one at a time."""
    from cmapi.core.git.base import GitUnavailable
    from cmapi.core.git.workspace import BRANCH_PREFIX

    ctx, s = sc.ctx, sc.session
    found = []
    for cid in sorted(ctx.registry.clusters):
        prefix = f"{BRANCH_PREFIX}{cid}/"
        try:
            prs = ctx.git.list_open(prefix)
            branches = ctx.git.list_branches(prefix)
        except GitUnavailable as exc:
            raise RuntimeError(f"git-unavailable: {exc}") from exc
        names = {p.branch for p in prs} | set(branches)
        ids = {b: b.rsplit("/", 1)[-1] for b in names}
        held = set(s.scalars(select(ChangeRequestRow.request_id).where(ChangeRequestRow.request_id.in_(set(ids.values())))))
        for branch in sorted(names):
            if ids[branch] not in held:
                pr = next((p for p in prs if p.branch == branch), None)
                # The item is part of the step row's key, 253 characters (operation_steps.item), and a ref name is as long
                # as its writer made it: a longer one is named by its hash, so the run still reports it (rebuild: layout).
                item = branch if len(branch) <= 253 else "branch:" + hashlib.sha256(branch.encode()).hexdigest()
                found.append({"item": item, "clusterId": cid, "branch": branch, "requestId": ids[branch],
                              "pr": pr.number if pr else None, "url": pr.url if pr else None})
    return StepResult.done(unrecorded=found, items=found, count=len(found))


@step("reconcile", "rebuild-requests")
def rebuild_requests(sc: StepContext) -> StepResult:
    """One unrecorded bot branch: its request back in pending_approval under its own ID, its approval asked for again, or the
    branch reported and not rebuilt (core/rebuild.py, #762). A branch that is not the bot's commit for the request, whose
    files do not hash to its plan hash, or that cannot be read fails the item, so the run fails and auto-approval stays
    paused until a person reads the report. A change merged already, or one whose folder moved on, is skipped and listed."""
    from cmapi.core.rebuild import NotRebuilt, outcome_of, rebuild

    item, s = sc.item, sc.session
    repo = RequestRepo(s)
    mine = repo.by_idempotency(WORKFLOWS_CLIENT, sc.key)          # rebuilt by an earlier run of this row
    if mine is not None:
        return StepResult.done(**outcome_of(mine))
    rid = item["requestId"]
    if s.get(ChangeRequestRow, rid) is not None:
        return StepResult.skipped(f"the database holds {rid} now", outcome="held", requestId=rid)
    try:
        row = rebuild(sc.ctx, s, starter=sc.starter, actor=sc.actor, cluster_id=item["clusterId"], branch=item["branch"],
                      request_id=rid, key=sc.key, operation_id=sc.operation.operation_id)
    except NotRebuilt as exc:
        report = StepResult.failed if exc.failed else StepResult.skipped
        return report(exc.reason, outcome=exc.outcome, requestId=rid, branch=item["branch"])
    return StepResult.done(**outcome_of(row))


# --------------------------------------------------------------------------- cluster-onboard


def _check_cluster_id(ctx: Any, p: dict[str, Any]) -> None:
    from cmapi.core.operations import valid_cluster_id
    if not valid_cluster_id(p["cluster-id"]):
        raise Problem(422, "validation-failed", "cluster-id is not a cluster ID",
                      [{"field": "parameters.cluster-id", "code": "invalid_value",
                        "message": "1 to 63 letters, digits, '-', '_' or '.', starting and ending with a letter or digit"}])


START_CHECKS["cluster-onboard"] = _check_cluster_id


@step("cluster-onboard", "wait-import")
def wait_import(sc: StepContext) -> StepResult:
    """docs/02, step 1: "the import Secret appears and the cluster connects". Polled every minute until the step's timeout."""
    cid = sc.parameters["cluster-id"]
    st = sc.ctx.registry.clusters.get(cid)
    if st is None or st.status != "connected":
        status = st.status if st is not None else "not-imported"
        return StepResult.wait(f"{cid} is {status}", poll_seconds=60, status=status)
    return StepResult.done(status=st.status, serverVersion=st.server_version)


@step("cluster-onboard", "preflight")
def preflight(sc: StepContext) -> StepResult:
    """docs/02, step 2: "the Thanos Route answers, retention is at least 15 days, and the root Application exists and is
    Synced", after the import's own checks (connected, no finding, which include the reader's Thanos grants when the instance
    reads usage, #724). Each check passes, is a finding, or does not apply to this instance and cluster, with its reason under
    notApplicable. A check that cannot be read is a finding, never a pass (#763; docs/reviews/2026-12-01-issue-763)."""
    cid = sc.parameters["cluster-id"]
    st = sc.ctx.registry.get(cid)
    if st.status != "connected" or st.findings:
        return StepResult.failed(f"{cid} is {st.status}: {'; '.join(st.findings) or 'no finding'}",
                                 findings=list(st.findings))
    checks, findings = ["import connected", "no import finding"], []
    not_applicable: dict[str, str] = {}
    outputs: dict[str, Any] = {}
    for name, check in (("thanosRetention", _retention), ("rootApplication", _root_application)):
        outcome, text, facts = check(sc.ctx, cid, st)
        outputs.update(facts)
        if outcome == "check":
            checks.append(text)
        elif outcome == "finding":
            findings.append(text)
        else:
            not_applicable[name] = text
    outputs.update(checks=checks, notApplicable=not_applicable)
    if findings:
        return StepResult.failed("; ".join(findings), findings=findings, **outputs)
    return StepResult.done(**outputs)


# One preflight check's result: ("check", what passed), ("finding", what is wrong) or ("notApplicable", why), and its facts.
Checked = tuple[str, str, dict[str, Any]]


def _retention(ctx: Any, cid: str, st: Any) -> Checked:
    """The Thanos Route answers and the platform Prometheus keeps at least MIN_RETENTION_DAYS (capacity/retention.py), read
    as the usage reads are. An instance that reads no usage (capacity.yaml usage.source none) never reaches Thanos, and its
    readers need no grant for it (#724), so there is nothing to check."""
    from cmapi.capacity.retention import MIN_RETENTION_DAYS, platform_retention_seconds
    from cmapi.capacity.usage import MetricsUnavailable

    if not ctx.usage.configured:
        return "notApplicable", "capacity.yaml usage.source is none: cmapi reads no Thanos Querier", {}
    # `metrics` is not part of UsageSource: a configured source without it is a finding, never a check that does not apply.
    metrics = getattr(ctx.usage, "metrics", None)
    if metrics is None:
        return "finding", "the Thanos retention cannot be read: the usage source has no metrics reader", {}
    try:
        seconds = platform_retention_seconds(metrics, cid)
    except MetricsUnavailable as exc:
        return "finding", f"the Thanos retention cannot be read: {exc}"[:300], {}
    if seconds == math.inf:
        return "check", "Thanos answers; platform Prometheus has no time retention limit", {"retentionDays": None}
    days = seconds / 86400
    # In seconds when not whole days, so a rounded figure never reads as the bound it misses (15 days less a second).
    kept = f"{days:g} days" if seconds % 86400 == 0 else f"{seconds:.15g} seconds"
    facts = {"retentionDays": days}
    if seconds < MIN_RETENTION_DAYS * 86400:
        return ("finding", f"platform Prometheus keeps {kept}, less than {MIN_RETENTION_DAYS} days: set prometheusK8s.retention "
                f"to {MIN_RETENTION_DAYS}d or more in openshift-monitoring/cluster-monitoring-config", facts)
    return "check", f"Thanos answers; platform Prometheus keeps {kept}", facts


def _root_application(ctx: Any, cid: str, st: Any) -> Checked:
    """The Argo CD root Application of integrations.yaml delivery.argocd exists and its status.sync.status is Synced. It is
    the Application cmapi reads for this cluster: the gate in argocd mode, the signal in gitops mode with delivery.signal
    argocd. In apply mode, or gitops with another signal, no Argo CD Application of cmapi's delivers the cluster."""
    from cmapi.core.clients.kube import BadResponse, ClusterUnreachable, KubeError
    from cmapi.core.sync import ArgoCdSignal, application_name
    from cmapi.jobs.delivery import mode_of

    mode, d = mode_of(ctx, cid), ctx.delivery
    if mode == "apply":
        return "notApplicable", f"delivery mode apply: the worker applies {cid}'s folders, and no Argo CD Application does", {}
    if mode == "gitops" and d.signal != "argocd":
        return "notApplicable", f"delivery mode gitops with delivery.signal {d.signal}: cmapi reads no Argo CD Application", {}
    template = d.argocd_root_application
    if application_name(template, cid, "a") != application_name(template, cid, "b"):
        return ("notApplicable", f"delivery.argocd.rootApplication {template!r} names one Application per namespace, so the "
                "cluster has no root Application", {})
    ns, name = d.argocd_namespace, application_name(template, cid, "")
    label, facts = f"root Application {ns}/{name}", {"rootApplication": {"namespace": ns, "name": name}}
    client = st.client                  # once: the registry clears it when the cluster drops (#402)
    if client is None:
        return "finding", f"{label} cannot be read: {cid} is {st.status}", facts
    try:
        app = ArgoCdSignal(client, ns, name).status(cid)
    except KubeError as exc:
        if exc.status == 404:
            return "finding", f"{label} does not exist", facts
        if exc.status == 403:
            return ("finding", f"{label} cannot be read: the reader may not get it (the baseline grants get on argoproj.io "
                    "applications)", facts)
        return "finding", f"{label} cannot be read: {exc}"[:300], facts
    except (ClusterUnreachable, BadResponse, AttributeError, KeyError, TypeError) as exc:
        # AttributeError, KeyError, TypeError: a status of another shape, which is no Synced Application either.
        return "finding", f"{label} cannot be read: {type(exc).__name__}: {exc}"[:300], facts
    facts["rootApplication"].update(sync=app.sync, health=app.health)
    if app.sync != "Synced":
        return "finding", f"{label} is {app.sync} (health {app.health}), not Synced", facts
    return "check", f"{label} is Synced (health {app.health})", facts


@step("cluster-onboard", "propose-registry")
def propose_registry(sc: StepContext) -> StepResult:
    cid = sc.parameters["cluster-id"]
    st = sc.ctx.registry.get(cid)
    if st.policy is not None:
        return StepResult.skipped(f"clusters.yaml names {cid} already ({st.policy.environment})", outcome="registered")
    raise StepRefused(f"clusters.yaml does not name {cid}, and the step that proposes its entry needs "
                      "POST /api/v1/admin/clusters:propose, which is not built yet (#761). Until then add the entry by hand, "
                      "as docs/13 says, and start the operation again")


@step("cluster-onboard", "wait-request")
def wait_request(sc: StepContext) -> StepResult:
    request_id = sc.input("request-id")
    if request_id is None:
        return StepResult.skipped("propose-registry opened no request", outcome="registered")
    return wait_for_request(sc, request_id)


# --------------------------------------------------------------------------- cluster-onboard: the smoke test (#765)
# The design and its sources: docs/reviews/2026-12-08-issue-765/README.md (D1 to D12).

SMOKE_REASON = "operation:cluster-onboard"
# A smoke request's final states in which nothing of it reached Git's main or the cluster: its approval path ended it, or its
# delivery failed before any apply or merge (docs/02, "Git delivery": "before any apply: failed | superseded | cancelled").
SMOKE_NOTHING_MADE = ("rejected", "cancelled", "timeout", "failed", "superseded")


def smoke_name(ctx: Any, operation_id: str, cluster_id: str) -> str:
    """D3: `cmapi-smoke-<the 8 hex of the operation ID>`, the same each time the step runs, between the ends the instance's
    names take: `<value>-` of the namespacePrefix key, from operations.smokeTest's labels or annotations, and `-<value>` of the
    namespaceSuffix key as the create fills it in (the cluster's environment on CRC)."""
    smoke, md = ctx.operations.settings.smoke_test, ctx.cfg.metadata
    labels, annotations = dict(smoke.labels), dict(smoke.annotations)
    name = f"cmapi-smoke-{operation_id.rsplit('-', 1)[-1]}"
    prefix = md.prefix_key()
    if prefix is not None:
        value = (labels if prefix[0] == "label" else annotations).get(prefix[1])
        if value:
            name = f"{value}-{name}"
    suffix = md.suffix_key()
    if suffix is not None:
        sources = {"environment": ctx.pipeline.environment_of(cluster_id), "cluster": cluster_id, "instance": ctx.cfg.name}
        value = md.filled(labels, annotations, sources)[suffix[0]].get(suffix[1])
        if value:
            name = f"{name}-{value}"
    return name


def _held_request(repo: RequestRepo, request_id: str | None, key: str) -> ChangeRequestRow | None:
    """The request a row opened: by the ID its outputs recorded, else by its Idempotency-Key (D12)."""
    if request_id is not None:
        return repo.get(request_id)
    return repo.by_idempotency(WORKFLOWS_CLIENT, key)


def _retried(exc: Problem) -> bool:
    """A problem the engine retries (run_step): a 5xx, a 409 or a 412. The rest are the same answer every time."""
    return exc.status >= 500 or exc.status in (409, 412)


def _refusal(exc: Problem) -> str:
    """A refusal with each of its errors, which run_step's own text leaves out: a policy-violation names every key there."""
    errors = "; ".join(f"{e.get('kind', '')} {e.get('key') or e.get('field') or ''}: "
                       f"{e.get('detail') or e.get('message') or e.get('code')}".strip() for e in exc.errors)
    return f"{exc.status} {exc.code}: {exc.detail}" + (f" ({errors})" if errors else "")


def _last_note(repo: RequestRepo, request_id: str) -> str:
    return next((e.note for e in reversed(repo.events(request_id)) if e.note), "")


def _prune_hint(ctx: Any, cluster_id: str, name: str) -> str:
    """D6: who ends a delete's awaiting_prune, in the cluster's delivery mode (docs/02, "Delivery modes")."""
    from cmapi.jobs.delivery import mode_of

    mode = mode_of(ctx, cluster_id)
    if mode == "apply":
        return (f"an operator confirms the prune: POST /api/v1/admin/prune:confirm with "
                f'{{"namespace": "{name}", "clusterId": "{cluster_id}"}}')
    if mode == "argocd":
        return f"an operator confirms the prune of {name} in Argo CD (Prune=confirm)"
    return f"the deliverer removes {name}, and a read of its absence ends the request"


def _smoke_wait(sc: StepContext, repo: RequestRepo, row: ChangeRequestRow, what: str, known: dict[str, Any]) -> StepResult:
    """D7: a smoke request that is not synced. Final, it fails the step: a smoke test that did not run proved nothing. Open, the
    step waits, and the note says what a person does."""
    rid, status, name = row.request_id, row.status, known["namespace"]
    out = {**known, "outcome": status}
    if status in SMOKE_NOTHING_MADE or status == "reverted":
        if what == "create":
            return StepResult.failed(f"the smoke create {rid} ended {status}, so the smoke test proved nothing", **out)
        return StepResult.failed(f"the smoke delete {rid} ended {status}: {name} remains on {row.cluster_id}; delete it with "
                                 f"DELETE /api/v1/clusters/{row.cluster_id}/namespaces/{name}", **out)
    note = f"the smoke {what} {rid} is {status}"
    if status == "awaiting_prune":
        note += f": {_prune_hint(sc.ctx, row.cluster_id, name)}"
    elif status in ("sync_failed", "merge_failed"):
        verb = "merges it" if status == "merge_failed" else "applies or watches it again"
        last = _last_note(repo, rid)[:200]
        note += (f" ({last})" if last else "") + (f": once the cause is fixed, :retry {verb} (POST /api/v1/requests/{rid}:retry)"
                                                  + (", or :revert it" if status == "sync_failed" else ""))
    return StepResult.wait(note, **out)


@step("cluster-onboard", "smoke-test")
def smoke_test(sc: StepContext) -> StepResult:
    """docs/02, step 5: "an rnd namespace is created, synced and deleted"; docs/07: "create, wait synced, delete, wait synced"
    (D1). Both are ordinary requests that the approval rules decide (docs/02, rule 1), opened for the person who started the run
    and sent by svc-cmapi-workflows (D5), in the cluster's own environment (D2). The delete's prune is an operator's, as
    every delete's (D6). Each move resumes from the row's outputs: `namespace`, `createRequestId`, `deleteRequestId` (D12)."""
    repo, cid = RequestRepo(sc.session), sc.parameters["cluster-id"]
    name = sc.previous.get("namespace") or smoke_name(sc.ctx, sc.operation.operation_id, cid)
    create = _held_request(repo, sc.previous.get("createRequestId"), sc.key_for("create"))
    if create is None:
        return _open_smoke_create(sc, repo, cid, name)
    known = {"namespace": name, "createRequestId": create.request_id, "requests": {"create": create.request_id}}
    if create.status != "synced":
        return _smoke_wait(sc, repo, create, "create", known)
    return _remove_smoke(sc, repo, create, name, sc.previous.get("deleteRequestId"), known, cleanup=False)


def _open_smoke_create(sc: StepContext, repo: RequestRepo, cluster_id: str, name: str) -> StepResult:
    """D8: the smoke test creates a namespace of its own. A name that Git or the cluster holds already is refused before
    anything is opened: a managed namespace on the cluster that Git lacks would pass the create's own plan. Git's folder is
    read at any depth, as a delete removes it (#616), not only its manifests. The cluster is read live through the reader, not
    from the watch cache, as owner decision 3 (#753 B4) has every confirming read do. The create's plan holds
    `freshNamespace`, so delivery writes over no namespace made under the name after this read (jobs/delivery.not_its_own)."""
    from cmapi.core.naming import check_name
    from cmapi.jobs.delivery import FRESH_NAMESPACE

    ctx = sc.ctx
    try:
        check_name(name, ctx.pipeline.reserved)
    except Problem as exc:
        raise StepRefused(f"the smoke namespace's name is refused: {exc.detail}. Its first part is the namespacePrefix value "
                          "of integrations.yaml operations.smokeTest") from exc
    files, head = ctx.pipeline.read_folder(cluster_id, name)
    if files or ctx.pipeline.removable_folder(cluster_id, name, head):
        raise StepRefused(f"{name} is in Git already: the smoke test creates a namespace of its own and touches no other")
    if ctx.registry.cache(cluster_id).client.get_object("Namespace", None, name) is not None:
        raise StepRefused(f"{name} exists on {cluster_id} already: the smoke test creates a namespace of its own and touches "
                          "no other")
    smoke = ctx.operations.settings.smoke_test
    body: dict[str, Any] = {"namespace": name, "labels": dict(smoke.labels), "annotations": dict(smoke.annotations)}
    if smoke.tier:
        body["tier"] = smoke.tier
    key = sc.key_for("create")
    try:
        plan = ctx.pipeline.plan_namespace(sc.starter, cluster_id, body, action="create", reason=SMOKE_REASON,
                                           submitted_by=sc.actor, extra_facts={FRESH_NAMESPACE: True})
        row = ctx.pipeline.submit(sc.actor, plan, repo, JobRepo(sc.session), idempotency_key=key,
                                  body_fingerprint=fingerprint({"operation": key}),
                                  justification=f"Operation {sc.operation.operation_id}: cluster-onboard's smoke test of "
                                                f"{cluster_id}")
    except Problem as exc:
        if _retried(exc):
            raise
        return StepResult.failed(f"the smoke namespace's create was refused: {_refusal(exc)}. Its labels, annotations and "
                                 "tier are integrations.yaml operations.smokeTest", namespace=name, outcome="refused")
    return StepResult.wait(f"the smoke create {row.request_id} is {row.status}", namespace=name,
                           createRequestId=row.request_id, requests={"create": row.request_id}, outcome=row.status)


def _remove_smoke(sc: StepContext, repo: RequestRepo, create: ChangeRequestRow, name: str, delete_id: str | None,
                  known: dict[str, Any], *, cleanup: bool) -> StepResult:
    """The delete of the smoke namespace, opened once, then waited on. D8: only as the smoke create left it, and identified by
    that create, never by its name alone: held by no other request; its folder in Git exactly the files the create wrote
    (_not_as_made); the live Namespace the create's write, bound by its UID, which the prune deletes and no other
    (LIVE_NAMESPACE). Otherwise it is left as it is, and the report names it."""
    ctx, cid = sc.ctx, create.cluster_id
    key = sc.key_for("delete")
    delete = _held_request(repo, delete_id, key)
    if delete is None:
        holder = repo.open_for(cid, name)
        if holder is not None:
            return StepResult.failed(f"{holder.request_id} holds {name}: the smoke test deletes only the namespace it made, as "
                                     "it made it, so it leaves it as it is", **known, outcome="changed")
        from cmapi.core.pipeline import folder_etag, namespace_doc
        from cmapi.jobs.delivery import LIVE_NAMESPACE

        files, _ = ctx.pipeline.read_folder(cid, name)
        doc = namespace_doc(files)
        if doc is None:
            gone = f"{name} has left Git: a request other than the smoke test's removed it"
            return StepResult.skipped(gone, **known, outcome="gone") if cleanup else \
                StepResult.failed(gone, **known, outcome="gone")
        writer = _request_id_of(doc)
        if writer != create.request_id:
            return StepResult.failed(f"{writer} wrote {name} after the smoke create {create.request_id}: the smoke test "
                                     "deletes only the namespace it made, as it made it, so it leaves it as it is",
                                     **known, outcome="changed")
        # Read live, as before the create: the create's delivery wrote over no other namespace (FRESH_NAMESPACE), so one that
        # carries its ID is the one it made, and the delete is bound to that object's UID.
        live = ctx.registry.cache(cid).client.get_object("Namespace", None, name)
        if live is not None and _request_id_of(live) != create.request_id:
            return StepResult.failed(f"the live namespace {name} on {cid} carries cmapi.net/request-id "
                                     f"{_request_id_of(live)}, not the smoke create {create.request_id}'s: the smoke test "
                                     "deletes only the namespace it made, so it leaves it as it is", **known, outcome="changed")
        bound = {"uid": ((live or {}).get("metadata") or {}).get("uid"), "requestId": create.request_id}
        try:
            plan = ctx.pipeline.plan_delete(sc.starter, cid, name, if_match=f'"{folder_etag(files)}"', reason=SMOKE_REASON,
                                            submitted_by=sc.actor, extra_facts={LIVE_NAMESPACE: bound})
            if (why := _not_as_made(create, plan)) is not None:
                return StepResult.failed(f"{why}: the smoke test deletes only the namespace it made, as it made it, so it "
                                         "leaves it as it is", **known, outcome="changed")
            delete = ctx.pipeline.submit(sc.actor, plan, repo, JobRepo(sc.session), idempotency_key=key,
                                         body_fingerprint=fingerprint({"operation": key}),
                                         justification=f"Operation {sc.operation.operation_id}: cluster-onboard's "
                                                       f"{'cleanup' if cleanup else 'smoke test'} of {cid}")
        except Problem as exc:
            if _retried(exc):
                raise
            return StepResult.failed(f"the smoke namespace's delete was refused: {_refusal(exc)}. {name} remains on {cid}",
                                     **known, outcome="refused")
    out = {**known, "deleteRequestId": delete.request_id, "requests": {**known["requests"], "delete": delete.request_id}}
    if delete.status == "synced":
        return StepResult.done(**out, outcome="synced")
    return _smoke_wait(sc, repo, delete, "delete", out)


def _request_id_of(obj: Any) -> str | None:
    return (((obj or {}).get("metadata") or {}).get("annotations") or {}).get("cmapi.net/request-id")


def _not_as_made(create: ChangeRequestRow, plan: Any) -> str | None:
    """D8 on the delete's own plan, read at one commit: what it removes is exactly what the smoke create wrote. A delete removes
    every file of the folder at any depth (#616), so a path the create did not write, or a file that is not as it wrote it, is
    another request's or a person's: a quota that a tiers-rerender rewrote leaves the Namespace document and its ID as they
    were (the renderer keeps the ID of an object that did not change). The namespace holds no pod or PVC: the smoke test makes
    neither, and a namespace's delete takes them with it. None when the delete may be opened."""
    wrote = {p: t for p, t in create.plan["files"].items() if t is not None}
    other = sorted(set(plan.files) - set(wrote))
    if other:
        return f"{other[0]} is in the folder of {plan.namespace}, and the smoke create {create.request_id} did not write it"
    changed = sorted(p for p, t in wrote.items() if plan.prev.get(p) != t)
    if changed:
        return f"{changed[0]} is not as the smoke create {create.request_id} wrote it"
    pods, pvcs = plan.facts.get("pods") or 0, plan.facts.get("pvcs") or 0
    if pods or pvcs:
        return f"{plan.namespace} holds {pods} pod(s) and {pvcs} PVC(s), which the smoke test does not make"
    return None


@step("cluster-onboard", "cleanup")
def cleanup(sc: StepContext) -> StepResult:
    """The template's exit step (D9): it runs once every other step has ended, whatever the end, a cancel included, and removes
    the smoke namespace when the smoke test left it, through the same delete and its checks. It waits on a smoke create that
    is still open, and never cancels it: a run's end does not decide a request (design.md of #26, D6)."""
    repo = RequestRepo(sc.session)
    smoke_row = sc.session.get(OperationStepRow, (sc.operation.operation_id, "smoke-test", ""))
    made = dict(smoke_row.outputs or {}) if smoke_row is not None else {}
    rid = made.get("createRequestId")
    if rid is None:
        return StepResult.skipped("the smoke test created nothing", outcome="nothing")
    create, name = repo.get(rid), made["namespace"]
    known = {"namespace": name, "createRequestId": rid, "requests": {"create": rid}}
    if create.status in SMOKE_NOTHING_MADE:
        return StepResult.skipped(f"the smoke create {rid} ended {create.status}: nothing of it reached the cluster", **known,
                                  outcome="nothing")
    if create.status == "reverted":
        return StepResult.skipped(f"the smoke create {rid} was reverted: the request its revert opened removes {name}",
                                  **known, outcome="reverted")
    if create.status != "synced":
        waiting = _smoke_wait(sc, repo, create, "create", known)
        waiting.note = f"{waiting.note}; the cleanup removes {name} once it is synced"
        return waiting
    smoke_delete = made.get("deleteRequestId")
    # Skipped only when the smoke test saw its delete through; a delete this step waited on ends it Succeeded.
    if smoke_delete is not None and not sc.previous and repo.get(smoke_delete).status == "synced":
        return StepResult.skipped(f"the smoke test removed {name} ({smoke_delete})", **known, deleteRequestId=smoke_delete,
                                  outcome="removed")
    return _remove_smoke(sc, repo, create, name, smoke_delete or sc.previous.get("deleteRequestId"), known, cleanup=True)
