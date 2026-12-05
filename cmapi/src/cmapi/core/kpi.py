"""System metrics, self-reported (docs/01, "System metrics, self-reported"): one definition per
figure, rendered to /metrics by prometheus_client collectors and to GET /admin/kpi as JSON, so
the page and Prometheus read one collector and cannot drift.

The pod's own cgroup v2 files are what the kernel limits and OOM-kills on. A value that cannot
be measured (cgroup v1, a limit of max, a database that does not answer) is omitted from
/metrics and reads unavailable in the JSON, never 0.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from prometheus_client import REGISTRY
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily
from sqlalchemy import text

from cmapi.core.component_samples import absent_components, components, highest, pod_name, view
from cmapi.core.kpi_catalog import CATALOG, WINDOW_DAYS, row as kpi_row
from cmapi.core.naming import reserved
from cmapi.core.observability import log
from cmapi.core.reports import capacity_freshness, quota_efficiency

CGROUP = Path("/sys/fs/cgroup")
COMPONENT = os.environ.get("CMAPI_COMPONENT", "api")


def _read(name: str) -> str | None:
    try:
        return (CGROUP / name).read_text().strip()
    except OSError:
        return None


def cgroup_figures() -> dict[str, Any]:
    """memory.current, memory.max, cpu.max and cpu.stat, or unavailable where the file or value is not there."""
    out: dict[str, Any] = {"component": COMPONENT, "memoryBytes": None, "memoryLimitBytes": None, "cpuUsageSeconds": None,
                           "cpuLimitCores": None, "cpuPeriods": None, "cpuThrottledPeriods": None, "cpuThrottledSeconds": None}
    mem = _read("memory.current")
    if mem is not None and mem.isdigit():
        out["memoryBytes"] = int(mem)
    lim = _read("memory.max")
    if lim is not None and lim.isdigit():
        out["memoryLimitBytes"] = int(lim)
    cpu_max = _read("cpu.max")
    if cpu_max:
        quota, _, period = cpu_max.partition(" ")
        if quota.isdigit() and period.isdigit():
            out["cpuLimitCores"] = int(quota) / int(period)
    stat = _read("cpu.stat")
    if stat:
        kv = dict(line.split(" ", 1) for line in stat.splitlines() if " " in line)
        if "usage_usec" in kv:
            out["cpuUsageSeconds"] = int(kv["usage_usec"]) / 1e6
        if "nr_periods" in kv:
            out["cpuPeriods"] = int(kv["nr_periods"])
            out["cpuThrottledPeriods"] = int(kv.get("nr_throttled", 0))
            out["cpuThrottledSeconds"] = int(kv.get("throttled_usec", 0)) / 1e6
    return out


class CgroupCollector:
    """Exports the cgroup figures as cmapi_process_* with the component label; absent when unavailable."""

    def collect(self):
        f = cgroup_figures()
        labels = ["component"]
        if f["memoryBytes"] is not None:
            g = GaugeMetricFamily("cmapi_process_memory_bytes", "cgroup memory.current", labels=labels)
            g.add_metric([f["component"]], f["memoryBytes"])
            yield g
        if f["memoryLimitBytes"] is not None:
            g = GaugeMetricFamily("cmapi_process_memory_limit_bytes", "cgroup memory.max", labels=labels)
            g.add_metric([f["component"]], f["memoryLimitBytes"])
            yield g
        if f["cpuUsageSeconds"] is not None:
            c = CounterMetricFamily("cmapi_process_cpu_usage_seconds", "cgroup cpu.stat usage", labels=labels)
            c.add_metric([f["component"]], f["cpuUsageSeconds"])
            yield c
        if f["cpuLimitCores"] is not None:
            g = GaugeMetricFamily("cmapi_process_cpu_limit_cores", "cgroup cpu.max", labels=labels)
            g.add_metric([f["component"]], f["cpuLimitCores"])
            yield g
        if f["cpuPeriods"] is not None:
            for name, key in (("cmapi_process_cpu_periods", "cpuPeriods"),
                              ("cmapi_process_cpu_throttled_periods", "cpuThrottledPeriods"),
                              ("cmapi_process_cpu_throttled_seconds", "cpuThrottledSeconds")):
                c = CounterMetricFamily(name, "cgroup cpu.stat", labels=labels)
                c.add_metric([f["component"]], f[key])
                yield c


def namespace_counts(registry: Any, reserved_patterns: tuple[str, ...]) -> dict[str, dict[str, int]]:
    """cluster ID -> {managed, unmanaged, excluded}, from the watch cache of each cluster whose namespaces are listed.

    managed: the label cmapi.net/managed=true. excluded: a name that nobody may ask for (core/naming.py: the built-in names
    and the instance's reservedPatterns), so cmapi can never manage it. unmanaged: each other namespace. A cluster with no
    cache, or whose first list has not ended, has no entry: not measured, never 0. docs/17, "Managed coverage"."""
    out: dict[str, dict[str, int]] = {}
    for cluster_id, st in sorted(registry.clusters.items()):
        cache = st.cache
        if cache is None or cache.state["Namespace"].last_good is None:
            continue
        counts = {"managed": 0, "unmanaged": 0, "excluded": 0}
        for obj in cache.all("Namespace"):
            meta = obj["metadata"]
            if (meta.get("labels") or {}).get("cmapi.net/managed") == "true":
                counts["managed"] += 1
            elif reserved(meta["name"], reserved_patterns) is not None:
                counts["excluded"] += 1
            else:
                counts["unmanaged"] += 1
        out[cluster_id] = counts
    return out


class NamespacesCollector:
    """Exports cmapi_namespaces{cluster_id, state} from the watch caches at each scrape (#172). The source is set by
    register_collectors, so a process with no registry exports no sample."""

    def __init__(self) -> None:
        self.registry: Any = None
        self.reserved_patterns: tuple[str, ...] = ()

    def collect(self):
        g = GaugeMetricFamily("cmapi_namespaces", "Namespaces by management state: managed, unmanaged or excluded",
                              labels=["cluster_id", "state"])
        if self.registry is not None:
            for cluster_id, counts in namespace_counts(self.registry, self.reserved_patterns).items():
                for state, n in counts.items():
                    g.add_metric([cluster_id, state], n)
        yield g


_namespaces = NamespacesCollector()
_registered = False


def register_collectors(registry: Any = None, reserved_patterns: tuple[str, ...] = ()) -> None:
    """Registers the collectors one time for the process. `registry` is the ClusterRegistry whose watch caches give
    cmapi_namespaces; the last caller's registry is the one that is read (a process has one)."""
    global _registered
    if registry is not None:
        _namespaces.registry, _namespaces.reserved_patterns = registry, tuple(reserved_patterns)
    if not _registered:
        REGISTRY.register(CgroupCollector())
        REGISTRY.register(_namespaces)
        _registered = True


def managed_coverage(registry: Any, reserved_patterns: Iterable[str]) -> tuple[float | None, int]:
    """docs/17's managed coverage for the instance: managed / (managed + unmanaged) over every listed cluster, from the same
    count as cmapi_namespaces. None when no cluster's namespaces are listed. The second figure is the namespaces counted."""
    managed = unmanaged = 0
    for counts in namespace_counts(registry, tuple(reserved_patterns)).values():
        managed += counts["managed"]
        unmanaged += counts["unmanaged"]
    total = managed + unmanaged
    return (managed / total if total else None), total


# The age of the oldest open transaction in cmapi's database, other than this read's own (#974). pg_stat_activity has a row for
# each process of the server, so on a server that cmapi shares (docs/12) another database's transaction would read as cmapi's,
# though it does not hold back the vacuum of cmapi's tables. 'idle in transaction' counts: an open transaction holds back vacuum.
# clock_timestamp(), not now(): now() is when this read's transaction began, before its activity snapshot, so a transaction
# begun in between would read a negative age. The snapshot then stays for the read's transaction while clock_timestamp() runs
# on, so this is the read's first statement (database_figures). docs/17, "The database figures", quotes the sources.
OLDEST_TRANSACTION = ("SELECT extract(epoch FROM clock_timestamp() - min(xact_start)) FROM pg_stat_activity "
                      "WHERE datname = current_database() AND pid <> pg_backend_pid() AND state <> 'idle' "
                      "AND xact_start IS NOT NULL")


def database_figures(db: Any) -> dict[str, Any]:
    """Pool, connections, size and WAL; each unavailable when the query cannot run."""
    out: dict[str, Any] = {"poolSize": None, "poolInUse": None, "connections": None, "connectionsMax": None,
                           "sizeBytes": None, "walBytes": None, "oldestTransactionSeconds": None}
    try:
        pool = db.engine.pool
        out["poolSize"] = pool.size()
        out["poolInUse"] = pool.checkedout()
    except Exception:                                                 # noqa: BLE001
        pass
    try:
        with db.engine.connect() as c:
            oldest = c.execute(text(OLDEST_TRANSACTION)).scalar()     # first: it takes the activity snapshot its age is against
            out["connections"] = c.execute(text("SELECT count(*) FROM pg_stat_activity")).scalar()
            out["connectionsMax"] = int(c.execute(text("SHOW max_connections")).scalar())
            out["sizeBytes"] = int(c.execute(text("SELECT pg_database_size(current_database())")).scalar())
            out["oldestTransactionSeconds"] = float(oldest) if oldest is not None else 0.0
            try:
                out["walBytes"] = int(c.execute(text("SELECT coalesce(sum(size), 0) FROM pg_ls_waldir()")).scalar())
            except Exception:                                         # noqa: BLE001 - needs pg_monitor
                out["walBytes"] = None
    except Exception:                                                 # noqa: BLE001
        pass
    return out


# The delivery KPIs that cmapi computes from change_requests (docs/17-kpis.md). Each is measured over a window [since, until): a
# request counts in the window of the moment that completes its measure, as DORA measures "over a period of time"
# (https://dora.dev/guides/dora-metrics/, read 2026-12-02): a lead time when the request is synced, an approval turnaround
# when people's decision is made, a change failure when the request is merged, the auto-approval rate when it is submitted.
# GET /admin/kpi asks for the last 30 days (kpi_catalog.WINDOW_DAYS), the monthly export for each calendar month, by cluster
# and by team (jobs/kpi_export.py). The ID is the contract: docs/17 and the portal name a KPI by it.
OPEN_TO_SYNCED = "extract(epoch FROM finished_at - created_at)"
# People's decision is the request's `approved` event: the lifecycle writes it once, when :approve meets the count
# (routers/requests.py). approved_at is not it: a :retry from failed moves the request to approved again and sets approved_at
# again (core/db/repo.py, RequestRepo.move), and the time a failed request waited is not time waiting for approvers (#889).
DECIDED_AT = ("(SELECT min(e.at) FROM request_events e WHERE e.request_id = change_requests.request_id "
              "AND e.event = 'approved')")
SUBMIT_TO_DECIDED = f"extract(epoch FROM {DECIDED_AT} - created_at)"
AUTO = "requirement->>'auto' LIKE 'auto:%'"
SCOPE = ("(CAST(:cluster AS text) IS NULL OR cluster_id = CAST(:cluster AS text)) "
         "AND (CAST(:team AS text) IS NULL OR team = CAST(:team AS text))")
DELIVERY = ("lead-time-auto-p90", "lead-time-approved-p90", "approval-turnaround-p50", "approval-turnaround-p90",
            "auto-approval-rate", "self-service-rate", "change-failure-rate")


def database_kpis(session: Any, platform_group: str, since: datetime, until: datetime, *, cluster_id: str | None = None,
                  team: str | None = None) -> list[dict[str, Any]]:
    """Each delivery KPI over [since, until), for the instance or one cluster or one team, with the number of requests it was
    computed from (`samples`). A value is None when no request is in its denominator: not measured, never 0.

    `platform_group` is the approving group of the platform team: approval-rules.yaml `defaults.group`, the group that each
    threshold adds. The self-service rate counts the requests that needed no approval from it."""
    bind = {"since": since, "until": until, "cluster": cluster_id, "team": team, "platform": platform_group}

    def one(sql: str) -> Any:
        return session.execute(text(sql), bind).scalar()

    def within(column: str) -> str:
        return f"{column} >= :since AND {column} < :until AND {SCOPE}"

    def count(where: str) -> int:
        return int(one(f"SELECT count(*) FROM change_requests WHERE {where}") or 0)

    def ratio(numerator: str, denominator: str) -> tuple[float | None, int]:
        # Each part is counted as it is written: a change failure need not be one of the window's merges.
        bottom = count(denominator)
        return ((count(numerator) / bottom) if bottom else None), bottom

    def percentile(p: float, expression: str, where: str) -> tuple[float | None, int]:
        n = count(where)
        value = one(f"SELECT percentile_cont({p}) WITHIN GROUP (ORDER BY {expression}) FROM change_requests WHERE {where}")
        return (float(value) if value is not None else None), n

    synced = f"status = 'synced' AND finished_at IS NOT NULL AND {within('finished_at')}"
    decided_by_people = f"EXISTS (SELECT 1 FROM request_events e WHERE e.request_id = change_requests.request_id " \
                        f"AND e.event = 'approved' AND e.at >= :since AND e.at < :until) AND {SCOPE}"
    # A request with an approval from before migration 0004 has no stored slot, so it is in neither part of the rate.
    slot_known = ("NOT EXISTS (SELECT 1 FROM approvals a WHERE a.request_id = change_requests.request_id "
                  "AND a.counted_for IS NULL)")
    without_platform = ("NOT EXISTS (SELECT 1 FROM approvals a WHERE a.request_id = change_requests.request_id "
                        "AND a.counted_for = :platform)")
    matched = f"(({AUTO}) OR requirement->>'autoFallback' IS NOT NULL) AND {within('created_at')}"
    # A failure counts at its merge, as before, or when it finished if it never merged: `failed` is always before a merge, and
    # so is a `sync_failed` of an apply before the merge (core/lifecycle.py, #286). docs/17: "go wrong after approval".
    failed = f"status IN ('failed', 'sync_failed', 'reverted') AND {within('coalesce(merged_at, finished_at)')}"
    values = {
        "lead-time-auto-p90": (*percentile(0.9, OPEN_TO_SYNCED, f"{synced} AND {AUTO}"),
                               "database: submit to synced, requests that a policy approved, synced in the window"),
        "lead-time-approved-p90": (*percentile(0.9, OPEN_TO_SYNCED, f"{synced} AND requirement->>'auto' IS NULL"),
                                   "database: submit to synced, requests that people approved, synced in the window"),
        "approval-turnaround-p50": (*percentile(0.5, SUBMIT_TO_DECIDED, decided_by_people),
                                    "database: submit to people's approval, approved in the window"),
        "approval-turnaround-p90": (*percentile(0.9, SUBMIT_TO_DECIDED, decided_by_people),
                                    "database: submit to people's approval, approved in the window"),
        "auto-approval-rate": (*ratio(f"({AUTO}) AND {within('created_at')}", matched),
                               "database: requests that a policy approved over requests that matched a policy, submitted "
                               "in the window"),
        "self-service-rate": (*ratio(f"{synced} AND {slot_known} AND {without_platform}", f"{synced} AND {slot_known}"),
                              f"database: synced requests with no approval that counted for {platform_group}, over synced "
                              "requests, synced in the window"),
        "change-failure-rate": (*ratio(failed, f"merged_at IS NOT NULL AND {within('merged_at')}"),
                                "database: failed, sync_failed or reverted requests over merges in the window, counting "
                                "pre-merge failures when they finished"),
    }
    return [kpi_row(kpi_id, value, source, samples=n) for kpi_id, (value, n, source) in values.items()]


def kpi_report(ctx: Any, now: datetime | None = None) -> dict[str, Any]:
    """GET /api/v1/admin/kpi: each component's figures, the database's, and one row for each KPI of docs/17, measured or with
    the reason it is not (#147, #311)."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=WINDOW_DAYS)
    thresholds = ((ctx.capacity_cfg or {}).get("kpi") or {}).get("thresholds") or {
        "memoryPercent": 80, "cpuPercent": 80, "throttledPercent": 1, "dbConnectionsPercent": 80, "dbVolumePercent": 80,
        "backupMaxAgeHours": 26}
    db = database_figures(ctx.db)
    rows: dict[str, dict[str, Any]] = {}
    unread: str | None = None
    comps: list[dict[str, Any]] = []
    absent: list[dict[str, str]] = []
    try:
        with ctx.db.session() as s:
            for r in database_kpis(s, ctx.cfg.approvals.defaults["group"], since, now):
                rows[r["id"]] = r
            comps, absent = components(s, now, own=(COMPONENT, pod_name(), cgroup_figures()))
            served = list(ctx.cfg.allowed_environments)
            environment_of = {cid: st.environment for cid, st in ctx.registry.clusters.items()}
            eff = quota_efficiency(s, environment_of, served)
            rows["quota-efficiency"] = kpi_row(
                "quota-efficiency", eff.median,
                "database: median over namespaces of the 14-day usage peak over the quota (the higher of CPU and memory), "
                "from each cluster's latest usage sweep", samples=len(eff.measured),
                unavailable=None if eff.measured else "no usage sweep has measured a namespace with a quota")
            fresh, clusters = capacity_freshness(s, ctx.registry, served, ctx.capacity.stale_after_seconds, now)
            rows["capacity-freshness"] = kpi_row(
                "capacity-freshness", fresh, "database: connected clusters whose newest complete capacity snapshot is newer "
                f"than {ctx.capacity.stale_after_seconds // 60} min, over connected clusters", samples=clusters,
                unavailable=None if clusters else "no connected cluster of a served environment")
    except Exception as exc:                                          # noqa: BLE001 - a database that does not answer: no figure, not a zero
        log.warning("kpi_database_unavailable", error=str(exc)[:200])
        rows.clear()
        unread = "the database did not answer"
        comps = [_own_now()]
        absent = absent_components(comps, unread)
    coverage, counted = managed_coverage(ctx.registry, ctx.pipeline.reserved)
    rows["managed-coverage"] = kpi_row(
        "managed-coverage", coverage, "watch caches: managed namespaces over managed and unmanaged ones (cmapi_namespaces)",
        samples=counted, unavailable=None if counted else "no cluster's namespaces are listed")
    saturation = highest(c["cpuThrottledRatio"] for c in comps)
    rows["cpu-saturation"] = kpi_row(
        "cpu-saturation", saturation, "component_samples: throttled CPU periods over periods between each process's last two "
                                      "samples, the highest component",
        samples=sum(1 for c in comps if c["cpuThrottledRatio"] is not None),
        unavailable=None if saturation is not None else "no process has two samples with CPU periods: no CPU limit, or "
                                                        "not sampled twice yet")
    kpis = [rows.get(d.id) or kpi_row(d.id, None, "database" if d.id in DELIVERY else "not computed by cmapi",
                                      unavailable=unread if d.id in DELIVERY + ("quota-efficiency", "capacity-freshness") else None)
            for d in CATALOG]
    return {"instance": ctx.cfg.name, "window": {"since": since, "until": now, "days": WINDOW_DAYS}, "thresholds": thresholds,
            "components": comps, "absentComponents": absent, "database": db, "kpis": kpis,
            "unavailable": "a null value means not measured, never zero"}


def _own_now() -> dict[str, Any]:
    """This process's figures now, with no rate: its component when the database cannot be read."""
    return view(COMPONENT, pod_name(), cgroup_figures(), datetime.now(timezone.utc), None, None)
