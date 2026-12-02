# Reports, the monthly KPI export and the KPIs tab's gaps: the decisions (story #27; #147, #311, #304, #889)

The feature push of 2026-12-02, stream `rep`. Written by Opus 5.5. Each decision names the text of the design it follows, or,
where the design leaves a choice open, the primary source it rests on, with the date it was read.

## What was built

| Part | Where |
|---|---|
| `GET /api/v1/reports/namespaces?createdSince=30d&clusterId=` | `cmapi/src/cmapi/plugins/reports/router.py`, `core/reports.py` `created_namespaces` |
| `GET /api/v1/reports/quota-efficiency` | the same router, `core/reports.py` `quota_efficiency` |
| `GET /api/v1/reports/unmanaged-namespaces` | the same router, `core/reports.py` `unmanaged_namespaces` |
| `GET /api/v1/reports/kpis?month=` and the worker job `kpi_export` | the same router, `core/kpi_export.py`, `jobs/kpi_export.py`, table `kpi_exports` (migration `0016`) |
| `GET /api/v1/admin/kpi`: every KPI of docs/17, the 30-day window, the result against the target, every component with a CPU rate | `core/kpi.py`, `core/kpi_catalog.py`, `core/component_samples.py`, table `component_samples` (migration `0016`), `routers/admin.py` |
| `GET /api/v1/requests?decidedSince=7d` | `routers/requests.py`, `core/db/repo.py` `RequestRepo.decisions_since` |
| The portal: the KPIs tab on the new fields, the Approvals tab's "Recently decided" card | `cmapi-portal-ui/src/portal/KpisTab.tsx`, `ApprovalsTab.tsx` |

## The decisions

**D1. The reports are one plugin, `reports`, with the unmanaged-namespaces report in it.** docs/02's endpoint catalog has a
`reports` plugin with `GET /api/v1/reports/namespaces?createdSince=30d, /api/v1/reports/quota-efficiency`, and its module
catalog says `plugins/reports | Unmanaged namespaces, creations, drift`. The sentence under the endpoint catalog says "The
adoption plugin adds ... GET /api/v1/reports/unmanaged-namespaces". The two differ; the module catalog is followed, so every
`/api/v1/reports/*` path is one plugin that `plugins.yaml` switches as a whole, and each needs `reports:read` (docs/14: the
operator and the admin), where the adoption routes need `namespaces:write` (#739). The report still decides each namespace's
standing with the adoption design's D1 (`core/adoption.py` `standing`), so its candidates are the candidates of
`GET .../adoption/candidates`; a test holds the two equal.

**D2. A report reads the watch cache, not the cluster.** docs/01, "Lists": "Rows come from the watch cache joined in memory
... nothing calls Thanos and nothing queries the database per row". The unmanaged-namespaces report covers every cluster of the
caller's environments, so it reads each cluster's watch cache (as `cmapi_namespaces` does, `core/kpi.py` `namespace_counts`) and
one listing of the namespace folders of Git per cluster. A cluster whose namespaces are not listed is `measured: false` with
why, never a cluster with no namespace (docs/17: "A value that cannot be measured ... is never 0").

**D3. The delivery KPIs are measured over the 30 days before the call, each by the moment that completes its measure.** The
mockup's heading is "30 days · {instance}" and its lede says "over the last 30 days" (`mockups/portal/Main.dc.html`, isKpis).
DORA measures "over a period of time" (<https://dora.dev/guides/dora-metrics/>, "Last updated: January 5, 2026", read
2026-12-02: "Throughput is a measure of how many changes can move through the system over a period of time"). A request
counts in the window when its measure ends there: a lead time when it is synced, an approval turnaround when people approve
it, a change failure when it is merged (DORA's change fail rate is "The ratio of deployments that require immediate
intervention following a deployment", so the denominator is the deployments, merges here, of the window), the auto-approval
rate when it is submitted. The review kept docs/17's numerator, "Requests in `failed`, `sync_failed` or `reverted`": a request
that failed before any merge (`failed` always is, `core/lifecycle.py`; so is a `sync_failed` of an apply before the merge)
counts when it finished, so the rate is not a share of the merges. The monthly export uses the same function over a
calendar month.

**D4. The approval turnaround is the time to people's decision, the request's `approved` event (#889).** `approved_at` moves on
a `:retry` of a failed request: `(failed, retry) -> approved` (`core/lifecycle.py`) and `RequestRepo.move` sets `approved_at`
whenever the state after is `approved`. The time a failed request waited for a retry is not time waiting for approvers. The
`approved` event is written once, by `:approve` when the count is met (`routers/requests.py`, the only `E.APPROVED`). The test
`test_the_approval_turnaround_is_the_wait_for_people_not_for_a_retry` fails on main (25 h) and passes here (1 h).
`approved_at` itself is unchanged: the commit dates of a retried delivery read it (`jobs/delivery.py`).

**D5. Every KPI of docs/17 has a row; one that cmapi does not compute is null, with its reason (#147).** #147: "Each KPI card
and each component of the tab has a field in the answer. A figure that cannot be measured reads `unavailable`, never 0." The
catalog is `core/kpi_catalog.py`, in docs/17's order; the test holds it to docs/17's table both ways. Four KPIs became `live`:
`cpu-saturation` (D7), `managed-coverage` (the same count as `cmapi_namespaces`), `capacity-freshness` (placement's freshness
rule on `capacity_snapshots`) and `quota-efficiency` (D6). The others say what they would need (`NOT_COMPUTED`).

**D6. Quota efficiency is the 14-day usage peak over the quota's hard value, the higher of CPU and memory, and its median.**
docs/17: "Median of used divided by quota, at the 14-day peak, for each namespace", source `namespace_verdicts`. docs/03 names
the usage layer "What its containers actually consumed", and each verdict's evidence holds the sweep's `peak` and `quota`
(`capacity/verdicts.py` `judge`). One figure per namespace needs one resource: the higher, the resource the namespace uses
most of its quota for, as the quota list's severity takes a namespace's highest use (`core/listquery.py` `severity`). A
namespace with no quota or no usage figure is listed and not counted. The median is Python's: "When the number of data points
is even, the median is interpolated by taking the average of the two middle values"
(<https://docs.python.org/3/library/statistics.html>, read 2026-12-02), as PostgreSQL's `percentile_cont(0.5)` of the other
KPIs interpolates.

**D7. A component's CPU rate is the change between its last two samples, which each process writes to the database (#311).**
docs/01: "rate(usage) / limit is utilisation"; one read of `cpu.stat` gives the CPU time since the container started. The
kernel lists `usage_usec` among the stats that "account for all the processes in the cgroup", and `nr_periods`,
`nr_throttled` as the CFS bandwidth stats (<https://docs.kernel.org/admin-guide/cgroup-v2.html>, read 2026-12-02). Each api
and worker process writes its figures every 30 s to `component_samples`, keeping the sample before (one upsert:
"`ON CONFLICT DO UPDATE` guarantees an atomic `INSERT` or `UPDATE` outcome", <https://www.postgresql.org/docs/16/sql-insert.html>,
read 2026-12-02). The rate follows Prometheus's `rate()`: "the per-second average rate of increase of the time series", and
"Breaks in monotonicity (such as counter resets due to target restarts) are automatically adjusted for"
(<https://prometheus.io/docs/prometheus/latest/querying/functions/>, read 2026-12-02). `rate()` adjusts the increase; with two
samples cmapi cannot, so when any CPU counter went down the pair gives no rate and no throttled share: its counters are of
two cgroups (the review). The table also gives #147's other components: the API reads the worker's row. Rejected: reading Prometheus
from the API (docs/01 keeps the page and /metrics on one collector, and the API has no Prometheus client); a per-process memory
of samples (it shows the answering process only). `cmapi-capacity` is not a process of this build (its jobs run in the
worker), so it is listed in `absentComponents` with that reason.

**D8. Each target is also a threshold, and the API gives the result.** #311: the portal "does not parse the target text". The
catalog holds each target as a comparison and a figure; "under 1 business day" is read as 24 h, which the mockup's statuses
imply (9.5 h on target, 26 h off target). Every target stays `proposed` (docs/17). The portal shows a value that is not
measured with the mockup's "tracked" pill, as the mockup's "Backup freshness · unavailable" card does.

**D9. The monthly export is one calendar month in UTC, written once.** docs/02, "Worker jobs": "kpi_export | Monthly | KPI rows
for the 30-day KPIs", and "a monthly report from the database covers the rest by cluster and team". The job runs every day
and exports the last complete month when it has no row yet, so a month is exported after a worker outage too; the primary key
(month, KPI, scope, scope value) and `ON CONFLICT DO NOTHING` ("simply avoids inserting a row as its alternative action", the
PostgreSQL page above) keep a second run from changing it. Scopes: the instance, each cluster and each team that a request of
the month names; the quota efficiency for the instance and each cluster, from each cluster's last sweep of the month.

**D10. The decided requests are `decidedSince=7d`, newest decision first (#304).** #304 gives `decided=recent` "for example".
A window in days is the form of the other filters of the API (`createdSince=30d` of docs/02, `since=7d` of
`/policies/rejections`). A decision is an `approved`, `plan_auto_approved` or `rejected` event; a `:retry` is not one. With
`approver=me` it is 422: one lists pending requests, the other decided ones. The mockup's Approvals tab has the card
("Recently decided", `APV_RECENT`), so the portal shows it.

**D11. Not built: showback and the drift report.** docs/01 and docs/02 put showback in the Backlog ("Roadmap plugins":
"Showback | New plugin, showback | Cost per team, cluster and month | Backlog"). The drift report needs a detection that no code
makes (docs/17 `drift-events`).

## Migration

`0016_component_samples_and_kpi_exports.py` adds two tables and changes no other. Its downgrade drops them; the job writes the
last complete month again after an upgrade.

## Review and ruling

Reviewer 1: Codex (gpt-6.2-astra), on head `822c208a`: `review/reviewer-1-codex.md`, with its fix `review/reviewer-1-codex-fix.diff`.
It reports that it could not run the tests (`sysctl -n vm.loadavg` was refused in its sandbox), so its before and after results
are predictions. Reviewer 2: Fable, which checked each of reviewer 1's findings and fix lines against this record and the code,
ran the tests, and wrote the final patch, `review/reviewer-2-fable-fix.diff` (against `822c208a`), with the generated files
written again by the repository's scripts. Reviewer 2's report went to the coordinator as its final message; it is not a file
of this folder. The coordinator accepted reviewer 2's rulings in full, and the builder applied the patch as it is
(`patch -p1 -F0`; each file then equal to reviewer 2's copy, byte for byte).

The rulings on reviewer 1's sixteen findings, numbered in the order of its table:

| # | Finding | Ruling | What landed |
|---|---|---|---|
| 1 | High: readiness accepts schema 0015 while the routes and the job need 0016 | Accepted | `REQUIRED_REVISION = "0016"` (`core/db/__init__.py`); it moves with the renumber to 0017 after #910 |
| 2 | High: a cluster that moves environment relabels its earlier verdicts for a reader of the new environment | Rejected | Nothing |
| 3 | The unmanaged report's `clusterId` of a cluster outside the caller's environments answers 200 and an empty list | Accepted | 404 `cluster-not-found`, as for an unknown cluster |
| 4 | `decidedSince` can lose a long-pending request decided today behind the 5,000 newest submissions | Accepted | `RequestRepo.decisions_since` joins the requests and their decisions in one statement, filters and orders by the decision before the cap |
| 5 | Two sample writes of one pod can commit out of order | Rejected | Nothing |
| 6 | A slow writer vanishes after 90 s, and another pod prunes its row | Changed | `CMAPI_COMPONENT_SAMPLE_SECONDS` takes at most 30 (`settings.py`, docs/18), so no process samples less often than a reader expects |
| 7a | A restart between two samples can give a throttled share across two cgroups | Accepted | Any CPU counter that went down voids every rate of the pair (`component_samples.view`); D7 amended |
| 7b | Absent throttling fields become zeros when periods are present | Rejected | Nothing |
| 8a | A database outage loses the absent worker and capacity entries | Accepted | `absent_components` names them, with why, when the samples cannot be read |
| 8b | The tab says "healthy" and "all healthy" when no threshold was measured | Rejected: the owner's call; the words are the approved mockup's | Nothing |
| 9 | A `none-required` change counts as people's approval and as a namespace that people approved | Accepted | Neither lead-time KPI counts it; the creation report keeps `none-required` as its approval |
| 10 | The change failure rate dropped a failure that never reached a merge | Accepted | docs/17's numerator kept: a pre-merge failure counts when it finished; docs/17's cell and D3 amended |
| 11 | A status change between the queries can make a value disagree with its count | Changed | The export reads the quota rows once and computes each cluster's median from them; no snapshot transaction |
| 12 | One INSERT of a large export can pass PostgreSQL's 65,535 parameters | Accepted | `store` writes in batches of 1,000 and counts the rows written with `RETURNING` |
| 13 | Two creation records with the same cluster, name and time can be skipped by the cursor | Rejected | Nothing |
| 14 | `month=0000-01` raises an unhandled error | Accepted | 422 `validation-failed` |
| 15 | "Recently decided" is not read again after a decision on the open tab | Backlog | Nothing in this PR |
| 16 | A request that failed last month and merged after a retry this month has no cluster or team row | Accepted | `kpi_export.scopes` takes the requests merged in the month too |

The severity of each accepted or changed finding is reviewer 2's final one, in its report. Reviewer 2 also reported what
reviewer 1 missed (its M1 to M5); the parts of them in this PR are in its patch, among them docs/17's approval-turnaround cell
(the `approved` event, #889) and the tests
`test_approval_window_uses_decision_time_including_only_the_lower_boundary`,
`test_two_namespaces_with_multiple_verdicts_contribute_two_values_to_the_median`,
`test_a_process_may_not_sample_less_often_than_a_reader_expects` and the others that its patch adds.

**Open for the owner (no code changed).** The Prometheus metric `cmapi_change_lead_time_seconds` labels a `none-required`
request `approval="auto"`, while the database KPIs now count it in neither lead-time KPI (finding 9). The two disagree for
those requests until the owner says which population a `none-required` change belongs to.
