"""The capacity plugin, read side (#302): GET /api/v1/capacity, the fleet view of the Capacity tab.

Every figure comes from what the API process already watches, never from a call at request time (docs/01, "Reads are live"):
- the committed quota from each cluster's quota ledger (core/capacity_ledger.py), behind the gates of the plan's own check
  (`read_snapshot_quotas`, core/capacity_backend.py);
- the nodes' allocatable, zones and counts from each cluster's node watch (core/clients/nodes.py);
- the size and the targets from clusters.yaml and capacity.yaml.
The arithmetic is core/capacity.py's, the one a plan is judged by.

What a caller sees (docs/02, "Scope"; docs/14): only the clusters of the environments where the caller holds capacity:read,
and the groups computed from those clusters only. A cluster with no clusters.yaml entry has no environment to scope it by and
is not returned. No namespace is named. Unknown is null with a named state, never 0. Usage and history are null and listed in
`notMeasured` until the snapshots of cmapi-capacity (#21) fill them, with no change of contract.

The answer has a strong ETag over its exact bytes and `Cache-Control: private, no-cache` (RFC 9110 8.8.3 and 13.1.2; RFC 9111
5.2.2.4 and 5.2.2.7): the bytes depend on the caller's scope, so the cache is private and the tag differs per scope. The times
are cut to the minute, since each watch event or bookmark moves the last good read and the tab shows minutes.
"""
from __future__ import annotations

import math
import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Depends, Path, Query, Request, Response
from fastapi.responses import JSONResponse

from cmapi import __version__
from cmapi.capacity import history
from cmapi.capacity.advice import RecommendationRepo, freed_cores, recommendation_view
from cmapi.capacity.reports import ReportRepo, scoped
from cmapi.capacity.rightsizing import body_of, expired, justification as justification_of, stale_reason
from cmapi.capacity.snapshots import Latest, SnapshotRepo
from cmapi.capacity.sweep import LEAD_PERMISSION, NO_QUOTA, QuotaNow, VerdictRepo, quota_now, shadow_reason, shadow_until
from cmapi.capacity.usage import NOT_CONFIGURED
from cmapi.capacity.verdicts import VERDICTS, Verdict, headline, judge
from cmapi.core.capacity import NOT_MEASURED, RESOURCES, bound_by, group_figures, resource_figures, worst
from cmapi.core.capacity_backend import read_snapshot_quotas
from cmapi.core.db.repo import AuditRepo, JobRepo, RequestRepo, fingerprint
from cmapi.core.config import environment_not_served
from cmapi.core.context import AppContext
from cmapi.core.docs import CONDITIONAL_READ, DocumentedRouter
from cmapi.core.errors import Problem
from cmapi.core.etag import etag_of, not_modified
from cmapi.core.identity.claims import Identity
from cmapi.core.listquery import ListQuery
from cmapi.core.models import (AnalysisPage, ApplyBody, CapacityCheck, CapacityCheckRequest, CapacityForecast, CapacityPage,
                               CapacityReports, ChangeRequest, ClusterCapacityHistory, ClusterSnapshot, DismissBody,
                               FleetCapacityHistory, NamespaceAnalysis, NamespaceUsageWindow, PlacementRequest,
                               PlacementResult, PlanView, Recommendation, RecommendationList, SnapshotRun, SweepRun)
from cmapi.core.naming import is_label
from cmapi.core.pipeline import check_if_match, folder_etag, namespace_doc, require_if_match
from cmapi.core.rejections import record_warned, refusals
from cmapi.core.views import request_view
from cmapi.plugins.capacity import placement as placing
from cmapi.core.registry import ClusterState
from cmapi.core.tiers import TierError, binding_hard, qty
from cmapi.routers import (ClusterId, Cursor, DryRun, Limit, NamespaceName, ctx, idempotency_key, if_match, require,
                           team_request)

router = DocumentedRouter("capacity", prefix="/api/v1", version=__version__, group="Capacity and placement",
                          description="Each cluster's quota commitment against its size, live from the watch of its quotas and "
                                      "nodes, and the groups of clusters by clusters.yaml: the Capacity tab. Each cluster's "
                                      "stored capacity snapshots, and placement: the clusters ranked for a new namespace, and "
                                      "a 15-minute hold on the first.")

GROUP_KEYS = ("environment", "region")
LABEL_KEY = re.compile(r"^label:([A-Za-z0-9]([-A-Za-z0-9_./]{0,251}[A-Za-z0-9])?)$")
MAX_GROUP_KEYS = 3

GroupBy = Annotated[str, Query(alias="groupBy", examples=["region,environment"],
                               description="The keys of the groups, comma-separated, 1 to 3 of `environment`, `region` and "
                                           "`label:<key>` (a clusters.yaml label). Another value returns 422 "
                                           "`validation-failed`.")]
EnvFilter = Annotated[str | None, Query(examples=["dev"],
                                        description="Only the clusters of this environment. One the instance does not serve "
                                                    "returns 422 `environment-not-served`; one where the caller lacks "
                                                    "capacity:read returns 403 `environment-forbidden`.")]
ClusterFilter = Annotated[str | None, Query(alias="clusterId", examples=["CRC"],
                                            description="Only this cluster. One that is not in the caller's scope returns 404 "
                                                        "`cluster-not-found`, as an unknown one does.")]


def _minute(t: float | datetime | None) -> datetime | None:
    """A time cut to the minute, in UTC: what the tab shows, and what keeps the ETag still between watch events."""
    if t is None:
        return None
    at = t if isinstance(t, datetime) else datetime.fromtimestamp(t, tz=timezone.utc)
    return at.astimezone(timezone.utc).replace(second=0, microsecond=0)


def _group_by(raw: str) -> list[str]:
    keys = [k.strip() for k in raw.split(",") if k.strip()]
    bad = [k for k in keys if k not in GROUP_KEYS and not LABEL_KEY.fullmatch(k)]
    if not keys or len(keys) > MAX_GROUP_KEYS or bad or len(set(keys)) != len(keys):
        raise Problem.unprocessable("validation-failed", f"groupBy is 1 to {MAX_GROUP_KEYS} distinct keys of "
                                                         f"{list(GROUP_KEYS)} or label:<key>, not {raw!r}")
    return keys


def _key_value(st: ClusterState, key: str) -> str | None:
    p = st.policy
    if key == "environment":
        return p.environment if p else None
    labels = (p.labels if p else {}) or {}
    value = labels.get(key.removeprefix("label:") if key.startswith("label:") else key)
    return str(value) if value is not None else None


def snapshot_state(c: AppContext, latest: Latest | None, now: datetime) -> dict[str, Any]:
    """A cluster's snapshot freshness, as placement reads it (core/placement.py, the stale-data and partial-data filters)."""
    limit = c.capacity.stale_after_seconds
    if latest is None or latest.taken_at is None:
        return {"state": "none", "takenAt": None, "source": None, "detail": "no snapshot yet"}
    at = latest.complete_at
    fresh = at is not None and (now - at).total_seconds() <= limit
    if not fresh and latest.detail:
        return {"state": "incomplete", "takenAt": at, "source": latest.source, "detail": latest.detail}
    if not fresh:
        when = f"{int((now - at).total_seconds() // 60)} min old" if at else "none complete"
        return {"state": "stale", "takenAt": at, "source": latest.source,
                "detail": f"newest complete snapshot {when}, limit {limit // 60} min"}
    return {"state": "ok", "takenAt": at, "source": latest.source, "detail": None}


def cluster_view(c: AppContext, st: ClusterState, env: str, latest: Latest | None = None,
                 now: datetime | None = None) -> dict[str, Any]:
    """One cluster's figures and its named state. Each figure that is not known is null. The newest complete snapshot gives
    the requests and the use, where it measured them (#21)."""
    p = st.policy
    es = c.capacity.for_cluster(env, p.placement if p else None)
    simulated = {r: qty(p.simulated_capacity[r]) for r in RESOURCES} if p and p.simulated_capacity else None
    view: dict[str, Any] = {"clusterId": st.cluster_id, "env": env, "region": _key_value(st, "region"),
                            "writes": bool(p and p.writes), "state": "ok", "stateDetail": None, "asOf": None, "basis": None,
                            "nodesState": "ok", "nodesDetail": None, "nodes": None, "zones": None, "managedNamespaces": None,
                            "scopedQuotas": None, "status": None, "boundBy": None, "history": None}

    # The nodes: the cluster's allocatable, zones and counts.
    nodes = st.nodes                                  # once: the registry may clear or replace it while this view is built
    snap = nodes.snapshot() if st.status == "connected" and nodes is not None else None
    if st.status != "connected":
        nodes_state, nodes_detail = st.not_connected()
        view.update(nodesState=nodes_state, nodesDetail=nodes_detail)
    elif snap is None:
        view.update(nodesState="loading", nodesDetail="the node watch has not started")
    else:
        view.update(nodesState=snap.state, nodesDetail=snap.detail)
        if snap.known:
            view.update(nodes={"total": snap.total, "counted": snap.counted, "notReady": snap.not_ready,
                               "cordoned": snap.cordoned, "tainted": snap.tainted}, zones=list(snap.zones or ()))
    allocatable = {"cpu": snap.cpu, "memory": snap.memory} if snap is not None and snap.known else None
    sized_by_nodes = bool(allocatable and snap and snap.counted and all(allocatable[r] > 0 for r in RESOURCES))
    basis = "simulated" if simulated else "allocatable" if sized_by_nodes else None

    # The committed quota, behind the plan's own gates.
    totals, as_of = None, None
    if st.status != "connected":
        (state, detail), as_of = st.not_connected(), st.status_since
    else:
        read = read_snapshot_quotas(st)
        state, detail, totals, as_of = read.state, read.detail, read.totals, read.last_good
        if state in ("ok", "stale") and basis is None:
            if view["nodesState"] == "loading":
                state, detail = "loading", "the nodes are being listed: the cluster has no simulatedCapacity"
            else:
                why = view["nodesDetail"] or "no node counts toward allocatable"
                state, detail = "no-size", f"no simulatedCapacity in clusters.yaml, and the nodes' allocatable is not known: {why}"
        elif state == "ok" and basis == "allocatable" and snap is not None and snap.state == "stale":
            state, detail = "stale", snap.detail
        if basis == "allocatable" and snap is not None and snap.as_of is not None and as_of is not None:
            as_of = min(_minute(as_of), _minute(snap.as_of))                  # the older of the two reads
    view.update(state=state, stateDetail=None if state == "ok" else detail, asOf=_minute(as_of), basis=basis)
    if totals is not None:
        view.update(managedNamespaces=totals.namespaces, scopedQuotas=totals.scoped_quotas)

    for r in RESOURCES:
        view[r] = resource_figures(r, committed=totals.committed[r] if totals else None,
                                   quota_used=totals.quota_used(r) if totals else None,
                                   used_missing=totals.used_missing[r] if totals else None,
                                   simulated=simulated[r] if simulated else None,
                                   allocatable=allocatable[r] if allocatable else None, basis=basis, env=es)
    row = (latest.rows.get("cluster") if latest is not None else None)
    for r in RESOURCES:
        measured = (getattr(row, r) or {}) if row is not None else {}
        for key in ("requested", "usedAvg", "usedPeak"):
            v = measured.get(key)
            view[r][key] = None if v is None else int(round(v * 1000)) if r == "cpu" else int(v)
    view["snapshot"] = snapshot_state(c, latest, now or datetime.now(timezone.utc))
    view["status"] = worst(view[r]["status"] for r in RESOURCES)
    view["boundBy"] = bound_by(view["cpu"]["commitment"], view["memory"]["commitment"])
    return view


def groups_of(clusters: list[dict[str, Any]], states: dict[str, ClusterState], keys: list[str]) -> list[dict[str, Any]]:
    """The groups, each over the clusters in scope that share its key values. A cluster whose state is not ok, or that takes no
    writes, is left out of the figures with the reason, and counted in `matching`."""
    grouped: dict[tuple[str | None, ...], list[dict[str, Any]]] = {}
    for view in clusters:
        grouped.setdefault(tuple(_key_value(states[view["clusterId"]], k) for k in keys), []).append(view)
    out = []
    for key, members in grouped.items():
        included, excluded = [], []
        for v in members:
            reason = v["state"] if v["state"] != "ok" else None if v["writes"] else "not-writable"
            if reason is None:
                included.append(v)
            else:
                excluded.append({"clusterId": v["clusterId"], "reason": reason, "asOf": v["asOf"]})
        out.append({"key": dict(zip(keys, key)), "name": " · ".join(k if k is not None else "—" for k in key),
                    "clusterIds": [v["clusterId"] for v in members], "matching": len(members), "included": len(included),
                    "coverage": round(len(included) / len(members), 4), "excluded": excluded, **group_figures(included)})
    return sorted(out, key=lambda g: g["name"])


def _targets(c: AppContext, envs: list[str]) -> list[dict[str, Any]]:
    out = []
    for env in envs:
        es = c.capacity.env(env)
        out.append({"env": env, "overcommit": {r: float(es.overcommit[r]) for r in RESOURCES},
                    "overcommitDefault": es.overcommit_default,
                    "commitment": {"warn": float(es.warn), "critical": float(es.critical)}})
    return out


@router.read("/capacity", summary="Get cluster capacity by group",
             returns="The capacity of each cluster in the caller's environments, grouped as asked, with each cluster's"
                     " targets and snapshot state.",
             permission="capacity:read", response_model=CapacityPage,
             problems=["validation-failed", "environment-not-served", "environment-forbidden", "cluster-not-found"],
             **CONDITIONAL_READ)
def capacity(request: Request, group_by: GroupBy = "region,environment", env: EnvFilter = None,
             cluster_id: ClusterFilter = None, who: Identity = Depends(require("capacity:read")),
             c: AppContext = Depends(ctx)) -> Response:
    """Each cluster of the environments where the caller holds capacity:read: what cmapi's ResourceQuotas commit against the
    cluster's size times the environment's overcommit, with the size's basis (`simulated` from clusters.yaml, or the nodes'
    `allocatable`), the nodes, the zones and a named state. Then the groups by `groupBy`, whose figures are recomputed from the
    included clusters: summed commitments, headroom floored at 0 per cluster, and the largest single placement.

    Read from each cluster's watch, never from the cluster at request time. A figure that is not known is null, never 0. The
    answer carries a strong ETag; If-None-Match answers 304, and an If-Match that does not list it answers 412."""
    keys = _group_by(group_by)
    if env is not None:
        if env not in c.cfg.allowed_environments:
            raise environment_not_served(c.cfg, env)
        c.cfg.roles.require(who, "capacity:read", env)
    envs = sorted(e for e in c.cfg.allowed_environments if c.cfg.roles.allowed(who, "capacity:read", e))
    if cluster_id is not None:
        known = c.registry.clusters.get(cluster_id)
        if known is None or known.environment not in envs:
            # The same answer for a cluster that does not exist and one outside the caller's scope: no existence leak.
            raise Problem(404, "cluster-not-found", f"Unknown cluster {cluster_id}")
    in_scope: dict[str, ClusterState] = {}
    hidden = 0
    for st in sorted(c.registry.snapshots(), key=lambda s: s.cluster_id):
        cenv = st.environment
        if cenv is None:
            continue                                     # no clusters.yaml entry: no environment to scope it by
        if cenv not in envs:
            hidden += 1
            continue
        if (env or cenv) == cenv and (cluster_id or st.cluster_id) == st.cluster_id:
            in_scope[st.cluster_id] = st
    with c.db.session() as s:
        latest = SnapshotRepo(s).latest(in_scope)
    now = datetime.now(timezone.utc)
    clusters = [cluster_view(c, st, st.environment or "", latest.get(st.cluster_id), now) for st in in_scope.values()]
    for v in clusters:
        if v["snapshot"]["takenAt"] is not None:
            v["snapshot"]["takenAt"] = _minute(v["snapshot"]["takenAt"])
    measured = () if c.usage.configured else ("requested", "usedAvg", "usedPeak")
    body = {"source": "live", "snapshotState": "stored", "snapshotIntervalSeconds": c.capacity.snapshot_seconds,
            "staleAfterSeconds": c.capacity.stale_after_seconds, "notMeasured": [*measured, *NOT_MEASURED], "groupBy": keys,
            "hiddenClusters": hidden, "targets": _targets(c, envs), "groups": groups_of(clusters, in_scope, keys),
            "clusters": clusters}
    data = CapacityPage.model_validate(body).model_dump_json().encode()
    etag = etag_of(data)
    # private: the bytes depend on the caller's scope (RFC 9111, 5.2.2.7); no-cache: revalidated before each reuse (5.2.2.4).
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if not_modified(request.headers, etag):
        return Response(status_code=304, headers=headers)
    return Response(data, media_type="application/json", headers=headers)



# --------------------------------------------------------------------------- one cluster's snapshots (#21)

def _scoped_cluster(c: AppContext, who: Identity, cluster_id: str, permission: str = "capacity:read") -> ClusterState:
    """The cluster when the caller holds `permission` in its environment. The same 404 for an unknown cluster and one
    outside the caller's scope, so the scope leaks no cluster's existence (docs/14)."""
    st = c.registry.clusters.get(cluster_id)
    env = st.environment if st is not None else None
    if env is None or env not in c.cfg.allowed_environments or not c.cfg.roles.allowed(who, permission, env):
        raise Problem(404, "cluster-not-found", f"Unknown cluster {cluster_id}")
    return st


def _amount(resource: str, v: Any) -> int | None:
    return None if v is None else int(round(v * 1000)) if resource == "cpu" else int(v)


@router.read("/clusters/{cluster_id}/capacity", summary="Get a cluster's capacity snapshot",
             returns="The cluster's newest complete capacity snapshot: the whole cluster, each zone and each node role, with "
                     "its freshness as placement reads it.",
             permission="capacity:read", response_model=ClusterSnapshot, problems=["cluster-not-found"])
def cluster_capacity(cluster_id: ClusterId, who: Identity = Depends(require("capacity:read")),
                     c: AppContext = Depends(ctx)) -> dict[str, Any]:
    """The stored rows of the cluster's newest complete snapshot (docs/02, "Cluster snapshots"): one for the cluster, one per
    zone and one per node role, each with CPU in millicores and memory in bytes. A figure that the snapshot did not measure is
    null, never 0: with capacity.yaml `usage.source: none` the requests, limits and use are null. The worker stores a
    snapshot every capacity.yaml `snapshotInterval`; `snapshot.state` says whether placement can use it.

    Gateway scope (docs/02, "Reached only through cmapi"): capacity:read in the cluster's environment. A cluster outside the
    caller's environments answers 404 `cluster-not-found`, as an unknown one does."""
    st = _scoped_cluster(c, who, cluster_id)
    with c.db.session() as s:
        latest = SnapshotRepo(s).latest([cluster_id])[cluster_id]
        scopes = [{"scope": row.scope,
                   **{r: {"unit": "millicores" if r == "cpu" else "bytes",
                          **{k: _amount(r, (getattr(row, r) or {}).get(k))
                             for k in ("capacity", "allocatable", "requested", "limits", "usedAvg", "usedPeak",
                                       "quotaCommitted")}}
                      for r in RESOURCES},
                   "pods": dict(row.pods), "nodes": dict(row.nodes)}
                  for row in sorted(latest.rows.values(), key=lambda r: (r.scope != "cluster", r.scope))]
    return {"clusterId": cluster_id, "env": st.environment, "intervalSeconds": c.capacity.snapshot_seconds,
            "staleAfterSeconds": c.capacity.stale_after_seconds,
            "snapshot": snapshot_state(c, latest, datetime.now(timezone.utc)), "scopes": scopes}


@router.write("/clusters/{cluster_id}/capacity/snapshots:run", summary="Run a cluster's capacity snapshot now",
              permission="operations:run", response_model=SnapshotRun, status_code=202,
              returns="The run is queued: the worker writes the cluster's snapshot of the current interval again.",
              problems=["cluster-not-found", "plugin-disabled"])
def run_snapshot(cluster_id: ClusterId, who: Identity = Depends(require("operations:run")),
                 c: AppContext = Depends(ctx)) -> dict[str, Any]:
    """Queues a snapshot of the cluster now, outside the schedule (docs/02, "POST .../capacity/snapshots:run ... Run now
    (operations:run)"): the worker writes the rows of the current interval again. Needs operations:run in the cluster's
    environment; a cluster outside it answers 404 `cluster-not-found`. plugins.yaml can stop it in an environment: 422
    `plugin-disabled`, after the permission check."""
    st = _scoped_cluster(c, who, cluster_id, "operations:run")
    c.pipeline.check_plugin_offered("capacity", st.environment)
    with c.db.session() as s:
        job = JobRepo(s).enqueue("capacity_snapshot", cluster_id=cluster_id,
                                 payload={"kind": f"run:{cluster_id}", "clusterId": cluster_id})
    return {"clusterId": cluster_id, "queued": job is not None}


# --------------------------------------------------------------------------- placement (#21, #303)

@router.write("/capacity:place", summary="Place a new namespace: rank the clusters and hold the first",
              permission="capacity:read", response_model=PlacementResult, status_code=201, dry_run_model=PlacementResult,
              returns="The placement that holds the first cluster for 15 minutes (created), and the clusters ranked for the "
                      "namespace.",
              problems=["validation-failed", "environment-not-served", "environment-forbidden", "plugin-disabled",
                        "policy-violation", "no-placement"])
def place(body: PlacementRequest, dry_run: DryRun = False, who: Identity = Depends(require("capacity:read")),
          c: AppContext = Depends(ctx)) -> Any:
    """Ranks every cluster of the environment for a namespace of this tier, and holds the first that still fits for 15 minutes
    (placement.yaml `reservation`): 201 with its `placementId`. The create then sends `placementId`, which turns the hold into the request's own
    (docs/02, "Placement"). `dryRun=true` ranks and holds nothing: the portal's preview.

    Each cluster is either ranked, best first, or excluded with a named reason: not connected, not writable, placement disabled,
    outside the region, zones or clusterSelector, stale or partial snapshot data, no size, maxNamespaces reached, no CPU or
    memory headroom after committed quota and active reservations, and in prod no headroom after losing its largest zone. CPU
    and memory are checked separately. Nothing calls Thanos: the facts are the stored snapshots, the watch of each cluster and
    the active holds.

    Ranking needs capacity:read in the environment; the hold needs namespaces:create there too. A team holds at most 3 active
    placements in an environment: a fourth is 429 rate-limited until one is claimed or lapses. When no cluster can be held,
    422 `no-placement` lists every exclusion. plugins.yaml can stop placement in an environment: 422 `plugin-disabled`, the dry
    run too, after the permission check."""
    raw = body.model_dump(by_alias=True, exclude_none=True)
    env = body.environment
    if env not in c.cfg.allowed_environments:
        raise environment_not_served(c.cfg, env)
    c.cfg.roles.require(who, "capacity:read", env)
    if not dry_run:
        c.cfg.roles.require(who, "namespaces:create", env)
    c.pipeline.check_plugin_offered("capacity", env)            # after the permission, as each write (docs/02, plugins.yaml)
    ask = placing.ask_of(c, raw)
    ranked, excluded, row, now = placing.place(c, ask, c.placement, reserve=not dry_run, placed_by=who.username)
    result = PlacementResult.model_validate(placing.view(ask, raw, ranked, excluded, row, now)).model_dump(by_alias=True,
                                                                                                         mode="json")
    # 201: the hold is a reservation made by this call (RFC 9110, 15.3.2); the dry run makes none, so it is a 200.
    return JSONResponse(result, status_code=200 if dry_run else 201)


# --------------------------------------------------------------------------- capacity over time (#27)

From = Annotated[datetime | None, Query(alias="from", examples=["2026-11-20T00:00:00Z"],
                                        description="The start of the span, an RFC 3339 time. Default: 7 days before `to`")]
To = Annotated[datetime | None, Query(examples=["2026-11-27T00:00:00Z"],
                                      description="The end of the span, an RFC 3339 time. Default: now")]
Resolution = Annotated[Literal["interval", "1h", "1d"], Query(
    examples=["1h"], description="The width of each point: `interval` (each stored snapshot), `1h` or `1d`. The span is at most "
                                 "31 days at `interval`, 93 at `1h` and 395 at `1d`, else 422 `validation-failed`")]
FleetResolution = Annotated[Literal["1h", "1d"], Query(examples=["1d"], description="The width of each point: `1h` or `1d`")]
Scope = Annotated[str, Query(examples=["cluster"],
                             description="`cluster`, `zone:<name>` or `role:<worker|infra|master>`; another value is 422 "
                                         "`validation-failed`")]
Selector = Annotated[str | None, Query(alias="clusterSelector", examples=["region=us-central"],
                                       description="Only the clusters whose clusters.yaml labels match every `key=value`, "
                                                   "comma-separated; `environment=<env>` matches the environment. Another "
                                                   "form is 422 `validation-failed`")]
SCOPE = re.compile(r"^(cluster|zone:[a-z0-9]([-a-z0-9.]{0,61}[a-z0-9])?|role:(worker|infra|master))$")
SELECTOR_TERM = re.compile(r"^([A-Za-z0-9]([-A-Za-z0-9_./]{0,251}[A-Za-z0-9])?)=([A-Za-z0-9]([-A-Za-z0-9_.]{0,61}[A-Za-z0-9])?)?$")
DEFAULT_SPAN = timedelta(days=7)


def _span(from_: datetime | None, to: datetime | None, resolution: str) -> tuple[datetime, datetime]:
    """The span asked, in UTC, checked against the resolution's longest span."""
    end = (to or datetime.now(timezone.utc))
    end = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
    start = from_ or end - DEFAULT_SPAN
    start = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
    if start >= end:
        raise Problem.unprocessable("validation-failed", f"from ({start.isoformat()}) must be before to ({end.isoformat()})")
    if end - start > history.MAX_SPAN[resolution]:
        raise Problem.unprocessable("validation-failed", f"At resolution {resolution} the span is at most "
                                                         f"{history.MAX_SPAN[resolution].days} days")
    return start, end


def _selector(raw: str | None) -> dict[str, str]:
    if raw is None:
        return {}
    terms = [t.strip() for t in raw.split(",") if t.strip()]
    if not terms or not all(SELECTOR_TERM.fullmatch(t) for t in terms):
        raise Problem.unprocessable("validation-failed", f"clusterSelector is key=value terms, comma-separated, not {raw!r}")
    return dict(t.split("=", 1) for t in terms)


def _selected(st: ClusterState, wanted: dict[str, str]) -> bool:
    return all(_key_value(st, k if k == "environment" else f"label:{k}") == v for k, v in wanted.items())


def _fleet_scope(c: AppContext, who: Identity, env: str | None, cluster_id: str | None,
                 selector: dict[str, str] | None = None) -> tuple[dict[str, ClusterState], int]:
    """The clusters of the environments where the caller holds capacity:read, filtered, and how many others were left out
    unnamed: GET /api/v1/capacity's scope (docs/02, "Scope"), shared by the fleet history and the forecast."""
    if env is not None:
        if env not in c.cfg.allowed_environments:
            raise environment_not_served(c.cfg, env)
        c.cfg.roles.require(who, "capacity:read", env)
    envs = sorted(e for e in c.cfg.allowed_environments if c.cfg.roles.allowed(who, "capacity:read", e))
    if cluster_id is not None:
        known = c.registry.clusters.get(cluster_id)
        if known is None or known.environment not in envs:
            raise Problem(404, "cluster-not-found", f"Unknown cluster {cluster_id}")
    in_scope: dict[str, ClusterState] = {}
    hidden = 0
    for st in sorted(c.registry.snapshots(), key=lambda s: s.cluster_id):
        cenv = st.environment
        if cenv is None:
            continue
        if cenv not in envs:
            hidden += 1
            continue
        if (env or cenv) == cenv and (cluster_id or st.cluster_id) == st.cluster_id and _selected(st, selector or {}):
            in_scope[st.cluster_id] = st
    return in_scope, hidden


def _size(c: AppContext, st: ClusterState) -> history.Size:
    p = st.policy
    es = c.capacity.for_cluster(st.environment or "", p.placement if p else None)
    simulated = {r: qty(p.simulated_capacity[r]) for r in RESOURCES} if p and p.simulated_capacity else None
    return history.Size(simulated, es.overcommit)


@router.read("/clusters/{cluster_id}/capacity/history", summary="Get a cluster's capacity history",
             returns="The cluster's stored snapshots of one scope over the span, one point per bucket, each figure null where "
                     "it was not measured.",
             permission="capacity:read", response_model=ClusterCapacityHistory,
             problems=["cluster-not-found", "validation-failed"])
def cluster_capacity_history(cluster_id: ClusterId, from_: From = None, to: To = None, scope: Scope = "cluster",
                             resolution: Resolution = "1h", who: Identity = Depends(require("capacity:read")),
                             c: AppContext = Depends(ctx)) -> dict[str, Any]:
    """The time series of one scope of the cluster's stored snapshots (docs/02, "Endpoints": "Time series of the same
    fields"): the whole cluster, a zone or a node role. At `1h` and `1d` each point is a bucket: the figures are their means
    over the bucket's complete snapshots, the peak its highest, and `samples` against `expected` shows what is missing. A
    bucket with no complete snapshot has null figures and the reason; a bucket with no snapshot at all is not listed. The
    commitment is the cluster row's committed quota over the cluster's size × overcommit, the Capacity tab's arithmetic.

    Gateway scope (docs/02): capacity:read in the cluster's environment; another cluster answers 404 `cluster-not-found`."""
    st = _scoped_cluster(c, who, cluster_id)
    if not SCOPE.fullmatch(scope):
        raise Problem.unprocessable("validation-failed", f"scope is cluster, zone:<name> or role:<worker|infra|master>, "
                                                         f"not {scope!r}")
    start, end = _span(from_, to, resolution)
    with c.db.session() as s:
        rows = SnapshotRepo(s).history(cluster_id, scope, start, end)
        points = history.bucket(rows, resolution, _size(c, st) if scope == "cluster" else None)
    return {"clusterId": cluster_id, "env": st.environment, "scope": scope, "resolution": resolution, "from": start,
            "to": end, "intervalSeconds": c.capacity.snapshot_seconds, "points": [history.api_point(p) for p in points]}


def _fleet_points(c: AppContext, states: dict[str, ClusterState], start: datetime, end: datetime,
                  resolution: str) -> dict[str, list[dict[str, Any]]]:
    with c.db.session() as s:
        repo = SnapshotRepo(s)
        return {cid: history.bucket(repo.history(cid, "cluster", start, end), resolution, _size(c, st))
                for cid, st in states.items()}


def _groups(states: dict[str, ClusterState], keys: list[str]) -> dict[tuple[str | None, ...], list[str]]:
    out: dict[tuple[str | None, ...], list[str]] = {}
    for cid, st in states.items():
        out.setdefault(tuple(_key_value(st, k) for k in keys), []).append(cid)
    return out


def _group_name(key: tuple[str | None, ...]) -> str:
    return " · ".join(k if k is not None else "—" for k in key)


@router.read("/capacity/history", summary="Get fleet capacity history by group",
             returns="The groups of clusters in the caller's environments, each with one point per bucket over the span.",
             permission="capacity:read", response_model=FleetCapacityHistory,
             problems=["validation-failed", "environment-not-served", "environment-forbidden", "cluster-not-found"])
def fleet_capacity_history(group_by: GroupBy = "region,environment", env: EnvFilter = None, cluster_id: ClusterFilter = None,
                           cluster_selector: Selector = None, from_: From = None, to: To = None,
                           resolution: FleetResolution = "1d", who: Identity = Depends(require("capacity:read")),
                           c: AppContext = Depends(ctx)) -> dict[str, Any]:
    """Fleet aggregates over time (docs/02, "Endpoints"), by the groups of `GET /api/v1/capacity`, with docs/02's
    "Aggregation rules": in each bucket the additive figures are summed over the clusters that have a complete snapshot in
    it, the commitment and utilisation are recomputed from the sums, headroom is each cluster's floored at 0 and summed, and
    the peak is an upper bound (`coincidentPeakUpper`). A cluster with no complete snapshot in a bucket is left out of that
    bucket and named in `excluded`; `coverage` says how much of the group a point holds, so a partial group is never read as
    a smaller one. A figure that any included cluster did not measure is null."""
    keys = _group_by(group_by)
    states, hidden = _fleet_scope(c, who, env, cluster_id, _selector(cluster_selector))
    start, end = _span(from_, to, resolution)
    points = _fleet_points(c, states, start, end, resolution)
    groups = []
    for key, members in sorted(_groups(states, keys).items(), key=lambda kv: _group_name(kv[0])):
        series = history.group_series({cid: points[cid] for cid in members})
        groups.append({"key": dict(zip(keys, key)), "name": _group_name(key), "clusterIds": sorted(members),
                       "points": [{**{k: v for k, v in p.items() if k not in RESOURCES},
                                   **{r: _fleet_resource(r, p[r]) for r in RESOURCES}} for p in series]})
    return {"groupBy": keys, "resolution": resolution, "from": start, "to": end, "hiddenClusters": hidden, "groups": groups}


def _fleet_resource(resource: str, f: dict[str, Any] | None) -> dict[str, Any] | None:
    return history.api_resource(resource, f)


@router.read("/capacity/forecast", summary="Get the capacity forecast by group",
             returns="Per group and resource: the 90-day trend of its commitment and the days until it reaches its targets.",
             permission="capacity:read", response_model=CapacityForecast,
             problems=["validation-failed", "environment-not-served", "environment-forbidden", "cluster-not-found"])
def capacity_forecast(group_by: GroupBy = "environment", env: EnvFilter = None, cluster_id: ClusterFilter = None,
                      cluster_selector: Selector = None, who: Identity = Depends(require("capacity:read")),
                      c: AppContext = Depends(ctx)) -> dict[str, Any]:
    """docs/02: "Days until each group's commitment crosses its target, from a 90-day trend", and "fits a linear trend to 90
    days of capacity_snapshots for quota committed and requested ... It returns insufficient-history until 30 days of
    snapshots exist." Each group's daily commitment (summed committed ÷ summed limit) over the last 90 days is fitted by
    ordinary least squares, on the days when every cluster of the group has a complete snapshot; the targets are capacity.yaml
    `targets.commitment` of the group's environments, the strictest when it has several. `daysToWarn` and `daysToCritical`
    are 0 when the trend is already there and null when it is not rising. The requests (requested ÷ allocatable) are given as
    a trend beside it, where a usage source measured them."""
    keys = _group_by(group_by)
    states, hidden = _fleet_scope(c, who, env, cluster_id, _selector(cluster_selector))
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=history.FORECAST_DAYS)
    points = _fleet_points(c, states, start, now, "1d")
    groups = []
    for key, members in sorted(_groups(states, keys).items(), key=lambda kv: _group_name(kv[0])):
        envs = {states[cid].environment or "" for cid in members}
        targets = {"warn": min(float(c.capacity.env(e).warn) for e in envs),
                   "critical": min(float(c.capacity.env(e).critical) for e in envs)}
        daily = history.group_series({cid: points[cid] for cid in members})
        groups.append({"key": dict(zip(keys, key)), "name": _group_name(key), "clusterIds": sorted(members),
                       **history.forecast(daily, now.date(), targets)})
    return {"asOf": now.date(), "windowDays": history.FORECAST_DAYS, "minHistoryDays": history.MIN_HISTORY_DAYS,
            "groupBy": keys, "hiddenClusters": hidden, "groups": groups}


# --------------------------------------------------------------------------- the capacity check (#27)

@router.read("/capacity:check", method="POST", summary="Check whether a size fits a cluster",
             returns="The plan's own capacity check for the size on the cluster: fits, warn, exceeded or unknown, with the "
                     "commitment after it.",
             permission="capacity:read", response_model=CapacityCheck,
             problems=["cluster-not-found", "validation-failed", "object-not-found"])
def capacity_check(body: CapacityCheckRequest, who: Identity = Depends(require("capacity:read")),
                   c: AppContext = Depends(ctx)) -> dict[str, Any]:
    """The capacity check that every plan makes (docs/02, "The quota and namespace planners call capacity.check() through
    core"), asked on its own and changing nothing: no request, no hold. The size is the tier's quota of the cluster's
    environment, or custom values with `tier: custom`, its binding `requests.cpu` and `requests.memory`. The check counts the
    cluster's committed quota and the holds of open requests and placements, against its size × overcommit (`status` as a plan
    reads it: `exceeded` means a resource is over its limit, and a plan is 422 `capacity-exceeded`
    only when it raises that resource, #1223). The answer is 200 whatever the status.

    With `namespace`, only the increase over what that namespace commits on the cluster now counts, and its own hold is left
    out. A namespace commits the smallest hard value of its managed, unscoped quotas, where `cpu` is the same resource as
    `requests.cpu`, and `memory` as `requests.memory`. A quota that cmapi cannot read counts at the namespace's live requests.
    A quota change's plan sizes its increase over the quota that Git holds, so its answer differs from this one while Git and
    the cluster differ. While `status` is `unknown`, no increase was sized, and `asked` is the whole size.

    Needs capacity:read in the cluster's environment; another cluster answers 404 `cluster-not-found`. A size the tier
    catalog refuses is 422 `validation-failed`; a `namespace` that the cluster does not have is 404 `object-not-found`."""
    st = _scoped_cluster(c, who, body.cluster_id)
    env = st.environment or ""
    try:
        hard = binding_hard(c.cfg.tiers.quota_for(env, body.tier or "small", body.quota))
    except TierError as exc:
        raise Problem.unprocessable("validation-failed", str(exc)[:300]) from exc
    asked = {r: qty(hard.get(f"requests.{r}", "0")) for r in RESOURCES}
    if body.namespace is None:
        cap = c.pipeline.capacity.check(body.cluster_id, env, float(asked["cpu"]), float(asked["memory"]))
    else:
        cache = st.cache                    # once: the registry clears it when the cluster drops (#402)
        if not is_label(body.namespace) or cache is None or cache.namespace(body.namespace) is None:
            raise Problem(404, "object-not-found", f"{body.namespace} is not on {body.cluster_id}")
        # The check sizes the increase itself, over what the namespace commits in the ledger snapshot that it sums (#1180).
        cap = c.pipeline.capacity.check(body.cluster_id, env, 0, 0, namespace=body.namespace, target=asked)
    # A check that answers unknown sized no increase, and one without `namespace` has none to size: the whole size is shown.
    increase = cap.increase if cap.increase is not None else asked
    detail = dict(cap.detail)
    ratios = {r: float(detail[r]) for r in RESOURCES if r in detail}
    reserved = detail.get("reserved")
    return {"clusterId": body.cluster_id, "environment": env, "namespace": body.namespace, "status": cap.status,
            "fresh": cap.fresh, "bindingResource": cap.binding_resource, "commitment": ratios or None,
            "reserved": {"cpu": int(round(float(reserved["cpu"]) * 1000)), "memory": int(reserved["memory"])}
            if reserved else None,
            # Rounded up, as a hold is (capacity_backend._ceil): an increase under one millicore was counted, so it is not 0.
            "asked": {"cpu": math.ceil(increase["cpu"] * 1000), "memory": math.ceil(increase["memory"])},
            "source": detail.get("source"), "reason": detail.get("reason") if cap.status == "unknown" else None}


# --------------------------------------------------------------------------- usage and analysis (#27, #29)

def _namespace_known(c: AppContext, st: ClusterState, ns: str, stored: bool = False) -> dict[str, Any] | None:
    """The managed namespace from the cluster's watch: 404 object-not-found when the watch does not hold it as managed, unless
    `stored` (the sweep judged it, so its analysis is answered from the database)."""
    obj = st.cache.namespace(ns) if is_label(ns) and st.cache is not None else None
    managed = obj is not None and ((obj.get("metadata") or {}).get("labels") or {}).get("cmapi.net/managed") == "true"
    if not managed and not stored:
        raise Problem(404, "object-not-found", f"{ns} is not a managed namespace on {st.cluster_id}")
    return obj if managed else None


def _quota_of(st: ClusterState, ns: str) -> QuotaNow:
    cache = st.cache                    # once: the registry clears it when the cluster drops (#402)
    return quota_now(cache).get(ns, NO_QUOTA) if cache is not None else NO_QUOTA


def _shadow(c: AppContext, who: Identity, st: ClusterState, first: date | None) -> tuple[date | None, bool]:
    """The end of the cluster's shadow period while it lasts, and whether this caller must not see its verdicts (docs/03:
    "verdicts and recommendations run for 30 days before teams see them, and platform leads review the top 20")."""
    until = shadow_until(first, c.analysis.shadow_days)
    return until, until is not None and not c.cfg.roles.allowed(who, LEAD_PERMISSION, st.environment or "")


@router.read("/clusters/{cluster_id}/namespaces/{ns}/usage", summary="Get a namespace's live usage",
             returns="The namespace's usage over the window, read live from Thanos and cached 10 minutes, with its requests, "
                     "limits and quota now.",
             permission="capacity:read", response_model=NamespaceUsageWindow,
             problems=["cluster-not-found", "object-not-found", "validation-failed"])
def namespace_usage(cluster_id: ClusterId, ns: NamespaceName,
                    window: Annotated[Literal["1d", "7d", "14d"], Query(examples=["14d"],
                                                                         description="The window: 1d, 7d or 14d")] = "14d",
                    who: Identity = Depends(require("capacity:read")), c: AppContext = Depends(ctx)) -> dict[str, Any]:
    """Live usage, requests, limits and coverage (docs/03, "Data model and API"): now, the mean, p95 and peak over the window
    in 5-minute steps, the live pods' requests and limits, and the quota from the API's watch. Read from the cluster's Thanos
    Querier at one instant, partial_response=false and deduplication on, with a 10-second timeout, and cached 10 minutes
    (docs/02). Missing is never zero: `state` is `insufficient-data` with no usage source or under 80% of the window's steps,
    and `unavailable` when Thanos did not answer; the usage figures are then null. A quota that cmapi cannot read is named in
    `problems`, and the usage figures stand.

    Needs capacity:read in the cluster's environment; another cluster answers 404 `cluster-not-found`, and a namespace that
    the cluster's watch does not hold as managed 404 `object-not-found`."""
    st = _scoped_cluster(c, who, cluster_id)
    _namespace_known(c, st, ns)
    u = c.usage.window(cluster_id, ns, window)
    quota = _quota_of(st, ns)
    figures = {}
    for r in RESOURCES:
        f = u.cpu if r == "cpu" else u.memory
        ok = u.state == "ok" and f is not None
        figures[r] = {"now": _amount(r, f.now) if ok else None, "mean": _amount(r, f.mean) if ok else None,
                      "p95": _amount(r, f.p95) if ok else None, "peak": _amount(r, f.peak) if ok else None,
                      "requested": _amount(r, f.requested) if ok else None, "limits": _amount(r, f.limits) if ok else None,
                      "quota": _amount(r, quota.quotas.get(r)), "quotaUsed": _amount(r, quota.requests.get(r))}
    return {"clusterId": cluster_id, "namespace": ns, "environment": st.environment, "window": window, "state": u.state,
            "reason": u.reason, "coverage": u.coverage, "evaluatedAt": u.evaluated_at, **figures,
            "problems": [{"code": "quantity-unreadable", "detail": why} for why in quota.unread.values()]}


def _verdict_views(verdicts: list[Verdict]) -> list[dict[str, Any]]:
    return [{"resource": v.resource, "verdict": v.verdict, "kind": v.kind, "reason": v.reason,
             "evidence": {k: val for k, val in v.evidence.items() if k != "reason"}} for v in verdicts]


def _headline_view(verdicts: list[Verdict]) -> dict[str, Any] | None:
    if not verdicts:
        return None
    h = headline(verdicts)
    return {"verdict": h.verdict, "kind": h.kind, "resources": list(h.resources), "reason": h.reason}


NOT_MEASURED_ANALYSIS = ["workloads", "no-quota", "requests-undersized", "cpu-throttled", "memory-limit-risk", "zone-skew"]


@router.read("/clusters/{cluster_id}/namespaces/{ns}/analysis", summary="Get a namespace's usage analysis",
             returns="The namespace's verdicts with their evidence and its recommendation, from the latest daily sweep, or "
                     "judged live with `live=true`.",
             permission="capacity:read", response_model=NamespaceAnalysis,
             problems=["cluster-not-found", "object-not-found"])
def namespace_analysis(cluster_id: ClusterId, ns: NamespaceName,
                       live: Annotated[bool, Query(examples=[False], description="With `true`, the namespace is judged now "
                                                                                 "from Thanos, the read a quota change's plan "
                                                                                 "makes (cached 10 minutes); nothing is "
                                                                                 "stored")] = False,
                       who: Identity = Depends(require("capacity:read")), c: AppContext = Depends(ctx)) -> dict[str, Any]:
    """docs/03: "Verdicts with evidence, the latest recommendation, the top workloads; ?live=true re-reads the namespace from
    Thanos". Each verdict carries the numbers and the threshold that produced it. The recommendation is the open one, else
    the newest of any state. The workloads holding the most slack, and five of docs/03's verdicts, are not measured by this
    build: `notMeasured` names them. A resource whose quota cmapi cannot read is `insufficient-data`, its reason names the
    quantity, and the namespace gets no new recommendation.

    **Shadow period.** For analysis.yaml `shadowDays` (30) after a cluster's first sweep, its verdicts and recommendations
    reach platform leads only (`reports:read` in its environment): anyone else gets `state: shadow` with `shadowUntil`, no
    verdict and no recommendation (docs/03, "Shadow period").

    Needs capacity:read in the cluster's environment; another cluster answers 404 `cluster-not-found`, and a namespace that
    is neither managed on the cluster nor judged by a sweep 404 `object-not-found`."""
    st = _scoped_cluster(c, who, cluster_id)
    with c.db.session() as s:
        repo = VerdictRepo(s)
        sweep = repo.latest_sweep(cluster_id)
        stored = repo.of_day(cluster_id, sweep.day, ns).get(ns, []) if sweep is not None else []
        obj = _namespace_known(c, st, ns, stored=bool(stored))
        first = repo.first_days().get(cluster_id)
        if live and first is None:
            # No sweep is stored yet, so the shadow period has not begun: a verdict judged live today would reach a team
            # before any platform lead saw one. The period starts with the first sweep, which cannot be before today.
            first = datetime.now(timezone.utc).date()
        until, hidden = _shadow(c, who, st, first)
        reco = RecommendationRepo(s).latest(cluster_id, ns)
        reco_view = recommendation_view(reco) if reco is not None else None
    team = c.cfg.metadata.team_of(((obj or {}).get("metadata") or {}).get("labels"))
    base = {"clusterId": cluster_id, "namespace": ns, "environment": st.environment, "team": team, "reason": None,
            "day": sweep.day if sweep else None, "sweepStatus": sweep.status if sweep else None, "shadowUntil": until,
            "headline": None, "verdicts": [], "recommendation": None, "notMeasured": NOT_MEASURED_ANALYSIS}
    if not c.usage.configured:
        return {**base, "state": "not-configured", "reason": NOT_CONFIGURED}
    if hidden:
        return {**base, "state": "shadow", "reason": shadow_reason(until)}
    if live:
        quota = _quota_of(st, ns)
        verdicts = judge(st.environment or "", c.analysis.of(st.environment or ""), c.usage.namespace(cluster_id, ns),
                         quota.requests, quota.quotas, quota.unread)
        return {**base, "state": "live", "headline": _headline_view(verdicts), "verdicts": _verdict_views(verdicts),
                "recommendation": reco_view}
    if not stored:
        return {**base, "state": "not-swept", "reason": "No usage sweep has judged this namespace yet; the sweep runs once a "
                                                         "day, off-peak in the cluster's region."}
    return {**base, "state": "ok", "headline": _headline_view(stored), "verdicts": _verdict_views(stored),
            "recommendation": reco_view}


KIND_RANK = {"risk": 3, "waste": 2, "info": 1, "ok": 0}
AnalysisSort = Annotated[str, Query(examples=["worst"], description="`worst` (default): risk, then waste, then insufficient "
                                                                    "data, then right-sized, each by name; or `name`")]


@router.read("/clusters/{cluster_id}/analysis/namespaces", summary="List a cluster's namespaces by usage verdict",
             returns="One page of the cluster's namespaces judged by its latest sweep, worst first, with the count of each "
                     "kind over the other filters.",
             permission="capacity:read", response_model=AnalysisPage,
             problems=["cluster-not-found", "validation-failed", "invalid-cursor", "invalid-limit", "invalid-sort"])
def analysis_namespaces(cluster_id: ClusterId,
                        verdict: Annotated[str | None, Query(examples=["requests-oversized"],
                                                             description="Only the namespaces with this verdict on any "
                                                                         "resource")] = None,
                        kind: Annotated[Literal["risk", "waste", "info", "ok"] | None, Query(
                            examples=["waste"], description="Only the namespaces whose headline is of this kind. "
                                                          "`counts` does not follow it")] = None,
                        team: Annotated[str | None, Query(examples=["payments"], description="Only this team's namespaces "
                                                                                              "(metadata-keys.yaml `teamKey`)")]
                        = None, sort: AnalysisSort = "worst", limit: Limit = 50, cursor: Cursor = None,
                        who: Identity = Depends(require("capacity:read")), c: AppContext = Depends(ctx)) -> dict[str, Any]:
    """docs/03: "That cluster's namespaces matching the filters, worst first". The rows are the namespaces judged by the
    cluster's latest sweep, each with its headline (its worst risk, else its largest waste), every verdict and its open
    recommendation. During the cluster's shadow period only platform leads (`reports:read`) get rows; anyone else gets
    `state: shadow` and none. No scope narrower than the environment exists in this build (docs/01, Lists: "there is no team
    or namespace-name scope"), so the caller's namespace patterns are its environments. `counts` counts each kind over the
    other filters, `verdict` and `team`, and not over `kind`: the four kinds' chips keep their numbers while one is listed.

    Needs capacity:read in the cluster's environment; another cluster answers 404 `cluster-not-found`."""
    st = _scoped_cluster(c, who, cluster_id)
    if verdict is not None and verdict not in VERDICTS:
        raise Problem.unprocessable("validation-failed", f"verdict is one of {list(VERDICTS)}, not {verdict}")
    if sort not in ("worst", "name"):
        raise Problem.bad_request("invalid-sort", f"Unknown sort {sort}")
    with c.db.session() as s:
        repo = VerdictRepo(s)
        sweep = repo.latest_sweep(cluster_id)
        judged = repo.of_day(cluster_id, sweep.day) if sweep is not None else {}
        until, hidden = _shadow(c, who, st, repo.first_days().get(cluster_id))
        open_recos = {r.namespace: r for r in RecommendationRepo(s).of_cluster(cluster_id, ["open"])}
        freed = {ns: _amount("cpu", freed_cores(r)) for ns, r in open_recos.items()}
        reco_ids = {ns: str(r.recommendation_id) for ns, r in open_recos.items()}
    base = {"clusterId": cluster_id, "day": sweep.day if sweep else None, "sweepStatus": sweep.status if sweep else None,
            "shadowUntil": until, "reason": None}
    query = ListQuery(filters={"kind": kind or "", "team": team or ""}, sort="name" if sort == "name" else "worst",
                      limit=limit, cursor=cursor, context={"verdict": verdict or "", "cluster": cluster_id})
    if not c.usage.configured or hidden or sweep is None:
        state = "not-configured" if not c.usage.configured else "shadow" if hidden else "not-swept"
        reason = NOT_CONFIGURED if state == "not-configured" else shadow_reason(until) if until and hidden else \
            "No usage sweep has run on this cluster yet."
        page = c.lister.page([], query)
        return {**base, "state": state, "reason": reason, "counts": {k: 0 for k in KIND_RANK}, "items": [],
                "page": page["page"]}
    labels = {ns["metadata"]["name"]: (ns["metadata"].get("labels") or {})
              for ns in (st.cache.all("Namespace") if st.cache is not None else [])}
    rows = []
    for ns, verdicts in judged.items():
        if verdict is not None and not any(v.verdict == verdict for v in verdicts):
            continue
        h = headline(verdicts)
        rows.append({"name": ns, "clusterId": cluster_id, "team": c.cfg.metadata.team_of(labels.get(ns)),
                     "verdict": h.verdict, "kind": h.kind, "resources": list(h.resources), "reason": h.reason,
                     "verdicts": sorted({v.verdict for v in verdicts}), "recommendationId": reco_ids.get(ns),
                     "freedCpu": freed.get(ns), "_worst": KIND_RANK[h.kind]})
    page = c.lister.page(rows, query)
    # Faceted counts (#971): each kind over every filter but `kind` (`verdict` already chose the rows), so the chips keep
    # their numbers while one kind is listed, as Solr's excluded tagged filter and Elasticsearch's post_filter count.
    others = c.lister.filtered(rows, replace(query, filters={**query.filters, "kind": ""}))
    counts = {k: sum(1 for r in others if r["kind"] == k) for k in KIND_RANK}
    items = [{k: v for k, v in r.items() if k != "_worst"} for r in page["items"]]
    return {**base, "state": "ok", "counts": counts, "items": items, "page": page["page"]}


@router.write("/clusters/{cluster_id}/analysis/sweeps:run", summary="Run a cluster's usage sweep now",
              permission="operations:run", response_model=SweepRun, status_code=202,
              returns="The sweep is queued: the worker judges the cluster's namespaces now and stores the day's verdicts and "
                      "recommendations again.",
              problems=["cluster-not-found", "plugin-disabled"])
def run_sweep_now(cluster_id: ClusterId, who: Identity = Depends(require("operations:run")),
                  c: AppContext = Depends(ctx)) -> dict[str, Any]:
    """Queues the cluster's usage sweep now, outside its off-peak hour (docs/02, "POST .../analysis/sweeps:run ... Run now
    (operations:run)"). The worker reads the cluster's namespaces from Thanos at one instant and replaces the day's verdicts,
    then remakes the recommendations. With no usage source it judges nothing. Needs operations:run in the cluster's
    environment; a cluster outside it answers 404 `cluster-not-found`. plugins.yaml can stop it in an environment: 422
    `plugin-disabled`, after the permission check."""
    st = _scoped_cluster(c, who, cluster_id, "operations:run")
    c.pipeline.check_plugin_offered("capacity", st.environment)
    with c.db.session() as s:
        job = JobRepo(s).enqueue("usage_sweep", cluster_id=cluster_id,
                                 payload={"kind": f"run:{cluster_id}", "clusterId": cluster_id})
        AuditRepo(s).record(who, "analysis.sweep.run", cluster_id, {"queued": job is not None})
    return {"clusterId": cluster_id, "queued": job is not None}


# --------------------------------------------------------------------------- recommendations (#29)

RecommendationState = Annotated[Literal["open", "applied", "dismissed", "superseded", "expired"] | None, Query(
    examples=["open"], description="Only the recommendations in this state; all of them without it")]


@router.read("/clusters/{cluster_id}/analysis/recommendations", summary="List a cluster's rightsizing recommendations",
             returns="The cluster's recommendations, the largest freed CPU quota first.",
             permission="capacity:read", response_model=RecommendationList, problems=["cluster-not-found"])
def recommendations(cluster_id: ClusterId, state: RecommendationState = "open",
                    who: Identity = Depends(require("capacity:read")), c: AppContext = Depends(ctx)) -> dict[str, Any]:
    """docs/03: "Open recommendations with freed capacity". Each one is traceable: the verdicts, the window's figures, the
    headroom factor, the quota buffer and the guardrails that shaped it are in `evidence`, and an applied one names its
    change request. Largest freed CPU quota first: the order in which platform leads review the top 20 during the shadow
    period, when only they (`reports:read`) see the list.

    Needs capacity:read in the cluster's environment; another cluster answers 404 `cluster-not-found`."""
    st = _scoped_cluster(c, who, cluster_id)
    with c.db.session() as s:
        until, hidden = _shadow(c, who, st, VerdictRepo(s).first_days().get(cluster_id))
        rows = [] if hidden else RecommendationRepo(s).of_cluster(cluster_id, [state] if state else None)
        items = [recommendation_view(r) for r in sorted(rows, key=lambda r: (-freed_cores(r), r.namespace))]
    return {"clusterId": cluster_id, "shadowUntil": until, "items": items}


def _recommendation(c: AppContext, who: Identity, s: Any, st: ClusterState, ns: str, rid: str, *, lock: bool) -> Any:
    """The recommendation of this cluster and namespace, as the caller may see it; 404 recommendation-not-found otherwise."""
    try:
        key = UUID(rid)
    except ValueError:
        raise Problem(404, "recommendation-not-found", f"No recommendation {rid[:40]} for {ns} on {st.cluster_id}") from None
    repo = RecommendationRepo(s)
    row = repo.lock(key) if lock else repo.get(key)
    _, hidden = _shadow(c, who, st, VerdictRepo(s).first_days().get(st.cluster_id))
    # One made when the cluster was in another environment is not this caller's to act on: the permission checked is the
    # cluster's environment now, and the advice was sized by the other's rules. The next sweep makes it again.
    if row is None or row.cluster_id != st.cluster_id or row.namespace != ns or row.environment != st.environment or hidden:
        raise Problem(404, "recommendation-not-found", f"No recommendation {rid} for {ns} on {st.cluster_id}")
    return row


RecommendationId = Annotated[str, Path(description="The recommendation's ID", examples=["5b0c2f1e-8d1a-4c3e-9a77-1f2e3d4c5b6a"])]
APPLY_PROBLEMS = ["recommendation-not-found", "recommendation-not-open", "recommendation-stale", "no-change",
                  "several-resource-quotas", "precondition-required", "precondition-failed", "object-not-found",
                  "cluster-not-found", "cluster-not-writable", "environment-not-served", "environment-forbidden",
                  "plugin-disabled", "validation-failed", "change-pending", "identity-incomplete", "idempotency-key-required",
                  "idempotency-replay", "git-unavailable", "folder-not-utf8", "folder-not-yaml", "cluster-unreachable",
                  "folder-quota-unreadable", "policy-violation", "capacity-exceeded", "validator-unavailable", "validator-busy"]


@router.write("/clusters/{cluster_id}/namespaces/{ns}/recommendations/{rid}:apply", summary="Apply a rightsizing recommendation",
              permission="quotas:write", response_model=ChangeRequest, dry_run_model=PlanView, problems=APPLY_PROBLEMS)
def apply_recommendation(cluster_id: ClusterId, ns: NamespaceName, rid: RecommendationId, body: ApplyBody | None = None,
                         dry_run: DryRun = False, key: str | None = Depends(idempotency_key),
                         etag: str | None = Depends(if_match), who: Identity = Depends(require("quotas:write")),
                         c: AppContext = Depends(ctx)) -> Any:
    """docs/03: "POST .../recommendations/{id}:apply opens an ordinary quota PATCH through the pipeline, with the evidence
    (verdict, window, p95, peak, thresholds) in the PR body." The change is the namespace PATCH of the proposed size: the named
    tier it snapped to, else the custom quota. It is planned and approved like any change of the namespace, which needs
    `namespaces:write` there too, and the recommendation becomes `applied` with the request's ID in the transaction that
    records the request.

    Like a PATCH it needs If-Match (the namespace's etag from `GET .../namespaces/{ns}`) and an Idempotency-Key, and
    `dryRun=true` returns the plan. A recommendation that is not open is 409 `recommendation-not-open`; one whose quota in Git
    moved since it was made is 409 `recommendation-stale` and is superseded. During the cluster's shadow period only
    platform leads (`reports:read`) see a recommendation, so for anyone else it is 404 `recommendation-not-found`."""
    st = _scoped_cluster(c, who, cluster_id, "quotas:write")
    # The change needs namespaces:write, which the plan checks; asked here too, before a stale recommendation is superseded.
    c.cfg.roles.require(who, "namespaces:write", st.environment or "")
    key = None if dry_run else _apply_key(key)
    with c.db.session() as s:
        row = _recommendation(c, who, s, st, ns, rid, lock=False)
        replay = _replay(s, who, key, _apply_raw(row, ns, cluster_id, body))
        if replay is not None:
            require_if_match(etag, "change")
            return replay
        if row.state != "open":
            raise Problem.conflict("recommendation-not-open", f"Recommendation {rid} is {row.state}, not open")
        if expired(row, datetime.now(timezone.utc).date()):
            raise Problem.conflict("recommendation-not-open", f"Recommendation {rid} is past its 14 days and no sweep has "
                                                              "remade it; it expires with the cluster's next sweep")
        raw = _apply_raw(row, ns, cluster_id, body)
        reason = justification_of(row)
    files, _ = c.pipeline.read_folder(cluster_id, ns)
    if namespace_doc(files) is not None:
        # The precondition before anything is changed (RFC 9110 section 13.1.1), and superseding below is a change. After
        # the resource is found, as the plan orders it: a namespace that Git no longer holds is stale, whatever was sent.
        check_if_match(etag, folder_etag(files), "change")
    why = stale_reason(row, files, c.cfg.tiers, st.environment or "")
    if why is not None:
        if not dry_run:
            with c.db.session() as s:
                locked = RecommendationRepo(s).lock(row.recommendation_id)
                if locked is not None and locked.state == "open":
                    RecommendationRepo(s).move(locked, "superseded", by=who.username, by_sub=who.sub)
        raise Problem.conflict("recommendation-stale", why)
    with refusals(c, who, cluster_id, ns, "update", dry_run=dry_run):
        plan = c.pipeline.plan_namespace(who, cluster_id, raw, action="update", if_match=etag)
    if dry_run:
        return JSONResponse(PlanView.model_validate(plan.view()).model_dump(by_alias=True), status_code=200)
    text = f"{body.justification} — {reason}" if body and body.justification else reason
    with team_request(c, who, plan.facts.get("team")), c.db.session() as s:
        locked = RecommendationRepo(s).lock(row.recommendation_id)
        if locked is None or locked.state != "open":
            raise Problem.conflict("recommendation-not-open", f"Recommendation {rid} is "
                                                              f"{locked.state if locked else 'gone'}, not open")
        repo = RequestRepo(s)
        req = c.pipeline.submit(who, plan, repo, JobRepo(s), idempotency_key=key, body_fingerprint=fingerprint(raw),
                                justification=text)
        record_warned(s, c, plan, req.request_id)
        locked.request_id = req.request_id
        RecommendationRepo(s).move(locked, "applied", by=who.username, by_sub=who.sub)
        AuditRepo(s).record(who, "recommendation.apply", f"{cluster_id}/{ns}",
                            {"recommendationId": rid, "requestId": req.request_id})
        return request_view(repo, req)


def _apply_key(key: str | None) -> str:
    if not key:
        raise Problem.bad_request("idempotency-key-required", "Idempotency-Key header is required on writes")
    if len(key) > 100:
        raise Problem.bad_request("idempotency-key-required", "Idempotency-Key is at most 100 characters")
    return key


def _apply_raw(row: Any, ns: str, cluster_id: str, body: ApplyBody | None) -> dict[str, Any]:
    """The namespace change of the recommendation, with its ID: what the Idempotency-Key's fingerprint covers."""
    return {**body_of(row), "namespace": ns, "clusterId": cluster_id, "recommendationId": str(row.recommendation_id),
            **({"justification": body.justification} if body and body.justification else {})}


def _replay(s: Any, who: Identity, key: str | None, raw: dict[str, Any]) -> dict[str, Any] | None:
    """The request that this caller's key already opened, in its current state (docs/04, "Idempotency-Key")."""
    if key is None:
        return None
    repo = RequestRepo(s)
    row = repo.by_idempotency(who.sub, key)
    if row is None:
        return None
    if row.idempotency_fingerprint != fingerprint(raw):
        raise Problem.conflict("idempotency-replay", "Idempotency-Key was used for a different request",
                               requestId=row.request_id)
    return request_view(repo, row)


@router.write("/clusters/{cluster_id}/namespaces/{ns}/recommendations/{rid}:dismiss",
              summary="Dismiss a rightsizing recommendation", permission="quotas:write", response_model=Recommendation,
              status_code=200, returns="The recommendation, dismissed until the date given.",
              problems=["cluster-not-found", "recommendation-not-found", "recommendation-not-open", "validation-failed"])
def dismiss_recommendation(cluster_id: ClusterId, ns: NamespaceName, rid: RecommendationId, body: DismissBody,
                           who: Identity = Depends(require("quotas:write")), c: AppContext = Depends(ctx)) -> dict[str, Any]:
    """docs/03: "A team can dismiss a recommendation with a reason and an end date. It comes back after that date if the
    verdict still holds." The end date is after today and at most 180 days away (422 `validation-failed` otherwise); until
    it, the daily sweep makes no recommendation for the namespace. Changes no cluster and opens no request, so it has no dry
    run. Needs quotas:write in the cluster's environment; a recommendation that is not open is 409
    `recommendation-not-open`."""
    st = _scoped_cluster(c, who, cluster_id, "quotas:write")
    today = datetime.now(timezone.utc).date()
    if not today < body.until <= today + timedelta(days=MAX_DISMISS_DAYS):
        raise Problem.unprocessable("validation-failed", f"until is after {today.isoformat()} and at most "
                                                         f"{MAX_DISMISS_DAYS} days away, not {body.until.isoformat()}")
    with c.db.session() as s:
        row = _recommendation(c, who, s, st, ns, rid, lock=True)
        if row.state != "open":
            raise Problem.conflict("recommendation-not-open", f"Recommendation {rid} is {row.state}, not open")
        row.dismissed_reason, row.dismissed_until = body.reason, body.until
        RecommendationRepo(s).move(row, "dismissed", by=who.username, by_sub=who.sub)
        AuditRepo(s).record(who, "recommendation.dismiss", f"{cluster_id}/{ns}",
                            {"recommendationId": rid, "until": body.until.isoformat()})
        s.flush()
        return recommendation_view(row)


MAX_DISMISS_DAYS = 180


# --------------------------------------------------------------------------- stored reports (#29)

@router.read("/capacity/reports", summary="List the stored rebalance reports or placement backtests",
             returns="The newest stored reports of the kind, with the rows of the caller's environments.",
             permission="reports:read", response_model=CapacityReports, problems=["validation-failed"])
def capacity_reports(kind: Annotated[Literal["rebalance", "placement-backtest"], Query(
                         examples=["placement-backtest"], description="`rebalance`: the weekly rebalance report (docs/02); "
                                                                      "`placement-backtest`: the daily replay of the last "
                                                                      "30 days of placements")],
                     limit: Annotated[int, Query(ge=1, le=52, examples=[4], description="How many, newest first: 1 to 52")] = 4,
                     who: Identity = Depends(require("reports:read")), c: AppContext = Depends(ctx)) -> dict[str, Any]:
    """The weekly rebalance report (docs/02: "Clusters above their target utilisation, with candidate namespaces to move and
    where") and the placement backtest (docs/02: "A backtest job replays 30 days of snapshots ... The target is zero overcommit
    breaches"), as the worker stored them (capacity_weekly, placement_backtest). Each row of a report names its environment;
    only the rows of the environments where the caller holds reports:read are returned, and `summary.hiddenRows` counts the
    others. The summary's other figures count the rows returned."""
    envs = {e for e in c.cfg.allowed_environments if c.cfg.roles.allowed(who, "reports:read", e)}
    with c.db.session() as s:
        items = []
        for r in ReportRepo(s).latest(kind, limit):
            body, summary = scoped(r, envs)
            items.append({"periodStart": r.period_start, "periodEnd": r.period_end, "createdAt": r.created_at,
                          "summary": summary, "body": body})
    return {"kind": kind, "items": items}
