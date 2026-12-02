"""How long a cluster's platform Prometheus keeps its samples, read through the cluster's Thanos Querier (#763).

docs/02, "Onboarding becomes shorter", step 2: "preflight: the Thanos Route answers, retention is at least 15 days". docs/02,
"Retention limit": "Platform Prometheus keeps 15 days by default, and the in-cluster Thanos Querier has no long-term store
behind it, so any window over 14 days silently returns less data." The 14-day window of usage.py (WINDOW_DAYS) is the reason.

The value is Prometheus's own gauge, read with the same query, the same Route and the same reader grants as the usage reads
(thanos.py): prometheus/tsdb/db.go, `prometheus_tsdb_retention_limit_seconds`, "How long to retain samples in storage", set
from the time retention (openshift/prometheus release-4.18, Prometheus 2.55.1, tsdb/db.go). 0 is no time limit:
`BeyondTimeRetention` returns at once when "Time retention is disabled" (`db.opts.RetentionDuration == 0`), which is how
Prometheus runs when only a size limit is set (cmd/prometheus/main.go applies the 15d default only when "neither this flag nor
storage.tsdb.retention.size is set").

Only the platform Prometheus counts: the series of job prometheus-k8s in openshift-monitoring (cluster-monitoring-operator
release-4.18, assets/prometheus-k8s/service-monitor.yaml and service.yaml; prometheus-operator sets `job` from the Service's
name). The Querier also answers the same gauge for the user-workload Prometheus and the Thanos Ruler, whose 24-hour default
says nothing of the platform metrics usage reads (measured on CRC 4.22.14, 2026-12-01: prometheus-k8s 1296000, the
user-workload Prometheus and Thanos Ruler 86400). The sources and the decisions: docs/reviews/2026-12-01-issue-763/README.md.
"""
from __future__ import annotations

import math

from cmapi.capacity.usage import MetricsUnavailable, sample
from cmapi.core.ports import MetricsSource

# docs/02, "Onboarding becomes shorter", step 2. No configuration names another value, so it is a constant (#763).
MIN_RETENTION_DAYS = 15
RETENTION_QUERY = 'prometheus_tsdb_retention_limit_seconds{namespace="openshift-monitoring", job="prometheus-k8s"}'


def platform_retention_seconds(metrics: MetricsSource, cluster_id: str) -> float:
    """The shortest time retention of the cluster's platform Prometheus replicas, in seconds, or math.inf when none has a time
    limit. MetricsUnavailable when it cannot be read: the query fails, no replica reports the gauge, or a value is not a
    number of seconds. Never a default: a retention that is not read is not assumed."""
    series = metrics.query(cluster_id, RETENTION_QUERY)
    if not series:
        raise MetricsUnavailable(f"{cluster_id}: the Thanos Querier has no prometheus_tsdb_retention_limit_seconds of "
                                 "job prometheus-k8s in openshift-monitoring")
    seconds: list[float] = []
    for s in series:
        v = sample(s)
        if v is None or v < 0:
            raise MetricsUnavailable(f"{cluster_id}: a prometheus_tsdb_retention_limit_seconds that is not a number of seconds")
        seconds.append(math.inf if v == 0 else v)
    return min(seconds)
