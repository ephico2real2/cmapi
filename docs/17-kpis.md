# The KPIs of cmapi

This document is the one definition of each KPI of cmapi. `docs/01`, `docs/02`, the portal's KPIs tab and `GET /api/v1/admin/kpi` follow it. It says what each KPI measures, who acts on it, its exact formula and source, its target, and whether code computes it today.

The owner asked for this review on 2026-11-13: "we need to let OB1 take over the review the define and refine the KPIs and align like it did for others".

## How to read the status

| Status | Meaning |
|---|---|
| `live` | `GET /api/v1/admin/kpi` computes the value from the database or the watch caches, and a test of the service suite holds it. No value is measured on a cluster yet |
| `built` | The code feeds the metric or the figure, and no code computes the KPI from it. The KPI is a query on Prometheus, which is not proven on a cluster |
| `designed` | No code feeds the source |

Each target is **proposed**. No target is agreed: the owner agrees each one before launch. The API says so in `targetStatus`.

## The KPIs

Each KPI is measured for one instance. A ratio is a number from 0 to 1. A value that cannot be measured is null in the API. On `/metrics` it is absent, or NaN on a gauge with no labels, which always exports one sample (#1075, #1110). It is never 0.

| ID | KPI | The question, and who acts on the answer | Formula | Source and labels | Target (proposed) | Alert | Status |
|---|---|---|---|---|---|---|---|
| `lead-time-auto-p90` | Lead time, auto-approved (p90) | How long does a team wait for a change that needs no person? The platform team acts when it grows | 90th percentile of `finished_at - created_at`, for `synced` requests that a policy approved | Database, `change_requests`. Also `cmapi_change_lead_time_seconds{plugin, action, approval="auto"}` | Under 10 min | None | `live` |
| `lead-time-approved-p90` | Lead time, with approval (p90) | How long does a team wait for a change that people approve? The platform team and the approvers act | The same, for `synced` requests that people approved | Database, `change_requests`. Also the same metric with `approval="human"` | Under 1 business day | None | `live` |
| `approval-turnaround-p50` | Approval turnaround (p50) | How long does a request wait for its approvers? The approving groups act | Median of the time from `created_at` to the request's `approved` event, for requests that people approved (#889: `approved_at` moves on a `:retry`) | Database, `change_requests`. Also `cmapi_approval_wait_seconds{rule}` | 4 h | `CmapiApprovalBacklog`, designed | `live` |
| `approval-turnaround-p90` | Approval turnaround (p90) | The same question, for the slow requests | 90th percentile of the same | The same | 24 h | The same | `live` |
| `auto-approval-rate` | Auto-approval rate | Do the auto-approval policies do their work? The platform team reviews the guards that stop them | Requests that a policy approved, divided by requests that matched a policy (approved, or stopped by a guard) | Database, `change_requests.requirement` (`auto`, `autoFallback`). Also `cmapi_auto_approvals_total{policy, environment}` and `cmapi_auto_approval_fallbacks_total{guard}`, which count the same requests: each once, at submit, from the decision stored (#1111) | Tracked, no target | `CmapiAutoApprovalPaused`, shipped | `live` |
| `change-failure-rate` | Change failure rate | How many changes go wrong after approval? The platform team acts | Requests in `failed`, `sync_failed` or `reverted`, divided by requests with `merged_at`. A request that failed before any merge counts too, so it is not a share of the merges | Database, `change_requests`. Also `cmapi_change_requests_total{plugin, action, environment, status}` | Under 5% | `CmapiSyncStuck`, shipped | `live` |
| `api-availability` | API availability (30 d) | Can callers use the API? The platform team acts on an error budget | 1 minus the requests with status 5xx, divided by all requests with a status other than 4xx. A request that a full pod refused 503 `overloaded` (#1126) is a 5xx here, with the route `unmatched`, and also counts in `cmapi_overloaded_total` | `cmapi_http_requests_total{method, route, status}` | 99.5% in a month | `CmapiHighErrorRate`, shipped | `built` |
| `system-headroom` | System headroom (p95, 7 d) | Does each cmapi component have room? The platform team raises a limit | Memory used divided by its limit, and CPU used divided by its limit, for each component | `cmapi_process_memory_bytes`, `cmapi_process_memory_limit_bytes`, `cmapi_process_cpu_usage_seconds_total`, `cmapi_process_cpu_limit_cores`, label `component` | Under 80% for each component | `CmapiMemoryNearLimit`, shipped | `built` |
| `cpu-saturation` | CPU saturation | Does a component hit its CPU limit while use looks low? The platform team raises the limit | Throttled periods divided by periods, for each component; the KPI is the highest component | `cmapi_process_cpu_throttled_periods_total`, `cmapi_process_cpu_periods_total`, label `component`. `GET /api/v1/admin/kpi` takes it between each process's last two samples, 30 seconds apart (`component_samples`, #311) | Under 1% of periods | `CmapiCpuThrottled`, shipped | `live` |
| `self-service-rate` | Self-service rate | Do teams finish their requests without the platform team? The product owner acts | `synced` requests with no approval that counted for the platform group, divided by `synced` requests | Database, `change_requests` and `approvals.counted_for`. The platform group is `defaults.group` of `approval-rules.yaml`. A request with an approval from before migration `0004` is in neither part | Over 80% | None | `live` |
| `drift-events` | Drift events (7 d) | Does someone change a cluster outside Git? The platform team finds the cause | Count of OutOfSync states with no open request | No metric yet. `cmapi_sync_drift_total{cluster_id}` is the designed name. No code sees an OutOfSync state with no open request, so #172 removed the declared counter: a counter with no sample reads as "no drift". The detection comes with Argo CD (Wave 2) | 0 in a week | `CmapiDriftDetected`, designed | `designed` |
| `expired-namespaces-cleaned` | Expired namespaces cleaned | Do expired namespaces leave the clusters? The platform team confirms the prunes | Namespaces past the grace period with no delete request, plus deletes that wait for a prune for more than 24 h | The expiration report. The job `expire_check` runs daily (`cmapi/src/cmapi/jobs/__init__.py:53`, `:64`); the KPI is not computed from it yet | 0 | `CmapiPruneStuck`, shipped, for the second part | `designed` |
| `placement-accuracy` | Placement accuracy | Does placement keep each cluster inside its overcommit limit? The capacity owner acts | Overcommit breaches in the 30-day backtest | `cmapi_placement_backtest_breaches`: each worker pod reads it from the newest stored backtest, database `capacity_reports` (#29; `Worker.gauges`, #1075). `GET /api/v1/admin/kpi` gives null for it | 0 | None | `built` |
| `capacity-freshness` | Capacity freshness | Is each capacity decision made on new data? The platform team acts | Connected clusters of the served environments whose newest complete snapshot is no older than `staleAfterIntervals` snapshot intervals (2 by default), divided by those clusters: placement's freshness rule | Database, `capacity_snapshots` (#21). `cmapi_capacity_snapshot_age_seconds{cluster_id}` is not built | 100% | `CmapiCapacitySnapshotStale`, designed | `live` |
| `cluster-headroom` | Cluster headroom | Which cluster runs out of quota room? The capacity owner adds capacity | Quota headroom of each cluster, for CPU and for memory | `cmapi_cluster_quota_headroom{cluster_id, environment, region, resource}`. Not built | Above 20% on each cluster, for each resource | `CmapiCapacityTargetBreached`, designed | `designed` |
| `quota-efficiency` | Quota efficiency (median) | Do namespaces use the quota that they hold? The teams and the capacity owner act | Median of used divided by quota, at the 14-day peak, for each namespace: the 14-day usage peak over the quota's hard value, the higher of CPU and memory, from each cluster's latest usage sweep. A namespace with no quota, no usage figure, or a CPU or memory quota that cmapi cannot read (#1189) is not counted | Database, `namespace_verdicts` (the daily usage sweep, #310). `GET /api/v1/reports/quota-efficiency` lists each namespace | Over 40% | None | `live` |
| `capacity-recovered` | Capacity recovered | What do the rightsizing recommendations give back? The product owner reports it | Cores that applied recommendations freed, for each month | The table `recommendations` is built (migration `0016_recommendations_and_capacity_reports.py`, #29). The metric `cmapi_recommendations{state}` is not | Tracked, no target | None | `designed` |
| `managed-coverage` | Managed coverage | How much of each cluster does cmapi manage? The product owner follows adoption | Managed namespaces divided by all namespaces minus the excluded ones, for each cluster | `cmapi_namespaces{cluster_id, state}`, with the states `managed`, `unmanaged` and `excluded` (a reserved name), read from the watch cache at each scrape. The query: `managed / (managed + unmanaged)`. `GET /api/v1/admin/kpi` gives the same count for the instance | 90% within two quarters of launch | None | `live` |
| `import-health` | Import health | Are the cluster credentials rotated in time? The platform team rotates a token | Import tokens rotated before 90% of their life, divided by import tokens | `cmapi_cluster_token_expiry_seconds{cluster_id}` reports seconds remaining when the import has an annotated expiry | 100% | `CmapiClusterTokenExpiring`, shipped (`deploy/manifests/environments/crc/50-monitoring.yaml:60`) | `designed` |
| `database-headroom` | Database headroom | Does the database have room? The platform team acts before it is full | Connections divided by `max_connections`; volume used divided by its size; days until the volume is full | `GET /api/v1/admin/kpi` gives the connections and the size as figures (`database`). The `cmapi_db_*` metrics and the volume figures are not built | Under 80%; more than 90 days | `CmapiDbConnectionsHigh`, `CmapiDbVolumeFilling`, designed | `designed` |
| `backup-freshness` | Backup freshness | Can the database be restored? The platform team acts on an old backup | Age of the last good backup, and of the last restore test | `cmapi_db_backup_last_success_timestamp_seconds`. Not built | Under 26 h; a restore test each month | `CmapiDbBackupStale`, designed | `designed` |

"Shipped" means that the alert is in `deploy/manifests/environments/crc/`. No cmapi alert firing on a cluster is recorded yet: on CRC in run 49 all 16 were inactive (`build-tracker.md`). "Proof" below records the promtool tests of the rules.

## What the review removed, and why

| Removed | Why |
|---|---|
| Rebuild recovery (cluster bootstrap to Synced and Healthy, under 1 h) | The owner, 2026-11-13: "i don't think we should be measuring rebuilding a cluster in under 1 hour. this is not our place." A cluster rebuild is the platform team's work, not cmapi's. No code, test or dashboard had it |
| Docs coverage (documented routes divided by routes, 100%) | It is a gate, not a measurement. An undocumented route stops the service at startup (`check_documented`), so the value is 100% or the service does not run. Nobody acts on the number |
| Stability (restarts and OOM kills in a week) | It is an alert, not a KPI. `CmapiPodRestarting` is shipped, and the count comes from kube-state-metrics, not from cmapi. The System resources dashboard shows it |
| Event-loop health (lag p99) | It is an alert, not a KPI. `CmapiEventLoopBlocked` is designed, and the metric is not built (#1061); since #1127 the API's `/livez` reads an event-loop heartbeat, which is not a lag figure. Latency of the API is its symptom for a caller |
| Validation reject rate (`docs/02` only) | `docs/02` said "Tracked, not targeted". It stays a panel of the Change flow dashboard (`cmapi_validation_failures_total{source}`), and nobody acts on it as a KPI |
| "Lead time p90 (all)" in the API | The API mixed auto-approved and approved requests in one figure. Their targets differ by a factor of about 100, so the mix answered no question. The API now gives the two figures |

Before the review, the API's "Self-service rate" was the `synced` requests with no approval at all, divided by `synced` requests. That is not "no platform-team touch": a request that a team lead approved is self-service. The figure also repeated the auto-approval rate. So the row left the API. It is back from #171: each approval now stores the approving group that it counted for (`approvals.counted_for`), and the API computes the designed formula. A request that a policy approved has no approval, so it counts as self-service.

## How each KPI follows current practice

Two sources, each read on 2026-11-13.

**DORA's software delivery metrics** (<https://dora.dev/guides/dora-metrics/>, last updated on 2026-01-05) are five metrics in two groups. Throughput: change lead time ("The amount of time it takes for a change to go from committed to version control to deployed in production."), deployment frequency and failed deployment recovery time. Instability: change fail rate ("The ratio of deployments that require immediate intervention following a deployment.") and deployment rework rate.

**The four golden signals** of Google's SRE book (<https://sre.google/sre-book/monitoring-distributed-systems/>): "The four golden signals of monitoring are latency, traffic, errors, and saturation." Saturation is "How "full" your service is."

| KPI | Practice | How it follows it, or why it differs |
|---|---|---|
| Lead time (both) | DORA change lead time | A cmapi change is a request, not a commit. So the clock starts at the submit and stops at `synced`, which is "deployed" for a namespace. The two KPIs split it, because a wait for people is another process than the pipeline |
| Approval turnaround | None in DORA | It is the part of the lead time that people control. DORA's lead time starts after review, so DORA does not have it |
| Change failure rate | DORA change fail rate | The same idea. The numerator is a request that failed after its approval or was reverted. The denominator is merged requests, as DORA counts deployments |
| Auto-approval rate, self-service rate | None | Product KPIs of cmapi: they say how much work needs no person |
| API availability | Golden signal: errors | Server errors only. A 4xx is the caller's fault and is left out |
| System headroom, CPU saturation, database headroom | Golden signal: saturation | Use against the limit of the container, from the cgroup, and throttled CPU periods, which show a limit before use does |
| Drift events, expired namespaces cleaned, managed coverage, import health | None | They measure the state of the clusters that cmapi manages |
| The capacity KPIs | None | They measure the capacity of the clusters that cmapi places namespaces on: placement accuracy, snapshot freshness, cluster headroom, quota efficiency and the capacity that rightsizing recovers |

What cmapi does not measure, on purpose:

- **Deployment frequency.** A team decides how often it asks for a change. The volume of requests is on the Change flow dashboard (`cmapi_change_requests_total`), with no target.
- **Failed deployment recovery time and rework rate.** A failed request is retried or reverted by an operator. The time from `sync_failed` to `synced` or `reverted` is a candidate KPI. It is not defined here, because no run has a failed request yet to measure it on.
- **Latency and traffic as KPIs.** `cmapi_http_request_duration_seconds` and `cmapi_http_requests_total` are built and are on the Service health dashboard. They are signals for an alert, and no product target depends on them.

## Where each KPI is shown

<!-- markdownlint-disable MD033 -->
<picture>
  <source srcset="diagrams/kpis/kpis.light.png">
  <img alt="KPI diagram from 2026-12-02. Eleven KPIs are live: the API computes them from the database and the watch caches over 30 days. Two are built: the code feeds their metrics, and a dashboard query is not proven. Eight are designed. The API serves every KPI, each component and the database; the worker exports the KPIs each month. Prometheus, the dashboards and the alerts are not proven on a cluster." src="diagrams/kpis/kpis.light.png">
</picture>
<!-- markdownlint-enable MD033 -->

*Solid boxes are built. Dashed boxes are not built or not proven on a cluster. The picture is of 2026-12-02: 11 live, 2 built, 8 designed. The table and the text below now have 11 live, 3 built and 7 designed: `placement-accuracy` is built (#29, #1075).*

```text
database (change_requests, request_events, approvals, namespace_verdicts, capacity_snapshots, component_samples)
  and the watch caches -> GET /api/v1/admin/kpi, the last 30 days -> the portal's KPIs tab (proven on a stand-in, not on a cluster)
    live: lead-time-auto-p90, lead-time-approved-p90, approval-turnaround-p50, approval-turnaround-p90,
          auto-approval-rate, self-service-rate, change-failure-rate, cpu-saturation, managed-coverage,
          capacity-freshness, quota-efficiency
    every other KPI: a row with a null value and its reason (#147)
each process's own cgroup, every 30 s, and pg_stat_activity -> the same response: components, database (figures, not KPIs)
worker job kpi_export, daily -> kpi_exports, one row per month, KPI and scope -> GET /api/v1/reports/kpis
/metrics -> Prometheus (user workload monitoring) -> dashboards and alerts      (not proven on a cluster)
    built: api-availability, system-headroom, placement-accuracy
    designed: the other seven KPIs
```

## The API contract

`GET /api/v1/admin/kpi` needs the permission `reports:read`. Its response has a schema in the OpenAPI document (`KpiView`, `KpiRow`, `KpiThreshold`, `KpiComponent`, `KpiAbsentComponent`, `KpiDatabase`, `KpiWindow`), and `docs/04`, "Get system KPIs", has a recorded sample. The decisions behind this shape, with their sources, are in `docs/reviews/2026-12-02-rep/README.md` (#147, #311).

| Part | Content |
|---|---|
| `window` | The 30 days before the call (`since`, `until`, `days`): the window of each KPI whose `window` is `30d` |
| `kpis` | One row for each KPI of the table above, in its order (#147): `id`, `name`, `group`, `value`, `unit` (`seconds`, `ratio` or `count`), `target`, `targetStatus`, `threshold` (the target as a comparison and a figure, null for a tracked KPI), `result` (`on-target`, `off-target`, `tracked` or `not-measured`), `window`, `samples` (the records behind the value), `source` and `unavailableReason`. A KPI that is not `live` has a null value and its reason |
| `components` | Each api and worker process that sampled its own cgroup in the last 90 seconds: memory and its limit, CPU use and its limit, CPU periods and throttled periods, and, between its last two samples 30 seconds apart, `cpuCores`, `cpuRatio` and `cpuThrottledRatio` (#311). Each process writes its sample to `component_samples` (`CMAPI_COMPONENT_SAMPLE_SECONDS`, docs/18) |
| `absentComponents` | Each of `api`, `worker` and `capacity` that no process reports, and why. `capacity` is always here in this build: cmapi-capacity is not a process, and its jobs run in the worker |
| `database` | Pool size and use, connections and `max_connections`, database size, WAL size, the oldest open transaction in cmapi's database. "The database figures" below says whose each one is |
| `thresholds` | The limits of the watch rules: 80% memory, 80% CPU, 1% throttled periods, 80% database connections, 80% database volume, 26 h backup age |

Each delivery KPI counts a request in the window of the moment that completes its measure: a lead time when the request is synced, an approval turnaround when people approve it (its `approved` event, #889), a change failure when it is merged, or when it finished if it failed before any merge (`failed`, or a `sync_failed` of an apply before the merge), the auto-approval rate when it is submitted. The monthly KPI export (the worker job `kpi_export`, table `kpi_exports`, `GET /api/v1/reports/kpis`) stores the same KPIs for each calendar month, for the instance, each cluster and each team, with the quota efficiency of the month's last usage sweeps. It is computed by the same code, so the export and the API agree on the same records (`cmapi/tests/service/test_reports_27.py`).

Two tests keep this document and the API together (`cmapi/tests/service/test_kpis.py`):

- The response has each KPI of the table above, in its order, and no other.
- A KPI is computed exactly when the table above marks it `live`; any other has a null value, `not-measured` and its reason.

### Why the recorded sample has null CPU and memory

In the sample of `docs/04`, each cgroup figure of `components` is null. That is correct for that run. The sample was recorded on macOS, and the figures come from the cgroup v2 files of a Linux container (`/sys/fs/cgroup/memory.current` and the others, `cmapi/src/cmapi/core/kpi.py`). A Mac has no such files, so each figure is "not measured". In a pod each one is a number, except a limit that the container does not have. The test `test_the_component_figures_come_from_the_cgroup_files` reads a folder with files in the kernel's format and proves each figure.

One defect was in that sample: `walBytes` was a text, not a number (#173). It is fixed.

### The database figures

Each figure of `database` is read where its limit is (`database_figures`, `cmapi/src/cmapi/core/kpi.py`). The sources are PostgreSQL 16's documentation and source, read 2026-12-04.

| Figure | Read from | Whose | Why |
|---|---|---|---|
| `poolSize`, `poolInUse` | SQLAlchemy's pool | The process that answers | The pool is the process's own |
| `connections` | `count(*)` of `pg_stat_activity` | The server | `max_connections` "Determines the maximum number of concurrent connections to the database server" ([runtime-config-connection](https://www.postgresql.org/docs/16/runtime-config-connection.html)), so every database's connections take its slots. The count also includes the server's own background processes, which take no slot (#975, open) |
| `connectionsMax` | `SHOW max_connections` | The server | The same setting |
| `sizeBytes` | `pg_database_size(current_database())` | cmapi's database | `pg_database_size` "Computes the total disk space used by the database with the specified name or OID" ([functions-admin](https://www.postgresql.org/docs/16/functions-admin.html)) |
| `walBytes` | `sum(size)` of `pg_ls_waldir()` | The server | A database has no WAL of its own. `pg_ls_waldir` lists "the server's write-ahead log (WAL) directory" ([functions-admin](https://www.postgresql.org/docs/16/functions-admin.html)), `pg_wal` in the server's data directory ([storage-file-layout](https://www.postgresql.org/docs/16/storage-file-layout.html)). It is on the volume that the database fills unless the server's owner moved it: "It is advantageous if the WAL is located on a different disk from the main database files. This can be achieved by moving the `pg_wal` directory to another location" ([wal-internals](https://www.postgresql.org/docs/16/wal-internals.html)); CloudNativePG's `walStorage` does that, and cmapi's manifests do not set it |
| `oldestTransactionSeconds` | `OLDEST_TRANSACTION` in `core/kpi.py` | cmapi's database, without the read's own session | Below (#974) |

**The oldest open transaction is in cmapi's database (#974).** `pg_stat_activity` "will have one row per server process", and its `datname` is the "Name of the database this backend is connected to" ([monitoring-stats, 28.2.3](https://www.postgresql.org/docs/16/monitoring-stats.html)). Before #974 the query did not filter on it, so a transaction in another database of a server that cmapi shares (docs/12) read as cmapi's: the sample recorded while other suites used the test server read 1.1 s, and the portal's check of it failed. Such a transaction does not hold back the vacuum of cmapi's tables either: "Normally sessions in other databases are ignored for anything but the shared horizon" ([procarray.c](https://github.com/postgres/postgres/blob/8cb14c11610ee5a5e23b2ae7ba712a61e612e5c3/src/backend/storage/ipc/procarray.c#L1835-L1836), REL_16_STABLE). CloudNativePG's default metric of the same figure, `max_tx_duration_seconds`, is per `datname` too ([default-monitoring.yaml](https://github.com/cloudnative-pg/cloudnative-pg/blob/b48093a3ebf62735663be9cbc9cde083d51641fe/config/manager/default-monitoring.yaml)).

- **Not the read's own session** (`pid <> pg_backend_pid()`): `pg_backend_pid()` "Returns the process ID of the server process attached to the current session" ([functions-info](https://www.postgresql.org/docs/16/functions-info.html)).
- **Idle transactions count** (`state <> 'idle'` keeps `idle in transaction`): that state is "in a transaction, but is not currently executing a query" (monitoring-stats, 28.2.3), and "an open transaction prevents vacuuming away recently-dead tuples that may be visible only to this transaction; so remaining idle for a long time can contribute to table bloat" ([idle_in_transaction_session_timeout](https://www.postgresql.org/docs/16/runtime-config-client.html)).
- **The age is taken at `clock_timestamp()`, not `now()`**: `now()` is the "start of current transaction" ([functions-datetime](https://www.postgresql.org/docs/16/functions-datetime.html)), and "information about the current queries of all sessions is collected when any such information is first requested within a transaction" (monitoring-stats, 28.2.2), which is later. A transaction begun between the two has an `xact_start` after `now()`, and without the read's own row to keep the minimum down, its age would be negative. That collected information "will be displayed throughout the transaction" (28.2.2) while `clock_timestamp()` runs on, so the query is the first statement of the read: run after `pg_database_size`, the age would also count the time that figure took (measured 2026-12-04: a transaction ended 2 s before read 2.39 s).
- **What cmapi's role sees**: "Ordinary users can only see all the information about their own sessions (sessions belonging to a role that they are a member of). In rows about other sessions, many columns will be null", and roles with `pg_read_all_stats` "can see all the information about all sessions" (monitoring-stats, 28.2.2). `state` and `xact_start` are among the null columns ([pgstatfuncs.c](https://github.com/postgres/postgres/blob/8cb14c11610ee5a5e23b2ae7ba712a61e612e5c3/src/backend/utils/adt/pgstatfuncs.c#L621-L628)). docs/12 gives cmapi's role no such grant (`pg_monitor` has it), so a transaction of another role in cmapi's database, a DBA's for example, is not seen.

## The dashboards

The eight dashboards of `docs/01` ("Dashboards") are Perses dashboards in the OpenShift console, under **Observe**, **Dashboards (Perses)**, in the instance's namespace. The Cluster Observability Operator shows them (1.5 or later, with its `monitoring` UIPlugin set to `perses.enabled: true`). They show the KPIs that have a metric, and the signals around them. The KPIs that the API computes from the database (the `live` rows above) are on the portal's KPIs tab.

| What | Where |
|---|---|
| The source: one Grafana JSON for each dashboard | `dashboards/1-service-health.json` to `dashboards/8-system-resources.json` |
| The conversion | `python dashboards/convert.py --write`, with podman or docker: `percli migrate --online` against Perses v0.54.0 in a container, the version that the operator runs on the hub, then `percli lint --online`. CI runs `--check` (job `manifests`). It fails when a panel, a query or a variable does not convert, or when a written file is not what the script writes |
| The plain YAML | `deploy/manifests/environments/crc/55-perses-datasource.yaml` (PersesDatasource `cmapi-thanos`) and `56-perses-dashboards.yaml` (the eight PersesDashboards), `perses.dev/v1alpha2` |
| The chart | `cmapi-instance`, `dashboards.provider: perses`, the default, as `docs/01` says. `helm/values/kind.yaml` sets `none`, because kind has no `perses.dev` CRDs; `helm/values/crc.yaml` sets `perses`. `grafana` and `both` are not built (#1063) |
| The test | `cmapi/tests/service/test_dashboards.py` |
| The decisions and their sources | [`docs/reviews/2026-12-09-dashboards/README.md`](reviews/2026-12-09-dashboards/README.md) |

Each dashboard keeps these rules. `test_dashboards.py` holds the first three, and `helm/tests/compare-plain.py` holds the chart's part of the second. No test holds the last two:

- Each query reads a metric that cmapi exports, or that the platform exports and the hub's Thanos Querier serves: Prometheus's `up`, kube-state-metrics, and the kubelet's volume figures.
- Each selector names namespace `cmapi`. The chart changes it to the release's namespace, as it does in the alerts, so two instances on one hub do not mix.
- A figure that no code exports is not drawn. Each dashboard has one text panel, "Not built yet", that names the figure, its designed metric and #1061. A text panel never reads as 0.
- A gauge that each worker pod reads from the database (`cmapi_jobs_pending`, `cmapi_open_change_requests_oldest_age_seconds`, `cmapi_requests_in_state`, and the three below) is read with `max`. Each worker pod reports the same count, so `sum` would multiply it by the number of worker pods.
- The datasource forwards the viewer's own token to the Thanos Querier. So a person sees data only where the Thanos Querier lets that person read: `get` on `prometheuses/api` `k8s` in `openshift-monitoring`, which the platform's Role `cluster-monitoring-metrics-api` grants. The design gives the platform team the Perses dashboard editor role in the namespace and everyone else the viewer role (`persesdashboard-editor-role`, `persesdashboard-viewer-role`). Those bindings name the site's groups, so a person makes them; no file here does.

**The figures the database holds** (#1075). Each worker pod reads `cmapi_auto_approval_paused`, `cmapi_placement_backtest_breaches` and `cmapi_requests_stalled` from the database every 15 s, between jobs (`worker.py`, `Worker.gauges`): the stored kill switch, the breach count of the newest stored backtest, and the count of the newest `git_reconcile` that ended, which the next run's job carries. Only workers export these gauges. The three panels take the maximum worker value. `CmapiAutoApprovalPaused` fires when the maximum for `namespace="cmapi", job="cmapi-worker"` stays at 1 for 24 h (`deploy/manifests/environments/crc/50-monitoring.yaml:122-123`). Before #1075 each process exported what it had observed itself, and 0 from the moment it declared them, so the highest value could be a switch already resumed, an older count, or a 0 that nobody measured.

- **Not measured is NaN, never 0.** A worker pod exports NaN for each of the three until its first read, and for the breaches and the stalled requests while the database holds no backtest, or no `git_reconcile` has ended since the first start or the last failed run. A restart keeps the count: it is in the pending job's row. No stored switch is a measured 0: auto-approval runs. PromQL's `max` takes a number over NaN, and NaN is not `== 1`, so the alert does not fire on it (promtool 3.16.0, `deploy/tests/alert-rules/auto-approval-paused.test.yaml`). A stat panel shows NaN: Perses parses the sample with `parseFloat` and its `last-number` keeps any number, NaN included (read in its source; not seen on a cluster).
- **The breach count keeps its meaning.** A backtest whose target is not known yet (`met` null: no breach, and some placements with no snapshot since they were made) exports the breaches it found, 0, as before #1075; `GET /api/v1/capacity/reports` lists those placements as unknown. NaN for it was proposed and not chosen: it would change what the KPI counts ([the decision](reviews/2026-12-09-issue-1075/README.md)).
- **A busy worker reads late.** A worker pod refreshes them between jobs, so during a long job it reports its read from before the job, as for the job and request counts (#1072).
- **A database that cannot be read keeps no figure.** When a read fails, none of the six figures of `Worker.gauges` keeps the value of the read before it (#1110). `cmapi_jobs_pending`, `cmapi_open_change_requests_oldest_age_seconds` and `cmapi_requests_in_state` have no series, which Prometheus marks stale at the next scrape. The three above are NaN, as before the pod's first read. So `CmapiMergeFailed`, `CmapiAppliedNotMerged`, `CmapiSyncStuck`, `CmapiPruneStuck`, `CmapiWorkerBacklog` and `CmapiAutoApprovalPaused` return nothing and resolve, while a figure that another worker pod still reads still counts. When the read comes back, each alert's `for` starts again: during the outage nobody knew the state (promtool 3.16.0, `deploy/tests/alert-rules/database-unmeasured.test.yaml`). The heartbeat is not read from the database, so `CmapiWorkerNotLooping` is unchanged ([the decision](reviews/2026-12-10-issue-1110/README.md)).

**The worker's heartbeat** (#1069). The Service health panel "Seconds since the worker loop ran" shows the age of the oldest reported worker heartbeat (`dashboards/1-service-health.json:411`). Between jobs the heartbeat is the start of the loop's newest pass or the end of its last job. During a job it is the time of the scrape, up to `MAX_JOB_SECONDS` (1800 s) after the job started (`Worker.alive_at`, `cmapi/src/cmapi/worker.py:110-118`). `CmapiWorkerNotLooping` checks each reported heartbeat separately. It fires if one stays more than 120 s old for 2 min or if all heartbeat series in namespace `cmapi` are absent for 2 min (`deploy/manifests/environments/crc/50-monitoring.yaml:71-75`).

"built": cmapi exports each metric. "platform": the platform exports each metric. "not built": no code exports it yet (#1061). 58 panels draw a query: 53 read cmapi's metrics and 5 read the platform's. 25 figures of the design are not built.

| Dashboard | Panel | Metrics | Status |
|---|---|---|---|
| Service health | Request rate by status | `cmapi_http_requests_total` | built |
| Service health | Server errors (share of requests) | `cmapi_http_requests_total` | built |
| Service health | Latency p50, p90 and p99 | `cmapi_http_request_duration_seconds_bucket` | built |
| Service health | Slowest routes (p90) | `cmapi_http_request_duration_seconds_bucket` | built |
| Service health | Plans refused 503 validator-busy | `cmapi_validator_busy_total` | built |
| Service health | Scrape targets up | `up` | platform |
| Service health | Running releases | `cmapi_build_info` | built |
| Service health | Seconds since the worker loop ran | `cmapi_worker_last_loop_timestamp_seconds` | built |
| Service health | Jobs pending by kind | `cmapi_jobs_pending` | built |
| Service health | Job failures by kind | `cmapi_job_failures_total` | built |
| Service health | Oldest open request by state | `cmapi_open_change_requests_oldest_age_seconds` | built |
| Service health | Requests in the states the alerts watch | `cmapi_requests_in_state`, `cmapi_requests_stalled` | built |
| Service health | cmapi-capacity's requests, errors and latency | no metric | not built (#1061) |
| Service health | Outbox | `cmapi_outbox_pending` | not built (#1061) |
| Change flow | Requests by plugin | `cmapi_change_requests_total` | built |
| Change flow | Requests by environment | `cmapi_change_requests_total` | built |
| Change flow | Requests by status at submission | `cmapi_change_requests_total` | built |
| Change flow | Lead time p90 by approval | `cmapi_change_lead_time_seconds_bucket` | built |
| Change flow | Lead time p50 by approval | `cmapi_change_lead_time_seconds_bucket` | built |
| Change flow | Approval wait p50 and p90 | `cmapi_approval_wait_seconds_bucket` | built |
| Change flow | Validation refusals by source | `cmapi_validation_failures_total` | built |
| Change flow | Plans refused before Git by code | `cmapi_plan_refusals_total` | built |
| Change flow | Requests for an environment this instance does not serve | `cmapi_environment_not_served_total` | built |
| Change flow | Operation runs by result | `cmapi_operation_runs_total` | built |
| Change flow | Change failure rate | no metric | not built (#1061) |
| Change flow | Self-service rate | no metric | not built (#1061) |
| Change flow | Drift | `cmapi_sync_drift_total` | not built (#1061) |
| Approvals | Oldest pending approval by environment | `cmapi_open_change_requests_oldest_age_seconds` | built |
| Approvals | Approval wait p90 by rule | `cmapi_approval_wait_seconds_bucket` | built |
| Approvals | Kill switch | `cmapi_auto_approval_paused` | built |
| Approvals | Policy mode by environment | `cmapi_policy_mode` | built |
| Approvals | Auto-approvals by policy | `cmapi_auto_approvals_total` | built |
| Approvals | Fallbacks by guard | `cmapi_auto_approval_fallbacks_total` | built |
| Approvals | Namespace expiry actions | `cmapi_expiry_actions_total` | built |
| Approvals | Pending approvals by rule and channel | no metric | not built (#1061) |
| Approvals | Approval window | `cmapi_approval_timeout_seconds` | not built (#1061) |
| Approvals | Namespaces by expiry state | no metric | not built (#1061) |
| Approvals | Policy failures by policy | no metric | not built (#1061) |
| Capacity and placement | Placement answers by result | `cmapi_placement_requests_total` | built |
| Capacity and placement | Clusters excluded by reason | `cmapi_placement_excluded_total` | built |
| Capacity and placement | Backtest breaches (30 days) | `cmapi_placement_backtest_breaches` | built |
| Capacity and placement | CPU and memory commitment and headroom by environment, region and zone | `cmapi_cluster_commitment_ratio`, `cmapi_cluster_quota_headroom`, `cmapi_capacity_target_ratio` | not built (#1061) |
| Capacity and placement | Largest placement | no metric | not built (#1061) |
| Capacity and placement | Snapshot age | `cmapi_capacity_snapshot_age_seconds`, `cmapi_capacity_snapshot_runs_total` | not built (#1061) |
| Capacity and placement | Reservations | `cmapi_reservations_active` | not built (#1061) |
| Namespace efficiency | Namespaces by state | `cmapi_namespaces` | built |
| Namespace efficiency | Managed coverage by cluster | `cmapi_namespaces` | built |
| Namespace efficiency | Slack cores by environment and region | `cmapi_analysis_slack_cores`, `cmapi_analysis_runs_total` | not built (#1061) |
| Namespace efficiency | Verdict counts | no metric | not built (#1061) |
| Namespace efficiency | Recommendations by state | `cmapi_recommendations` | not built (#1061) |
| Namespace efficiency | Capacity recovered | `cmapi_recommendations` | not built (#1061) |
| Fleet dependencies | Cluster status | `cmapi_cluster_status` | built |
| Fleet dependencies | Import token life left | `cmapi_cluster_token_expiry_seconds` | built |
| Fleet dependencies | Token renewals by outcome | `cmapi_cluster_token_renewals_total` | built |
| Fleet dependencies | Cluster API calls by result | `cmapi_cluster_api_calls_total` | built |
| Fleet dependencies | Clusters read without TLS verification | `cmapi_cluster_tls_insecure` | built |
| Fleet dependencies | Git operations by result | `cmapi_git_operations_total` | built |
| Fleet dependencies | Git operation latency p90 | `cmapi_git_operation_seconds_bucket` | built |
| Fleet dependencies | Git host API calls by code | `cmapi_git_platform_requests_total` | built |
| Fleet dependencies | Git host webhook deliveries | `cmapi_git_webhook_deliveries_total` | built |
| Fleet dependencies | Sync signal: Argo CD notifications | `cmapi_argocd_webhook_deliveries_total` | built |
| Fleet dependencies | Git workdir by worker pod | `cmapi_git_workdir_bytes` | built |
| Fleet dependencies | Cluster API latency | `cmapi_cluster_api_calls_duration_seconds` | not built (#1061) |
| Fleet dependencies | Thanos latency | `cmapi_thanos_query_duration_seconds` | not built (#1061) |
| Access | Refused tokens by reason | `cmapi_auth_failures_total` | built |
| Access | Top denied permissions | `cmapi_authz_denied_total` | built |
| Access | Signing key (JWKS) refreshes by result | `cmapi_jwks_refresh_total`, `cmapi_jwks_keys_skipped_total` | built |
| Access | Calls refused: identity provider unavailable | `cmapi_idp_unavailable_total` | built |
| Access | Calls refused 429 by a rate limit | `cmapi_rate_limited_total` | built |
| Access | Keycloak health | no metric | not built (#1061) |
| System resources | Memory against limit | `cmapi_process_memory_bytes`, `cmapi_process_memory_limit_bytes` | built |
| System resources | Memory used | `cmapi_process_memory_bytes` | built |
| System resources | CPU against limit | `cmapi_process_cpu_usage_seconds_total`, `cmapi_process_cpu_limit_cores` | built |
| System resources | CPU throttled periods | `cmapi_process_cpu_throttled_periods_total`, `cmapi_process_cpu_periods_total` | built |
| System resources | Container restarts (15 min) | `kube_pod_container_status_restarts_total` | platform |
| System resources | Last termination: OOMKilled | `kube_pod_container_status_last_terminated_reason` | platform |
| System resources | Replicas ready | `kube_deployment_status_replicas_ready`, `kube_deployment_spec_replicas` | platform |
| System resources | Database volume fill | `kubelet_volume_stats_used_bytes`, `kubelet_volume_stats_capacity_bytes` | platform |
| System resources | Event-loop lag | `cmapi_event_loop_lag_seconds` | not built (#1061) |
| System resources | Database pool and connections | `cmapi_db_pool_connections`, `cmapi_db_pool_size`, `cmapi_db_connections`, `cmapi_db_connections_max` | not built (#1061) |
| System resources | Database size by schema and WAL | `cmapi_db_size_bytes`, `cmapi_db_wal_bytes` | not built (#1061) |
| System resources | Oldest open transaction | `cmapi_db_oldest_transaction_seconds` | not built (#1061) |
| System resources | Backup age | `cmapi_db_backup_last_success_timestamp_seconds` | not built (#1061) |


`cmapi_overloaded_total` (#1126) counts the requests that a full API pod refused 503 `overloaded`. cmapi exports it, and no dashboard panel or alert reads it yet (the review record of #1126 lists this as not done).

## Proof

| What | Where it ran | Result |
|---|---|---|
| The six live KPIs, their formulas, null for an empty denominator, the cgroup figures, the permission | The service suite on macOS, PostgreSQL 16 on `127.0.0.1:55432`, 2026-11-13: `tests/service/test_kpis.py` | 5 passed. On the code before the review, 4 of the 5 failed |
| The self-service rate: two synced requests, one approved by a team group and one by the platform group, give 0.5; a request with an approval that has no stored group is in neither part | The same suite, `tests/service/test_self_service_rate.py` | 2 passed. On the code before #171 the API had no such row |
| The auto-approval counters (#1111): a create that falls back counts 1 fallback, a dry run 0, and a create planned while paused and approved at submit 1 approval and no fallback; each time the counters equal the database's two parts of `auto-approval-rate` | The service suite on macOS, PostgreSQL 16.15 on `127.0.0.1:55432`, 2026-12-10: `tests/service/test_fallback_counted_once_1111.py` | 3 passed. On `main` (`2cfbff58`) all 3 failed, with 2, 1 and 1 fallbacks |
| `cmapi_namespaces`: a managed, an unmanaged and two reserved namespaces give 1, 1 and 2; a cluster that is not listed has no sample; no drift counter is declared | The same suite, `tests/service/test_namespaces_metric.py` | 3 passed. On the code before #172 the metric had no sample |
| The oldest open transaction (#974): one open in the server's `postgres` database reads 0.0; one open and idle in cmapi's database reads its age; one begun after the read's own transaction has no negative age | The service suite on macOS, PostgreSQL 16.15 on `127.0.0.1:55432`, 2026-12-04: `tests/service/test_kpis.py` | 14 passed. On `main` the first read 1.09 s and the third had no query to run. Four mutants, one for each clause of the query (`now()`, no `pid`, no `datname`, only `active`), each failed a test |
| The first case without a timing assumption (#1213): with a transaction open in `postgres` and a local writer open, the query sees the writer; the same query over only the foreign session and the read's own finds none | The service suite on macOS, PostgreSQL 16 on `127.0.0.1:55432`, 2026-12-22: `tests/service/test_kpis.py` 10 times in a row, then the #1213 test alone 50 times | 10 × 15 passed, and 50 of 50. The query without its `datname` clause, and without its `pid` clause, each failed it. CI's flake read 0.01134 s from a session not named in the record |
| The recorded sample with a transaction open in `postgres` all through the run | The same suite, `tests/service/test_api_samples.py` with `CMAPI_WRITE_SAMPLES=1`, into a scratch copy | `oldestTransactionSeconds` 14.27 on `main`, 0.0 with the fix |
| The eight dashboards (#16): each query on a metric that cmapi or the platform exports, in namespace `cmapi`; each object valid against the operator's CRD; one "Not built yet" panel each; this document's table equal to them; the chart's files equal to the plain YAML | The service suite on macOS, 2026-12-09: `tests/service/test_dashboards.py` | 25 passed. On `main` (`854132b8`) 20 of the 25 failed; the 5 that passed test the metric check itself. A query on `cmapi_db_connections` and a "built" row for the event-loop lag each failed a test |
| The conversion: `percli migrate --online` and `percli lint --online` of the eight sources against Perses v0.54.0 | `python dashboards/convert.py --check`, podman on macOS, 2026-12-09 | The written files are current. A source with a heatmap panel, which percli cannot convert, fails: "placeholder at .panels.0_0" |
| The nine objects against CRC's API server | `oc apply --dry-run=server --validate=strict -n cmapi`, and the server-side form of step 6; CRC, COO 1.5.3, 2026-12-09 | 9 accepted, nothing persisted. A dashboard with no `layouts` and one with an unknown field were each refused |
| The three figures the database holds (#1075): each follows the state another pod stored (a switch paused then resumed, a backtest of 4 then 0 breaches, a reconcile result of 2 then 0); a figure not held is NaN; `met` null keeps the count; the API process exports none; a worker that has read nothing exports NaN; `git_reconcile` keeps its count with the next run | The service suite on macOS, PostgreSQL 16.15 on `127.0.0.1:55432`, 2026-12-09: `tests/service/test_instance_gauges_1075.py` | 7 passed. On `main` (`407454ef`) 6 of the 7 failed; the one that passed holds the count's meaning |
| `CmapiAutoApprovalPaused` on the workers' stored switch (#1075) | `python deploy/tests/alert-rules-test.py`, promtool 3.16.0 on macOS, 2026-12-09: `deploy/tests/alert-rules/auto-approval-paused.test.yaml` on both rule files | The 5 cases pass. On `main`'s rules 4 of the 5 failed. Three wrong expressions (`main`'s, `max` over the API's pods too, and one alert for each worker pod) are each refused by at least one case |
| The six database figures while the database cannot be read (#1110): after one good read, a database that refuses every connection leaves each labelled gauge with no series and each other one NaN; the figures come back with the database; the loop logs `gauges_failed` and goes on | The service suite on macOS, PostgreSQL 16.15 on `127.0.0.1:55432`, 2026-12-10: `tests/service/test_gauges_unmeasured_1110.py` | 3 passed. On `main` (`2cfbff58`) 2 of the 3 failed; the one that passed holds that the figures come back |
| The six alerts on those figures resolve on stale or NaN input, another worker's count still fires, and `CmapiAutoApprovalPaused` counts its 24 h again after the outage (#1110) | `python deploy/tests/alert-rules-test.py`, promtool 3.16.0 on macOS, 2026-12-10: `deploy/tests/alert-rules/database-unmeasured.test.yaml` on both rule files | The 7 cases pass. The rules did not change; with series that keep their values, as `main` exported them, 6 of the 7 fail |
| Any KPI value on a cluster, Prometheus scraping, a dashboard that shows data, an alert that fires | CRC | Not run. The CRC work is stopped (#157) |

## Diagram sources

The figure is `docs/diagrams/kpis/source.html`, drawn to diagram-kit's `/visual` standard. Render it again with `diagram-render docs/diagrams/kpis/source.html docs/diagrams/kpis kpis`. The picture, the text twin above and the page change together.
