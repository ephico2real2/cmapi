# PR 910 · Reviewer 1 · 2026-12-02

**Request changes.** The default switch is off and the worker name is reserved. Enabling the switch in the submitted version can nevertheless open and deliver a system request in dev, or deliver an rnd request without a human decision or an owner-selected rightsizing approval policy. There are independent defects on the read side, including a cross-environment report disclosure and a passing placement backtest with no observations.

All locations below identify the original `head/`. Source paths beginning with a module directory are relative to `cmapi/src/cmapi/`. The fixes and regression tests are in `export/`. The appendix reproduces the complete unified diff. **Every test mentioned is not run**, including the migration comparison and both versions of the new regressions. The requested load probe returned `Operation not permitted`. No database, cluster, Git operation, or mutation run was used. TokenSave reported that the snapshot was unindexed, so source inspection used the supplied files.

## High findings

| Location in head | Scenario and consequence | Fix and regression witness (not run) |
|---|---|---|
| `capacity/verdicts.py:204`, `capacity/rightsizing.py:124` | The exclusion list accepts dev, and in fact any served name other than uat/prod. The service test at `tests/service/test_capacity_analysis_27_29.py:238` actively enables dev and expects delivery. D7's allowance conflicts with the decided rnd/qa boundary. | Accept only a served subset of rnd/qa. The configuration test now rejects explicitly served dev. The opt-in and switch tests exercise an rnd cluster. |
| `core/pipeline.py:596`, `core/approvals.py:256`, `deploy/helm/cmapi/config/approval-rules.yaml:9` | The worker does ask the approval engine. But rnd change can require zero slots. With no matching policy or added threshold, the engine returns `none-required`. A broad namespace policy can also match. The original end-to-end test expects sync without an approval. | Require a person when the worker request lacks an applicable policy specifically matching the rightsizing reason. Preserve all ordinary thresholds, pause and quota checks. No policy is shipped. The approval tests exercise the empty-slot and broad-match paths. The rnd service test now checks pending approval, accepts a decision from a separate approver, then checks delivery. |
| `plugins/capacity/router.py:898`, `:911`, `:920` | A quotas writer can supersede stale advice before the namespace-write check. A missing or obsolete If-Match can also change the row. A replay bypasses the second permission. A multi-tag header could match different revisions in the two Git reads. | Check both permissions up front, evaluate the supplied precondition on the inspected folder, then plan against that single revision. Preserve PATCH's original-tag replay behavior. See the missing/wrong header and missing namespace-write tests. RFC 9110 says to evaluate If-Match “prior to performing the method”. [RFC 9110 §13.1.1, June 2022](https://www.rfc-editor.org/rfc/rfc9110.html#section-13.1.1) |
| `plugins/capacity/router.py:1021`, `capacity/rebalance.py:65` | An environment-limited reports reader receives the names and reasons of every skipped cluster and the whole fleet's aggregates, including other environments' breaches. Filtering the primary rows does not protect either channel. | Tag skipped and measured clusters at write time, filter both lists, recompute the summary over the allowed rows, and retain the documented anonymous hidden count. Legacy unscoped skips are withheld and an unreconstructable legacy population is null. Mixed-environment rebalance and backtest regressions exercise this. |
| `plugins/capacity/router.py:721`, `:732`, `capacity/sweep.py:208` | Before the first stored sweep there is no start day. A non-lead asking for live analysis can receive an immediate risk or waste verdict before the required lead review even begins. | Gate live judgement before calling the metrics source. The pre-first-sweep test enables metrics and sets 30 shadow days. The post-first-sweep test covers live, stored, lists, Quotas, apply and dismiss. |
| `plugins/capacity/router.py:719`, `:781`, `:854`, `:868`, `plugins/quotas/__init__.py:96` | If a cluster ID moves environments, checking today's cluster policy alone serves recommendations and stored verdict evidence from its former environment. An ID-based write can act on historical advice. | Scope stored recommendations and verdicts to their recorded environment as well as the path. Apply the same check in Quotas and the worker. The previous-environment tests use a prod record and a dev cluster. |
| `capacity/advice.py:48`, `core/tiers.py:312` | A merged custom-to-custom increase produces a numeric maximum percentage. Calling `.values()` on it aborts the sweep transaction. A decrease with any unchanged sizable key has maximum zero and can quietly escape the 30-day hold. | Read the scalar and compare the recorded before/after ResourceQuota hard quantities when the maximum is inconclusive. The quiet-period regression includes both a numeric increase and a zero-maximum decrease, plus a no-change control. |
| `capacity/recommend.py:148`, `capacity/advice.py:161`, `capacity/rightsizing.py:48`, `:172` | Example – half of 33 cores rounds up to 17, which can snap to a 16-core tier. The PR sets 16, the advice reports 17, and the actual decrease exceeds 50%. The catalog or the pods hard can also change between sweep and apply. | Evaluate and publish the resolved tier amounts, preserve pods, and enforce per-resource request, direction, churn and half-step guards on the snap. Fall back to a valid custom quota. Check the rendered proposal on both apply paths and prevent an automatic change from removing or increasing another quota bound. Tests exercise the 33-core case and a stored tier whose rendered value has changed. |

## Medium findings

| Location in head | Scenario and consequence | Fix and regression witness (not run) |
|---|---|---|
| `core/expression.py:26`, `capacity/rightsizing.py:99` | D7's new approval facts are stored but rejected as unknown in threshold expressions. | Register the three documented fact names. The expression regression compiles and evaluates a rule over all three. |
| `capacity/recommend.py:105`, `capacity/rightsizing.py:123`, `plugins/capacity/router.py:906` | A CPU waste verdict can coexist with unknown memory quota history. The old proposal treats the missing risk assessment as clear. A subsequent failed sweep leaves earlier advice open. With no complete sweep for two weeks, the displayed expiry passes but the advice remains actionable. | Hold proposals on insufficient evidence, require a successful latest sweep for automatic submission, and check expiry on consumption. The partial-history, failed-sweep, and expiry tests distinguish these cases. |
| `plugins/capacity/router.py:902`, `:925` | Two identical applies both miss the first replay lookup and plan. The loser of the row lock receives a conflict for an already-applied recommendation instead of the winner's request ID. | Repeat the caller/key/fingerprint lookup under the row lock before charging the team or checking state. The two-thread test synchronizes after planning and expects the same request from both calls. |
| `plugins/capacity/router.py:611`, `core/pipeline.py:543` | With 8 cores in Git and 2 in a lagging watch, checking a 16-core tier assesses 14 additional cores. PATCH assesses 8. Both invoke the same checker with different inputs and can disagree on whether the size fits. | Use the namespace's Git binding quota for the delta. Continue to use the ledger for fleet commitments and reservations. The drift regression holds Git constant and changes the watch. |
| `capacity/sweep.py:200`, `jobs/usage_sweep.py:51` | A catch-up sweep at 01:00 followed by a configured 23:00 off-peak hour qualifies twice on one local date. A long run also schedules its successor against the hour when the run started. | Compare local dates in the region's zone in addition to the 20-hour gap, and find the next hour from completion. The local-day regression has different UTC dates and equal Chicago dates. Explicit runs deliberately replace the day's verdicts. |
| `jobs/usage_sweep.py:38`, `capacity/sweep.py:112`, `capacity/advice.py:140`, `capacity/rightsizing.py:111` | An explicit and a recurring sweep have different job identities. Both can replace the same daily data or insert an open recommendation. A concurrent sweep or weekly loop can also overwrite a dismissal or mail twice after reading the same open row. One SMTP exception rolls back earlier notification stamps. | Serialize sweep decisions by cluster before checking due time. Lock open recommendations in deterministic order in both writers, fence the weekly worker before external effects, and isolate relay errors. Batch replacements and retention deletes. Regression tests hold a real conflicting transaction lock and exercise a relay failure. PostgreSQL transaction-level locks “are automatically released at the end of the transaction”. [PostgreSQL 16 explicit locking, accessed 2026-12-02](https://www.postgresql.org/docs/16/explicit-locking.html#ADVISORY-LOCKS) |
| `capacity/backtest.py:75`, `:112`, `:153`, `:168` | No complete post-placement measurement yields zero breaches and `met: true`. A hold reclaimed after expiry is counted as active in the intervening time. Reading peers' snapshots and holds again for each placement creates up to about 5,000 × (1 + 3 × peers) SELECTs. Tied scores also appear as better scores. | Fetch placements, snapshots (including the preceding sample), and intersecting holds in three reads for a nonempty replay. Use event times, enforce both ends of each hold, and separate unknown observations from a measured zero. Compare scores and replay the as-of usage percentile. The bulk/empty-observation, expired-hold and historical-percentile tests cover the changed decisions. |
| `capacity/history.py:181` | At 24,999 of 25,000 clusters, the rounded display coverage is 1.0. Thirty such days can yield a forecast although a member is missing every day. | Compare the integer membership counts for eligibility. The rounded-coverage regression uses 30 such days. |

## Verification of the six claims

**Migration 0016.** Static confirmation. `core/db/migrations/versions/0016_recommendations_and_capacity_reports.py:40` creates two empty tables. It has no backfill and edits no existing rows. The FK points to the existing request key. Lines 70–86 define one open recommendation per cluster/namespace, a cluster/state lookup, namespace chronology, and a report key supporting latest-by-kind. Downgrade at line 89 drops both new tables and their indexes. This restores the old schema and discards the new advice, dismissal history and reports. It cannot reconstruct who dismissed an item. Existing writes can briefly contend with the FK DDL. Columns, nullability, CHECKs, FK, composite key and index predicates agree with `core/db/models.py:420` and `:460`. Readiness requires 0016 at `core/db/__init__.py:87`. The parity suite compares PostgreSQL index and constraint definitions as well as Alembic metadata at `cmapi/tests/service/test_models_match_migrations.py:54,125,141`. A populated upgrade, downgrade and re-upgrade remain runtime checks. [Alembic operations reference, accessed 2026-12-02](https://alembic.sqlalchemy.org/en/latest/ops.html#alembic.operations.Operations.drop_index)

**Identity and approval.** `core/identity/claims.py:32,46,86` reserves the username case-insensitively, checks the exact opaque subject, and strips the service-account prefix before checking the effective username. Missing preferred_username falls back to sub. `core/identity/checks.py:116` rejects a reserved directory entry for delegated filing. No public route binds the Python `system` or `extra_facts` keyword arguments. `core/pipeline.py:349,364,380,594` distinguishes the normal token call from the worker-created Requester. Only `capacity/rightsizing.py:172` calls the worker entry. The facts added by that caller have fixed names, leave existing plan facts intact, and go through the normal decision and submit path. A human apply uses the human requester. The high approval finding is a real zero-slot outcome with the genuine worker, independent of token impersonation.

**Routes.** The following lines are in `plugins/capacity/router.py` unless indicated. The runtime dependencies and environment checks determine access. The generated permission map alone does not enforce them.

| Route | Runtime check and result |
|---|---|
| Cluster history (478), fleet history (523), forecast (554) | capacity:read. Cluster helper (289) hides unserved or unauthorized clusters. Fleet helper (439) filters allowed environments, checks explicit env/cluster IDs, then applies label selectors. |
| Capacity check (588), namespace usage (650) | capacity:read in the cluster environment. Check takes no reservation. Usage requires a managed namespace at 662. The check baseline defect is separate from authorization. |
| Namespace analysis, including live (698), and namespace list (750) | capacity:read. The stored results and recommendation lists are hidden during shadow, with reports:read checked for that environment (638). See the before-first-sweep and historical-environment findings. |
| Run sweep (818) | operations:run globally and in the cluster environment, followed by the capacity plugin check and an audited one-off job. |
| List recommendations (843), apply (884), dismiss (972) | Listing requires capacity:read. Both writes require quotas:write in the path environment, validate the resource identity, and hide shadowed IDs. Apply needs namespaces:write, If-Match and a caller-bound key on submit. Dry run only plans. Dismiss locks the row and checks the end date. See the early mutation, replay and stored environment fixes. |
| Reports (1004), Quotas list (`plugins/quotas/__init__.py:59,67,96`) | Reports requires reports:read for each visible environment. The original skipped/summary fields escaped that filter. Quotas uses objects:read for rows and reports:read for shadow visibility before deriving facets. |

**Numerical and time rules.** At `capacity/recommend.py:119`, CPU uses p95 × headroom rounded up to 0.25 cores, memory uses peak × headroom rounded up to 256 MiB, and quota buffers the larger of recommended and current requests. This is VPA-style. Upstream's default CPU target is p90, with a 0.15 margin described as “Fraction of usage added as the safety margin to the recommended request”. Its implementation applies `targetCPU = WithCPUMargin(config.SafetyMarginFraction, targetCPU)`. The fixed time window, percentile, tier rounding and guardrails belong to docs/03. [VPA flags, accessed 2026-12-02](https://github.com/kubernetes/autoscaler/blob/master/vertical-pod-autoscaler/docs/flags.md) · [VPA recommender, accessed 2026-12-02](https://github.com/kubernetes/autoscaler/blob/master/vertical-pod-autoscaler/pkg/recommender/logic/recommender.go)

`capacity/history.py:156,178` computes centered covariance divided by variance, evaluates the fit at today's date, gives zero days for a reached target and null for a non-rising trend below it. It needs 30 usable measurements per fit. “Full day” in D2 means at least one complete snapshot per member that day. It does not mean 24 hours of interval coverage. Prometheus calls its method “a least-square linear regression analysis” and evaluates the intercept at a reference time. The cmapi fit uses days as its time unit. [Prometheus linearRegression and predict_linear, accessed 2026-12-02](https://github.com/prometheus/prometheus/blob/main/promql/functions.go)

`capacity/verdicts.py:91,174` validates the regional zone, special-cases UTC, and uses the configured fallback zone. `capacity/sweep.py:196` converts the aware evaluation instant. DST can repeat or skip a wall-clock hour. The existing anti-repeat and 36-hour catch-up rules cover repeat/late operation, subject to the same-date correction above. Python documents that “when converting from another time zone, the fold will be set to the correct value”. [Python zoneinfo, accessed 2026-12-02](https://docs.python.org/3/library/zoneinfo.html#using-zoneinfo)

`capacity/usage.py:309,382` returns unavailable on a metrics failure and insufficient-data for missing coverage, low coverage or missing sizing samples. Unmeasured optional fields are null. `capacity/history.py:47,114` propagates unknown gauges through means and sums. The backtest counts breached **placements** once each in `breaches` and counts offending resource/snapshot pairs in `breachRows`. Two bad resources in three snapshots of a single placement produce 1 and 6 respectively. No observed breach cannot establish the target when there was no usable post-placement observation. Live ranking's usage statistic actually comes from retained snapshots at `capacity/snapshots.py:329`; D9's assertion that it cannot be reconstructed is incorrect. Historical team affinity, original placement selectors, original amounts overwritten by a claim, namespace-level observed holds and historical policy still limit the ranking comparison. `core/db/repo.py:551` demonstrates the in-place claim. An alternative ranked first is conditional on those replay assumptions.

**Workers and scale.** `worker.py:69,111` and `core/db/repo.py:341,354` deduplicate and lease one pending job. This protects two workers competing for the same scheduled row. It does not serialize a manual and a recurring job with different keys. Report writes upsert on kind/period end at `capacity/reports.py:18`, so a rerun produces one stored report for that period. A weekly notice is an external effect. Transaction and row locks suppress concurrent sends for a committed run. SMTP acceptance followed by loss of the database transaction still permits redelivery. The service cannot establish exactly-once SMTP delivery from a database stamp alone.

For 5,000 namespaces the sweep uses cluster-wide metrics vectors and set-based input reads. Storage costs scale with the number of verdicts and recommendations. The patch removes one flush per superseded namespace and per-row retention deletes. Weekly report snapshot reads are grouped by cluster set and namespace quota lookups use the in-memory ledger. With automatic decreases off, the weekly loop has set-based discovery. With the switch on, each applied request necessarily executes its own plan, submission, capacity check and audit. Total writes and workflow calls are not constant. Replay now uses at most three SELECTs, but the in-memory history, scoring work and size of verbose breach evidence still grow with the input. No measured latency, execution plans or performance claim for a 5,000-namespace deployment.

**Test sensitivity.** Static assertion review refutes the blanket claim that every guard is independently tested. No mutation results were measured.

| Original tests | What the assertions distinguish, and where a guard can disappear unnoticed |
|---|---|
| `test_capacity_rules_27_29.py:41–119` | Concrete CPU/memory rounding, cap, churn, risk hold and quiet period have checked outcomes. The request floor example already satisfies the floor via max × buffer. Prod plus increase conflates two reasons for advice-only. The original snap test returns a constant tier without testing its actual quota. The quiet-period test injects a boolean and never reads persisted plans. |
| `test_capacity_rules_27_29.py:130–166,193–223` | Region and hour, short elapsed gap, overdue/first sweep, shadow boundaries, configuration validation, sums, missing members, slopes and crossings are checked. The new date, tier-snap, sparse-history and rounded-coverage cases separate additional guards. |
| `test_capacity_analysis_27_29.py:85–206` | Checks actual storage, evidence, supersession, filters, sequential replay, stale advice, dismissal and sync. The original worst-first list has only one element. Existing apply tests use a principal with both rights. They do not distinguish a denied namespace permission on early paths or concurrent replay. |
| `test_capacity_analysis_27_29.py:224–347` | Checks default-off configuration and no opened request, the opt-in transition, exact reserved username, post-sweep shadow, lead visibility, immediate re-run suppression, sweep permission, and unavailable metrics. Originally dev is expected to succeed; switch-off can also pass because of the wrong environment. The patch uses eligible rnd, includes a genuine human approval, and exercises live before first sweep and hidden dismiss. A passing exact-username test alone cannot certify every subject and service-account form. |
| `test_capacity_analysis_27_29.py:370–477` | Checks grouped history, forecast, deltas and one placement/one resource crossing. That example cannot distinguish counting affected placements from counting breach rows. A report reader with no reports role exercises the entry permission only. The new tests distinguish scoped totals, absent observations, unbounded SQL reads and a divergent watch baseline. |
| `test_usage_review_707.py:293`, `test_usage_verdicts_310.py:312` | The schedule change is intended. Retention is still asserted with metrics disabled. The integration test still demands one winner, one completed job and one successor. The original timing assertions allow almost any delay within the next hour and do not establish a local-day invariant. A single queued job also does not exercise the manual-versus-recurring overlap. |

**Low, report only.** `capacity/verdicts.py:91` fails startup with a named zone error when the configured IANA database is unavailable. Whether the deployed UBI image contains the required zones remains unverified. `capacity/history.py:98` emits buckets only for stored timestamps. An entirely empty interval is a gap in the series, whereas an explicitly incomplete row yields a null point. Consumers should preserve that distinction. `tests/service/test_capacity_analysis_27_29.py:117` checks a one-row “worst first” result, which would survive reversing the severity order.

## Complete fixes and regression tests

The following is the complete patch relative to the supplied head. Regression names and assertions describe expected before/after behavior. All are **not run**.

````diff
--- a/cmapi/contract/openapi.json
+++ b/cmapi/contract/openapi.json
@@ -16270,7 +16270,7 @@
     },
     "/api/v1/capacity/reports": {
       "get": {
-        "description": "The weekly rebalance report (docs/02: \"Clusters above their target utilisation, with candidate namespaces to move and\nwhere\") and the placement backtest (docs/02: \"A backtest job replays 30 days of snapshots ... The target is zero overcommit\nbreaches\"), as the worker stored them (capacity_weekly, placement_backtest). Each row of a report names its environment;\nonly the rows of the environments where the caller holds reports:read are returned, and `summary.hiddenRows` counts the\nothers. The summary's other figures are the whole report's.\n\n**Requires** `reports:read`.",
+        "description": "The weekly rebalance report (docs/02: \"Clusters above their target utilisation, with candidate namespaces to move and\nwhere\") and the placement backtest (docs/02: \"A backtest job replays 30 days of snapshots ... The target is zero overcommit\nbreaches\"), as the worker stored them (capacity_weekly, placement_backtest). Each row of a report names its environment;\nonly the rows of the environments where the caller holds reports:read are returned, and `summary.hiddenRows` counts the\nothers. The summary describes the visible rows.\n\n**Requires** `reports:read`.",
         "operationId": "capacity_capacity_reports",
         "parameters": [
           {
@@ -16319,18 +16319,22 @@
                       "body": {
                         "from": "2026-11-02",
                         "notReplayed": [
-                          "usageHeadroom",
                           "teamAffinity",
-                          "maxNamespaces"
+                          "maxNamespaces",
+                          "placementConstraints",
+                          "observedNamespaceHolds",
+                          "originalAmountsOfClaimedHolds",
+                          "historicalClusterPolicy"
                         ],
                         "placements": [
                           {
                             "betterScored": null,
-                            "breached": false,
+                            "breached": null,
                             "breaches": [],
                             "chosenExcluded": null,
                             "clusterId": "CRC",
                             "environment": "dev",
+                            "observations": 0,
                             "placedAt": "2026-12-02T17:20:24.500506+00:00",
                             "placementId": "pl-20261202-facad9bf",
                             "replayedFirst": "CRC",
@@ -16347,9 +16351,10 @@
                         "breachRows": 0,
                         "breaches": 0,
                         "hiddenRows": 0,
-                        "met": true,
+                        "met": null,
                         "placements": 1,
                         "target": 0,
+                        "unknown": 1,
                         "windowDays": 30
                       }
                     }
--- a/cmapi/src/cmapi/capacity/advice.py
+++ b/cmapi/src/cmapi/capacity/advice.py
@@ -22,7 +22,7 @@
 from typing import Any, Iterable, Mapping
 from uuid import UUID
 
-from sqlalchemy import select
+from sqlalchemy import delete, select
 from sqlalchemy.orm import Session
 
 from cmapi.capacity.recommend import (EXPIRES_AFTER_DAYS, QUIET_DAYS, QUOTA_KEYS, RESOURCES, TIER_TOLERANCE, Proposal,
@@ -30,6 +30,7 @@
 from cmapi.capacity.sweep import ClusterSweep, quota_now
 from cmapi.capacity.verdicts import AnalysisSettings
 from cmapi.core.db.models import OPEN_STATES, ChangeRequestRow, RecommendationRow
+from cmapi.core.render.manifests import objects_of
 from cmapi.core.registry import ClusterState
 from cmapi.core.tiers import TierError, qty
 
@@ -44,9 +45,15 @@
     sizable value (the facts of core/tiers.py, QuotaChange.facts)."""
     if action in ("create", "adopt"):
         return True
-    facts = (plan or {}).get("facts") or {}
-    pct = facts.get("quotaIncreasePct") or {}
-    return facts.get("tierChange") in QUOTA_TIER_CHANGES or any(v for v in pct.values() if isinstance(v, (int, float)))
+    plan = plan or {}
+    facts = plan.get("facts") or {}
+    if facts.get("tierChange") in QUOTA_TIER_CHANGES or facts.get("quotaIncreasePct"):
+        return True
+    # The scalar maximum can be zero for a decrease with an unchanged sibling.
+    def limits(files):
+        return {q["metadata"]["name"]: {k: qty(v) for k, v in (q.get("spec", {}).get("hard") or {}).items()}
+                for q in objects_of(files or {}, "ResourceQuota")}
+    return limits(plan.get("prev")) != limits(plan.get("files"))
 
 
 def _pods_hard(cache: Any) -> dict[str, str]:
@@ -79,21 +86,24 @@
         return self.s.scalars(select(RecommendationRow).where(RecommendationRow.recommendation_id == recommendation_id)
                               .with_for_update()).first()
 
-    def of_cluster(self, cluster_id: str, states: Iterable[str] | None = None) -> list[RecommendationRow]:
+    def of_cluster(self, cluster_id: str, states: Iterable[str] | None = None, *,
+                   environment: str | None = None) -> list[RecommendationRow]:
         q = select(RecommendationRow).where(RecommendationRow.cluster_id == cluster_id)
+        if environment is not None:
+            q = q.where(RecommendationRow.environment == environment)
         if states is not None:
             q = q.where(RecommendationRow.state.in_(list(states)))
         return list(self.s.scalars(q.order_by(RecommendationRow.namespace, RecommendationRow.created_on.desc())))
 
-    def latest(self, cluster_id: str, namespace: str) -> RecommendationRow | None:
+    def latest(self, cluster_id: str, namespace: str, environment: str) -> RecommendationRow | None:
         """The open one, else the newest of any state."""
-        rows = list(self.s.scalars(select(RecommendationRow).where(RecommendationRow.cluster_id == cluster_id,
-                                                                   RecommendationRow.namespace == namespace)
-                                   .order_by(RecommendationRow.created_on.desc(), RecommendationRow.state_at.desc())))
-        return next((r for r in rows if r.state == "open"), rows[0] if rows else None)
+        return self.s.scalars(select(RecommendationRow).where(RecommendationRow.cluster_id == cluster_id,
+            RecommendationRow.namespace == namespace, RecommendationRow.environment == environment).order_by((RecommendationRow.state == "open").desc(),
+            RecommendationRow.created_on.desc(), RecommendationRow.state_at.desc()).limit(1)).first()
 
     def open_of_states(self, states: Iterable[str]) -> list[RecommendationRow]:
-        return list(self.s.scalars(select(RecommendationRow).where(RecommendationRow.state.in_(list(states)))))
+        return list(self.s.scalars(select(RecommendationRow).where(RecommendationRow.state.in_(list(states)))
+                                   .order_by(RecommendationRow.cluster_id, RecommendationRow.namespace).with_for_update()))
 
     def move(self, row: RecommendationRow, state: str, *, by: str | None = None, by_sub: str | None = None,
              now: datetime | None = None) -> None:
@@ -119,11 +129,8 @@
     def prune(self, today: date) -> int:
         """Deletes the recommendations past 13 months that are no longer open."""
         cutoff = today - timedelta(days=RETENTION_DAYS)
-        old = list(self.s.scalars(select(RecommendationRow).where(RecommendationRow.created_on < cutoff,
-                                                                  RecommendationRow.state != "open")))
-        for r in old:
-            self.s.delete(r)
-        return len(old)
+        return self.s.execute(delete(RecommendationRow).where(
+            RecommendationRow.created_on < cutoff, RecommendationRow.state != "open")).rowcount
 
 
 def recommend_cluster(session: Session, sweep: ClusterSweep, st: ClusterState, analysis: AnalysisSettings, tiers: Any,
@@ -138,7 +145,9 @@
     repo = RecommendationRepo(session)
     env = sweep.environment
     sizing = analysis.sizing_of(env)
-    opened = {r.namespace: r for r in repo.of_cluster(sweep.cluster_id, ["open"])}
+    opened = {r.namespace: r for r in session.scalars(select(RecommendationRow).where(
+        RecommendationRow.cluster_id == sweep.cluster_id, RecommendationRow.state == "open")
+        .order_by(RecommendationRow.namespace).with_for_update())}
     for ns, row in list(opened.items()):
         if row.created_on <= day - timedelta(days=EXPIRES_AFTER_DAYS):
             repo.move(row, "expired", now=now)
@@ -150,45 +159,47 @@
     changed = repo.recently_changed(sweep.cluster_id, now - timedelta(days=QUIET_DAYS))
     pods, opted = _pods_hard(cache), _opted_in(cache)
     minimum, step = _custom_bounds(tiers, env)
+    additions = []
+    inputs = sweep.inputs or quota_now(cache)
     for ns, verdicts in sorted(sweep.verdicts.items()):
         if ns in held:
             continue                                # the open request decides first; its namespace's advice waits
-        requests, quotas = sweep.inputs.get(ns) or quota_now(cache).get(ns, ({}, {}))
+        requests, quotas = inputs.get(ns, ({}, {}))
         usage = sweep.usage.get(ns)
         if usage is None:
             continue
 
-        def snap(e: str, hard: Mapping[str, str], req: Mapping[str, float | None] = requests) -> str | None:
-            """A named tier within 10% that is not below what the pods request now (docs/03: "never below current
-            requests")."""
+        def snap(e: str, hard: Mapping[str, str]):
             name = tiers.match(e, hard, TIER_TOLERANCE)
-            if name is None:
-                return None
-            quota = tiers.quota_for(e, name)
-            fits = all(float(qty(quota.get(QUOTA_KEYS[r], "0"))) >= float(req.get(r) or 0) for r in RESOURCES)
-            return name if fits else None
+            return (name, tiers.quota_for(e, name)) if name else None
 
         p = propose(env, sizing, verdicts, usage, requests, quotas, pods.get(ns), snap=snap,
                     quota_changed_recently=ns in changed, minimum=minimum, step=step)
+        if isinstance(p, Proposal) and not p.proposed["tier"]:
+            try:
+                tiers.quota_for(env, "custom", p.proposed["quota"])
+            except TierError as exc:
+                p = Skipped(str(exc))
         old = opened.get(ns)
         if isinstance(p, Skipped) or ns in dismissed:
             if old is not None:
                 repo.move(old, "superseded", now=now)
                 counts["superseded"] += 1
             continue
-        if old is not None and same_proposal(old.proposed_size, p.proposed):
+        if old is not None and old.environment == env and same_proposal(old.proposed_size, p.proposed):
             counts["kept"] += 1
             continue
         if old is not None:
             repo.move(old, "superseded", now=now)
             counts["superseded"] += 1
-            session.flush()                         # the unique open index admits the new row only once the old one moved
-        session.add(_row(sweep, ns, p, ns in opted, now))
+        additions.append(_row(sweep, ns, p, ns in opted, now))
         counts["created"] += 1
     for ns, row in opened.items():
         if ns not in sweep.verdicts and row.state == "open":
             repo.move(row, "superseded", now=now)
             counts["superseded"] += 1
+    session.flush()  # release partial unique keys before inserting their replacements
+    session.add_all(additions)
     session.flush()
     return counts
 
--- a/cmapi/src/cmapi/capacity/backtest.py
+++ b/cmapi/src/cmapi/capacity/backtest.py
@@ -13,23 +13,25 @@
   clusters.yaml `simulatedCapacity` when set, else that snapshot's allocatable, as the Capacity tab and placement measure it.
 - **A better-scored cluster**: placement's own ranking (core/placement.py, `rank`) run again on each cluster of the
   environment as its newest complete snapshot at the placement's time showed it: its allocatable and zones, the quota it
-  had committed, and the holds active at that instant. Two facts of the live ranking were not stored and are left out of
-  the replay, so every cluster is scored without them: the 14-day usage p95 (no usage headroom credit) and the team's
-  namespaces (no team affinity). The replay names the cluster that ranks first when it is not the one chosen.
+  had committed, and the holds active at that instant. The 14-day usage p95 is computed from snapshot use and allocatable as in SnapshotRepo.usage_p95.
+  The team's namespace counts were not recorded. The replay names the cluster that ranks first when it is not the one chosen.
 
 The weights, the overcommit and the freshness limit are today's configuration: a change of them since a placement is not
 replayed as it was then.
 """
 from __future__ import annotations
 
+from bisect import bisect_left, bisect_right
+from collections import defaultdict
 from dataclasses import dataclass
 from datetime import date, datetime, timedelta, timezone
 from decimal import Decimal
 from typing import Any, Iterable
 
-from sqlalchemy import and_, or_, select
+from sqlalchemy import func, or_, select, tuple_
 from sqlalchemy.orm import Session
 
+from cmapi.capacity.snapshots import USAGE_WINDOW_DAYS
 from cmapi.core.capacity import RESOURCES, CapacitySettings
 from cmapi.core.db.models import CapacityReservationRow, CapacitySnapshotRow
 from cmapi.core.placement import Ask, Candidate, PlacementSettings, rank
@@ -51,9 +53,9 @@
     at: datetime
 
 
-def placements(session: Session, since: datetime) -> list[Placed]:
+def placements(session: Session, since: datetime, until: datetime) -> list[Placed]:
     rows = session.scalars(select(CapacityReservationRow).where(CapacityReservationRow.placement_id.is_not(None),
-                                                                CapacityReservationRow.created_at >= since)
+                                                                CapacityReservationRow.created_at.between(since, until))
                            .order_by(CapacityReservationRow.created_at))
     return [Placed(r.placement_id, r.cluster_id, r.env or "", r.team, Decimal(r.cpu), Decimal(r.memory), r.pods,
                    r.created_at) for r in rows if r.placement_id]
@@ -69,60 +71,88 @@
     return {r: Decimal(str(alloc[r])) for r in RESOURCES}
 
 
-def breaches(session: Session, placed: Placed, st: ClusterState | None, settings: CapacitySettings,
-             until: datetime) -> list[dict[str, Any]]:
-    """Each complete snapshot of the chosen cluster, from the placement on, whose committed quota passed its limit."""
+class ReplayHistory:
+    """Read the replay window and its preceding complete snapshot once, across clusters."""
+
+    def __init__(self, session: Session, clusters: set[str], since: datetime, until: datetime):
+        snap = CapacitySnapshotRow
+        snapshot_start = since - timedelta(days=USAGE_WINDOW_DAYS)
+        preceding = select(snap.cluster_id, func.max(snap.taken_at)).where(
+            snap.cluster_id.in_(clusters), snap.scope == "cluster", snap.complete.is_(True),
+            snap.taken_at < snapshot_start).group_by(snap.cluster_id)
+        rows = session.scalars(select(snap).where(snap.cluster_id.in_(clusters), snap.complete.is_(True),
+            or_(snap.taken_at.between(snapshot_start, until), tuple_(snap.cluster_id, snap.taken_at).in_(preceding)))
+            .order_by(snap.taken_at))
+        self.groups = defaultdict(dict)
+        self.times = defaultdict(list)
+        for r in rows:
+            self.groups[(r.cluster_id, r.taken_at)][r.scope] = r
+            if r.scope == "cluster":
+                self.times[r.cluster_id].append(r.taken_at)
+        hold = CapacityReservationRow
+        self.holds = defaultdict(list)
+        for h in session.scalars(select(hold).where(hold.cluster_id.in_(clusters), hold.created_at <= until,
+                hold.expires_at > since, or_(hold.released_at.is_(None), hold.released_at > since))):
+            self.holds[h.cluster_id].append(h)
+
+    def as_of(self, cid, at):
+        times = self.times[cid]
+        i = bisect_right(times, at)
+        return self.groups[(cid, times[i - 1])] if i else {}
+
+    def usage_p95(self, cid, at):
+        times = self.times[cid]
+        start = bisect_right(times, at - timedelta(days=USAGE_WINDOW_DAYS))
+        points = [self.groups[(cid, t)]["cluster"] for t in times[start:bisect_right(times, at)]]
+        result = {}
+        for resource in RESOURCES:
+            samples = [getattr(p, resource) or {} for p in points]
+            ratios = sorted(s["usedAvg"] / s["allocatable"] for s in samples
+                            if s.get("usedAvg") is not None and (s.get("allocatable") or 0) > 0)
+            if ratios:
+                position = .95 * (len(ratios) - 1)
+                lower = int(position)
+                upper = min(lower + 1, len(ratios) - 1)
+                result[resource] = round(ratios[lower] + (position - lower) * (ratios[upper] - ratios[lower]), 4)
+        return result or None
+
+    def held(self, cid, at, exclude):
+        amounts = {r: Decimal(0) for r in RESOURCES}
+        for h in self.holds[cid]:
+            if (h.placement_id != exclude and h.created_at <= at < h.expires_at
+                    and (h.released_at is None or at < h.released_at)):
+                for r in RESOURCES:
+                    amounts[r] += Decimal(getattr(h, r))
+        return amounts
+
+
+def breaches(history: ReplayHistory, placed: Placed, st: ClusterState | None, settings: CapacitySettings):
     env = settings.for_cluster(placed.environment, st.policy.placement if st and st.policy else None)
     out = []
-    rows = session.scalars(select(CapacitySnapshotRow).where(
-        CapacitySnapshotRow.cluster_id == placed.cluster_id, CapacitySnapshotRow.scope == "cluster",
-        CapacitySnapshotRow.complete.is_(True), CapacitySnapshotRow.taken_at >= placed.at,
-        CapacitySnapshotRow.taken_at <= until).order_by(CapacitySnapshotRow.taken_at))
-    for row in rows:
+    observed = 0
+    times = history.times[placed.cluster_id]
+    for at in times[bisect_left(times, placed.at):]:
+        row = history.groups[(placed.cluster_id, at)]["cluster"]
         size = _size(st, row)
         if size is None:
             continue
+        if all((getattr(row, r) or {}).get("quotaCommitted") is not None for r in RESOURCES):
+            observed += 1
         for r in RESOURCES:
             committed = (getattr(row, r) or {}).get("quotaCommitted")
             limit = size[r] * env.overcommit[r]
             if committed is not None and Decimal(str(committed)) > limit:
                 out.append({"takenAt": row.taken_at.isoformat(), "resource": r, "committed": float(committed),
                             "limit": float(limit)})
-    return out
-
-
-def _as_of(session: Session, cluster_id: str, at: datetime) -> dict[str, CapacitySnapshotRow]:
-    """The rows of the cluster's newest complete snapshot taken at or before `at`, by scope."""
-    newest = session.scalars(select(CapacitySnapshotRow.taken_at).where(
-        CapacitySnapshotRow.cluster_id == cluster_id, CapacitySnapshotRow.scope == "cluster",
-        CapacitySnapshotRow.complete.is_(True), CapacitySnapshotRow.taken_at <= at)
-        .order_by(CapacitySnapshotRow.taken_at.desc()).limit(1)).first()
-    if newest is None:
-        return {}
-    return {r.scope: r for r in session.scalars(select(CapacitySnapshotRow).where(
-        CapacitySnapshotRow.cluster_id == cluster_id, CapacitySnapshotRow.taken_at == newest))}
-
-
-def _held_at(session: Session, cluster_id: str, at: datetime, exclude: str) -> dict[str, Decimal]:
-    """What the holds active at `at` added on the cluster, the replayed placement's own left out."""
-    rows = session.scalars(select(CapacityReservationRow).where(
-        CapacityReservationRow.cluster_id == cluster_id, CapacityReservationRow.created_at <= at,
-        or_(CapacityReservationRow.placement_id.is_(None), CapacityReservationRow.placement_id != exclude),
-        or_(and_(CapacityReservationRow.released_at.is_(None), CapacityReservationRow.expires_at > at),
-            CapacityReservationRow.released_at > at)))
-    out = {r: Decimal(0) for r in RESOURCES}
-    for h in rows:
-        out["cpu"] += Decimal(h.cpu)
-        out["memory"] += Decimal(h.memory)
-    return out
-
-
-def candidate_then(session: Session, st: ClusterState, placed: Placed, settings: CapacitySettings) -> Candidate:
+    return out, observed
+
+
+def candidate_then(history: ReplayHistory, st: ClusterState, placed: Placed, settings: CapacitySettings) -> Candidate:
     """One cluster as its snapshots and holds showed it at the placement's time."""
     p = st.policy
     block = dict(p.placement) if p else {}
     env = settings.for_cluster(placed.environment, block)
-    rows = _as_of(session, st.cluster_id, placed.at)
+    rows = history.as_of(st.cluster_id, placed.at)
     cluster_row = rows.get("cluster")
     size = _size(st, cluster_row) if cluster_row is not None else None
     committed = None
@@ -131,16 +161,17 @@
         if all(v is not None for v in values.values()):
             committed = {r: Decimal(str(values[r])) for r in RESOURCES}
     zone_rows = {scope.removeprefix("zone:"): row for scope, row in rows.items() if scope.startswith("zone:")}
-    zones = {z: {r: Decimal(str((getattr(row, r) or {}).get("allocatable") or 0)) for r in RESOURCES}
-             for z, row in zone_rows.items() if (row.nodes or {}).get("schedulable")}
-    zoned = sum((row.nodes or {}).get("schedulable") or 0 for row in zone_rows.values())
+    zones = {z: {r: Decimal(str(getattr(row, r)["allocatable"])) for r in RESOURCES}
+             for z, row in zone_rows.items() if (row.nodes or {}).get("schedulable")
+             and all((getattr(row, r) or {}).get("allocatable") is not None for r in RESOURCES)}
+    zoned = sum((row.nodes or {}).get("schedulable") or 0 for z, row in zone_rows.items() if z in zones)
     zones_complete = cluster_row is not None and zoned == (cluster_row.nodes or {}).get("schedulable")
     return Candidate(st.cluster_id, (p.labels or {}).get("region") if p else None, dict(p.labels) if p else {},
                      bool(p and p.writes), None, bool(block.get("enabled", True)), None, float(block.get("weight", 1.0)),
                      size, "simulated" if p and p.simulated_capacity else "allocatable" if size else None, env.overcommit,
                      committed, None if committed is not None else "no committed quota in the snapshot", None,
-                     _held_at(session, st.cluster_id, placed.at, placed.placement_id),
-                     cluster_row.taken_at if cluster_row is not None else None, None, zones, None, 0, zones_complete)
+                     history.held(st.cluster_id, placed.at, placed.placement_id),
+                     cluster_row.taken_at if cluster_row is not None else None, None, zones, history.usage_p95(st.cluster_id, placed.at), 0, zones_complete)
 
 
 def replay(session: Session, states: Iterable[ClusterState], settings: CapacitySettings, placement: PlacementSettings,
@@ -150,10 +181,12 @@
     since = now - timedelta(days=WINDOW_DAYS)
     by_id = {st.cluster_id: st for st in states}
     rows = []
-    for placed in placements(session, since):
+    holds = placements(session, since, now)
+    history = ReplayHistory(session, set(by_id) | {p.cluster_id for p in holds}, since, now) if holds else None
+    for placed in holds:
         st = by_id.get(placed.cluster_id)
-        found = breaches(session, placed, st, settings, now)
-        peers = [candidate_then(session, peer, placed, settings) for peer in by_id.values()
+        found, observed = breaches(history, placed, st, settings)
+        peers = [candidate_then(history, peer, placed, settings) for peer in by_id.values()
                  if peer.environment == placed.environment]
         ask = Ask(placed.environment, placed.team, placed.cpu, placed.memory, placed.pods)
         ranked, excluded = rank(ask, peers, _without_team(placement), now=placed.at,
@@ -161,15 +194,22 @@
         first = ranked[0].cluster_id if ranked else None
         rows.append({"placementId": placed.placement_id, "clusterId": placed.cluster_id, "environment": placed.environment,
                      "team": placed.team, "placedAt": placed.at.isoformat(),
-                     "breaches": found, "breached": bool(found),
-                     "replayedFirst": first, "betterScored": first if first and first != placed.cluster_id else None,
+                     "breaches": found, "observations": observed, "breached": True if found else False if observed else None,
+                     "replayedFirst": first, "betterScored": first if first and first != placed.cluster_id and
+                     all(r.cluster_id != placed.cluster_id or r.score < ranked[0].score for r in ranked) else None,
                      "chosenExcluded": next((x.reason for x in excluded if x.cluster_id == placed.cluster_id), None)})
-    breached = sum(1 for r in rows if r["breached"])
-    summary = {"windowDays": WINDOW_DAYS, "placements": len(rows), "breaches": breached,
-               "breachRows": sum(len(r["breaches"]) for r in rows),
-               "betterScored": sum(1 for r in rows if r["betterScored"]), "target": 0, "met": breached == 0}
-    return {"from": since.date().isoformat(), "to": now.date().isoformat(), "summary": summary, "placements": rows,
-            "notReplayed": ["usageHeadroom", "teamAffinity", "maxNamespaces"]}
+    return {"from": since.date().isoformat(), "to": now.date().isoformat(), "summary": summary_of(rows), "placements": rows,
+            "notReplayed": ["teamAffinity", "maxNamespaces", "placementConstraints", "observedNamespaceHolds",
+                            "originalAmountsOfClaimedHolds", "historicalClusterPolicy"]}
+
+
+def summary_of(rows: list[dict]) -> dict[str, Any]:
+    breached = sum(r["breached"] is True for r in rows)
+    unknown = sum(r["breached"] is not True and not r.get("observations") for r in rows)
+    return {"windowDays": WINDOW_DAYS, "placements": len(rows), "breaches": breached, "unknown": unknown,
+            "breachRows": sum(len(r["breaches"]) for r in rows),
+            "betterScored": sum(1 for r in rows if r["betterScored"]), "target": 0,
+            "met": False if breached else None if unknown else True}
 
 
 def _without_team(settings: PlacementSettings) -> PlacementSettings:
--- a/cmapi/src/cmapi/capacity/history.py
+++ b/cmapi/src/cmapi/capacity/history.py
@@ -178,7 +178,7 @@
 def forecast(daily: Sequence[dict[str, Any]], today: date, targets: Mapping[str, float]) -> dict[str, Any]:
     """A group's forecast from its daily points (group_series at 1d over the last 90 days). Only the days where every member
     had a complete snapshot count (`coverage` 1)."""
-    usable = [p for p in daily if p["coverage"] == 1.0 and p["included"] > 0]
+    usable = [p for p in daily if p["included"] == p["matching"] and p["included"] > 0]
     out: dict[str, Any] = {"historyDays": len(usable), "state": "ok"}
     if len(usable) < MIN_HISTORY_DAYS:
         out["state"] = "insufficient-history"
--- a/cmapi/src/cmapi/capacity/rebalance.py
+++ b/cmapi/src/cmapi/capacity/rebalance.py
@@ -59,7 +59,7 @@
         limit = _limit(st, row, settings) if row is not None else None
         committed = {r: (getattr(row, r) or {}).get("quotaCommitted") for r in RESOURCES} if row is not None else {}
         if row is None or limit is None or any(committed.get(r) is None for r in RESOURCES):
-            skipped.append({"clusterId": st.cluster_id, "reason": "no complete snapshot with a size and committed quota"})
+            skipped.append({"clusterId": st.cluster_id, "environment": st.environment, "reason": "no complete snapshot with a size and committed quota"})
             continue
         es = settings.env(st.environment or "")
         used = {r: (getattr(row, r) or {}).get("usedAvg") for r in RESOURCES}
@@ -80,6 +80,7 @@
                "withDestination": sum(1 for c in over for m in c["candidates"] if m["to"])}
     return {"from": (now - timedelta(days=PERIOD_DAYS)).date().isoformat(), "to": now.date().isoformat(),
             "summary": summary, "clusters": over, "skipped": skipped,
+            "measuredEnvironments": [v["st"].environment for v in view.values()],
             "basis": "commitment against capacity.yaml targets.commitment.warn"}
 
 
--- a/cmapi/src/cmapi/capacity/recommend.py
+++ b/cmapi/src/cmapi/capacity/recommend.py
@@ -40,6 +40,7 @@
 from decimal import Decimal
 from typing import Any, Mapping
 
+from cmapi.core.tiers import qty
 from cmapi.capacity.usage import NamespaceUsage
 from cmapi.capacity.verdicts import Sizing, Verdict
 
@@ -98,12 +99,14 @@
     """The recommendation of one namespace, or why there is none.
 
     `requests` and `quotas`: the ResourceQuota's used and hard now (cores, bytes). `pods_hard`: its pods hard, kept as it is.
-    `snap(env, hard) -> tier | None`: TierCatalog.match with TIER_TOLERANCE, or None to keep custom values. `minimum` and
+    `snap(env, hard) -> (tier, resolved quota) | None`: TierCatalog.match with TIER_TOLERANCE, or None to keep custom values. `minimum` and
     `step`: the custom tier's bounds of the environment (tiers.yaml `custom.min` and `step`, cores and bytes), which a custom
     quota must meet, so the change a recommendation opens is one the catalog accepts."""
     kinds = {v.kind for v in verdicts}
     if usage.state != "ok":
         return Skipped(f"usage is {usage.state}: {usage.reason}")
+    if any(v.verdict == "insufficient-data" for v in verdicts):
+        return Skipped("incomplete evidence for a resource")
     if not kinds & {"waste", "risk"}:
         return Skipped("no waste or risk verdict")
     if quota_changed_recently:
@@ -145,7 +148,21 @@
     hard = {QUOTA_KEYS[r]: _quantity(r, quota_new[r]) for r in RESOURCES}
     if pods_hard is not None:
         hard["pods"] = pods_hard
-    tier = snap(env, hard) if snap is not None else None
+    tier = None
+    match = snap(env, hard) if snap else None
+    if match:
+        name, resolved = match
+        actual = {r: float(qty(resolved[QUOTA_KEYS[r]])) for r in RESOURCES}
+        def safe(r: str) -> bool:
+            before, after = quotas[r], actual[r]
+            return (after >= requests[r] and after >= before * (1 - MAX_DECREASE)
+                    and (after == before or abs(after - before) >= before * CHURN)
+                    and (after >= before or not risk)
+                    and (after == before or (after - before) * (quota_new[r] - before) > 0))
+        if (all(safe(r) for r in RESOURCES) and any(actual[r] != quotas[r] for r in RESOURCES)
+                and pods_hard is not None and "pods" in resolved and qty(pods_hard) == qty(resolved["pods"])):
+            tier, quota_new = name, actual
+            hard = {k: resolved[k] for k in hard}
     ups = [r for r in RESOURCES if quota_new[r] > quotas[r]]
     downs = [r for r in RESOURCES if quota_new[r] < quotas[r]]
     direction = "mixed" if ups and downs else "increase" if ups else "decrease"
--- a/cmapi/src/cmapi/capacity/reports.py
+++ b/cmapi/src/cmapi/capacity/reports.py
@@ -34,3 +34,24 @@
     def prune(self, today: date) -> int:
         return self.s.execute(delete(CapacityReportRow).where(
             CapacityReportRow.period_end < today - timedelta(days=RETENTION_DAYS))).rowcount or 0
+
+
+def scoped_report(row: CapacityReportRow, environments: set[str]) -> tuple[dict, dict]:
+    body = dict(row.body)
+    key = "clusters" if row.kind == "rebalance" else "placements"
+    rows = body[key]
+    visible = body[key] = [r for r in rows if r.get("environment") in environments]
+    hidden = len(rows) - len(visible)
+    if row.kind == "rebalance":
+        skipped = body.get("skipped", [])
+        body["skipped"] = [r for r in skipped if r.get("environment") in environments]
+        measured = body.pop("measuredEnvironments", None)
+        moves = [m for r in visible for m in r["candidates"]]
+        summary = {"clusters": sum(e in environments for e in measured) if measured is not None else None,
+                   "skipped": len(body["skipped"]), "aboveTarget": len(visible), "candidates": len(moves),
+                   "withDestination": sum(bool(m["to"]) for m in moves)}
+        hidden += len(skipped) - len(body["skipped"])
+    else:
+        from cmapi.capacity.backtest import summary_of
+        summary = summary_of(visible)
+    return body, {**summary, "hiddenRows": hidden}
--- a/cmapi/src/cmapi/capacity/rightsizing.py
+++ b/cmapi/src/cmapi/capacity/rightsizing.py
@@ -30,7 +30,7 @@
 from sqlalchemy.orm import Session
 
 from cmapi.capacity.advice import OPT_IN_LABEL, OPT_IN_VALUE, RecommendationRepo
-from cmapi.capacity.recommend import QUOTA_KEYS, RESOURCES, decrease_only
+from cmapi.capacity.recommend import EXPIRES_AFTER_DAYS, QUOTA_KEYS, RESOURCES, decrease_only
 from cmapi.capacity.sweep import VerdictRepo, shadow_until
 from cmapi.core.channels import notifier_for
 from cmapi.core.db.models import RecommendationRow
@@ -85,6 +85,19 @@
         if now is None or res not in now or was is None or abs(float(now[res]) - float(was)) > 1e-6:
             return (f"the quota in Git is not the one the recommendation was made from: {QUOTA_KEYS[res]} "
                     f"{'none' if now is None or res not in now else now[res]} now, {was} then")
+    hard = (own_quota(objects_of(files, "ResourceQuota"), r.namespace) or {}).get("spec", {}).get("hard", {})
+    if (hard.get("pods") is None) != (made.get("pods") is None) or (
+            "pods" in hard and qty(hard["pods"]) != qty(str(made["pods"]))):
+        return "the pods quota changed since the recommendation"
+    return None
+
+
+def proposed_mismatch(r: RecommendationRow, files: Mapping[str, str]) -> str | None:
+    """Verify the rendered size, including a named tier whose definition can change after the sweep."""
+    hard = (own_quota(objects_of(files, "ResourceQuota"), r.namespace) or {}).get("spec", {}).get("hard", {})
+    expected = r.proposed_size["quota"]
+    if any(k not in hard or qty(str(v)) != qty(hard[k]) for k, v in expected.items()):
+        return "The rendered quota differs from the recommended size"
     return None
 
 
@@ -105,22 +118,30 @@
     today = today or datetime.now(timezone.utc).date()
     counts = {"applied": 0, "superseded": 0, "notified": 0, "skipped": 0, "failed": 0}
     first = VerdictRepo(session).first_days()
+    statuses = VerdictRepo(session).last_status() if ctx.analysis.auto_apply_decreases else {}
     notifier = notifier_for(ctx)
     repo = RecommendationRepo(session)
     states = {st.cluster_id: st for st in ctx.registry.connected() if st.environment in ctx.cfg.allowed_environments}
     for r in repo.open_of_states(["open"]):
         st = states.get(r.cluster_id)
-        if st is None or st.cache is None:
+        if r.created_on + timedelta(days=EXPIRES_AFTER_DAYS) <= today:
+            repo.move(r, "expired")
             counts["skipped"] += 1
             continue
-        if shadow_until(first.get(r.cluster_id), ctx.analysis.shadow_days, today) is not None:
+        if st is None or r.environment != st.environment or st.cache is None:
+            counts["skipped"] += 1
+            continue
+        if shadow_until(first.get(r.cluster_id, today), ctx.analysis.shadow_days, today) is not None:
             counts["skipped"] += 1                   # teams do not see it yet: nothing is sent, nothing is opened
             continue
         ns = st.cache.namespace(r.namespace)
         labels = ((ns or {}).get("metadata") or {}).get("labels") or {}
         annotations = ((ns or {}).get("metadata") or {}).get("annotations") or {}
+        if labels.get("cmapi.net/managed") != "true":
+            counts["skipped"] += 1
+            continue
         opted = labels.get(OPT_IN_LABEL) == OPT_IN_VALUE
-        eligible = (ctx.analysis.auto_apply_decreases and opted
+        eligible = (ctx.analysis.auto_apply_decreases and opted and statuses.get(r.cluster_id) == "complete"
                     and st.environment in ctx.analysis.rightsizing_environments
                     and decrease_only(r.proposed_size, r.current_size)
                     and not (r.proposed_size or {}).get("adviceOnly") and risk_free(r))
@@ -137,7 +158,12 @@
             continue
         dl = annotations.get(TEAM_DL)
         if notifier is not None and dl:
-            notifier.send([dl], f"cmapi rightsizing advice for {r.namespace} on {r.cluster_id}", notice(r, opted, ctx))
+            try:
+                notifier.send([dl], f"cmapi rightsizing advice for {r.namespace} on {r.cluster_id}", notice(r, opted, ctx))
+            except Exception:
+                counts["failed"] += 1
+                log.warning("rightsizing_notification_failed", recommendation_id=str(r.recommendation_id))
+                continue
         r.notified_on = today
         counts["notified"] += 1
     return counts
@@ -170,6 +196,16 @@
         return "superseded"
     body = body_of(r)
     plan = ctx.pipeline.plan_rightsizing(r.cluster_id, r.namespace, body, if_match=folder_etag(files), facts=facts_of(r))
+    if proposed_mismatch(r, plan.files):
+        RecommendationRepo(session).move(r, "superseded", by=RIGHTSIZING_REQUESTER.username)
+        return "superseded"
+    # A custom or resized named tier can also change bounds outside CPU and memory.
+    def bounds(folder):
+        q = own_quota(objects_of(folder, "ResourceQuota"), r.namespace) or {}
+        return {k: qty(v) for k, v in binding_hard(q.get("spec", {}).get("hard", {})).items()}
+    before, after = bounds(plan.prev), bounds(plan.files)
+    if any(k not in after or after[k] > v for k, v in before.items()):
+        raise Problem.conflict("recommendation-stale", "The rendered change would raise or remove a quota bound")
     row = ctx.pipeline.submit(RIGHTSIZING_REQUESTER, plan, RequestRepo(session), JobRepo(session), idempotency_key=None,
                               body_fingerprint=fingerprint({**body, "recommendationId": str(r.recommendation_id)}),
                               justification=justification(r))
--- a/cmapi/src/cmapi/capacity/sweep.py
+++ b/cmapi/src/cmapi/capacity/sweep.py
@@ -135,15 +135,24 @@
         return dict(self.s.execute(select(AnalysisSweepRow.cluster_id, func.max(AnalysisSweepRow.evaluated_at))
                                    .group_by(AnalysisSweepRow.cluster_id)).all())
 
+    def last_status(self) -> dict[str, str]:
+        rows = self.s.execute(select(AnalysisSweepRow.cluster_id, AnalysisSweepRow.status)
+                              .distinct(AnalysisSweepRow.cluster_id)
+                              .order_by(AnalysisSweepRow.cluster_id, AnalysisSweepRow.evaluated_at.desc()))
+        return dict(rows.all())
+
     def latest_sweep(self, cluster_id: str) -> AnalysisSweepRow | None:
         return self.s.scalars(select(AnalysisSweepRow).where(AnalysisSweepRow.cluster_id == cluster_id)
                               .order_by(AnalysisSweepRow.day.desc()).limit(1)).first()
 
-    def of_day(self, cluster_id: str, day: date, namespace: str | None = None) -> dict[str, list[Verdict]]:
+    def of_day(self, cluster_id: str, day: date, namespace: str | None = None, *,
+               environment: str | None = None) -> dict[str, list[Verdict]]:
         """The verdicts of one cluster's sweep of `day`, by namespace."""
         q = select(NamespaceVerdictRow).where(NamespaceVerdictRow.cluster_id == cluster_id, NamespaceVerdictRow.day == day)
         if namespace is not None:
             q = q.where(NamespaceVerdictRow.namespace == namespace)
+        if environment is not None:
+            q = q.where(NamespaceVerdictRow.evidence["environment"].as_string() == environment)
         out: dict[str, list[Verdict]] = {}
         for r in self.s.scalars(q.order_by(NamespaceVerdictRow.namespace, NamespaceVerdictRow.resource,
                                            NamespaceVerdictRow.verdict)):
@@ -197,10 +206,11 @@
     """Whether the recurring sweep takes this cluster now (docs/03, "Running the sweep": "Off-peak in each cluster's region").
     It is due in the hour of analysis.yaml `offPeak.hour` in its region's time zone, or at any hour when its last sweep is
     over a day and a half old: a worker that was down at the off-peak hour sweeps late rather than skip a day."""
-    if last is not None and now - last < DUE_GAP:
+    region = (st.policy.labels or {}).get("region") if st.policy else None   # a clusters.yaml label (#264)
+    local = now.astimezone(analysis.zone_of(region))
+    if last is not None and (now - last < DUE_GAP or last.astimezone(local.tzinfo).date() == local.date()):
         return False
-    region = (st.policy.labels or {}).get("region") if st.policy else None   # a clusters.yaml label (#264)
-    if now.astimezone(analysis.zone_of(region)).hour == analysis.off_peak_hour:
+    if local.hour == analysis.off_peak_hour:
         return True
     return last is None or now - last >= timedelta(hours=36)
 
@@ -224,12 +234,14 @@
 
 
 def row_verdict(stored: tuple[date, list[Verdict]] | None, configured: bool,
-                hidden_until: date | None = None) -> dict[str, Any]:
+                hidden_until: date | None = None, environment: str | None = None) -> dict[str, Any]:
     """The verdict fields of one GET /api/v1/quotas row, from its stored verdicts: the headline, the resources it holds for,
     the sentence that says why, and the sweep's day. With none stored, or with no usage source (whatever an earlier source
     stored), insufficient-data that says why: docs/18, `usage.source` none, "every Quotas row says insufficient data".
     `hidden_until`: the cluster is in its shadow period and the caller is not a platform lead, so the verdict is not shown
     and `verdictShadowUntil` says until when."""
+    if stored and environment is not None and any(v.evidence.get("environment") != environment for v in stored[1]):
+        stored = None
     if not configured or stored is None or hidden_until is not None:
         from cmapi.capacity.usage import NOT_CONFIGURED
         reason = (NOT_CONFIGURED if not configured else shadow_reason(hidden_until) if hidden_until is not None
--- a/cmapi/src/cmapi/capacity/verdicts.py
+++ b/cmapi/src/cmapi/capacity/verdicts.py
@@ -83,9 +83,9 @@
 MAX_SHADOW_DAYS = 90
 OFF_PEAK_HOUR = 2                   # the local hour each cluster's sweep starts at, by default 02:00
 # docs/03, "Rightsizing decreases may auto-approve": rnd and qa "Yes, by policy", uat and prod "No". Story #29: "Only opted-in
-# rnd/qa namespaces enter rightsizing". dev may be named (it takes rnd's column); uat and prod never.
+# rnd/qa namespaces enter rightsizing". Only the served subset is configurable.
 RIGHTSIZING_DEFAULT_ENVIRONMENTS = ("rnd", "qa")
-RIGHTSIZING_NEVER = frozenset({"uat", "prod"})
+
 
 
 def _timezone(name: Any, where: str, problems: list[str]) -> tzinfo:
@@ -201,14 +201,13 @@
             problems.append("analysis.yaml: rightsizing.environments is a list of environments")
             chosen = frozenset()
         else:
-            never = sorted(set(envs) & RIGHTSIZING_NEVER)
-            unserved = sorted(set(envs) - allowed - RIGHTSIZING_NEVER)
+            never = sorted(set(envs) - set(RIGHTSIZING_DEFAULT_ENVIRONMENTS))
+            unserved = sorted(set(envs) - allowed - set(never))
             if never:
-                problems.append(f"analysis.yaml: rightsizing.environments may not name {never}: docs/03 gives uat and prod "
-                                "decreases no automatic path")
+                problems.append(f"analysis.yaml: rightsizing.environments may not name {never}: only rnd and qa qualify")
             if unserved:
                 problems.append(f"analysis.yaml: rightsizing.environments names {unserved}, not served by this instance")
-            chosen = frozenset(envs) - RIGHTSIZING_NEVER
+            chosen = frozenset(envs) - set(never)
         auto = block.get("autoApplyDecreases", False)
         if not isinstance(auto, bool):
             problems.append(f"analysis.yaml: rightsizing.autoApplyDecreases is true or false, not {auto!r}")
--- a/cmapi/src/cmapi/contract/samples.json
+++ b/cmapi/src/cmapi/contract/samples.json
@@ -2006,18 +2006,22 @@
               "body": {
                 "from": "2026-11-02",
                 "notReplayed": [
-                  "usageHeadroom",
                   "teamAffinity",
-                  "maxNamespaces"
+                  "maxNamespaces",
+                  "placementConstraints",
+                  "observedNamespaceHolds",
+                  "originalAmountsOfClaimedHolds",
+                  "historicalClusterPolicy"
                 ],
                 "placements": [
                   {
                     "betterScored": null,
-                    "breached": false,
+                    "breached": null,
                     "breaches": [],
                     "chosenExcluded": null,
                     "clusterId": "CRC",
                     "environment": "dev",
+                    "observations": 0,
                     "placedAt": "2026-12-02T17:20:24.500506+00:00",
                     "placementId": "pl-20261202-facad9bf",
                     "replayedFirst": "CRC",
@@ -2034,9 +2038,10 @@
                 "breachRows": 0,
                 "breaches": 0,
                 "hiddenRows": 0,
-                "met": true,
+                "met": null,
                 "placements": 1,
                 "target": 0,
+                "unknown": 1,
                 "windowDays": 30
               }
             }
--- a/cmapi/src/cmapi/core/approvals.py
+++ b/cmapi/src/cmapi/core/approvals.py
@@ -257,6 +257,9 @@
             return Requirement(req.rule, (), req.self_approval, req.timeout_hours,
                                req.reasons + (f"auto-approved by policy {policy}",), auto=f"auto:{policy}",
                                group_path=self.group_path)
+        if not req.slots and facts.get("rightsizing"):
+            reason = "Rightsizing requires approval without an explicit rightsizing policy"
+            return replace(req, slots=(Slot(group, 1, reason),), reasons=(*req.reasons, reason), auto_fallback=fallback)
         if not req.slots:
             return Requirement(req.rule, (), req.self_approval, req.timeout_hours, req.reasons,
                                auto="none-required", auto_fallback=fallback, group_path=self.group_path)
@@ -302,6 +305,8 @@
         def any_of(key: str, value: Any) -> bool:
             allowed = m.get(key)
             return allowed is None or "*" in allowed or value in allowed
+        if f.get("rightsizing") and m.get("reason") != "rightsizing":
+            return False
         if m.get("plugin") and m["plugin"] != f.get("plugin"):
             return False
         if f.get("plugin") == ADOPTION and m.get("plugin") != ADOPTION:
--- a/cmapi/src/cmapi/core/expression.py
+++ b/cmapi/src/cmapi/core/expression.py
@@ -25,6 +25,7 @@
 # Every fact a planner may put on a request. Adding one here is a code change, on purpose.
 KNOWN_FACTS = frozenset({
     "plugin", "action", "environment", "reason", "namespace", "clusterId", "team", "tier",
+    "rightsizing", "rightsizingDirection", "rightsizingRiskVerdict",
     "tierChange", "quotaIncreasePct", "requestToPeakRatio", "capacity", "capacityFresh",
     "quotaBelowRequested", "namespaceAgeDays", "pods", "pvcs", "keyClasses",
     "expirationAction", "expirationBeyondLimits",
--- a/cmapi/src/cmapi/jobs/capacity_weekly.py
+++ b/cmapi/src/cmapi/jobs/capacity_weekly.py
@@ -34,6 +34,7 @@
         ReportRepo(rs).prune(now.date())
     log.info("rebalance_report", **found["summary"])
     if ctx.usage.configured:
+        JobRepo(s).fence()
         with ctx.db.session() as ls:
             counts = loop(ctx, ls, now.date())
         log.info("rightsizing_loop", auto_apply=ctx.analysis.auto_apply_decreases, **counts)
--- a/cmapi/src/cmapi/jobs/usage_sweep.py
+++ b/cmapi/src/cmapi/jobs/usage_sweep.py
@@ -15,6 +15,7 @@
 from datetime import datetime, timedelta, timezone
 from functools import partial
 
+from sqlalchemy import text
 from sqlalchemy.orm import Session
 
 from cmapi.capacity.advice import RecommendationRepo, recommend_cluster
@@ -34,6 +35,11 @@
     if ctx.usage.configured:
         served = [st for st in ctx.registry.connected() if st.environment in ctx.cfg.allowed_environments
                   and (only is None or st.cluster_id == only)]
+        # Manual and recurring jobs have distinct queue keys and can overlap.
+        # Lock in stable order before the due read and hold through the writes.
+        for st in sorted(served, key=lambda state: state.cluster_id):
+            s.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
+                      {"name": f"cmapi-usage-sweep:{st.cluster_id}"})
         if recurring:
             last = VerdictRepo(s).last_evaluated()
             served = [st for st in served if due(st, ctx.analysis, last.get(st.cluster_id), now)]
@@ -48,7 +54,8 @@
     jobs.done(job)
     if recurring:
         # On the next hour, from the clock now: each cluster's off-peak hour is met whatever this run took.
-        nxt = (now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)) - datetime.now(timezone.utc)
+        finished = datetime.now(timezone.utc)
+        nxt = finished.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1) - finished
         jobs.enqueue("usage_sweep", delay=max(nxt.total_seconds(), 1), payload={"every": USAGE_SWEEP_EVERY})
 
 
--- a/cmapi/src/cmapi/plugins/capacity/router.py
+++ b/cmapi/src/cmapi/plugins/capacity/router.py
@@ -19,6 +19,7 @@
 from __future__ import annotations
 
 import re
+from contextlib import ExitStack
 from datetime import date, datetime, timedelta, timezone
 from decimal import Decimal
 from typing import Annotated, Any, Literal
@@ -30,8 +31,9 @@
 from cmapi import __version__
 from cmapi.capacity import history
 from cmapi.capacity.advice import RecommendationRepo, freed_cores, recommendation_view
-from cmapi.capacity.reports import ReportRepo
-from cmapi.capacity.rightsizing import body_of, justification as justification_of, stale_reason
+from cmapi.capacity.recommend import EXPIRES_AFTER_DAYS
+from cmapi.capacity.reports import ReportRepo, scoped_report
+from cmapi.capacity.rightsizing import body_of, proposed_mismatch, git_quota, justification as justification_of, stale_reason
 from cmapi.capacity.snapshots import Latest, SnapshotRepo
 from cmapi.capacity.sweep import LEAD_PERMISSION, VerdictRepo, quota_now, shadow_reason, shadow_until
 from cmapi.capacity.usage import NOT_CONFIGURED
@@ -51,7 +53,7 @@
                                FleetCapacityHistory, NamespaceAnalysis, NamespaceUsageWindow, PlacementRequest,
                                PlacementResult, PlanView, Recommendation, RecommendationList, SnapshotRun, SweepRun)
 from cmapi.core.naming import is_label
-from cmapi.core.pipeline import require_if_match
+from cmapi.core.pipeline import check_if_match, folder_etag, namespace_doc, require_if_match
 from cmapi.core.rejections import record_warned, refusals
 from cmapi.core.views import request_view
 from cmapi.plugins.capacity import placement as placing
@@ -608,8 +610,11 @@
     if body.namespace is not None:
         if not is_label(body.namespace) or st.cache is None or st.cache.namespace(body.namespace) is None:
             raise Problem(404, "object-not-found", f"{body.namespace} is not on {body.cluster_id}")
-        requests_, quotas = quota_now(st.cache).get(body.namespace, ({}, {}))
-        delta = {r: max(asked[r] - Decimal(str(quotas.get(r) or 0)), Decimal(0)) for r in RESOURCES}
+        files, _ = c.pipeline.read_folder(body.cluster_id, body.namespace)
+        if namespace_doc(files) is None:
+            raise Problem(404, "object-not-found", f"{body.namespace} has no managed namespace in Git")
+        quotas = git_quota(files, body.namespace) or {}
+        delta = {r: max(asked[r] - quotas.get(r, Decimal(0)), Decimal(0)) for r in RESOURCES}
     cap = c.pipeline.capacity.check(body.cluster_id, env, float(delta["cpu"]), float(delta["memory"]),
                                    namespace=body.namespace)
     detail = dict(cap.detail)
@@ -716,10 +721,13 @@
     with c.db.session() as s:
         repo = VerdictRepo(s)
         sweep = repo.latest_sweep(cluster_id)
-        stored = repo.of_day(cluster_id, sweep.day, ns).get(ns, []) if sweep is not None else []
+        stored = repo.of_day(cluster_id, sweep.day, ns, environment=st.environment).get(ns, []) if sweep is not None else []
         obj = _namespace_known(c, st, ns, stored=bool(stored))
-        until, hidden = _shadow(c, who, st, repo.first_days().get(cluster_id))
-        reco = RecommendationRepo(s).latest(cluster_id, ns)
+        first = repo.first_days().get(cluster_id)
+        if live and first is None:
+            first = datetime.now(timezone.utc).date()
+        until, hidden = _shadow(c, who, st, first)
+        reco = RecommendationRepo(s).latest(cluster_id, ns, st.environment)
         reco_view = recommendation_view(reco) if reco is not None else None
     team = c.cfg.metadata.team_of(((obj or {}).get("metadata") or {}).get("labels"))
     base = {"clusterId": cluster_id, "namespace": ns, "environment": st.environment, "team": team, "reason": None,
@@ -776,9 +784,9 @@
     with c.db.session() as s:
         repo = VerdictRepo(s)
         sweep = repo.latest_sweep(cluster_id)
-        judged = repo.of_day(cluster_id, sweep.day) if sweep is not None else {}
+        judged = repo.of_day(cluster_id, sweep.day, environment=st.environment) if sweep is not None else {}
         until, hidden = _shadow(c, who, st, repo.first_days().get(cluster_id))
-        open_recos = {r.namespace: r for r in RecommendationRepo(s).of_cluster(cluster_id, ["open"])}
+        open_recos = {r.namespace: r for r in RecommendationRepo(s).of_cluster(cluster_id, ["open"], environment=st.environment)}
         freed = {ns: _amount("cpu", freed_cores(r)) for ns, r in open_recos.items()}
         reco_ids = {ns: str(r.recommendation_id) for ns, r in open_recos.items()}
     base = {"clusterId": cluster_id, "day": sweep.day if sweep else None, "sweepStatus": sweep.status if sweep else None,
@@ -851,7 +859,7 @@
     st = _scoped_cluster(c, who, cluster_id)
     with c.db.session() as s:
         until, hidden = _shadow(c, who, st, VerdictRepo(s).first_days().get(cluster_id))
-        rows = [] if hidden else RecommendationRepo(s).of_cluster(cluster_id, [state] if state else None)
+        rows = [] if hidden else RecommendationRepo(s).of_cluster(cluster_id, [state] if state else None, environment=st.environment)
         items = [recommendation_view(r) for r in sorted(rows, key=lambda r: (-freed_cores(r), r.namespace))]
     return {"clusterId": cluster_id, "shadowUntil": until, "items": items}
 
@@ -865,7 +873,7 @@
     repo = RecommendationRepo(s)
     row = repo.lock(key) if lock else repo.get(key)
     _, hidden = _shadow(c, who, st, VerdictRepo(s).first_days().get(st.cluster_id))
-    if row is None or row.cluster_id != st.cluster_id or row.namespace != ns or hidden:
+    if row is None or row.cluster_id != st.cluster_id or row.namespace != ns or row.environment != st.environment or hidden:
         raise Problem(404, "recommendation-not-found", f"No recommendation {rid} for {ns} on {st.cluster_id}")
     return row
 
@@ -896,6 +904,7 @@
     moved since it was made is 409 `recommendation-stale` and is superseded. During the cluster's shadow period only
     platform leads (`reports:read`) see a recommendation, so for anyone else it is 404 `recommendation-not-found`."""
     st = _scoped_cluster(c, who, cluster_id, "quotas:write")
+    c.cfg.roles.require(who, "namespaces:write", st.environment)
     key = None if dry_run else _apply_key(key)
     with c.db.session() as s:
         row = _recommendation(c, who, s, st, ns, rid, lock=False)
@@ -905,10 +914,18 @@
             return replay
         if row.state != "open":
             raise Problem.conflict("recommendation-not-open", f"Recommendation {rid} is {row.state}, not open")
+        if row.created_on + timedelta(days=EXPIRES_AFTER_DAYS) <= datetime.now(timezone.utc).date():
+            raise Problem.conflict("recommendation-not-open", "The recommendation has expired")
         raw = _apply_raw(row, ns, cluster_id, body)
         reason = justification_of(row)
     files, _ = c.pipeline.read_folder(cluster_id, ns)
+    checked_etag = folder_etag(files)
+    check_if_match(etag, checked_etag, "change")
     why = stale_reason(row, files)
+    if why is None:
+        with refusals(c, who, cluster_id, ns, "update", dry_run=dry_run):
+            plan = c.pipeline.plan_namespace(who, cluster_id, raw, action="update", if_match=checked_etag)
+        why = proposed_mismatch(row, plan.files)
     if why is not None:
         if not dry_run:
             with c.db.session() as s:
@@ -916,16 +933,18 @@
                 if locked is not None and locked.state == "open":
                     RecommendationRepo(s).move(locked, "superseded", by=who.username, by_sub=who.sub)
         raise Problem.conflict("recommendation-stale", why)
-    with refusals(c, who, cluster_id, ns, "update", dry_run=dry_run):
-        plan = c.pipeline.plan_namespace(who, cluster_id, raw, action="update", if_match=etag)
     if dry_run:
         return JSONResponse(PlanView.model_validate(plan.view()).model_dump(by_alias=True), status_code=200)
     text = f"{body.justification} — {reason}" if body and body.justification else reason
-    with team_request(c, who, plan.facts.get("team")), c.db.session() as s:
+    with ExitStack() as tokens, c.db.session() as s:
         locked = RecommendationRepo(s).lock(row.recommendation_id)
+        replay = _replay(s, who, key, raw)
+        if replay is not None:
+            return replay
         if locked is None or locked.state != "open":
             raise Problem.conflict("recommendation-not-open", f"Recommendation {rid} is "
                                                               f"{locked.state if locked else 'gone'}, not open")
+        tokens.enter_context(team_request(c, who, plan.facts.get("team")))
         repo = RequestRepo(s)
         req = c.pipeline.submit(who, plan, repo, JobRepo(s), idempotency_key=key, body_fingerprint=fingerprint(raw),
                                 justification=text)
@@ -1011,17 +1030,13 @@
     where") and the placement backtest (docs/02: "A backtest job replays 30 days of snapshots ... The target is zero overcommit
     breaches"), as the worker stored them (capacity_weekly, placement_backtest). Each row of a report names its environment;
     only the rows of the environments where the caller holds reports:read are returned, and `summary.hiddenRows` counts the
-    others. The summary's other figures are the whole report's."""
+    others. The summary describes the visible rows."""
     envs = {e for e in c.cfg.allowed_environments if c.cfg.roles.allowed(who, "reports:read", e)}
-    rows_key = "clusters" if kind == "rebalance" else "placements"
     with c.db.session() as s:
         stored = ReportRepo(s).latest(kind, limit)
         items = []
         for r in stored:
-            body = dict(r.body)
-            rows = body.get(rows_key) or []
-            kept = [x for x in rows if x.get("environment") in envs]
-            body[rows_key] = kept
+            body, summary = scoped_report(r, envs)
             items.append({"periodStart": r.period_start, "periodEnd": r.period_end, "createdAt": r.created_at,
-                          "summary": {**r.summary, "hiddenRows": len(rows) - len(kept)}, "body": body})
+                          "summary": summary, "body": body})
     return {"kind": kind, "items": items}
--- a/cmapi/src/cmapi/plugins/quotas/__init__.py
+++ b/cmapi/src/cmapi/plugins/quotas/__init__.py
@@ -93,7 +93,7 @@
                          "expiresAt": ann.get("cmapi.net/expires-at"), "tierHash": tier_hash,
                          "tierOutdated": bool(tier and env and c.cfg.tiers.is_outdated(env, tier, tier_hash)),
                          "openRequest": open_map.get((st.cluster_id, m["name"])),
-                         **row_verdict(verdicts.get((st.cluster_id, m["name"])), c.usage.configured, hidden)})
+                         **row_verdict(verdicts.get((st.cluster_id, m["name"])), c.usage.configured, hidden, env)})
     return rows
 
 
--- a/cmapi/tests/core/test_approvals.py
+++ b/cmapi/tests/core/test_approvals.py
@@ -444,3 +444,14 @@
             verb(person("ola", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER))
         assert e.value.code == "self-approval" and "rebuilt from Git" in e.value.detail
     assert led.approve(person("amy", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER))
+
+
+def test_rightsizing_facts_can_be_named_by_an_approval_rule():
+    expr = Expression('rightsizing and rightsizingDirection == "decrease" and rightsizingRiskVerdict')
+    assert expr({"rightsizing": True, "rightsizingDirection": "decrease", "rightsizingRiskVerdict": True})
+
+
+def test_rightsizing_needs_a_person_without_its_own_policy(rules):
+    req = rules.decide(facts(environment="rnd", action="update", reason="rightsizing", rightsizing=True))
+    assert req.slots and not req.approved_at_plan
+    assert not rules._matches({"match": {"plugin": "namespaces"}}, {"plugin": "namespaces", "rightsizing": True})
--- a/cmapi/tests/service/test_capacity_analysis_27_29.py
+++ b/cmapi/tests/service/test_capacity_analysis_27_29.py
@@ -13,6 +13,7 @@
 
 import sys
 import uuid
+from dataclasses import replace
 from datetime import datetime, timedelta, timezone
 from decimal import Decimal
 from pathlib import Path
@@ -28,7 +29,7 @@
 from cmapi.core.db.models import (AnalysisSweepRow, CapacityReservationRow, ChangeRequestRow, JobRow,   # noqa: E402
                                   RecommendationRow)
 from cmapi.core.db.repo import JobRepo                                    # noqa: E402
-from test_flow import NS, OLA, OPAL, auth, run_jobs                       # noqa: E402
+from test_flow import AMY, NS, OLA, OPAL, auth, run_jobs                       # noqa: E402
 from test_usage_verdicts_310 import ONE, relist, synced_namespace         # noqa: E402
 from usage_fake import GiB, Fake, FakeMetrics                             # noqa: E402
 
@@ -224,7 +225,9 @@
 def test_automatic_decreases_are_off_by_default_so_the_loop_opens_no_request(world):
     """#29, criterion 3: "Automatic decreases require the outstanding product decision before activation". The instance's
     analysis.yaml names no rightsizing block: the switch is off, and an opted-in decrease goes to the team instead."""
-    judged(world, analysis=AnalysisSettings({"shadowDays": 0, "rightsizing": {"environments": ["dev"]}}, {"rnd", "dev"}))
+    st = world[1].registry.clusters["CRC"]
+    st.policy = replace(st.policy, environment="rnd")
+    judged(world, analysis=AnalysisSettings({"shadowDays": 0}, {"rnd", "dev"}))
     opted_in(world)
     sweep_now(world)
     assert world[1].analysis.auto_apply_decreases is False
@@ -238,18 +241,20 @@
 def test_with_the_switch_on_only_an_opted_in_decrease_of_a_rightsizing_environment_is_applied(world):
     """#29, criteria 1 and 2: only opted-in namespaces of the rightsizing environments enter; the decrease is an ordinary
     request, cmapi's own, decided by the approval rules and delivered through the pipeline."""
-    on = AnalysisSettings({"shadowDays": 0, "rightsizing": {"environments": ["dev"], "autoApplyDecreases": True}},
+    st = world[1].registry.clusters["CRC"]
+    st.policy = replace(st.policy, environment="rnd")
+    on = AnalysisSettings({"shadowDays": 0, "rightsizing": {"environments": ["rnd"], "autoApplyDecreases": True}},
                           {"rnd", "dev"})
     judged(world, analysis=on)
     sweep_now(world)
     weekly(world)
     assert open_reco(world)["state"] == "open", "not opted in: told, never applied"
     opted_in(world)
-    off_env = AnalysisSettings({"shadowDays": 0, "rightsizing": {"environments": ["rnd"], "autoApplyDecreases": True}},
+    off_env = AnalysisSettings({"shadowDays": 0, "rightsizing": {"environments": [], "autoApplyDecreases": True}},
                                {"rnd", "dev"})
     world[1].analysis = off_env
     weekly(world)
-    assert open_reco(world)["state"] == "open", "dev is not a rightsizing environment here"
+    assert open_reco(world)["state"] == "open", "the instance opted out of rnd"
     world[1].analysis = on
     weekly(world)
     applied = world[0].get(RECOS + "?state=applied", headers=headers(world)).json()["items"]
@@ -258,6 +263,9 @@
         row = s.get(ChangeRequestRow, applied[0]["requestId"])
         assert (row.reason, row.requester_username, row.requester_kind) == ("rightsizing", "cmapi-rightsizing", "service")
         assert row.plan["facts"]["rightsizing"] is True and row.plan["facts"]["rightsizingRiskVerdict"] is False
+        assert row.status == "pending_approval"
+    accepted = world[0].post(f"/api/v1/requests/{applied[0]['requestId']}:approve", json={}, headers=headers(world, AMY, "amy"))
+    assert accepted.status_code == 200, accepted.text
     run_jobs(world[1])
     with world[1].db.session() as s:
         assert s.get(ChangeRequestRow, applied[0]["requestId"]).status == "synced"
@@ -283,6 +291,7 @@
     assert (a["state"], a["shadowUntil"], a["verdicts"], a["recommendation"]) == ("shadow", until, [], None)
     assert client.get(RECOS, headers=headers(world)).json()["items"] == []
     assert client.get("/api/v1/clusters/CRC/analysis/namespaces", headers=headers(world)).json()["state"] == "shadow"
+    assert client.get(ANALYSIS + "?live=true", headers=headers(world)).json()["state"] == "shadow"
     # A platform lead (reports:read: cmapi-operator) sees them all from the first day.
     lead = headers(world, OPAL, "opal")
     assert client.get("/api/v1/quotas", headers=lead).json()["items"][0]["verdict"] == "requests-oversized"
@@ -290,6 +299,9 @@
     reco = client.get(RECOS, headers=lead).json()["items"][0]
     etag = client.get(ONE, headers=lead).json()["etag"]
     hidden = client.post(f"{ONE}/recommendations/{reco['id']}:apply", headers={**headers(world), "If-Match": f'"{etag}"'})
+    assert hidden.status_code == 404 and hidden.json()["code"] == "recommendation-not-found"
+    hidden = client.post(f"{ONE}/recommendations/{reco['id']}:dismiss", headers=headers(world),
+                         json={"reason": "later", "until": (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()})
     assert hidden.status_code == 404 and hidden.json()["code"] == "recommendation-not-found"
 
 
@@ -475,3 +487,219 @@
     assert (cluster["clusterId"], cluster["above"], cluster["target"]) == ("CRC", ["cpu"], 0.85)
     assert cluster["candidates"][0]["namespace"] == NAME and cluster["candidates"][0]["cpu"] == 8000
     assert cluster["candidates"][0]["to"] is None and "no cluster" in cluster["candidates"][0]["why"]
+
+
+def test_live_analysis_is_hidden_before_the_first_sweep(world):
+    judged(world, analysis=AnalysisSettings({"shadowDays": 30}, {"dev"}))
+    response = world[0].get(ANALYSIS + "?live=true", headers=headers(world)).json()
+    assert response["state"] == "shadow" and response["verdicts"] == [] and response["headline"] is None
+
+
+@pytest.mark.parametrize("header, status", [(None, 428), ('"obsolete"', 412)])
+def test_stale_advice_respects_if_match_before_superseding(world, header, status):
+    judged(world)
+    sweep_now(world)
+    reco = open_reco(world)
+    with world[1].db.session() as s:
+        row = s.get(RecommendationRow, uuid.UUID(reco["id"]))
+        row.current_size = {**row.current_size, "quota": {**row.current_size["quota"], "requests.cpu": 12}}
+    h = headers(world)
+    if header:
+        h["If-Match"] = header
+    response = world[0].post(f"{ONE}/recommendations/{reco['id']}:apply", headers=h)
+    assert response.status_code == status
+    assert open_reco(world)["id"] == reco["id"]
+
+
+def test_an_expired_recommendation_is_held_even_if_sweeps_stop(world):
+    judged(world)
+    sweep_now(world)
+    reco = open_reco(world)
+    with world[1].db.session() as s:
+        row = s.get(RecommendationRow, uuid.UUID(reco["id"]))
+        row.created_on -= timedelta(days=14)
+    etag = world[0].get(ONE, headers=headers(world)).json()["etag"]
+    r = world[0].post(f"{ONE}/recommendations/{reco['id']}:apply", headers=headers(world, **{"If-Match": etag}))
+    assert r.status_code == 409 and r.json()["code"] == "recommendation-not-open"
+    weekly(world)
+    with world[1].db.session() as s:
+        row = s.get(RecommendationRow, uuid.UUID(reco["id"]))
+        assert row.state == "expired" and row.notified_on is None
+
+
+def test_backtest_needs_observations_and_reads_placements_in_bulk(world):
+    from sqlalchemy import event
+    from cmapi.capacity.backtest import replay
+
+    ctx = world[1]
+    now = datetime.now(timezone.utc)
+    with ctx.db.session() as s:
+        for i in range(20):
+            s.add(CapacityReservationRow(placement_id=f"pl-{i}", cluster_id="CRC", env="dev", team="payments",
+                                         cpu=1, memory=GiB, pods=1, created_at=now - timedelta(hours=1),
+                                         expires_at=now - timedelta(minutes=45)))
+    with ctx.db.session() as s:
+        reads = []
+        event.listen(s.connection(), "before_cursor_execute",
+                     lambda conn, cursor, stmt, params, context, many: reads.append(stmt))
+        result = replay(s, ctx.registry.snapshots(), ctx.capacity, ctx.placement, now)
+        assert len(reads) <= 3
+        assert result["summary"]["met"] is None and result["summary"]["unknown"] == 20
+
+
+def test_weekly_decisions_hold_recommendation_rows(world):
+    from sqlalchemy import text
+    from sqlalchemy.exc import OperationalError
+    from cmapi.capacity.advice import RecommendationRepo
+
+    judged(world)
+    sweep_now(world)
+    ctx = world[1]
+    with ctx.db.session() as first:
+        row, = RecommendationRepo(first).open_of_states(["open"])
+        with pytest.raises(OperationalError, match="lock timeout"):
+            with ctx.db.session() as second:
+                second.execute(text("SET LOCAL lock_timeout = '100ms'"))
+                RecommendationRepo(second).lock(row.recommendation_id)
+
+
+def test_capacity_check_uses_the_same_baseline_as_the_patch(world):
+    synced_namespace(world)
+    world[3].objects[("ResourceQuota", NAME, f"{NAME}-quota")]["spec"]["hard"]["requests.cpu"] = "2"
+    relist(world[1])
+    r = world[0].post("/api/v1/capacity:check", json={"clusterId": "CRC", "tier": "medium", "namespace": NAME},
+                      headers=headers(world))
+    assert r.status_code == 200 and r.json()["asked"]["cpu"] == 8000
+
+
+def test_reports_hide_out_of_scope_rows_including_skipped_and_totals(world, monkeypatch):
+    from cmapi.capacity.reports import ReportRepo
+
+    client, ctx = world[:2]
+    today = datetime.now(timezone.utc).date()
+    with ctx.db.session() as s:
+        ReportRepo(s).put("rebalance", today, today, {
+            "summary": {"clusters": 7, "aboveTarget": 1}, "measuredEnvironments": ["rnd"] * 7,
+            "clusters": [{"environment": "rnd", "clusterId": "elsewhere", "candidates": []}],
+            "skipped": [{"environment": "rnd", "clusterId": "private"}, {"clusterId": "legacy"}]})
+    allowed = ctx.cfg.roles.allowed
+    monkeypatch.setattr(ctx.cfg.roles, "allowed", lambda who, permission, env=None:
+                        env != "rnd" and allowed(who, permission, env))
+    response = client.get("/api/v1/capacity/reports?kind=rebalance", headers=headers(world, OPAL, "opal"))
+    assert response.status_code == 200
+    report = response.json()["items"][0]
+    assert report["body"]["clusters"] == report["body"]["skipped"] == []
+    assert report["summary"]["clusters"] == report["summary"]["aboveTarget"] == 0
+
+
+def test_caller_without_namespace_write_cannot_supersede_a_stale_recommendation(world, monkeypatch):
+    judged(world)
+    sweep_now(world)
+    ctx = world[1]
+    rec = open_reco(world)
+    h = headers(world, **{"If-Match": world[0].get(ONE, headers=headers(world)).json()["etag"]})
+    with ctx.db.session() as s:
+        row = s.get(RecommendationRow, uuid.UUID(rec["id"]))
+        row.current_size = {**row.current_size, "quota": {**row.current_size["quota"], "requests.cpu": 99}}
+    allowed = ctx.cfg.roles.allowed
+    monkeypatch.setattr(ctx.cfg.roles, "allowed", lambda who, permission, env=None:
+                        permission != "namespaces:write" and allowed(who, permission, env))
+    response = world[0].post(f"{ONE}/recommendations/{rec['id']}:apply", headers=h)
+    assert response.status_code == 403
+    assert open_reco(world)["id"] == rec["id"]
+
+
+def test_cluster_sweep_serializes_before_measuring(world):
+    from types import SimpleNamespace
+    from sqlalchemy import text
+    from sqlalchemy.exc import OperationalError
+    from cmapi.jobs.usage_sweep import usage_sweep
+
+    ctx = world[1]
+    judged(world)
+    with ctx.db.session() as first:
+        first.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('cmapi-usage-sweep:CRC', 0))"))
+        with pytest.raises(OperationalError, match="lock timeout"):
+            with ctx.db.session() as second:
+                second.execute(text("SET LOCAL lock_timeout = '100ms'"))
+                usage_sweep(ctx, second, SimpleNamespace(payload={"clusterId": "CRC"}))
+
+
+def test_recommendation_from_a_previous_environment_is_hidden(world):
+    judged(world)
+    sweep_now(world)
+    rec = open_reco(world)
+    with world[1].db.session() as s:
+        row = s.get(RecommendationRow, uuid.UUID(rec["id"]))
+        row.environment = "prod"
+    assert world[0].get(RECOS, headers=headers(world)).json()["items"] == []
+    assert world[0].get(ANALYSIS, headers=headers(world)).json()["recommendation"] is None
+    etag = world[0].get(ONE, headers=headers(world)).json()["etag"]
+    response = world[0].post(f"{ONE}/recommendations/{rec['id']}:apply", headers=headers(world, **{"If-Match": etag}))
+    assert response.status_code == 404
+
+
+def test_smtp_failure_does_not_undo_another_recommendations_notice(world, monkeypatch):
+    from unittest.mock import Mock
+    from cmapi.capacity import rightsizing
+
+    judged(world)
+    sweep_now(world)
+    notifier = Mock()
+    notifier.send.side_effect = OSError("relay unavailable")
+    monkeypatch.setattr(rightsizing, "notifier_for", lambda ctx: notifier)
+    ctx = world[1]
+    with ctx.db.session() as s:
+        counts = rightsizing.loop(ctx, s)
+        assert counts["failed"] == 1 and counts["notified"] == 0
+        assert s.query(RecommendationRow).one().notified_on is None
+
+
+def test_simultaneous_apply_replays_the_same_request(world, monkeypatch):
+    from concurrent.futures import ThreadPoolExecutor
+    from threading import Barrier
+
+    judged(world)
+    sweep_now(world)
+    rec = open_reco(world)
+    client, ctx = world[:2]
+    url = f"{ONE}/recommendations/{rec['id']}:apply"
+    h = headers(world, **{"If-Match": client.get(ONE, headers=headers(world)).json()["etag"]})
+    both_planned = Barrier(2)
+    original = ctx.pipeline.plan_namespace
+
+    def plan(*args, **kwargs):
+        result = original(*args, **kwargs)
+        both_planned.wait(timeout=15)
+        return result
+
+    monkeypatch.setattr(ctx.pipeline, "plan_namespace", plan)
+    with ThreadPoolExecutor(max_workers=2) as pool:
+        replies = list(pool.map(lambda _: client.post(url, headers=h), range(2)))
+    assert [r.status_code for r in replies] == [202, 202]
+    assert replies[0].json()["requestId"] == replies[1].json()["requestId"]
+
+
+def test_failed_latest_sweep_cannot_trigger_an_automatic_decrease(world):
+    st = world[1].registry.clusters["CRC"]
+    st.policy = replace(st.policy, environment="rnd")
+    judged(world, analysis=AnalysisSettings({"shadowDays": 0, "rightsizing": {"autoApplyDecreases": True}}, {"rnd"}))
+    opted_in(world)
+    sweep_now(world)
+    with world[1].db.session() as s:
+        s.query(AnalysisSweepRow).one().status = "failed"
+    weekly(world)
+    assert open_reco(world)["state"] == "open"
+
+
+def test_named_tier_drift_rejects_the_rendered_size(world):
+    judged(world)
+    sweep_now(world)
+    rec = open_reco(world)
+    with world[1].db.session() as s:
+        row = s.get(RecommendationRow, uuid.UUID(rec["id"]))
+        row.proposed_size = {**row.proposed_size, "tier": "medium"}
+    etag = world[0].get(ONE, headers=headers(world)).json()["etag"]
+    response = world[0].post(f"{ONE}/recommendations/{rec['id']}:apply", headers=headers(world, **{"If-Match": etag}))
+    assert response.status_code == 409 and response.json()["code"] == "recommendation-stale"
+    assert world[0].get(RECOS + "?state=superseded", headers=headers(world)).json()["items"][0]["id"] == rec["id"]
--- a/cmapi/tests/service/test_capacity_rules_27_29.py
+++ b/cmapi/tests/service/test_capacity_rules_27_29.py
@@ -105,7 +105,7 @@
 
 def test_the_quota_snaps_to_a_named_tier_only_through_the_snap_function():
     p = propose("rnd", RND, WASTE, usage(), {"cpu": 4.0, "memory": 6 * GiB}, {"cpu": 16.0, "memory": 32 * GiB}, "50",
-                quota_changed_recently=False, snap=lambda env, hard: "medium")
+                quota_changed_recently=False, snap=lambda env, hard: ("medium", hard))
     assert isinstance(p, Proposal) and p.proposed["tier"] == "medium"
 
 
@@ -150,12 +150,13 @@
     assert s.rightsizing_environments == {"rnd", "qa"}
     assert s.sizing_of("qa") == Sizing(1.20, 1.15)
     t = AnalysisSettings({"environments": {"dev": {"headroomFactor": 1.5, "quotaBuffer": 1.2}},
-                          "rightsizing": {"environments": ["dev"], "autoApplyDecreases": True}, "shadowDays": 14}, {"dev"})
+                          "rightsizing": {"environments": ["rnd"], "autoApplyDecreases": True}, "shadowDays": 14}, {"rnd", "dev"})
     assert (t.sizing_of("dev"), t.rightsizing_environments, t.auto_apply_decreases, t.shadow_days) == \
-        (Sizing(1.5, 1.2), {"dev"}, True, 14)
+        (Sizing(1.5, 1.2), {"rnd"}, True, 14)
     for raw, words in [({"shadowDays": 120}, "0 to 90"), ({"offPeak": {"hour": 24}}, "0 to 23"),
                        ({"offPeak": {"timezone": "Mars/Base"}}, "no time zone"),
                        ({"rightsizing": {"environments": ["prod"]}}, "may not name"),
+                       ({"rightsizing": {"environments": ["dev"]}}, "may not name"),
                        ({"rightsizing": {"autoApplyDecreases": "yes"}}, "true or false"),
                        ({"environments": {"dev": {"headroomFactor": 0.5}}}, "a factor from 1"),
                        ({"rightsizing": {"environments": ["qa"]}}, "not served")]:
@@ -221,3 +222,110 @@
     short = history.forecast(pts[:10], AT.date(), {"warn": 0.85, "critical": 0.95})
     assert short["state"] == "insufficient-history" and short["cpu"]["daysToWarn"] is None
     assert history.days_to(0.9, 0.0, 0.85) == 0.0 and history.days_to(0.5, -0.01, 0.85) is None
+
+
+def test_one_local_day_cannot_have_two_recurring_sweeps():
+    settings = AnalysisSettings({"offPeak": {"hour": 23, "timezone": "America/Chicago"}}, {"dev"})
+    first = datetime(2026, 11, 27, 7, tzinfo=timezone.utc)
+    assert not due(state(), settings, first, first + timedelta(hours=22))
+
+
+def test_a_nearby_tier_cannot_break_the_half_step_cap():
+    p = propose("rnd", RND, WASTE, usage(), {"cpu": 4.0, "memory": GiB}, {"cpu": 33.0, "memory": 64 * GiB}, "100",
+                quota_changed_recently=False,
+                snap=lambda env, hard: ("medium", {"requests.cpu": "16", "requests.memory": "32Gi", "pods": "100"}))
+    assert p.proposed["tier"] is None and p.proposed["quota"]["requests.cpu"] == "17"
+
+
+def test_quiet_period_uses_the_changed_quota_even_when_the_maximum_delta_is_zero():
+    from cmapi.capacity.advice import quota_changed
+
+    def files(cpu):
+        return {"quota.yaml": f"kind: ResourceQuota\nmetadata: {{name: q}}\nspec: {{hard: {{requests.cpu: '{cpu}'}}}}"}
+
+    assert quota_changed({"facts": {"quotaIncreasePct": 25, "tierChange": "custom"}}, "update")
+    assert quota_changed({"facts": {"quotaIncreasePct": 0}, "prev": files(8), "files": files(4)}, "update")
+    assert not quota_changed({"facts": {"quotaIncreasePct": 0}, "prev": files(4), "files": files(4)}, "update")
+
+
+def test_scoped_rebalance_hides_skipped_clusters_and_recomputes_summary():
+    from types import SimpleNamespace
+    from cmapi.capacity.reports import scoped_report
+
+    row = SimpleNamespace(kind="rebalance", body={"clusters": [], "measuredEnvironments": ["qa", "prod"],
+                          "skipped": [{"environment": "prod", "clusterId": "private"}, {"clusterId": "legacy"}]})
+    body, summary = scoped_report(row, {"qa"})
+    assert body == {"clusters": [], "skipped": []}
+    assert summary["clusters"] == 1 and summary["skipped"] == 0
+
+
+def test_scoped_backtest_counts_only_visible_placements():
+    from types import SimpleNamespace
+    from cmapi.capacity.reports import scoped_report
+
+    rows = [{"environment": e, "breaches": hits, "breached": bool(hits), "observations": 1, "betterScored": None}
+            for e, hits in [("rnd", []), ("prod", [{"resource": "cpu"}])]]
+    body, summary = scoped_report(SimpleNamespace(kind="placement-backtest", body={"placements": rows}), {"rnd"})
+    assert body["placements"] == rows[:1]
+    assert summary["breaches"] == 0 and summary["placements"] == 1 and summary["met"] is True
+
+
+def test_rounded_fleet_coverage_cannot_make_a_partial_day_fit_for_forecasting():
+    pts = [{"at": AT + timedelta(days=i), "coverage": 1.0, "included": 24999, "matching": 25000,
+            "cpu": {"commitment": .5}, "memory": {"commitment": .5}} for i in range(30)]
+    assert history.forecast(pts, AT.date(), {"warn": .85, "critical": .95})["state"] == "insufficient-history"
+
+
+def test_ranking_ignores_a_hold_that_expired_before_it_was_reclaimed():
+    from types import SimpleNamespace
+    from cmapi.capacity.backtest import ReplayHistory
+
+    history = object.__new__(ReplayHistory)
+    history.holds = {"CRC": [SimpleNamespace(placement_id="other", created_at=AT - timedelta(hours=2),
+                             expires_at=AT - timedelta(minutes=1), released_at=AT + timedelta(minutes=5), cpu=1, memory=GiB)]}
+    assert history.held("CRC", AT, "chosen") == {"cpu": 0, "memory": 0}
+
+
+
+def test_replayed_usage_percentile_excludes_future_and_expired_samples():
+    from cmapi.capacity.backtest import ReplayHistory
+    history = object.__new__(ReplayHistory)
+    times = [AT - timedelta(days=14), AT - timedelta(days=1), AT, AT + timedelta(seconds=1)]
+    history.times = {"CRC": times}
+    history.groups = {}
+    for instant, load in zip(times, [99, 2, 8, 99]):
+        snap = row(instant, 4)
+        snap.cpu["usedAvg"] = load
+        history.groups[("CRC", instant)] = {"cluster": snap}
+    assert history.usage_p95("CRC", AT) == {"cpu": .77}
+
+
+def test_partial_quota_history_holds_the_whole_decrease():
+    unknown = Verdict("memory", "insufficient-data", "info", "missing quota history")
+    result = propose("rnd", RND, WASTE + [unknown], usage(), {"cpu": 4.0, "memory": GiB},
+                     {"cpu": 16.0, "memory": 64 * GiB}, "100", quota_changed_recently=False)
+    assert isinstance(result, Skipped)
+
+
+def test_quota_verdict_from_a_previous_environment_is_hidden():
+    from cmapi.capacity.sweep import row_verdict
+    risk = Verdict("cpu", "quota-tight", "risk", "tight", {"environment": "prod"})
+    assert row_verdict((AT.date(), [risk]), True, environment="dev")["verdict"] == "insufficient-data"
+
+
+def test_multiple_observations_of_one_placement_count_once():
+    from cmapi.capacity.backtest import summary_of
+
+    rows = [{"breached": True, "observations": 3, "breaches": [{"resource": r} for _ in range(3) for r in ("cpu", "memory")],
+             "betterScored": None}]
+    summary = summary_of(rows)
+    assert (summary["placements"], summary["breaches"], summary["breachRows"], summary["met"]) == (1, 1, 6, False)
+
+
+def test_an_increase_is_advice_only_even_in_rnd_and_a_decrease_is_advice_only_in_prod():
+    up = propose("rnd", Sizing(1.1, 1.25), RISK, usage(), {"cpu": 8.0, "memory": GiB}, {"cpu": 8.0, "memory": 8 * GiB},
+                 "50", quota_changed_recently=False)
+    down = propose("prod", RND, WASTE, usage(), {"cpu": 4.0, "memory": GiB}, {"cpu": 16.0, "memory": 32 * GiB}, "50",
+                   quota_changed_recently=False)
+    assert up.direction == "increase" and up.advice_only
+    assert down.direction == "decrease" and down.advice_only
--- a/cmapi-portal-ui/src/api/schema.generated.ts
+++ b/cmapi-portal-ui/src/api/schema.generated.ts
@@ -284,7 +284,7 @@
          *     where") and the placement backtest (docs/02: "A backtest job replays 30 days of snapshots ... The target is zero overcommit
          *     breaches"), as the worker stored them (capacity_weekly, placement_backtest). Each row of a report names its environment;
          *     only the rows of the environments where the caller holds reports:read are returned, and `summary.hiddenRows` counts the
-         *     others. The summary's other figures are the whole report's.
+         *     others. The summary describes the visible rows.
          *
          *     **Requires** `reports:read`.
          */
@@ -9695,18 +9695,22 @@
                      *           "body": {
                      *             "from": "2026-11-02",
                      *             "notReplayed": [
-                     *               "usageHeadroom",
                      *               "teamAffinity",
-                     *               "maxNamespaces"
+                     *               "maxNamespaces",
+                     *               "placementConstraints",
+                     *               "observedNamespaceHolds",
+                     *               "originalAmountsOfClaimedHolds",
+                     *               "historicalClusterPolicy"
                      *             ],
                      *             "placements": [
                      *               {
                      *                 "betterScored": null,
-                     *                 "breached": false,
+                     *                 "breached": null,
                      *                 "breaches": [],
                      *                 "chosenExcluded": null,
                      *                 "clusterId": "CRC",
                      *                 "environment": "dev",
+                     *                 "observations": 0,
                      *                 "placedAt": "2026-12-02T17:20:24.500506+00:00",
                      *                 "placementId": "pl-20261202-facad9bf",
                      *                 "replayedFirst": "CRC",
@@ -9723,9 +9727,10 @@
                      *             "breachRows": 0,
                      *             "breaches": 0,
                      *             "hiddenRows": 0,
-                     *             "met": true,
+                     *             "met": null,
                      *             "placements": 1,
                      *             "target": 0,
+                     *             "unknown": 1,
                      *             "windowDays": 30
                      *           }
                      *         }
--- a/docs/04-api-examples.md
+++ b/docs/04-api-examples.md
@@ -2465,16 +2465,17 @@
       "body": {
         "from": "2026-11-02",
         "notReplayed": [
-          "usageHeadroom"
+          "teamAffinity"
         ],
         "placements": [
           {
             "betterScored": null,
-            "breached": false,
+            "breached": null,
             "breaches": [],
             "chosenExcluded": null,
             "clusterId": "CRC",
             "environment": "dev",
+            "observations": 0,
             "placedAt": "2026-12-02T17:20:24.500506+00:00",
             "placementId": "pl-20261202-facad9bf",
             "replayedFirst": "CRC",
@@ -2491,9 +2492,10 @@
         "breachRows": 0,
         "breaches": 0,
         "hiddenRows": 0,
-        "met": true,
+        "met": null,
         "placements": 1,
         "target": 0,
+        "unknown": 1,
         "windowDays": 30
       }
     }
@@ -2502,7 +2504,7 @@
 }
 ```
 
-`body.items[0].body.notReplayed` has 3 items in the run. The first is shown.
+`body.items[0].body.notReplayed` has 6 items in the run. The first is shown.
 
 ### Check whether a size fits a cluster
 
--- a/docs/14-authorization.md
+++ b/docs/14-authorization.md
@@ -204,7 +204,7 @@
 
 ### Step 5: who can approve or reject
 
-An approval and a rejection have more checks than the permission, the same for both (`approvals.py:476-502`, `ApprovalLedger._eligible`, which starts with `decider_refusal`, `approvals.py:329-349`; #779). Before #779 a rejection had only the permission in the environment, so an approver in no approving group of the request could veto it. The request is locked first. The checks are in this order; between the first and the second, a request that is not `pending_approval` gets 409 `not-pending`:
+An approval and a rejection have more checks than the permission, the same for both (`approvals.py:481-507`, `ApprovalLedger._eligible`, which starts with `decider_refusal`, `approvals.py:334-354`; #779). Before #779 a rejection had only the permission in the environment, so an approver in no approving group of the request could veto it. The request is locked first. The checks are in this order; between the first and the second, a request that is not `pending_approval` gets 409 `not-pending`:
 
 | Check | Refusal |
 |---|---|
@@ -218,7 +218,7 @@
 
 Who can reject is who can approve. The last check is the same matching for both, so it does not depend on the order of the rule's slots: when an approver of two groups holds the seat of the first, a person of that first group can still approve, and so can still reject (`test_who_may_reject_is_who_may_approve_and_the_group_is_one_still_open`, `tests/core/test_approvals.py`). A rejection that passes ends the request and moves no approval. Its approvals row records a group that is still needed when the caller is in one, and otherwise the group that the caller's approval would have counted for (`counted_for`, with `decision` reject; docs/16). The tests are in `test_reject_decision_779_780.py`.
 
-`GET /api/v1/requests?approver=me` lists a pending request only when `:approve` would take the caller's approval of it now (#840; docs/01, "Approval of record": it "lists what a person can approve"). It asks the same checks in the same order, the permission in the request's environment and then the table above (`ApprovalLedger.can_approve`, `approvals.py:463-474`), and writes nothing. So the list does not show a request to its requester or to its submitter or a client owner (where the rule forbids self-approval), to a person who already approved it, or to a caller without `requests:approve` in its environment. Before #840 it checked only the approving group and the person check, so the portal's Approvals tab offered Approve on requests that `:approve` then refused. The checks that read only the caller (`decider_refusal`) decide whole environments before any read, and the query keeps only the pending requests of the environments left, so a caller who can decide nothing reads no ledger (`requests.py:67-75`). For any other caller the list reads the ledgers of all its candidates at once, one SELECT of their approvals and one of the names that rebuilt requests' commits give, and asks each `can_approve` (`requests.py:81-85`, `RequestRepo.ledgers`, `repo.py:293-316`); the page's views use the same ledgers. So its cost does not grow with the pending requests, beyond the page (#851, `test_approver_me_bulk_851.py`). The tests are in `test_approver_me_840.py` (service) and `tests/core/test_approver_me_840.py` (the ledger and the local app); the decision and its sources are in `docs/reviews/2026-12-02-issue-840/README.md`, and those of the bulk read in `docs/reviews/2026-12-02-issue-851/README.md`.
+`GET /api/v1/requests?approver=me` lists a pending request only when `:approve` would take the caller's approval of it now (#840; docs/01, "Approval of record": it "lists what a person can approve"). It asks the same checks in the same order, the permission in the request's environment and then the table above (`ApprovalLedger.can_approve`, `approvals.py:468-479`), and writes nothing. So the list does not show a request to its requester or to its submitter or a client owner (where the rule forbids self-approval), to a person who already approved it, or to a caller without `requests:approve` in its environment. Before #840 it checked only the approving group and the person check, so the portal's Approvals tab offered Approve on requests that `:approve` then refused. The checks that read only the caller (`decider_refusal`) decide whole environments before any read, and the query keeps only the pending requests of the environments left, so a caller who can decide nothing reads no ledger (`requests.py:67-75`). For any other caller the list reads the ledgers of all its candidates at once, one SELECT of their approvals and one of the names that rebuilt requests' commits give, and asks each `can_approve` (`requests.py:81-85`, `RequestRepo.ledgers`, `repo.py:293-316`); the page's views use the same ledgers. So its cost does not grow with the pending requests, beyond the page (#851, `test_approver_me_bulk_851.py`). The tests are in `test_approver_me_840.py` (service) and `tests/core/test_approver_me_840.py` (the ledger and the local app); the decision and its sources are in `docs/reviews/2026-12-02-issue-840/README.md`, and those of the bulk read in `docs/reviews/2026-12-02-issue-851/README.md`.
 
 A decision is a person's (#811). docs/01, "Approval of record", has `:approve` and `:reject` "take the approver's own token", and its channel table has a channel integration call `:approve` "as a svc client with approvals:relay, naming the person, who must be eligible". So a service takes part in a decision only as the relay that names the person, and the one who decides is never a service. The check reads the instance's `identity.automationRoles`, as the requester check does (`is_automated`, `cmapi/src/cmapi/core/identity/claims.py`), and the ledger refuses a service client whatever the route passes. It refuses a token with no `preferred_username` claim too, since it names no person (`Identity.named`): Keycloak writes that claim from the `profile` client scope, so the client-credentials token of a client without that scope has only the `sub` of its service account and `azp`, and nothing in it says that it is a service. Such a token still signs in and reads as before, and it is not an automation account, so it may not send `onBehalfOf`. The check comes before the other checks of a decision, so a tool gets one answer for every pending request: before #811 a token of a service client that held `cmapi-approver` and an approving group approved and rejected requests. `GET /api/v1/requests?approver=me` lists nothing for such a caller, since it can decide nothing. The refusal is 403: RFC 9110, section 15.5.4, "the server understood the request but refuses to fulfill it", and the client "SHOULD NOT automatically repeat the request with the same credentials". It has its own code, and not `forbidden`, because the way out is not a role: a person must decide (RFC 9457, section 3.1.1: "Consumers MUST use the "type" URI ... as the problem type's primary identifier"). The tests are in `test_person_decides_811.py` and `tests/core/test_approvals.py`; the decision and its sources are in `docs/reviews/2026-12-01-issue-811/README.md`.
 
@@ -297,7 +297,7 @@
 
 | Value | Where it comes from | Where it is kept |
 |---|---|---|
-| `sub` | The claim `sub` (`claims.py:93`) | The database. Self-approval compares it (`approvals.py:491-493`) |
+| `sub` | The claim `sub` (`claims.py:93`) | The database. Self-approval compares it (`approvals.py:496-498`) |
 | Username | The claim `preferred_username` (`claims.py:86`) | The database, and as a label of the namespace (`claims.py:3-5`) |
 | `email` | The claim `email` (`claims.py:97`) | The database |
 | `employee_id` | The claim `employee_id` (`claims.py:101`) | The database |
@@ -312,7 +312,7 @@
 A shared human account, for example `cmapi.requester`, that submits for many people is not in the design. A person cannot use `onBehalfOf` (`checks.py:98-102`), so a shared account would be recorded as the requester. It would have three effects:
 
 - Attribution is lost. Each request would carry the `sub` and the username of the shared account, and not those of the person.
-- The self-approval check fails. The check compares `sub` values (`approvals.py:491-493`). The requester would carry the `sub` of the shared account. A person who submits through it and then approves with their own account has another `sub`, so the check would not refuse.
+- The self-approval check fails. The check compares `sub` values (`approvals.py:496-498`). The requester would carry the `sub` of the shared account. A person who submits through it and then approves with their own account has another `sub`, so the check would not refuse.
 - The employee ID record is lost. The token of the shared account has one `employee_id`, or none, and a person's write needs one when the instance requires it (`checks.py:103-105`).
 
 A tool that must act for people has its own path: see the next section.
@@ -335,7 +335,7 @@
 | The tool sends `onBehalfOf`: a username or an employee ID | cmapi looks the value up in the directory. The person must be enabled, or the answer is 422 `unknown-user`. The person is recorded as the requester and the tool as the caller. The request is recorded as automated | `checks.py:113-119` |
 | A person sends `onBehalfOf` | 422 `on-behalf-of-not-allowed` | `checks.py:98-102`; `problem_docs.py:121` |
 
-Self-approval uses the requester and the submitter. The ledger refuses the requester as approver: `requester_sub` is the `sub` of the named person (`checks.py:64-68`, `pipeline.py:984`, `approvals.py:491-493`). It also refuses the submitter, which is the `sub` of the tool (or of the caller of the `:revert` that opened the request, #807), and the owners of a service client that sent the request (`identity.clientOwners`, #789), unless the approval rule has `selfApproval: true` (`ApprovalLedger.for_request`, `cmapi/src/cmapi/core/approvals.py:384-390`, which `RequestRepo.ledgers` and the local reference app both call, #809; `approvals.py:488-490`). The record keeps the submitter in `submittedBySub` and the owners in `clientOwners` (and in `starterClientOwners`, for a step of an operation that a service client started), and the response leaves them out (`checks.py:74-90`, `views.py:29-31`).
+Self-approval uses the requester and the submitter. The ledger refuses the requester as approver: `requester_sub` is the `sub` of the named person (`checks.py:64-68`, `pipeline.py:984`, `approvals.py:496-498`). It also refuses the submitter, which is the `sub` of the tool (or of the caller of the `:revert` that opened the request, #807), and the owners of a service client that sent the request (`identity.clientOwners`, #789), unless the approval rule has `selfApproval: true` (`ApprovalLedger.for_request`, `cmapi/src/cmapi/core/approvals.py:389-395`, which `RequestRepo.ledgers` and the local reference app both call, #809; `approvals.py:493-495`). The record keeps the submitter in `submittedBySub` and the owners in `clientOwners` (and in `starterClientOwners`, for a step of an operation that a service client started), and the response leaves them out (`checks.py:74-90`, `views.py:29-31`).
 
 With `onBehalfOf`, cmapi trusts the tool to name the person. The directory proves that the person exists and is enabled. It does not prove that the person signed in.
 
@@ -388,7 +388,7 @@
 | A caller cancels a request that is not theirs and does not hold `namespaces:protect` in its environment | "Only the requester or an operator can cancel" | `cmapi/src/cmapi/core/lifecycle.py:125`, `cmapi/src/cmapi/routers/requests.py:254` |
 | A write sets or removes an operator-only label or annotation (`cmapi.net/protected`, `do-not-delete`) and the caller does not hold `namespaces:protect` in the environment | "Needs namespaces:protect in <environment>. Keys: <keys>." (the cluster's environment, #532) | `cmapi/src/cmapi/core/metadata.py:1434` |
 
-The ledger also refuses a relay client without `approvals:relay` with this code ("Relay client lacks approvals:relay", `cmapi/src/cmapi/core/approvals.py:443`), but no route can reach it: the approve route in `routers/requests.py` passes no relay to `ApprovalLedger.approve` (see "What is not built").
+The ledger also refuses a relay client without `approvals:relay` with this code ("Relay client lacks approvals:relay", `cmapi/src/cmapi/core/approvals.py:448`), but no route can reach it: the approve route in `routers/requests.py` passes no relay to `ApprovalLedger.approve` (see "What is not built").
 
 A sample 403, taken from a run of the service suite's app on 2026-11-13. A caller with the role `cmapi-viewer` sent `POST /api/v1/admin/auto-approval:pause`:
 
@@ -412,7 +412,7 @@
 |---|---|
 | Routes for quotas, service accounts, grants, configuration, cluster onboarding, reload, events and audit export | Not built. Their permissions exist in `authz.py`, and no route uses them |
 | `adoption:write`: the scan of a cluster and the unmanaged-namespaces report (#252's admin operations) | Not built. The adoption of one namespace is self-service: its three routes need `namespaces:write` in the cluster's environment, and the approval rules gate it (#739, the owner's decision of 2026-11-26 on #26). The routes declare and enforce the same permission (`cmapi/src/cmapi/plugins/adoption/router.py`, `ADOPT_PERMISSION`) |
-| The approval relay for email, ServiceNow and chat (`approvals:relay`) | The check exists in `approvals.py:440-443`. No route accepts a relayed approval, so a channel integration cannot take part in a decision yet: its own token gets 403 `person-required` (#811) |
+| The approval relay for email, ServiceNow and chat (`approvals:relay`) | The check exists in `approvals.py:445-448`. No route accepts a relayed approval, so a channel integration cannot take part in a decision yet: its own token gets 403 `person-required` (#811) |
 | A scope by team or by namespace name | Not designed. A role with `namespaces:create` can ask for each name that is not reserved (`authz.py:8-10`) |
 
 ## Proof
--- a/docs/18-configuration.md
+++ b/docs/18-configuration.md
@@ -1160,7 +1160,7 @@
 | `offPeak.hour` | `2` | 0 to 23. The local hour at which each cluster is swept, once a day (docs/03: "Off-peak in each cluster's region") |
 | `offPeak.timezone` | `UTC` | The IANA time zone of a cluster whose region `offPeak.regions` does not name. A name the image's time zone database does not hold stops the start |
 | `offPeak.regions` | none | A cluster's clusters.yaml label `region` to its IANA time zone |
-| `rightsizing.environments` | `[rnd, qa]`, those served | Where namespaces that opted in with `cmapi.net/rightsizing: auto` enter the weekly loop. `dev` may be named; `uat` and `prod` are refused (docs/03) |
+| `rightsizing.environments` | `[rnd, qa]`, those served | Where namespaces that opted in with `cmapi.net/rightsizing: auto` enter the weekly loop. Only `rnd` and `qa` are accepted (docs/03) |
 | `rightsizing.autoApplyDecreases` | `false` | The owner's product decision (#29). While false, the weekly loop opens no request and sends each open recommendation to its team DL. When true, it opens the opted-in decreases of `rightsizing.environments` as cmapi's own change requests (`cmapi-rightsizing`), which the approval rules decide |
 
 docs/reviews/2026-12-02-cap/README.md records why each default is what it is.
--- a/docs/citations.lock.json
+++ b/docs/citations.lock.json
@@ -1,5 +1,5 @@
 {
- "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|329-349": [
+ "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|334-354": [
   "def decider_refusal(person: Identity, verb: str, permitted: bool | None, automated: bool | None = None) -> Problem | None:",
   "    \"\"\"The first checks of a decision, approve or reject, which read the person and not the request: the problem that every",
   "    request answers them with, or None. ApprovalLedger._eligible starts with them; GET /api/v1/requests?approver=me asks them",
@@ -22,7 +22,7 @@
   "                                 f\"no preferred_username claim), and cannot {verb} it\", code=\"person-required\")",
   "    return None"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|384-390": [
+ "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|389-395": [
   "        owners = [] if requirement.self_approval else \\",
   "            [record[k] for k in (\"clientOwners\", \"starterClientOwners\") if record.get(k)]",
   "        return cls(requirement, requester_sub=requester_sub,",
@@ -31,16 +31,16 @@
   "                   client_owner_groups=frozenset(group for o in owners for group in o.get(\"groups\", ())),",
   "                   named_requester=named_requester)"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|440-443": [
+ "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|445-448": [
   "        if relay is not None:",
   "            ok = relay_permitted if relay_permitted is not None else \"approvals:relay\" in builtin_permissions(relay)",
   "            if not ok:",
   "                raise Problem.forbidden(\"Relay client lacks approvals:relay\")"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|443-443": [
+ "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|448-448": [
   "                raise Problem.forbidden(\"Relay client lacks approvals:relay\")"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|463-474": [
+ "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|468-479": [
   "    def can_approve(self, person: Identity, *, permitted: bool | None = None, automated: bool | None = None) -> bool:",
   "        \"\"\"Whether approve() would take this person's approval now: approve()'s checks (_eligible), with nothing written.",
   "",
@@ -54,7 +54,7 @@
   "            return False",
   "        return True"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|476-502": [
+ "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|481-507": [
   "    def _eligible(self, person: Identity, verb: str, permitted: bool | None, entry: dict[str, Any],",
   "                  automated: bool | None = None) -> int:",
   "        \"\"\"The checks of a decision, approve or reject, in docs/14's order; returns the seat the person would fill.",
@@ -83,12 +83,12 @@
   "        # The person is tried last and the matching grew, so the augmenting path that grew it starts at them: they hold a seat.",
   "        return next(si for si, pi in after.items() if pi == len(self.entries))"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|488-490": [
+ "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|493-495": [
   "        if person.sub in self.client_owner_subs or self.client_owner_groups & person.groups \\",
   "                or person.sub == self.operation_starter_sub:",
   "            raise Problem.conflict(\"self-approval\", f\"The submitter, the operation starter or a client owner cannot {verb}\")"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|491-493": [
+ "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|496-498": [
   "        if person.sub == self.requester_sub and not self.requirement.self_approval:",
   "            raise Problem.conflict(\"self-approval\", f\"Requesters cannot {verb} their own request here\"",
   "                                   + (\"\" if verb == \"approve\" else \"; :cancel withdraws it\"))"
````
