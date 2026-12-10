# Stream `cap`: capacity history and forecast, usage analysis, rightsizing and the placement backtest (stories #27, #29)

Part of story #27 (criterion 1: "Daily off-peak usage sweep produces documented verdicts with a 30-day shadow period; missing
data is explicit") and story #29 (criteria 1 to 3: opted-in rnd/qa rightsizing, traceable recommendations and weekly rebalance
reports, rightsizing PRs through the normal pipeline, a 30-day placement backtest with zero overcommit breaches, and automatic
decreases held until the owner's product decision).

The design is docs/02, "Capacity plugin (API side)", "Capacity service (cmapi-capacity)", "Cluster and fleet capacity",
"Placement" and "Roadmap plugins"; and docs/03, the whole of "Usage analysis". It is built as written in the embedded mode of
docs/01 ("One interface, two modes"): the worker runs the jobs and the API answers the routes; cmapi-capacity is not built.
This record holds the decisions the design left open, each with the source it rests on.

Written by the implementer (Opus 5.5, high) on 2026-12-02. Every source below was fetched that day.

## What is built

| Route | Permission | Module |
|---|---|---|
| `GET /api/v1/clusters/{c}/capacity/history?from=&to=&scope=&resolution=interval\|1h\|1d` | `capacity:read` | `capacity/history.py`, `plugins/capacity/router.py` |
| `GET /api/v1/capacity/history?groupBy=&env=&clusterId=&clusterSelector=&from=&to=&resolution=1h\|1d` | `capacity:read` | same |
| `GET /api/v1/capacity/forecast?groupBy=&env=&clusterId=&clusterSelector=` | `capacity:read` | same |
| `POST /api/v1/capacity:check` | `capacity:read` | `plugins/capacity/router.py` (the plan's `SimulatedCapacity.check`) |
| `GET /api/v1/clusters/{c}/namespaces/{ns}/usage?window=1d\|7d\|14d` | `capacity:read` | `capacity/usage.py`, `PromUsage.window` |
| `GET /api/v1/clusters/{c}/namespaces/{ns}/analysis?live=` | `capacity:read` | `capacity/sweep.py`, `capacity/advice.py` |
| `GET /api/v1/clusters/{c}/analysis/namespaces?verdict=&kind=&team=&sort=&limit=&cursor=` | `capacity:read` | same |
| `POST /api/v1/clusters/{c}/analysis/sweeps:run` | `operations:run` | `jobs/usage_sweep.py` |
| `GET /api/v1/clusters/{c}/analysis/recommendations?state=` | `capacity:read` | `capacity/advice.py` |
| `POST /api/v1/clusters/{c}/namespaces/{ns}/recommendations/{rid}:apply` | `quotas:write` (and `namespaces:write`, which the change itself needs) | `capacity/rightsizing.py` |
| `POST /api/v1/clusters/{c}/namespaces/{ns}/recommendations/{rid}:dismiss` | `quotas:write` | `capacity/advice.py` |
| `GET /api/v1/capacity/reports?kind=rebalance\|placement-backtest` | `reports:read` | `capacity/reports.py` |

Worker jobs: `usage_sweep` (now hourly, sweeping each cluster at its off-peak hour), `capacity_weekly` (the rebalance report and
the rightsizing loop), `placement_backtest` (daily). Migration `0016`: `recommendations` and `capacity_reports`.

## D1. The recommendation is docs/03's formula, which is the VPA recommender's method

docs/03 fixes the formula ("Recommended CPU requests are the CPU usage p95 × the environment's headroom factor, rounded up to
0.25 cores", memory "the memory peak × the headroom factor, rounded up to 256 MiB", quota "the larger of the recommended and the
current requests, × the environment's quota buffer"), so it is not reopened. The brief asked for the Kubernetes Vertical Pod
Autoscaler's method to be quoted against it:

- VPA recommender flags, <https://github.com/kubernetes/autoscaler/blob/master/vertical-pod-autoscaler/docs/flags.md>:
  `recommendation-margin-fraction` 0.15, "Fraction of usage added as the safety margin to the recommended request";
  `target-cpu-percentile` 0.9, "CPU usage percentile that will be used as a base for CPU target recommendation";
  `memory-aggregation-interval` 24h, "Default length of a single interval, for which the peak memory usage is computed";
  `cpu-histogram-decay-half-life` 24h, "The amount of time it takes a historical CPU usage sample to lose half of its weight".
- VPA recommender code, `pkg/recommender/logic/recommender.go`:
  `targetCPU := NewPercentileCPUEstimator(config.TargetCPUPercentile)` then `targetCPU = WithCPUMargin(config.SafetyMarginFraction, targetCPU)`.
- The VPA design proposal (kubernetes/design-proposals-archive, `autoscaling/vertical-pod-autoscaler.md`): CPU is sized so
  that the share of time usage exceeds the request stays low; memory so that "the probability of the container usage exceeding
  the request in a specific time window" stays low.

The two agree in shape: a percentile of observed usage plus a safety margin, memory from its peaks because it cannot be
throttled. docs/03 is the more conservative (CPU p95 against VPA's p90, memory's 14-day peak, margins 1.10 to 1.30 against
0.15) and keeps no decaying histogram: Thanos's 14-day window is the history. The factors are docs/03's "starting points"
(docs/03, "Decisions needed"), settable per environment in analysis.yaml (`headroomFactor`, `quotaBuffer`).

Two rules the design states and the code had to place:

- **The tier catalog's custom bounds.** A custom quota below `tiers.yaml` `custom.min` (2 cores and 4 GiB on nonprod) would be
  refused by the plan (`custom-out-of-bounds`). The proposal is raised to the minimum and to the step, and says so in its
  guardrails, so every recommendation can be applied.
- **The tier snap** ("snaps to the small, medium or large tier when within 10% of one") uses `TierCatalog.match(env, hard,
  0.10)`, which docs/02 already reserves for rightsizing, and only when the tier's values are not below the requests now
  ("Quota is never recommended below current requests").

## D2. The forecast: ordinary least squares over full days

docs/02: "fits a linear trend to 90 days of capacity_snapshots for quota committed and requested, and returns days until quota
headroom falls below 20% ... It returns insufficient-history until 30 days of snapshots exist"; and the endpoint table: "Days
until each group's commitment crosses its target".

- **The fit** is ordinary least squares, the method of Prometheus's own `predict_linear` (prometheus `promql/functions.go`:
  "linearRegression performs a least-square linear regression analysis on the provided SamplePairs. It returns the slope, and
  the intercept value"; functions documentation, `predict_linear`: "predicts the value of time series `t` seconds from now,
  based on the range vector `v`"). The snapshots are in PostgreSQL, not Prometheus, so the same fit is computed in Python.
- **The target** is capacity.yaml `targets.<env>.commitment` (warn and critical), the targets the built code holds; the
  roadmap's "20%" is the warn concept in that file (default 0.85, configurable), so both `daysToWarn` and `daysToCritical` are
  returned. A group of several environments takes the strictest target.
- **Which days count.** Only days on which every cluster of the group has a complete snapshot: a cluster's gap would otherwise
  read as a fall of the group's commitment. Fewer than 30 such days in the 90 is `insufficient-history`.
- Not built: the metric `cmapi_capacity_days_to_threshold` and its 30-day alert (docs/02 roadmap), which need a job to compute
  it on a schedule; a forecast is computed on read.

## D3. Off-peak: an hourly job, each cluster at its own region's hour

docs/03, "Running the sweep": "Off-peak in each cluster's region, one cluster at a time". The design names no time and no time
zone. Chosen:

- analysis.yaml `offPeak: {hour: 2, timezone: UTC, regions: {<region>: <IANA zone>}}`. A cluster's region is its clusters.yaml
  label `region` (#264). 02:00 local is the conventional maintenance hour; it is a default, not a rule.
- The recurring `usage_sweep` runs every hour on the hour and sweeps each cluster whose local hour it is and that was not swept
  in the last 20 hours. A cluster not swept for 36 hours is swept at once, at any hour: a worker that was down at 02:00 sweeps
  late rather than skip a day. A cluster never swept is swept at once.
- Time zones come from Python's `zoneinfo` (<https://docs.python.org/3/library/zoneinfo.html>): "By default, zoneinfo uses
  the system's time zone data if available; if no system time zone data is available, the library will fall back to using the
  first-party tzdata package"; "If neither system data nor tzdata are available, all calls to ZoneInfo will raise
  ZoneInfoNotFoundError". `UTC` needs no time zone database; any other name that the image cannot load stops the start with a
  named problem, never a silent UTC. Whether the UBI image carries the database is not verified here (no image builds on the
  Mac): filed as a Low issue.

## D4. The shadow period

docs/03: "Shadow period: verdicts and recommendations run for 30 days before teams see them, and platform leads review the top
20 by freed capacity."

- **Its start** is the cluster's first stored sweep (`min(analysis_sweeps.day)`), so it needs no setting and starts again for a
  new cluster. Its length is analysis.yaml `shadowDays`, 30 by default, 0 to 90.
- **Platform leads** are the holders of `reports:read` in the cluster's environment (`cmapi-operator`, `cmapi-admin`; docs/14).
  They see everything from the first day. Anyone else gets, during the period: in `GET /api/v1/quotas`, the verdict
  `insufficient-data` with a reason that names the shadow period and the new field `verdictShadowUntil`; in the analysis
  routes, `state: shadow` with `shadowUntil` and no verdict; no recommendation; and 404 `recommendation-not-found` on `:apply`
  and `:dismiss`. The weekly loop sends and opens nothing for a cluster in its shadow period.
- "the top 20 by freed capacity": `GET .../analysis/recommendations` lists the largest freed CPU quota first.
- The service suite's instance sets `shadowDays: 0` (`tests/service/conftest.py`), so the tests of the verdicts from #310 read
  them from the first sweep as before; the shadow period has its own tests.

## D5. `POST /api/v1/capacity:check` answers 200 with the plan's status

docs/02 names the route ("POST /capacity:check and /api/v1/capacity:place stay in the API") and the check's outcomes ("fits
when the increase is within quota headroom; warn when it leaves under 20% headroom ...; exceeds returns 422
capacity-exceeded"). The 422 is what a *plan* answers. A check asked on its own is a read with a body: it answers 200 with
`status` fits, warn, exceeded or unknown, so a caller can ask "would this fit?" without treating "no" as an error. It runs
`SimulatedCapacity.check`, the plan's own arithmetic, and holds nothing. It is advisory: with `namespace`, it sizes the
increase from the quota in the cluster's watch, while a plan's dry run sizes it from the quota in Git, so the two can differ
while the cluster lags behind Git (sync lag). The dry run of the change is the answer a request gets. It is a POST because
the size is a body (a tier or custom values), like `:place`; it has no dry run (400 `dry-run-not-supported`), being a read.

## D6. The usage read

`GET .../namespaces/{ns}/usage` takes docs/02's `window: Literal["1d", "7d", "14d"]`. It runs docs/03's queries at one instant
(`GET /api/v1/query`, <https://prometheus.io/docs/prometheus/latest/querying/api/>: "`time=<rfc3339 | unix_timestamp>`:
Evaluation timestamp"; "An array of warnings may be returned if there are errors that do not inhibit the request execution",
which cmapi treats as a failure, as thanos.py already does), adds the "Requests and limits now" query of docs/03, and the quota
from the API's watch ("Quota comes from the API, not Thanos"). It answers only for a namespace that the cluster's watch holds
as managed: a platform namespace is not cmapi's to analyse, and the scope rule is the environment's (docs/01, Lists: "there
is no team or namespace-name scope").

## D7. The rightsizing loop and its switch (story #29, criterion 3)

Story #29: "Automatic decreases require the outstanding product decision before activation"; docs/01 lists it among the open
questions ("Can teams opt in to automatic rnd and qa decreases with cmapi.net/rightsizing: auto?").

- analysis.yaml `rightsizing.autoApplyDecreases`, **false by default**. While false, the weekly loop opens no request: every
  open recommendation goes to its team DL (`cmapi.net/team-dl`; email when integrations.yaml has SMTP, else recorded as
  `notifiedOn` and shown on the routes), and an opted-in one says that its namespace opted in.
- `rightsizing.environments`, default rnd and qa where the instance serves them (story #29: "Only opted-in rnd/qa
  namespaces"); dev may be named, since docs/03 gives dev the rnd column ("dev ... uses the rnd column until its own
  thresholds are agreed"); uat and prod are refused at the start (docs/03: "Rightsizing decreases may auto-approve ...
  uat No, prod No").
- With the switch on, the loop applies an open recommendation only when: its environment is listed, its namespace carries
  `cmapi.net/rightsizing: auto` now, it lowers quota and raises none, it is not advice-only, it was made with no risk verdict
  (docs/03: "its guards are no risk verdict and at most 50%"), and the cluster is past its shadow period.
- **The request is cmapi's own.** `Pipeline.plan_rightsizing` plans the ordinary namespace change with the requester
  `cmapi-rightsizing`, as `plan_expiry_delete` does with `cmapi-expire-check`: no token stands behind it, so no role is
  checked. The name is reserved like the expiry's (`core/identity/claims.py`, `RESERVED_NAMES`): a token that carries it is
  401. The approval rules decide the request with the facts `rightsizing`, `rightsizingDirection` and
  `rightsizingRiskVerdict` beside the plan's own, which threshold expressions may read. A rightsizing decrease always needs
  an approver: where the environment's rule needs none (rnd: `change: 0`), one approver is added, unless an auto-approval
  policy that names `reason: rightsizing` approves it (`core/approvals.py`); a broader policy does not match it. No such
  policy is shipped in approval-rules.yaml: that policy is part of the owner's decision.

## D8. The weekly rebalance report

docs/02: "Weekly rebalance report | Clusters above their target utilisation, with candidate namespaces to move and where";
"moving a namespace between clusters is a migration and is never automatic". capacity.yaml has targets for commitment only;
utilisation targets (docs/02's example `utilisation: {warn: 0.70, critical: 0.85}`) are not read by any built code, and
utilisation needs a usage source. So a cluster is "above its target" when its commitment is at or above its environment's
`targets.commitment.warn`; its utilisation is reported beside it where a snapshot measured it. Candidates are its managed
namespaces by committed quota (the quota ledger), largest first, until moving them would bring it under the target, at most
five; each with the cluster of the same environment that stays under its own target after the move, or none and why. It is
advice: nothing opens a request.

## D9. The placement backtest

docs/02: "A backtest job replays 30 days of snapshots. For each placement it checks whether the chosen cluster would ever have
exceeded its overcommit limit, and whether a better-scored cluster existed with the data available at the time. The target is
zero overcommit breaches."

- A placement is a hold that `POST /capacity:place` took (`capacity_reservations.placement_id`), claimed or not.
- A breach is a complete snapshot of the chosen cluster, at or after the placement, whose committed quota is above the
  cluster's size × overcommit, the Capacity tab's arithmetic.
- The better-scored check runs `core/placement.py`'s own `rank` on each cluster of the environment as its newest complete
  snapshot before the placement showed it, with the holds active at that instant. Two inputs of the live ranking are not
  replayed: the 14-day usage p95, which the live ranking derives from the stored snapshots and the replay does not derive
  again as of each placement, and the team's namespaces, which were not stored. So the replay scores every cluster without
  usage headroom and team affinity, and the report names them in `notReplayed`. Today's weights and overcommit are used.
  A placement with no snapshot to compare since it was made is `breached: null`, and the target is then not known (`met`
  null), never met by default. A cluster that ranks first only by the tie-break of names is not "better scored".
- The daily job stores the report (`cmapi/src/cmapi/jobs/placement_backtest.py:27`). It set `cmapi_placement_backtest_breaches`
  (docs/02, "Metrics") until #1075. Since #1075 each worker pod reads the breach count of the newest stored report into it
  (`cmapi/src/cmapi/worker.py:135-136`).

## D10. Storage

`recommendations` has docs/03's columns, with `dismissed_by_sub UUID` as `state_by` and `state_by_sub` (text, as
`change_requests.requester_sub`; a service account's subject need not be a UUID), and with columns added for traceability:
`environment`, `direction`, `evidence`, `opted_in`, `state_at`, `notified_on`. `capacity_reports` holds one report per kind
and period end. Both are in the cmapi schema, as 0010's and 0012's tables are, and kept 13 months. Migration 0016 is a new
file; no applied migration is edited.

## D11. Applying a recommendation is a namespace change, with its rules

docs/03: ":apply opens an ordinary quota PATCH through the pipeline, with the evidence ... in the PR body". docs/04, "Rules
for each call", asks a change of a namespace for an Idempotency-Key and If-Match, and offers `dryRun`; `:apply` takes all
three. The recommendation records the quota it was made from; when Git's quota has moved since, `:apply` is 409
`recommendation-stale` and the recommendation is superseded. The request and the recommendation's move to `applied` are one
transaction. The PR body carries the evidence through the request's justification.

## D12. The stored reports' route

The design names the reports and not their path. They are capacity data for platform leads, so they are `GET
/api/v1/capacity/reports?kind=` under the capacity plugin, with `reports:read` (`cmapi-operator`, `cmapi-admin`), and not
under `/api/v1/reports/*`, which the reports plugin (story #27, the parallel stream) owns. Each row of a report names its
environment, and only the rows of the caller's environments are returned.

## D13. The fleet routes take GET /capacity's filters and docs/02's clusterSelector

`GET /api/v1/capacity/history` and `/forecast` take `groupBy`, `env` and `clusterId` as the built `GET /api/v1/capacity` does,
and docs/02's `clusterSelector` as `key=value` terms, comma-separated, over the clusters.yaml labels (and `environment`).

## Not built, and why

- The per-workload query and the workload hints (docs/03, "Workload hints"): `workloads` is null and named in `notMeasured`.
- The verdicts no-quota, requests-undersized, cpu-throttled, memory-limit-risk and zone-skew (#703), named in `notMeasured`.
- The reconciliation drift check and the recommendation backtest of docs/03, "Proving it is accurate", the metrics
  `cmapi_analysis_*` and `cmapi_recommendations{state}`, `GET /api/v1/analysis/summary`, `GET /api/v1/analysis/apps/{app}`,
  `persistNamespaceDaily`: not in this stream's brief.
- The cmapi-capacity service and its remote mode (docs/02): the embedded mode runs everything.
- The portal: the brief names no screen.

## Review and ruling

Reviewer 1: Codex (gpt-6.2-astra), on an export of head `8d47e144`; its report is `review/reviewer-1-codex.md`. Reviewer 2:
Fable, who checked each finding and each line of reviewer 1's fix against the design and the code, ran the tests, and wrote
the final patch `review/reviewer-2-fable-fix.diff` (against `8d47e144`). The coordinator accepted reviewer 2's rulings in
full. The implementer (Opus 5.5) applied the patch unchanged (`patch -p1 -F0`; every file but the generated ones equals
reviewer 2's tree byte for byte) and regenerated the generated files with the repository's scripts.

The rulings, by reviewer 1's finding, as reviewer 2's patch carries them (reviewer 2's text report went to the coordinator):

| Finding (reviewer 1) | Ruling | What the final patch does |
|---|---|---|
| H1 dev accepted in `rightsizing.environments` | Rejected | docs/03 gives dev the rnd column; dev may be named, uat and prod never (D7) |
| H2 a rightsizing decrease can need no approver (rnd `change: 0`) or match a broad policy | Changed | One approver is added unless a policy naming `reason: rightsizing` approves it; a broader policy does not match (`core/approvals.py`); test in `tests/core/test_approvals.py` |
| H3 `:apply` superseded stale advice before the namespace-write check and the If-Match | Changed | `namespaces:write` and If-Match are checked on the folder read before anything changes |
| H4 the stored reports leaked other environments' skipped clusters and totals | Changed | `capacity/reports.py`, `scoped`: every list cut to the reader's environments, the summary counted again from what is left |
| H5 `live=true` before the first sweep reached teams before any lead review | Changed | With no sweep stored, the shadow period is taken to start today |
| H6 advice made when the cluster was in another environment | Changed | A recommendation acts only in the environment it was made in (`:apply`, `:dismiss`, the loop); the sweep makes it again |
| H7 the 30-day quiet rule read `quotaIncreasePct` as a mapping | Changed | A merged request changed the quota when its ResourceQuotas differ from Git's before it (the plan's `files` and `prev`) |
| H8 a tier snap could break the guardrails | Changed | The guardrails are checked again on the tier's own values; a custom quota the catalog refuses is not recommended; a changed tier is stale; the loop refuses a change that raises or removes another bound |
| M1 the rightsizing facts were unknown to threshold expressions | Accepted | `core/expression.py` knows them |
| M2 decisions on insufficient evidence; expired advice still applicable | Changed | A namespace with insufficient data on any resource gets no recommendation; `:apply` and the loop refuse advice past its 14 days |
| M3 two identical concurrent applies | Rejected | |
| M4 `capacity:check` sizes from the watch, a plan from Git | Rejected | D5 now says the check is advisory |
| M5 a second sweep on one local date | Rejected | |
| M6 overlapping sweeps and loops; one SMTP failure undoes a run | Changed | One sweep of a cluster at a time (an advisory lock); rows moved only under their lock and when still open; the job fenced; a refused email logged and retried next run |
| M7 a backtest with no observation reported "met"; lapsed holds; ties | Changed | `observations`, `breached: null`, `met: null` when unknown; a hold is active only before its expiry; a tie is not "better scored" |
| M8 rounded coverage let a forecast count a day with a cluster missing | Accepted | Integer counts decide (`included == matching`) |
