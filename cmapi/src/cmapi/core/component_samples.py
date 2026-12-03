"""Each component's own cgroup figures, shared through the database, with a CPU rate (#147, #311).

GET /api/v1/admin/kpi answered with the figures of the one process that served the call, so the KPIs tab could not show the
worker, and a CPU figure was the time used since the container started, which says nothing about use now. docs/01, "System
metrics, self-reported": "rate(usage) / limit is utilisation".

Each api and worker process writes its own row of component_samples every SAMPLE_SECONDS (a thread in the API, the worker's
loop): the new sample, and the one before it. A rate is the change of a cumulative cgroup counter between the two samples,
divided by the seconds between them, as Prometheus's rate() is "the per-second average rate of increase of the time series in
the range vector" (https://prometheus.io/docs/prometheus/latest/querying/functions/, read 2026-12-02). A counter that went
down was reset (a container restart starts a new cgroup). rate() adjusts for a reset and extrapolates over its range; with
two samples cmapi has nothing to adjust with, so a pair with a counter that went down gives no rate at all (its counters
are of two cgroups), and the next pair does.

A row older than STALE_SECONDS is a process that stopped: it is not shown. A row older than PRUNE_AFTER is deleted by the
next writer, so a pod that is gone leaves no row behind.
"""
from __future__ import annotations

import socket
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from cmapi.core.db.models import ComponentSampleRow
from cmapi.core.observability import log

SAMPLE_SECONDS = 30
STALE_SECONDS = 3 * SAMPLE_SECONDS      # three missed samples: the process is gone or stuck
PRUNE_AFTER = timedelta(hours=1)
# The components of docs/01 ("component (api, worker, capacity)"). cmapi-capacity is not a process of this build: the
# capacity jobs (capacity_snapshot, usage_sweep) run in the worker, docs/01's embedded mode.
COMPONENTS = ("api", "worker", "capacity")
NOT_DEPLOYED = {"capacity": "cmapi-capacity is not a process of this build: its jobs (capacity_snapshot, usage_sweep) run in "
                            "the worker, docs/01's embedded mode, so the worker's figures include them"}


def pod_name() -> str:
    """The pod's name: Kubernetes sets a container's hostname to it."""
    return socket.gethostname()


def record(session: Any, component: str, pod: str, figures: Mapping[str, Any], at: datetime) -> None:
    """Writes this process's sample and keeps the one before it, in one statement; deletes rows that stopped long ago."""
    stmt = insert(ComponentSampleRow).values(component=component, pod=pod, sampled_at=at, figures=dict(figures))
    session.execute(stmt.on_conflict_do_update(
        index_elements=[ComponentSampleRow.component, ComponentSampleRow.pod],
        set_={"previous_at": ComponentSampleRow.sampled_at, "previous": ComponentSampleRow.figures,
              "sampled_at": stmt.excluded.sampled_at, "figures": stmt.excluded.figures}))
    session.execute(delete(ComponentSampleRow).where(ComponentSampleRow.sampled_at < at - PRUNE_AFTER))


CPU_COUNTERS = ("cpuUsageSeconds", "cpuPeriods", "cpuThrottledPeriods", "cpuThrottledSeconds")   # cumulative, of cpu.stat


def _delta(now: Mapping[str, Any], before: Mapping[str, Any] | None, key: str) -> float | None:
    """The increase of a cumulative figure between two samples; None when either lacks it or it went down (a reset)."""
    if before is None or now.get(key) is None or before.get(key) is None:
        return None
    change = float(now[key]) - float(before[key])
    return change if change >= 0 else None


def view(component: str, pod: str, figures: Mapping[str, Any], at: datetime, previous: Mapping[str, Any] | None,
         previous_at: datetime | None) -> dict[str, Any]:
    """One component of the answer: the figures of the newest sample, and the CPU rate and throttled share since the one
    before it. Both rates are None when there is no earlier sample, the seconds between are not above 0, or any CPU counter
    went down: the container restarted between the two, so no counter of the pair measures one cgroup."""
    seconds = (at - previous_at).total_seconds() if previous is not None and previous_at is not None else None
    cores = throttled = None
    reset = previous is not None and any(figures.get(k) is not None and previous.get(k) is not None
                                         and figures[k] < previous[k] for k in CPU_COUNTERS)
    if seconds and seconds > 0 and not reset:
        used = _delta(figures, previous, "cpuUsageSeconds")
        cores = used / seconds if used is not None else None
        periods = _delta(figures, previous, "cpuPeriods")
        hit = _delta(figures, previous, "cpuThrottledPeriods")
        throttled = hit / periods if periods and hit is not None else None
    limit = figures.get("cpuLimitCores")
    memory, memory_limit = figures.get("memoryBytes"), figures.get("memoryLimitBytes")
    return {**{k: figures.get(k) for k in ("memoryBytes", "memoryLimitBytes", "cpuUsageSeconds", "cpuLimitCores", "cpuPeriods",
                                           "cpuThrottledPeriods", "cpuThrottledSeconds")},
            "component": component, "pod": pod, "measuredAt": at.timestamp(),
            "intervalSeconds": seconds if cores is not None or throttled is not None else None,
            "cpuCores": cores, "cpuRatio": cores / limit if cores is not None and limit else None,
            "cpuThrottledRatio": throttled,
            "memoryRatio": memory / memory_limit if memory is not None and memory_limit else None}


def components(session: Any, now: datetime, own: tuple[str, str, Mapping[str, Any]] | None = None
               ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Every process that sampled itself within STALE_SECONDS, by component then pod, and each component of COMPONENTS that
    none reports, with why. `own` is (component, pod, figures read now) of the process that answers: it is shown with those
    figures, and no rate, only while it has no sample of its own stored (its sampler has not written yet, or is off)."""
    rows = list(session.scalars(select(ComponentSampleRow)
                                .where(ComponentSampleRow.sampled_at >= now - timedelta(seconds=STALE_SECONDS))))
    out = [view(r.component, r.pod, r.figures, r.sampled_at, r.previous, r.previous_at) for r in rows]
    if own is not None and not any((v["component"], v["pod"]) == own[:2] for v in out):
        out.append(view(own[0], own[1], own[2], now, None, None))
    out.sort(key=lambda v: (COMPONENTS.index(v["component"]) if v["component"] in COMPONENTS else len(COMPONENTS),
                            v["component"], v["pod"]))
    return out, absent_components(out)


def absent_components(present: Iterable[Mapping[str, Any]], unread: str | None = None) -> list[dict[str, str]]:
    """Each component of COMPONENTS that no process of `present` reports, with why. `unread` is why the samples could not be
    read at all: then no process is known to have stopped."""
    seen = {v["component"] for v in present}
    return [{"component": c, "reason": NOT_DEPLOYED.get(c) or unread or f"no {c} process has sampled itself in the last "
                                                                          f"{STALE_SECONDS} seconds"}
            for c in COMPONENTS if c not in seen]


def highest(values: Iterable[float | None]) -> float | None:
    measured = [v for v in values if v is not None]
    return max(measured) if measured else None


class Sampler:
    """Writes this process's sample every SAMPLE_SECONDS on a daemon thread until stopped. A failed write is logged and the
    next one is tried: the figures are a measurement, and the database being away must not stop the process."""

    def __init__(self, db: Any, component: str, read: Any, every: float = SAMPLE_SECONDS, pod: str | None = None):
        self.db, self.component, self.read, self.every = db, component, read, every
        self.pod = pod or pod_name()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def sample(self) -> None:
        try:
            with self.db.session() as s:
                record(s, self.component, self.pod, self.read(), datetime.now(timezone.utc))
        except Exception as exc:                                      # noqa: BLE001 - a measurement must not end the process
            log.warning("component_sample_failed", component=self.component, error=str(exc)[:200])

    def _run(self) -> None:
        while True:
            self.sample()
            if self._stop.wait(self.every):
                return

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name=f"component-sample-{self.component}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
