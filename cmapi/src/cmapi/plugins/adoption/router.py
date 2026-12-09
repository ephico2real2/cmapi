"""Routes of the adoption plugin (the adoption design's D13): the candidates of a cluster, the labelled namespaces that a rule
skips, and the adoption of one namespace with its dry run.

An unmanaged namespace is never taken over silently: it must carry the opt-in label (`cmapi.net/adopt: "true"`), the request
needs a person's approval (approvals.py never auto-approves an adoption unless a policy names the plugin), and the folder
reaches the cluster only through the bot's pull request and its checks. The scan of a whole cluster (`POST .../adoption:scan`)
plans each candidate as `:adopt` does, and with `dryRun=false` opens one ordinary adoption request for each: it is an admin
operation (#252) and needs adoption:write. The unmanaged-namespaces report is not built here.

Self-service (#739, the owner's decision of 2026-11-26 on #26): each route needs namespaces:write in the cluster's environment,
the permission of every other change of a namespace, and the approval rules are the gate (D10). adoption:write stays for the
admin operations of #252.
"""
from __future__ import annotations

import hashlib
from contextlib import ExitStack
from dataclasses import replace
from typing import Annotated, Any

from fastapi import Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy import delete, func, text
from sqlalchemy.dialects.postgresql import insert

from cmapi import __version__
from cmapi.core.adoption import ADOPT_PERMISSION, Standing, standing
from cmapi.core.clients.kube import BadResponse, ClusterUnreachable, KubeError
from cmapi.core.context import AppContext
from cmapi.core.db.models import AdoptionScanRow
from cmapi.core.db.repo import IDEMPOTENCY_HOURS, AuditRepo, RequestRepo, fingerprint
from cmapi.core.docs import DocumentedRouter
from cmapi.core.errors import Problem
from cmapi.core.git.base import GitUnavailable, IncompleteList
from cmapi.core.identity.claims import Identity
from cmapi.core.models import AdoptBody, AdoptionList, AdoptionScanBody, AdoptionScanView, ChangeRequest, PlanView
from cmapi.core.rejections import refusals
from cmapi.core.sync import application_name
from cmapi.core.tiers import TierError
from cmapi.plugins.namespaces.router import WRITE_PROBLEMS, _idem, _record_submission, _replay, _submit
from cmapi.routers import ClusterId, DryRun, NamespaceName, ctx, idempotency_key, require, team_request

router = DocumentedRouter("adoption", prefix="/api/v1/clusters/{cluster_id}", version=__version__,
                          group="Namespaces and metadata",
                          description="Adopt a namespace that exists on a cluster and that cmapi does not manage: list the "
                                      "candidates, see why a labelled namespace is skipped, and plan or request one adoption. "
                                      "Each adoption is a change request, approved by a person, delivered by a pull request.")

LIST_PROBLEMS = ["cluster-not-found", "cluster-unreachable", "environment-forbidden", "git-unavailable"]
ADOPT_PROBLEMS = [*WRITE_PROBLEMS, "object-not-found", "namespace-not-adoptable", "adoption-key-held", "policy-violation",
                  "validator-unavailable", "validator-busy"]


def _own_application(c: AppContext, cluster_id: str, ns: str) -> str:
    """The Argo CD Application that cmapi's folders are synced by: a namespace that it tracks is not tracked elsewhere."""
    return application_name(c.delivery.argocd_root_application, cluster_id, ns)


def _authorized_environment(c: AppContext, who: Identity, cluster_id: str, permission: str) -> str:
    env = c.registry.get(cluster_id).environment
    if env is None:
        # No clusters.yaml entry, so no environment: RoleGrant.covers(None) would admit a grant limited to any environment.
        raise Problem.forbidden(f"{cluster_id} has no clusters.yaml entry, so no environment", code="environment-forbidden")
    c.cfg.roles.require(who, permission, env)
    return env


def _standings(c: AppContext, who: Identity, cluster_id: str, permission: str = ADOPT_PERMISSION) -> list[Standing]:
    """Where each namespace of the cluster stands (D1), read now from the cluster, with the folders of Git."""
    env = _authorized_environment(c, who, cluster_id, permission)
    client = c.registry.cache(cluster_id).client
    try:
        namespaces = client.list("Namespace")["items"]
    except (ClusterUnreachable, KubeError, BadResponse) as exc:
        raise Problem(503, "cluster-unreachable", f"Cannot list the namespaces of {cluster_id}: {str(exc)[:200]}",
                      extra={"retryAfter": 30}) from exc
    base = f"clusters/{cluster_id}/namespaces/"
    try:
        listed, _ = c.git.list_folder(base)
        folders: set[str] | None = {p[len(base):].split("/", 1)[0] for p in listed if p.startswith(base)}
    except IncompleteList:
        folders = None              # too large to list: the label decides here, and the plan reads the one folder again
    except GitUnavailable as exc:
        raise Problem(502, "git-unavailable", str(exc)[:300]) from exc
    out = []
    for ns in namespaces:
        meta = ns.get("metadata") or {}
        name = meta.get("name", "")
        where = standing(ns, in_git=folders is not None and name in folders, environment=env,
                         cluster_id=cluster_id, settings=c.cfg.adoption, keys=c.cfg.metadata,
                         own_application=_own_application(c, cluster_id, name), reserved_patterns=c.pipeline.reserved)
        if where.state == "candidate":
            # What :adopt may add (#739): the same list as the plan's missingKeys, from the same live keys.
            sources = {"namespace": name, "environment": env, "cluster": cluster_id, "instance": c.cfg.name}
            where = replace(where, missing_keys=tuple(c.cfg.metadata.missing_keys(meta.get("labels") or {},
                                                                                  meta.get("annotations") or {}, sources)))
        out.append(where)
    return sorted(out, key=lambda s: s.name)


def _view(c: AppContext, cluster_id: str, rows: list[Standing]) -> dict[str, Any]:
    return {"clusterId": cluster_id,
            "items": [{"name": s.name, "state": s.state, "rule": s.rule, "detail": s.detail, "labelled": s.labelled,
                       "recognised": list(s.recognised), "application": s.application,
                       "missingKeys": [dict(m) for m in s.missing_keys] if s.state == "candidate" else None} for s in rows],
            "total": len(rows), "label": c.cfg.adoption.label}


@router.read("/adoption/candidates", summary="List the namespaces that can be adopted",
             returns="Each namespace of the cluster that carries the opt-in label, is not excluded, is not managed and is not "
                     "tracked by another Argo CD Application, by name.",
             permission=ADOPT_PERMISSION, response_model=AdoptionList, problems=LIST_PROBLEMS)
def candidates(cluster_id: ClusterId, who: Identity = Depends(require(ADOPT_PERMISSION)),
               c: AppContext = Depends(ctx)) -> dict:
    """The candidates of the adoption design's D1, read now from the cluster: not a built-in or configured exclusion (adoption.yaml),
    not Terminating, not managed (`cmapi.net/managed`, or a folder in Git), not tracked by another Argo CD Application, and
    labelled `cmapi.net/adopt: "true"`. `recognised` lists the adoptionLabels of metadata-keys.yaml that a namespace carries:
    a mark of another tool, which never selects a namespace by itself. `missingKeys` lists each declared label and annotation
    that a candidate lacks, which `:adopt` may add (#739), with the one value of a key that cmapi fills in or that starts the
    name."""
    return _view(c, cluster_id, [s for s in _standings(c, who, cluster_id) if s.state == "candidate"])


@router.read("/adoption/skipped", summary="List the labelled namespaces that a rule skips",
             returns="Each namespace that carries the opt-in label and is not a candidate, with the rule that stops it.",
             permission=ADOPT_PERMISSION, response_model=AdoptionList, problems=LIST_PROBLEMS)
def skipped(cluster_id: ClusterId, who: Identity = Depends(require(ADOPT_PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """The namespaces that carry the opt-in label and are not candidates: `rule` is `excluded`, `terminating`, `managed`
    (already adopted: the label stays and is ignored) or `tracked-elsewhere` (with the Application in `application`)."""
    return _view(c, cluster_id, [s for s in _standings(c, who, cluster_id) if s.labelled and s.state != "candidate"])


@router.write("/namespaces/{ns}:adopt", summary="Adopt an existing namespace", permission=ADOPT_PERMISSION,
              response_model=ChangeRequest, dry_run_model=PlanView, problems=ADOPT_PROBLEMS)
def adopt(cluster_id: ClusterId, ns: NamespaceName, body: AdoptBody | None = None, dry_run: DryRun = False,
          key: str | None = Depends(idempotency_key), who: Identity = Depends(require(ADOPT_PERMISSION)),
          c: AppContext = Depends(ctx)):
    """Plans the adoption of a namespace that exists on the cluster and that cmapi does not manage, and submits it as a change
    request (plugin `adoption`, action `adopt`). The namespace must carry `cmapi.net/adopt: "true"`; any other is 409
    `namespace-not-adoptable`, whose `rule` says why.

    cmapi reads the live Namespace and each of its ResourceQuotas and LimitRanges, and writes them to the namespace's folder
    as they are: only what the API server sets is dropped, and each key under a skip prefix of adoption.yaml only when that
    changes nothing on the cluster. It adds its own system keys and the tier `custom`; each ResourceQuota and LimitRange keeps
    its name, in its own file. Each difference from the instance's rules is a finding of the plan, never a change: a wrong or
    missing key, a value beyond the custom bounds, a policy failure that the namespace already holds (`policy-ratcheted`).

    `labels` and `annotations` add keys that the namespace lacks (#739), so a team can supply the required metadata with the
    adoption: the candidates list and the plan's `adoption.missingKeys` name them. Each is checked as a change request checks
    a key it adds: by its rule, and a key that cmapi fills in or that starts the name only with its one `value`. A key the
    namespace already has is 422 `adoption-key-held`. Each key added is written to `namespace.yaml`, listed in `metadataDiff`
    and `adoption.supplied`, and a required one drops its `missing-required-key` finding. Leave both out to add nothing.

    The request normally needs one approver of approver-platform, and one more when the plan has findings. Only an
    automatic approval policy that explicitly matches adoption can approve it. After approval the bot opens the pull request. cmapi reads the objects again before it pushes the branch and in the pull
    request's check: a change since the plan fails the request (`adoption-plan-stale`), and the label removed cancels it.

    `dryRun=true` answers 200 with the plan, its files, findings and approval, and opens no request."""
    justification = body.justification if body else None
    labels, annotations = (body.labels, body.annotations) if body else (None, None)
    raw: dict[str, Any] = {"namespace": ns, "clusterId": cluster_id, "action": "adopt", "justification": justification}
    # Only a body that adds keys carries them, so the Idempotency-Key of an adoption that adds none keeps its fingerprint.
    if labels:
        raw["labels"] = labels
    if annotations:
        raw["annotations"] = annotations
    key = _idem(key, dry_run)
    replay = _replay(c, who, key, raw, ADOPT_PERMISSION)       # today's grant in the request's environment (#908, N3)
    if replay:
        return replay
    with refusals(c, who, cluster_id, ns, "adopt", dry_run=dry_run, plugin="adoption"):
        plan = c.pipeline.plan_adoption(who, cluster_id, ns, own_application=_own_application(c, cluster_id, ns),
                                        labels=labels, annotations=annotations)
    if dry_run:
        return JSONResponse(PlanView.model_validate(plan.view()).model_dump(by_alias=True), status_code=200)
    return _submit(c, who, plan, key, raw, justification)


# --------------------------------------------------------------------------- the scan of a cluster (#252's admin operation)

SCAN_PERMISSION = "adoption:write"
# The most candidates one scan plans. Each plan reads the cluster and runs the policy check (core/validate, whose slots are
# shared with every write), so one call stays within a request's time; the rest are named in notScanned.
SCAN_MAX = 25
ScanDryRun = Annotated[bool, Query(alias="dryRun", examples=[True],
                                   description="`true`, the default: plan each candidate and open nothing. `false` opens one "
                                               "adoption request for each candidate whose plan passes, and needs an "
                                               "Idempotency-Key. Send it at most once: a repeated `dryRun` is 422 "
                                               "`validation-failed`.")]


def _scan_key(key: str, ns: str) -> str:
    """Each namespace's Idempotency-Key, from the scan's: a scan sent again with its key finds each request it opened, and
    a request of one namespace never takes another's key. 64 hex characters, within the column's 100."""
    return hashlib.sha256(f"adoption-scan\n{key}\n{ns}".encode()).hexdigest()


def _scan_selection(c: AppContext, who: Identity, key: str, payload: dict, candidates: list[str] | None) -> AdoptionScanRow | None:
    digest = fingerprint(payload)
    with c.db.session() as session:
        session.execute(delete(AdoptionScanRow).where(
            AdoptionScanRow.created_at < func.now() - text(f"interval '{IDEMPOTENCY_HOURS} hours'")))
        if candidates is not None:
            inserted = session.scalar(insert(AdoptionScanRow).values(
                caller=who.sub, key=key, fingerprint=digest, candidates=candidates
            ).on_conflict_do_nothing().returning(AdoptionScanRow.key))
            if inserted is not None:
                AuditRepo(session).record(who, "adoption.scan.started", payload["cluster"],
                                          {"candidates": len(candidates), "selected": candidates[:SCAN_MAX]})
        selection = session.get(AdoptionScanRow, (who.sub, key))
        if selection is None:
            return None
        if selection.fingerprint != digest:
            raise Problem.conflict("idempotency-replay", "This key already identifies a different adoption scan")
        return selection


@router.write("/adoption:scan", summary="Scan a cluster's adoption candidates", permission=SCAN_PERMISSION,
              response_model=AdoptionScanView, dry_run_model=AdoptionScanView,
              returns="The adoption requests that the scan opened, one for each candidate whose plan passed, with each refusal.",
              problems=["cluster-not-found", "cluster-unreachable", "environment-forbidden", "git-unavailable",
                        "idempotency-key-required", "idempotency-replay", "validation-failed"])
def scan(cluster_id: ClusterId, body: AdoptionScanBody | None = None, dry_run: ScanDryRun = True,
         key: str | None = Depends(idempotency_key), who: Identity = Depends(require(SCAN_PERMISSION)),
         c: AppContext = Depends(ctx)):
    """Plans the adoption of each candidate of the cluster (`GET .../adoption/candidates`), or of the names in `namespaces`,
    as `POST .../namespaces/{ns}:adopt` plans one: the live objects as they are, under tier `custom`, with each difference
    from the rules as a finding. At most 25 in one call, by name; `notScanned` names the rest.

    `dryRun=true` is the default, so a scan opens nothing unless asked (docs/02, "Adoption plugin"): 200 with each plan's
    hash, findings and approval. `dryRun=false` opens one ordinary adoption request for each candidate whose plan passes,
    under the ordinary adoption approval rules, and answers 202. A plan that is refused is
    listed with its problem, and the others go on. Each request records the caller, and the scan is audited.

    It needs adoption:write in the cluster's environment, an admin operation (#252); one adoption alone is `:adopt`, which
    needs namespaces:write. For 24 hours the caller can retry the same cluster, namespace list and justification with
    the same key. The original selection and completed items are retained, including refusals."""
    key = _idem(key, dry_run)
    names = body.namespaces if body and body.namespaces is not None else None
    justification = body.justification if body else None
    _authorized_environment(c, who, cluster_id, SCAN_PERMISSION)
    payload = {"cluster": cluster_id, "namespaces": names, "justification": justification}
    selection = _scan_selection(c, who, key, payload, None) if key else None
    if selection is None:
        if names is None:
            standings = _standings(c, who, cluster_id, SCAN_PERMISSION)
            candidates = sorted(s.name for s in standings if s.state == "candidate")
        else:
            candidates = sorted(set(names))
        if key:
            selection = _scan_selection(c, who, key, payload, candidates)
            assert selection is not None
    if selection is not None:
        candidates = selection.candidates
    planned, rest = candidates[:SCAN_MAX], candidates[SCAN_MAX:]
    items = [_scan_one(c, who, cluster_id, ns, selection, justification) for ns in planned]
    with c.db.session() as s:
        AuditRepo(s).record(who, "adoption.scan", cluster_id, {"dryRun": dry_run, "candidates": len(candidates),
                                                               "requested": [i["requestId"] for i in items if i["requestId"]]})
    view = AdoptionScanView.model_validate({"clusterId": cluster_id, "dryRun": dry_run, "candidates": len(candidates),
                                            "items": items, "notScanned": rest}).model_dump(by_alias=True)
    return JSONResponse(view, status_code=200 if dry_run else 202)


def _refused(ns: str, p: Problem) -> dict[str, Any]:
    return {"namespace": ns, "outcome": "refused", "requestId": None, "status": None, "planHash": None, "findings": None,
            "approval": None, "problem": {"code": p.code, "detail": p.detail}}


def _saved_item(session, row: AdoptionScanRow, ns: str) -> dict | None:
    item = row.items.get(ns)
    if item and item["requestId"]:
        return {**item, "status": RequestRepo(session).get(item["requestId"]).status}
    return item


def _locked_scan(session, selection: AdoptionScanRow) -> AdoptionScanRow:
    row = session.get(AdoptionScanRow, (selection.caller, selection.key), with_for_update=True)
    if row is None or row.created_at != selection.created_at:
        raise Problem.conflict("idempotency-replay", "The adoption scan key expired during this request")
    return row


def _scan_one(c: AppContext, who: Identity, cluster_id: str, ns: str, selection: AdoptionScanRow | None,
              justification: str | None) -> dict[str, Any]:
    raw = {"namespace": ns, "clusterId": cluster_id, "action": "adopt", "justification": justification}
    item = None
    if selection is not None:
        with c.db.session() as session:
            saved = _saved_item(session, selection, ns)
        if saved:
            return saved
    try:
        # A request submitted before migration 0016 only has its original derived key.
        replay = _replay(c, who, _scan_key(selection.key, ns), raw) if selection else None
        if replay:
            item = {"namespace": ns, "outcome": "requested", "requestId": replay["requestId"], "status": replay["status"],
                    "planHash": None, "findings": None, "approval": None, "problem": None}
        else:
            with refusals(c, who, cluster_id, ns, "adopt", dry_run=selection is None, plugin="adoption"):
                try:
                    plan = c.pipeline.plan_adoption(who, cluster_id, ns, own_application=_own_application(c, cluster_id, ns),
                                                    labels=None, annotations=None, permission=SCAN_PERMISSION)
                except TierError as exc:
                    raise Problem.policy_violation(exc.detail, [{"code": exc.code, **exc.data}]) from exc
            view = plan.view()
            item = {"namespace": ns, "outcome": "planned", "requestId": None, "status": None, "problem": None,
                    "planHash": view["planHash"], "findings": len(view["findings"]), "approval": view["approval"]}
            if selection is None:
                return item
            # Planning takes no parent lock. Commit a child and its recorded answer together.
            # Include the parent generation so a fresh scan after key expiry cannot replay its predecessor.
            child_key = _scan_key(f"{selection.created_at.isoformat()}:{selection.key}", ns)
            with ExitStack() as accounting, c.db.session() as session:
                row = _locked_scan(session, selection)
                saved = _saved_item(session, row, ns)
                if saved:
                    return saved
                accounting.enter_context(team_request(c, who, plan.facts.get("team")))
                request = _record_submission(session, c, who, plan, child_key, raw, justification)
                item.update(outcome="requested", requestId=request["requestId"], status=request["status"])
                row.items = {**row.items, ns: item}
            return item
    except Problem as exc:
        item = _refused(ns, exc)
    if selection is not None:
        with c.db.session() as session:
            row = _locked_scan(session, selection)
            saved = _saved_item(session, row, ns)
            if saved:
                return saved
            row.items = {**row.items, ns: item}
    return item
