# #1189, #1196 and #1174: an unread quota quantity, and one limit for every reader

Parents: #1175 (PR #1177) and #1159 (PR #1172). PR #1199. This record is the review of that pull request and the decision
that it took on #1174.

| Commit | Written by | Reviewed by |
|---|---|---|
| `171a95e7` the fix of #1189 | Codex gpt-6.3-astra (high) | Opus 5.5, which corrected it in `e2343f07` |
| `e2343f07` the correction of #1189 | Opus 5.5 | Reviewer 1: Codex gpt-6.3-astra. Reviewer 2: Fable 5.2 |
| `557de9f1` the fix of #1196 | Opus 5.5 | Fable 5.2 (reviewer 2). Codex has not read it |
| `2110fbc0` the limit, the rulings, the tests of #1196 | Fable 5.2 (reviewer 2) | Not reviewed yet: it needs another model family (Codex gpt-6.3-astra) |
| `0097df09` the portal check Q-A1 | Fable 5.2 | Not reviewed yet |
| The commit of this record: the contract, the API types, docs/02, docs/03, docs/17, the citations | Fable 5.2 | Not reviewed yet |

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
| `core/pipeline.py`, `restore_facts` | A revert to a quota with a hard value that cmapi cannot read is not sized: capacity answers unknown, as #1174's comment asked |
| `plugins/quotas/__init__.py`, `core/models.py` | The quota list's sentence: "a quantity does not parse, or is above 2^63-1" |
| `plugins/reports/router.py` | The descriptions of the quota-efficiency report name an unread CPU or memory quota (F4) |

## Rulings on reviewer 1's findings

| Finding | Ruling | Reason |
|---|---|---|
| F1 (High): an oversized pods value can still stop the sweep | Accepted. Fixed by the limit, not by a second reader | Reproduced: `decimal.Overflow` in the tier match. One reader with one limit leaves no key outside it |
| F2 (Medium): the quiet period compares oversized values by number | Accepted. The same limit | `_comparable` reads through `read_quantity`, so `1e301` and `10e300` are two texts |
| F3 (Medium): with no usage data the unread quantity is not named | Accepted | The verdict gives both reasons, in one line of `judge` |
| F4 (Medium): the efficiency report's text is wrong | Accepted for the texts. The new `quotaUnread` field of the report is declined | The row of `GET /api/v1/quotas` already names the quantity; a second field for it is not needed |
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
  cannot write out. Now that node's CPU does not count.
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
| The two cases of `test_stale_reason_1196.py` that failed in CI | `StopIteration` in the helper; after its first fix, 412 | The file's 12 database cases passed |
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

## Not done, and not tested

- No cluster was used. What an API server stores for a quantity was measured with apimachinery v0.34.0 on this Mac, and
  read in the validation code; it was not tried on kind or CRC.
- The full service suite was not run here: CI is that gate. The mutants cover the lines this review changed, and not the
  database line of `restore_facts`, which has a test that fails before it.
- `2110fbc0` has had no review by another model family.
- A catalog with no `custom.max` for a sizable key, and a request that asks for a quantity above 2⁶³−1 there.
- Found and not fixed here, for an issue of its own: a quota in Git that cmapi cannot read fails the plan of every change of
  its namespace. Measured on the merged head with the suite's app: with `requests.cpu`, `pods` or `requests.storage` of
  `12x` or `1e1000000`, `PATCH` of a label with `?dryRun=true` answers 500 (`ValueError` from `qty`, `core/pipeline.py:631`,
  `_plan_namespace`); with `requests.cpu` of `1e400` or more, 500 (`OverflowError`, `capacity/usage.py:443`, `_whole`). A
  `spec.hard` that is not a mapping raises `AttributeError` in `stale_reason`. These lines are the same on main.
- #1197: an unread `cpu` or `memory` alias beside a readable `requests.cpu` or `requests.memory` is not seen by the
  analysis.
