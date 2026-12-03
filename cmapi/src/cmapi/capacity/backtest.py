"""The 30-day placement backtest (#29; docs/02, "Placement", "Measuring that it is right").

    "A backtest job replays 30 days of snapshots. For each placement it checks whether the chosen cluster would ever have
    exceeded its overcommit limit, and whether a better-scored cluster existed with the data available at the time. The
    target is zero overcommit breaches." (docs/02)

What is replayed, and from what:

- **The placements**: every hold that POST /api/v1/capacity:place took in the 30 days (capacity_reservations with a
  `placement_id`), claimed by a create or not, with its cluster, environment, team and amounts.
- **A breach**: a complete snapshot of the chosen cluster, taken at or after the placement, whose committed quota is above
  its limit, the cluster's size × overcommit (core/capacity.py): `quotaCommitted > limit` for CPU or memory. The size is
  clusters.yaml `simulatedCapacity` when set, else that snapshot's allocatable, as the Capacity tab and placement measure it.
- **A better-scored cluster**: placement's own ranking (core/placement.py, `rank`) run again on each cluster of the
  environment as its newest complete snapshot at the placement's time showed it: its allocatable and zones, the quota it
  had committed, and the holds active at that instant. Two facts of the live ranking were not stored and are left out of
  the replay, so every cluster is scored without them: the 14-day usage p95 (no usage headroom credit) and the team's
  namespaces (no team affinity). The replay names the cluster that ranks first when it is not the one chosen.

The weights, the overcommit and the freshness limit are today's configuration: a change of them since a placement is not
replayed as it was then.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Iterable

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from cmapi.core.capacity import RESOURCES, CapacitySettings
from cmapi.core.db.models import CapacityReservationRow, CapacitySnapshotRow
from cmapi.core.placement import Ask, Candidate, PlacementSettings, rank
from cmapi.core.registry import ClusterState
from cmapi.core.tiers import qty

WINDOW_DAYS = 30                        # docs/02: "replays 30 days of snapshots"


@dataclass(frozen=True)
class Placed:
    placement_id: str
    cluster_id: str
    environment: str
    team: str | None
    cpu: Decimal
    memory: Decimal
    pods: int
    at: datetime


def placements(session: Session, since: datetime) -> list[Placed]:
    rows = session.scalars(select(CapacityReservationRow).where(CapacityReservationRow.placement_id.is_not(None),
                                                                CapacityReservationRow.created_at >= since)
                           .order_by(CapacityReservationRow.created_at))
    return [Placed(r.placement_id, r.cluster_id, r.env or "", r.team, Decimal(r.cpu), Decimal(r.memory), r.pods,
                   r.created_at) for r in rows if r.placement_id]


def _size(st: ClusterState | None, row: CapacitySnapshotRow) -> dict[str, Decimal] | None:
    p = st.policy if st is not None else None
    if p and p.simulated_capacity:
        return {r: qty(p.simulated_capacity[r]) for r in RESOURCES}
    alloc = {r: (getattr(row, r) or {}).get("allocatable") for r in RESOURCES}
    if any(v is None or v <= 0 for v in alloc.values()):
        return None
    return {r: Decimal(str(alloc[r])) for r in RESOURCES}


def breaches(session: Session, placed: Placed, st: ClusterState | None, settings: CapacitySettings,
             until: datetime) -> tuple[list[dict[str, Any]], int]:
    """Each complete snapshot of the chosen cluster, from the placement on, whose committed quota passed its limit; and how
    many snapshots could be compared at all (a size, and a committed quota for both resources). With none, the placement was
    not observed: that is unknown, never "no breach" (docs/03: missing is not zero)."""
    env = settings.for_cluster(placed.environment, st.policy.placement if st and st.policy else None)
    out = []
    observed = 0
    rows = session.scalars(select(CapacitySnapshotRow).where(
        CapacitySnapshotRow.cluster_id == placed.cluster_id, CapacitySnapshotRow.scope == "cluster",
        CapacitySnapshotRow.complete.is_(True), CapacitySnapshotRow.taken_at >= placed.at,
        CapacitySnapshotRow.taken_at <= until).order_by(CapacitySnapshotRow.taken_at))
    for row in rows:
        size = _size(st, row)
        if size is None:
            continue
        if all((getattr(row, r) or {}).get("quotaCommitted") is not None for r in RESOURCES):
            observed += 1
        for r in RESOURCES:
            committed = (getattr(row, r) or {}).get("quotaCommitted")
            limit = size[r] * env.overcommit[r]
            if committed is not None and Decimal(str(committed)) > limit:
                out.append({"takenAt": row.taken_at.isoformat(), "resource": r, "committed": float(committed),
                            "limit": float(limit)})
    return out, observed


def _as_of(session: Session, cluster_id: str, at: datetime) -> dict[str, CapacitySnapshotRow]:
    """The rows of the cluster's newest complete snapshot taken at or before `at`, by scope."""
    newest = session.scalars(select(CapacitySnapshotRow.taken_at).where(
        CapacitySnapshotRow.cluster_id == cluster_id, CapacitySnapshotRow.scope == "cluster",
        CapacitySnapshotRow.complete.is_(True), CapacitySnapshotRow.taken_at <= at)
        .order_by(CapacitySnapshotRow.taken_at.desc()).limit(1)).first()
    if newest is None:
        return {}
    return {r.scope: r for r in session.scalars(select(CapacitySnapshotRow).where(
        CapacitySnapshotRow.cluster_id == cluster_id, CapacitySnapshotRow.taken_at == newest))}


def _held_at(session: Session, cluster_id: str, at: datetime, exclude: str) -> dict[str, Decimal]:
    """What the holds active at `at` added on the cluster, the replayed placement's own left out. Active as the live check
    counts it (ReservationRepo._active): not released and not past its expiry. A lapsed hold is only marked released when
    the next check reclaims it, so its expiry is asked too; an expiry is only ever moved later, so a hold whose expiry is
    before `at` now was not active then."""
    rows = session.scalars(select(CapacityReservationRow).where(
        CapacityReservationRow.cluster_id == cluster_id, CapacityReservationRow.created_at <= at,
        or_(CapacityReservationRow.placement_id.is_(None), CapacityReservationRow.placement_id != exclude),
        CapacityReservationRow.expires_at > at,
        or_(CapacityReservationRow.released_at.is_(None), CapacityReservationRow.released_at > at)))
    out = {r: Decimal(0) for r in RESOURCES}
    for h in rows:
        out["cpu"] += Decimal(h.cpu)
        out["memory"] += Decimal(h.memory)
    return out


def candidate_then(session: Session, st: ClusterState, placed: Placed, settings: CapacitySettings) -> Candidate:
    """One cluster as its snapshots and holds showed it at the placement's time."""
    p = st.policy
    block = dict(p.placement) if p else {}
    env = settings.for_cluster(placed.environment, block)
    rows = _as_of(session, st.cluster_id, placed.at)
    cluster_row = rows.get("cluster")
    size = _size(st, cluster_row) if cluster_row is not None else None
    committed = None
    if cluster_row is not None:
        values = {r: (getattr(cluster_row, r) or {}).get("quotaCommitted") for r in RESOURCES}
        if all(v is not None for v in values.values()):
            committed = {r: Decimal(str(values[r])) for r in RESOURCES}
    zone_rows = {scope.removeprefix("zone:"): row for scope, row in rows.items() if scope.startswith("zone:")}
    zones = {z: {r: Decimal(str((getattr(row, r) or {}).get("allocatable") or 0)) for r in RESOURCES}
             for z, row in zone_rows.items() if (row.nodes or {}).get("schedulable")}
    zoned = sum((row.nodes or {}).get("schedulable") or 0 for row in zone_rows.values())
    zones_complete = cluster_row is not None and zoned == (cluster_row.nodes or {}).get("schedulable")
    return Candidate(st.cluster_id, (p.labels or {}).get("region") if p else None, dict(p.labels) if p else {},
                     bool(p and p.writes), None, bool(block.get("enabled", True)), None, float(block.get("weight", 1.0)),
                     size, "simulated" if p and p.simulated_capacity else "allocatable" if size else None, env.overcommit,
                     committed, None if committed is not None else "no committed quota in the snapshot", None,
                     _held_at(session, st.cluster_id, placed.at, placed.placement_id),
                     cluster_row.taken_at if cluster_row is not None else None, None, zones, None, 0, zones_complete)


def replay(session: Session, states: Iterable[ClusterState], settings: CapacitySettings, placement: PlacementSettings,
           now: datetime | None = None) -> dict[str, Any]:
    """The backtest over the last 30 days: its summary and one row per placement."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=WINDOW_DAYS)
    by_id = {st.cluster_id: st for st in states}
    rows = []
    for placed in placements(session, since):
        st = by_id.get(placed.cluster_id)
        found, observed = breaches(session, placed, st, settings, now)
        peers = [candidate_then(session, peer, placed, settings) for peer in by_id.values()
                 if peer.environment == placed.environment]
        ask = Ask(placed.environment, placed.team, placed.cpu, placed.memory, placed.pods)
        ranked, excluded = rank(ask, peers, _without_team(placement), now=placed.at,
                                stale_after=settings.stale_after_seconds)
        first = ranked[0].cluster_id if ranked else None
        # Better-scored: a strictly higher score than the chosen cluster's. `rank` breaks a tie by name, which is no reason.
        chosen = next((x.score for x in ranked if x.cluster_id == placed.cluster_id), None)
        better = first if ranked and first != placed.cluster_id and (chosen is None or ranked[0].score > chosen) else None
        rows.append({"placementId": placed.placement_id, "clusterId": placed.cluster_id, "environment": placed.environment,
                     "team": placed.team, "placedAt": placed.at.isoformat(), "breaches": found, "observations": observed,
                     "breached": True if found else False if observed else None,
                     "replayedFirst": first, "betterScored": better,
                     "chosenExcluded": next((x.reason for x in excluded if x.cluster_id == placed.cluster_id), None)})
    return {"from": since.date().isoformat(), "to": now.date().isoformat(), "summary": summary_of(rows), "placements": rows,
            "notReplayed": ["usageHeadroom", "teamAffinity", "maxNamespaces"]}


def summary_of(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The headline figures of the given placements' rows: the whole report's when the job stores it, and the caller's
    environments' when GET /api/v1/capacity/reports returns it. `unknown`: placements with no snapshot to compare since they
    were made. The target, zero breaches, is met only when every placement was observed and none breached; with a breach it
    is missed; else it is not known yet (`met` null)."""
    breached = sum(1 for r in rows if r["breached"])
    unknown = sum(1 for r in rows if r["breached"] is None)
    return {"windowDays": WINDOW_DAYS, "placements": len(rows), "breaches": breached, "unknown": unknown,
            "breachRows": sum(len(r["breaches"]) for r in rows),
            "betterScored": sum(1 for r in rows if r["betterScored"]), "target": 0,
            "met": False if breached else None if unknown else True}


def _without_team(settings: PlacementSettings) -> PlacementSettings:
    """The live weights with team affinity at 0: the team's namespaces at the time were not stored."""
    copy = PlacementSettings(None)
    copy.weights = {**settings.weights, "teamAffinity": 0.0}
    copy.reservation_seconds = settings.reservation_seconds
    copy.zone_failure_environments = settings.zone_failure_environments
    return copy


def period(now: datetime) -> tuple[date, date]:
    return (now - timedelta(days=WINDOW_DAYS)).date(), now.date()

