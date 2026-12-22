"""The reports of story #27 (docs/02, "Endpoint catalog", reports; "Module catalog", plugins/reports: "Unmanaged namespaces,
creations, drift"), computed from the stored records and the watch caches, never from a cluster call per row.

- Namespaces created: the create requests that reached `synced` in the window, from change_requests.
- Quota efficiency: each namespace's 14-day usage peak over its quota, from the latest usage sweep (namespace_verdicts), and
  their median: docs/17's `quota-efficiency`.
- Unmanaged namespaces: each cluster's namespaces by adoption standing (core/adoption.py `standing`, the adoption design's D1),
  from the watch cache and the namespace folders of Git.
- Capacity freshness, a KPI that is not about change requests (capacity_snapshots, placement's freshness rule).

The KPIs tab, the reports and the monthly export call these functions, so a report and a KPI of the same records agree.
"""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Mapping

from sqlalchemy import func, select

from cmapi.capacity.snapshots import SnapshotRepo
from cmapi.core.adoption import standing
from cmapi.core.db.models import AnalysisSweepRow, ChangeRequestRow, NamespaceVerdictRow
from cmapi.core.errors import Problem
from cmapi.core.git.base import GitUnavailable, IncompleteList
from cmapi.core.sync import application_name

DAYS = re.compile(r"^([1-9][0-9]{0,2})d$")
# The longest window a report reads: the verdicts and the snapshots are kept 13 months (capacity/sweep.py RETENTION_DAYS).
MAX_DAYS = 395


def window_days(value: str, name: str) -> int:
    """A window of whole days, `30d`: the form of docs/02's `createdSince=30d`. Anything else is 422 validation-failed."""
    m = DAYS.fullmatch(value or "")
    if m is None or int(m[1]) > MAX_DAYS:
        raise Problem.unprocessable("validation-failed", f"{name} is 1d to {MAX_DAYS}d, not {value!r}")
    return int(m[1])


# ------------------------------------------------------------------------------------------------------- namespaces created

def created_namespaces(session: Any, since: datetime, until: datetime, envs: Iterable[str],
                       cluster_id: str | None = None) -> list[dict[str, Any]]:
    """Each namespace that a create request made in [since, until): the request reached `synced` then, so the namespace exists
    on its cluster (docs/01, Request lifecycle). Newest first."""
    facts = ChangeRequestRow.plan["facts"]
    q = (select(ChangeRequestRow.request_id, ChangeRequestRow.cluster_id, ChangeRequestRow.namespace, ChangeRequestRow.env,
                ChangeRequestRow.team, facts["tier"].astext, ChangeRequestRow.requester_username, ChangeRequestRow.requirement,
                ChangeRequestRow.created_at, ChangeRequestRow.finished_at)
         .where(ChangeRequestRow.plugin == "namespaces", ChangeRequestRow.action == "create",
                ChangeRequestRow.status == "synced", ChangeRequestRow.finished_at >= since, ChangeRequestRow.finished_at < until,
                ChangeRequestRow.env.in_(list(envs)))
         .order_by(ChangeRequestRow.finished_at.desc(), ChangeRequestRow.request_id))
    if cluster_id:
        q = q.where(ChangeRequestRow.cluster_id == cluster_id)
    out = []
    for rid, cid, ns, env, team, tier, by, requirement, created, finished in session.execute(q):
        auto = (requirement or {}).get("auto")
        out.append({"requestId": rid, "clusterId": cid, "namespace": ns, "environment": env, "team": team, "tier": tier,
                    "requestedBy": by, "approval": auto or "people",        # auto:<policy> or none-required (core/approvals.py)
                    "submittedAt": created, "createdAt": finished,
                    "leadTimeSeconds": (finished - created).total_seconds()})
    return out


def counts_by(rows: Iterable[Mapping[str, Any]], key: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rows:
        k = r.get(key) or ""
        out[k] = out.get(k, 0) + 1
    return dict(sorted(out.items()))


# ------------------------------------------------------------------------------------------------------- quota efficiency

RESOURCES = ("cpu", "memory")


def _ratio(evidence: Mapping[str, Any]) -> dict[str, Any]:
    peak, quota = evidence.get("peak"), evidence.get("quota")
    ratio = float(peak) / float(quota) if peak is not None and quota else None
    return {"peak": peak, "quota": quota, "ratio": ratio}


SweepFigures = dict[tuple[str, str], tuple[date, dict[str, Mapping[str, Any]]]]


def latest_sweep_figures(session: Any, until: date | None = None, since: date | None = None) -> SweepFigures:
    """(cluster, namespace) -> (the day of its cluster's latest sweep in [since, until], the evidence of each resource that
    has usage figures): one query. A verdict's evidence holds the sweep's peak and quota (capacity/verdicts.py `judge`); an
    insufficient-data verdict of a namespace with no usage holds neither."""
    last = select(AnalysisSweepRow.cluster_id, func.max(AnalysisSweepRow.day).label("day"))
    if until is not None:
        last = last.where(AnalysisSweepRow.day <= until)
    if since is not None:
        last = last.where(AnalysisSweepRow.day >= since)
    last = last.group_by(AnalysisSweepRow.cluster_id).subquery()
    rows = session.execute(select(NamespaceVerdictRow.cluster_id, NamespaceVerdictRow.namespace, NamespaceVerdictRow.day,
                                  NamespaceVerdictRow.resource, NamespaceVerdictRow.evidence)
                           .join(last, (NamespaceVerdictRow.cluster_id == last.c.cluster_id)
                                 & (NamespaceVerdictRow.day == last.c.day)))
    out: SweepFigures = {}
    for cid, ns, day, resource, evidence in rows:
        _, per = out.setdefault((cid, ns), (day, {}))
        # A resource may have several verdicts; each one with figures carries the same ones, so the first of them is kept.
        if resource not in per or ("peak" in evidence and "peak" not in per[resource]):
            per[resource] = evidence
    return out


@dataclass(frozen=True)
class Efficiency:
    rows: list[dict[str, Any]]           # every namespace of the latest sweeps in scope, measured or not
    measured: list[float]                # the efficiency of each measured namespace

    @property
    def median(self) -> float | None:
        return statistics.median(self.measured) if self.measured else None


def quota_efficiency(session: Any, environment_of: Mapping[str, str | None], envs: Iterable[str],
                     cluster_id: str | None = None, until: date | None = None, since: date | None = None) -> Efficiency:
    """docs/17's quota efficiency: for each namespace of each cluster's latest sweep (in [since, until]), the 14-day usage
    peak divided by the quota's hard value, per resource, from the sweep's evidence. A namespace's efficiency is the higher of
    CPU and memory: the resource it uses most of its quota for, as the quota list's severity takes a namespace's highest use
    (core/listquery.py `severity`). A namespace with no quota or no usage figure is listed and not measured, never 0. Nor is
    one with a quota that cmapi cannot read: that resource may be the higher one (#1189).

    `environment_of` maps a cluster to its environment now (the registry); a cluster the registry no longer has keeps the
    environment its sweep recorded."""
    wanted = set(envs)
    out: list[dict[str, Any]] = []
    measured: list[float] = []
    for (cid, ns), (day, evidence) in sorted(latest_sweep_figures(session, until, since).items()):
        if cluster_id and cid != cluster_id:
            continue
        env = environment_of.get(cid) or next((e.get("environment") for e in evidence.values()), None)
        if env not in wanted:
            continue
        per = {r: _ratio(evidence.get(r) or {}) for r in RESOURCES}
        ratios = [per[r]["ratio"] for r in RESOURCES if per[r]["ratio"] is not None]
        unread = any(e.get("quotaUnread") for e in evidence.values())
        efficiency = max(ratios) if ratios and not unread else None
        if efficiency is not None:
            measured.append(efficiency)
        out.append({"clusterId": cid, "namespace": ns, "environment": env, "day": day, **per, "efficiency": efficiency})
    return Efficiency(out, measured)


def medians_by(rows: Iterable[Mapping[str, Any]], key: str) -> dict[str, float]:
    groups: dict[str, list[float]] = {}
    for r in rows:
        if r["efficiency"] is not None:
            groups.setdefault(r[key] or "", []).append(r["efficiency"])
    return {k: statistics.median(v) for k, v in sorted(groups.items())}


# ------------------------------------------------------------------------------------------------------- unmanaged namespaces

STANDINGS = ("managed", "candidate", "skipped", "unlabelled", "excluded")


def unmanaged_namespaces(c: Any, envs: Iterable[str]) -> list[dict[str, Any]]:
    """Per cluster in the caller's environments: its namespaces counted by adoption standing (D1: managed, candidate, skipped,
    unlabelled, excluded), how many carry an adoption label of metadata-keys.yaml (`recognised`), and each namespace that cmapi
    does not manage and that is not excluded. Read from the cluster's watch cache and the folders of Git: no cluster call.
    A cluster whose namespaces are not listed, or whose folders Git cannot list, is reported with `measured` false and why,
    never as a cluster with no namespace."""
    wanted = set(envs)
    out = []
    for cid, st in sorted(c.registry.clusters.items()):
        env = st.environment
        if env not in wanted:
            continue
        base = {"clusterId": cid, "environment": env}
        cache = st.cache
        if cache is None or cache.state["Namespace"].last_good is None:
            out.append({**base, "measured": False, "reason": f"the namespaces of {cid} are not listed: the cluster is "
                                                              f"{st.status}", "counts": None, "recognised": None,
                        "namespaces": []})
            continue
        prefix = f"clusters/{cid}/namespaces/"
        try:
            listed, _ = c.git.list_folder(prefix)
            folders: set[str] | None = {p[len(prefix):].split("/", 1)[0] for p in listed if p.startswith(prefix)}
        except IncompleteList:
            folders = None              # too large to list: the managed label decides, as GET .../adoption/candidates does
        except GitUnavailable as exc:
            out.append({**base, "measured": False, "reason": f"Git cannot list the namespace folders: {str(exc)[:200]}",
                        "counts": None, "recognised": None, "namespaces": []})
            continue
        counts = dict.fromkeys(STANDINGS, 0)
        recognised = 0
        rows = []
        for ns in cache.all("Namespace"):
            name = ns["metadata"]["name"]
            s = standing(ns, in_git=folders is not None and name in folders, environment=env, cluster_id=cid,
                         settings=c.cfg.adoption, keys=c.cfg.metadata,
                         own_application=application_name(c.delivery.argocd_root_application, cid, name),
                         reserved_patterns=c.pipeline.reserved)
            counts[s.state] += 1
            if s.recognised and s.state != "managed":
                recognised += 1
            if s.state not in ("managed", "excluded"):
                rows.append({"name": s.name, "state": s.state, "rule": s.rule, "recognised": list(s.recognised),
                             "application": s.application})
        out.append({**base, "measured": True, "reason": None, "counts": counts, "recognised": recognised,
                    "namespaces": sorted(rows, key=lambda r: r["name"])})
    return out


# ------------------------------------------------------------------------------------------------------- KPI figures

def capacity_freshness(session: Any, registry: Any, served: Iterable[str], stale_after_seconds: int,
                       now: datetime) -> tuple[float | None, int]:
    """docs/17's capacity freshness: the connected clusters of the served environments whose newest complete snapshot is no
    older than staleAfterIntervals snapshot intervals (placement's rule, plugins/capacity/router.py `snapshot_state`), divided
    by those clusters. None with no such cluster."""
    envs = set(served)
    ids = [st.cluster_id for st in registry.connected() if st.environment in envs]
    if not ids:
        return None, 0
    latest = SnapshotRepo(session).latest(ids)
    limit = timedelta(seconds=stale_after_seconds)
    fresh = sum(1 for cid in ids if latest[cid].complete_at is not None and now - latest[cid].complete_at <= limit)
    return fresh / len(ids), len(ids)
