"""Capacity over time, from the stored snapshots (#27; docs/02, "Cluster and fleet capacity"): one cluster's history, the
fleet's history by group, and the forecast. Pure functions of the snapshot rows and each cluster's size; the routes read the
rows (plugins/capacity/router.py).

    | GET /api/v1/clusters/{clusterId}/capacity/history?from=&to=&scope=&resolution=interval|1h|1d | Time series of the same fields |
    | GET /api/v1/capacity/history?groupBy=&clusterSelector=&from=&to=&resolution=1h|1d              | Fleet aggregates over time     |
    | GET /api/v1/capacity/forecast?groupBy=&clusterSelector=                                        | Days until each group's commitment crosses its target, from a 90-day trend |

**Buckets.** "Snapshot times are floored to the interval boundary, so history buckets line up across clusters. If the
interval changes, history is resampled to the coarser of the two." A bucket of 1h or 1d holds the complete rows taken in it:
the gauges (capacity, allocatable, requested, limits, committed, average use) are their mean over the bucket, the peak is the
highest peak. `samples` counts the complete rows and `expected` how many the interval gives, so a gap is seen, never filled.
A bucket with no complete row has null figures. Each figure that any row of the bucket lacks is null: "never a partial sum
shown as the whole" (capacity/snapshots.py).

**Groups** follow docs/02's "Aggregation rules": sums of the additive figures; commitment and utilisation recomputed from
the summed numerator and denominator; headroom the sum of each cluster's headroom floored at 0; the peak an upper bound
(`coincidentPeakUpper`); a cluster with no complete row in a bucket left out of that bucket and counted in `coverage`.

**Forecast.** docs/02, "Capacity forecasting": "fits a linear trend to 90 days of capacity_snapshots for quota committed and
requested ... It returns insufficient-history until 30 days of snapshots exist." The fit is ordinary least squares over the
group's daily commitment, the method of Prometheus's `predict_linear` (promql/functions.go, read 2026-12-02: "linearRegression
performs a least-square linear regression analysis on the provided SamplePairs. It returns the slope, and the intercept
value"). A day counts only when every cluster of the group has a complete snapshot that day, so a cluster's gap never reads
as a drop in commitment. The target is the environment's capacity.yaml `targets.commitment` (warn and critical); a group of
several environments takes the strictest.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Iterable, Mapping, Sequence

from cmapi.capacity.snapshots import floor_to_interval

RESOLUTIONS = {"interval": None, "1h": 3600, "1d": 86_400}
FLEET_RESOLUTIONS = ("1h", "1d")
# The longest span one call may ask for, per resolution: about 1,500 points of a 30-minute interval, and 13 months by day.
MAX_SPAN = {"interval": timedelta(days=31), "1h": timedelta(days=93), "1d": timedelta(days=395)}
GAUGES = ("capacity", "allocatable", "requested", "limits", "quotaCommitted", "usedAvg")
RESOURCES = ("cpu", "memory")
FORECAST_DAYS = 90                      # docs/02: "a 90-day trend"
MIN_HISTORY_DAYS = 30                   # docs/02: "insufficient-history until 30 days of snapshots exist"


@dataclass(frozen=True)
class Size:
    """What a cluster's commitment is measured against: clusters.yaml simulatedCapacity when set (constant), else each point's
    allocatable; times the environment's or the cluster's overcommit (core/capacity.py, the Capacity tab's own rule)."""
    simulated: Mapping[str, Decimal] | None
    overcommit: Mapping[str, Decimal]


def _mean(values: list[float | None]) -> float | None:
    if not values or any(v is None for v in values):
        return None
    return sum(values) / len(values)            # type: ignore[arg-type]


def _max(values: list[float | None]) -> float | None:
    if not values or any(v is None for v in values):
        return None
    return max(values)                          # type: ignore[type-var]


def _resource_point(rows: Sequence[Any], resource: str, size: Size | None) -> dict[str, float | None]:
    out: dict[str, float | None] = {k: _mean([(getattr(r, resource) or {}).get(k) for r in rows]) for k in GAUGES}
    out["usedPeak"] = _max([(getattr(r, resource) or {}).get("usedPeak") for r in rows])
    base = None
    if size is not None:
        base = float(size.simulated[resource]) if size.simulated else out["allocatable"]
    limit = base * float(size.overcommit[resource]) if base is not None and size is not None else None
    committed = out["quotaCommitted"]
    out["limit"] = limit
    out["commitment"] = committed / limit if committed is not None and limit else None
    return out


def point(at: datetime, rows: Sequence[Any], expected: int, size: Size | None) -> dict[str, Any]:
    """One bucket of one scope, from its rows (complete or not). Amounts in cores and bytes."""
    good = [r for r in rows if r.complete]
    if not good:
        details = sorted({r.detail for r in rows if r.detail})
        return {"at": at, "complete": False, "samples": 0, "expected": expected,
                "detail": "; ".join(details)[:300] if details else "no snapshot in this bucket",
                "cpu": None, "memory": None, "pods": None, "nodes": None}
    pods = {k: _mean([(r.pods or {}).get(k) for r in good]) for k in ("allocatable", "running")}
    nodes = {k: _max([(r.nodes or {}).get(k) for r in good]) for k in ("total", "schedulable", "notReady")}
    return {"at": at, "complete": len(good) >= expected, "samples": len(good), "expected": expected,
            "detail": None if len(good) >= expected else f"{len(good)} of {expected} snapshots in this bucket",
            "cpu": _resource_point(good, "cpu", size), "memory": _resource_point(good, "memory", size),
            "pods": pods, "nodes": nodes}


def bucket(rows: Iterable[Any], resolution: str, size: Size | None) -> list[dict[str, Any]]:
    """The points of one scope's rows, oldest first. `interval`: one point per stored row."""
    rows = sorted(rows, key=lambda r: r.taken_at)
    width = RESOLUTIONS[resolution]
    if width is None:
        return [point(r.taken_at, [r], 1, size) for r in rows]
    groups: dict[datetime, list[Any]] = {}
    for r in rows:
        groups.setdefault(floor_to_interval(r.taken_at, width), []).append(r)
    out = []
    for at, members in sorted(groups.items()):
        interval = max(r.interval_seconds for r in members)        # the coarser of two intervals within one bucket
        out.append(point(at, members, max(1, width // interval), size))
    return out


# --------------------------------------------------------------------------- groups of clusters

def _sum_known(values: list[float | None]) -> float | None:
    """The sum, or None when any part is unknown."""
    if not values or any(v is None for v in values):
        return None
    return sum(values)                          # type: ignore[arg-type]


def group_point(at: datetime, members: Mapping[str, dict[str, Any] | None]) -> dict[str, Any]:
    """One bucket of a group: each member's point of that bucket, or None when it has none. A member whose point is not
    complete is left out and listed."""
    included = {cid: p for cid, p in members.items() if p is not None and p["cpu"] is not None}
    excluded = sorted(cid for cid in members if cid not in included)
    out: dict[str, Any] = {"at": at, "matching": len(members), "included": len(included),
                           "coverage": round(len(included) / len(members), 4) if members else 0.0, "excluded": excluded}
    for res in RESOURCES:
        pts = [p[res] for p in included.values()]
        if not pts:
            out[res] = None
            continue
        figures = {k: _sum_known([p[k] for p in pts]) for k in ("allocatable", "requested", "quotaCommitted", "usedAvg",
                                                                 "limit")}
        figures["coincidentPeakUpper"] = _sum_known([p["usedPeak"] for p in pts])
        heads = [None if p["limit"] is None or p["quotaCommitted"] is None else max(p["limit"] - p["quotaCommitted"], 0.0)
                 for p in pts]
        figures["headroom"] = _sum_known(heads)
        figures["commitment"] = (figures["quotaCommitted"] / figures["limit"]
                                 if figures["quotaCommitted"] is not None and figures["limit"] else None)
        figures["utilisation"] = (figures["usedAvg"] / figures["allocatable"]
                                  if figures["usedAvg"] is not None and figures["allocatable"] else None)
        out[res] = figures
    return out


def group_series(members: Mapping[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """The group's points: one per bucket that any member has a row in, each over the members' points of that bucket."""
    by_cluster = {cid: {p["at"]: p for p in pts} for cid, pts in members.items()}
    times = sorted({t for pts in by_cluster.values() for t in pts})
    return [group_point(t, {cid: pts.get(t) for cid, pts in by_cluster.items()}) for t in times]


# --------------------------------------------------------------------------- the forecast

def least_squares(xs: Sequence[float], ys: Sequence[float]) -> tuple[float, float] | None:
    """The slope and intercept of the ordinary least-squares line through the points; None with fewer than two distinct xs."""
    n = len(xs)
    if n < 2:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    var = sum((x - mx) ** 2 for x in xs)
    if var == 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / var
    return slope, my - slope * mx


def days_to(now_value: float, slope: float, target: float) -> float | None:
    """Days until a linear trend reaches `target`: 0 when it is already there, None when it is not rising."""
    if now_value >= target:
        return 0.0
    if slope <= 0:
        return None
    return round((target - now_value) / slope, 1)


def forecast(daily: Sequence[dict[str, Any]], today: date, targets: Mapping[str, float]) -> dict[str, Any]:
    """A group's forecast from its daily points (group_series at 1d over the last 90 days). Only the days where every member
    had a complete snapshot count (`coverage` 1)."""
    usable = [p for p in daily if p["included"] == p["matching"] and p["included"] > 0]
    out: dict[str, Any] = {"historyDays": len(usable), "state": "ok"}
    if len(usable) < MIN_HISTORY_DAYS:
        out["state"] = "insufficient-history"
    for res in RESOURCES:
        fig: dict[str, Any] = {"commitmentNow": None, "commitmentSlopePerDay": None, "requestRatioNow": None,
                               "requestRatioSlopePerDay": None, "daysToWarn": None, "daysToCritical": None,
                               "target": dict(targets)}
        if out["state"] == "ok":
            origin = usable[0]["at"]

            def fit(key: str, denominator: str | None = None) -> tuple[float, float] | None:
                xs, ys = [], []
                for p in usable:
                    f = p[res] or {}
                    v = f.get(key) if denominator is None else (
                        f[key] / f[denominator] if f.get(key) is not None and f.get(denominator) else None)
                    if v is not None:
                        xs.append((p["at"] - origin).total_seconds() / 86_400)
                        ys.append(v)
                if len(xs) < MIN_HISTORY_DAYS:
                    return None
                line = least_squares(xs, ys)
                if line is None:
                    return None
                x_now = (datetime.combine(today, datetime.min.time(), timezone.utc) - origin).total_seconds() / 86_400
                return line[0], line[1] + line[0] * x_now

            c = fit("commitment")
            if c is not None:
                slope, now_value = c
                fig.update(commitmentNow=round(now_value, 4), commitmentSlopePerDay=round(slope, 6),
                           daysToWarn=days_to(now_value, slope, targets["warn"]),
                           daysToCritical=days_to(now_value, slope, targets["critical"]))
            r = fit("requested", "allocatable")
            if r is not None:
                fig.update(requestRatioNow=round(r[1], 4), requestRatioSlopePerDay=round(r[0], 6))
        out[res] = fig
    return out


# --------------------------------------------------------------------------- the API's units

def api_resource(resource: str, f: Mapping[str, float | None] | None) -> dict[str, Any] | None:
    """CPU in millicores and memory in bytes, whole numbers; ratios to four places."""
    if f is None:
        return None
    out: dict[str, Any] = {"unit": "millicores" if resource == "cpu" else "bytes"}
    for k, v in f.items():
        if k in ("commitment", "utilisation"):
            out[k] = None if v is None else round(v, 4)
        else:
            out[k] = None if v is None else int(round(v * 1000)) if resource == "cpu" else int(round(v))
    return out


def api_point(p: Mapping[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in p.items() if k not in RESOURCES}
    for res in RESOURCES:
        out[res] = api_resource(res, p.get(res))
    if out.get("pods") is not None:
        out["pods"] = {k: None if v is None else int(round(v)) for k, v in out["pods"].items()}
    if out.get("nodes") is not None:
        out["nodes"] = {k: None if v is None else int(v) for k, v in out["nodes"].items()}
    return out
