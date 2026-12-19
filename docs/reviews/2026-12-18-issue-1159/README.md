# #1159, #1167 and #1171: one namespace that cmapi cannot read no longer breaks the quota list

Parents: #1126 (PR #1158). All three sev Medium. Written by Opus 5.5 (decision 57); Codex reviews.

## What was wrong

- **#1159.** One ResourceQuota quantity that cmapi cannot read (`cpu: 12x`, or `1e2147483647`, which the API server keeps
  and cmapi's `qty` refuses at 1e1000000 or more) made `quota_rows` raise `ValueError`. `GET /api/v1/quotas` and its export
  answered 500 for every caller. #1115 parses each quantity once when the watch cache admits it and keeps `None` for a
  quantity it cannot read; `quota_rows` turned that `None` into the `ValueError`.
- **#1167.** One namespace labelled with a tier that tiers.yaml no longer has made `is_outdated` raise `TierError`, so the
  list answered 422 `tier-unknown` for every caller. `/quotas:suggest` resolved each tier only to give the same 422 (#1158,
  F4, kept on purpose to match the list).
- **A use out of range**, in the same lines as #1159. Both quantities parse, and used over hard is past what a number holds.
  Past Decimal's range (`1e999999` over `1n`, on `pods`), `_list_usage` kept `None` and the list answered 500, as for #1159.
  Past a float (`1e400` over `1`), `used` was `inf`, and Pydantic writes it as `"used": null`, which `QuotaRow` does not
  allow: the list answered 200 with a row against its own schema. Measured on main with
  `test_a_use_out_of_range_is_named_and_left_out`. Both are now a key that cmapi cannot read, as for #1159.
- **#1171**, found while writing the test of a use past Decimal's range. A hard or used quantity of requests.cpu, cpu,
  requests.memory or memory from 1e999991 up to 1e1000000 passes `qty`, and then the ledger's `scaleb(NANO)` overflows
  Decimal's exponent (999999) with `decimal.Overflow`. That happens inside the watch cache's admission, so the whole
  ResourceQuota list of the cluster failed. Measured in process with the suite's FakeKube.

## What changed

| Where | Change |
|---|---|
| `core/capacity_ledger.py`, `_list_usage` | A key of requests.cpu, requests.memory and pods whose quantity does not parse, or whose used over hard is past a float or past Decimal's range, is left out of `used` and named. The watch cache's object gets `_listUnread` beside `_listUsage`. Still parsed once, at admission |
| `core/capacity_ledger.py`, `_quantity` | A quantity whose nano-units overflow Decimal is one that cmapi cannot read (None), as `12x` already was (#1171). `nano_units` and `_bound` read through it |
| `plugins/quotas/__init__.py`, `quota_rows` | The row of such a quota gets `problems: [{code: quantity-unreadable, detail}]`. A tier that the catalog does not have here gets the `TierError`'s code and detail (`tier-unknown`, `tier-not-offered` or `environment-not-served`) and `tierOutdated: false` |
| `plugins/quotas/__init__.py`, `suggest_rows` | No tier check: a suggestion shows no tier, and answers 200 as the list now does |
| `core/models.py`, `QuotaRow` | `problems`, a list of `QuotaRowProblem` (`code`, `detail`), left out of the answer when empty |

## The choices and their sources

- **Mark the row, keep the others (the issue's proof, and cmapi's own rule).** docs/02, "Quotas and LimitRanges, free-form":
  "a key that cmapi does not interpret is shown raw, left out of the maths, and reported (`uninterpreted-key`)". So the row
  keeps the quantities as the cluster has them, `used` is the largest ratio of the keys cmapi can read, and the key it cannot
  read is named. docs/02, "Accuracy controls", does the same for capacity: "a quota cmapi cannot parse counts at the
  namespace's live requests, with a warning".
- **A retired tier is not outdated.** The same plugin's `GET .../quota` already reads it so (`_tier_facts`): "A label that
  the catalog does not know here is neither: the read shows what Git holds, and the next change of the namespace is refused
  with tier-unknown or tier-not-offered". The list now agrees with it, and names that refusal in `problems`.
- **The suggestion stays consistent with the list.** F4 of #1158 kept the suggestion's 422 only because the list answered
  422 ("as it makes the quota list"); no design text asks for a refusal on a read. With the list at 200 the suggestion is
  200, and the tier check, which cost about 2.5 ms of CPU a suggestion in #1158's measure, is gone.
- **`problems` is left out when empty.** The Kubernetes API conventions
  (<https://github.com/kubernetes/community/blob/master/contributors/devel/sig-architecture/api-conventions.md>, fetched
  2026-12-18): "Optional fields are marked with the `omitempty` json struct tag", and conditions are declared
  `json:"conditions,omitempty"`; "Readers should not assume that the field is present". So a row that cmapi reads in full
  is byte for byte what it was, and the field is optional in `openapi.json`. Pydantic 2.14's `Field(exclude_if=...)` does
  it in one line.
- **What a quantity is.** Kubernetes, "Quantity" (<https://kubernetes.io/docs/reference/kubernetes-api/common-definitions/quantity/>,
  fetched 2026-12-18): `<quantity> ::= <signedNumber><suffix>`, and "Parsing saturates the exponent to [-2147483647,
  2147483647] … so "0.01e2147483649" keeps its value but "1e4294967297" parses as 1e2147483647". So a valid quantity can
  still be one that cmapi does not read, and the list must survive it.

## Not changed

- The CSV export has no `problems` column: adding one changes every export's header. The bad row is exported with what
  cmapi read. A column is the coordinator's call.
- The capacity ledger's bounds and totals are unchanged for every quantity it read before. A key it cannot read bounds
  nothing, as before #1171 for a quantity that does not parse.
- `test_a_suggestion_refuses_a_tier_the_catalog_no_longer_has_as_the_quota_list_does`, named in #1158's record, is now
  `test_a_suggestion_answers_a_tier_the_catalog_no_longer_has_as_the_quota_list_does`.

## Tests

`cmapi/tests/service/test_quota_list_bad_row_1159_1167.py`: a quantity that does not parse and one that cmapi refuses, a used
quantity, a ratio past a float and past Decimal, the export, the sorts and states, a retired tier on the list, the export and
the suggestion, both problems on one row, and (#1171) a hard or used quantity too large for nano-units, with the ledger's figures of
the other namespaces unchanged. Each asserts that the other rows are what they were before the bad namespace
arrived. `test_api_capacity_1126.py`: F4's test now asserts that the list and the suggestion both answer 200, the suggestion
still Lister.suggest over the quota rows.

## Review (reviewer 2, Opus 5.5, on `fe536aa1`)

Reviewer 1 (Codex gpt-6.3-astra) reported F1 to F7. Reviewer 2 checked each with a service test on PostgreSQL 16 and
applied the accepted ones as one set. Each new test fails on `fe536aa1` and passes after.

| Finding | Ruling | Change |
|---|---|---|
| F1: a pods ratio that main read (`1e999999` over `1e999999`, `used` 1.0) became unreadable | Accepted | `_quantity(..., nano=False)` for pods, which are never taken to nano-units |
| F2: a used quantity that does not parse was not named when its key has no positive hard | Accepted | `_list_usage` names a key whose hard or used is unreadable before it skips a zero limit |
| F3: a second managed quota of the namespace hid the one that cmapi cannot read | Accepted, plainer fix | The row still shows the quota it showed on main; `problems` names every unreadable managed quota of the namespace, by name |
| F4: extreme quantities break `GET /api/v1/capacity` totals | Out of scope | Identical on main; a separate issue (capacity endpoint, needs a contract decision) |
| F5: a null `hard` or `used`, or a raw value that is not a string, failed the page | Accepted | Null maps read as empty; `_pair` shows a raw value as text, as `GET .../quota` does |
| F6: the contract promised the next change's refusal | Accepted, no test | `QuotaRowProblem.code` and `QuotaRow.used` describe what the row observes |
| F7: no test caught the removal of the omission guard | Accepted, plainer test | One test asserts that a fully read row has no `problems` key; it fails when `exclude_if` is removed |
