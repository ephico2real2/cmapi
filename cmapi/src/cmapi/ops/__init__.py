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

from cmapi.core.db.models import ChangeRequestRow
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
    """The ID that the import Secret's label must hold. The registry refuses an import whose label is no cluster ID (#891), so
    a run started for one would wait out wait-import's 24 hours for a cluster that never connects: 422 at the start instead.
    On the hub an ID that ends in `_` is refused too: a label value "must begin and end with an alphanumeric character"
    (Kubernetes, "Labels and Selectors", fetched 2026-12-08), so no import Secret there can carry it. The pattern itself is
    #1030's; a directory import, read from YAML, has no such rule."""
    from cmapi.core.models import is_cluster_id
    from cmapi.core.registry import CLUSTER_ID_FORM, HubImportSource
    cid = p["cluster-id"]
    if not is_cluster_id(cid):
        detail, message = "cluster-id is not a cluster ID", CLUSTER_ID_FORM
    elif isinstance(ctx.registry.source, HubImportSource) and cid.endswith("_"):
        detail = "cluster-id cannot be an import Secret's label on the hub"
        message = "a Kubernetes label value ends with a letter or digit, so no import Secret can name a cluster ID that ends in _"
    else:
        return
    raise Problem(422, "validation-failed", detail,
                  [{"field": "parameters.cluster-id", "code": "invalid_value", "message": message}])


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
