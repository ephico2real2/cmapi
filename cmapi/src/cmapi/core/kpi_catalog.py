"""The KPIs of docs/17-kpis.md, as data: each one's ID, name, group, unit, target and the window it is measured over (#147, #311).

docs/17 is the one definition. GET /api/v1/admin/kpi answers one row for each KPI here, whether cmapi computes it or not, so
the KPIs tab has a field for each card (#147): a KPI that cmapi does not compute has a null value and says why
(`unavailableReason`), never 0. tests/service/test_kpis.py holds this catalog to docs/17's table.

The target is a threshold too, so the API, not the page, says whether a value is on target (#311). Every target is proposed
until the owner agrees it (docs/17, "How to read the status"); `targetStatus` says so.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Comparison = Literal["below", "atMost", "above", "atLeast"]
Result = Literal["on-target", "off-target", "tracked", "not-measured"]


@dataclass(frozen=True)
class Threshold:
    comparison: Comparison
    value: float

    def met(self, value: float) -> bool:
        return {"below": value < self.value, "atMost": value <= self.value,
                "above": value > self.value, "atLeast": value >= self.value}[self.comparison]


@dataclass(frozen=True)
class KpiDefinition:
    id: str
    name: str
    group: str                      # docs/17's groups: Delivery, Reliability and state, Capacity, System
    unit: str                       # seconds, ratio (0 to 1) or count
    target: str                     # the target as docs/17 words it
    threshold: Threshold | None     # None: tracked, no target
    window: str                     # what the value covers: 30d, 7d, now, latest-sweep, last-sample, month


DAY = 86_400.0
WINDOW_DAYS = 30                    # docs/01: "the service KPIs ... over the last 30 days"; the mockup's "30 days · {instance}"

# docs/17's table, in its order. "Under 1 business day" is read as 24 h: the mockup marks 26 h off target and 9.5 h on target,
# and a calendar figure needs no holiday calendar. The owner agrees each target before launch.
CATALOG: tuple[KpiDefinition, ...] = (
    KpiDefinition("lead-time-auto-p90", "Lead time, auto-approved (p90)", "Delivery", "seconds", "under 10 min",
                  Threshold("below", 600.0), "30d"),
    KpiDefinition("lead-time-approved-p90", "Lead time, with approval (p90)", "Delivery", "seconds", "under 1 business day",
                  Threshold("below", DAY), "30d"),
    KpiDefinition("approval-turnaround-p50", "Approval turnaround (p50)", "Delivery", "seconds", "4 h",
                  Threshold("atMost", 4 * 3600.0), "30d"),
    KpiDefinition("approval-turnaround-p90", "Approval turnaround (p90)", "Delivery", "seconds", "24 h",
                  Threshold("atMost", DAY), "30d"),
    KpiDefinition("auto-approval-rate", "Auto-approval rate", "Delivery", "ratio", "tracked", None, "30d"),
    KpiDefinition("change-failure-rate", "Change failure rate", "Delivery", "ratio", "under 5%", Threshold("below", 0.05), "30d"),
    KpiDefinition("api-availability", "API availability (30 d)", "Reliability and state", "ratio", "99.5% in a month",
                  Threshold("atLeast", 0.995), "30d"),
    KpiDefinition("system-headroom", "System headroom (p95, 7 d)", "System", "ratio", "under 80% for each component",
                  Threshold("below", 0.8), "7d"),
    KpiDefinition("cpu-saturation", "CPU saturation", "System", "ratio", "under 1% of periods", Threshold("below", 0.01),
                  "last-sample"),
    KpiDefinition("self-service-rate", "Self-service rate", "Delivery", "ratio", "over 80%", Threshold("above", 0.8), "30d"),
    KpiDefinition("drift-events", "Drift events (7 d)", "Reliability and state", "count", "0 in a week", Threshold("atMost", 0),
                  "7d"),
    KpiDefinition("expired-namespaces-cleaned", "Expired namespaces cleaned", "Reliability and state", "count", "0",
                  Threshold("atMost", 0), "now"),
    KpiDefinition("placement-accuracy", "Placement accuracy", "Capacity", "count", "0", Threshold("atMost", 0), "30d"),
    KpiDefinition("capacity-freshness", "Capacity freshness", "Capacity", "ratio", "100%", Threshold("atLeast", 1.0), "now"),
    KpiDefinition("cluster-headroom", "Cluster headroom", "Capacity", "ratio", "above 20% on each cluster, for each resource",
                  Threshold("above", 0.2), "now"),
    KpiDefinition("quota-efficiency", "Quota efficiency (median)", "Capacity", "ratio", "over 40%", Threshold("above", 0.4),
                  "latest-sweep"),
    KpiDefinition("capacity-recovered", "Capacity recovered", "Capacity", "count", "tracked", None, "month"),
    KpiDefinition("managed-coverage", "Managed coverage", "Reliability and state", "ratio", "90% within two quarters of launch",
                  Threshold("atLeast", 0.9), "now"),
    KpiDefinition("import-health", "Import health", "Reliability and state", "ratio", "100%", Threshold("atLeast", 1.0), "now"),
    KpiDefinition("database-headroom", "Database headroom", "System", "ratio", "under 80%; more than 90 days",
                  Threshold("below", 0.8), "now"),
    KpiDefinition("backup-freshness", "Backup freshness", "System", "seconds", "under 26 h", Threshold("below", 26 * 3600.0),
                  "now"),
)
BY_ID = {k.id: k for k in CATALOG}

# Why a KPI that cmapi does not compute has no value: what it would be computed from, and why that is not here (docs/17).
NOT_COMPUTED: dict[str, str] = {
    "api-availability": "a Prometheus query over cmapi_http_requests_total; the API does not read Prometheus, and one process's "
                        "counter is not the instance's",
    "system-headroom": "a 95th percentile over 7 days needs the history of Prometheus; `components` gives each process's figures "
                       "now",
    "drift-events": "no code sees an OutOfSync state with no open request yet (docs/17)",
    "expired-namespaces-cleaned": "not computed yet: it joins each namespace past its grace (GET /api/v1/expirations) with the "
                                  "open delete requests and the prunes waiting over 24 h, and docs/17 marks it designed",
    "placement-accuracy": "the 30-day placement backtest is not built (docs/17)",
    "cluster-headroom": "cmapi_cluster_quota_headroom is not built (docs/17)",
    "capacity-recovered": "rightsizing recommendations are not built (docs/17)",
    "import-health": "token_renew keeps no history of when each import token was replaced, so the share replaced before 90% of "
                     "its life is not known (docs/17)",
    "database-headroom": "the volume's fill comes from kubelet_volume_stats in Prometheus, which the API does not read; "
                         "`database` gives the connections",
    "backup-freshness": "no backup tool reports a last good backup for this database (docs/17)",
}


def result(definition: KpiDefinition, value: float | None) -> Result:
    """Where a value stands against its target. A KPI with no target is tracked; a value not measured is not-measured."""
    if value is None:
        return "not-measured"
    if definition.threshold is None:
        return "tracked"
    return "on-target" if definition.threshold.met(value) else "off-target"


def row(kpi_id: str, value: float | None, source: str, *, samples: int | None = None,
        unavailable: str | None = None) -> dict:
    """One row of GET /api/v1/admin/kpi's `kpis`. `unavailable` says why a KPI that cmapi computes has no value now (an empty
    denominator, no sweep yet); a KPI that cmapi does not compute takes NOT_COMPUTED's reason."""
    d = BY_ID[kpi_id]
    reason = None if value is not None else (unavailable or NOT_COMPUTED.get(kpi_id) or "nothing was measured in the window")
    return {"id": d.id, "name": d.name, "group": d.group, "value": value, "unit": d.unit, "target": d.target,
            "targetStatus": "proposed",
            "threshold": None if d.threshold is None else {"comparison": d.threshold.comparison, "value": d.threshold.value},
            "result": result(d, value), "window": d.window, "samples": samples, "source": source,
            "unavailableReason": reason}
