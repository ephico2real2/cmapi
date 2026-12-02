# #840 part 1: `approver=me` lists only what the caller can still decide

Part of #840 and of story #18; it closes item 3 of #829. The implementer was Opus 5.5 at `high`, and wrote every commit of
the pull request. This record holds what was wrong, the decision, its sources, its cost and what was not tested. docs/01 is
not changed: it is the design, and this change makes the code do what it says.

## What was wrong

`GET /api/v1/requests?approver=me` kept a pending request when the caller was in an approving group that the request still
needed, and (since #811) was a named person and not an automation account (`cmapi/src/cmapi/routers/requests.py`,
`_can_still_approve`, on main `be723fab` lines 65-68 and 87-89). `:approve` asks more (`ApprovalLedger._eligible`, docs/14
step 5), so the list held requests that `:approve` then refused:

| Caller | `:approve` answered | Listed before the fix |
|---|---|---|
| The requester, where the rule has `selfApproval: false` | 409 `self-approval` | yes |
| The submitter (who filed it with `onBehalfOf`) | 409 `self-approval` | yes |
| An owner of the service client that filed it (`identity.clientOwners`, #789) | 409 `self-approval` | yes |
| A person who already approved it, while it waits for another approval | 409 `already-approved` | yes |
| A caller in the group without `requests:approve` (a viewer) | 403 `forbidden` | yes |
| A caller whose `requests:approve` is limited to another environment | 403 `environment-forbidden` | yes |

The portal's Approvals tab renders what the API lists (`cmapi-portal-ui/src/portal/ApprovalsTab.tsx:21`,
`useRequests({ status: "pending_approval", approver: "me", limit: LIMIT })`; the cards are `items.map(...)` with no filter of
their own, and the file's header says "The API decides who may approve"), so it offered Approve on each of these rows.

Measured on main `be723fab` by `cmapi/tests/service/test_approver_me_840.py`: 6 failed and 1 passed before the fix, each failure
at the assertion that the caller's list is empty (`build-840a/runs/before-service-840.txt`). The one that passed is the guard
that the requester still sees their request where the rule allows self-approval.

The local reference app (`examples/local/app.py`, `list_requests`) had its own copy of the old filter, with the group path
written out as `/cmapi/cmapi-{group}`. It had the same defect, measured by `tests/core/test_approver_me_840.py`: the requester
`ola` saw the request (`build-840a/runs/before-core-840.txt`, `AssertionError: ola`). Since #809 the service and the local app
build their ledgers in one place so that they hold one rule, so the local list is fixed here too.

## The design, which is decided

| Source | What it says |
|---|---|
| docs/01, "Approval of record" (line 541) | "GET /api/v1/requests?status=pending\_approval&approver=me lists what a person can approve." |
| docs/01, "Approval of record" (line 541) | ":approve and :reject (a comment is required) take the approver's own token, and both take the same checks (#779). cmapi checks the approver role, the approving group from the token (a group whose approval the request still needs), that one of the approver's roles grants requests:approve, or requests:reject for a rejection, in the request's environment, and that the approver is not the requester, not the person who started the operation, and not an owner of the svc client that asked (self-approval only where the environment allows it). A person decides a request once" |

So "what a person can approve" is exactly what `:approve` accepts. The list had a weaker copy of the rule.

## Sources (fetched 2026-12-02)

| Source | What it says | What it decides here |
|---|---|---|
| RFC 9110, section 9.2.1, <https://www.rfc-editor.org/rfc/rfc9110.html> | "Request methods are considered "safe" if their defined semantics are essentially read-only; i.e., the client does not request, and does not expect, any state change on the origin server as a result of applying a safe method to a target resource." | The list is a GET, so it asks the question and writes nothing: no approvals row, no audit event, no request event. `can_approve` runs the checks and never appends to the ledger, and the tests assert the ledger's entries are unchanged. |
| OWASP Authorization Cheat Sheet, <https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html>, "Ensure Lookup IDs are Not Accessible Even When Guessed or Cannot Be Tampered With" | "Perform access control checks on every request for the specific object or functionality being accessed." | The answer is per request (per object), not per caller: the ledger of each request decides. |
| Same, "Validate the Permissions on Every Request" | "The technology used to perform such checks should allow for global, application-wide configuration" | One rule in one place: the list and `:approve` call the same code, so they cannot drift apart again. |
| SQLAlchemy 2.0, "Column Loading Options", "Using `defer()` to omit specific columns", <https://docs.sqlalchemy.org/en/20/orm/queryguide/columns.html> | "unloaded columns by default will load themselves when accessed using lazy loading" | The cost below: `RequestRepo.list` defers `plan`, and `RequestRepo.ledger` reads `row.plan` (the requester that a rebuilt request's commit names, #762), so a ledger read loads that row's plan. |

## The decision

One rule, asked by both. `ApprovalLedger.can_approve(person, permitted=, automated=)` (`cmapi/src/cmapi/core/approvals.py`)
runs `_eligible`, the checks of `approve()`, in their order, and answers false where `approve()` would raise; it appends
nothing. The list calls it with what `:approve` passes: `permitted` is `c.cfg.roles.allowed(who, "requests:approve",
row.env)`, the predicate of the route's own `roles.require(who, "requests:approve", row.env)`, and `automated` is
`_automated(c, who)`. A request that is not `pending_approval`, or has no ledger, is not listed, as `:approve` answers it 409
`not-pending`.

The first three checks of `_eligible` read only the caller: the permission, a service or an automation account, a token that
names no person. They are now one function, `decider_refusal`, which `_eligible` calls first and the list calls before it
reads a request's ledger. `_eligible` raises the problem `decider_refusal` returns, so `:approve` and `:reject` answer exactly
as before, in the same order (the 811, 789, 779/780 and review C suites below pass unchanged).

`:approve` is not changed: its answers and its order are the same.

Options not taken:

- Copy the checks into the router. That is how the defect arose: a second, weaker copy of the rule.
- Call `ledger.approve()` on a copy and catch the refusal. It would deep-copy each ledger and run the same checks; `can_approve`
  runs `_eligible` alone, which already writes nothing.
- Return the reasons per request (a field on each row saying why the caller may not approve). The design's list is "what a
  person can approve", and the portal shows `:approve`'s refusal when there is one; no reader needs the reasons.

## The cost

The route reads at most 5000 requests before it filters (`RequestRepo.list`, `limit: int = 5000`,
`cmapi/src/cmapi/core/db/repo.py:98`), in the environments where the caller has `requests:read`, and the filter runs before
the page is cut, so the ledger reads are per pending request, not per page (a page holds at most 200 rows,
`cmapi/src/cmapi/routers/__init__.py:28-30`).

- A caller that `decider_refusal` refuses (a service, an automation account, a token with no name, a caller without
  `requests:approve` in the request's environment) costs no ledger read. Before the fix a viewer in an approving group cost one
  ledger read per pending request.
- Any other caller costs one ledger read per pending request in its environments, as before the fix: one SELECT of the
  request's approvals rows and the lazy load of its `plan`. The new checks themselves read nothing; the matching is in memory
  over a handful of seats.
- The rows of the page are then viewed as before (`request_view`, which reads the ledger again and the events).

Measured by `test_what_the_list_reads`, three pending requests, counting the statements that read `approvals` during one call of the list (amy is an approver of the group, vic a viewer in the group, and the third a service client):

| Caller | On main `be723fab` (listed, approvals reads) | After the fix |
|---|---|---|
| amy | 3, 6 | 3, 6 |
| vic | 3, 6 | 0, 0 |
| service-account-svc-reviewer | 0, 0 | 0, 0 |

For amy, 3 reads are the filter's and 3 the views' of the page (`build-840a/runs/before-service-840-reads.txt`, and `runs/after-service-840.txt`). This is acceptable: the reads are the ones
the list already made for an approver, and fewer for a caller who can decide nothing. A list of thousands of pending requests
would call for one batched read of the approvals of every pending row; no instance is near that, and it is not built here.

## Tests

| File | Before the fix | After the fix |
|---|---|---|
| `cmapi/tests/service/test_approver_me_840.py` | 6 failed, 1 passed (main `be723fab`); its seventh test, `test_what_the_list_reads`, was added after and failed on main for vic (3 listed, 6 reads) | 8 passed |
| `cmapi/tests/core/test_approver_me_840.py` | 20 failed: `can_approve` did not exist, and the local list showed `ola` her own request | 20 passed |

The files re-run after the fix, one at a time, on macOS with PostgreSQL 16 on `127.0.0.1:55432` (the service) and the reference venv (the core), 2026-12-02: `test_person_decides_811.py` 6 passed, `test_client_owners_789.py` 18 passed, `test_review_c_authz.py` 13 passed, `test_api_standard.py` 177 passed, `test_portal_map.py` 6 passed, `test_reject_decision_779_780.py` 8 passed, `test_decisions_story_18.py` 3 passed, `test_flow.py` 20 passed, `test_api_docs.py` 26 passed, `test_api_samples.py` 3 passed; core `test_approvals.py` 45 passed and `test_local_person_decides_811.py` 4 passed. The outputs are in `build-840a/runs/`. The query's new description changes `cmapi/contract/openapi.json` (written by `test_api_docs.py` with `CMAPI_WRITE_CONTRACT=1`) and the portal's `src/api/schema.generated.ts` (`node scripts/api-types.mjs`; `--check` passes).

## What was not tested

- Not run on CRC or on a kind cluster: the change is in the list's filter and the ledger, and the service suite runs the real
  routes on PostgreSQL 16.
- The portal was not clicked through: no portal code changed, since the tab renders what the API lists.
- No list with thousands of pending requests was timed.
- The portal suites were not run. The portal's API stand-in (`cmapi-portal-ui/tests/api/standin.mjs:1064-1068`) still filters
  `approver=me` by group alone, and portal tests 10 and R4 show a requester their own row to prove the 409 refusal on screen.
  Filed as #845 (sev:low, Backlog, part of #840's portal work).

## The coordinator's ruling (2026-12-02)

Reviewer 1: Codex, gpt-6.2-astra xhigh (one availability finding; no test run, its sandbox refused `sysctl`). Reviewer 2: Fable
5.2 (`r2-report.md`): no source change. The PR's list and `:approve` agree on every case (environment, permission, requester,
submitter, client owner, a rebuilt request's named requester, already approved, service, automation account, unnamed token), each
proven by a test. Reviewer 1's bulk read is not taken here: the per-row cost predates this PR (main already read the ledger per
row), and the PR is never worse (a viewer drops from 701 statements to 1, measured with 300 pending rows). Filed as #851 (Medium,
availability) with reviewer 2's corrected follow-up diff. `final.diff` adds three of reviewer 1's tests, each killing a mutation
that head's tests let through; the coordinator applied it with `patch -p1 -F0` and found both files byte-identical to reviewer 2's
(`cmp`). Service `test_approver_me_840.py` now has 10 tests (head 8).
