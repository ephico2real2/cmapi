# #851: `approver=me` reads its candidates' ledgers at once

Part of #840 (the Approvals tab's list) and of story #18. Found by reviewer 1 (Codex) on PR #846 and measured by reviewer 2
(Fable); the cost predates #846. The implementer was Opus 5.5 at `high`, and wrote every commit of the pull request. This
record holds what was wrong, the decision, its sources, the measured cost before and after, and what was not tested. docs/01
is not changed.

## What was wrong

`GET /api/v1/requests?approver=me` asked `ApprovalLedger.can_approve` of each pending request, and built each ledger with
`RequestRepo.ledger(row)`, one request at a time, before it cut the page (`_can_still_approve`, `routers/requests.py` on main
`0ec99731`, lines 91-100). Each ledger cost two statements: one SELECT of the request's approvals (`RequestRepo.approvals`)
and the lazy load of its `plan`, which `RequestRepo.list` defers, to read the name that a rebuilt request's Git commit gives
(`plan.rebuilt.requester`, #762). The route reads up to 5000 rows (`RequestRepo.list`, `limit: int = 5000`), so an approver's
list cost two statements per pending request in its environments, and then three more per row of the page (the view read the
ledger again, and the row's events).

Reviewer 2 measured it on PR #846 with 300 pending rows and a page of 50 (`review-846/r2-runs/measure.txt`): 701 statements
for an approver in the group, 350 reads of `approvals` and 300 loads of `plan`, on main `be723fab` and on #846 alike.

## The design, which is decided

docs/01, "Approval of record": "GET /api/v1/requests?status=pending\_approval&approver=me lists what a person can approve". #840
made the list ask `:approve`'s own rule (`ApprovalLedger.can_approve`). This change keeps that rule and changes only how the
ledgers it asks are read.

## Sources (fetched 2026-12-02)

| Source | What it says | What it decides here |
|---|---|---|
| SQLAlchemy 2.0, "Relationship Loading Techniques", "Preventing unwanted lazy loads using raiseload", <https://docs.sqlalchemy.org/en/20/orm/queryguide/relationships.html> | "for any N objects loaded, accessing their lazy-loaded attributes means there will be N+1 SELECT statements emitted" | The defect is this pattern: one SELECT of the rows, then two per row. |
| Same page, "Select IN loading" | "This style of loading emits a SELECT that refers to the primary key values of the parent object"; the example's "second SELECT refers to `addresses.user_id IN (5, 7)`" | The approvals of every candidate are read with one `WHERE request_id IN (...)`, the statement that select IN loading emits. `selectinload` itself needs a `relationship()`, and `ChangeRequestRow` has none to `ApprovalRow` (`core/db/models.py`, a `ForeignKey` only); the ledger also needs only the approvals, not the rejections (#780). One explicit SELECT says both, and adds no relationship that every other query of the model would carry. |
| SQLAlchemy 2.0, "Column Loading Options", <https://docs.sqlalchemy.org/en/20/orm/queryguide/columns.html>, "Using `load_only()` to reduce loaded columns" and "Using `defer()` to omit specific columns" | `load_only()` loads the named columns, "where all other column-mapped attributes outside of the primary key will not be part of the columns fetched"; "unloaded columns by default will load themselves when accessed using lazy loading" | `RequestRepo.list` already defers `plan`; reading `row.plan` in the ledger undid it, one lazy load per row. The ledger now reads no attribute of `plan`: the name comes from PostgreSQL (below). `defer(plan)` is kept, not `load_only`: the views need every other column. The same sentences are on the 2.1 page (<https://docs.sqlalchemy.org/en/21/orm/queryguide/columns.html>), and cmapi pins SQLAlchemy 2.1.8 (`cmapi/pyproject.toml`). |
| Same page, "Using raiseload to prevent deferred column loads" | `raiseload` "when set to True will cause the affected attributes to raise on access" | Not taken: `request_view` reads `plan` for the page's rows on purpose. The new test counts the loads instead (one per row of the page). |
| PostgreSQL 16, "TOAST", <https://www.postgresql.org/docs/16/storage-toast.html> | "The big values of TOASTed attributes will only be pulled out (if selected at all) at the time the result set is sent to the client." | A large `plan` is stored out of line, and a statement that names it, even inside an expression, pulls it out. So the name is read only for the rows whose ledger is built, never for every row of every list. |
| SQLAlchemy 2.1.8, `sqlalchemy/dialects/postgresql/json.py`, the `JSON` docstring (the installed, pinned release) | "Path index operations returning text (the ``#>>`` operator): `data_table.c.data[("key_1", "key_2", 5, ..., "key_n")].astext`" | `REBUILT_REQUESTER = ChangeRequestRow.plan[("rebuilt", "requester")].astext` renders `change_requests.plan #>> %(plan_1)s` (printed from the compiled statement). |
| PostgreSQL 16, Table 9.45, <https://www.postgresql.org/docs/16/functions-json.html> | `jsonb #>> text[] → text`: "Extracts JSON sub-object at the specified path as text"; and "The field/element/path extraction operators return NULL, rather than failing, if the JSON input does not have the right structure to match the request; for example if no such key or array element exists." | The name is NULL where the request was not rebuilt, as Python's `.get` gave None. Run on the test database (PostgreSQL 16.15): `{}`, `{"rebuilt": null}`, `{"rebuilt": {}}` and `{"rebuilt": {"requester": null}}` give NULL, `{"rebuilt": {"requester": "amy"}}` gives `amy`. The value written is `str | None` (`core/rebuild.py`, `named_requester: str | None`). |

## The decision

`RequestRepo.ledgers(rows)` builds the ledger of every request it is given, in two statements whatever their number: one
SELECT of `request_id` and `REBUILT_REQUESTER` for the rows, then `ApprovalLedger.for_request` for each, then one SELECT of the
approvals of the requests that have a ledger, oldest first. `RequestRepo.ledger(row)` is `ledgers([row])`. The list:

1. computes, for each environment where the caller reads requests, `:approve`'s permission (`roles.allowed(who,
   "requests:approve", env)`) and the checks of the caller alone (`decider_refusal`), and keeps the environments that pass;
2. queries only the pending requests of those environments;
3. builds their ledgers with `RequestRepo.ledgers` and keeps the rows where `can_approve(who, permitted=..., automated=...)` is
   true, with the permission of the row's own environment;
4. cuts the page, and views its rows with the same ledgers (`request_view(..., ledgers=)`). A list without `approver=me`
   builds the ledgers of its page with one call too.

The three open points of the issue:

| Point | Settled |
|---|---|
| Ledger entries were built in two places (reviewer 1's `approvable_ids` and `RequestRepo.ledger`) | One place, `RequestRepo.ledgers`, with the full entry; `ledger` calls it. |
| `permitted=True` was hard-coded in the repository | The repository reads data and decides nothing. The router asks `can_approve` with the permission of the request's environment, the value `:approve` passes, so `decider_refusal` runs inside `can_approve` again with the real value, as it does in `:approve`. |
| The rebuilt requester's name was read by SQL in one path and by Python in the other | Read by SQL in every path (`REBUILT_REQUESTER`), and only there. |

Options not taken:

- Reviewer 1's `approvable_ids` with a second, partial entry (`sub`, `groups`): two builders of one thing, the drift that #840
  removed from the rule itself.
- A `column_property` for the name on `ChangeRequestRow`: loaded with every SELECT of the model, it would make PostgreSQL pull
  out each row's `plan` (the TOAST source) for every list and lookup, not only for the ledger's rows; deferred, it would
  lazy-load per row again.
- A `relationship()` with `selectinload`: see the sources.

Behaviour that does not change: the list and `:approve` answer the same in every case of `test_approver_me_840.py` (service
and core). A `status` other than `pending_approval` with `approver=me` lists nothing, and `state=closed` lists nothing, as
before. `:approve` and `:reject` decide as before; each now reads the name in one small SELECT by primary key instead of
from the row's `plan`.

The two Low items of the issue:

- The 5000-row window was cut before the filter. The checks of the caller and the status now run in the query, so the window
  holds only the pending requests of the environments where the caller can approve; it is still cut before the ledger's
  checks, so rows the ledger refuses still take places in it. Filed as #852 (sev:low, Backlog).
- A listed row can still get 422 `capacity-exceeded` on the last seat: not in the lines changed. Filed as #853 (sev:low,
  Backlog).

## The cost

Measured by `test_the_cost_does_not_grow_with_the_pending_rows` (`cmapi/tests/service/test_approver_me_bulk_851.py`), amy, a
page of 3:

| Pending rows | On main `0ec99731` (statements, `approvals` reads, `plan` loads) | After the fix |
|---|---|---|
| 10 | 27, 13, 10 | 9, 1, 3 |
| 300 | 607, 303, 300 | 9, 1, 3 |

Before the fix each pending row cost two statements (its approvals, its plan) and each row of the page three more (the view's
ledger, its plan already loaded, and its events). After it the count is `3 + 2 × page`: the rows, the rebuilt names, the
approvals of every candidate, then each row of the page's `plan` and its events (`build-851/runs/before-bulk-851-main.txt`,
`runs/after-bulk-851.txt`). The Approvals tab asks for 25 rows (`cmapi-portal-ui/src/portal/ApprovalsTab.tsx:15`, `LIMIT = 25`), so its
cost is now at most 53 statements whatever the number of pending requests; reviewer 2 measured 701 for 300 rows and a page of
50 on main.

`test_what_the_list_reads` (`test_approver_me_840.py`, three pending rows, the full list) counts the reads of `approvals`: amy
6 on main, 1 after; vic, a viewer in the group, and a service client 0 and 0.

A list without `approver=me` builds its page's ledgers in one call too: two statements for the page instead of one SELECT of
approvals per row (`test_review_f_obs.py`, `test_list_requests_does_not_query_per_row`, still passes). `:approve`, `:reject`
and a single request's view read the name in one SELECT by primary key instead of from the row's loaded `plan`.

## Tests

Run one file at a time, on macOS with PostgreSQL 16.15 on `127.0.0.1:55432` (service) and the reference venv (core),
2026-12-02, each started at a 1-minute load under 16. Main is `0ec99731` in a detached worktree holding the new and updated
test files. The outputs are in `workbench/cmapi/build-851/runs/`.

| File | On main | After the fix |
|---|---|---|
| `cmapi/tests/service/test_approver_me_bulk_851.py` (new) | 1 failed, 1 passed: `test_the_cost_does_not_grow_with_the_pending_rows`, 27 against 607 statements | 2 passed |
| `cmapi/tests/service/test_approver_me_840.py` | 1 failed, 9 passed: `test_what_the_list_reads`, amy (3, 6) | 10 passed |
| `cmapi/tests/core/test_approver_me_840.py` | | 20 passed |
| `test_person_decides_811.py` | | 6 passed |
| `test_client_owners_789.py` | | 18 passed |
| `test_review_c_authz.py` | | 13 passed |
| `test_api_standard.py` | | 177 passed |
| `test_reject_decision_779_780.py` | | 8 passed |
| `test_flow.py` | | 20 passed |
| `test_review_f_obs.py` | | 10 passed |
| `test_decisions_story_18.py` | | 3 passed |

`test_the_bulk_answer_is_the_answer_of_approve` passes on main and after: at 300 rows the list hides from amy the copy she
approved and the copy whose commit names her, and `:approve` answers her 409 `already-approved` and 409 `self-approval` there;
amos sees the 200 copies whose seat is open, and `:approve` answers him 403 `not-eligible` where amy holds the seat. It guards
the rule, which the fix must not change. `scripts/doc-citations.py --check`: 0 problems.

After merging main `2a38a855` (#847, the bot role `cmapi-automation`), run again on the merged head: `test_approver_me_bulk_851.py` 2 passed, service `test_approver_me_840.py` 10 passed, `test_person_decides_811.py` 6 passed, `test_client_owners_789.py` 18 passed, core `test_approver_me_840.py` 20 passed (`runs/merged-*.txt`).

## What was not tested

- Not run on CRC or on a kind cluster: the change is in the list's reads, and the service suite runs the real routes on
  PostgreSQL 16.
- The portal was not clicked through: no portal code changed, and the API's answers are the same.
- No list of thousands of pending requests was timed; the count of statements is the measure.

## The coordinator's ruling (2026-12-02)

Reviewer 1: Codex, gpt-6.2-astra xhigh (no authorization defect; two Low items; no test run, its sandbox refused `sysctl`).
Reviewer 2: Fable 5.2 (`r2-report.md`): no High, Medium or security defect. Measured: 256 lists (1,170 items) byte-identical
between main and the head; for 15 callers and 12 requests the `approver=me` list is exactly the set where `:approve` answers 200.
`final.diff` changes no source: it adds `test_approver_me_parity_857.py`, which kills three mutants that the existing files let
through (every view given the first ledger; approvals newest first), and fixes this record's "page of 5" to "page of 3". The
coordinator applied it with `patch -p1 -F0` (`cmp` identical) and corrected `docs/16-data-model.md:17` (`SwitchRepo.get` is
`repo.py:417`, not `:441`; reviewer 2's finding). Two Low items added to #852.
