# PR 909 review · reviewer 1 · 2026-12-02

**Request changes.** A deployment at schema 0015 can report ready while the new routes and workers need 0016. Other merge-relevant findings concern historical namespace visibility, missing decisions under load, counter sampling and monthly aggregation. The patch and its regression tests are reproduced in the appendix. All line references below identify the supplied `head/` snapshot. Backend module paths are relative to `cmapi/src/cmapi/`, service tests to `cmapi/tests/service/` and portal paths to `cmapi-portal-ui/`.

**Execution status: not run for every test and mutation below.** The required `sysctl -n vm.loadavg` returned “Operation not permitted”. Neither a pre-fix failure nor a post-fix pass is an observed result. No database or cluster was contacted. The code graph reported a different project, a fallback branch and 30 stale files. I reviewed the snapshot directly. During document preparation the citation updater internally invoked `git ls-files` and exited 128. I stopped that operation. The working copy also received concurrent citation edits. A direct text comparison found 0 mismatches among 249 recorded source spans. The citation updater itself was not rerun.

## Findings and regressions

| Severity | Evidence in head | Scenario, fix and expected regression signal |
|---|---|---|
| High | `core/db/__init__.py:87`, `core/db/migrations/versions/0016_component_samples_and_kpi_exports.py:33` | Readiness accepts 0015. The dashboard can turn undefined-table errors into unavailable KPIs and the exporter cannot write. Set the required revision to 0016 in this checkout. Existing `test_pr40_convergence.py:128` compares it with the latest filename. Added `test_reports_require_the_reporting_schema` specifically rejects the predecessor. |
| High · authorization | `core/reports.py:139` | After a cluster moves from dev to rnd, the current registry environment relabels dev verdicts as rnd and admits a new rnd-only reader to historical namespace names and usage. Use the sweep's recorded environment and also verify current access for a registered cluster. The moved-cluster regression checks both one-environment readers and the combined reader, including the returned environment. |
| Medium · authorization | `plugins/reports/router.py:231` | The explicit unmanaged-report cluster filter gives 404 for a missing cluster and 200 with an empty array for an existing cluster outside the caller's grant. Make the out-of-scope response match an unknown ID. The scoped-role test expects 404 for the real hidden cluster and verifies that the unfiltered list stays empty. |
| Medium | `core/db/repo.py:130`, `core/db/repo.py:136`, `routers/requests.py:85` | A long-pending request decided today can fall outside the 5,000 newest submissions and disappear from the first page. Head also collects every environment's decision IDs and expands them into SQL parameters, and admits future-dated events. Join requests and events, apply visibility and search in SQL, bound both endpoints of the time filter, group by request and order by decision before the existing limit. The decision-window regression uses a one-row repository cap with reversed submission order, a future event and an empty environment. |
| Medium | `core/component_samples.py:48` | Two writes for one pod can commit out of observation order. The older writer can displace the newest reading or install a zero-length pair. Add a strict timestamp predicate to the conflict update. The late/duplicate test writes observations at 0, 30, 10 and 30 seconds and checks the original 30-second pair survives. |
| Medium | `settings.py:76`, `core/component_samples.py:31`, `core/component_samples.py:52`, `core/component_samples.py:92` | A healthy slow writer vanishes after 90 seconds and another pod can delete its previous reading after an hour. Store each writer's three-interval expiry, index it, and prune only expired rows older than an hour. Use the writer's interval because deployments can have different settings. The slow-worker/fast-API regression checks visibility, pruning and eventual expiry. |
| Medium | `core/component_samples.py:70`, `core/kpi.py:59` | After a cgroup restart, usage can visibly decrease while other counters already exceed their previous values. Head can report a throttling ratio across two cgroups. In addition, absent throttling fields become numeric zeros when periods are present. Suppress the whole CPU interval on an observed reset and preserve independently absent fields in JSON and the collector. The mixed-reset test expects both ratios unavailable. The partial-file test checks nulls and the omitted Prometheus series. |
| Medium | `core/kpi.py:305`, `src/portal/KpisTab.tsx:63`, `src/portal/KpisTab.tsx:133` | A database failure loses the absent worker and capacity entries. When no usable thresholds were measured the dashboard can still say “healthy” and “all healthy”. Retain the local reading, explain the other components and render incomplete threshold coverage explicitly. The offline database test checks both missing components. The portal test checks the summary with the recorded unmeasured component. |
| Medium | `core/kpi.py:250`, `core/reports.py:63`, `core/approvals.py:262` | A synced `none-required` change counts as a human approval and a namespace created by “people”. Keep it out of both policy-approved and people-approved lead-time populations and retain its stored reason in the creation report. The regression asserts two empty populations and the exact approval bucket. |
| Medium | `core/kpi.py:262`, `docs/17-kpis.md:28` | PR 909 changes the shipped cmapi failure formula. Its helper intersects the numerator with the merged denominator, omitting a failed request that never reached merge. The previous implementation in `pr.diff` counted failures independently. The working-copy fix dates a pre-merge failure by finish, dates a merged failure by merge and keeps the denominator as merges. The regression uses one successful merge and one pre-merge failure. This preserves the local metric. With two such failures per merge it can exceed 100%, so it must not be interpreted as DORA's deployment failure fraction. |
| Medium | `core/kpi.py:230`, `core/kpi.py:234`, `core/kpi_export.py:65` | A status change committed between count, percentile and scope queries can make a live KPI disagree with its sample count, or freeze incompatible instance and team results in one export. Read a consistent snapshot for the dashboard and for the export computation. The latter uses a separate read-only transaction so job fencing and acknowledgement can use the original write transaction. Reuse the measured quota rows for the cluster breakdown. The regression inspects the actual transaction isolation at both entry points. |
| Medium | `core/kpi_export.py:91` | The single multi-values insert uses seven bind parameters per row. A 10,000-row archive needs 70,000. Batch at 1,000 rows inside the existing atomic write transaction. The large-export regression checks the inserted count and a second insert of identical keys. |
| Medium | `plugins/reports/router.py:106`, `core/listquery.py:166` | A recreated namespace can have two stored creation records with identical cluster, name and completion timestamp, for example in restored history. A strictly greater-than cursor skips the second. Use the unique request ID in the sort key. The regression requests one row per page and checks both IDs. |
| Medium | `plugins/reports/router.py:276` | The month regex accepts year zero and the Python date constructor then raises an unhandled exception. Reject that year alongside invalid months. The route test expects 422 for `0000-01`. |
| Medium | `src/portal/ApprovalsTab.tsx:61`, `src/api/hooks.ts:305` | Approving the last slot or rejecting a request leaves “Recently decided” stale on the open tab. The mutation invalidates lists without refetching them. Reload just the recent list after a final decision. The browser regression waits for the decided ID in that panel while the original confirmation remains on screen. |
| Medium | `core/kpi_export.py:45–49`, `core/db/repo.py:279–284` | A request that failed last month and merged after a retry this month can retain last month's finish time. The instance export counts the merge while its team and cluster can disappear. Include requests merged inside the month in scope discovery. The regression `test_retry_merged_this_month_has_cluster_and_team_export_rows` requires a one-merge denominator for each of the three scopes. |

## Authorization policy and information returned

All four report handlers declare and enforce `reports:read` at `plugins/reports/router.py:97,165,224,269`. A missing token is rejected separately. Created-namespace rows and their totals come from the filtered query at `core/reports.py:53`. The unmanaged report filters each cluster before listing its Git folders at `core/reports.py:172`. Quota medians are computed after visibility filtering at `core/reports.py:139`, subject to the historical-environment finding above.

**Yes, an environment-limited grant can see other environments' team and cluster names, sample counts and instance-wide KPI values in the monthly archive.** The query reads every row of the month at `plugins/reports/router.py:281–294`. The `(month, kpi_id, scope, scope_value)` key has no environment. Filtering by current cluster names cannot disentangle a team aggregate or recover a scoped percentile. Likewise `routers/admin.py:277–285` passes no identity to the instance dashboard. The updated brief preserves shipped operator and admin access, and docs/14 explicitly describes these two aggregates as instance-wide. The patch retains HTTP 200 for a limited grant on both endpoints. Treat granting `reports:read` as authorizing that disclosure under this contract. Strict environment isolation for these two outputs would require changing this policy. [Authorization matrix, lines 55 and 106](../head/docs/14-authorization.md#L106)

`GET /requests?decidedSince=` requires `requests:read`. Its response uses the caller's readable environments before counting and paging (`routers/requests.py:68,83,95`, `core/db/repo.py:127`). The `approver=me` list adds personal eligibility, pending-state and approving-group checks. A decided list is readable history, including decisions made by others in those environments. The tests include a scoped reader with a real decision in the other environment. The original SQL's broad intermediate query was a cost and correctness issue even though the response filtered the rows.

## Migration, writers and retention

The supplied migration creates exactly two tables at lines 33 and 43, with the matching column types, nullability, keys and checks at `core/db/models.py:417–448`. Downgrade at lines 60–63 drops both tables and leaves the old schema in place. It destroys their data. The next daily run can regenerate only the preceding completed calendar month. The exported-month lookup uses the leading column of the composite primary key. The sample primary key supports conflict arbitration on component and pod. The original freshness and prune predicates on `sampled_at` have no matching time index. Small tables may still be cheaper to scan. The patch adds a freshness index in both definitions.

Renumber **after** #910 is present: filename, revision to 0017, parent to the actual #910 revision, header, required readiness revision and generated schema inventory must move together. Update the migration references in both model docstrings, `docs/16-data-model.md:26,27,320`, `docs/GLOSSARY.md:227` and the review decision record. Tests including `test_migrate_log_614.py:58,63` compare against the required revision. `scripts/db-schema-doc.py:46` writes the head from the database. This is mechanical for unpublished revisions. A database already stamped with this PR's 0016 cannot distinguish it from #910's 0016 by number alone. Alembic says “the new file’s down_revision identifier would point to this one”. [Alembic tutorial, accessed 2026-12-02](https://alembic.sqlalchemy.org/en/latest/tutorial.html#create-a-migration-script)

The job is registered in `jobs/__init__.py:53,60`. It selects the previous complete UTC calendar month, including December across a January boundary, checks for an export, writes it, marks the job done and schedules its successor after 86,400 seconds (`core/kpi_export.py:31–40`, `jobs/kpi_export.py:16–27`). The job's existing partial unique index handles null request IDs with `coalesce` (`core/db/models.py:276`). Row claiming uses `SKIP LOCKED` and the worker validates its lease generation in the write transaction (`core/db/repo.py:370`, `worker.py:136`). A retry of a complete month adds no duplicate keys. The ordinary worker commits the full export and successor together. The existence check assumes an intact transactionally written archive. A manually imported partial month would be treated as exported.

API and worker use dedicated sampler threads (`main.py:273`, `worker.py:247`), disabled at interval zero. The period includes write duration plus the configured wait. Different pod hostnames keep separate pairs. Processes sharing a component and hostname share one pair of **cgroup** readings. Sampling storage scales with active pods and churn within retention, with cleanup by the next successful writer. Monthly storage grows with months and distinct scopes. No export TTL or all-missed-months backfill exists. A worker down throughout a calendar month can leave an older gap permanently. The brief asks for the last complete month. No historical exports were scheduled for deletion.

PostgreSQL guarantees “an atomic INSERT or UPDATE outcome” on conflict. That guarantee does not order writers by their measurement timestamps. Its default isolation also allows “two successive SELECT commands” to “see different data”. The protocol limit is “query parameters | 65,535”. [PostgreSQL INSERT](https://www.postgresql.org/docs/16/sql-insert.html) · [Transaction isolation](https://www.postgresql.org/docs/16/transaction-iso.html) · [Database limits](https://www.postgresql.org/docs/16/limits.html), accessed 2026-12-02.

## Measurement and portal contracts

- **Window and turnaround.** The dashboard takes 30 elapsed days, ending at its UTC observation time (`core/kpi.py:273–285`, `core/kpi_catalog.py:41`). SQL includes the lower instant and excludes the upper instant. Lead time ends at sync, auto-approval eligibility at submission, approval turnaround at the human `approved` event. A retry updates `approved_at` but does not emit another human approval (`core/db/repo.py:278`, `routers/requests.py:210`, `core/kpi.py:202,240`). The monthly export uses calendar boundaries on the same formulas. DORA describes throughput “over a period of time” and change failure as the “ratio of deployments that require immediate intervention following a deployment”. The product mockup selects the 30-day window. DORA neither prescribes it nor defines a cmapi request as a deployment. [DORA metrics, accessed 2026-12-02](https://dora.dev/guides/dora-metrics/)
- **Samples, resets and unavailable values.** Kernel CPU times are in microseconds. The file reports usage for “all the processes in the cgroup”, with bandwidth statistics dependent on controller availability. Head converts microseconds to seconds at `core/kpi.py:52–60`. Six CPU seconds over 30 wall seconds yields 0.2 cores, or 40% of a 0.5-core limit. Throttled share is delta throttled periods divided by delta periods. A first sample, a nonpositive time interval or an unavailable denominator yields null. A zero observed increase can legitimately yield zero. Prometheus says “Breaks in monotonicity (such as counter resets due to target restarts) are automatically adjusted for”. Its range rate also extrapolates. cmapi deliberately discards a reset-spanning interval. Capacity runs inside the worker, so the missing standalone component has an explanation. [Linux cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html) · [Prometheus rate](https://prometheus.io/docs/prometheus/latest/querying/functions/#rate), accessed 2026-12-02.
- **Namespace creation.** Head counts each synced `namespaces/create` request in the completion window (`core/reports.py:49–65`), including recreation after deletion. This measures recorded creations. Distinct currently existing namespace names and namespaces created outside cmapi answer different questions. There is no join multiplying those records. The fix covers equal-key pagination and approval classification.
- **Quota efficiency.** The sweep stores cores and bytes, uses the smallest applicable unscoped hard quota per resource and writes the 14-day usage peak into verdict evidence (`capacity/sweep.py:40–65`, `capacity/verdicts.py:132–147`). Reports choose one latest sweep per cluster, group by cluster/namespace/resource, take the higher measured CPU or memory fraction, and contribute each measured namespace exactly once (`core/reports.py:95–110,142–156`). A missing resource permits the other to contribute. A zero peak with a positive hard is measured zero. No hard or no usable peak for either resource gives null. Failed latest sweeps can legitimately show missing figures. The added regression combines a real zero, repeated verdicts and an even-sized population. Python documents the “mean of middle two” method. [Python statistics, accessed 2026-12-02](https://docs.python.org/3/library/statistics.html#statistics.median)
- **Unmanaged namespaces.** The report uses the same standing function, Git folder test, exclusions, metadata and owning Application as adoption (`core/reports.py:183–209`, `plugins/adoption/router.py:59–88,109`). Candidate sets agree **for matching inputs**. The report reads the watch cache while adoption lists live namespaces. A change between a watch update and a live list can cause a temporary difference. A cluster with no completed first list returns null counts and a reason. The unmanaged report also deliberately includes skipped and unlabelled rows.
- **Portal.** The KPI tab reads each component, absent reason, value, target and server-calculated result (`src/portal/KpisTab.tsx:34–48,51–77,153–166`). Null renders “unavailable” and a measured zero remains zero. The recent panel requests seven days with a limit of ten, shows policy, human or rejected decisions and the current delivery state (`src/portal/ApprovalsTab.tsx:17–26,71–108`). This matches the structure of `mockups/portal/Main.dc.html:2082`. **Low, report only:** the mockup's “tier → medium” and “limitrange change” become the generic stored action “update” at `ApprovalsTab.tsx:95`. The UI test explicitly expects “ledger-dev update”.

## Would the original tests catch a removed guard?

These are predictions from the fixtures and assertions. No mutation was executed.

| Suite and head lines | Mutations the assertions should detect | Mutations that can survive the original suite |
|---|---|---|
| `test_kpis.py:39,54,62,100,118,132,154` | Removing a catalog row, turning an empty denominator into zero, using cumulative CPU as a rate, removing the route permission, moving the change-failure window, or reading the retry timestamp for p50 changes a named assertion. | The old request at line 141 is also changed to `sync_failed`. Removing only the synced-lead-time lower bound still excludes it on status. The retry regression asserted only p50. No approval event straddled the window edge, no fixture separated a pre-merge failure from a merged failure, and no unreadable component database was exercised. The patch adds independent boundary, failure, partial-file and outage cases and checks both percentiles after retry. |
| `test_component_samples_147.py:21,35,48,58,73` | Raw usage instead of the two-point slope, omitting division by CPU limit, retaining a stopped pod, dropping the pod key, skipping deletion, omitting the worker or rethrowing a sampler error changes an assertion. | Every counter decreases together in the reset fixture. It cannot distinguish per-counter handling from discarding the whole reset interval. The samples always arrive in chronological order. The freshness test uses only default cadence. Removing thread start or schedule wiring can also leave these direct tests green. |
| `test_recently_decided_304.py:25,54` | Submission order instead of decision order, dropping any of the three decision types, accepting retry, removing the cutoff or allowing `approver=me` with `decidedSince` changes a named expectation. | A single environment with four rows cannot detect an absent visibility predicate, the ordering mistake before the 5,000 cap, or admission of future events. The additions cover visibility, upper bound and the order in which the cap is applied. |
| `test_reports_27.py:38,63,78,87,122,155,165,190,203,256` | Broadening the creation window, lifting the four route guards, admitting rnd-only readers to dev namespace rows, choosing CPU alone, counting null as zero, using a prior sweep, changing adoption standing for the seeded candidate, treating an unlisted cluster as empty, and changing stored values on the second job run each contradict an assertion. | The original creations fixture has a pending row but no synced non-create, so removing only the action filter can survive. Different namespace names mask a colliding cursor. Three measured values miss the even median; one verdict per resource misses duplication. The candidate comparison explicitly refreshes the cache. Monthly expected rows partly call the implementation used by the job. Removing only `ON CONFLICT DO NOTHING` survives the second run because `exported()` skips the insert. The direct store replay reaches the SQL, and the quota and paging additions exercise these edge cases. |

A source assertion or fixture that survives one mutation can still catch another. The four suites provide no independent demonstration of two-worker concurrency, migration execution time or query plans. There was no load or database run from which to infer those properties.

## Additional Low findings · report only

- `plugins/reports/router.py:233–234` collects every visible cluster before applying a single-cluster filter. A slow Git listing on another visible cluster can delay that request.
- `src/portal/KpisTab.tsx:61` describes every null interval as “one sample”. Two samples spanning a reset or missing counters can produce that result.
- `plugins/reports/router.py:291–292` uses platform-dependent year padding for YYYY-MM. Historical years below 1000 can lose their leading zero. Worker-generated contemporary dates are unaffected.

## Full fix and regression code

The unified patch below is also supplied as [codex-fix.diff](codex-fix.diff). Paths are relative to the project root. The report and patch are both under `export/` to honor the working-copy restriction. The appendix includes the implementation and regression assertions. Generated examples and types were adjusted as text. Their generator round trip remains unverified.

````diff
--- a/cmapi/contract/openapi.json
+++ b/cmapi/contract/openapi.json
@@ -2652,7 +2652,7 @@
         "additionalProperties": false,
         "properties": {
           "approval": {
-            "description": "`auto:<policy>` when a policy approved it, else `people`",
+            "description": "`auto:<policy>` when a policy approved it, `none-required` when no approval was required, else `people`",
             "examples": [
               "auto:baseline-dev"
             ],
@@ -3895,7 +3895,7 @@
           "reason": {
             "description": "Why no process of it reports",
             "examples": [
-              "no worker process has sampled itself in the last 90 seconds"
+              "no fresh worker sample within three sampling intervals"
             ],
             "title": "Reason",
             "type": "string"
@@ -4625,7 +4625,7 @@
             "type": "array"
           },
           "components": {
-            "description": "Each process of the instance that sampled itself in the last 90 seconds, by component then pod, with its cgroup figures and rates",
+            "description": "Each process of the instance that sampled itself within three sampling intervals, by component then pod, with its cgroup figures and rates",
             "items": {
               "$ref": "#/components/schemas/KpiComponent"
             },
@@ -6313,7 +6313,7 @@
             "additionalProperties": {
               "type": "integer"
             },
-            "description": "The same, per approval: each policy, and `people`",
+            "description": "The same, per approval: each policy, `none-required`, and `people`",
             "examples": [
               {
                 "auto:baseline-dev": 9,
@@ -12392,7 +12392,7 @@
     },
     "/api/v1/admin/kpi": {
       "get": {
-        "description": "The KPIs tab's data (#147, #311). `components`: each api and worker process that sampled its own cgroup in the last 90\nseconds, with its memory and CPU against its limits, and its CPU rate and throttled share between its last two samples, 30\nseconds apart; `absentComponents` names a component that none reports, and why. `database`: the pool, connections and\nsize. `kpis`: one row for each KPI of docs/17-kpis.md, with its value over its `window` (the delivery KPIs over the 30\ndays of `window`), the number of records behind it, and the value against the target (`result`). A KPI that cmapi does\nnot compute, or that has nothing to measure, has a null value and `unavailableReason`, never 0.\n\n**Requires** `reports:read`.",
+        "description": "The KPIs tab's data (#147, #311). `components`: each api and worker process that sampled its own cgroup within three sampling\nintervals, with its memory and CPU against its limits, and its CPU rate and throttled share between its last two samples\n(30 seconds apart by default); `absentComponents` names a component that none reports, and why. `database`: the pool, connections and\nsize. `kpis`: one row for each KPI of docs/17-kpis.md, with its value over its `window` (the delivery KPIs over the 30\ndays of `window`), the number of records behind it, and the value against the target (`result`). A KPI that cmapi does\nnot compute, or that has nothing to measure, has a null value and `unavailableReason`, never 0.\n\n**Requires** `reports:read`.",
         "operationId": "admin_kpi",
         "responses": {
           "200": {
@@ -12402,7 +12402,7 @@
                   "absentComponents": [
                     {
                       "component": "worker",
-                      "reason": "no worker process has sampled itself in the last 90 seconds"
+                      "reason": "no fresh worker sample within three sampling intervals"
                     },
                     {
                       "component": "capacity",
@@ -12532,7 +12532,7 @@
                       "name": "Change failure rate",
                       "result": "on-target",
                       "samples": 1,
-                      "source": "database: failed, sync_failed or reverted requests over merged requests, merged in the window",
+                      "source": "database: failed, sync_failed or reverted requests over merges in the window, counting pre-merge failures when they finished",
                       "target": "under 5%",
                       "targetStatus": "proposed",
                       "threshold": {
--- a/cmapi/src/cmapi/contract/samples.json
+++ b/cmapi/src/cmapi/contract/samples.json
@@ -453,7 +453,7 @@
           "absentComponents": [
             {
               "component": "worker",
-              "reason": "no worker process has sampled itself in the last 90 seconds"
+              "reason": "no fresh worker sample within three sampling intervals"
             },
             {
               "component": "capacity",
@@ -583,7 +583,7 @@
               "name": "Change failure rate",
               "result": "on-target",
               "samples": 1,
-              "source": "database: failed, sync_failed or reverted requests over merged requests, merged in the window",
+              "source": "database: failed, sync_failed or reverted requests over merges in the window, counting pre-merge failures when they finished",
               "target": "under 5%",
               "targetStatus": "proposed",
               "threshold": {
--- a/cmapi/src/cmapi/core/component_samples.py
+++ b/cmapi/src/cmapi/core/component_samples.py
@@ -8,10 +8,10 @@
 loop): the new sample, and the one before it. A rate is the change of a cumulative cgroup counter between the two samples,
 divided by the seconds between them, as Prometheus's rate() is "the per-second average rate of increase of the time series in
 the range vector" (https://prometheus.io/docs/prometheus/latest/querying/functions/, read 2026-12-02). A counter that went
-down was reset (a container restart starts a new cgroup); like rate(), which says "Breaks in monotonicity (such as counter
-resets due to target restarts) are automatically adjusted for", the pair gives no rate then, and the next pair does.
+down indicates a reset. cmapi suppresses the interval that crosses it. Prometheus rate() adjusts for the reset and
+extrapolates over its range.
 
-A row older than STALE_SECONDS is a process that stopped: it is not shown. A row older than PRUNE_AFTER is deleted by the
+A row past its third missed sample is a process that stopped: it is not shown. A row older than PRUNE_AFTER is deleted by the
 next writer, so a pod that is gone leaves no row behind.
 """
 from __future__ import annotations
@@ -28,7 +28,6 @@
 from cmapi.core.observability import log
 
 SAMPLE_SECONDS = 30
-STALE_SECONDS = 3 * SAMPLE_SECONDS      # three missed samples: the process is gone or stuck
 PRUNE_AFTER = timedelta(hours=1)
 # The components of docs/01 ("component (api, worker, capacity)"). cmapi-capacity is not a process of this build: the
 # capacity jobs (capacity_snapshot, usage_sweep) run in the worker, docs/01's embedded mode.
@@ -42,14 +41,18 @@
     return socket.gethostname()
 
 
-def record(session: Any, component: str, pod: str, figures: Mapping[str, Any], at: datetime) -> None:
+def record(session: Any, component: str, pod: str, figures: Mapping[str, Any], at: datetime,
+           every: float = SAMPLE_SECONDS) -> None:
     """Writes this process's sample and keeps the one before it, in one statement; deletes rows that stopped long ago."""
-    stmt = insert(ComponentSampleRow).values(component=component, pod=pod, sampled_at=at, figures=dict(figures))
+    stmt = insert(ComponentSampleRow).values(component=component, pod=pod, sampled_at=at, figures=dict(figures),
+                                            stale_at=at + timedelta(seconds=3 * every))
     session.execute(stmt.on_conflict_do_update(
         index_elements=[ComponentSampleRow.component, ComponentSampleRow.pod],
         set_={"previous_at": ComponentSampleRow.sampled_at, "previous": ComponentSampleRow.figures,
-              "sampled_at": stmt.excluded.sampled_at, "figures": stmt.excluded.figures}))
-    session.execute(delete(ComponentSampleRow).where(ComponentSampleRow.sampled_at < at - PRUNE_AFTER))
+              "stale_at": stmt.excluded.stale_at, "sampled_at": stmt.excluded.sampled_at, "figures": stmt.excluded.figures},
+        where=stmt.excluded.sampled_at > ComponentSampleRow.sampled_at))
+    session.execute(delete(ComponentSampleRow).where(ComponentSampleRow.sampled_at < at - PRUNE_AFTER,
+                                                     ComponentSampleRow.stale_at < at))
 
 
 def _delta(now: Mapping[str, Any], before: Mapping[str, Any] | None, key: str) -> float | None:
@@ -66,7 +69,10 @@
     before it. Each rate is None when there is no earlier sample, the seconds between are 0, or a counter was reset."""
     seconds = (at - previous_at).total_seconds() if previous is not None and previous_at is not None else None
     cores = throttled = None
-    if seconds and seconds > 0:
+    counters = ("cpuUsageSeconds", "cpuPeriods", "cpuThrottledPeriods", "cpuThrottledSeconds")
+    reset = previous is not None and any(figures.get(k) is not None and previous.get(k) is not None
+                                         and figures[k] < previous[k] for k in counters)
+    if seconds and seconds > 0 and not reset:
         used = _delta(figures, previous, "cpuUsageSeconds")
         cores = used / seconds if used is not None else None
         periods = _delta(figures, previous, "cpuPeriods")
@@ -85,21 +91,24 @@
 
 def components(session: Any, now: datetime, own: tuple[str, str, Mapping[str, Any]] | None = None
                ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
-    """Every process that sampled itself within STALE_SECONDS, by component then pod, and each component of COMPONENTS that
+    """Every process that sampled itself within three of its sampling intervals, by component then pod, and each component of COMPONENTS that
     none reports, with why. `own` is (component, pod, figures read now) of the process that answers: it is shown with those
     figures, and no rate, only while it has no sample of its own stored (its sampler has not written yet, or is off)."""
     rows = list(session.scalars(select(ComponentSampleRow)
-                                .where(ComponentSampleRow.sampled_at >= now - timedelta(seconds=STALE_SECONDS))))
+                                .where(ComponentSampleRow.stale_at >= now)))
     out = [view(r.component, r.pod, r.figures, r.sampled_at, r.previous, r.previous_at) for r in rows]
     if own is not None and not any((v["component"], v["pod"]) == own[:2] for v in out):
         out.append(view(own[0], own[1], own[2], now, None, None))
     out.sort(key=lambda v: (COMPONENTS.index(v["component"]) if v["component"] in COMPONENTS else len(COMPONENTS),
                             v["component"], v["pod"]))
-    seen = {v["component"] for v in out}
-    absent = [{"component": c, "reason": NOT_DEPLOYED.get(c) or f"no {c} process has sampled itself in the last "
-                                                                f"{STALE_SECONDS} seconds"}
-              for c in COMPONENTS if c not in seen]
-    return out, absent
+    return out, absent_components(out)
+
+
+def absent_components(present: list[dict[str, Any]], *, database_unavailable: bool = False) -> list[dict[str, str]]:
+    seen = {r["component"] for r in present}
+    return [{"component": c, "reason": NOT_DEPLOYED.get(c) or
+             ("the database did not answer" if database_unavailable else f"no fresh {c} sample within three sampling intervals")}
+            for c in COMPONENTS if c not in seen]
 
 
 def highest(values: Iterable[float | None]) -> float | None:
@@ -120,7 +129,7 @@
     def sample(self) -> None:
         try:
             with self.db.session() as s:
-                record(s, self.component, self.pod, self.read(), datetime.now(timezone.utc))
+                record(s, self.component, self.pod, self.read(), datetime.now(timezone.utc), self.every)
         except Exception as exc:                                      # noqa: BLE001 - a measurement must not end the process
             log.warning("component_sample_failed", component=self.component, error=str(exc)[:200])
 
--- a/cmapi/src/cmapi/core/db/__init__.py
+++ b/cmapi/src/cmapi/core/db/__init__.py
@@ -84,7 +84,7 @@
             return str(exc)
 
 
-REQUIRED_REVISION = "0015"    # the Git webhook records its deliveries in 0015's webhook_deliveries (#783); 0014: decisions (#780)
+REQUIRED_REVISION = "0016"    # the KPI dashboard and export require both reporting tables
 
 
 FUTURE_REVISION = re.compile(r"([0-9]{4})(?:_[a-z0-9_]+)?")   # the repository's convention: four digits, counting up
--- a/cmapi/src/cmapi/core/db/migrations/versions/0016_component_samples_and_kpi_exports.py
+++ b/cmapi/src/cmapi/core/db/migrations/versions/0016_component_samples_and_kpi_exports.py
@@ -34,12 +34,14 @@
         "component_samples",
         sa.Column("component", sa.String(20), primary_key=True),
         sa.Column("pod", sa.String(253), primary_key=True),
+        sa.Column("stale_at", sa.DateTime(timezone=True), nullable=False),
         sa.Column("sampled_at", sa.DateTime(timezone=True), nullable=False),
         sa.Column("figures", JSONB, nullable=False),
         sa.Column("previous_at", sa.DateTime(timezone=True)),
         sa.Column("previous", JSONB),
         sa.CheckConstraint("(previous_at IS NULL) = (previous IS NULL)", name="ck_sample_previous"),
     )
+    op.create_index("ix_component_samples_stale_at", "component_samples", ["stale_at"])
     op.create_table(
         "kpi_exports",
         sa.Column("month", sa.Date, primary_key=True),
--- a/cmapi/src/cmapi/core/db/models.py
+++ b/cmapi/src/cmapi/core/db/models.py
@@ -422,6 +422,7 @@
     __table_args__ = (CheckConstraint("(previous_at IS NULL) = (previous IS NULL)", name="ck_sample_previous"),)
     component: Mapped[str] = mapped_column(String(20), primary_key=True)
     pod: Mapped[str] = mapped_column(String(253), primary_key=True)
+    stale_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
     sampled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
     figures: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)       # core/kpi.py cgroup_figures()
     previous_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
--- a/cmapi/src/cmapi/core/db/repo.py
+++ b/cmapi/src/cmapi/core/db/repo.py
@@ -108,12 +108,9 @@
                                                              ApprovalRow.decision == "approve")
                                    .order_by(ApprovalRow.id)))
 
-    def list(self, *, status: str | None = None, cluster_id: str | None = None, namespace: str | None = None,
-             requested_by: str | None = None, envs: Iterable[str] | None = None, open_: bool | None = None,
-             request_ids: Iterable[str] | None = None, limit: int = 5000) -> list[ChangeRequestRow]:
-        q = select(ChangeRequestRow)
-        if request_ids is not None:
-            q = q.where(ChangeRequestRow.request_id.in_(list(request_ids)))
+    def _list_query(self, *, status: str | None = None, cluster_id: str | None = None, namespace: str | None = None,
+                    requested_by: str | None = None, envs: Iterable[str] | None = None, open_: bool | None = None):
+        q = select(ChangeRequestRow).options(defer(ChangeRequestRow.plan))
         if open_ is not None:           # open: a state that still holds the namespace's lock (OPEN_STATES); closed: every other state
             q = q.where(ChangeRequestRow.status.in_(OPEN_STATES) if open_ else ChangeRequestRow.status.not_in(OPEN_STATES))
         if status:
@@ -126,17 +123,25 @@
             q = q.where(ChangeRequestRow.requester_username == requested_by)
         if envs is not None:
             q = q.where(ChangeRequestRow.env.in_(list(envs)))
-        # the plan holds every rendered file: load it only for the rows a page actually shows
-        return list(self.s.scalars(q.options(defer(ChangeRequestRow.plan)).order_by(ChangeRequestRow.created_at.desc()).limit(limit)))
-
-    def decisions_since(self, since: datetime) -> dict[str, datetime]:
-        """Each request whose approval decision was made at or after `since`, with its time: people's approval (the `approved`
-        event, written once when :approve meets the count), a policy's at the submit (`plan_auto_approved`), or a rejection.
-        A :retry that moves a failed request to approved again writes `retry`, not a decision (#304)."""
-        q = (select(RequestEventRow.request_id, func.min(RequestEventRow.at))
-             .where(RequestEventRow.event.in_(DECISION_EVENTS), RequestEventRow.at >= since)
-             .group_by(RequestEventRow.request_id))
-        return dict(self.s.execute(q).all())
+        return q
+
+    def list(self, *, limit: int = 5000, **filters: Any) -> list[ChangeRequestRow]:
+        query = self._list_query(**filters).order_by(ChangeRequestRow.created_at.desc())
+        return list(self.s.scalars(query.limit(limit)))
+
+    def decisions_since(self, since: datetime, until: datetime, *, search: str = "", limit: int = 5000,
+                        **filters: Any) -> list[tuple[ChangeRequestRow, datetime]]:
+        """Apply visibility, search and decision order before the request list's size cap."""
+        decision_at = func.max(RequestEventRow.at)
+        query = (self._list_query(**filters).add_columns(decision_at)
+                 .join(RequestEventRow, RequestEventRow.request_id == ChangeRequestRow.request_id)
+                 .where(RequestEventRow.event.in_(DECISION_EVENTS), RequestEventRow.at >= since, RequestEventRow.at <= until))
+        if search:
+            query = query.where(or_(*(column.icontains(search, autoescape=True) for column in
+                                      (ChangeRequestRow.request_id, ChangeRequestRow.namespace, ChangeRequestRow.cluster_id))))
+        query = (query.group_by(ChangeRequestRow.request_id)
+                 .order_by(decision_at.desc(), ChangeRequestRow.request_id).limit(limit))
+        return [(row, at) for row, at in self.s.execute(query)]
 
     def open_for(self, cluster_id: str, namespace: str) -> ChangeRequestRow | None:
         return self.s.scalars(select(ChangeRequestRow).where(ChangeRequestRow.cluster_id == cluster_id,
--- a/cmapi/src/cmapi/core/kpi.py
+++ b/cmapi/src/cmapi/core/kpi.py
@@ -17,7 +17,7 @@
 from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily
 from sqlalchemy import text
 
-from cmapi.core.component_samples import components, highest, pod_name, view
+from cmapi.core.component_samples import absent_components, components, highest, pod_name, view
 from cmapi.core.kpi_catalog import CATALOG, WINDOW_DAYS, row as kpi_row
 from cmapi.core.naming import reserved
 from cmapi.core.observability import log
@@ -56,8 +56,10 @@
             out["cpuUsageSeconds"] = int(kv["usage_usec"]) / 1e6
         if "nr_periods" in kv:
             out["cpuPeriods"] = int(kv["nr_periods"])
-            out["cpuThrottledPeriods"] = int(kv.get("nr_throttled", 0))
-            out["cpuThrottledSeconds"] = int(kv.get("throttled_usec", 0)) / 1e6
+        if "nr_throttled" in kv:
+            out["cpuThrottledPeriods"] = int(kv["nr_throttled"])
+        if "throttled_usec" in kv:
+            out["cpuThrottledSeconds"] = int(kv["throttled_usec"]) / 1e6
     return out
 
 
@@ -83,10 +85,10 @@
             g = GaugeMetricFamily("cmapi_process_cpu_limit_cores", "cgroup cpu.max", labels=labels)
             g.add_metric([f["component"]], f["cpuLimitCores"])
             yield g
-        if f["cpuPeriods"] is not None:
-            for name, key in (("cmapi_process_cpu_periods", "cpuPeriods"),
-                              ("cmapi_process_cpu_throttled_periods", "cpuThrottledPeriods"),
-                              ("cmapi_process_cpu_throttled_seconds", "cpuThrottledSeconds")):
+        for name, key in (("cmapi_process_cpu_periods", "cpuPeriods"),
+                          ("cmapi_process_cpu_throttled_periods", "cpuThrottledPeriods"),
+                          ("cmapi_process_cpu_throttled_seconds", "cpuThrottledSeconds")):
+            if f[key] is not None:
                 c = CounterMetricFamily(name, "cgroup cpu.stat", labels=labels)
                 c.add_metric([f["component"]], f[key])
                 yield c
@@ -229,7 +231,7 @@
 
     def ratio(numerator: str, denominator: str) -> tuple[float | None, int]:
         bottom = count(denominator)
-        return ((count(f"({denominator}) AND ({numerator})") / bottom) if bottom else None), bottom
+        return ((count(numerator) / bottom) if bottom else None), bottom
 
     def percentile(p: float, expression: str, where: str) -> tuple[float | None, int]:
         n = count(where)
@@ -247,22 +249,22 @@
     values = {
         "lead-time-auto-p90": (*percentile(0.9, OPEN_TO_SYNCED, f"{synced} AND {AUTO}"),
                                "database: submit to synced, requests that a policy approved, synced in the window"),
-        "lead-time-approved-p90": (*percentile(0.9, OPEN_TO_SYNCED, f"{synced} AND NOT coalesce({AUTO}, false)"),
+        "lead-time-approved-p90": (*percentile(0.9, OPEN_TO_SYNCED, f"{synced} AND requirement->>'auto' IS NULL"),
                                    "database: submit to synced, requests that people approved, synced in the window"),
         "approval-turnaround-p50": (*percentile(0.5, SUBMIT_TO_DECIDED, decided_by_people),
                                     "database: submit to people's approval, approved in the window"),
         "approval-turnaround-p90": (*percentile(0.9, SUBMIT_TO_DECIDED, decided_by_people),
                                     "database: submit to people's approval, approved in the window"),
-        "auto-approval-rate": (*ratio(AUTO, f"(({AUTO}) OR requirement->>'autoFallback' IS NOT NULL) AND {within('created_at')}"),
+        "auto-approval-rate": (*ratio(f"({AUTO}) AND {within('created_at')}", f"(({AUTO}) OR requirement->>'autoFallback' IS NOT NULL) AND {within('created_at')}"),
                                "database: requests that a policy approved over requests that matched a policy, submitted "
                                "in the window"),
-        "self-service-rate": (*ratio(without_platform, f"{synced} AND {slot_known}"),
+        "self-service-rate": (*ratio(f"{synced} AND {slot_known} AND {without_platform}", f"{synced} AND {slot_known}"),
                               f"database: synced requests with no approval that counted for {platform_group}, over synced "
                               "requests, synced in the window"),
-        "change-failure-rate": (*ratio("status IN ('failed', 'sync_failed', 'reverted')",
+        "change-failure-rate": (*ratio(f"status IN ('failed', 'sync_failed', 'reverted') AND {within('coalesce(merged_at, finished_at)')}",
                                        f"merged_at IS NOT NULL AND {within('merged_at')}"),
-                                "database: failed, sync_failed or reverted requests over merged requests, merged in the "
-                                "window"),
+                                "database: failed, sync_failed or reverted requests over merges in the window, counting "
+                                "pre-merge failures when they finished"),
     }
     return [kpi_row(kpi_id, value, source, samples=n) for kpi_id, (value, n, source) in values.items()]
 
@@ -282,6 +284,7 @@
     absent: list[dict[str, str]] = []
     try:
         with ctx.db.session() as s:
+            s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
             for r in database_kpis(s, ctx.cfg.approvals.defaults["group"], since, now):
                 rows[r["id"]] = r
             comps, absent = components(s, now, own=(COMPONENT, pod_name(), cgroup_figures()))
@@ -302,7 +305,8 @@
         log.warning("kpi_database_unavailable", error=str(exc)[:200])
         rows.clear()
         unread = "the database did not answer"
-        comps, absent = [_own_now()], []
+        comps = [_own_now()]
+        absent = absent_components(comps, database_unavailable=True)
     coverage, counted = managed_coverage(ctx.registry, ctx.pipeline.reserved)
     rows["managed-coverage"] = kpi_row(
         "managed-coverage", coverage, "watch caches: managed namespaces over managed and unmanaged ones (cmapi_namespaces)",
--- a/cmapi/src/cmapi/core/kpi_export.py
+++ b/cmapi/src/cmapi/core/kpi_export.py
@@ -14,6 +14,7 @@
 from __future__ import annotations
 
 from datetime import date, datetime, time, timedelta, timezone
+from statistics import median
 from typing import Any, Iterable
 
 from sqlalchemy import func, or_, select
@@ -43,7 +44,8 @@
 def scopes(session: Any, since: datetime, until: datetime) -> tuple[list[str], list[str]]:
     """The clusters and teams that a request of the month names: submitted before its end and not finished before its start."""
     alive = (ChangeRequestRow.created_at < until) & or_(ChangeRequestRow.finished_at.is_(None),
-                                                        ChangeRequestRow.finished_at >= since)
+                                                        ChangeRequestRow.finished_at >= since,
+                                                        (ChangeRequestRow.merged_at >= since) & (ChangeRequestRow.merged_at < until))
     clusters = sorted(session.scalars(select(ChangeRequestRow.cluster_id).where(alive).distinct()))
     teams = sorted(t for t in session.scalars(select(ChangeRequestRow.team).where(alive, ChangeRequestRow.team.is_not(None))
                                               .distinct()) if t)
@@ -73,10 +75,14 @@
     unit = BY_ID["quota-efficiency"].unit
     out.append({"month": month, "kpi_id": "quota-efficiency", "scope": "instance", "scope_value": "",
                 "value": efficiency.median, "unit": unit, "samples": len(efficiency.measured)})
-    for cid in sorted({r["clusterId"] for r in efficiency.rows}):
-        per = quota_efficiency(session, environment_of, served, cluster_id=cid, **within)
+    by_cluster: dict[str, list[float]] = {}
+    for row in efficiency.rows:
+        values = by_cluster.setdefault(row["clusterId"], [])
+        if row["efficiency"] is not None:
+            values.append(row["efficiency"])
+    for cid, values in sorted(by_cluster.items()):
         out.append({"month": month, "kpi_id": "quota-efficiency", "scope": "cluster", "scope_value": cid,
-                    "value": per.median, "unit": unit, "samples": len(per.measured)})
+                    "value": median(values) if values else None, "unit": unit, "samples": len(values)})
     return out
 
 
@@ -86,8 +92,8 @@
 
 def store(session: Any, rows: list[dict[str, Any]]) -> int:
     """Inserts the rows; a row that an earlier run wrote stays as it is. Returns how many were written."""
-    if not rows:
-        return 0
-    result = session.execute(insert(KpiExportRow).values(rows).on_conflict_do_nothing(
-        index_elements=[KpiExportRow.month, KpiExportRow.kpi_id, KpiExportRow.scope, KpiExportRow.scope_value]))
-    return result.rowcount or 0
+    written = 0
+    for start in range(0, len(rows), 1000):
+        result = session.execute(insert(KpiExportRow).values(rows[start:start + 1000]).on_conflict_do_nothing())
+        written += result.rowcount
+    return written
--- a/cmapi/src/cmapi/core/reports.py
+++ b/cmapi/src/cmapi/core/reports.py
@@ -60,7 +60,7 @@
     for rid, cid, ns, env, team, tier, by, requirement, created, finished in session.execute(q):
         auto = (requirement or {}).get("auto")
         out.append({"requestId": rid, "clusterId": cid, "namespace": ns, "environment": env, "team": team, "tier": tier,
-                    "requestedBy": by, "approval": auto if isinstance(auto, str) and auto.startswith("auto:") else "people",
+                    "requestedBy": by, "approval": auto or "people",
                     "submittedAt": created, "createdAt": finished,
                     "leadTimeSeconds": (finished - created).total_seconds()})
     return out
@@ -128,16 +128,15 @@
     CPU and memory: the resource it uses most of its quota for, as the quota list's severity takes a namespace's highest use
     (core/listquery.py `severity`). A namespace with no quota or no usage figure is listed and not measured, never 0.
 
-    `environment_of` maps a cluster to its environment now (the registry); a cluster the registry no longer has keeps the
-    environment its sweep recorded."""
+    Use the environment of the stored sweep. For a registered cluster also require access to its current environment."""
     wanted = set(envs)
     out: list[dict[str, Any]] = []
     measured: list[float] = []
     for (cid, ns), (day, evidence) in sorted(latest_sweep_figures(session, until, since).items()):
         if cluster_id and cid != cluster_id:
             continue
-        env = environment_of.get(cid) or next((e.get("environment") for e in evidence.values()), None)
-        if env not in wanted:
+        env = next((e["environment"] for e in evidence.values() if e.get("environment")), None)
+        if env not in wanted or environment_of.get(cid, env) not in wanted:
             continue
         per = {r: _ratio(evidence.get(r) or {}) for r in RESOURCES}
         ratios = [per[r]["ratio"] for r in RESOURCES if per[r]["ratio"] is not None]
--- a/cmapi/src/cmapi/jobs/kpi_export.py
+++ b/cmapi/src/cmapi/jobs/kpi_export.py
@@ -5,6 +5,7 @@
 
 from datetime import datetime, timezone
 
+from sqlalchemy import text
 from sqlalchemy.orm import Session
 
 from cmapi.core.context import AppContext
@@ -19,8 +20,10 @@
 def kpi_export(ctx: AppContext, s: Session, job: JobRow) -> None:
     month = last_complete_month(datetime.now(timezone.utc))
     if not exported(s, month):
-        rows = compute(s, month, ctx.cfg.approvals.defaults["group"],
-                       {cid: st.environment for cid, st in ctx.registry.clusters.items()}, ctx.cfg.allowed_environments)
+        with ctx.db.session() as snapshot:
+            snapshot.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
+            rows = compute(snapshot, month, ctx.cfg.approvals.defaults["group"],
+                           {cid: st.environment for cid, st in ctx.registry.clusters.items()}, ctx.cfg.allowed_environments)
         log.info("kpi_export", month=month.isoformat(), rows=store(s, rows))
     jobs = JobRepo(s)
     jobs.done(job)
--- a/cmapi/src/cmapi/plugins/reports/router.py
+++ b/cmapi/src/cmapi/plugins/reports/router.py
@@ -61,7 +61,7 @@
     team: str | None = Field(description="The team the request named", examples=["payments"])
     tier: str | None = Field(description="The tier it was created with", examples=["small"])
     requested_by: str = Field(description="The username that asked", examples=["ola"])
-    approval: str = Field(description="`auto:<policy>` when a policy approved it, else `people`", examples=["auto:baseline-dev"])
+    approval: str = Field(description="`auto:<policy>` when a policy approved it, `none-required` when no approval was required, else `people`", examples=["auto:baseline-dev"])
     submitted_at: datetime = Field(description="When the request was submitted", examples=["2026-11-05T10:00:00Z"])
     created_at: datetime = Field(description="When the request reached `synced`: the namespace exists from then",
                                  examples=["2026-11-05T10:04:12Z"])
@@ -77,7 +77,7 @@
     by_environment: dict[str, int] = Field(description="The same, per environment", examples=[{"dev": 9, "rnd": 3}])
     by_team: dict[str, int] = Field(description="The same, per team; `\"\"` for a request with no team",
                                     examples=[{"payments": 7, "ledger": 5}])
-    by_approval: dict[str, int] = Field(description="The same, per approval: each policy, and `people`",
+    by_approval: dict[str, int] = Field(description="The same, per approval: each policy, `none-required`, and `people`",
                                         examples=[{"auto:baseline-dev": 9, "people": 3}])
     items: list[CreatedNamespace] = Field(description="One page of the namespaces, newest first")
     page: PageInfo = Field(description="Paging")
@@ -103,7 +103,7 @@
     since = until - timedelta(days=days)
     with c.db.session() as s:
         rows = created_namespaces(s, since, until, _envs(c, who), cluster_id)
-    paging = [{**r, "name": r["namespace"], "_at": r["createdAt"].timestamp()} for r in rows]
+    paging = [{**r, "name": r["requestId"], "_at": r["createdAt"].timestamp()} for r in rows]
     page = Lister(c.lister.secret, NEWEST).page(paging, ListQuery(sort="newest", limit=limit, cursor=cursor, context={
         "createdSince": created_since, "clusterId": cluster_id or ""}))
     for item in page["items"]:
@@ -228,9 +228,10 @@
     design's D1, with adoption.yaml's exclusions and the folders of Git), read from the cluster's watch cache rather than a
     list call per cluster. A cluster whose namespaces are not listed is reported with `measured` false and why, never as a
     cluster with no namespace."""
-    if cluster_id is not None:
-        c.registry.get(cluster_id)                           # 404 cluster-not-found
-    rows = unmanaged_namespaces(c, _envs(c, who))
+    envs = _envs(c, who)
+    if cluster_id is not None and c.registry.get(cluster_id).environment not in envs:
+        raise Problem(404, "cluster-not-found", f"Unknown cluster {cluster_id}")
+    rows = unmanaged_namespaces(c, envs)
     return {"clusters": [r for r in rows if cluster_id is None or r["clusterId"] == cluster_id]}
 
 
@@ -274,7 +275,7 @@
     wanted: date | None = None
     if month is not None:
         m = MONTH.fullmatch(month)
-        if m is None:
+        if m is None or int(m[1]) == 0:
             raise Problem.unprocessable("validation-failed", f"month is YYYY-MM, not {month!r}")
         wanted = date(int(m[1]), int(m[2]), 1)
     with c.db.session() as s:
--- a/cmapi/src/cmapi/routers/admin.py
+++ b/cmapi/src/cmapi/routers/admin.py
@@ -127,7 +127,7 @@
 
 class KpiAbsentComponent(Api):
     component: str = Field(description="`api`, `worker` or `capacity`", examples=["capacity"])
-    reason: str = Field(description="Why no process of it reports", examples=["no worker process has sampled itself in the last 90 seconds"])
+    reason: str = Field(description="Why no process of it reports", examples=["no fresh worker sample within three sampling intervals"])
 
 
 class KpiDatabase(Api):
@@ -151,8 +151,8 @@
     window: KpiWindow = Field(description="The window of each KPI whose `window` is `30d`")
     thresholds: dict[str, float] = Field(description="The limit of each watch rule, as a percent or as hours",
                                          examples=[{"memoryPercent": 80, "cpuPercent": 80}])
-    components: list[KpiComponent] = Field(description="Each process of the instance that sampled itself in the last 90 "
-                                                       "seconds, by component then pod, with its cgroup figures and rates")
+    components: list[KpiComponent] = Field(description="Each process of the instance that sampled itself within three sampling intervals, "
+                                                       "by component then pod, with its cgroup figures and rates")
     absent_components: list[KpiAbsentComponent] = Field(description="Each component with no process in `components`, and why")
     database: KpiDatabase = Field(description="Pool, connections and size. A null value means not measured")
     kpis: list[KpiRow] = Field(description="One row for each KPI of docs/17-kpis.md, in its order: measured, or null with "
@@ -276,9 +276,9 @@
                      "row for each KPI of docs/17 with its result against the target; a figure not measured is null.",
              permission="reports:read", response_model=KpiView)
 def kpi(who: Identity = Depends(require("reports:read")), c: AppContext = Depends(ctx)) -> dict:
-    """The KPIs tab's data (#147, #311). `components`: each api and worker process that sampled its own cgroup in the last 90
-    seconds, with its memory and CPU against its limits, and its CPU rate and throttled share between its last two samples, 30
-    seconds apart; `absentComponents` names a component that none reports, and why. `database`: the pool, connections and
+    """The KPIs tab's data (#147, #311). `components`: each api and worker process that sampled its own cgroup within three sampling
+    intervals, with its memory and CPU against its limits, and its CPU rate and throttled share between its last two samples
+    (30 seconds apart by default); `absentComponents` names a component that none reports, and why. `database`: the pool, connections and
     size. `kpis`: one row for each KPI of docs/17-kpis.md, with its value over its `window` (the delivery KPIs over the 30
     days of `window`), the number of records behind it, and the value against the target (`result`). A KPI that cmapi does
     not compute, or that has nothing to measure, has a null value and `unavailableReason`, never 0."""
--- a/cmapi/src/cmapi/routers/requests.py
+++ b/cmapi/src/cmapi/routers/requests.py
@@ -77,12 +77,11 @@
         if approver == "me":
             raise Problem.unprocessable("validation-failed", "approver=me lists pending requests and decidedSince decided ones: "
                                                              "send one of them")
-        since = datetime.now(timezone.utc) - timedelta(days=window_days(decided_since, "decidedSince"))
+        until = datetime.now(timezone.utc)
+        since = until - timedelta(days=window_days(decided_since, "decidedSince"))
     with c.db.session() as s:
         repo = RequestRepo(s)
         envs, wanted, ledgers = _visible_envs(c, who), status, None
-        if decided_since is not None:
-            decided = repo.decisions_since(since)
         if approver == "me":
             # :approve's checks of the caller alone (decider_refusal) decide whole environments before anything is read, and
             # the query keeps only the pending requests there, so the 5000-row window holds candidates only (#851).
@@ -92,9 +91,15 @@
             if status and status != S.PENDING_APPROVAL.value:
                 envs = set()                # only a pending request can be approved, so another status lists none
             wanted = S.PENDING_APPROVAL.value
-        rows = repo.list(status=wanted, cluster_id=cluster_id, requested_by=requested_by, envs=envs,
-                         open_=None if state is None else state == "open", request_ids=None if decided is None else decided)
-        if q:
+        filters = dict(status=wanted, cluster_id=cluster_id, requested_by=requested_by, envs=envs,
+                       open_=None if state is None else state == "open")
+        if decided_since is not None:
+            matches = repo.decisions_since(since, until, search=q, **filters)
+            rows = [row for row, _ in matches]
+            decided = {row.request_id: at for row, at in matches}
+        else:
+            rows = repo.list(**filters)
+        if q and decided is None:
             t = q.lower()
             rows = [r for r in rows if t in r.request_id.lower() or t in r.namespace.lower() or t in r.cluster_id.lower()]
         if approver == "me":
--- a/cmapi/tests/service/test_component_samples_147.py
+++ b/cmapi/tests/service/test_component_samples_147.py
@@ -33,8 +33,7 @@
 
 
 def test_a_reset_counter_gives_no_rate_and_a_stopped_process_is_not_shown(world):
-    """A container restart starts a new cgroup, so usage goes down: no rate from that pair, as Prometheus's rate() adjusts for a
-    reset. A process with no sample in 90 seconds is gone: it is not shown, and its component is absent."""
+    """A container restart starts a new cgroup, so usage goes down: no rate from that pair, under cmapi's reset policy. A process with no sample in 90 seconds is gone: it is not shown, and its component is absent."""
     client, ctx, git, kube, validator, keys = world
     with ctx.db.session() as s:
         record(s, "worker", "cmapi-worker-1", figures(500.0, 9000, 90), T0)
@@ -85,3 +84,32 @@
         def session(self):
             raise RuntimeError("database away")
     Sampler(Broken(), "api", lambda: figures(1.0, 1, 0), pod="x").sample()       # logged, not raised
+
+
+def test_late_or_duplicate_samples_cannot_rewind_the_pair(world):
+    _, ctx, *_ = world
+    with ctx.db.session() as s:
+        for seconds, usage in ((0, 8), (30, 14), (10, 9), (30, 99)):
+            record(s, "worker", "a", figures(usage, 100, 1), T0 + timedelta(seconds=seconds))
+        [worker], _ = components(s, T0 + timedelta(seconds=31))
+    assert worker["intervalSeconds"] == 30 and worker["cpuCores"] == pytest.approx(0.2)
+
+
+def test_read_and_prune_follow_the_writers_configured_interval(world):
+    _, ctx, *_ = world
+    with ctx.db.session() as s:
+        record(s, "worker", "slow", figures(1, 100, 1), T0, every=7200)
+        now = T0 + timedelta(hours=1, seconds=1)
+        record(s, "api", "fast", figures(2, 100, 1), now)
+        present, _ = components(s, now)
+        assert {r["pod"] for r in present} == {"fast", "slow"}
+        assert components(s, T0 + timedelta(hours=6, seconds=1))[0] == []
+
+
+def test_a_reset_invalidates_all_cpu_deltas_from_that_cgroup(world):
+    _, ctx, *_ = world
+    with ctx.db.session() as s:
+        record(s, "worker", "a", figures(100, 1000, 5), T0)
+        record(s, "worker", "a", figures(1, 1100, 8), T0 + timedelta(seconds=30))
+        [worker], _ = components(s, T0 + timedelta(seconds=31))
+    assert worker["cpuCores"] is None and worker["cpuThrottledRatio"] is None
--- a/cmapi/tests/service/test_kpis.py
+++ b/cmapi/tests/service/test_kpis.py
@@ -169,4 +169,69 @@
         s.execute(text("UPDATE change_requests SET approved_at = created_at + interval '25 hours' WHERE request_id = :r"),
                   {"r": human["requestId"]})
     k = kpis(client, keys)
-    assert k["approval-turnaround-p50"]["value"] == pytest.approx(3600, abs=1), "the retry's time is not approval turnaround"
+    for key in ("approval-turnaround-p50", "approval-turnaround-p90"):
+        assert k[key]["value"] == pytest.approx(3600, abs=1), "the retry's time is not approval turnaround"
+
+
+def test_missing_throttling_fields_are_unavailable(tmp_path, monkeypatch):
+    monkeypatch.setattr(kpi_mod, "CGROUP", tmp_path)
+    (tmp_path / "cpu.stat").write_text("usage_usec 1000\nnr_periods 10\n")
+    figures = kpi_mod.cgroup_figures()
+    assert figures["cpuThrottledPeriods"] is None and figures["cpuThrottledSeconds"] is None
+    assert not any("throttled" in metric.name for metric in kpi_mod.CgroupCollector().collect())
+
+
+def test_no_approval_required_is_neither_people_nor_an_approval_policy(world):
+    client, ctx, _, _, _, keys = world
+    req = create(client, keys, "payments-dev")
+    run_jobs(ctx)
+    with ctx.db.session() as s:
+        s.execute(text("""UPDATE change_requests SET requirement=jsonb_set(requirement, '{auto}', '"none-required"')
+                          WHERE request_id=:r"""), {"r": req["requestId"]})
+    rows = kpis(client, keys)
+    for name in ("lead-time-auto-p90", "lead-time-approved-p90"):
+        assert rows[name]["samples"] == 0 and rows[name]["value"] is None
+    report = client.get("/api/v1/reports/namespaces", headers=auth(keys, "opal", **OPAL)).json()
+    assert report["byApproval"] == {"none-required": 1}
+
+
+def test_database_outage_accounts_for_all_components(world, monkeypatch):
+    _, ctx, *_ = world
+    def offline():
+        raise RuntimeError("offline")
+    monkeypatch.setattr(ctx.db, "session", offline)
+    body = kpi_mod.kpi_report(ctx)
+    assert {item["component"] for item in body["absentComponents"]} == {"worker", "capacity"}
+    assert all(item["reason"] for item in body["absentComponents"])
+
+
+def test_failure_before_merge_counts_against_the_windows_merges(world):
+    client, ctx, _, _, _, keys = world
+    create(client, keys, "payments-dev")
+    run_jobs(ctx)
+    failed = create(client, keys, "orders-dev")
+    with ctx.db.session() as s:
+        s.execute(text("""UPDATE change_requests SET status='failed', finished_at=now()
+                          WHERE request_id=:rid"""), {"rid": failed["requestId"]})
+    k = kpis(client, keys)["change-failure-rate"]
+    assert (k["samples"], k["value"]) == (1, 1.0)
+
+
+def test_approval_window_uses_decision_time_including_only_the_lower_boundary(world):
+    from datetime import datetime, timedelta, timezone
+    client, ctx, _, _, _, keys = world
+    until = datetime(2026, 12, 1, tzinfo=timezone.utc)
+    since = until - timedelta(days=30)
+    req = create(client, keys, "ledger-dev", tier="large")
+    assert client.post(f"/api/v1/requests/{req['requestId']}:approve", json={},
+                       headers=auth(keys, "amy", **AMY)).status_code == 200
+    with ctx.db.session() as s:
+        for at, expected in ((since, 1), (until, 0), (since - timedelta(seconds=1), 0)):
+            s.execute(text("UPDATE change_requests SET created_at=:submitted WHERE request_id=:rid"),
+                      {"submitted": at - timedelta(hours=1), "rid": req["requestId"]})
+            s.execute(text("UPDATE request_events SET at=:at WHERE request_id=:rid AND event='approved'"),
+                      {"at": at, "rid": req["requestId"]})
+            rows = kpi_mod.database_kpis(s, ctx.cfg.approvals.defaults["group"], since, until)
+            for row in rows:
+                if row["id"].startswith("approval-turnaround"):
+                    assert row["samples"] == expected and row["value"] == (3600 if expected else None)
--- a/cmapi/tests/service/test_recently_decided_304.py
+++ b/cmapi/tests/service/test_recently_decided_304.py
@@ -63,3 +63,23 @@
     for query in ("decidedSince=7", "decidedSince=0d", "decidedSince=7d&approver=me"):
         r = client.get(f"/api/v1/requests?{query}", headers=auth(keys, "opal", **OPAL))
         assert r.status_code == 422 and r.json()["code"] == "validation-failed", query
+
+
+def test_decision_window_and_order_are_applied_before_the_repository_cap(world):
+    from datetime import datetime, timezone, timedelta
+    from cmapi.core.db.repo import RequestRepo
+    client, ctx, _, _, _, keys = world
+    earlier = create(client, keys, "payments-dev")
+    later = create(client, keys, "orders-dev")
+    now = datetime.now(timezone.utc)
+    with ctx.db.session() as s:
+        s.execute(text("UPDATE request_events SET at = :at WHERE request_id = :rid"),
+                  {"at": now + timedelta(days=1), "rid": later["requestId"]})
+    assert decided(client, keys) == [earlier["requestId"]]
+    with ctx.db.session() as s:
+        s.execute(text("UPDATE request_events SET at = :at WHERE request_id = :rid"),
+                  {"at": now - timedelta(hours=1), "rid": later["requestId"]})
+        repo = RequestRepo(s)
+        since = now - timedelta(days=7)
+        assert not repo.decisions_since(since, now, envs=["rnd"], limit=1)
+        assert [r.request_id for r, _ in repo.decisions_since(since, now, envs=["dev"], limit=1)] == [earlier["requestId"]]
--- a/cmapi/tests/service/test_reports_27.py
+++ b/cmapi/tests/service/test_reports_27.py
@@ -92,7 +92,7 @@
     for f in test_config.iterdir():
         (config / f.name).write_text(f.read_text())
     (config / "authz-roles.yaml").write_text((config / "authz-roles.yaml").read_text().replace(
-        "roles:\n", "roles:\n  cmapi-reports-rnd:\n    permissions: [reports:read]\n    environments: [rnd]\n", 1))
+        "roles:\n", "roles:\n  cmapi-reports-rnd:\n    permissions: [reports:read, requests:read]\n    environments: [rnd]\n", 1))
     with build_world(config, keys, monkeypatch) as (client, ctx, git, kube, validator, keys):
         create(client, keys, "payments-dev")
         run_jobs(ctx)
@@ -100,6 +100,15 @@
         assert get(client, keys, "/api/v1/reports/namespaces", "rina", rnd_only).json()["total"] == 0
         assert get(client, keys, "/api/v1/reports/namespaces").json()["total"] == 1
         assert get(client, keys, "/api/v1/reports/unmanaged-namespaces", "rina", rnd_only).json()["clusters"] == []
+
+        visible = get(client, keys, "/api/v1/requests?decidedSince=7d", "rina", rnd_only)
+        assert visible.status_code == 200 and visible.json()["page"]["total"] == 0
+        # The archive and dashboard both contain indivisible instance totals.
+        for path in ("/api/v1/reports/kpis", "/api/v1/admin/kpi"):
+            response = get(client, keys, path, "rina", rnd_only)
+            assert response.status_code == 200, response.text
+        hidden = get(client, keys, "/api/v1/reports/unmanaged-namespaces?clusterId=CRC", "rina", rnd_only)
+        assert hidden.status_code == 404 and hidden.json()["code"] == "cluster-not-found"
 
 
 # ------------------------------------------------------------------------------------------------- quota efficiency
@@ -250,6 +259,7 @@
     assert served == again
     assert body["items"][0]["scope"] == "instance" and body["items"][-1]["scope"] == "team"
     assert get(client, keys, "/api/v1/reports/kpis?month=1999-01").json()["code"] == "object-not-found"
+    assert get(client, keys, "/api/v1/reports/kpis?month=0000-01").status_code == 422
     assert get(client, keys, "/api/v1/reports/kpis?month=2026-13").json()["code"] == "validation-failed"
 
 
@@ -272,3 +282,92 @@
         if not due:
             JobRepo(s).enqueue(kind, delay=0, payload={"every": 86400})
     return run_jobs(ctx).count(kind)
+
+
+def test_reports_require_the_reporting_schema():
+    from cmapi.core.db import older_than_required
+    assert older_than_required("0015")
+
+
+def test_quota_history_keeps_the_environment_that_owned_the_measurement(world):
+    from cmapi.core.reports import quota_efficiency
+
+    _, ctx, *_ = world
+    seed_sweep(ctx, date(2026, 11, 1), {"old-dev": {"cpu": (1, 2)}})
+    with ctx.db.session() as s:
+        for allowed in (["dev"], ["rnd"]):
+            assert not quota_efficiency(s, {"CRC": "rnd"}, allowed).rows
+        rows = quota_efficiency(s, {"CRC": "rnd"}, ["dev", "rnd"]).rows
+        assert [(r["namespace"], r["environment"]) for r in rows] == [("old-dev", "dev")]
+
+
+def test_recreated_namespace_has_two_distinct_cursor_keys(world):
+    client, ctx, _, _, _, keys = world
+    for name in ("a-dev", "b-dev"):
+        create(client, keys, name)
+        run_jobs(ctx)
+    with ctx.db.session() as s:
+        s.execute(text("UPDATE change_requests SET namespace='a-dev', finished_at=now()"))
+    first = get(client, keys, "/api/v1/reports/namespaces?limit=1").json()
+    second = get(client, keys, "/api/v1/reports/namespaces?limit=1&cursor=" + first["page"]["nextCursor"]).json()
+    assert len({row["requestId"] for page in (first, second) for row in page["items"]}) == 2
+
+
+def test_snapshot_is_consistent_across_metrics_and_export_scopes(world, monkeypatch):
+    import importlib
+    from cmapi.core import kpi
+
+    client, ctx, _, _, _, keys = world
+    job = importlib.import_module("cmapi.jobs.kpi_export")
+    observed = []
+    def observe(fn):
+        def wrapped(s, *args, **kwargs):
+            observed.append(s.scalar(text("SHOW transaction_isolation")))
+            return fn(s, *args, **kwargs)
+        return wrapped
+
+    monkeypatch.setattr(kpi, "database_kpis", observe(kpi.database_kpis))
+    monkeypatch.setattr(job, "compute", observe(job.compute))
+    assert get(client, keys, "/api/v1/admin/kpi").status_code == 200
+    assert run_jobs_of(ctx, "kpi_export") == 1
+    assert observed == ["repeatable read", "repeatable read"]
+
+
+def test_large_export_can_be_stored_and_replayed(world):
+    from cmapi.core.kpi_export import store
+    _, ctx, *_ = world
+    rows = [dict(month=date(2026, 1, 1), kpi_id="self-service-rate", scope="team",
+                 scope_value=str(i), value=None, unit="ratio", samples=0) for i in range(10000)]
+    with ctx.db.session() as s:
+        assert store(s, rows) == len(rows)
+        assert store(s, rows) == 0
+
+
+def test_retry_merged_this_month_has_cluster_and_team_export_rows(world):
+    client, ctx, _, _, _, keys = world
+    req = create(client, keys, "payments-dev")
+    run_jobs(ctx)
+    month = date(2026, 11, 1)
+    since, _ = month_bounds(month)
+    with ctx.db.session() as s:
+        # A failed request was retried and merged. The old finished_at stays until sync.
+        s.execute(text("""UPDATE change_requests SET status='merged', created_at=:old,
+                          finished_at=:old, merged_at=:merged WHERE request_id=:rid"""),
+                  {"old": since - timedelta(days=2), "merged": since + timedelta(days=1), "rid": req["requestId"]})
+        rows = compute(s, month, ctx.cfg.approvals.defaults["group"], {"CRC": "dev"}, ["dev"])
+    assert {(r["scope"], r["scope_value"]) for r in rows
+            if r["kpi_id"] == "change-failure-rate" and r["samples"] == 1} == {
+                ("instance", ""), ("cluster", "CRC"), ("team", "payments")}
+
+
+def test_two_namespaces_with_multiple_verdicts_contribute_two_values_to_the_median(world):
+    from cmapi.core.reports import quota_efficiency
+    _, ctx, *_ = world
+    day = date(2026, 11, 20)
+    seed_sweep(ctx, day, {"a-dev": {"cpu": (0, 10)}, "b-dev": {"cpu": (8, 10)}})
+    with ctx.db.session() as s:
+        s.add(NamespaceVerdictRow(cluster_id="CRC", namespace="a-dev", day=day, resource="cpu",
+                                  verdict="idle", kind="waste", evidence={"environment": "dev", "peak": 0, "quota": 10}))
+        s.flush()
+        eff = quota_efficiency(s, {"CRC": "dev"}, ["dev"])
+        assert len(eff.rows) == 2 and eff.measured == [0, 0.8] and eff.median == pytest.approx(0.4)
--- a/cmapi-portal-ui/src/api/schema.generated.ts
+++ b/cmapi-portal-ui/src/api/schema.generated.ts
@@ -125,9 +125,9 @@
         };
         /**
          * Get system KPIs
-         * @description The KPIs tab's data (#147, #311). `components`: each api and worker process that sampled its own cgroup in the last 90
-         *     seconds, with its memory and CPU against its limits, and its CPU rate and throttled share between its last two samples, 30
-         *     seconds apart; `absentComponents` names a component that none reports, and why. `database`: the pool, connections and
+         * @description The KPIs tab's data (#147, #311). `components`: each api and worker process that sampled its own cgroup within three sampling
+         *     intervals, with its memory and CPU against its limits, and its CPU rate and throttled share between its last two samples
+         *     (30 seconds apart by default); `absentComponents` names a component that none reports, and why. `database`: the pool, connections and
          *     size. `kpis`: one row for each KPI of docs/17-kpis.md, with its value over its `window` (the delivery KPIs over the 30
          *     days of `window`), the number of records behind it, and the value against the target (`result`). A KPI that cmapi does
          *     not compute, or that has nothing to measure, has a null value and `unavailableReason`, never 0.
@@ -2635,7 +2635,7 @@
         CreatedNamespace: {
             /**
              * Approval
-             * @description `auto:<policy>` when a policy approved it, else `people`
+             * @description `auto:<policy>` when a policy approved it, `none-required` when no approval was required, else `people`
              * @example auto:baseline-dev
              */
             approval: string;
@@ -3276,7 +3276,7 @@
             /**
              * Reason
              * @description Why no process of it reports
-             * @example no worker process has sampled itself in the last 90 seconds
+             * @example no fresh worker sample within three sampling intervals
              */
             reason: string;
         };
@@ -3605,7 +3605,7 @@
             absentComponents: components["schemas"]["KpiAbsentComponent"][];
             /**
              * Components
-             * @description Each process of the instance that sampled itself in the last 90 seconds, by component then pod, with its cgroup figures and rates
+             * @description Each process of the instance that sampled itself within three sampling intervals, by component then pod, with its cgroup figures and rates
              */
             components: components["schemas"]["KpiComponent"][];
             /** @description Pool, connections and size. A null value means not measured */
@@ -4289,7 +4289,7 @@
         NamespacesReport: {
             /**
              * Byapproval
-             * @description The same, per approval: each policy, and `people`
+             * @description The same, per approval: each policy, `none-required`, and `people`
              * @example {
              *       "auto:baseline-dev": 9,
              *       "people": 3
@@ -7442,7 +7442,7 @@
                      *       "absentComponents": [
                      *         {
                      *           "component": "worker",
-                     *           "reason": "no worker process has sampled itself in the last 90 seconds"
+                     *           "reason": "no fresh worker sample within three sampling intervals"
                      *         },
                      *         {
                      *           "component": "capacity",
@@ -7572,7 +7572,7 @@
                      *           "name": "Change failure rate",
                      *           "result": "on-target",
                      *           "samples": 1,
-                     *           "source": "database: failed, sync_failed or reverted requests over merged requests, merged in the window",
+                     *           "source": "database: failed, sync_failed or reverted requests over merges in the window, counting pre-merge failures when they finished",
                      *           "target": "under 5%",
                      *           "targetStatus": "proposed",
                      *           "threshold": {
--- a/cmapi-portal-ui/src/portal/ApprovalsTab.tsx
+++ b/cmapi-portal-ui/src/portal/ApprovalsTab.tsx
@@ -59,7 +59,10 @@
           request={decided[r.requestId]?.request ?? r}
           decision={decided[r.requestId]}
           me={me.data}
-          onDecided={(verdict, request, comment) => setDecided((d) => ({ ...d, [r.requestId]: { verdict, request, comment } }))}
+          onDecided={(verdict, request, comment) => {
+            setDecided((d) => ({ ...d, [r.requestId]: { verdict, request, comment } }));
+            if (request.status !== "pending_approval") recent.reload();
+          }}
           onOpen={() => open("workflow", { request: r.requestId })}
         />
       ))}
--- a/cmapi-portal-ui/src/portal/KpisTab.tsx
+++ b/cmapi-portal-ui/src/portal/KpisTab.tsx
@@ -58,18 +58,20 @@
     if (mem.over) overs.push(`memory ${Math.round(mem.pct!)}% > ${th.memoryPercent}%`);
     if (cpu.over) overs.push(`CPU ${Math.round(cpu.pct!)}% > ${th.cpuPercent}%`);
     if (thr.over) overs.push(`throttled ${thr.pct!.toFixed(1)}% > ${th.throttledPercent}%`);
+    const incomplete = [mem, cpu, thr].some((meter) => meter.pct === null);
     const over = c.intervalSeconds === null ? "one sample, no rate yet" : `rates over the last ${fmt(c.intervalSeconds)} s`;
     return {
-      key: `${c.component}/${c.pod}`, name: `cmapi-${c.component}`, tone: overs.length ? "warn" : "ok", badge: overs.length ? "watch" : "healthy",
+      key: `${c.component}/${c.pod}`, name: `cmapi-${c.component}`, tone: overs.length ? "warn" : incomplete ? "info" : "ok",
+      badge: overs.length ? "watch" : incomplete ? UNAVAILABLE : "healthy",
       meta: `${c.pod} · ${over} · measured at ${clockOf(new Date(c.measuredAt * 1000).toISOString())}`,
-      meters: [mem, cpu, thr, lag], rule: overs.length ? `watch: ${overs.join(", ")}` : "within every threshold", watch: overs.length > 0
+      meters: [mem, cpu, thr, lag], rule: overs.length ? `watch: ${overs.join(", ")}` : incomplete ? "" : "within every threshold", watch: overs.length > 0, incomplete
     };
   });
   // A component that no process reports: its card, with every figure unavailable and the API's reason.
   const absent = data.absentComponents.map((a) => ({
     key: a.component, name: `cmapi-${a.component}`, tone: "info", badge: UNAVAILABLE, meta: a.reason,
     meters: [unmeasured("Memory", `${th.memoryPercent}%`), unmeasured("CPU", `${th.cpuPercent}%`), unmeasured("Throttled", `${th.throttledPercent * 25}%`), unmeasured("Event-loop lag p99", "40%")],
-    rule: "", watch: false
+    rule: "", watch: false, incomplete: a.component !== "capacity"
   }));
   return [...sampled, ...absent];
 }
@@ -88,7 +90,7 @@
       { k: "Volume trend", v: UNAVAILABLE },
       { k: "Last backup", v: "unavailable: no backup tool reports for this database yet (open question), so Backup freshness shows unavailable rather than 0" }
     ],
-    rule: overs.length ? `watch: ${overs.join("; ")}` : "within every threshold", watch: overs.length > 0
+    rule: overs.length ? `watch: ${overs.join("; ")}` : conn.pct === null ? "Connection use unavailable" : "Connections within threshold", watch: overs.length > 0
   };
 }
 
@@ -126,11 +128,12 @@
 
   const comps = components(kpi.data), db = database(kpi.data), th = kpi.data.thresholds;
   const watch = comps.filter((c) => c.watch).length + (db.watch ? 1 : 0);
+  const incomplete = comps.some((c) => c.incomplete) || kpi.data.database.connections === null || kpi.data.database.connectionsMax === null;
   const updated = clockOf(new Date(Math.max(0, ...kpi.data.components.map((c) => c.measuredAt)) * 1000).toISOString());
   return (
     <Stack hasGutter>
       {head}
-      <Panel title="System status · each component's own cgroup" pill={<Pill tone={watch ? "warn" : "ok"}>{watch ? `${watch} to watch · updated ${updated}` : `all healthy · updated ${updated}`}</Pill>}>
+      <Panel title="System status · each component's own cgroup" pill={<Pill tone={watch ? "warn" : incomplete ? "info" : "ok"}>{watch ? `${watch} to watch · updated ${updated}` : `${incomplete ? "measurements unavailable" : "all healthy"} · updated ${updated}`}</Pill>}>
         <Gallery hasGutter minWidths={{ default: "280px" }}>
           {comps.map((c) => (
             <Panel key={c.key} title={c.name} pill={<Pill tone={c.tone}>{c.badge}</Pill>}>
--- a/cmapi-portal-ui/tests/api/portal.test.mjs
+++ b/cmapi-portal-ui/tests/api/portal.test.mjs
@@ -1690,6 +1690,8 @@
     assert.equal(await card.locator(".pf-v6-c-label").first().innerText(), "1 of 1 approvals");
     assert.equal(await card.getByRole("button", { name: "Approve" }).count(), 0, "a decided request has no more actions");
     assert.equal(await head(), "1 waiting for you");
+    const recent = panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: "Recently decided" }) });
+    await recent.getByText(ola.requestId, { exact: true }).waitFor();
     assert.deepEqual(api.state.seen.filter((c) => c.method === "POST").map((c) => c.path), [`/api/v1/requests/${ola.requestId}:approve`]);
 
     const other = cardOf(page, second.requestId);
@@ -3570,6 +3572,8 @@
       await page.goto(`${portal.page}#kpis`);
       await page.getByRole("status").filter({ hasText: "Loading the KPIs…" }).waitFor();
       await panel(page).getByRole("heading", { name: "cmapi-api" }).waitFor();
+      assert.match(await panel(page).innerText(), /measurements unavailable · updated/);
+      assert.doesNotMatch(await panel(page).innerText(), /all healthy/);
       assert.deepEqual(errors, []);
       await context.close();
     }
--- a/cmapi-portal-ui/tests/api/standin.mjs
+++ b/cmapi-portal-ui/tests/api/standin.mjs
@@ -1071,10 +1071,12 @@
       const after = since === null ? null : Date.now() - Number(days) * 864e5;
       // approver=me: the pending requests that still need an approval from one of the caller's groups.
       const mine = (r) => r.approval?.remaining.some((slot) => user.groups.some((g) => g.endsWith(`-${slot.group}`)));
-      let rows = (state.mode === "empty" ? [] : (since !== null ? state.decided : state.items)).filter((r) =>
+      const source = since === null ? state.items : [...state.decided, ...state.items.filter((r) =>
+        !state.decided.some((prior) => prior.requestId === r.requestId))];
+      let rows = (state.mode === "empty" ? [] : source).filter((r) =>
         (!q || `${r.requestId} ${r.namespace} ${r.clusterId}`.toLowerCase().includes(q)) && (!group || (group === "open") === OPEN.has(r.status))
         && (!status || r.status === status) && (!approver || (r.status === "pending_approval" && mine(r)))
-        && (after === null || (decidedAt(r) && Date.parse(decidedAt(r)) >= after)));
+        && (after === null || (decidedAt(r) && Date.parse(decidedAt(r)) >= after && Date.parse(decidedAt(r)) <= Date.now())));
       if (after !== null) rows = rows.sort((a, b) => Date.parse(decidedAt(b)) - Date.parse(decidedAt(a)));
       // The cursor holds the filters that made it. A cursor of other filters is refused, as the list contract says.
       const filters = JSON.stringify([q, group, limit, status, approver, since]);
--- a/docs/04-api-examples.md
+++ b/docs/04-api-examples.md
@@ -4562,7 +4562,7 @@
   "absentComponents": [
     {
       "component": "worker",
-      "reason": "no worker process has sampled itself in the last 90 seconds"
+      "reason": "no fresh worker sample within three sampling intervals"
     }
   ],
   "components": [
--- a/docs/14-authorization.md
+++ b/docs/14-authorization.md
@@ -180,8 +180,8 @@
 | Create, change, delete or extend a namespace, or set or remove its expiry | The cluster's environment | `cmapi/src/cmapi/core/pipeline.py:359`, `:678`; a request that the reconcile operation rebuilds after a restore checks the person who started the run in the same way (`:1085`, #762) |
 | Read the namespaces of a cluster | The cluster's environment | `cmapi/src/cmapi/plugins/namespaces/router.py:196`, `:237` |
 | List the adoption candidates or the skipped namespaces, or adopt a namespace (#739: `namespaces:write`) | The cluster's environment | `cmapi/src/cmapi/plugins/adoption/router.py:57`, `cmapi/src/cmapi/core/pipeline.py:795` |
-| Read one request, its events or its approval status | The request's environment | `cmapi/src/cmapi/routers/requests.py:147`, `:160`, `:174` |
-| Approve, reject, cancel, retry or revert a request | The request's environment | `requests.py:199`, `:239`, `:266`, `:299`, `:333` |
+| Read one request, its events or its approval status | The request's environment | `cmapi/src/cmapi/routers/requests.py:152`, `:165`, `:179` |
+| Approve, reject, cancel, retry or revert a request | The request's environment | `requests.py:204`, `:244`, `:271`, `:304`, `:338` |
 | Confirm a prune | The request's environment | `cmapi/src/cmapi/routers/admin.py:184` |
 | List requests | Only the environments where the caller has `requests:read` | `requests.py:32` |
 | List quotas | Only the environments where the caller has `objects:read` | `cmapi/src/cmapi/plugins/quotas/__init__.py:62` |
@@ -206,7 +206,7 @@
 
 | Check | Refusal |
 |---|---|
-| The caller has `requests:approve`, or `requests:reject` for a rejection, in the environment of the request (`requests.py:199`, `:239`) | 403 `environment-forbidden` |
+| The caller has `requests:approve`, or `requests:reject` for a rejection, in the environment of the request (`requests.py:204`, `:244`) | 403 `environment-forbidden` |
 | The caller is a person: not a service client (a token whose `preferred_username` starts with `service-account-`), not an automation account (a role of `identity.automationRoles`, default `cmapi-automation`, the bot role: #841), and not a token that names no person (it has no `preferred_username` claim), whatever roles and groups it holds (#811) | 403 `person-required`, "A person decides a request with their own token: ... is a service client or an automation account, and cannot approve it" (or "reject"); for a token with no name, "... this token names no person (it has no preferred_username claim), and cannot approve it" |
 | The caller has not approved this request before: a person decides a request once, and an approval is not turned into a rejection | 409 `already-approved` |
 | The caller did not file the request for another person (a tool's `onBehalfOf`, an operation's step, or the `:revert` that opened it), and is not an owner of the service client that sent it (`identity.clientOwners`), unless the rule has `selfApproval: true` | 409 `self-approval`, "The submitter, the operation starter or a client owner cannot approve" (or "reject") |
@@ -216,7 +216,7 @@
 
 Who can reject is who can approve. The last check is the same matching for both, so it does not depend on the order of the rule's slots: when an approver of two groups holds the seat of the first, a person of that first group can still approve, and so can still reject (`test_who_may_reject_is_who_may_approve_and_the_group_is_one_still_open`, `tests/core/test_approvals.py`). A rejection that passes ends the request and moves no approval. Its approvals row records a group that is still needed when the caller is in one, and otherwise the group that the caller's approval would have counted for (`counted_for`, with `decision` reject; docs/16). The tests are in `test_reject_decision_779_780.py`.
 
-`GET /api/v1/requests?approver=me` lists a pending request only when `:approve` would take the caller's approval of it now (#840; docs/01, "Approval of record": it "lists what a person can approve"). It asks the same checks in the same order, the permission in the request's environment and then the table above (`ApprovalLedger.can_approve`, `approvals.py:463-474`), and writes nothing. So the list does not show a request to its requester or to its submitter or a client owner (where the rule forbids self-approval), to a person who already approved it, or to a caller without `requests:approve` in its environment. Before #840 it checked only the approving group and the person check, so the portal's Approvals tab offered Approve on requests that `:approve` then refused. The checks that read only the caller (`decider_refusal`) decide whole environments before any read, and the query keeps only the pending requests of the environments left, so a caller who can decide nothing reads no ledger (`requests.py:86-94`). For any other caller the list reads the ledgers of all its candidates at once, one SELECT of their approvals and one of the names that rebuilt requests' commits give, and asks each `can_approve` (`requests.py:100-104`, `RequestRepo.ledgers`, `repo.py:306-329`); the page's views use the same ledgers. So its cost does not grow with the pending requests, beyond the page (#851, `test_approver_me_bulk_851.py`). The tests are in `test_approver_me_840.py` (service) and `tests/core/test_approver_me_840.py` (the ledger and the local app); the decision and its sources are in `docs/reviews/2026-12-02-issue-840/README.md`, and those of the bulk read in `docs/reviews/2026-12-02-issue-851/README.md`.
+`GET /api/v1/requests?approver=me` lists a pending request only when `:approve` would take the caller's approval of it now (#840; docs/01, "Approval of record": it "lists what a person can approve"). It asks the same checks in the same order, the permission in the request's environment and then the table above (`ApprovalLedger.can_approve`, `approvals.py:463-474`), and writes nothing. So the list does not show a request to its requester or to its submitter or a client owner (where the rule forbids self-approval), to a person who already approved it, or to a caller without `requests:approve` in its environment. Before #840 it checked only the approving group and the person check, so the portal's Approvals tab offered Approve on requests that `:approve` then refused. The checks that read only the caller (`decider_refusal`) decide whole environments before any read, and the query keeps only the pending requests of the environments left, so a caller who can decide nothing reads no ledger (`requests.py:85-93`). For any other caller the list reads the ledgers of all its candidates at once, one SELECT of their approvals and one of the names that rebuilt requests' commits give, and asks each `can_approve` (`requests.py:105-109`, `RequestRepo.ledgers`, `repo.py:311-334`); the page's views use the same ledgers. So its cost does not grow with the pending requests, beyond the page (#851, `test_approver_me_bulk_851.py`). The tests are in `test_approver_me_840.py` (service) and `tests/core/test_approver_me_840.py` (the ledger and the local app); the decision and its sources are in `docs/reviews/2026-12-02-issue-840/README.md`, and those of the bulk read in `docs/reviews/2026-12-02-issue-851/README.md`.
 
 A decision is a person's (#811). docs/01, "Approval of record", has `:approve` and `:reject` "take the approver's own token", and its channel table has a channel integration call `:approve` "as a svc client with approvals:relay, naming the person, who must be eligible". So a service takes part in a decision only as the relay that names the person, and the one who decides is never a service. The check reads the instance's `identity.automationRoles`, as the requester check does (`is_automated`, `cmapi/src/cmapi/core/identity/claims.py`), and the ledger refuses a service client whatever the route passes. It refuses a token with no `preferred_username` claim too, since it names no person (`Identity.named`): Keycloak writes that claim from the `profile` client scope, so the client-credentials token of a client without that scope has only the `sub` of its service account and `azp`, and nothing in it says that it is a service. Such a token still signs in and reads as before, and it is not an automation account, so it may not send `onBehalfOf`. The check comes before the other checks of a decision, so a tool gets one answer for every pending request: before #811 a token of a service client that held `cmapi-approver` and an approving group approved and rejected requests. `GET /api/v1/requests?approver=me` lists nothing for such a caller, since it can decide nothing. The refusal is 403: RFC 9110, section 15.5.4, "the server understood the request but refuses to fulfill it", and the client "SHOULD NOT automatically repeat the request with the same credentials". It has its own code, and not `forbidden`, because the way out is not a role: a person must decide (RFC 9457, section 3.1.1: "Consumers MUST use the "type" URI ... as the problem type's primary identifier"). The tests are in `test_person_decides_811.py` and `tests/core/test_approvals.py`; the decision and its sources are in `docs/reviews/2026-12-01-issue-811/README.md`.
 
@@ -383,7 +383,7 @@
 
 | Cause | Detail | Source |
 |---|---|---|
-| A caller cancels a request that is not theirs and does not hold `namespaces:protect` in its environment | "Only the requester or an operator can cancel" | `cmapi/src/cmapi/core/lifecycle.py:125`, `cmapi/src/cmapi/routers/requests.py:277` |
+| A caller cancels a request that is not theirs and does not hold `namespaces:protect` in its environment | "Only the requester or an operator can cancel" | `cmapi/src/cmapi/core/lifecycle.py:125`, `cmapi/src/cmapi/routers/requests.py:282` |
 | A write sets or removes an operator-only label or annotation (`cmapi.net/protected`, `do-not-delete`) and the caller does not hold `namespaces:protect` in the environment | "Needs namespaces:protect in <environment>. Keys: <keys>." (the cluster's environment, #532) | `cmapi/src/cmapi/core/metadata.py:1434` |
 
 The ledger also refuses a relay client without `approvals:relay` with this code ("Relay client lacks approvals:relay", `cmapi/src/cmapi/core/approvals.py:443`), but no route can reach it: the approve route in `routers/requests.py` passes no relay to `ApprovalLedger.approve` (see "What is not built").
--- a/docs/16-data-model.md
+++ b/docs/16-data-model.md
@@ -8,13 +8,13 @@
 
 | Table | One row is | Written by | Read by |
 |---|---|---|---|
-| `change_requests` | One write to a namespace: its plan, its approval rule, its requester, its pull request and its state | The API when a write is submitted (`RequestRepo.insert`, `core/db/repo.py:225`), then the API and the worker on each state change (`RequestRepo.move`, `repo.py:258`) | The request routes, the worker jobs, the KPI report |
-| `request_events` | One state change or note of a request, in order | `RequestRepo.event` and `RequestRepo.move` (`repo.py:253-258`) | `GET /api/v1/requests/{request_id}/events` |
-| `approvals` | One decision of one person on one request: an approval or, since migration `0014`, a rejection (#780) | `RequestRepo.record_approval` (`repo.py:331`) and `RequestRepo.record_rejection` (`repo.py:342`) | The approval ledger (`RequestRepo.ledgers`, `repo.py:306`), which reads the approvals only, of all the requests it builds in one SELECT (`repo.py:324-325`, #851) |
-| `jobs` | One unit of work for the worker, with its lease | `JobRepo.enqueue` (`repo.py:380`) | The worker: `JobRepo.claim` (`repo.py:367`) |
-| `audit_events` | One recorded action: who, what and on which target | `AuditRepo.record` (`repo.py:439`) | No route reads it yet. `AuditRepo.recent` exists (`repo.py:443`) |
-| `jwks_keys` | The last good signing keys of one issuer | `DbKeyStore.save` (`repo.py:480`) | `DbKeyStore.load` (`repo.py:475`), when a pod starts while Keycloak does not answer |
-| `admin_switches` | One switch of the instance, for example `auto-approval`, with who set it | `SwitchRepo.set` (`repo.py:461`) | `SwitchRepo.get` (`repo.py:451`), for the admin view. Each approval decision reads the value with `SwitchRepo.value` (`repo.py:455`), in the caller's transaction when it has one |
+| `change_requests` | One write to a namespace: its plan, its approval rule, its requester, its pull request and its state | The API when a write is submitted (`RequestRepo.insert`, `core/db/repo.py:230`), then the API and the worker on each state change (`RequestRepo.move`, `repo.py:263`) | The request routes, the worker jobs, the KPI report |
+| `request_events` | One state change or note of a request, in order | `RequestRepo.event` and `RequestRepo.move` (`repo.py:258-263`) | `GET /api/v1/requests/{request_id}/events` |
+| `approvals` | One decision of one person on one request: an approval or, since migration `0014`, a rejection (#780) | `RequestRepo.record_approval` (`repo.py:336`) and `RequestRepo.record_rejection` (`repo.py:347`) | The approval ledger (`RequestRepo.ledgers`, `repo.py:311`), which reads the approvals only, of all the requests it builds in one SELECT (`repo.py:329-330`, #851) |
+| `jobs` | One unit of work for the worker, with its lease | `JobRepo.enqueue` (`repo.py:385`) | The worker: `JobRepo.claim` (`repo.py:372`) |
+| `audit_events` | One recorded action: who, what and on which target | `AuditRepo.record` (`repo.py:444`) | No route reads it yet. `AuditRepo.recent` exists (`repo.py:448`) |
+| `jwks_keys` | The last good signing keys of one issuer | `DbKeyStore.save` (`repo.py:485`) | `DbKeyStore.load` (`repo.py:480`), when a pod starts while Keycloak does not answer |
+| `admin_switches` | One switch of the instance, for example `auto-approval`, with who set it | `SwitchRepo.set` (`repo.py:466`) | `SwitchRepo.get` (`repo.py:456`), for the admin view. Each approval decision reads the value with `SwitchRepo.value` (`repo.py:460`), in the caller's transaction when it has one |
 | `approval_notifications` | One notice that a channel recorded for a request | The worker job `channel_notify` (`jobs/channel_notify.py:30`) | The same job, to send a notice only once |
 | `expiration_notices` | One expiry notice for a namespace | The worker job `expire_check` (`jobs/expire_check.py:168`, `:183`, `:214`) | `jobs/expire_check.py:255`, `:264`; `plugins/expiration/router.py:90` |
 | `policy_rejections` | One refusal of cmapi before Git on one UTC day, or Kyverno's warnings on a plan that became a request (#302) | `RejectionRepo.record` (`core/rejections.py`), from the namespace routes, `_submit` and the job `pr_checks`; pruned by the job `rejections_prune` | `GET /api/v1/policies/rejections` |
@@ -23,7 +23,7 @@
 | `operation_steps` | One step of a run, or one item of a fan-out step: its phase, its failed attempts, its outputs (a request it opened) and its last error (#26, `0013`) | The scheduler creates and starts each row (`advance`), and the job `operation_step` records what the step did (`run_step`, `core/operations.py`) | The same, and `GET /api/v1/operations/{operation_id}` |
 | `webhook_deliveries` | One delivery of the Git host's webhook, by its delivery ID, with what it did (#783) | `POST /api/v1/webhooks/git` (`core/webhooks.py`, `receive`), in the transaction that moves the request's waiting PR check to now; deleted after 7 days by the job `webhook_prune` | The same route, which finds a delivery ID it received before and does nothing again |
 | `capacity_snapshots` | One scope (the cluster, a zone or a node role) of one cluster's capacity at the end of one snapshot interval (#21; docs/02, "Stored capacity") | The worker job `capacity_snapshot` (`jobs/capacity_snapshot.py`, `capacity/snapshots.py`), every capacity.yaml `snapshotInterval`, and on `POST /api/v1/clusters/{clusterId}/capacity/snapshots:run`; it deletes the rows past 13 months | Placement (freshness, zones, the 14-day p95 of use), `GET /api/v1/clusters/{clusterId}/capacity` and `GET /api/v1/capacity` |
-| `component_samples` | The last two cgroup samples of one process, a component's pod, written every 30 seconds (#147, #311, migration `0016`) | Each api and worker process, `Sampler` (`core/component_samples.py`), one upsert that moves the sample before to `previous`; a row past an hour is deleted by the next writer | `GET /api/v1/admin/kpi`: each component and its CPU rate (`components`, `core/component_samples.py`) |
+| `component_samples` | The last two cgroup samples of one process, a component's pod, written every 30 seconds (#147, #311, migration `0016`) | Each api and worker process, `Sampler` (`core/component_samples.py`), one upsert that moves the sample before to `previous`; a stale row past an hour is deleted by the next writer | `GET /api/v1/admin/kpi`: each component and its CPU rate (`components`, `core/component_samples.py`) |
 | `kpi_exports` | One KPI of one calendar month (UTC) for the instance, a cluster or a team (story #27, migration `0016`) | The worker job `kpi_export` (`jobs/kpi_export.py`, `core/kpi_export.py`), once for each month, `ON CONFLICT DO NOTHING` | `GET /api/v1/reports/kpis` |
 
 ## Relations
@@ -66,8 +66,8 @@
 | One decision for each person on a request: a person who approved cannot then reject (409 `already-approved`, #779) | The unique index `uq_approvals_person` on `(request_id, approver_sub)` | Migration `0002` |
 | A decision is an approval or a rejection, and each row from before the column is an approval | The check `ck_approvals_decision` on `decision IN ('approve', 'reject')`, and the column's default `'approve'`. Only an approval fills a slot (`RequestRepo.approvals`). The downgrade refuses while a rejection is stored | Migration `0014` |
 | An approval says which approving group it counted for | `approvals.counted_for`. Each new approval writes the column again for each approval of the request, because the ledger can move an earlier approval to another slot. It is null for an approval from before the column | Migration `0004` |
-| One pending job for each kind, request and payload kind. A job with no request counts the request as empty. A second `enqueue` with the same three values does nothing (`JobRepo.enqueue`, `repo.py:367`) | The partial unique index `uq_jobs_pending` on `(kind, coalesce(request_id, ''), coalesce(payload->>'kind', ''))`, for rows with no `done_at` | Migration `0001`, line 108 |
-| A worker that lost its lease cannot commit | `jobs.lease_generation` increases at each claim, and the commit checks it | Migration `0003`, `JobRepo.assert_lease` (`repo.py:380`) |
+| One pending job for each kind, request and payload kind. A job with no request counts the request as empty. A second `enqueue` with the same three values does nothing (`JobRepo.enqueue`, `repo.py:372`) | The partial unique index `uq_jobs_pending` on `(kind, coalesce(request_id, ''), coalesce(payload->>'kind', ''))`, for rows with no `done_at` | Migration `0001`, line 108 |
+| A worker that lost its lease cannot commit | `jobs.lease_generation` increases at each claim, and the commit checks it | Migration `0003`, `JobRepo.assert_lease` (`repo.py:385`) |
 | A requester is a person or a service | The check `ck_cr_requester_kind` | Migration `0001`, line 54 |
 | One delivery of the Git webhook is acted on once (#783) | The primary key `webhook_deliveries_pkey` on `(provider, delivery_id)`. `receive` inserts the row with `ON CONFLICT DO NOTHING` before it moves anything, in the same transaction: a second delivery with the same ID, even one sent at the same moment, waits for the first transaction and then finds the row, so it moves nothing. The check `ck_webhook_queued_request`: a delivery that moved a check names its request | Migration `0015` |
 | A hold is released with its reason, or not at all | The check `ck_resv_released`: `released_at` and `released_why` are both set or both null. `released_why` is the state the request moved to (`synced`, `rejected`, `cancelled`, `timeout`, `failed`, `superseded`, `sync_failed`) or `expired`. No code writes `observed` (docs/02's list): each reader stops counting a hold from its own watch, and the row stays active until the lifecycle releases it | Migration `0011` |
@@ -300,7 +300,7 @@
 | Shared state | Where it is | Expiry |
 |---|---|---|
 | The copy of the signing keys | `jwks_keys`, one row for each issuer, replaced at each good fetch | None. A newer fetch replaces the row |
-| The idempotency records | `change_requests.idempotency_key`, `idempotency_fingerprint` and `idempotency_sub` | 24 hours from the creation of the request, by the database's `now()`. The caller's lookup clears the caller's older key (`RequestRepo.by_idempotency`, `core/db/repo.py:160`, #142, #603). Another caller's expired key stays on its row, and never replays, until its own caller sends it again |
+| The idempotency records | `change_requests.idempotency_key`, `idempotency_fingerprint` and `idempotency_sub` | 24 hours from the creation of the request, by the database's `now()`. The caller's lookup clears the caller's older key (`RequestRepo.by_idempotency`, `core/db/repo.py:165`, #142, #603). Another caller's expired key stays on its row, and never replays, until its own caller sends it again |
 | The lock of a namespace | The index `uq_cr_open_namespace` | The request leaves the open states |
 | The work queue | `jobs`, claimed with a lease | `locked_until` |
 
@@ -520,6 +520,7 @@
 |---|---|---|---|
 | `component` | varchar(20) | no |  |
 | `pod` | varchar(253) | no |  |
+| `stale_at` | timestamptz | no |  |
 | `sampled_at` | timestamptz | no |  |
 | `figures` | jsonb | no |  |
 | `previous_at` | timestamptz | yes |  |
@@ -529,6 +530,7 @@
 |---|---|---|
 | `ck_sample_previous` | Check | `CHECK (((previous_at IS NULL) = (previous IS NULL)))` |
 | `component_samples_pkey` | Primary key | `PRIMARY KEY (component, pod)` |
+| `ix_component_samples_stale_at` | Index | `btree (stale_at)` |
 
 ### `expiration_notices`
 
--- a/docs/17-kpis.md
+++ b/docs/17-kpis.md
@@ -28,7 +28,7 @@
 | `change-failure-rate` | Change failure rate | How many changes go wrong after approval? The platform team acts | Requests in `failed`, `sync_failed` or `reverted`, divided by requests with `merged_at` | Database, `change_requests`. Also `cmapi_change_requests_total{plugin, action, environment, status}` | Under 5% | `CmapiSyncStuck`, shipped | `live` |
 | `api-availability` | API availability (30 d) | Can callers use the API? The platform team acts on an error budget | 1 minus the requests with status 5xx, divided by all requests with a status other than 4xx | `cmapi_http_requests_total{method, route, status}` | 99.5% in a month | `CmapiHighErrorRate`, shipped | `built` |
 | `system-headroom` | System headroom (p95, 7 d) | Does each cmapi component have room? The platform team raises a limit | Memory used divided by its limit, and CPU used divided by its limit, for each component | `cmapi_process_memory_bytes`, `cmapi_process_memory_limit_bytes`, `cmapi_process_cpu_usage_seconds_total`, `cmapi_process_cpu_limit_cores`, label `component` | Under 80% for each component | `CmapiMemoryNearLimit`, shipped | `built` |
-| `cpu-saturation` | CPU saturation | Does a component hit its CPU limit while use looks low? The platform team raises the limit | Throttled periods divided by periods, for each component; the KPI is the highest component | `cmapi_process_cpu_throttled_periods_total`, `cmapi_process_cpu_periods_total`, label `component`. `GET /api/v1/admin/kpi` takes it between each process's last two samples, 30 seconds apart (`component_samples`, #311) | Under 1% of periods | `CmapiCpuThrottled`, shipped | `live` |
+| `cpu-saturation` | CPU saturation | Does a component hit its CPU limit while use looks low? The platform team raises the limit | Throttled periods divided by periods, for each component; the KPI is the highest component | `cmapi_process_cpu_throttled_periods_total`, `cmapi_process_cpu_periods_total`, label `component`. `GET /api/v1/admin/kpi` takes it between each process's last two samples, 30 seconds apart by default (`component_samples`, #311) | Under 1% of periods | `CmapiCpuThrottled`, shipped | `live` |
 | `self-service-rate` | Self-service rate | Do teams finish their requests without the platform team? The product owner acts | `synced` requests with no approval that counted for the platform group, divided by `synced` requests | Database, `change_requests` and `approvals.counted_for`. The platform group is `defaults.group` of `approval-rules.yaml`. A request with an approval from before migration `0004` is in neither part | Over 80% | None | `live` |
 | `drift-events` | Drift events (7 d) | Does someone change a cluster outside Git? The platform team finds the cause | Count of OutOfSync states with no open request | No metric yet. `cmapi_sync_drift_total{cluster_id}` is the designed name. No code sees an OutOfSync state with no open request, so #172 removed the declared counter: a counter with no sample reads as "no drift". The detection comes with Argo CD (Wave 2) | 0 in a week | `CmapiDriftDetected`, designed | `designed` |
 | `expired-namespaces-cleaned` | Expired namespaces cleaned | Do expired namespaces leave the clusters? The platform team confirms the prunes | Namespaces past the grace period with no delete request, plus deletes that wait for a prune for more than 24 h | The expiration report. The job `expire_check` is not built | 0 | `CmapiPruneStuck`, shipped, for the second part | `designed` |
@@ -115,12 +115,12 @@
 |---|---|
 | `window` | The 30 days before the call (`since`, `until`, `days`): the window of each KPI whose `window` is `30d` |
 | `kpis` | One row for each KPI of the table above, in its order (#147): `id`, `name`, `group`, `value`, `unit` (`seconds`, `ratio` or `count`), `target`, `targetStatus`, `threshold` (the target as a comparison and a figure, null for a tracked KPI), `result` (`on-target`, `off-target`, `tracked` or `not-measured`), `window`, `samples` (the records behind the value), `source` and `unavailableReason`. A KPI that is not `live` has a null value and its reason |
-| `components` | Each api and worker process that sampled its own cgroup in the last 90 seconds: memory and its limit, CPU use and its limit, CPU periods and throttled periods, and, between its last two samples 30 seconds apart, `cpuCores`, `cpuRatio` and `cpuThrottledRatio` (#311). Each process writes its sample to `component_samples` (`CMAPI_COMPONENT_SAMPLE_SECONDS`, docs/18) |
+| `components` | Each api and worker process that sampled its own cgroup within three of its sampling intervals: memory and its limit, CPU use and its limit, CPU periods and throttled periods, and, between its last two samples (30 seconds apart by default), `cpuCores`, `cpuRatio` and `cpuThrottledRatio` (#311). Each process writes its sample to `component_samples` (`CMAPI_COMPONENT_SAMPLE_SECONDS`, docs/18) |
 | `absentComponents` | Each of `api`, `worker` and `capacity` that no process reports, and why. `capacity` is always here in this build: cmapi-capacity is not a process, and its jobs run in the worker |
 | `database` | Pool size and use, connections and `max_connections`, database size, WAL size, the oldest open transaction |
 | `thresholds` | The limits of the watch rules: 80% memory, 80% CPU, 1% throttled periods, 80% database connections, 80% database volume, 26 h backup age |
 
-Each delivery KPI counts a request in the window of the moment that completes its measure: a lead time when the request is synced, an approval turnaround when people approve it (its `approved` event, #889), a change failure when it is merged, the auto-approval rate when it is submitted. The monthly KPI export (the worker job `kpi_export`, table `kpi_exports`, `GET /api/v1/reports/kpis`) stores the same KPIs for each calendar month, for the instance, each cluster and each team, with the quota efficiency of the month's last usage sweeps. It is computed by the same code, so the export and the API agree on the same records (`cmapi/tests/service/test_reports_27.py`).
+Each delivery KPI counts a request in the window of the moment that completes its measure: a lead time when the request is synced, an approval turnaround when people approve it (its `approved` event, #889), a change failure when it is merged (or when it fails if it never merged), the auto-approval rate when it is submitted. The monthly KPI export (the worker job `kpi_export`, table `kpi_exports`, `GET /api/v1/reports/kpis`) stores the same KPIs for each calendar month, for the instance, each cluster and each team, with the quota efficiency of the month's last usage sweeps. It is computed by the same code, so the export and the API agree on the same records (`cmapi/tests/service/test_reports_27.py`).
 
 Two tests keep this document and the API together (`cmapi/tests/service/test_kpis.py`):
 
--- a/docs/citations.lock.json
+++ b/docs/citations.lock.json
@@ -364,7 +364,7 @@
   "        if problems:",
   "            raise ValueError(\"; \".join(sorted(set(problems))))"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/core/db/repo.py|306-329": [
+ "docs/14-authorization.md|cmapi/src/cmapi/core/db/repo.py|311-334": [
   "    def ledgers(self, rows: Iterable[ChangeRequestRow]) -> dict[str, ApprovalLedger]:",
   "        \"\"\"The ledger of each request whose requirement has a slot, by request ID: every ledger the service builds, one or",
   "        many, is built here (#851). Two statements whatever the number of rows, one for the names that rebuilt requests'",
@@ -743,44 +743,44 @@
   "            \"instance\": c.cfg.name, \"operator\": roles.is_operator(who),",
   "            \"operatorEnvironments\": roles.operator_environments(who)}"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|100-104": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|105-109": [
   "        if approver == \"me\":",
   "            # Then the ledger's checks, :approve's own rule, on every candidate's ledger, read in two statements (#840, #851).",
   "            ledgers = repo.ledgers(rows)",
   "            rows = [r for r in rows if r.request_id in ledgers",
   "                    and ledgers[r.request_id].can_approve(who, permitted=permitted[r.env], automated=automated)]"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|147-147": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|152-152": [
   "        c.cfg.roles.require(who, \"requests:read\", row.env)"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|160-160": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|165-165": [
   "        c.cfg.roles.require(who, \"requests:read\", row.env)"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|174-174": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|179-179": [
   "        c.cfg.roles.require(who, \"requests:read\", row.env)"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|199-199": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|204-204": [
   "        c.cfg.roles.require(who, \"requests:approve\", row.env)"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|239-239": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|244-244": [
   "        c.cfg.roles.require(who, \"requests:reject\", row.env)"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|266-266": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|271-271": [
   "        c.cfg.roles.require(who, \"requests:cancel\", row.env)"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|277-277": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|282-282": [
   "                  actor_is_operator=c.cfg.roles.is_operator(who, row.env))"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|299-299": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|304-304": [
   "        c.cfg.roles.require(who, \"requests:retry\", row.env)"
  ],
  "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|32-32": [
   "    envs = c.cfg.roles.environments(who, \"requests:read\")"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|333-333": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|338-338": [
   "        c.cfg.roles.require(who, \"requests:retry\", row.env)"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|86-94": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|85-93": [
   "        if approver == \"me\":",
   "            # :approve's checks of the caller alone (decider_refusal) decide whole environments before anything is read, and",
   "            # the query keeps only the pending requests there, so the 5000-row window holds candidates only (#851).",
@@ -1175,13 +1175,13 @@
  "docs/16-data-model.md|cmapi/src/cmapi/core/db/models.py|20-20": [
   "OPEN_STATES = (\"pending_approval\", \"approved\", \"pr_open\", \"applied\", \"merge_failed\", \"merged\", \"awaiting_prune\", \"sync_failed\")"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|160-160": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|165-165": [
   "    def by_idempotency(self, caller_sub: str, key: str) -> ChangeRequestRow | None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|225-225": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|230-230": [
   "    def insert(self, row: ChangeRequestRow, first_event: E, by: str, note: str = \"\") -> ChangeRequestRow:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|253-258": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|258-263": [
   "    def event(self, row: ChangeRequestRow, event: str, by: str, note: str = \"\", detail: Mapping[str, Any] | None = None) -> None:",
   "        self.s.add(RequestEventRow(request_id=row.request_id, event=event, status=row.status, by=by, note=note,",
   "                                   detail=dict(detail) if detail else None))",
@@ -1189,47 +1189,47 @@
   "",
   "    def move(self, row: ChangeRequestRow, event: E, by: str, note: str = \"\", **kw: Any) -> S:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|258-258": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|263-263": [
   "    def move(self, row: ChangeRequestRow, event: E, by: str, note: str = \"\", **kw: Any) -> S:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|306-306": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|311-311": [
   "    def ledgers(self, rows: Iterable[ChangeRequestRow]) -> dict[str, ApprovalLedger]:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|324-325": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|329-330": [
   "            for a in self.s.scalars(select(ApprovalRow).where(ApprovalRow.request_id.in_(list(ledgers)),",
   "                                                              ApprovalRow.decision == \"approve\").order_by(ApprovalRow.id)):"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|331-331": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|336-336": [
   "    def record_approval(self, row: ChangeRequestRow, who: Identity, comment: str, relayed_by: str | None,"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|342-342": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|347-347": [
   "    def record_rejection(self, row: ChangeRequestRow, who: Identity, comment: str, decided_for: str) -> None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|367-367": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|372-372": [
   "    def claim(self, worker_id: str, lease_seconds: int = 300) -> JobRow | None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|380-380": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|385-385": [
   "    def assert_lease(self, job_id: int, worker_id: str, generation: int) -> None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|439-439": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|444-444": [
   "    def record(self, actor: Identity, action: str, target: str, detail: Mapping[str, Any] | None = None) -> None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|443-443": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|448-448": [
   "    def recent(self, limit: int = 200) -> list[AuditEventRow]:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|451-451": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|456-456": [
   "    def get(self, name: str) -> dict[str, Any] | None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|455-455": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|460-460": [
   "    def value(self, name: str) -> dict[str, Any] | None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|461-461": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|466-466": [
   "    def set(self, name: str, value: Mapping[str, Any], by: str) -> None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|475-475": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|480-480": [
   "    def load(self, issuer: str) -> list[dict[str, Any]] | None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|480-480": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|485-485": [
   "    def save(self, issuer: str, keys: list[dict[str, Any]]) -> None:"
  ],
  "docs/16-data-model.md|cmapi/src/cmapi/core/identity/claims.py|67-72": [
--- a/docs/reviews/2026-12-02-rep/README.md
+++ b/docs/reviews/2026-12-02-rep/README.md
@@ -39,7 +39,7 @@
 counts in the window when its measure ends there: a lead time when it is synced, an approval turnaround when people approve
 it, a change failure when it is merged (DORA's change fail rate is "The ratio of deployments that require immediate
 intervention following a deployment", so the denominator is the deployments, merges here, of the window), the auto-approval
-rate when it is submitted. The monthly export uses the same function over a calendar month.
+rate when it is submitted. The shipped docs/17 formula also counts pre-merge failures. Those enter the numerator when they finish. The monthly export uses the same function over a calendar month.
 
 **D4. The approval turnaround is the time to people's decision, the request's `approved` event (#889).** `approved_at` moves on
 a `:retry` of a failed request: `(failed, retry) -> approved` (`core/lifecycle.py`) and `RequestRepo.move` sets `approved_at`
@@ -72,8 +72,7 @@
 "`ON CONFLICT DO UPDATE` guarantees an atomic `INSERT` or `UPDATE` outcome", <https://www.postgresql.org/docs/16/sql-insert.html>,
 read 2026-12-02). The rate follows Prometheus's `rate()`: "the per-second average rate of increase of the time series", and
 "Breaks in monotonicity (such as counter resets due to target restarts) are automatically adjusted for"
-(<https://prometheus.io/docs/prometheus/latest/querying/functions/>, read 2026-12-02): a counter that went down gives no rate
-from that pair. The table also gives #147's other components: the API reads the worker's row. Rejected: reading Prometheus
+(<https://prometheus.io/docs/prometheus/latest/querying/functions/>, read 2026-12-02): Prometheus adjusts the increase. cmapi deliberately reports a null rate for a pair spanning a reset. The table also gives #147's other components: the API reads the worker's row. Rejected: reading Prometheus
 from the API (docs/01 keeps the page and /metrics on one collector, and the API has no Prometheus client); a per-process memory
 of samples (it shows the answering process only). `cmapi-capacity` is not a process of this build (its jobs run in the
 worker), so it is listed in `absentComponents` with that reason.
````

```diff
--- a/cmapi/contract/openapi.json
+++ b/cmapi/contract/openapi.json
@@ -2652,7 +2652,7 @@
         "additionalProperties": false,
         "properties": {
           "approval": {
-            "description": "`auto:<policy>` when a policy approved it, else `people`",
+            "description": "`auto:<policy>` when a policy approved it, `none-required` when no approval was required, else `people`",
             "examples": [
               "auto:baseline-dev"
             ],
@@ -3895,7 +3895,7 @@
           "reason": {
             "description": "Why no process of it reports",
             "examples": [
-              "no worker process has sampled itself in the last 90 seconds"
+              "no fresh worker sample within three sampling intervals"
             ],
             "title": "Reason",
             "type": "string"
@@ -4625,7 +4625,7 @@
             "type": "array"
           },
           "components": {
-            "description": "Each process of the instance that sampled itself in the last 90 seconds, by component then pod, with its cgroup figures and rates",
+            "description": "Each process of the instance that sampled itself within three sampling intervals, by component then pod, with its cgroup figures and rates",
             "items": {
               "$ref": "#/components/schemas/KpiComponent"
             },
@@ -6313,7 +6313,7 @@
             "additionalProperties": {
               "type": "integer"
             },
-            "description": "The same, per approval: each policy, and `people`",
+            "description": "The same, per approval: each policy, `none-required`, and `people`",
             "examples": [
               {
                 "auto:baseline-dev": 9,
@@ -12392,7 +12392,7 @@
     },
     "/api/v1/admin/kpi": {
       "get": {
-        "description": "The KPIs tab's data (#147, #311). `components`: each api and worker process that sampled its own cgroup in the last 90\nseconds, with its memory and CPU against its limits, and its CPU rate and throttled share between its last two samples, 30\nseconds apart; `absentComponents` names a component that none reports, and why. `database`: the pool, connections and\nsize. `kpis`: one row for each KPI of docs/17-kpis.md, with its value over its `window` (the delivery KPIs over the 30\ndays of `window`), the number of records behind it, and the value against the target (`result`). A KPI that cmapi does\nnot compute, or that has nothing to measure, has a null value and `unavailableReason`, never 0.\n\n**Requires** `reports:read`.",
+        "description": "The KPIs tab's data (#147, #311). `components`: each api and worker process that sampled its own cgroup within three sampling\nintervals, with its memory and CPU against its limits, and its CPU rate and throttled share between its last two samples\n(30 seconds apart by default); `absentComponents` names a component that none reports, and why. `database`: the pool, connections and\nsize. `kpis`: one row for each KPI of docs/17-kpis.md, with its value over its `window` (the delivery KPIs over the 30\ndays of `window`), the number of records behind it, and the value against the target (`result`). A KPI that cmapi does\nnot compute, or that has nothing to measure, has a null value and `unavailableReason`, never 0.\n\n**Requires** `reports:read`.",
         "operationId": "admin_kpi",
         "responses": {
           "200": {
@@ -12402,7 +12402,7 @@
                   "absentComponents": [
                     {
                       "component": "worker",
-                      "reason": "no worker process has sampled itself in the last 90 seconds"
+                      "reason": "no fresh worker sample within three sampling intervals"
                     },
                     {
                       "component": "capacity",
@@ -12532,7 +12532,7 @@
                       "name": "Change failure rate",
                       "result": "on-target",
                       "samples": 1,
-                      "source": "database: failed, sync_failed or reverted requests over merged requests, merged in the window",
+                      "source": "database: failed, sync_failed or reverted requests over merges in the window, counting pre-merge failures when they finished",
                       "target": "under 5%",
                       "targetStatus": "proposed",
                       "threshold": {
--- a/cmapi/src/cmapi/contract/samples.json
+++ b/cmapi/src/cmapi/contract/samples.json
@@ -453,7 +453,7 @@
           "absentComponents": [
             {
               "component": "worker",
-              "reason": "no worker process has sampled itself in the last 90 seconds"
+              "reason": "no fresh worker sample within three sampling intervals"
             },
             {
               "component": "capacity",
@@ -583,7 +583,7 @@
               "name": "Change failure rate",
               "result": "on-target",
               "samples": 1,
-              "source": "database: failed, sync_failed or reverted requests over merged requests, merged in the window",
+              "source": "database: failed, sync_failed or reverted requests over merges in the window, counting pre-merge failures when they finished",
               "target": "under 5%",
               "targetStatus": "proposed",
               "threshold": {
--- a/cmapi/src/cmapi/core/component_samples.py
+++ b/cmapi/src/cmapi/core/component_samples.py
@@ -8,10 +8,10 @@
 loop): the new sample, and the one before it. A rate is the change of a cumulative cgroup counter between the two samples,
 divided by the seconds between them, as Prometheus's rate() is "the per-second average rate of increase of the time series in
 the range vector" (https://prometheus.io/docs/prometheus/latest/querying/functions/, read 2026-12-02). A counter that went
-down was reset (a container restart starts a new cgroup); like rate(), which says "Breaks in monotonicity (such as counter
-resets due to target restarts) are automatically adjusted for", the pair gives no rate then, and the next pair does.
+down indicates a reset. cmapi suppresses the interval that crosses it. Prometheus rate() adjusts for the reset and
+extrapolates over its range.
 
-A row older than STALE_SECONDS is a process that stopped: it is not shown. A row older than PRUNE_AFTER is deleted by the
+A row past its third missed sample is a process that stopped: it is not shown. A row older than PRUNE_AFTER is deleted by the
 next writer, so a pod that is gone leaves no row behind.
 """
 from __future__ import annotations
@@ -28,7 +28,6 @@
 from cmapi.core.observability import log
 
 SAMPLE_SECONDS = 30
-STALE_SECONDS = 3 * SAMPLE_SECONDS      # three missed samples: the process is gone or stuck
 PRUNE_AFTER = timedelta(hours=1)
 # The components of docs/01 ("component (api, worker, capacity)"). cmapi-capacity is not a process of this build: the
 # capacity jobs (capacity_snapshot, usage_sweep) run in the worker, docs/01's embedded mode.
@@ -42,14 +41,18 @@
     return socket.gethostname()
 
 
-def record(session: Any, component: str, pod: str, figures: Mapping[str, Any], at: datetime) -> None:
+def record(session: Any, component: str, pod: str, figures: Mapping[str, Any], at: datetime,
+           every: float = SAMPLE_SECONDS) -> None:
     """Writes this process's sample and keeps the one before it, in one statement; deletes rows that stopped long ago."""
-    stmt = insert(ComponentSampleRow).values(component=component, pod=pod, sampled_at=at, figures=dict(figures))
+    stmt = insert(ComponentSampleRow).values(component=component, pod=pod, sampled_at=at, figures=dict(figures),
+                                            stale_at=at + timedelta(seconds=3 * every))
     session.execute(stmt.on_conflict_do_update(
         index_elements=[ComponentSampleRow.component, ComponentSampleRow.pod],
         set_={"previous_at": ComponentSampleRow.sampled_at, "previous": ComponentSampleRow.figures,
-              "sampled_at": stmt.excluded.sampled_at, "figures": stmt.excluded.figures}))
-    session.execute(delete(ComponentSampleRow).where(ComponentSampleRow.sampled_at < at - PRUNE_AFTER))
+              "stale_at": stmt.excluded.stale_at, "sampled_at": stmt.excluded.sampled_at, "figures": stmt.excluded.figures},
+        where=stmt.excluded.sampled_at > ComponentSampleRow.sampled_at))
+    session.execute(delete(ComponentSampleRow).where(ComponentSampleRow.sampled_at < at - PRUNE_AFTER,
+                                                     ComponentSampleRow.stale_at < at))
 
 
 def _delta(now: Mapping[str, Any], before: Mapping[str, Any] | None, key: str) -> float | None:
@@ -66,7 +69,10 @@
     before it. Each rate is None when there is no earlier sample, the seconds between are 0, or a counter was reset."""
     seconds = (at - previous_at).total_seconds() if previous is not None and previous_at is not None else None
     cores = throttled = None
-    if seconds and seconds > 0:
+    counters = ("cpuUsageSeconds", "cpuPeriods", "cpuThrottledPeriods", "cpuThrottledSeconds")
+    reset = previous is not None and any(figures.get(k) is not None and previous.get(k) is not None
+                                         and figures[k] < previous[k] for k in counters)
+    if seconds and seconds > 0 and not reset:
         used = _delta(figures, previous, "cpuUsageSeconds")
         cores = used / seconds if used is not None else None
         periods = _delta(figures, previous, "cpuPeriods")
@@ -85,21 +91,24 @@
 
 def components(session: Any, now: datetime, own: tuple[str, str, Mapping[str, Any]] | None = None
                ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
-    """Every process that sampled itself within STALE_SECONDS, by component then pod, and each component of COMPONENTS that
+    """Every process that sampled itself within three of its sampling intervals, by component then pod, and each component of COMPONENTS that
     none reports, with why. `own` is (component, pod, figures read now) of the process that answers: it is shown with those
     figures, and no rate, only while it has no sample of its own stored (its sampler has not written yet, or is off)."""
     rows = list(session.scalars(select(ComponentSampleRow)
-                                .where(ComponentSampleRow.sampled_at >= now - timedelta(seconds=STALE_SECONDS))))
+                                .where(ComponentSampleRow.stale_at >= now)))
     out = [view(r.component, r.pod, r.figures, r.sampled_at, r.previous, r.previous_at) for r in rows]
     if own is not None and not any((v["component"], v["pod"]) == own[:2] for v in out):
         out.append(view(own[0], own[1], own[2], now, None, None))
     out.sort(key=lambda v: (COMPONENTS.index(v["component"]) if v["component"] in COMPONENTS else len(COMPONENTS),
                             v["component"], v["pod"]))
-    seen = {v["component"] for v in out}
-    absent = [{"component": c, "reason": NOT_DEPLOYED.get(c) or f"no {c} process has sampled itself in the last "
-                                                                f"{STALE_SECONDS} seconds"}
-              for c in COMPONENTS if c not in seen]
-    return out, absent
+    return out, absent_components(out)
+
+
+def absent_components(present: list[dict[str, Any]], *, database_unavailable: bool = False) -> list[dict[str, str]]:
+    seen = {r["component"] for r in present}
+    return [{"component": c, "reason": NOT_DEPLOYED.get(c) or
+             ("the database did not answer" if database_unavailable else f"no fresh {c} sample within three sampling intervals")}
+            for c in COMPONENTS if c not in seen]
 
 
 def highest(values: Iterable[float | None]) -> float | None:
@@ -120,7 +129,7 @@
     def sample(self) -> None:
         try:
             with self.db.session() as s:
-                record(s, self.component, self.pod, self.read(), datetime.now(timezone.utc))
+                record(s, self.component, self.pod, self.read(), datetime.now(timezone.utc), self.every)
         except Exception as exc:                                      # noqa: BLE001 - a measurement must not end the process
             log.warning("component_sample_failed", component=self.component, error=str(exc)[:200])
 
--- a/cmapi/src/cmapi/core/db/__init__.py
+++ b/cmapi/src/cmapi/core/db/__init__.py
@@ -84,7 +84,7 @@
             return str(exc)
 
 
-REQUIRED_REVISION = "0015"    # the Git webhook records its deliveries in 0015's webhook_deliveries (#783); 0014: decisions (#780)
+REQUIRED_REVISION = "0016"    # the KPI dashboard and export require both reporting tables
 
 
 FUTURE_REVISION = re.compile(r"([0-9]{4})(?:_[a-z0-9_]+)?")   # the repository's convention: four digits, counting up
--- a/cmapi/src/cmapi/core/db/migrations/versions/0016_component_samples_and_kpi_exports.py
+++ b/cmapi/src/cmapi/core/db/migrations/versions/0016_component_samples_and_kpi_exports.py
@@ -34,12 +34,14 @@
         "component_samples",
         sa.Column("component", sa.String(20), primary_key=True),
         sa.Column("pod", sa.String(253), primary_key=True),
+        sa.Column("stale_at", sa.DateTime(timezone=True), nullable=False),
         sa.Column("sampled_at", sa.DateTime(timezone=True), nullable=False),
         sa.Column("figures", JSONB, nullable=False),
         sa.Column("previous_at", sa.DateTime(timezone=True)),
         sa.Column("previous", JSONB),
         sa.CheckConstraint("(previous_at IS NULL) = (previous IS NULL)", name="ck_sample_previous"),
     )
+    op.create_index("ix_component_samples_stale_at", "component_samples", ["stale_at"])
     op.create_table(
         "kpi_exports",
         sa.Column("month", sa.Date, primary_key=True),
--- a/cmapi/src/cmapi/core/db/models.py
+++ b/cmapi/src/cmapi/core/db/models.py
@@ -422,6 +422,7 @@
     __table_args__ = (CheckConstraint("(previous_at IS NULL) = (previous IS NULL)", name="ck_sample_previous"),)
     component: Mapped[str] = mapped_column(String(20), primary_key=True)
     pod: Mapped[str] = mapped_column(String(253), primary_key=True)
+    stale_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
     sampled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
     figures: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)       # core/kpi.py cgroup_figures()
     previous_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
--- a/cmapi/src/cmapi/core/db/repo.py
+++ b/cmapi/src/cmapi/core/db/repo.py
@@ -108,12 +108,9 @@
                                                              ApprovalRow.decision == "approve")
                                    .order_by(ApprovalRow.id)))
 
-    def list(self, *, status: str | None = None, cluster_id: str | None = None, namespace: str | None = None,
-             requested_by: str | None = None, envs: Iterable[str] | None = None, open_: bool | None = None,
-             request_ids: Iterable[str] | None = None, limit: int = 5000) -> list[ChangeRequestRow]:
-        q = select(ChangeRequestRow)
-        if request_ids is not None:
-            q = q.where(ChangeRequestRow.request_id.in_(list(request_ids)))
+    def _list_query(self, *, status: str | None = None, cluster_id: str | None = None, namespace: str | None = None,
+                    requested_by: str | None = None, envs: Iterable[str] | None = None, open_: bool | None = None):
+        q = select(ChangeRequestRow).options(defer(ChangeRequestRow.plan))
         if open_ is not None:           # open: a state that still holds the namespace's lock (OPEN_STATES); closed: every other state
             q = q.where(ChangeRequestRow.status.in_(OPEN_STATES) if open_ else ChangeRequestRow.status.not_in(OPEN_STATES))
         if status:
@@ -126,17 +123,25 @@
             q = q.where(ChangeRequestRow.requester_username == requested_by)
         if envs is not None:
             q = q.where(ChangeRequestRow.env.in_(list(envs)))
-        # the plan holds every rendered file: load it only for the rows a page actually shows
-        return list(self.s.scalars(q.options(defer(ChangeRequestRow.plan)).order_by(ChangeRequestRow.created_at.desc()).limit(limit)))
-
-    def decisions_since(self, since: datetime) -> dict[str, datetime]:
-        """Each request whose approval decision was made at or after `since`, with its time: people's approval (the `approved`
-        event, written once when :approve meets the count), a policy's at the submit (`plan_auto_approved`), or a rejection.
-        A :retry that moves a failed request to approved again writes `retry`, not a decision (#304)."""
-        q = (select(RequestEventRow.request_id, func.min(RequestEventRow.at))
-             .where(RequestEventRow.event.in_(DECISION_EVENTS), RequestEventRow.at >= since)
-             .group_by(RequestEventRow.request_id))
-        return dict(self.s.execute(q).all())
+        return q
+
+    def list(self, *, limit: int = 5000, **filters: Any) -> list[ChangeRequestRow]:
+        query = self._list_query(**filters).order_by(ChangeRequestRow.created_at.desc())
+        return list(self.s.scalars(query.limit(limit)))
+
+    def decisions_since(self, since: datetime, until: datetime, *, search: str = "", limit: int = 5000,
+                        **filters: Any) -> list[tuple[ChangeRequestRow, datetime]]:
+        """Apply visibility, search and decision order before the request list's size cap."""
+        decision_at = func.max(RequestEventRow.at)
+        query = (self._list_query(**filters).add_columns(decision_at)
+                 .join(RequestEventRow, RequestEventRow.request_id == ChangeRequestRow.request_id)
+                 .where(RequestEventRow.event.in_(DECISION_EVENTS), RequestEventRow.at >= since, RequestEventRow.at <= until))
+        if search:
+            query = query.where(or_(*(column.icontains(search, autoescape=True) for column in
+                                      (ChangeRequestRow.request_id, ChangeRequestRow.namespace, ChangeRequestRow.cluster_id))))
+        query = (query.group_by(ChangeRequestRow.request_id)
+                 .order_by(decision_at.desc(), ChangeRequestRow.request_id).limit(limit))
+        return [(row, at) for row, at in self.s.execute(query)]
 
     def open_for(self, cluster_id: str, namespace: str) -> ChangeRequestRow | None:
         return self.s.scalars(select(ChangeRequestRow).where(ChangeRequestRow.cluster_id == cluster_id,
--- a/cmapi/src/cmapi/core/kpi.py
+++ b/cmapi/src/cmapi/core/kpi.py
@@ -17,7 +17,7 @@
 from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily
 from sqlalchemy import text
 
-from cmapi.core.component_samples import components, highest, pod_name, view
+from cmapi.core.component_samples import absent_components, components, highest, pod_name, view
 from cmapi.core.kpi_catalog import CATALOG, WINDOW_DAYS, row as kpi_row
 from cmapi.core.naming import reserved
 from cmapi.core.observability import log
@@ -56,8 +56,10 @@
             out["cpuUsageSeconds"] = int(kv["usage_usec"]) / 1e6
         if "nr_periods" in kv:
             out["cpuPeriods"] = int(kv["nr_periods"])
-            out["cpuThrottledPeriods"] = int(kv.get("nr_throttled", 0))
-            out["cpuThrottledSeconds"] = int(kv.get("throttled_usec", 0)) / 1e6
+        if "nr_throttled" in kv:
+            out["cpuThrottledPeriods"] = int(kv["nr_throttled"])
+        if "throttled_usec" in kv:
+            out["cpuThrottledSeconds"] = int(kv["throttled_usec"]) / 1e6
     return out
 
 
@@ -83,10 +85,10 @@
             g = GaugeMetricFamily("cmapi_process_cpu_limit_cores", "cgroup cpu.max", labels=labels)
             g.add_metric([f["component"]], f["cpuLimitCores"])
             yield g
-        if f["cpuPeriods"] is not None:
-            for name, key in (("cmapi_process_cpu_periods", "cpuPeriods"),
-                              ("cmapi_process_cpu_throttled_periods", "cpuThrottledPeriods"),
-                              ("cmapi_process_cpu_throttled_seconds", "cpuThrottledSeconds")):
+        for name, key in (("cmapi_process_cpu_periods", "cpuPeriods"),
+                          ("cmapi_process_cpu_throttled_periods", "cpuThrottledPeriods"),
+                          ("cmapi_process_cpu_throttled_seconds", "cpuThrottledSeconds")):
+            if f[key] is not None:
                 c = CounterMetricFamily(name, "cgroup cpu.stat", labels=labels)
                 c.add_metric([f["component"]], f[key])
                 yield c
@@ -229,7 +231,7 @@
 
     def ratio(numerator: str, denominator: str) -> tuple[float | None, int]:
         bottom = count(denominator)
-        return ((count(f"({denominator}) AND ({numerator})") / bottom) if bottom else None), bottom
+        return ((count(numerator) / bottom) if bottom else None), bottom
 
     def percentile(p: float, expression: str, where: str) -> tuple[float | None, int]:
         n = count(where)
@@ -247,22 +249,22 @@
     values = {
         "lead-time-auto-p90": (*percentile(0.9, OPEN_TO_SYNCED, f"{synced} AND {AUTO}"),
                                "database: submit to synced, requests that a policy approved, synced in the window"),
-        "lead-time-approved-p90": (*percentile(0.9, OPEN_TO_SYNCED, f"{synced} AND NOT coalesce({AUTO}, false)"),
+        "lead-time-approved-p90": (*percentile(0.9, OPEN_TO_SYNCED, f"{synced} AND requirement->>'auto' IS NULL"),
                                    "database: submit to synced, requests that people approved, synced in the window"),
         "approval-turnaround-p50": (*percentile(0.5, SUBMIT_TO_DECIDED, decided_by_people),
                                     "database: submit to people's approval, approved in the window"),
         "approval-turnaround-p90": (*percentile(0.9, SUBMIT_TO_DECIDED, decided_by_people),
                                     "database: submit to people's approval, approved in the window"),
-        "auto-approval-rate": (*ratio(AUTO, f"(({AUTO}) OR requirement->>'autoFallback' IS NOT NULL) AND {within('created_at')}"),
+        "auto-approval-rate": (*ratio(f"({AUTO}) AND {within('created_at')}", f"(({AUTO}) OR requirement->>'autoFallback' IS NOT NULL) AND {within('created_at')}"),
                                "database: requests that a policy approved over requests that matched a policy, submitted "
                                "in the window"),
-        "self-service-rate": (*ratio(without_platform, f"{synced} AND {slot_known}"),
+        "self-service-rate": (*ratio(f"{synced} AND {slot_known} AND {without_platform}", f"{synced} AND {slot_known}"),
                               f"database: synced requests with no approval that counted for {platform_group}, over synced "
                               "requests, synced in the window"),
-        "change-failure-rate": (*ratio("status IN ('failed', 'sync_failed', 'reverted')",
+        "change-failure-rate": (*ratio(f"status IN ('failed', 'sync_failed', 'reverted') AND {within('coalesce(merged_at, finished_at)')}",
                                        f"merged_at IS NOT NULL AND {within('merged_at')}"),
-                                "database: failed, sync_failed or reverted requests over merged requests, merged in the "
-                                "window"),
+                                "database: failed, sync_failed or reverted requests over merges in the window, counting "
+                                "pre-merge failures when they finished"),
     }
     return [kpi_row(kpi_id, value, source, samples=n) for kpi_id, (value, n, source) in values.items()]
 
@@ -282,6 +284,7 @@
     absent: list[dict[str, str]] = []
     try:
         with ctx.db.session() as s:
+            s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
             for r in database_kpis(s, ctx.cfg.approvals.defaults["group"], since, now):
                 rows[r["id"]] = r
             comps, absent = components(s, now, own=(COMPONENT, pod_name(), cgroup_figures()))
@@ -302,7 +305,8 @@
         log.warning("kpi_database_unavailable", error=str(exc)[:200])
         rows.clear()
         unread = "the database did not answer"
-        comps, absent = [_own_now()], []
+        comps = [_own_now()]
+        absent = absent_components(comps, database_unavailable=True)
     coverage, counted = managed_coverage(ctx.registry, ctx.pipeline.reserved)
     rows["managed-coverage"] = kpi_row(
         "managed-coverage", coverage, "watch caches: managed namespaces over managed and unmanaged ones (cmapi_namespaces)",
--- a/cmapi/src/cmapi/core/kpi_export.py
+++ b/cmapi/src/cmapi/core/kpi_export.py
@@ -14,6 +14,7 @@
 from __future__ import annotations
 
 from datetime import date, datetime, time, timedelta, timezone
+from statistics import median
 from typing import Any, Iterable
 
 from sqlalchemy import func, or_, select
@@ -43,7 +44,8 @@
 def scopes(session: Any, since: datetime, until: datetime) -> tuple[list[str], list[str]]:
     """The clusters and teams that a request of the month names: submitted before its end and not finished before its start."""
     alive = (ChangeRequestRow.created_at < until) & or_(ChangeRequestRow.finished_at.is_(None),
-                                                        ChangeRequestRow.finished_at >= since)
+                                                        ChangeRequestRow.finished_at >= since,
+                                                        (ChangeRequestRow.merged_at >= since) & (ChangeRequestRow.merged_at < until))
     clusters = sorted(session.scalars(select(ChangeRequestRow.cluster_id).where(alive).distinct()))
     teams = sorted(t for t in session.scalars(select(ChangeRequestRow.team).where(alive, ChangeRequestRow.team.is_not(None))
                                               .distinct()) if t)
@@ -73,10 +75,14 @@
     unit = BY_ID["quota-efficiency"].unit
     out.append({"month": month, "kpi_id": "quota-efficiency", "scope": "instance", "scope_value": "",
                 "value": efficiency.median, "unit": unit, "samples": len(efficiency.measured)})
-    for cid in sorted({r["clusterId"] for r in efficiency.rows}):
-        per = quota_efficiency(session, environment_of, served, cluster_id=cid, **within)
+    by_cluster: dict[str, list[float]] = {}
+    for row in efficiency.rows:
+        values = by_cluster.setdefault(row["clusterId"], [])
+        if row["efficiency"] is not None:
+            values.append(row["efficiency"])
+    for cid, values in sorted(by_cluster.items()):
         out.append({"month": month, "kpi_id": "quota-efficiency", "scope": "cluster", "scope_value": cid,
-                    "value": per.median, "unit": unit, "samples": len(per.measured)})
+                    "value": median(values) if values else None, "unit": unit, "samples": len(values)})
     return out
 
 
@@ -86,8 +92,8 @@
 
 def store(session: Any, rows: list[dict[str, Any]]) -> int:
     """Inserts the rows; a row that an earlier run wrote stays as it is. Returns how many were written."""
-    if not rows:
-        return 0
-    result = session.execute(insert(KpiExportRow).values(rows).on_conflict_do_nothing(
-        index_elements=[KpiExportRow.month, KpiExportRow.kpi_id, KpiExportRow.scope, KpiExportRow.scope_value]))
-    return result.rowcount or 0
+    written = 0
+    for start in range(0, len(rows), 1000):
+        result = session.execute(insert(KpiExportRow).values(rows[start:start + 1000]).on_conflict_do_nothing())
+        written += result.rowcount
+    return written
--- a/cmapi/src/cmapi/core/reports.py
+++ b/cmapi/src/cmapi/core/reports.py
@@ -60,7 +60,7 @@
     for rid, cid, ns, env, team, tier, by, requirement, created, finished in session.execute(q):
         auto = (requirement or {}).get("auto")
         out.append({"requestId": rid, "clusterId": cid, "namespace": ns, "environment": env, "team": team, "tier": tier,
-                    "requestedBy": by, "approval": auto if isinstance(auto, str) and auto.startswith("auto:") else "people",
+                    "requestedBy": by, "approval": auto or "people",
                     "submittedAt": created, "createdAt": finished,
                     "leadTimeSeconds": (finished - created).total_seconds()})
     return out
@@ -128,16 +128,15 @@
     CPU and memory: the resource it uses most of its quota for, as the quota list's severity takes a namespace's highest use
     (core/listquery.py `severity`). A namespace with no quota or no usage figure is listed and not measured, never 0.
 
-    `environment_of` maps a cluster to its environment now (the registry); a cluster the registry no longer has keeps the
-    environment its sweep recorded."""
+    Use the environment of the stored sweep. For a registered cluster also require access to its current environment."""
     wanted = set(envs)
     out: list[dict[str, Any]] = []
     measured: list[float] = []
     for (cid, ns), (day, evidence) in sorted(latest_sweep_figures(session, until, since).items()):
         if cluster_id and cid != cluster_id:
             continue
-        env = environment_of.get(cid) or next((e.get("environment") for e in evidence.values()), None)
-        if env not in wanted:
+        env = next((e["environment"] for e in evidence.values() if e.get("environment")), None)
+        if env not in wanted or environment_of.get(cid, env) not in wanted:
             continue
         per = {r: _ratio(evidence.get(r) or {}) for r in RESOURCES}
         ratios = [per[r]["ratio"] for r in RESOURCES if per[r]["ratio"] is not None]
--- a/cmapi/src/cmapi/jobs/kpi_export.py
+++ b/cmapi/src/cmapi/jobs/kpi_export.py
@@ -5,6 +5,7 @@
 
 from datetime import datetime, timezone
 
+from sqlalchemy import text
 from sqlalchemy.orm import Session
 
 from cmapi.core.context import AppContext
@@ -19,8 +20,10 @@
 def kpi_export(ctx: AppContext, s: Session, job: JobRow) -> None:
     month = last_complete_month(datetime.now(timezone.utc))
     if not exported(s, month):
-        rows = compute(s, month, ctx.cfg.approvals.defaults["group"],
-                       {cid: st.environment for cid, st in ctx.registry.clusters.items()}, ctx.cfg.allowed_environments)
+        with ctx.db.session() as snapshot:
+            snapshot.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
+            rows = compute(snapshot, month, ctx.cfg.approvals.defaults["group"],
+                           {cid: st.environment for cid, st in ctx.registry.clusters.items()}, ctx.cfg.allowed_environments)
         log.info("kpi_export", month=month.isoformat(), rows=store(s, rows))
     jobs = JobRepo(s)
     jobs.done(job)
--- a/cmapi/src/cmapi/plugins/reports/router.py
+++ b/cmapi/src/cmapi/plugins/reports/router.py
@@ -61,7 +61,7 @@
     team: str | None = Field(description="The team the request named", examples=["payments"])
     tier: str | None = Field(description="The tier it was created with", examples=["small"])
     requested_by: str = Field(description="The username that asked", examples=["ola"])
-    approval: str = Field(description="`auto:<policy>` when a policy approved it, else `people`", examples=["auto:baseline-dev"])
+    approval: str = Field(description="`auto:<policy>` when a policy approved it, `none-required` when no approval was required, else `people`", examples=["auto:baseline-dev"])
     submitted_at: datetime = Field(description="When the request was submitted", examples=["2026-11-05T10:00:00Z"])
     created_at: datetime = Field(description="When the request reached `synced`: the namespace exists from then",
                                  examples=["2026-11-05T10:04:12Z"])
@@ -77,7 +77,7 @@
     by_environment: dict[str, int] = Field(description="The same, per environment", examples=[{"dev": 9, "rnd": 3}])
     by_team: dict[str, int] = Field(description="The same, per team; `\"\"` for a request with no team",
                                     examples=[{"payments": 7, "ledger": 5}])
-    by_approval: dict[str, int] = Field(description="The same, per approval: each policy, and `people`",
+    by_approval: dict[str, int] = Field(description="The same, per approval: each policy, `none-required`, and `people`",
                                         examples=[{"auto:baseline-dev": 9, "people": 3}])
     items: list[CreatedNamespace] = Field(description="One page of the namespaces, newest first")
     page: PageInfo = Field(description="Paging")
@@ -103,7 +103,7 @@
     since = until - timedelta(days=days)
     with c.db.session() as s:
         rows = created_namespaces(s, since, until, _envs(c, who), cluster_id)
-    paging = [{**r, "name": r["namespace"], "_at": r["createdAt"].timestamp()} for r in rows]
+    paging = [{**r, "name": r["requestId"], "_at": r["createdAt"].timestamp()} for r in rows]
     page = Lister(c.lister.secret, NEWEST).page(paging, ListQuery(sort="newest", limit=limit, cursor=cursor, context={
         "createdSince": created_since, "clusterId": cluster_id or ""}))
     for item in page["items"]:
@@ -228,9 +228,10 @@
     design's D1, with adoption.yaml's exclusions and the folders of Git), read from the cluster's watch cache rather than a
     list call per cluster. A cluster whose namespaces are not listed is reported with `measured` false and why, never as a
     cluster with no namespace."""
-    if cluster_id is not None:
-        c.registry.get(cluster_id)                           # 404 cluster-not-found
-    rows = unmanaged_namespaces(c, _envs(c, who))
+    envs = _envs(c, who)
+    if cluster_id is not None and c.registry.get(cluster_id).environment not in envs:
+        raise Problem(404, "cluster-not-found", f"Unknown cluster {cluster_id}")
+    rows = unmanaged_namespaces(c, envs)
     return {"clusters": [r for r in rows if cluster_id is None or r["clusterId"] == cluster_id]}
 
 
@@ -274,7 +275,7 @@
     wanted: date | None = None
     if month is not None:
         m = MONTH.fullmatch(month)
-        if m is None:
+        if m is None or int(m[1]) == 0:
             raise Problem.unprocessable("validation-failed", f"month is YYYY-MM, not {month!r}")
         wanted = date(int(m[1]), int(m[2]), 1)
     with c.db.session() as s:
--- a/cmapi/src/cmapi/routers/admin.py
+++ b/cmapi/src/cmapi/routers/admin.py
@@ -127,7 +127,7 @@
 
 class KpiAbsentComponent(Api):
     component: str = Field(description="`api`, `worker` or `capacity`", examples=["capacity"])
-    reason: str = Field(description="Why no process of it reports", examples=["no worker process has sampled itself in the last 90 seconds"])
+    reason: str = Field(description="Why no process of it reports", examples=["no fresh worker sample within three sampling intervals"])
 
 
 class KpiDatabase(Api):
@@ -151,8 +151,8 @@
     window: KpiWindow = Field(description="The window of each KPI whose `window` is `30d`")
     thresholds: dict[str, float] = Field(description="The limit of each watch rule, as a percent or as hours",
                                          examples=[{"memoryPercent": 80, "cpuPercent": 80}])
-    components: list[KpiComponent] = Field(description="Each process of the instance that sampled itself in the last 90 "
-                                                       "seconds, by component then pod, with its cgroup figures and rates")
+    components: list[KpiComponent] = Field(description="Each process of the instance that sampled itself within three sampling intervals, "
+                                                       "by component then pod, with its cgroup figures and rates")
     absent_components: list[KpiAbsentComponent] = Field(description="Each component with no process in `components`, and why")
     database: KpiDatabase = Field(description="Pool, connections and size. A null value means not measured")
     kpis: list[KpiRow] = Field(description="One row for each KPI of docs/17-kpis.md, in its order: measured, or null with "
@@ -276,9 +276,9 @@
                      "row for each KPI of docs/17 with its result against the target; a figure not measured is null.",
              permission="reports:read", response_model=KpiView)
 def kpi(who: Identity = Depends(require("reports:read")), c: AppContext = Depends(ctx)) -> dict:
-    """The KPIs tab's data (#147, #311). `components`: each api and worker process that sampled its own cgroup in the last 90
-    seconds, with its memory and CPU against its limits, and its CPU rate and throttled share between its last two samples, 30
-    seconds apart; `absentComponents` names a component that none reports, and why. `database`: the pool, connections and
+    """The KPIs tab's data (#147, #311). `components`: each api and worker process that sampled its own cgroup within three sampling
+    intervals, with its memory and CPU against its limits, and its CPU rate and throttled share between its last two samples
+    (30 seconds apart by default); `absentComponents` names a component that none reports, and why. `database`: the pool, connections and
     size. `kpis`: one row for each KPI of docs/17-kpis.md, with its value over its `window` (the delivery KPIs over the 30
     days of `window`), the number of records behind it, and the value against the target (`result`). A KPI that cmapi does
     not compute, or that has nothing to measure, has a null value and `unavailableReason`, never 0."""
--- a/cmapi/src/cmapi/routers/requests.py
+++ b/cmapi/src/cmapi/routers/requests.py
@@ -77,12 +77,11 @@
         if approver == "me":
             raise Problem.unprocessable("validation-failed", "approver=me lists pending requests and decidedSince decided ones: "
                                                              "send one of them")
-        since = datetime.now(timezone.utc) - timedelta(days=window_days(decided_since, "decidedSince"))
+        until = datetime.now(timezone.utc)
+        since = until - timedelta(days=window_days(decided_since, "decidedSince"))
     with c.db.session() as s:
         repo = RequestRepo(s)
         envs, wanted, ledgers = _visible_envs(c, who), status, None
-        if decided_since is not None:
-            decided = repo.decisions_since(since)
         if approver == "me":
             # :approve's checks of the caller alone (decider_refusal) decide whole environments before anything is read, and
             # the query keeps only the pending requests there, so the 5000-row window holds candidates only (#851).
@@ -92,9 +91,15 @@
             if status and status != S.PENDING_APPROVAL.value:
                 envs = set()                # only a pending request can be approved, so another status lists none
             wanted = S.PENDING_APPROVAL.value
-        rows = repo.list(status=wanted, cluster_id=cluster_id, requested_by=requested_by, envs=envs,
-                         open_=None if state is None else state == "open", request_ids=None if decided is None else decided)
-        if q:
+        filters = dict(status=wanted, cluster_id=cluster_id, requested_by=requested_by, envs=envs,
+                       open_=None if state is None else state == "open")
+        if decided_since is not None:
+            matches = repo.decisions_since(since, until, search=q, **filters)
+            rows = [row for row, _ in matches]
+            decided = {row.request_id: at for row, at in matches}
+        else:
+            rows = repo.list(**filters)
+        if q and decided is None:
             t = q.lower()
             rows = [r for r in rows if t in r.request_id.lower() or t in r.namespace.lower() or t in r.cluster_id.lower()]
         if approver == "me":
--- a/cmapi/tests/service/test_component_samples_147.py
+++ b/cmapi/tests/service/test_component_samples_147.py
@@ -33,8 +33,7 @@
 
 
 def test_a_reset_counter_gives_no_rate_and_a_stopped_process_is_not_shown(world):
-    """A container restart starts a new cgroup, so usage goes down: no rate from that pair, as Prometheus's rate() adjusts for a
-    reset. A process with no sample in 90 seconds is gone: it is not shown, and its component is absent."""
+    """A container restart starts a new cgroup, so usage goes down: no rate from that pair, under cmapi's reset policy. A process with no sample in 90 seconds is gone: it is not shown, and its component is absent."""
     client, ctx, git, kube, validator, keys = world
     with ctx.db.session() as s:
         record(s, "worker", "cmapi-worker-1", figures(500.0, 9000, 90), T0)
@@ -85,3 +84,32 @@
         def session(self):
             raise RuntimeError("database away")
     Sampler(Broken(), "api", lambda: figures(1.0, 1, 0), pod="x").sample()       # logged, not raised
+
+
+def test_late_or_duplicate_samples_cannot_rewind_the_pair(world):
+    _, ctx, *_ = world
+    with ctx.db.session() as s:
+        for seconds, usage in ((0, 8), (30, 14), (10, 9), (30, 99)):
+            record(s, "worker", "a", figures(usage, 100, 1), T0 + timedelta(seconds=seconds))
+        [worker], _ = components(s, T0 + timedelta(seconds=31))
+    assert worker["intervalSeconds"] == 30 and worker["cpuCores"] == pytest.approx(0.2)
+
+
+def test_read_and_prune_follow_the_writers_configured_interval(world):
+    _, ctx, *_ = world
+    with ctx.db.session() as s:
+        record(s, "worker", "slow", figures(1, 100, 1), T0, every=7200)
+        now = T0 + timedelta(hours=1, seconds=1)
+        record(s, "api", "fast", figures(2, 100, 1), now)
+        present, _ = components(s, now)
+        assert {r["pod"] for r in present} == {"fast", "slow"}
+        assert components(s, T0 + timedelta(hours=6, seconds=1))[0] == []
+
+
+def test_a_reset_invalidates_all_cpu_deltas_from_that_cgroup(world):
+    _, ctx, *_ = world
+    with ctx.db.session() as s:
+        record(s, "worker", "a", figures(100, 1000, 5), T0)
+        record(s, "worker", "a", figures(1, 1100, 8), T0 + timedelta(seconds=30))
+        [worker], _ = components(s, T0 + timedelta(seconds=31))
+    assert worker["cpuCores"] is None and worker["cpuThrottledRatio"] is None
--- a/cmapi/tests/service/test_kpis.py
+++ b/cmapi/tests/service/test_kpis.py
@@ -169,4 +169,69 @@
         s.execute(text("UPDATE change_requests SET approved_at = created_at + interval '25 hours' WHERE request_id = :r"),
                   {"r": human["requestId"]})
     k = kpis(client, keys)
-    assert k["approval-turnaround-p50"]["value"] == pytest.approx(3600, abs=1), "the retry's time is not approval turnaround"
+    for key in ("approval-turnaround-p50", "approval-turnaround-p90"):
+        assert k[key]["value"] == pytest.approx(3600, abs=1), "the retry's time is not approval turnaround"
+
+
+def test_missing_throttling_fields_are_unavailable(tmp_path, monkeypatch):
+    monkeypatch.setattr(kpi_mod, "CGROUP", tmp_path)
+    (tmp_path / "cpu.stat").write_text("usage_usec 1000\nnr_periods 10\n")
+    figures = kpi_mod.cgroup_figures()
+    assert figures["cpuThrottledPeriods"] is None and figures["cpuThrottledSeconds"] is None
+    assert not any("throttled" in metric.name for metric in kpi_mod.CgroupCollector().collect())
+
+
+def test_no_approval_required_is_neither_people_nor_an_approval_policy(world):
+    client, ctx, _, _, _, keys = world
+    req = create(client, keys, "payments-dev")
+    run_jobs(ctx)
+    with ctx.db.session() as s:
+        s.execute(text("""UPDATE change_requests SET requirement=jsonb_set(requirement, '{auto}', '"none-required"')
+                          WHERE request_id=:r"""), {"r": req["requestId"]})
+    rows = kpis(client, keys)
+    for name in ("lead-time-auto-p90", "lead-time-approved-p90"):
+        assert rows[name]["samples"] == 0 and rows[name]["value"] is None
+    report = client.get("/api/v1/reports/namespaces", headers=auth(keys, "opal", **OPAL)).json()
+    assert report["byApproval"] == {"none-required": 1}
+
+
+def test_database_outage_accounts_for_all_components(world, monkeypatch):
+    _, ctx, *_ = world
+    def offline():
+        raise RuntimeError("offline")
+    monkeypatch.setattr(ctx.db, "session", offline)
+    body = kpi_mod.kpi_report(ctx)
+    assert {item["component"] for item in body["absentComponents"]} == {"worker", "capacity"}
+    assert all(item["reason"] for item in body["absentComponents"])
+
+
+def test_failure_before_merge_counts_against_the_windows_merges(world):
+    client, ctx, _, _, _, keys = world
+    create(client, keys, "payments-dev")
+    run_jobs(ctx)
+    failed = create(client, keys, "orders-dev")
+    with ctx.db.session() as s:
+        s.execute(text("""UPDATE change_requests SET status='failed', finished_at=now()
+                          WHERE request_id=:rid"""), {"rid": failed["requestId"]})
+    k = kpis(client, keys)["change-failure-rate"]
+    assert (k["samples"], k["value"]) == (1, 1.0)
+
+
+def test_approval_window_uses_decision_time_including_only_the_lower_boundary(world):
+    from datetime import datetime, timedelta, timezone
+    client, ctx, _, _, _, keys = world
+    until = datetime(2026, 12, 1, tzinfo=timezone.utc)
+    since = until - timedelta(days=30)
+    req = create(client, keys, "ledger-dev", tier="large")
+    assert client.post(f"/api/v1/requests/{req['requestId']}:approve", json={},
+                       headers=auth(keys, "amy", **AMY)).status_code == 200
+    with ctx.db.session() as s:
+        for at, expected in ((since, 1), (until, 0), (since - timedelta(seconds=1), 0)):
+            s.execute(text("UPDATE change_requests SET created_at=:submitted WHERE request_id=:rid"),
+                      {"submitted": at - timedelta(hours=1), "rid": req["requestId"]})
+            s.execute(text("UPDATE request_events SET at=:at WHERE request_id=:rid AND event='approved'"),
+                      {"at": at, "rid": req["requestId"]})
+            rows = kpi_mod.database_kpis(s, ctx.cfg.approvals.defaults["group"], since, until)
+            for row in rows:
+                if row["id"].startswith("approval-turnaround"):
+                    assert row["samples"] == expected and row["value"] == (3600 if expected else None)
--- a/cmapi/tests/service/test_recently_decided_304.py
+++ b/cmapi/tests/service/test_recently_decided_304.py
@@ -63,3 +63,23 @@
     for query in ("decidedSince=7", "decidedSince=0d", "decidedSince=7d&approver=me"):
         r = client.get(f"/api/v1/requests?{query}", headers=auth(keys, "opal", **OPAL))
         assert r.status_code == 422 and r.json()["code"] == "validation-failed", query
+
+
+def test_decision_window_and_order_are_applied_before_the_repository_cap(world):
+    from datetime import datetime, timezone, timedelta
+    from cmapi.core.db.repo import RequestRepo
+    client, ctx, _, _, _, keys = world
+    earlier = create(client, keys, "payments-dev")
+    later = create(client, keys, "orders-dev")
+    now = datetime.now(timezone.utc)
+    with ctx.db.session() as s:
+        s.execute(text("UPDATE request_events SET at = :at WHERE request_id = :rid"),
+                  {"at": now + timedelta(days=1), "rid": later["requestId"]})
+    assert decided(client, keys) == [earlier["requestId"]]
+    with ctx.db.session() as s:
+        s.execute(text("UPDATE request_events SET at = :at WHERE request_id = :rid"),
+                  {"at": now - timedelta(hours=1), "rid": later["requestId"]})
+        repo = RequestRepo(s)
+        since = now - timedelta(days=7)
+        assert not repo.decisions_since(since, now, envs=["rnd"], limit=1)
+        assert [r.request_id for r, _ in repo.decisions_since(since, now, envs=["dev"], limit=1)] == [earlier["requestId"]]
--- a/cmapi/tests/service/test_reports_27.py
+++ b/cmapi/tests/service/test_reports_27.py
@@ -92,7 +92,7 @@
     for f in test_config.iterdir():
         (config / f.name).write_text(f.read_text())
     (config / "authz-roles.yaml").write_text((config / "authz-roles.yaml").read_text().replace(
-        "roles:\n", "roles:\n  cmapi-reports-rnd:\n    permissions: [reports:read]\n    environments: [rnd]\n", 1))
+        "roles:\n", "roles:\n  cmapi-reports-rnd:\n    permissions: [reports:read, requests:read]\n    environments: [rnd]\n", 1))
     with build_world(config, keys, monkeypatch) as (client, ctx, git, kube, validator, keys):
         create(client, keys, "payments-dev")
         run_jobs(ctx)
@@ -100,6 +100,15 @@
         assert get(client, keys, "/api/v1/reports/namespaces", "rina", rnd_only).json()["total"] == 0
         assert get(client, keys, "/api/v1/reports/namespaces").json()["total"] == 1
         assert get(client, keys, "/api/v1/reports/unmanaged-namespaces", "rina", rnd_only).json()["clusters"] == []
+
+        visible = get(client, keys, "/api/v1/requests?decidedSince=7d", "rina", rnd_only)
+        assert visible.status_code == 200 and visible.json()["page"]["total"] == 0
+        # The archive and dashboard both contain indivisible instance totals.
+        for path in ("/api/v1/reports/kpis", "/api/v1/admin/kpi"):
+            response = get(client, keys, path, "rina", rnd_only)
+            assert response.status_code == 200, response.text
+        hidden = get(client, keys, "/api/v1/reports/unmanaged-namespaces?clusterId=CRC", "rina", rnd_only)
+        assert hidden.status_code == 404 and hidden.json()["code"] == "cluster-not-found"
 
 
 # ------------------------------------------------------------------------------------------------- quota efficiency
@@ -250,6 +259,7 @@
     assert served == again
     assert body["items"][0]["scope"] == "instance" and body["items"][-1]["scope"] == "team"
     assert get(client, keys, "/api/v1/reports/kpis?month=1999-01").json()["code"] == "object-not-found"
+    assert get(client, keys, "/api/v1/reports/kpis?month=0000-01").status_code == 422
     assert get(client, keys, "/api/v1/reports/kpis?month=2026-13").json()["code"] == "validation-failed"
 
 
@@ -272,3 +282,92 @@
         if not due:
             JobRepo(s).enqueue(kind, delay=0, payload={"every": 86400})
     return run_jobs(ctx).count(kind)
+
+
+def test_reports_require_the_reporting_schema():
+    from cmapi.core.db import older_than_required
+    assert older_than_required("0015")
+
+
+def test_quota_history_keeps_the_environment_that_owned_the_measurement(world):
+    from cmapi.core.reports import quota_efficiency
+
+    _, ctx, *_ = world
+    seed_sweep(ctx, date(2026, 11, 1), {"old-dev": {"cpu": (1, 2)}})
+    with ctx.db.session() as s:
+        for allowed in (["dev"], ["rnd"]):
+            assert not quota_efficiency(s, {"CRC": "rnd"}, allowed).rows
+        rows = quota_efficiency(s, {"CRC": "rnd"}, ["dev", "rnd"]).rows
+        assert [(r["namespace"], r["environment"]) for r in rows] == [("old-dev", "dev")]
+
+
+def test_recreated_namespace_has_two_distinct_cursor_keys(world):
+    client, ctx, _, _, _, keys = world
+    for name in ("a-dev", "b-dev"):
+        create(client, keys, name)
+        run_jobs(ctx)
+    with ctx.db.session() as s:
+        s.execute(text("UPDATE change_requests SET namespace='a-dev', finished_at=now()"))
+    first = get(client, keys, "/api/v1/reports/namespaces?limit=1").json()
+    second = get(client, keys, "/api/v1/reports/namespaces?limit=1&cursor=" + first["page"]["nextCursor"]).json()
+    assert len({row["requestId"] for page in (first, second) for row in page["items"]}) == 2
+
+
+def test_snapshot_is_consistent_across_metrics_and_export_scopes(world, monkeypatch):
+    import importlib
+    from cmapi.core import kpi
+
+    client, ctx, _, _, _, keys = world
+    job = importlib.import_module("cmapi.jobs.kpi_export")
+    observed = []
+    def observe(fn):
+        def wrapped(s, *args, **kwargs):
+            observed.append(s.scalar(text("SHOW transaction_isolation")))
+            return fn(s, *args, **kwargs)
+        return wrapped
+
+    monkeypatch.setattr(kpi, "database_kpis", observe(kpi.database_kpis))
+    monkeypatch.setattr(job, "compute", observe(job.compute))
+    assert get(client, keys, "/api/v1/admin/kpi").status_code == 200
+    assert run_jobs_of(ctx, "kpi_export") == 1
+    assert observed == ["repeatable read", "repeatable read"]
+
+
+def test_large_export_can_be_stored_and_replayed(world):
+    from cmapi.core.kpi_export import store
+    _, ctx, *_ = world
+    rows = [dict(month=date(2026, 1, 1), kpi_id="self-service-rate", scope="team",
+                 scope_value=str(i), value=None, unit="ratio", samples=0) for i in range(10000)]
+    with ctx.db.session() as s:
+        assert store(s, rows) == len(rows)
+        assert store(s, rows) == 0
+
+
+def test_retry_merged_this_month_has_cluster_and_team_export_rows(world):
+    client, ctx, _, _, _, keys = world
+    req = create(client, keys, "payments-dev")
+    run_jobs(ctx)
+    month = date(2026, 11, 1)
+    since, _ = month_bounds(month)
+    with ctx.db.session() as s:
+        # A failed request was retried and merged. The old finished_at stays until sync.
+        s.execute(text("""UPDATE change_requests SET status='merged', created_at=:old,
+                          finished_at=:old, merged_at=:merged WHERE request_id=:rid"""),
+                  {"old": since - timedelta(days=2), "merged": since + timedelta(days=1), "rid": req["requestId"]})
+        rows = compute(s, month, ctx.cfg.approvals.defaults["group"], {"CRC": "dev"}, ["dev"])
+    assert {(r["scope"], r["scope_value"]) for r in rows
+            if r["kpi_id"] == "change-failure-rate" and r["samples"] == 1} == {
+                ("instance", ""), ("cluster", "CRC"), ("team", "payments")}
+
+
+def test_two_namespaces_with_multiple_verdicts_contribute_two_values_to_the_median(world):
+    from cmapi.core.reports import quota_efficiency
+    _, ctx, *_ = world
+    day = date(2026, 11, 20)
+    seed_sweep(ctx, day, {"a-dev": {"cpu": (0, 10)}, "b-dev": {"cpu": (8, 10)}})
+    with ctx.db.session() as s:
+        s.add(NamespaceVerdictRow(cluster_id="CRC", namespace="a-dev", day=day, resource="cpu",
+                                  verdict="idle", kind="waste", evidence={"environment": "dev", "peak": 0, "quota": 10}))
+        s.flush()
+        eff = quota_efficiency(s, {"CRC": "dev"}, ["dev"])
+        assert len(eff.rows) == 2 and eff.measured == [0, 0.8] and eff.median == pytest.approx(0.4)
--- a/cmapi-portal-ui/src/api/schema.generated.ts
+++ b/cmapi-portal-ui/src/api/schema.generated.ts
@@ -125,9 +125,9 @@
         };
         /**
          * Get system KPIs
-         * @description The KPIs tab's data (#147, #311). `components`: each api and worker process that sampled its own cgroup in the last 90
-         *     seconds, with its memory and CPU against its limits, and its CPU rate and throttled share between its last two samples, 30
-         *     seconds apart; `absentComponents` names a component that none reports, and why. `database`: the pool, connections and
+         * @description The KPIs tab's data (#147, #311). `components`: each api and worker process that sampled its own cgroup within three sampling
+         *     intervals, with its memory and CPU against its limits, and its CPU rate and throttled share between its last two samples
+         *     (30 seconds apart by default); `absentComponents` names a component that none reports, and why. `database`: the pool, connections and
          *     size. `kpis`: one row for each KPI of docs/17-kpis.md, with its value over its `window` (the delivery KPIs over the 30
          *     days of `window`), the number of records behind it, and the value against the target (`result`). A KPI that cmapi does
          *     not compute, or that has nothing to measure, has a null value and `unavailableReason`, never 0.
@@ -2635,7 +2635,7 @@
         CreatedNamespace: {
             /**
              * Approval
-             * @description `auto:<policy>` when a policy approved it, else `people`
+             * @description `auto:<policy>` when a policy approved it, `none-required` when no approval was required, else `people`
              * @example auto:baseline-dev
              */
             approval: string;
@@ -3276,7 +3276,7 @@
             /**
              * Reason
              * @description Why no process of it reports
-             * @example no worker process has sampled itself in the last 90 seconds
+             * @example no fresh worker sample within three sampling intervals
              */
             reason: string;
         };
@@ -3605,7 +3605,7 @@
             absentComponents: components["schemas"]["KpiAbsentComponent"][];
             /**
              * Components
-             * @description Each process of the instance that sampled itself in the last 90 seconds, by component then pod, with its cgroup figures and rates
+             * @description Each process of the instance that sampled itself within three sampling intervals, by component then pod, with its cgroup figures and rates
              */
             components: components["schemas"]["KpiComponent"][];
             /** @description Pool, connections and size. A null value means not measured */
@@ -4289,7 +4289,7 @@
         NamespacesReport: {
             /**
              * Byapproval
-             * @description The same, per approval: each policy, and `people`
+             * @description The same, per approval: each policy, `none-required`, and `people`
              * @example {
              *       "auto:baseline-dev": 9,
              *       "people": 3
@@ -7442,7 +7442,7 @@
                      *       "absentComponents": [
                      *         {
                      *           "component": "worker",
-                     *           "reason": "no worker process has sampled itself in the last 90 seconds"
+                     *           "reason": "no fresh worker sample within three sampling intervals"
                      *         },
                      *         {
                      *           "component": "capacity",
@@ -7572,7 +7572,7 @@
                      *           "name": "Change failure rate",
                      *           "result": "on-target",
                      *           "samples": 1,
-                     *           "source": "database: failed, sync_failed or reverted requests over merged requests, merged in the window",
+                     *           "source": "database: failed, sync_failed or reverted requests over merges in the window, counting pre-merge failures when they finished",
                      *           "target": "under 5%",
                      *           "targetStatus": "proposed",
                      *           "threshold": {
--- a/cmapi-portal-ui/src/portal/ApprovalsTab.tsx
+++ b/cmapi-portal-ui/src/portal/ApprovalsTab.tsx
@@ -59,7 +59,10 @@
           request={decided[r.requestId]?.request ?? r}
           decision={decided[r.requestId]}
           me={me.data}
-          onDecided={(verdict, request, comment) => setDecided((d) => ({ ...d, [r.requestId]: { verdict, request, comment } }))}
+          onDecided={(verdict, request, comment) => {
+            setDecided((d) => ({ ...d, [r.requestId]: { verdict, request, comment } }));
+            if (request.status !== "pending_approval") recent.reload();
+          }}
           onOpen={() => open("workflow", { request: r.requestId })}
         />
       ))}
--- a/cmapi-portal-ui/src/portal/KpisTab.tsx
+++ b/cmapi-portal-ui/src/portal/KpisTab.tsx
@@ -58,18 +58,20 @@
     if (mem.over) overs.push(`memory ${Math.round(mem.pct!)}% > ${th.memoryPercent}%`);
     if (cpu.over) overs.push(`CPU ${Math.round(cpu.pct!)}% > ${th.cpuPercent}%`);
     if (thr.over) overs.push(`throttled ${thr.pct!.toFixed(1)}% > ${th.throttledPercent}%`);
+    const incomplete = [mem, cpu, thr].some((meter) => meter.pct === null);
     const over = c.intervalSeconds === null ? "one sample, no rate yet" : `rates over the last ${fmt(c.intervalSeconds)} s`;
     return {
-      key: `${c.component}/${c.pod}`, name: `cmapi-${c.component}`, tone: overs.length ? "warn" : "ok", badge: overs.length ? "watch" : "healthy",
+      key: `${c.component}/${c.pod}`, name: `cmapi-${c.component}`, tone: overs.length ? "warn" : incomplete ? "info" : "ok",
+      badge: overs.length ? "watch" : incomplete ? UNAVAILABLE : "healthy",
       meta: `${c.pod} · ${over} · measured at ${clockOf(new Date(c.measuredAt * 1000).toISOString())}`,
-      meters: [mem, cpu, thr, lag], rule: overs.length ? `watch: ${overs.join(", ")}` : "within every threshold", watch: overs.length > 0
+      meters: [mem, cpu, thr, lag], rule: overs.length ? `watch: ${overs.join(", ")}` : incomplete ? "" : "within every threshold", watch: overs.length > 0, incomplete
     };
   });
   // A component that no process reports: its card, with every figure unavailable and the API's reason.
   const absent = data.absentComponents.map((a) => ({
     key: a.component, name: `cmapi-${a.component}`, tone: "info", badge: UNAVAILABLE, meta: a.reason,
     meters: [unmeasured("Memory", `${th.memoryPercent}%`), unmeasured("CPU", `${th.cpuPercent}%`), unmeasured("Throttled", `${th.throttledPercent * 25}%`), unmeasured("Event-loop lag p99", "40%")],
-    rule: "", watch: false
+    rule: "", watch: false, incomplete: a.component !== "capacity"
   }));
   return [...sampled, ...absent];
 }
@@ -88,7 +90,7 @@
       { k: "Volume trend", v: UNAVAILABLE },
       { k: "Last backup", v: "unavailable: no backup tool reports for this database yet (open question), so Backup freshness shows unavailable rather than 0" }
     ],
-    rule: overs.length ? `watch: ${overs.join("; ")}` : "within every threshold", watch: overs.length > 0
+    rule: overs.length ? `watch: ${overs.join("; ")}` : conn.pct === null ? "Connection use unavailable" : "Connections within threshold", watch: overs.length > 0
   };
 }
 
@@ -126,11 +128,12 @@
 
   const comps = components(kpi.data), db = database(kpi.data), th = kpi.data.thresholds;
   const watch = comps.filter((c) => c.watch).length + (db.watch ? 1 : 0);
+  const incomplete = comps.some((c) => c.incomplete) || kpi.data.database.connections === null || kpi.data.database.connectionsMax === null;
   const updated = clockOf(new Date(Math.max(0, ...kpi.data.components.map((c) => c.measuredAt)) * 1000).toISOString());
   return (
     <Stack hasGutter>
       {head}
-      <Panel title="System status · each component's own cgroup" pill={<Pill tone={watch ? "warn" : "ok"}>{watch ? `${watch} to watch · updated ${updated}` : `all healthy · updated ${updated}`}</Pill>}>
+      <Panel title="System status · each component's own cgroup" pill={<Pill tone={watch ? "warn" : incomplete ? "info" : "ok"}>{watch ? `${watch} to watch · updated ${updated}` : `${incomplete ? "measurements unavailable" : "all healthy"} · updated ${updated}`}</Pill>}>
         <Gallery hasGutter minWidths={{ default: "280px" }}>
           {comps.map((c) => (
             <Panel key={c.key} title={c.name} pill={<Pill tone={c.tone}>{c.badge}</Pill>}>
--- a/cmapi-portal-ui/tests/api/portal.test.mjs
+++ b/cmapi-portal-ui/tests/api/portal.test.mjs
@@ -1690,6 +1690,8 @@
     assert.equal(await card.locator(".pf-v6-c-label").first().innerText(), "1 of 1 approvals");
     assert.equal(await card.getByRole("button", { name: "Approve" }).count(), 0, "a decided request has no more actions");
     assert.equal(await head(), "1 waiting for you");
+    const recent = panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: "Recently decided" }) });
+    await recent.getByText(ola.requestId, { exact: true }).waitFor();
     assert.deepEqual(api.state.seen.filter((c) => c.method === "POST").map((c) => c.path), [`/api/v1/requests/${ola.requestId}:approve`]);
 
     const other = cardOf(page, second.requestId);
@@ -3570,6 +3572,8 @@
       await page.goto(`${portal.page}#kpis`);
       await page.getByRole("status").filter({ hasText: "Loading the KPIs…" }).waitFor();
       await panel(page).getByRole("heading", { name: "cmapi-api" }).waitFor();
+      assert.match(await panel(page).innerText(), /measurements unavailable · updated/);
+      assert.doesNotMatch(await panel(page).innerText(), /all healthy/);
       assert.deepEqual(errors, []);
       await context.close();
     }
--- a/cmapi-portal-ui/tests/api/standin.mjs
+++ b/cmapi-portal-ui/tests/api/standin.mjs
@@ -1071,10 +1071,12 @@
       const after = since === null ? null : Date.now() - Number(days) * 864e5;
       // approver=me: the pending requests that still need an approval from one of the caller's groups.
       const mine = (r) => r.approval?.remaining.some((slot) => user.groups.some((g) => g.endsWith(`-${slot.group}`)));
-      let rows = (state.mode === "empty" ? [] : (since !== null ? state.decided : state.items)).filter((r) =>
+      const source = since === null ? state.items : [...state.decided, ...state.items.filter((r) =>
+        !state.decided.some((prior) => prior.requestId === r.requestId))];
+      let rows = (state.mode === "empty" ? [] : source).filter((r) =>
         (!q || `${r.requestId} ${r.namespace} ${r.clusterId}`.toLowerCase().includes(q)) && (!group || (group === "open") === OPEN.has(r.status))
         && (!status || r.status === status) && (!approver || (r.status === "pending_approval" && mine(r)))
-        && (after === null || (decidedAt(r) && Date.parse(decidedAt(r)) >= after)));
+        && (after === null || (decidedAt(r) && Date.parse(decidedAt(r)) >= after && Date.parse(decidedAt(r)) <= Date.now())));
       if (after !== null) rows = rows.sort((a, b) => Date.parse(decidedAt(b)) - Date.parse(decidedAt(a)));
       // The cursor holds the filters that made it. A cursor of other filters is refused, as the list contract says.
       const filters = JSON.stringify([q, group, limit, status, approver, since]);
--- a/docs/04-api-examples.md
+++ b/docs/04-api-examples.md
@@ -4562,7 +4562,7 @@
   "absentComponents": [
     {
       "component": "worker",
-      "reason": "no worker process has sampled itself in the last 90 seconds"
+      "reason": "no fresh worker sample within three sampling intervals"
     }
   ],
   "components": [
--- a/docs/14-authorization.md
+++ b/docs/14-authorization.md
@@ -180,8 +180,8 @@
 | Create, change, delete or extend a namespace, or set or remove its expiry | The cluster's environment | `cmapi/src/cmapi/core/pipeline.py:359`, `:678`; a request that the reconcile operation rebuilds after a restore checks the person who started the run in the same way (`:1085`, #762) |
 | Read the namespaces of a cluster | The cluster's environment | `cmapi/src/cmapi/plugins/namespaces/router.py:196`, `:237` |
 | List the adoption candidates or the skipped namespaces, or adopt a namespace (#739: `namespaces:write`) | The cluster's environment | `cmapi/src/cmapi/plugins/adoption/router.py:57`, `cmapi/src/cmapi/core/pipeline.py:795` |
-| Read one request, its events or its approval status | The request's environment | `cmapi/src/cmapi/routers/requests.py:147`, `:160`, `:174` |
-| Approve, reject, cancel, retry or revert a request | The request's environment | `requests.py:199`, `:239`, `:266`, `:299`, `:333` |
+| Read one request, its events or its approval status | The request's environment | `cmapi/src/cmapi/routers/requests.py:152`, `:165`, `:179` |
+| Approve, reject, cancel, retry or revert a request | The request's environment | `requests.py:204`, `:244`, `:271`, `:304`, `:338` |
 | Confirm a prune | The request's environment | `cmapi/src/cmapi/routers/admin.py:184` |
 | List requests | Only the environments where the caller has `requests:read` | `requests.py:32` |
 | List quotas | Only the environments where the caller has `objects:read` | `cmapi/src/cmapi/plugins/quotas/__init__.py:62` |
@@ -206,7 +206,7 @@
 
 | Check | Refusal |
 |---|---|
-| The caller has `requests:approve`, or `requests:reject` for a rejection, in the environment of the request (`requests.py:199`, `:239`) | 403 `environment-forbidden` |
+| The caller has `requests:approve`, or `requests:reject` for a rejection, in the environment of the request (`requests.py:204`, `:244`) | 403 `environment-forbidden` |
 | The caller is a person: not a service client (a token whose `preferred_username` starts with `service-account-`), not an automation account (a role of `identity.automationRoles`, default `cmapi-automation`, the bot role: #841), and not a token that names no person (it has no `preferred_username` claim), whatever roles and groups it holds (#811) | 403 `person-required`, "A person decides a request with their own token: ... is a service client or an automation account, and cannot approve it" (or "reject"); for a token with no name, "... this token names no person (it has no preferred_username claim), and cannot approve it" |
 | The caller has not approved this request before: a person decides a request once, and an approval is not turned into a rejection | 409 `already-approved` |
 | The caller did not file the request for another person (a tool's `onBehalfOf`, an operation's step, or the `:revert` that opened it), and is not an owner of the service client that sent it (`identity.clientOwners`), unless the rule has `selfApproval: true` | 409 `self-approval`, "The submitter, the operation starter or a client owner cannot approve" (or "reject") |
@@ -216,7 +216,7 @@
 
 Who can reject is who can approve. The last check is the same matching for both, so it does not depend on the order of the rule's slots: when an approver of two groups holds the seat of the first, a person of that first group can still approve, and so can still reject (`test_who_may_reject_is_who_may_approve_and_the_group_is_one_still_open`, `tests/core/test_approvals.py`). A rejection that passes ends the request and moves no approval. Its approvals row records a group that is still needed when the caller is in one, and otherwise the group that the caller's approval would have counted for (`counted_for`, with `decision` reject; docs/16). The tests are in `test_reject_decision_779_780.py`.
 
-`GET /api/v1/requests?approver=me` lists a pending request only when `:approve` would take the caller's approval of it now (#840; docs/01, "Approval of record": it "lists what a person can approve"). It asks the same checks in the same order, the permission in the request's environment and then the table above (`ApprovalLedger.can_approve`, `approvals.py:463-474`), and writes nothing. So the list does not show a request to its requester or to its submitter or a client owner (where the rule forbids self-approval), to a person who already approved it, or to a caller without `requests:approve` in its environment. Before #840 it checked only the approving group and the person check, so the portal's Approvals tab offered Approve on requests that `:approve` then refused. The checks that read only the caller (`decider_refusal`) decide whole environments before any read, and the query keeps only the pending requests of the environments left, so a caller who can decide nothing reads no ledger (`requests.py:86-94`). For any other caller the list reads the ledgers of all its candidates at once, one SELECT of their approvals and one of the names that rebuilt requests' commits give, and asks each `can_approve` (`requests.py:100-104`, `RequestRepo.ledgers`, `repo.py:306-329`); the page's views use the same ledgers. So its cost does not grow with the pending requests, beyond the page (#851, `test_approver_me_bulk_851.py`). The tests are in `test_approver_me_840.py` (service) and `tests/core/test_approver_me_840.py` (the ledger and the local app); the decision and its sources are in `docs/reviews/2026-12-02-issue-840/README.md`, and those of the bulk read in `docs/reviews/2026-12-02-issue-851/README.md`.
+`GET /api/v1/requests?approver=me` lists a pending request only when `:approve` would take the caller's approval of it now (#840; docs/01, "Approval of record": it "lists what a person can approve"). It asks the same checks in the same order, the permission in the request's environment and then the table above (`ApprovalLedger.can_approve`, `approvals.py:463-474`), and writes nothing. So the list does not show a request to its requester or to its submitter or a client owner (where the rule forbids self-approval), to a person who already approved it, or to a caller without `requests:approve` in its environment. Before #840 it checked only the approving group and the person check, so the portal's Approvals tab offered Approve on requests that `:approve` then refused. The checks that read only the caller (`decider_refusal`) decide whole environments before any read, and the query keeps only the pending requests of the environments left, so a caller who can decide nothing reads no ledger (`requests.py:85-93`). For any other caller the list reads the ledgers of all its candidates at once, one SELECT of their approvals and one of the names that rebuilt requests' commits give, and asks each `can_approve` (`requests.py:105-109`, `RequestRepo.ledgers`, `repo.py:311-334`); the page's views use the same ledgers. So its cost does not grow with the pending requests, beyond the page (#851, `test_approver_me_bulk_851.py`). The tests are in `test_approver_me_840.py` (service) and `tests/core/test_approver_me_840.py` (the ledger and the local app); the decision and its sources are in `docs/reviews/2026-12-02-issue-840/README.md`, and those of the bulk read in `docs/reviews/2026-12-02-issue-851/README.md`.
 
 A decision is a person's (#811). docs/01, "Approval of record", has `:approve` and `:reject` "take the approver's own token", and its channel table has a channel integration call `:approve` "as a svc client with approvals:relay, naming the person, who must be eligible". So a service takes part in a decision only as the relay that names the person, and the one who decides is never a service. The check reads the instance's `identity.automationRoles`, as the requester check does (`is_automated`, `cmapi/src/cmapi/core/identity/claims.py`), and the ledger refuses a service client whatever the route passes. It refuses a token with no `preferred_username` claim too, since it names no person (`Identity.named`): Keycloak writes that claim from the `profile` client scope, so the client-credentials token of a client without that scope has only the `sub` of its service account and `azp`, and nothing in it says that it is a service. Such a token still signs in and reads as before, and it is not an automation account, so it may not send `onBehalfOf`. The check comes before the other checks of a decision, so a tool gets one answer for every pending request: before #811 a token of a service client that held `cmapi-approver` and an approving group approved and rejected requests. `GET /api/v1/requests?approver=me` lists nothing for such a caller, since it can decide nothing. The refusal is 403: RFC 9110, section 15.5.4, "the server understood the request but refuses to fulfill it", and the client "SHOULD NOT automatically repeat the request with the same credentials". It has its own code, and not `forbidden`, because the way out is not a role: a person must decide (RFC 9457, section 3.1.1: "Consumers MUST use the "type" URI ... as the problem type's primary identifier"). The tests are in `test_person_decides_811.py` and `tests/core/test_approvals.py`; the decision and its sources are in `docs/reviews/2026-12-01-issue-811/README.md`.
 
@@ -383,7 +383,7 @@
 
 | Cause | Detail | Source |
 |---|---|---|
-| A caller cancels a request that is not theirs and does not hold `namespaces:protect` in its environment | "Only the requester or an operator can cancel" | `cmapi/src/cmapi/core/lifecycle.py:125`, `cmapi/src/cmapi/routers/requests.py:277` |
+| A caller cancels a request that is not theirs and does not hold `namespaces:protect` in its environment | "Only the requester or an operator can cancel" | `cmapi/src/cmapi/core/lifecycle.py:125`, `cmapi/src/cmapi/routers/requests.py:282` |
 | A write sets or removes an operator-only label or annotation (`cmapi.net/protected`, `do-not-delete`) and the caller does not hold `namespaces:protect` in the environment | "Needs namespaces:protect in <environment>. Keys: <keys>." (the cluster's environment, #532) | `cmapi/src/cmapi/core/metadata.py:1434` |
 
 The ledger also refuses a relay client without `approvals:relay` with this code ("Relay client lacks approvals:relay", `cmapi/src/cmapi/core/approvals.py:443`), but no route can reach it: the approve route in `routers/requests.py` passes no relay to `ApprovalLedger.approve` (see "What is not built").
--- a/docs/16-data-model.md
+++ b/docs/16-data-model.md
@@ -8,13 +8,13 @@
 
 | Table | One row is | Written by | Read by |
 |---|---|---|---|
-| `change_requests` | One write to a namespace: its plan, its approval rule, its requester, its pull request and its state | The API when a write is submitted (`RequestRepo.insert`, `core/db/repo.py:225`), then the API and the worker on each state change (`RequestRepo.move`, `repo.py:258`) | The request routes, the worker jobs, the KPI report |
-| `request_events` | One state change or note of a request, in order | `RequestRepo.event` and `RequestRepo.move` (`repo.py:253-258`) | `GET /api/v1/requests/{request_id}/events` |
-| `approvals` | One decision of one person on one request: an approval or, since migration `0014`, a rejection (#780) | `RequestRepo.record_approval` (`repo.py:331`) and `RequestRepo.record_rejection` (`repo.py:342`) | The approval ledger (`RequestRepo.ledgers`, `repo.py:306`), which reads the approvals only, of all the requests it builds in one SELECT (`repo.py:324-325`, #851) |
-| `jobs` | One unit of work for the worker, with its lease | `JobRepo.enqueue` (`repo.py:380`) | The worker: `JobRepo.claim` (`repo.py:367`) |
-| `audit_events` | One recorded action: who, what and on which target | `AuditRepo.record` (`repo.py:439`) | No route reads it yet. `AuditRepo.recent` exists (`repo.py:443`) |
-| `jwks_keys` | The last good signing keys of one issuer | `DbKeyStore.save` (`repo.py:480`) | `DbKeyStore.load` (`repo.py:475`), when a pod starts while Keycloak does not answer |
-| `admin_switches` | One switch of the instance, for example `auto-approval`, with who set it | `SwitchRepo.set` (`repo.py:461`) | `SwitchRepo.get` (`repo.py:451`), for the admin view. Each approval decision reads the value with `SwitchRepo.value` (`repo.py:455`), in the caller's transaction when it has one |
+| `change_requests` | One write to a namespace: its plan, its approval rule, its requester, its pull request and its state | The API when a write is submitted (`RequestRepo.insert`, `core/db/repo.py:230`), then the API and the worker on each state change (`RequestRepo.move`, `repo.py:263`) | The request routes, the worker jobs, the KPI report |
+| `request_events` | One state change or note of a request, in order | `RequestRepo.event` and `RequestRepo.move` (`repo.py:258-263`) | `GET /api/v1/requests/{request_id}/events` |
+| `approvals` | One decision of one person on one request: an approval or, since migration `0014`, a rejection (#780) | `RequestRepo.record_approval` (`repo.py:336`) and `RequestRepo.record_rejection` (`repo.py:347`) | The approval ledger (`RequestRepo.ledgers`, `repo.py:311`), which reads the approvals only, of all the requests it builds in one SELECT (`repo.py:329-330`, #851) |
+| `jobs` | One unit of work for the worker, with its lease | `JobRepo.enqueue` (`repo.py:385`) | The worker: `JobRepo.claim` (`repo.py:372`) |
+| `audit_events` | One recorded action: who, what and on which target | `AuditRepo.record` (`repo.py:444`) | No route reads it yet. `AuditRepo.recent` exists (`repo.py:448`) |
+| `jwks_keys` | The last good signing keys of one issuer | `DbKeyStore.save` (`repo.py:485`) | `DbKeyStore.load` (`repo.py:480`), when a pod starts while Keycloak does not answer |
+| `admin_switches` | One switch of the instance, for example `auto-approval`, with who set it | `SwitchRepo.set` (`repo.py:466`) | `SwitchRepo.get` (`repo.py:456`), for the admin view. Each approval decision reads the value with `SwitchRepo.value` (`repo.py:460`), in the caller's transaction when it has one |
 | `approval_notifications` | One notice that a channel recorded for a request | The worker job `channel_notify` (`jobs/channel_notify.py:30`) | The same job, to send a notice only once |
 | `expiration_notices` | One expiry notice for a namespace | The worker job `expire_check` (`jobs/expire_check.py:168`, `:183`, `:214`) | `jobs/expire_check.py:255`, `:264`; `plugins/expiration/router.py:90` |
 | `policy_rejections` | One refusal of cmapi before Git on one UTC day, or Kyverno's warnings on a plan that became a request (#302) | `RejectionRepo.record` (`core/rejections.py`), from the namespace routes, `_submit` and the job `pr_checks`; pruned by the job `rejections_prune` | `GET /api/v1/policies/rejections` |
@@ -23,7 +23,7 @@
 | `operation_steps` | One step of a run, or one item of a fan-out step: its phase, its failed attempts, its outputs (a request it opened) and its last error (#26, `0013`) | The scheduler creates and starts each row (`advance`), and the job `operation_step` records what the step did (`run_step`, `core/operations.py`) | The same, and `GET /api/v1/operations/{operation_id}` |
 | `webhook_deliveries` | One delivery of the Git host's webhook, by its delivery ID, with what it did (#783) | `POST /api/v1/webhooks/git` (`core/webhooks.py`, `receive`), in the transaction that moves the request's waiting PR check to now; deleted after 7 days by the job `webhook_prune` | The same route, which finds a delivery ID it received before and does nothing again |
 | `capacity_snapshots` | One scope (the cluster, a zone or a node role) of one cluster's capacity at the end of one snapshot interval (#21; docs/02, "Stored capacity") | The worker job `capacity_snapshot` (`jobs/capacity_snapshot.py`, `capacity/snapshots.py`), every capacity.yaml `snapshotInterval`, and on `POST /api/v1/clusters/{clusterId}/capacity/snapshots:run`; it deletes the rows past 13 months | Placement (freshness, zones, the 14-day p95 of use), `GET /api/v1/clusters/{clusterId}/capacity` and `GET /api/v1/capacity` |
-| `component_samples` | The last two cgroup samples of one process, a component's pod, written every 30 seconds (#147, #311, migration `0016`) | Each api and worker process, `Sampler` (`core/component_samples.py`), one upsert that moves the sample before to `previous`; a row past an hour is deleted by the next writer | `GET /api/v1/admin/kpi`: each component and its CPU rate (`components`, `core/component_samples.py`) |
+| `component_samples` | The last two cgroup samples of one process, a component's pod, written every 30 seconds (#147, #311, migration `0016`) | Each api and worker process, `Sampler` (`core/component_samples.py`), one upsert that moves the sample before to `previous`; a stale row past an hour is deleted by the next writer | `GET /api/v1/admin/kpi`: each component and its CPU rate (`components`, `core/component_samples.py`) |
 | `kpi_exports` | One KPI of one calendar month (UTC) for the instance, a cluster or a team (story #27, migration `0016`) | The worker job `kpi_export` (`jobs/kpi_export.py`, `core/kpi_export.py`), once for each month, `ON CONFLICT DO NOTHING` | `GET /api/v1/reports/kpis` |
 
 ## Relations
@@ -66,8 +66,8 @@
 | One decision for each person on a request: a person who approved cannot then reject (409 `already-approved`, #779) | The unique index `uq_approvals_person` on `(request_id, approver_sub)` | Migration `0002` |
 | A decision is an approval or a rejection, and each row from before the column is an approval | The check `ck_approvals_decision` on `decision IN ('approve', 'reject')`, and the column's default `'approve'`. Only an approval fills a slot (`RequestRepo.approvals`). The downgrade refuses while a rejection is stored | Migration `0014` |
 | An approval says which approving group it counted for | `approvals.counted_for`. Each new approval writes the column again for each approval of the request, because the ledger can move an earlier approval to another slot. It is null for an approval from before the column | Migration `0004` |
-| One pending job for each kind, request and payload kind. A job with no request counts the request as empty. A second `enqueue` with the same three values does nothing (`JobRepo.enqueue`, `repo.py:367`) | The partial unique index `uq_jobs_pending` on `(kind, coalesce(request_id, ''), coalesce(payload->>'kind', ''))`, for rows with no `done_at` | Migration `0001`, line 108 |
-| A worker that lost its lease cannot commit | `jobs.lease_generation` increases at each claim, and the commit checks it | Migration `0003`, `JobRepo.assert_lease` (`repo.py:380`) |
+| One pending job for each kind, request and payload kind. A job with no request counts the request as empty. A second `enqueue` with the same three values does nothing (`JobRepo.enqueue`, `repo.py:372`) | The partial unique index `uq_jobs_pending` on `(kind, coalesce(request_id, ''), coalesce(payload->>'kind', ''))`, for rows with no `done_at` | Migration `0001`, line 108 |
+| A worker that lost its lease cannot commit | `jobs.lease_generation` increases at each claim, and the commit checks it | Migration `0003`, `JobRepo.assert_lease` (`repo.py:385`) |
 | A requester is a person or a service | The check `ck_cr_requester_kind` | Migration `0001`, line 54 |
 | One delivery of the Git webhook is acted on once (#783) | The primary key `webhook_deliveries_pkey` on `(provider, delivery_id)`. `receive` inserts the row with `ON CONFLICT DO NOTHING` before it moves anything, in the same transaction: a second delivery with the same ID, even one sent at the same moment, waits for the first transaction and then finds the row, so it moves nothing. The check `ck_webhook_queued_request`: a delivery that moved a check names its request | Migration `0015` |
 | A hold is released with its reason, or not at all | The check `ck_resv_released`: `released_at` and `released_why` are both set or both null. `released_why` is the state the request moved to (`synced`, `rejected`, `cancelled`, `timeout`, `failed`, `superseded`, `sync_failed`) or `expired`. No code writes `observed` (docs/02's list): each reader stops counting a hold from its own watch, and the row stays active until the lifecycle releases it | Migration `0011` |
@@ -300,7 +300,7 @@
 | Shared state | Where it is | Expiry |
 |---|---|---|
 | The copy of the signing keys | `jwks_keys`, one row for each issuer, replaced at each good fetch | None. A newer fetch replaces the row |
-| The idempotency records | `change_requests.idempotency_key`, `idempotency_fingerprint` and `idempotency_sub` | 24 hours from the creation of the request, by the database's `now()`. The caller's lookup clears the caller's older key (`RequestRepo.by_idempotency`, `core/db/repo.py:160`, #142, #603). Another caller's expired key stays on its row, and never replays, until its own caller sends it again |
+| The idempotency records | `change_requests.idempotency_key`, `idempotency_fingerprint` and `idempotency_sub` | 24 hours from the creation of the request, by the database's `now()`. The caller's lookup clears the caller's older key (`RequestRepo.by_idempotency`, `core/db/repo.py:165`, #142, #603). Another caller's expired key stays on its row, and never replays, until its own caller sends it again |
 | The lock of a namespace | The index `uq_cr_open_namespace` | The request leaves the open states |
 | The work queue | `jobs`, claimed with a lease | `locked_until` |
 
@@ -520,6 +520,7 @@
 |---|---|---|---|
 | `component` | varchar(20) | no |  |
 | `pod` | varchar(253) | no |  |
+| `stale_at` | timestamptz | no |  |
 | `sampled_at` | timestamptz | no |  |
 | `figures` | jsonb | no |  |
 | `previous_at` | timestamptz | yes |  |
@@ -529,6 +530,7 @@
 |---|---|---|
 | `ck_sample_previous` | Check | `CHECK (((previous_at IS NULL) = (previous IS NULL)))` |
 | `component_samples_pkey` | Primary key | `PRIMARY KEY (component, pod)` |
+| `ix_component_samples_stale_at` | Index | `btree (stale_at)` |
 
 ### `expiration_notices`
 
--- a/docs/17-kpis.md
+++ b/docs/17-kpis.md
@@ -28,7 +28,7 @@
 | `change-failure-rate` | Change failure rate | How many changes go wrong after approval? The platform team acts | Requests in `failed`, `sync_failed` or `reverted`, divided by requests with `merged_at` | Database, `change_requests`. Also `cmapi_change_requests_total{plugin, action, environment, status}` | Under 5% | `CmapiSyncStuck`, shipped | `live` |
 | `api-availability` | API availability (30 d) | Can callers use the API? The platform team acts on an error budget | 1 minus the requests with status 5xx, divided by all requests with a status other than 4xx | `cmapi_http_requests_total{method, route, status}` | 99.5% in a month | `CmapiHighErrorRate`, shipped | `built` |
 | `system-headroom` | System headroom (p95, 7 d) | Does each cmapi component have room? The platform team raises a limit | Memory used divided by its limit, and CPU used divided by its limit, for each component | `cmapi_process_memory_bytes`, `cmapi_process_memory_limit_bytes`, `cmapi_process_cpu_usage_seconds_total`, `cmapi_process_cpu_limit_cores`, label `component` | Under 80% for each component | `CmapiMemoryNearLimit`, shipped | `built` |
-| `cpu-saturation` | CPU saturation | Does a component hit its CPU limit while use looks low? The platform team raises the limit | Throttled periods divided by periods, for each component; the KPI is the highest component | `cmapi_process_cpu_throttled_periods_total`, `cmapi_process_cpu_periods_total`, label `component`. `GET /api/v1/admin/kpi` takes it between each process's last two samples, 30 seconds apart (`component_samples`, #311) | Under 1% of periods | `CmapiCpuThrottled`, shipped | `live` |
+| `cpu-saturation` | CPU saturation | Does a component hit its CPU limit while use looks low? The platform team raises the limit | Throttled periods divided by periods, for each component; the KPI is the highest component | `cmapi_process_cpu_throttled_periods_total`, `cmapi_process_cpu_periods_total`, label `component`. `GET /api/v1/admin/kpi` takes it between each process's last two samples, 30 seconds apart by default (`component_samples`, #311) | Under 1% of periods | `CmapiCpuThrottled`, shipped | `live` |
 | `self-service-rate` | Self-service rate | Do teams finish their requests without the platform team? The product owner acts | `synced` requests with no approval that counted for the platform group, divided by `synced` requests | Database, `change_requests` and `approvals.counted_for`. The platform group is `defaults.group` of `approval-rules.yaml`. A request with an approval from before migration `0004` is in neither part | Over 80% | None | `live` |
 | `drift-events` | Drift events (7 d) | Does someone change a cluster outside Git? The platform team finds the cause | Count of OutOfSync states with no open request | No metric yet. `cmapi_sync_drift_total{cluster_id}` is the designed name. No code sees an OutOfSync state with no open request, so #172 removed the declared counter: a counter with no sample reads as "no drift". The detection comes with Argo CD (Wave 2) | 0 in a week | `CmapiDriftDetected`, designed | `designed` |
 | `expired-namespaces-cleaned` | Expired namespaces cleaned | Do expired namespaces leave the clusters? The platform team confirms the prunes | Namespaces past the grace period with no delete request, plus deletes that wait for a prune for more than 24 h | The expiration report. The job `expire_check` is not built | 0 | `CmapiPruneStuck`, shipped, for the second part | `designed` |
@@ -115,12 +115,12 @@
 |---|---|
 | `window` | The 30 days before the call (`since`, `until`, `days`): the window of each KPI whose `window` is `30d` |
 | `kpis` | One row for each KPI of the table above, in its order (#147): `id`, `name`, `group`, `value`, `unit` (`seconds`, `ratio` or `count`), `target`, `targetStatus`, `threshold` (the target as a comparison and a figure, null for a tracked KPI), `result` (`on-target`, `off-target`, `tracked` or `not-measured`), `window`, `samples` (the records behind the value), `source` and `unavailableReason`. A KPI that is not `live` has a null value and its reason |
-| `components` | Each api and worker process that sampled its own cgroup in the last 90 seconds: memory and its limit, CPU use and its limit, CPU periods and throttled periods, and, between its last two samples 30 seconds apart, `cpuCores`, `cpuRatio` and `cpuThrottledRatio` (#311). Each process writes its sample to `component_samples` (`CMAPI_COMPONENT_SAMPLE_SECONDS`, docs/18) |
+| `components` | Each api and worker process that sampled its own cgroup within three of its sampling intervals: memory and its limit, CPU use and its limit, CPU periods and throttled periods, and, between its last two samples (30 seconds apart by default), `cpuCores`, `cpuRatio` and `cpuThrottledRatio` (#311). Each process writes its sample to `component_samples` (`CMAPI_COMPONENT_SAMPLE_SECONDS`, docs/18) |
 | `absentComponents` | Each of `api`, `worker` and `capacity` that no process reports, and why. `capacity` is always here in this build: cmapi-capacity is not a process, and its jobs run in the worker |
 | `database` | Pool size and use, connections and `max_connections`, database size, WAL size, the oldest open transaction |
 | `thresholds` | The limits of the watch rules: 80% memory, 80% CPU, 1% throttled periods, 80% database connections, 80% database volume, 26 h backup age |
 
-Each delivery KPI counts a request in the window of the moment that completes its measure: a lead time when the request is synced, an approval turnaround when people approve it (its `approved` event, #889), a change failure when it is merged, the auto-approval rate when it is submitted. The monthly KPI export (the worker job `kpi_export`, table `kpi_exports`, `GET /api/v1/reports/kpis`) stores the same KPIs for each calendar month, for the instance, each cluster and each team, with the quota efficiency of the month's last usage sweeps. It is computed by the same code, so the export and the API agree on the same records (`cmapi/tests/service/test_reports_27.py`).
+Each delivery KPI counts a request in the window of the moment that completes its measure: a lead time when the request is synced, an approval turnaround when people approve it (its `approved` event, #889), a change failure when it is merged (or when it fails if it never merged), the auto-approval rate when it is submitted. The monthly KPI export (the worker job `kpi_export`, table `kpi_exports`, `GET /api/v1/reports/kpis`) stores the same KPIs for each calendar month, for the instance, each cluster and each team, with the quota efficiency of the month's last usage sweeps. It is computed by the same code, so the export and the API agree on the same records (`cmapi/tests/service/test_reports_27.py`).
 
 Two tests keep this document and the API together (`cmapi/tests/service/test_kpis.py`):
 
--- a/docs/citations.lock.json
+++ b/docs/citations.lock.json
@@ -364,7 +364,7 @@
   "        if problems:",
   "            raise ValueError(\"; \".join(sorted(set(problems))))"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/core/db/repo.py|306-329": [
+ "docs/14-authorization.md|cmapi/src/cmapi/core/db/repo.py|311-334": [
   "    def ledgers(self, rows: Iterable[ChangeRequestRow]) -> dict[str, ApprovalLedger]:",
   "        \"\"\"The ledger of each request whose requirement has a slot, by request ID: every ledger the service builds, one or",
   "        many, is built here (#851). Two statements whatever the number of rows, one for the names that rebuilt requests'",
@@ -743,44 +743,44 @@
   "            \"instance\": c.cfg.name, \"operator\": roles.is_operator(who),",
   "            \"operatorEnvironments\": roles.operator_environments(who)}"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|100-104": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|105-109": [
   "        if approver == \"me\":",
   "            # Then the ledger's checks, :approve's own rule, on every candidate's ledger, read in two statements (#840, #851).",
   "            ledgers = repo.ledgers(rows)",
   "            rows = [r for r in rows if r.request_id in ledgers",
   "                    and ledgers[r.request_id].can_approve(who, permitted=permitted[r.env], automated=automated)]"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|147-147": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|152-152": [
   "        c.cfg.roles.require(who, \"requests:read\", row.env)"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|160-160": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|165-165": [
   "        c.cfg.roles.require(who, \"requests:read\", row.env)"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|174-174": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|179-179": [
   "        c.cfg.roles.require(who, \"requests:read\", row.env)"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|199-199": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|204-204": [
   "        c.cfg.roles.require(who, \"requests:approve\", row.env)"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|239-239": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|244-244": [
   "        c.cfg.roles.require(who, \"requests:reject\", row.env)"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|266-266": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|271-271": [
   "        c.cfg.roles.require(who, \"requests:cancel\", row.env)"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|277-277": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|282-282": [
   "                  actor_is_operator=c.cfg.roles.is_operator(who, row.env))"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|299-299": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|304-304": [
   "        c.cfg.roles.require(who, \"requests:retry\", row.env)"
  ],
  "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|32-32": [
   "    envs = c.cfg.roles.environments(who, \"requests:read\")"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|333-333": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|338-338": [
   "        c.cfg.roles.require(who, \"requests:retry\", row.env)"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|86-94": [
+ "docs/14-authorization.md|cmapi/src/cmapi/routers/requests.py|85-93": [
   "        if approver == \"me\":",
   "            # :approve's checks of the caller alone (decider_refusal) decide whole environments before anything is read, and",
   "            # the query keeps only the pending requests there, so the 5000-row window holds candidates only (#851).",
@@ -1175,13 +1175,13 @@
  "docs/16-data-model.md|cmapi/src/cmapi/core/db/models.py|20-20": [
   "OPEN_STATES = (\"pending_approval\", \"approved\", \"pr_open\", \"applied\", \"merge_failed\", \"merged\", \"awaiting_prune\", \"sync_failed\")"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|160-160": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|165-165": [
   "    def by_idempotency(self, caller_sub: str, key: str) -> ChangeRequestRow | None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|225-225": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|230-230": [
   "    def insert(self, row: ChangeRequestRow, first_event: E, by: str, note: str = \"\") -> ChangeRequestRow:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|253-258": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|258-263": [
   "    def event(self, row: ChangeRequestRow, event: str, by: str, note: str = \"\", detail: Mapping[str, Any] | None = None) -> None:",
   "        self.s.add(RequestEventRow(request_id=row.request_id, event=event, status=row.status, by=by, note=note,",
   "                                   detail=dict(detail) if detail else None))",
@@ -1189,47 +1189,47 @@
   "",
   "    def move(self, row: ChangeRequestRow, event: E, by: str, note: str = \"\", **kw: Any) -> S:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|258-258": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|263-263": [
   "    def move(self, row: ChangeRequestRow, event: E, by: str, note: str = \"\", **kw: Any) -> S:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|306-306": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|311-311": [
   "    def ledgers(self, rows: Iterable[ChangeRequestRow]) -> dict[str, ApprovalLedger]:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|324-325": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|329-330": [
   "            for a in self.s.scalars(select(ApprovalRow).where(ApprovalRow.request_id.in_(list(ledgers)),",
   "                                                              ApprovalRow.decision == \"approve\").order_by(ApprovalRow.id)):"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|331-331": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|336-336": [
   "    def record_approval(self, row: ChangeRequestRow, who: Identity, comment: str, relayed_by: str | None,"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|342-342": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|347-347": [
   "    def record_rejection(self, row: ChangeRequestRow, who: Identity, comment: str, decided_for: str) -> None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|367-367": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|372-372": [
   "    def claim(self, worker_id: str, lease_seconds: int = 300) -> JobRow | None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|380-380": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|385-385": [
   "    def assert_lease(self, job_id: int, worker_id: str, generation: int) -> None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|439-439": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|444-444": [
   "    def record(self, actor: Identity, action: str, target: str, detail: Mapping[str, Any] | None = None) -> None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|443-443": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|448-448": [
   "    def recent(self, limit: int = 200) -> list[AuditEventRow]:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|451-451": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|456-456": [
   "    def get(self, name: str) -> dict[str, Any] | None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|455-455": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|460-460": [
   "    def value(self, name: str) -> dict[str, Any] | None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|461-461": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|466-466": [
   "    def set(self, name: str, value: Mapping[str, Any], by: str) -> None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|475-475": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|480-480": [
   "    def load(self, issuer: str) -> list[dict[str, Any]] | None:"
  ],
- "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|480-480": [
+ "docs/16-data-model.md|cmapi/src/cmapi/core/db/repo.py|485-485": [
   "    def save(self, issuer: str, keys: list[dict[str, Any]]) -> None:"
  ],
  "docs/16-data-model.md|cmapi/src/cmapi/core/identity/claims.py|67-72": [
--- a/docs/reviews/2026-12-02-rep/README.md
+++ b/docs/reviews/2026-12-02-rep/README.md
@@ -39,7 +39,7 @@
 counts in the window when its measure ends there: a lead time when it is synced, an approval turnaround when people approve
 it, a change failure when it is merged (DORA's change fail rate is "The ratio of deployments that require immediate
 intervention following a deployment", so the denominator is the deployments, merges here, of the window), the auto-approval
-rate when it is submitted. The monthly export uses the same function over a calendar month.
+rate when it is submitted. The shipped docs/17 formula also counts pre-merge failures. Those enter the numerator when they finish. The monthly export uses the same function over a calendar month.
 
 **D4. The approval turnaround is the time to people's decision, the request's `approved` event (#889).** `approved_at` moves on
 a `:retry` of a failed request: `(failed, retry) -> approved` (`core/lifecycle.py`) and `RequestRepo.move` sets `approved_at`
@@ -72,8 +72,7 @@
 "`ON CONFLICT DO UPDATE` guarantees an atomic `INSERT` or `UPDATE` outcome", <https://www.postgresql.org/docs/16/sql-insert.html>,
 read 2026-12-02). The rate follows Prometheus's `rate()`: "the per-second average rate of increase of the time series", and
 "Breaks in monotonicity (such as counter resets due to target restarts) are automatically adjusted for"
-(<https://prometheus.io/docs/prometheus/latest/querying/functions/>, read 2026-12-02): a counter that went down gives no rate
-from that pair. The table also gives #147's other components: the API reads the worker's row. Rejected: reading Prometheus
+(<https://prometheus.io/docs/prometheus/latest/querying/functions/>, read 2026-12-02): Prometheus adjusts the increase. cmapi deliberately reports a null rate for a pair spanning a reset. The table also gives #147's other components: the API reads the worker's row. Rejected: reading Prometheus
 from the API (docs/01 keeps the page and /metrics on one collector, and the API has no Prometheus client); a per-process memory
 of samples (it shows the answering process only). `cmapi-capacity` is not a process of this build (its jobs run in the
 worker), so it is listed in `absentComponents` with that reason.
```
