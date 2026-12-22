# #1189, #1196 and #1174: an unread quota quantity, and one limit for every reader

Parents: #1175 (PR #1177) and #1159 (PR #1172). PR #1199. This record is the review of that pull request and the decision
that it took on #1174.

| Commit | Written by | Reviewed by |
|---|---|---|
| `171a95e7` the fix of #1189 | Codex gpt-6.3-astra (high) | Opus 5.5, which corrected it in `e2343f07` |
| `e2343f07` the correction of #1189 | Opus 5.5 | Reviewer 1: Codex gpt-6.3-astra. Reviewer 2: Fable 5.2 |
| `557de9f1` the fix of #1196 | Opus 5.5 | Fable 5.2 (reviewer 2). Codex has not read it |
| `2110fbc0` the limit, the rulings, the tests of #1196 | Fable 5.2 (reviewer 2) | Codex gpt-6.3-astra (high), its second review: changes asked for, R1 to R3 below |
| `0097df09` the portal check Q-A1 | Fable 5.2 | Codex gpt-6.3-astra, the same review: confirmed |
| `cd5e3bc7` this record, the contract, the API types, docs/02, docs/03, docs/17, the citations | Fable 5.2 | Codex gpt-6.3-astra, the same review |
| `de3a228e` after the second review: the refusal of a revert (R1, R2), the report's description (R3) | Fable 5.2 | Codex gpt-6.3-astra (high), its third review: changes asked for, F1 and F2 of "The third review" |
| `e462a2ae` after the third review: the warning on a refused revert of a delete (F2), this record | Fable 5.2, with Codex's code and test for F2 | Codex gpt-6.3-astra (high), its fourth review: approved, with two Low findings on wording |
| The commit after the fourth review: Codex's wording and its two tests | Fable 5.2, with Codex's text and tests | Not reviewed yet |

## The question

Reviewer 1's F1 (a pods value can still stop the sweep) and F2 (the quiet period compares oversized values by number), and
#1174 (a quota of `1e5000` fails every plan of its cluster) have one cause. Each reader had its own idea of a quantity that
is too large:

| Reader | Its limit before | What happened past it |
|---|---|---|
| The ledger's nano-units (`read_quantity`, #1171) | Decimal's exponent, at 1e999991 | Unread, as designed |
| The ledger's totals (`amount`) | 4,300 digits, Python's limit for writing an integer | `ValueError`: every plan of the cluster, `POST /capacity:check` and `GET /api/v1/capacity` failed (#1174) |
| A commitment as a float | 1.8e308 | At `1e400` every check of the cluster answered `exceeded` (measured); #1174 reports an infinite ratio |
| Live requests standing in for an unread hard (`LARGEST_LIVE`, PR #1177) | 2⁶³−1 | Not counted, as designed |
| The usage sweep (`LARGEST`, `e2343f07`) | 1e300, for CPU and memory | Unread, as designed |
| The sweep's pods, the quiet period, the stale check (`nano=False`) | None below 1e1000000 | `decimal.Overflow` in the tier match of a recommendation (F1); a text compared as a number (F2) |

Measured on `557de9f1`, in process: `TierCatalog.match` with pods of thirty nines and `e999970` raises `decimal.Overflow`; a
ledger with `cpu: 1e5000` raises `ValueError` when its total is written; `1e400` gives a commitment of 411 digits; and
`quota_facts` of a quota with `1e200000` takes 3.5 s, and the watch cache calls it under its lock when it admits the object
(the ledger's `admit`).

Reviewer 1 proposed a second, bounded reader beside `read_quantity`. The other choice was one limit inside `read_quantity`,
for every caller.

## The decision: one limit, 2⁶³−1, in `read_quantity`

A quantity above 2⁶³−1 is one that cmapi cannot read, for every reader and every key. Each reader then handles it as it
already handles `12x`, so no reader needs a rule of its own, and no new state or field is added to the contract.

The sources, each read on 2026-12-19:

- **Kubernetes names 2⁶³−1 as the largest quantity, and its parser caps only some values there.** apimachinery v0.34.0,
  `pkg/api/resource/quantity.go:61-63`
  (<https://raw.githubusercontent.com/kubernetes/apimachinery/v0.34.0/pkg/api/resource/quantity.go>): "No matter which of
  the three exponent forms is used, no quantity may represent a number greater than 2^63-1 in magnitude, nor may it have
  more than 3 decimal places. Numbers larger or more precise will be capped or rounded up." The code at lines 376-379 caps
  one form only: "The max is just a simple cap." `if format == BinarySI && amount.Cmp(maxAllowed.Dec) > 0 {
  amount.Set(maxAllowed.Dec) }`, with `maxAllowed = infDecAmount{inf.NewDec((1<<63)-1, 0)} // == max int64` (`math.go:44`).
- **The current documentation says so in words.** Kubernetes, "Quantity"
  (<https://kubernetes.io/docs/reference/kubernetes-api/common-definitions/quantity/>), and the same comment on
  apimachinery's master: "A decimal quantity is not capped at 2^63-1 in magnitude, and no quantity is limited to three
  decimal places: "18446744073709551616" keeps its value" and "Parsing does cap a binarySI quantity, silently, at 2^63-1:
  "8Ei" parses as 2^63-1." It adds: "The int64 accessors round and may overflow on top of that: see Value, MilliValue and
  ScaledValue."
- **The API server's validation of a quota does not refuse a large value.** kubernetes v1.34.0,
  `pkg/apis/core/validation/validation.go:7808-7817`, `ValidateResourceQuantityValue`: the value must not be negative, and
  for a counted resource such as pods `value.MilliValue()%int64(1000) != int64(0)` refuses a fraction. Nothing compares it
  with a maximum.
- **What is stored, measured.** A small Go program with apimachinery v0.34.0 parsed each text and wrote it back, as the API
  server does when it stores an object: `8Ei`, `16Ei`, `8192Pi` and `9223372036854775807Ki` come back as
  `9223372036854775807`; `9223372036854775808` and `18446744073709551616` are kept; `1e19` comes back as `10e18`, `1e400` as
  `10e399` and `1e5000` as `100e4998`. All pass the two checks above, for pods too. This ran the library on this Mac, not a
  cluster's API server.

So a hard or used value above 2⁶³−1 can arrive from a cluster, in decimal form only. No cluster has 2⁶³ cores, bytes or
pods, so such a value says nothing about what a namespace holds, and Kubernetes' own `int64` readers do not hold it.

**Why `LARGEST_LIVE` existed.** PR #1177 (review, F3) added it for one case: live requests above 2⁶³−1 standing in for a
hard value that cmapi cannot read. It left a readable hard of that size to #1174, which said the fix "needs a decision: a
capacity state for an unreadable amount, and a cheap bound at admission". Since #1175 that state exists: an unread hard
counts at the namespace's live requests, and while there is none the cluster's capacity is `loading` and a check answers
unknown. The limit only has to send the large value down that path. The bound at admission is the comparison itself:
`qty` does not write out a value's digits, so reading `1e999999` took 0.02 ms, and admitting a quota with three such
values 0.12 ms (measured in process, after the change).

**A request that asks for such a quota** is refused by the tier catalog where the catalog names a maximum for the key: 422
`custom-out-of-bounds`, measured with `examples/config/tiers.yaml` in dev for `requests.cpu` and `pods` from
`9223372036854775808` to `1e999999`. A maximum is required for an overridable key only (`core/tiers.py`, "each overridable
key needs a maximum"), so a catalog can leave `requests.cpu` without one. That case was not tried.

## What changed

| Where | Change |
|---|---|
| `core/capacity_ledger.py`, `read_quantity` | `LARGEST = Decimal(2**63 - 1)`. A value above it is None, as one that does not parse. The `nano` argument and `LARGEST_LIVE` are gone |
| `core/capacity_ledger.py`, `_list_usage` | The cases of a ratio past a float or past Decimal are gone: a quantity that is read is at most 2⁶³−1, and one that is not 0 is at least a nano-unit |
| `capacity/sweep.py` | `LARGEST = 1e300` is gone. `_namespace_quota` is a plain loop, and its sentence names the quotas that hold the unread value and no other (F5) |
| `capacity/advice.py`, `capacity/rightsizing.py` | Both read through `read_quantity`, so the quiet period and the stale check use the same limit (F2) |
| `capacity/advice.py`, `quota_changed` | A stored plan whose YAML the reader refuses today counts as a change (O2) |
| `capacity/verdicts.py`, `judge` | With no usage data, a resource whose quota is unread gets both reasons and `quotaUnread` (F3) |
| `core/pipeline.py`, `restore_facts` | A revert does not restore a quota with a hard value that cmapi cannot read: 422 `validation-failed` names the key and the quota (`refuse_unread_quota`). Until the second review it answered unknown; see "The second review" |
| `plugins/quotas/__init__.py`, `core/models.py` | The quota list's sentence: "a quantity does not parse, or is above 2^63-1" |
| `plugins/reports/router.py` | The descriptions of the quota-efficiency report name an unread CPU or memory quota (F4) |

## Rulings on reviewer 1's findings

| Finding | Ruling | Reason |
|---|---|---|
| F1 (High): an oversized pods value can still stop the sweep | Accepted. Fixed by the limit, not by a second reader | Reproduced: `decimal.Overflow` in the tier match. One reader with one limit leaves no key outside it |
| F2 (Medium): the quiet period compares oversized values by number | Accepted. The same limit | `_comparable` reads through `read_quantity`, so `1e301` and `10e300` are two texts |
| F3 (Medium): with no usage data the unread quantity is not named | Accepted | The verdict gives both reasons, in one line of `judge` |
| F4 (Medium): the efficiency report's text is wrong | Accepted for the texts. The new `quotaUnread` field of the report is declined | The usage verdict of the resource names the quantity and the quota (F3), so a second field for it is not needed. Corrected after R3: the first reason given here, that the row of `GET /api/v1/quotas` names it, holds only for a quota that cmapi manages |
| F5 (Low): the sentence names quotas that are not at fault | Accepted | The lines were being rewritten for the limit |
| Test gaps | Five added: the sweep's own evidence drives the report, a live analysis keeps the stored recommendation, the pods limit, oversized plan values, missing usage with an unread quota. Declined: the database test of a bad middle cluster | A cluster with an unread quota is now swept like any other, so it loses no result; the stored verdicts are read back through the API after the sweep job (`test_the_usage_sweep_job_judges_the_other_namespaces`, `test_the_stored_and_the_live_analysis_name_the_unread_quantity`) |
| O1: an unread `cpu` or `memory` alias is not seen by the analysis | Left to #1197 | It predates this pull request. The pull request's text now says that its claim covers `requests.cpu` and `requests.memory` |
| O2: a stored YAML file that the reader refuses today stops the recommendations | Accepted | It can happen: #1048 (2026-12-08) made the reader stricter, inside the 30-day quiet period. `quota_changed` counts it as a change |
| The note on `1e300` as a float | No longer applies | The limit is an exact Decimal |

## Review of `557de9f1` (#1196)

The service change is sound. `stale_reason` finds the quota by kind, as the plan does; a quantity that cmapi cannot read
makes the recommendation stale; `:apply` answers 409 `recommendation-stale`; the weekly loop supersedes it and goes on.

Its two database tests failed in CI on `557de9f1`, for two faults of the test helper and none of the service:

- It looked for a file named `resourcequota.yaml`. The rendered file is `resourcequota-<name>.yaml`, so `next()` raised
  `StopIteration` (`test_stale_reason_1196.py:29` in the CI log). The helper now finds the quota by kind.
- It patched `read_folder`. `GET` of the namespace reads through `_read_folder`, so the ETag that the test sent did not match
  and `:apply` answered 412. The helper now patches `_read_folder`.

## What both authors and reviewer 1 missed

- The portal check Q-A1 failed in CI on `557de9f1`. It set the test API's round state before `fresh()`, which resets it, so
  the API served a readable quota. It is a fault of the check: the portal shows the sentence.
- Both faults of the #1196 test helper above.
- The one cause behind F1, F2 and #1174, and that #1174 could be closed here.
- A node's allocatable goes through the same reader: `1e5000` cores were taken as the node's size, a number that Python
  cannot write out. Now that node does not count, its readable memory included: a node counts when both are reported
  (`counts`, `core/clients/nodes.py`).
- `restore_facts` summed a quota's totals and did not look at `uncounted`.
- The quota list's sentence, "or used over hard is out of range", described a case that can no longer occur.

## Consequences to know

- `8Ei` written in Git is 2⁶³, one above the limit, so cmapi does not read it there: a recommendation for that namespace
  is stale, and the quiet period compares the value as text. Kubernetes stores it as `9223372036854775807`, which cmapi
  reads from the cluster as before. `7Ei` and below are read everywhere as before.
- A readable hard beside a use above the limit is committed as before, and its use is not known.

## Tests

All runs are on this Mac: in process with the suite's FakeKube, and PostgreSQL 16 (`cmapi-test-pg`, reviewer 2's own
database) where a test needs one. No cluster was used.

| What | Before, on the source of `557de9f1` | After, on the merged head |
|---|---|---|
| `test_one_limit_1174.py` (new), `test_quota_now_1189.py` and `test_stale_reason_1196.py`, the cases that need no database | 72 failed, 43 passed | 118 passed (three control cases were added since) |
| `test_one_limit_1174.py` and the three older files whose tests changed (`test_review_1177.py`, `test_quota_list_bad_row_1159_1167.py`, `test_unread_quota_headroom_1175.py`), with the database | 64 failed, 76 passed. 58 of the failures are in the new file, among them `POST /capacity:check` and `GET /api/v1/capacity` through the API with `1e400` and `1e5000`, and the revert | Passed, in the 48 files below |
| The two cases of `test_stale_reason_1196.py` that failed in CI | `StopIteration` in the helper; after its first fix, 412 | All 12 cases passed, including the two database cases |
| The portal's `portal-quotas.test.mjs` in Chromium 156, on the test API of the suite | Q-A1 failed in CI | 48 checks passed, Q-A1 among them |
| 48 service files with the database: these, #1193's `test_capacity_check_ledger_1180.py`, and the files of the ledger, the reservations, the placements, the plans, the revert, the quota list, the reports, the usage analysis and the contract | | 1,160 passed in 24 min 36 s, at a load of 11.8 with another suite running beside it |
| Four files of `tests/core`: the tiers, the verdicts, the local ledger, a quota below the requests | | 160 passed |
| 12 mutants of this review's changes, against the three files with no database | | 12 killed |

**Readable quotas answer as before.** `equivalence.py` (kept in the pull request's notes) generates namespaces whose
quantities are valid and at most 2⁶³−1: six in ten or nine in ten are values that people write (`500m`, `16Gi`, `110`), and
the rest are any number with any suffix or exponent. It runs once on the source of `557de9f1` and once on the merged head,
and the two outputs are compared byte for byte.

- 20,000 namespaces, 32,099 quotas, 202,063 quantities: what `read_quantity` and `nano_units` return, `quota_facts` of each
  quota, the ledger's totals, `quota_now`, the verdicts, `quota_changed` twice and `stale_reason` twice. Identical. This
  run made no recommendation: its usage had no quota history.
- 10,000 namespaces, 16,007 quotas, 100,185 quantities, with the recommendation made as the sweep makes it (the catalog of
  `examples/config/tiers.yaml`, its tier match, bounds and refusal): all six verdicts, and 782 recommendations (732
  increases, 41 mixed, 9 decreases). Identical.

The contract is the one the code serves (`test_api_docs.py -k committed_contract`), `contract/lint.sh` reports nothing,
`api-examples-doc.py --check`, `api-types.mjs --check`, `tsc --noEmit` and `doc-citations.py --check` pass. The recorded
samples were not written again: a new recording differed in dates and ids only.

## The second review

Reviewer 1, Codex gpt-6.3-astra (high), read `2110fbc0..cd5e3bc7` and asked for changes. Its report is
`review-1189/codex-review-2.md` in the pull request's notes. It confirmed the limit, the audit of every caller of
`read_quantity`, the rulings on F1 to F5 and O2, the Q-A1 correction and the 12 mutants. It found three things.

| Finding | Ruling | Why |
|---|---|---|
| R1 (High): `restore_facts` answers unknown for a restored quota with an unread value, and `submit` replaces it with `fits`, fresh | Accepted. Fixed by the refusal of R2. Codex's `partial` flag on the hold is not taken | Reproduced through the worker on `cd5e3bc7`: the revert of a request whose stored folder holds `1e30` cores beside 64Gi opened a request with `capacity: fits`, `capacityFresh: true`. After the refusal no unread quantity reaches a hold, and `unknown` comes from the check alone. In `test_submit_keeps_unknown_when_the_cluster_cannot_be_counted`, another namespace's quota remains uncountable through both checks. Consequently `reserve_check` answers `unknown` again. An unchanged ledger alone does not guarantee the same answer because watch freshness can change independently. The test passes on both heads. Corrected twice: this row first said "the same increase, so the same answer" with no condition, and then that an unchanged ledger is enough. When the namespace's live quota drops between the two checks, the kept increase is too small and `submit` can answer `fits`; that is so on main too ("The third review", F1, #1216). A stale watch that a BOOKMARK refreshes turns `unknown` into `fits` with the same ledger (`test_bookmark_can_change_unknown_without_changing_ledger`) |
| R2 (High): a restored value that is too large or does not parse still raises | Accepted. Fixed as the coordinator ruled: the revert is refused, 422 `validation-failed`, with the key and the quota named. Codex's `MAX_EMAX`, `localcontext` and `float_info.max` code is not taken | Reproduced on `cd5e3bc7` in `restore_facts`: `1e400` and `1e5000` raise `OverflowError` (`capacity/usage.py:443`), `1e999999` and thirty nines with `e999970` raise `decimal.Overflow` (`core/tiers.py:809`, `:808`), `12x` raises `ValueError` (`core/tiers.py:65`). One check before any reader is plainer than a guard in each reader, and it is the direction of #1211 |
| R3 (Low): the efficiency description promises that the quota list names the quantity | Accepted as written | The list's `quantity-unreadable` problem is for a quota that cmapi manages (`quota_facts`); the sweep reads every unscoped quota of the namespace. The row's verdict reason is the headline's, and it is hidden in the shadow period |

**What the refusal covers.** `refuse_unread_quota` in `core/pipeline.py`, called first in `restore_facts`. It looks at the
quotas that `restore_facts` reads in the folder to restore: the namespace's own, and each that carries
`cmapi.net/managed`. Every key of `spec.hard`, as `stale_reason` does (#1196). A quota in the folder that is neither is
not looked at: nothing is sized from it. The block that answered unknown is removed, since no unread value reaches it.

**What happens to the revert.** `:revert` returns 200 when queued. The worker rejects an unread hard value in the saved folder with an internal 422 `validation-failed`. The error detail names the key and quota. The event retains the first 200 characters of the error while retrying and 300 on the final attempt. Long names can be truncated. For a refused delete revert, the complete warning comes first. If the refusal persists through five attempts, the job ends and the request remains `sync_failed`. Editing Git does not change the saved folder. Use `:retry` only to continue the original change. For a delete, this resumes pruning. If the namespace must be kept, seek operator review.

The saved folder is the request's stored plan (`row.plan["prev"]`, `jobs/open_pr.py`). This paragraph first said that
`:retry` is the way on; the third review corrected it (F2). A branch with such a quota is not rebuilt: `core/rebuild.py`
reports a 422 of the plan as `refused`. That path was read and not run.

**Found and not fixed here, for #1211.** Git's side of a revert is not covered: the folder that Git holds now, which the
restore is compared with. Measured on this head in `restore_facts`: with `requests.cpu` or `pods` of `12x` there,
`ValueError` (`core/tiers.py:65`); with `requests.cpu` of `1e400`, `OverflowError` (`capacity/usage.py:443`). With `1e30`
or 2⁶³ there the restore is sized as a lowering: `fits`, no hold. `open_revert` reads that folder with
`git.read_folder` and not with `Pipeline._read_folder`, so a refusal at the folder read has to cover both. A LimitRange
`default.cpu` of `12x`, `1e400` or `1e30`, restored or held, raised nothing with the suite's catalog.

| What | Before, on `cd5e3bc7` | After |
|---|---|---|
| The revert cases of `test_one_limit_1174.py` (17), with the database | 14 failed, 3 passed. The three are the controls: a readable quota, a quota that is not cmapi's, and unknown kept at submit | 17 passed |
| `test_efficiency_does_not_promise_a_live_quota_problem` (Codex's test of R3) | Failed on the description | Passed |
| 53 service files with the database: the 48 above, and the files of the revert (`test_revert_hardening.py`, `test_revert_initiator_807.py`, `test_revert_inverse_policy.py`, `test_revert_plan_815_816.py`) and the rebuild (`test_reconcile_rebuild_762.py`); then the four files of `tests/core` | | 1,243 passed in 26 min 10 s, at a load of 8.2 to 8.5 with no other suite running; 160 passed |
| Three mutants of `refuse_unread_quota`, each alone with the database: only the own quota looked at, every quota of the folder looked at, only the CPU and memory keys looked at | | 3 killed |

Codex's test file for R1 and R2 was not added as written. Its cases expect unknown for a large value, where the ruling is a
refusal, and they replace the capacity check with a mock; the cases here run the pipeline and the worker of the suite. The
contract and the API types were written again for R3, and the same checks as above pass.

## The third review

Reviewer 1, Codex gpt-6.3-astra (high), read `de3a228e` and asked for changes: `review-1189/codex-review-3.md` in the pull
request's notes. It reported no defect in R2, R3 or the plainness of the code. It ran no test. Two findings.

| Finding | Ruling | Why |
|---|---|---|
| F1 (High, inferred from the code): the claim above, "the same increase, so the same answer", is false when the namespace's live quota changes between `restore_facts` and `submit`. The hold keeps the increase sized over the old live quota, and `reserve_check` does not size it again from the target | Confirmed by a run. Not caused by this pull request, so not fixed here: it is #1216. The claim is corrected | Codex's test fails on `de3a228e`: the revert opens where 132 of 128 cores would be committed. The same fault is on main (`9eb67471`); see below |
| F2 (Medium): "`:retry` is the way on" can send an operator back into a delete, since `:retry` of a `sync_failed` delete queues the prune (`routers/requests.py`) | Accepted, with Codex's code, wording and test | `test_refused_delete_revert_warns_that_retry_resumes_delete` fails before on the missing warning and passes after |

**F1 on both heads.** The file is `test_f1_recheck_probe.py` in the notes; it is not in the suite, since it fails. Each case
changes the live quota inside `submit`'s `reserve_check`, as a watch event between the two checks would.

| Case | `de3a228e` | main, `9eb67471` |
|---|---|---|
| Codex's test as written: live 32 cores with memory of `1e30` and no `status.used`, another namespace at 100 cores; the watch then shows 8 cores, 16Gi | Fails: the revert is opened | Fails earlier, for another reason: main reads `1e30` and refuses with "memory would exceed the cluster" |
| The same with memory of `12x`, which main cannot read either | Fails: the revert is opened | Fails the same way: the revert is opened |
| Every quantity readable: live 32 cores, 16Gi, another namespace at 80 cores, the restore to 32 cores, 64Gi is 112 of 128 cores, `warn`; the watch then shows 8 cores | Fails: the first check answers `warn`, `submit` stores `fits` | Fails the same way |

So the unknown start is one way in, and not the only one. With readable quantities and that one change, `submit` can
lower `warn` to `fits`; it cannot hide an `exceeded`, because the first check counted the same total. With an unknown
first check nothing was counted, and `submit`'s `fits` can stand for a restore that does not fit. Only the restore path
sizes its increase over the live quota (`restore_facts`, for a revert and a rebuild; #718). A plan sizes it over Git's
quota (`_plan_namespace`), so a plan's hold does not go stale this way.

**F2.** `refuse_unread_quota`'s docstring is Codex's. `open_revert` puts "Revert refused. :retry resumes the delete. To
keep the namespace, seek operator review." before the detail when the reverted request is a delete, since the event
keeps the start of the error. docs/02, the pull request's text and "What happens to the revert" above carry Codex's
wording.

Runs after the third review, each alone on reviewer 2's database: `test_one_limit_1174.py`, 92 passed (load 8.0 to 8.6);
then the five revert files, `test_prune_uid_1051.py`, `test_catalog_drift_710.py`, `test_reconcile_rebuild_762.py`,
`test_doc_citations.py` and `test_quota_now_1189.py`, 162 passed in 7 min 33 s (load 8.5 to 10.7). No other suite ran
beside them. The 53 files of the second review were not run again.

## The fourth review

Reviewer 1, Codex gpt-6.3-astra (high), read `e462a2ae` and approved it: `review-1189/codex-review-4.md` in the pull
request's notes. It ran no test. Two Low findings on wording, both accepted with its text and its tests.

| Finding | Ruling | Why |
|---|---|---|
| The corrected R1 row still said that an unchanged ledger keeps `unknown` | Accepted | `unknown` also comes from a stale quota watch, and a BOOKMARK refreshes it with no quota changed. `test_bookmark_can_change_unknown_without_changing_ledger` shows `unknown` at `restore_facts` and `fits`, fresh, at `reserve_check` with equal totals. It documents what the code does today, and passes |
| "Its error event names the key and quota" ignores that the event keeps the start of the error only | Accepted | `test_delete_revert_warning_survives_long_quota_name` runs the five attempts with a quota name of 182 characters: four events hold the first 200 characters, the last holds 300, the warning is whole in each and the name is cut. This also runs what the third review only read: after five attempts the request is still `sync_failed` |

Run after the fourth review, alone on reviewer 2's database: `test_one_limit_1174.py`, 94 passed in 71 s, at a
load of 11.7. Two service-test runs of another session were going beside it; this run did not wait for them.

## Not done, and not tested

- No cluster was used. What an API server stores for a quantity was measured with apimachinery v0.34.0 on this Mac, and
  read in the validation code; it was not tried on kind or CRC.
- The full service suite was not run here: CI is that gate. The mutants cover the lines this review changed, and not the
  database line of `restore_facts`, which has a test that fails before it.
- The commit after the fourth review, which changes wording and adds two tests, has had no review by another model family.
- F1 of the third review, the increase that a revert's hold keeps: not fixed here, it is #1216.
- A catalog with no `custom.max` for a sizable key, and a request that asks for a quantity above 2⁶³−1 there.
- Found and not fixed here, filed as #1211: a quota in Git that cmapi cannot read fails the plan of every change of
  its namespace. Measured on the merged head with the suite's app: with `requests.cpu`, `pods` or `requests.storage` of
  `12x` or `1e1000000`, `PATCH` of a label with `?dryRun=true` answers 500 (`ValueError` from `qty`, `core/pipeline.py:631`,
  `_plan_namespace`); with `requests.cpu` of `1e400` or more, 500 (`OverflowError`, `capacity/usage.py:443`, `_whole`). A
  `spec.hard` that is not a mapping raises `AttributeError` in `stale_reason`. These lines are the same on main.
- #1197: an unread `cpu` or `memory` alias beside a readable `requests.cpu` or `requests.memory` is not seen by the
  analysis.
