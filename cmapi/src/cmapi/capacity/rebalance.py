"""The weekly rebalance report (#29; docs/02, "Placement", "Across the namespace's life").

    "| Weekly rebalance report | Clusters above their target utilisation, with candidate namespaces to move and where |"
    "moving a namespace between clusters is a migration and is never automatic." (docs/02)

Which clusters are above their target: each cluster's commitment, its committed quota over its limit (size × overcommit,
core/capacity.py), at or above its environment's capacity.yaml `targets.commitment.warn`, on CPU or memory. Commitment is the
figure the built code holds a target for and the one placement fills; utilisation (average use over allocatable) needs a usage
source and has no target in capacity.yaml yet, so it is reported beside each cluster where a snapshot measured it, and does not
select one. docs/reviews/2026-12-02-cap/README.md records the choice.

Candidates: the cluster's managed namespaces by the quota they commit, largest first, until moving them would bring the
cluster under its target (at most five). Where: for each candidate, the clusters of the same environment that take writes and
whose commitment after the move stays under their own warn target, the most room first. A candidate with no such cluster says
so. The committed quota of each namespace is the cluster's quota ledger's (the watch of its ResourceQuotas), the figure the
plan's check counts; the size and the totals are the newest complete snapshot's, the one placement ranks on.

Advice only: nothing here opens a request.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Iterable

from sqlalchemy.orm import Session

from cmapi.capacity.snapshots import SnapshotRepo
from cmapi.core.capacity import RESOURCES, CapacitySettings
from cmapi.core.registry import ClusterState
from cmapi.core.tiers import qty

MAX_CANDIDATES = 5
PERIOD_DAYS = 7


def _limit(st: ClusterState, row: Any, settings: CapacitySettings) -> dict[str, Decimal] | None:
    p = st.policy
    es = settings.for_cluster(st.environment or "", p.placement if p else None)
    if p and p.simulated_capacity:
        size = {r: qty(p.simulated_capacity[r]) for r in RESOURCES}
    else:
        alloc = {r: (getattr(row, r) or {}).get("allocatable") for r in RESOURCES}
        if any(v is None or v <= 0 for v in alloc.values()):
            return None
        size = {r: Decimal(str(alloc[r])) for r in RESOURCES}
    return {r: size[r] * es.overcommit[r] for r in RESOURCES}


def report(session: Session, states: Iterable[ClusterState], settings: CapacitySettings,
           now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    states = [st for st in states if st.environment]
    latest = SnapshotRepo(session).latest(st.cluster_id for st in states)
    view: dict[str, dict[str, Any]] = {}
    skipped = []
    for st in states:
        row = latest[st.cluster_id].rows.get("cluster")
        limit = _limit(st, row, settings) if row is not None else None
        committed = {r: (getattr(row, r) or {}).get("quotaCommitted") for r in RESOURCES} if row is not None else {}
        if row is None or limit is None or any(committed.get(r) is None for r in RESOURCES):
            skipped.append({"clusterId": st.cluster_id, "environment": st.environment,
                            "reason": "no complete snapshot with a size and committed quota"})
            continue
        es = settings.env(st.environment or "")
        used = {r: (getattr(row, r) or {}).get("usedAvg") for r in RESOURCES}
        alloc = {r: (getattr(row, r) or {}).get("allocatable") for r in RESOURCES}
        view[st.cluster_id] = {
            "st": st, "limit": limit, "committed": {r: Decimal(str(committed[r])) for r in RESOURCES},
            "warn": es.warn, "takenAt": row.taken_at,
            "utilisation": {r: round(used[r] / alloc[r], 4) if used[r] is not None and alloc[r] else None for r in RESOURCES}}
    over = []
    for cid, v in sorted(view.items()):
        ratio = {r: v["committed"][r] / v["limit"][r] for r in RESOURCES if v["limit"][r] > 0}
        hot = [r for r in RESOURCES if r in ratio and ratio[r] >= v["warn"]]
        if not hot:
            continue
        over.append(_cluster(cid, v, ratio, hot, view))
    measured: dict[str, int] = {}
    for v in view.values():
        measured[v["st"].environment] = measured.get(v["st"].environment, 0) + 1
    return {"from": (now - timedelta(days=PERIOD_DAYS)).date().isoformat(), "to": now.date().isoformat(),
            "summary": summary_of(len(view), over, skipped), "clusters": over, "skipped": skipped,
            "measuredByEnvironment": measured, "basis": "commitment against capacity.yaml targets.commitment.warn"}


def summary_of(measured: int, over: list[dict[str, Any]], skipped: list[dict[str, Any]]) -> dict[str, Any]:
    """The headline figures of the given rows: the whole report's when the job stores it, and the caller's environments' when
    GET /api/v1/capacity/reports returns it (capacity/reports.py, scoped)."""
    return {"clusters": measured, "aboveTarget": len(over), "skipped": len(skipped),
            "candidates": sum(len(c["candidates"]) for c in over),
            "withDestination": sum(1 for c in over for m in c["candidates"] if m["to"])}


def _cluster(cid: str, v: dict[str, Any], ratio: dict[str, Decimal], hot: list[str],
             view: dict[str, dict[str, Any]]) -> dict[str, Any]:
    st: ClusterState = v["st"]
    ledger = st.ledger
    cache = st.cache
    names = [ns["metadata"]["name"] for ns in (cache.all("Namespace") if cache is not None else [])
             if ((ns["metadata"].get("labels") or {}).get("cmapi.net/managed")) == "true"]
    per_ns = {n: ledger.namespace_committed(n) for n in names} if ledger is not None else {}
    worst = max(hot, key=lambda r: ratio[r])
    order = sorted(per_ns.items(), key=lambda kv: (-kv[1].get(worst, Decimal(0)), kv[0]))
    excess = {r: v["committed"][r] - v["warn"] * v["limit"][r] for r in RESOURCES}
    room = {other: {r: o["warn"] * o["limit"][r] - o["committed"][r] for r in RESOURCES}
            for other, o in view.items() if other != cid and o["st"].environment == st.environment
            and o["st"].policy is not None and o["st"].policy.writes}
    candidates, moved = [], {r: Decimal(0) for r in RESOURCES}
    for ns, amounts in order:
        if all(moved[r] >= excess[r] for r in hot) or len(candidates) >= MAX_CANDIDATES:
            break
        if not any(amounts.get(r, Decimal(0)) > 0 for r in RESOURCES):
            continue
        fits = sorted(((other, min(left[r] - amounts.get(r, Decimal(0)) for r in RESOURCES)) for other, left in room.items()
                       if all(left[r] >= amounts.get(r, Decimal(0)) for r in RESOURCES)), key=lambda x: (-x[1], x[0]))
        to = fits[0][0] if fits else None
        if to is not None:
            for r in RESOURCES:
                room[to][r] -= amounts.get(r, Decimal(0))      # one destination is not offered twice for the same room
        for r in RESOURCES:
            moved[r] += amounts.get(r, Decimal(0))
        candidates.append({"namespace": ns, "cpu": int(amounts.get("cpu", Decimal(0)) * 1000),
                           "memory": int(amounts.get("memory", Decimal(0))), "to": to,
                           "why": None if to else "no cluster of the environment stays under its target with it"})
    return {"clusterId": cid, "environment": st.environment, "takenAt": v["takenAt"].isoformat(),
            "commitment": {r: round(float(ratio[r]), 4) for r in ratio}, "target": float(v["warn"]), "above": hot,
            "utilisation": v["utilisation"], "candidates": candidates,
            "ledger": "ok" if ledger is not None else "no quota ledger on this process: no namespace is named"}
