# Decision record: #1075, three gauges that held one process's last observation

Author: Opus 5.5 (implementer). Part of #16. It also closes #1070, which is the same defect for the kill switch alone.

## The defect

Three gauges held the last value that one process had observed, and every cmapi process exported them:

| Gauge | Set by, before | Exported by, before |
|---|---|---|
| `cmapi_auto_approval_paused` | the API pod that served `:pause` or `:resume`, or a submit (`AppContext.auto_paused`); the worker that ran the reconcile operation's `pause-auto-approval` step | every process, 0 from import |
| `cmapi_requests_stalled` | the worker pod that ran `git_reconcile` | every process, 0 from import |
| `cmapi_placement_backtest_breaches` | the worker pod that ran `placement_backtest` | every worker, and an API pod after the drift route's lazy import of `cmapi.jobs` |

The readers take `max` across pods, so the panels and `CmapiAutoApprovalPaused` could show a switch that was resumed through
another pod, an older backtest's or reconcile's count, or a 0 for a figure nobody had measured.

Measured on `main` (`407454ef`) by this change's tests: 6 of the 7 service tests failed, and 4 of the 5 promtool cases. The
stale maximum across pods is inferred from the code; it was not reproduced on a cluster.

## Sources (fetched 2026-12-09)

- Prometheus, "Writing exporters", https://prometheus.io/docs/instrumenting/writing_exporters/ (the source,
  `docs/instrumenting/writing_exporters.md` of prometheus/docs `main`):
  - "If you are instrumenting your own code, the general rules of how to instrument code with a Prometheus client library
    should be followed. When taking metrics from another monitoring or instrumentation system, things tend not to be so black
    and white." And: "This document contains things you should consider when writing an exporter or custom collector. The
    theory covered will also be of interest to those doing direct instrumentation."
  - Scheduling: "Metrics should only be pulled from the application when Prometheus scrapes them, exporters should not
    perform scrapes based on their own timers. That is, all scrapes should be synchronous." And: "If a metric is particularly
    expensive to retrieve, i.e. takes more than a minute, it is acceptable to cache it. This should be noted in the `HELP`
    string." And: "The default scrape timeout for Prometheus is 10 seconds."
  - Failed scrapes: "There are currently two patterns for failed scrapes where the application you're talking to doesn't
    respond or has other problems. The first is to return a 5xx error. The second is to have a `myexporter_up` [...] variable
    that has a value of 0 or 1 depending on whether the scrape worked."
- Prometheus, "Instrumentation", "Avoid missing metrics", https://prometheus.io/docs/practices/instrumentation/: "export a
  default value such as `0` for any time series you know may exist in advance. Most Prometheus client libraries (including Go,
  Java, and Python) will automatically export a `0` for you for metrics with no labels." That automatic 0 is the false 0 here:
  the default is right only where 0 is a true value.
- Prometheus, "Exposition formats", https://prometheus.io/docs/instrumenting/exposition_formats/: "In addition to standard
  numerical values, `NaN`, `+Inf`, and `-Inf` are valid values representing not a number, positive infinity, and negative
  infinity, respectively."
- prometheus_client (the pinned 0.24.1), "Custom Collectors", https://prometheus.github.io/client_python/collector/custom/:
  "If `describe` is not implemented and the CollectorRegistry was created with `auto_describe=True` (which is the case for the
  default registry) then `collect` will be called at registration time instead of `describe`."
- prometheus_client, "Multiprocess Mode", https://prometheus.github.io/client_python/multiprocess/: "Custom collectors do not
  work (e.g. cpu and memory metrics)" and "Gauges cannot use `set_function`".
- prometheus_client 0.24.1, `exposition.py:173-174` (the installed package): `class ThreadingWSGIServer(ThreadingMixIn,
  WSGIServer): """Thread per request HTTP server."""`, which `start_http_server` serves. A read at scrape time runs in the
  scrape's thread.
- cluster-monitoring-operator `release-4.18`, `assets/prometheus-user-workload/prometheus.yaml`, line 238: `replicas: 2`
  (https://github.com/openshift/cluster-monitoring-operator/blob/release-4.18/assets/prometheus-user-workload/prometheus.yaml).
  Each replica scrapes each target.
- prometheus-operator API reference (v0.85.0), ServiceMonitorSpec `jobLabel`,
  https://prometheus-operator.dev/docs/api-reference/api/#monitoring.coreos.com/v1.ServiceMonitorSpec: "If the value of this
  field is empty or if the label doesn't exist for the given Service, the `job` label of the metrics defaults to the name of
  the associated Kubernetes `Service`." Our ServiceMonitors set no `jobLabel`, and the worker's Service is `cmapi-worker`
  (`deploy/manifests/components/cmapi/30-worker.yaml`, `helm/cmapi-worker`), `<release>-worker` in `deploy/helm/cmapi`.
- Perses, how a stat panel reads NaN: `parseSampleValue` returns `parseFloat(sampleValue)` (perses/plugins `main`,
  `prometheus/src/model/parse-sample-values.ts`), and `last-number` keeps each value for which `typeof value === 'number'`
  (perses `v0.54.0`, `ui/core/src/model/calculations.ts`). So a NaN sample is shown as NaN. Read in the source; not seen on a
  cluster.

## The options

Reviewer 1 (Codex) proposed `set_function` on the three gauges in the worker, reading the database at each scrape, and
`job="cmapi-worker"` in the panels. Reviewer 2 (Opus 5.5) found four costs in it. Each option against them:

| | 1. Database in the scrape thread | 2. Unindexed read | 3. API pods still export | 4. NaN for `met: null` |
|---|---|---|---|---|
| A. `Worker.gauges()`, every 15 s outside the scrape (chosen) | none: the scrape reads memory | none: each read is by key (below) | none: the gauges are declared in `worker.py` only, and the rule and panels name `job="cmapi-worker"` | not taken: the count keeps its meaning |
| B. A scrape-time read, `set_function` or a collector (reviewer 1) | yes: 3 queries per scrape, 2 replicas, a slow database slows or fails the whole scrape | yes, for the reconcile count as proposed | needs the same moves as A | proposed |
| C. A collector over values that `Worker.gauges()` caches, with no sample when unknown | none | none | none | not taken |

**Chosen: A.** The exporter guide's scheduling rule is written for exporters ("exporters should not perform scrapes based on
their own timers"); cmapi instruments its own code, and the same worker already reads `cmapi_jobs_pending`,
`cmapi_open_change_requests_oldest_age_seconds` and `cmapi_requests_in_state` from the database every 15 s (docs/17, "The
dashboards"). B puts the database in the scrape thread: a slow or unreachable database slows or fails the scrape, and a
failed scrape drops every series of the worker, its heartbeat `cmapi_worker_last_loop_timestamp_seconds` included. A database
outage fails every worker pod's scrape, so no heartbeat series is left, and after 2 min the `absent()` of
`CmapiWorkerNotLooping` fires (`deploy/manifests/environments/crc/50-monitoring.yaml:71-75`). The outage would then page as a
dead worker loop, and bounding it needs a
statement timeout, a pool checkout timeout and the guide's `_up` gauge: more code than the defect needs. The guide accepts a
cached value whose `HELP` says so; each of the three `HELP` strings says "read from the database every 15 s". C gives "no
sample" instead of NaN for the same freshness, at the cost of a collector class, a `describe` (the default registry calls
`collect` at registration otherwise) and its registration in the worker and in `test_dashboards.py`'s fixture. NaN keeps the
plain `Gauge` (the owner's rule: over-build only if it is the only solution).

What A does not fix: a worker pod refreshes the gauges between jobs, so during a long job it exports its read from before the
job. That is #1072, the same for the three counts it already reads; B would not have it for these three. #1072 stays open.

**Where each figure is read, by key.**
- The switch: `admin_switches` by its primary key, through `AppContext.auto_paused(session)`, the function that decides
  auto-approval, so the gauge and the decision cannot disagree.
- The backtest: `ReportRepo.latest("placement-backtest")`, the newest row by the primary key `(kind, period_end)`.
- The stalled count: `git_reconcile` needs the Git host to count (an open PR is the host's), so the database must keep the
  count. It goes in the payload of the job the run queues, the one pending `git_reconcile`, which `JobRepo.pending` reads
  through `uq_jobs_pending` (pending rows only). Rejected: the newest done job's payload (reviewer 1), which reads a table that
  keeps every done job with no index on done rows (cost 2); an index for it, which needs a migration on a table that only
  grows; and a new table, also a migration. No migration is needed. A run that fails queues the next without a count
  (`Worker._record_failure`), so the gauge is NaN until a run ends.
- Measured, `EXPLAIN` on PostgreSQL 16.15 with `enable_seqscan = off` (so the plan shows the index each read can use; on a
  table this small the planner scans it): the job read is `Index Scan using uq_jobs_pending`, the report read `Index Scan
  Backward using capacity_reports_pkey` under `Limit`, and the switch read `Index Scan using admin_switches_pkey`.

**Not measured is NaN.** A worker pod exports NaN for the three until its first read, and for the breaches and the stalled
count while the database holds none. No stored switch is a measured 0: `AppContext.auto_paused` reads no row as "runs".
promtool 3.16.0, measured: `max` over a NaN series and a 0 series is 0, over NaN and 1 is 1, and `max` over NaN alone is NaN,
which `== 1` drops.

**The breach count keeps its meaning (cost 4).** Reviewer 1's NaN for a backtest whose target is not known yet (`met` null:
no breach, some placements with no snapshot since they were made; `capacity/backtest.py`, `summary_of`) would change what the
metric counts. Its `HELP` and docs/17 call it the placements that breached, and the report keeps the unknown ones apart. It
exports the breaches found, as before; the panel's description says the unknown placements are not counted.

**The alert.** `max(cmapi_auto_approval_paused{namespace="cmapi", job="cmapi-worker"}) == 1` for 24 h, in the three rule files.
`job` keeps an API pod of an older release out during a rollout, and states where the figure comes from. `max` fires once,
and keeps its 24 hours across a rollout of the workers, as `CmapiWorkerBacklog` does after #1065. A per-pod expression would
fire once for each worker and start again with each new pod.

## Proof

| What | Command | Before (`main`, `407454ef`) | After |
|---|---|---|---|
| The three gauges follow the stored state; NaN when not held; the meaning of `met` null; the API exports none; a worker that has read nothing exports NaN; `git_reconcile` keeps its count with the next run | `PYTHONPATH=src:tests/service python -m pytest tests/service/test_instance_gauges_1075.py -q -W ignore`, PostgreSQL 16.15, macOS | 6 failed, 1 passed (the `met` null test, which holds the meaning) | 7 passed |
| `CmapiAutoApprovalPaused` | `python deploy/tests/alert-rules-test.py <promtool 3.16.0>` | 4 of the 5 new cases failed on both rule files | 0 failures; the `CmapiWorkerBacklog` mutants still refused |
| Three wrong expressions of the alert in the plain rules: `main`'s, `max` over every pod, one alert per worker pod | a promtool run of the case file against each (the record is in the pull request) | | each refused by 1, 3 or 4 cases |

Not tested: a cluster (no Prometheus scrape, no Perses panel, no alert on CRC or kind).
