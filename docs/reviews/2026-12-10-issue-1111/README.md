# #1111: the auto-approval fallback counter counts each recorded request once

Parent: #92 (criterion 2). sev:medium. Also closes #266, the same defect filed from the review of PR #254. Written by Opus 5.5
(the implementer): every commit of the pull request. A small fix with no security effect, so reviewer 1 only.

## What was wrong

`Pipeline._decide` counted `cmapi_auto_approval_fallbacks_total{guard}` each time the approval rules ran
(`cmapi/src/cmapi/core/pipeline.py:781-782` on `main`, `2cfbff58`). The rules run at each plan: a namespace, a delete, an
adoption, an access write, a rebuild, and the revert job's own decision (`jobs/open_pr.py`). Submit runs them again under the
day's lock when the request names a team or its capacity answer moved (`decide_again`, `pipeline.py:1060-1075`). A create
always names its team (`metadata-keys.yaml`, `requiredLabels`), so:

| Request | Counted on `main` | Recorded |
|---|---|---|
| A create that falls back, `paused` | 2 | 1 fallback |
| A dry run of it | 1 | nothing |
| A create planned while paused and submitted after a `:resume`: a policy approves it at submit | 1 fallback, 1 approval | 1 approval |

Measured by this change's tests on `main`: 2, 1 and 1 fallbacks, where the database holds 1, 0 and 0.

## One definition

docs/17 defines `auto-approval-rate` as "Requests that a policy approved, divided by requests that matched a policy (approved,
or stopped by a guard)". `GET /admin/kpi` counts it from the decision stored at submit (`core/kpi.py`, `database_kpis`):

- the numerator, `requirement->>'auto' LIKE 'auto:%'` (`AUTO`);
- the denominator, those or `requirement->>'autoFallback' IS NOT NULL`.

`ApprovalRules.decide` never returns both a policy and a fallback (`core/approvals.py`, `_requirement`), so the two parts
do not overlap. `cmapi_auto_approvals_total` was already counted in `Pipeline.submit`, after `repo.insert`, from the stored
requirement: once for each request, never for a dry run, and never twice. Only the fallback counter was counted elsewhere.

## The choice

Count the fallback where the approval is counted: in `Pipeline.submit`, after `repo.insert` records the request, from the
`requirement` it stores. `_decide` counts nothing. So the counters and the database count the same requests, and
`increase(approvals) / (increase(approvals) + increase(fallbacks))` is the KPI's formula.

Rejected:

- Counting at plan only when it is not a dry run. A plan does not know whether a submit follows: a submit can still be
  refused (a capacity that no longer fits, a lost idempotency race) or decided again.
- Skipping the plan's count only when `decide_again` holds. It keeps the count away from the record, and the revert job and
  an access write decide outside `_plan_namespace` too.

What this does not change: like `cmapi_change_requests_total` and `cmapi_auto_approvals_total`, the counter is increased
inside the submit's transaction. A transaction that rolls back after the insert (a failed commit, or a lost lease in the
revert job) has counted a request that is not recorded. All three counters share that; it is #1113, filed from this change.

## Proof

| What | Command | Before (`main`, `2cfbff58`) | After |
|---|---|---|---|
| A create that falls back counts 1; a dry run 0; a request decided again at submit counts the decision it records, 1 approval and no fallback. Each time the counters equal the database's two parts | `PYTHONPATH=src:tests/service python -m pytest tests/service/test_fallback_counted_once_1111.py -q -W ignore`, PostgreSQL 16.15, macOS | 3 failed: 2, 1 and 1 fallbacks | 3 passed |

Not tested: a cluster (no Prometheus scrape of the counters, no dashboard).
