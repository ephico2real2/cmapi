"""The oracle of the load test (#92): the value each built KPI must have, computed before the run from what the run generates.

It reads the plan (plan.py) and, in the run, the requests the run sent, as the API answered for each of them. It never reads
the database under test and never calls cmapi's code: each formula below is docs/17's sentence, written again in Python, so a
broken collector and the oracle cannot agree by sharing a definition. Python's standard library only.

A percentile is PostgreSQL's percentile_cont, which the delivery KPIs use: "Computes the continuous percentile, a value
corresponding to the specified fraction within the ordered set of aggregated argument values. This will interpolate between
adjacent input items if needed" (PostgreSQL 16, Aggregate Functions, https://www.postgresql.org/docs/16/functions-aggregate.html,
read 2026-12-10). Its source places the fraction at `percentile * (number_of_rows - 1)` and interpolates
`loval + (pct * (hival - loval))` between the rows around it (src/backend/utils/adt/orderedsetaggs.c, REL_16_STABLE at
c8e1ba736b2b, percentile_cont_final_common and float8_lerp).
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable, Mapping, Sequence

from plan import Plan, Request

FAILURES = ("failed", "sync_failed", "reverted")

# How each KPI of docs/17 gets its expected value, in docs/17's order: a missing, extra or reordered ID fails the run's report
# (design B, "KPI assertions"). The IDs are cmapi/core/kpi_catalog.py CATALOG's; a service test holds the two equal.
# "plan": computed here from the plan and the run's requests. "run": from what the run itself counts or reads (PR 3).
# "not built": docs/17 marks the KPI designed, so there is no value to expect.
HOW: dict[str, str] = {
    "lead-time-auto-p90": "plan",
    "lead-time-approved-p90": "plan",
    "approval-turnaround-p50": "plan",
    "approval-turnaround-p90": "plan",
    "auto-approval-rate": "plan",
    "change-failure-rate": "plan",
    "api-availability": "run: the run's own count of each status it received (availability below)",
    "system-headroom": "run: no generated value; three readers of the same kernel counters agree",
    "cpu-saturation": "run: no generated value; the kernel's counters against cAdvisor's for the same container",
    "self-service-rate": "plan",
    "drift-events": "not built",
    "expired-namespaces-cleaned": "not built",
    "placement-accuracy": "run: the backtest's definition applied to the seeded snapshots and the run's placements",
    "capacity-freshness": "plan",
    "cluster-headroom": "not built",
    "quota-efficiency": "plan",
    "capacity-recovered": "not built",
    "managed-coverage": "plan",
    "import-health": "not built",
    "database-headroom": "not built",
    "backup-freshness": "not built",
}


@dataclass(frozen=True)
class Expected:
    """A KPI's expected value and the number of records behind it, as GET /api/v1/admin/kpi gives `value` and `samples`.
    A value is None when nothing is in its denominator: not measured, never 0 (docs/17)."""
    value: float | None
    samples: int


def percentile(values: Sequence[float], fraction: float) -> float | None:
    """PostgreSQL's percentile_cont of `values` at `fraction` (0 to 1), None for no value."""
    if not values:
        return None
    ordered = sorted(values)
    position = fraction * (len(ordered) - 1)
    low, high = math.floor(position), math.ceil(position)
    if low == high:
        return ordered[low]
    return ordered[low] + (position - low) * (ordered[high] - ordered[low])


def _ratio(numerator: int, denominator: int) -> Expected:
    return Expected(numerator / denominator if denominator else None, denominator)


def delivery(requests: Iterable[Request], platform_group: str, since: datetime, until: datetime) -> dict[str, Expected]:
    """The seven delivery KPIs over [since, until). docs/17 counts "a request in the window of the moment that completes its
    measure: a lead time when the request is synced, an approval turnaround when people approve it (its `approved` event,
    #889), a change failure when it is merged, or when it finished if it failed before any merge ..., the auto-approval rate
    when it is submitted"."""
    def inside(at: datetime | None) -> bool:
        return at is not None and since <= at < until

    requests = list(requests)
    synced = [r for r in requests if r.status == "synced" and inside(r.finished)]
    # "synced requests that a policy approved"; "The same, for synced requests that people approved".
    auto = [(r.finished - r.created).total_seconds() for r in synced if r.finished and r.approval == "auto"]
    people = [(r.finished - r.created).total_seconds() for r in synced if r.finished and r.approval in ("people", "fallback")]
    # "the time from created_at to the request's approved event, for requests that people approved".
    waits = [(r.approved - r.created).total_seconds() for r in requests if r.approved is not None and inside(r.approved)]
    # "Requests that a policy approved, divided by requests that matched a policy (approved, or stopped by a guard)".
    submitted = [r for r in requests if inside(r.created)]
    matched = [r for r in submitted if r.approval in ("auto", "fallback") or r.auto_fallback is not None]
    # "synced requests with no approval that counted for the platform group, divided by synced requests. A request with an
    # approval from before migration 0004 is in neither part".
    known = [r for r in synced if None not in r.counted_for]
    # "Requests in failed, sync_failed or reverted, divided by requests with merged_at. A request that failed before any merge
    # counts too".
    merges = [r for r in requests if inside(r.merged)]
    failures = [r for r in requests if r.status in FAILURES and inside(r.merged or r.finished)]
    return {
        "lead-time-auto-p90": Expected(percentile(auto, 0.9), len(auto)),
        "lead-time-approved-p90": Expected(percentile(people, 0.9), len(people)),
        "approval-turnaround-p50": Expected(percentile(waits, 0.5), len(waits)),
        "approval-turnaround-p90": Expected(percentile(waits, 0.9), len(waits)),
        "auto-approval-rate": _ratio(sum(1 for r in matched if r.approval == "auto"), len(matched)),
        "self-service-rate": _ratio(sum(1 for r in known if platform_group not in r.counted_for), len(known)),
        "change-failure-rate": _ratio(len(failures), len(merges)),
    }


def managed_coverage(clusters: Iterable[Mapping[str, int]]) -> Expected:
    """docs/17: "Managed namespaces divided by all namespaces minus the excluded ones", over each listed cluster's counts
    ({managed, unmanaged, excluded}, as Plan.counts gives them). `samples` is the namespaces counted."""
    managed = unmanaged = 0
    for counts in clusters:
        managed += counts["managed"]
        unmanaged += counts["unmanaged"]
    return _ratio(managed, managed + unmanaged)


def quota_efficiency(plan: Plan) -> Expected:
    """docs/17: "Median of used divided by quota, at the 14-day peak, for each namespace: the 14-day usage peak over the
    quota's hard value, the higher of CPU and memory ... A namespace with no quota or no usage figure is not counted"."""
    measured = [max(n.peaks[0] / (n.cpu[1] / 1000), n.peaks[1] / n.memory[1])
                for n in plan.namespaces if n.state == "managed" and n.peaks and n.cpu and n.memory]
    return Expected(statistics.median(measured) if measured else None, len(measured))


def capacity_freshness(snapshots: Mapping[str, datetime | None], now: datetime, stale_after_seconds: float) -> Expected:
    """docs/17: "Connected clusters of the served environments whose newest complete snapshot is no older than
    staleAfterIntervals snapshot intervals ..., divided by those clusters". `snapshots` names each such cluster with the time
    of its newest complete snapshot (None: it has none)."""
    limit = timedelta(seconds=stale_after_seconds)
    fresh = sum(1 for at in snapshots.values() if at is not None and now - at <= limit)
    return _ratio(fresh, len(snapshots))


def snapshot_times(plan: Plan, anchor: datetime, interval_seconds: int = 1800) -> dict[str, datetime]:
    """Expected snapshot buckets, on the worker's epoch-aligned grid."""
    if interval_seconds <= 0:
        raise ValueError("snapshot interval must be positive")
    times = {}
    for cluster, age in plan.snapshot_ages_by_cluster.items():
        at = anchor - timedelta(seconds=age)
        boundary = int(at.timestamp()) // interval_seconds * interval_seconds
        times[cluster] = datetime.fromtimestamp(boundary, tz=at.tzinfo)
    return times


def availability(statuses: Iterable[int]) -> Expected:
    """docs/17's API availability: "1 minus the requests with status 5xx, divided by all requests with a status other than
    4xx", from the statuses the run itself received."""
    counted = [s for s in statuses if not 400 <= s < 500]
    errors = sum(1 for s in counted if s >= 500)
    return Expected(1 - errors / len(counted) if counted else None, len(counted))


def near_limit(plan: Plan) -> int:
    """The quota list's `near-limit` count of the plan's namespaces: docs/01, "near limit (80% or more of any hard limit)",
    over requests.cpu, requests.memory and pods. In integers, so a share of exactly 80% is never a rounding question."""
    def near(pair: tuple[int, int] | None) -> bool:
        return pair is not None and pair[1] > 0 and 5 * pair[0] >= 4 * pair[1]

    return sum(1 for n in plan.namespaces if n.state == "managed" and (near(n.cpu) or near(n.memory) or near(n.pods)))
