# #1110: no worker gauge keeps an earlier read while the database cannot be read

Parent: #92 (criterion 3; story #16). sev:high. Written by Opus 5.5 (the implementer): every commit of the pull request.
Related: #1075, which made three of the six figures NaN until a pod's first read.

## What was wrong

`Worker.gauges` reads six figures from the database every 15 s, between jobs (`cmapi/src/cmapi/worker.py:119-138` on `main`,
`2cfbff58`). When the read raised, `Worker.loop` logged `gauges_failed` (`:279-283`) and nothing else, so each gauge kept the
value of its last read for the whole outage:

| Gauge | Labels | Read by |
|---|---|---|
| `cmapi_requests_in_state` | `state` | `CmapiMergeFailed`, `CmapiAppliedNotMerged`; Service health "Requests in the states the alerts watch" |
| `cmapi_open_change_requests_oldest_age_seconds` | `status`, `environment` | `CmapiSyncStuck`, `CmapiPruneStuck`; Service health "Oldest open request by state"; Approvals "Oldest pending approval by environment" |
| `cmapi_jobs_pending` | `kind` | `CmapiWorkerBacklog`; Service health "Jobs pending by kind" |
| `cmapi_auto_approval_paused` | none | `CmapiAutoApprovalPaused`; Approvals "Kill switch" |
| `cmapi_requests_stalled` | none | Service health "Requests in the states the alerts watch" |
| `cmapi_placement_backtest_breaches` | none | Capacity and placement "Backtest breaches (30 days)" |

The alerts are the same in the three rule files (`deploy/manifests/environments/crc/50-monitoring.yaml`,
`helm/cmapi-instance/files/prometheus-rules.yaml`, `deploy/helm/cmapi/templates/monitoring.yaml`), and
`examples/observability/prometheusrule.yaml` uses the same comparisons. No rule or panel applies `absent()` to any of the six;
the one `absent()` of a worker series is `CmapiWorkerNotLooping`'s, on the heartbeat.

Measured on `main` by this change's tests: the service test that reads once and then reads with the database down failed on
the first gauge it checked, `cmapi_jobs_pending`, which kept every count. With series that keep their values, as `main`'s
worker exports them, promtool 3.16.0 keeps each of the six alerts firing after the outage starts: with each `stale` and NaN
of `deploy/tests/alert-rules/database-unmeasured.test.yaml` replaced by the value before it, 6 of its 7 cases fail, one for
each alert (the seventh has another worker that still reads).

## Sources (fetched 2026-12-10)

- Prometheus, "Querying basics", Staleness, https://prometheus.io/docs/prometheus/latest/querying/basics/: "If a target scrape
  or rule evaluation no longer returns a sample for a time series that was previously present", it is marked stale; "If a query
  is evaluated at a sampling timestamp after a time series is marked as stale", no value is returned for it; and "A time series
  will go stale when it is no longer exported, or the target no longer exists."
- Prometheus, "Alerting rules", https://prometheus.io/docs/prometheus/latest/configuration/alerting_rules/: "Whenever the alert
  expression results in one or more vector elements at a given point in time", "the alert counts as active for these elements'
  label sets." And: "The optional `for` clause causes Prometheus to wait for a certain duration between first encountering a new
  expression output vector element" and firing.
- Prometheus, "Operators", https://prometheus.io/docs/prometheus/latest/querying/operators/: for a comparison with a scalar,
  "vector elements between which the comparison result is false get dropped from the result vector"; and for `min` and `max`,
  "`NaN` is only ever considered a minimum or maximum if all aggregated values are `NaN`."
- Prometheus v3.16.0, `promql/engine.go`, `vectorElemBinop` (the CI's promtool is 3.16.0): `case parser.GTR: return lhs, nil,
  lhs > rhs, nil, nil` and `case parser.EQLC: return lhs, nil, lhs == rhs, nil, nil`, where the third value is whether the
  element is kept. A Go comparison with NaN is false, so `> 0`, `> 86400`, `> 100` and `== 1` drop a NaN element. (`!=` keeps
  one; no rule here uses it on these gauges.)
- Prometheus, "Functions", `absent()`, https://prometheus.io/docs/prometheus/latest/querying/functions/: it "returns an empty
  vector if the vector passed to it has any elements" "and a 1-element vector with the value 1 if the vector passed to it has no
  elements."
- Prometheus, "Instrumentation", "Avoid missing metrics", https://prometheus.io/docs/practices/instrumentation/: "export a
  default value such as `0` for any time series you know may exist in advance", and "Most Prometheus client libraries
  (including Go, Java, and Python) will automatically export a `0`" "for you for metrics with no labels." So a gauge with no
  labels always has one sample; #1075 set it to NaN where 0 would be a false value.
- Prometheus, "Writing exporters", Failed scrapes, https://prometheus.io/docs/instrumenting/writing_exporters/: "The first is
  to return a 5xx error. The second is to have a `myexporter_up`, e.g. `haproxy_up`, variable that has a value of 0 or 1
  depending on whether the scrape worked." And: "The latter is better where there's still some useful metrics you can get even
  with a failed scrape".
- prometheus_client, "Labels", https://prometheus.github.io/client_python/instrumenting/labels/: "Metrics with labels are not
  initialized when declared, because the client can't know what values the label can have", and `clear()`: "Remove all
  labelsets from the metric at once." In the pinned 0.24.1 (`prometheus_client/metrics.py:255-262`) it takes the metric's lock
  and empties its children. No deployment sets `PROMETHEUS_MULTIPROC_DIR`, the mode in which it only warns.
- Prometheus, "Unit Testing for Rules", https://prometheus.io/docs/prometheus/latest/configuration/unit_testing_rules/:
  "'stale' indicates a stale sample".

## The options

| | Labelled gauges | Gauges with no labels | Alerts during the outage | Cost |
|---|---|---|---|---|
| A. Keep the last value (`main`) | last read | last read | fire or stay firing on it | the defect |
| B. NaN on all six | each known label value set to NaN | NaN | none: NaN is dropped by `>` and `==` | the code must list every label value it has exported: the job kinds, the watched states and each (status, environment) seen |
| C. No series for all six | no series | not possible with a plain `Gauge`: it always exports one sample | none | a collector or an unregistered gauge for three figures; #1075 rejected the collector as more code than needed |
| **D. Each back to its state before the pod's first read (chosen)** | **no series (`clear()`)** | **NaN (#1075)** | **none** | **three `clear()` and three `set(nan)`** |
| E. The last value for a grace period, then D | last read for N s | last read for N s | as A for N s | a timestamp of the last good read and a constant, for a value that was not measured |
| F. `keep_firing_for` or `max_over_time` in the rules | as A | as A | stay firing on a value nobody measured | the opposite of the issue |

**Chosen: D.** It is the one rule that is already true before a pod's first read, so a reader sees one state for "not
measured": a labelled gauge has no series ("Metrics with labels are not initialized when declared"), and a gauge with no
labels is NaN (#1075). Prometheus treats a series a target stops exporting as stale at the next scrape, and an alert with no
element is not active, so each alert resolves; NaN is not `== 1`, so `CmapiAutoApprovalPaused` resolves too. `max` keeps the
other worker pods' numbers over a NaN or a missing series, so a pod that cannot read hides nothing another pod reads. D is also
what docs/17 already said, "absent from `/metrics`", for the labelled gauges; docs/17 now says NaN for a gauge with no labels.

B gives the same alerts and needs the list of label values; C needs a collector; E keeps a value that was not measured, which
the issue refutes, and the owner's rule is to over-build only when it is the only solution. The exporter guide's `_up` gauge
would let a rule alert on the outage itself: nothing asks for that alert, so it is not added.

**What D changes for the alerts.** An outage that a rule evaluation sees ends each pending or firing alert of the six. When
the read comes back, each `for` starts again: nobody knew the state in between. A failed read lasts until the next read,
15 s later or after the job that runs then (#1072), so it matters only when a scrape and then a rule evaluation see it. For `CmapiAutoApprovalPaused` (`for: 24h`)
such a read during the 24 hours starts them again; no request can be auto-approved without the database meanwhile. The last
case of the promtool file holds this.

**What D does not change.** The heartbeat (`Worker.alive_at`, #1069) is not a database figure and stays, so a database outage
does not page as a dead worker loop. #1075's NaN until the first read stays. A read that succeeds sets the gauges as before, so
two defects of that read stay open: a job kind with no handler keeps its last count (#1071), and a scrape during the read of
the oldest open requests finds none of their series (#1112, filed from this change).

## Proof

| What | Command | Before (`main`, `2cfbff58`) | After |
|---|---|---|---|
| One good read, then a database that refuses every connection (an engine on 127.0.0.1:1): each labelled gauge has no series, each other one is NaN, the error reaches the loop; the figures come back with the database; the loop logs `gauges_failed` once and goes on to its job | `PYTHONPATH=src:tests/service python -m pytest tests/service/test_gauges_unmeasured_1110.py -q -W ignore`, PostgreSQL 16.15, macOS | 2 failed, 1 passed (the one that holds that the figures come back) | 3 passed |
| #1075's tests | the same, `tests/service/test_instance_gauges_1075.py` | | 9 passed |
| The six alerts on stale or NaN input; a second worker's count still fires; `CmapiAutoApprovalPaused` counts 24 h again after the outage | `python deploy/tests/alert-rules-test.py <promtool 3.16.0>`, both rule files | the rules are unchanged; with series that keep their values, as `main` exports them, 6 of the 7 cases fail | 0 failures; the `CmapiWorkerBacklog` and `CmapiWorkerNotLooping` mutants still refused |

Not tested: a cluster (no Prometheus scrape, no Perses panel, no alert on CRC or kind). The panels were not changed: their
descriptions stay true. A time series panel draws no point for a missing series, and a stat panel shows NaN as #1075 recorded
(read in the Perses source; not seen on a cluster).
