# #779 and #780: a rejection is a decision, checked and recorded like an approval

Part of story #18. The implementer was Opus 5.5 at `high`. This record holds the design choices, their sources, and the
options that were not taken.

## What was wrong

- **#779.** `:reject` (`cmapi/src/cmapi/routers/requests.py`, before this change) checked only that one of the caller's roles
  grants `requests:reject` in the request's environment. It did not run the approval ledger, so an approver outside every
  approving group of the request could veto it, and a requester could reject their own request where `selfApproval` is
  false. The same person's `:approve` answered 403 `not-eligible` or 409 `self-approval`.
- **#780.** docs/01, "Approval of record": "Each decision is an approvals row and an audit event." A rejection wrote an audit
  event and a request event, but no approvals row. `approvals` could hold only approvals, so nothing recorded the approving
  group that a rejection was decided for.

## The design text that both fixes follow

docs/01, "Approval of record", names one set of checks for both calls: "POST /api/v1/requests/{id}:approve and :reject (a
comment is required) take the approver's own token. cmapi checks the approver role, the approving group from the token, that
one of the approver's roles grants requests:approve in the request's environment, and that the approver is not the requester,
not the person who started the operation, and not an owner of the svc client that asked (self-approval only where the
environment allows it)." docs/01, step 7: "An eligible approver calls POST /api/v1/requests/{id}:approve, or :reject with a
comment".

## Sources

| Source | What it says | Fetched |
|---|---|---|
| NIST SP 800-53 Rev. 5.2.0, AU-3 "Content of Audit Records", OSCAL catalog, <https://raw.githubusercontent.com/usnistgov/oscal-content/main/nist.gov/SP800-53/rev5/json/NIST_SP-800-53_rev5_catalog.json> (catalog version 5.2.0, last modified 2026-10-22) | "Ensure that audit records contain information that establishes the following: What type of event occurred; When the event occurred; Where the event occurred; Source of the event; Outcome of the event; and Identity of any individuals, subjects, or objects/entities associated with the event." | 2026-12-01 |
| The same catalog, AC-5 "Separation of Duties" | "Identify and document [organization-defined duties of individuals requiring separation]; and Define system access authorizations to support separation of duties." | 2026-12-01 |
| GitHub Docs, "Reviewing deployments", <https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/review-deployments> | "If a job is rejected, the workflow will fail." With self-review prevented, "you will not be able to approve a deployment from a workflow run you initiated." | 2026-12-01 |
| GitHub Docs, "Deployments and environments", <https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments> | "Use required reviewers to require a specific person or team to approve workflow jobs that reference the environment." "If you enable this setting, users who initiate a deployment cannot approve the deployment job" | 2026-12-01 |
| GitLab Docs, "Deployment approvals", <https://docs.gitlab.com/ci/environments/deployment_approvals/> | "Reject a deployment to prevent it." "Deployments are blocked until all required approvals are given." "A user can give only one approval per deployment, even if the user is a member of multiple approver groups." "By default, the user who triggers a deployment pipeline can't also approve the deployment job." | 2026-12-01 |
| PostgreSQL 16, ALTER TABLE, Notes, <https://www.postgresql.org/docs/16/sql-altertable.html> | "When a column is added with ADD COLUMN and a non-volatile DEFAULT is specified, the default is evaluated at the time of the statement and the result stored in the table's metadata. That value will be used for the column for all existing rows. ... In neither case is a rewrite of the table required." | 2026-12-01 |

## Decisions

### 1. Who may reject: the person whose approval could count now

#779 asked: eligibility for a slot that is still open, or for any slot of the request? **A slot still open**, the check of
`:approve` itself (`ApprovalLedger._eligible`, shared by `approve` and `reject`). Reasons:

- docs/01 gives the two calls one list of checks, and "the approving group from the token" is checked the same way for both.
- The rejection is the other answer to the same open question: whether this request gets the approvals it still needs. A
  person whose approval can no longer count (their group's seats are filled) has no answer left to give. GitHub's and GitLab's
  reviewers approve or reject from the same reviewer list (sources above); neither has a second, wider list for rejecting.
- AC-5: the duties are defined by the approving groups of the rule. Letting any `cmapi-approver` veto widens the duty beyond
  the groups that the rule names.

Not taken: **any slot of the request.** It would let a second prod approver veto a request whose prod seats are filled. That
person can ask an operator to `:cancel` it (an operator may cancel any request, `lifecycle.py`), which is recorded under the
operator's name.

### 2. One eligible rejection ends the request

#779 asked whether one eligible rejection should still end the request. **Yes**, unchanged. GitHub: "If a job is rejected, the
workflow will fail." GitLab: "Reject a deployment to prevent it." docs/01's lifecycle has `pending_approval -> rejected` on one
`:reject`. A count of rejections would need a rule for it in approval-rules.yaml, which no design names.

### 3. A person decides once

A person who approved gets 409 `already-approved` on `:reject` (detail: "This person already approved the request, and a person
decides a request once"). GitLab: "A user can give only one approval per deployment". The approval is the record of a decision;
turning it into a veto would rewrite that record. The unique index `uq_approvals_person` already holds one row per person and
request. A person who changes their mind asks another eligible approver to reject, or the requester or an operator to cancel.

### 4. Self-approval

A requester rejecting their own request gets 409 `self-approval` where the environment's `selfApproval` is false, as on
`:approve` (docs/01: "self-approval only where the environment allows it"). The detail names `:cancel`, which is how a requester
withdraws a request. Where `selfApproval` is true, the requester may reject, as they may approve. The operation starter and
the owner of the client that filed the request get 409 `self-approval` too.

### 5. The record: a `decision` column on `approvals` (#780's option 1)

The three options of #780:

| Option | Taken | Why |
|---|---|---|
| 1. `approvals.decision`, so a rejection is a row with `counted_for` | **Yes** | docs/01 says each decision is an approvals row. The row already holds who (`approver_sub`, `username`, `groups`), when (`at`), the comment, the request and, through it, the environment. `counted_for` holds the group, as it does for an approval. AU-3's "Outcome of the event" is the `decision`. One query on one table reads every decision of a request |
| 2. The group and the role in the audit event's `detail` | No | `audit_events.detail` is free JSON with no schema, while `approvals` has typed columns and the unique index. The approval's own audit event carries only the comment too: the two decisions stay alike, and story #18's audit test keeps its exact `detail` |
| 3. Correct docs/01 to match the code | No | It would drop a property of the design (the group of each decision) that the owner set, to match a defect |

`decision` is `varchar(10)`, NOT NULL, server default `'approve'`, with the check `ck_approvals_decision` (`approve` or
`reject`). The constant default makes every existing row an approval without rewriting the table (PostgreSQL, above), and a
pod of the earlier release that inserts an approval during a rolling update still writes `approve`.

`RequestRepo.approvals` reads `decision = 'approve'` rows only, so the ledger, the view's `approval.approvals` and the rewrite
of `counted_for` after each approval never count a rejection. A rejection writes no `request_events` row of its own: the
`rejected` event of the move carries its comment, as before. The audit event is unchanged.

The group of a rejection is a group that the request still needs (`remaining()`) when the person is in one. Otherwise it is
the approving group of the seat the person would fill, by the same matching that gives an approval its `counted_for`
(`ApprovalLedger.reject`). The review changed this: see "What the review changed".

### 6. Migration 0014, and 0013

`0013` was PR #774's (the operations tables, #26). This migration depends on nothing in it, so it was written as `0014`
revising `0012`, with the rule that the pull request merging second makes the chain one line. #774 merged first (390655af), so
`0014` now revises `0013`; no database had applied `0014` before that. `REQUIRED_REVISION` is `0014`.

The downgrade **refuses** while a rejection is stored, and changes nothing: the schema of `0013` cannot tell a rejection from an
approval, so the row would read as an approval there. This follows the owner's rule on PR #601 for migration 0009: "refuse,
never drop". The refusal names the statement an operator can run to give the rejections' groups up on purpose (`DELETE FROM
approvals WHERE decision = 'reject'`); each rejection keeps its audit event and its `rejected` request event.

### 7. Order of the checks, and the lock

`:reject` now locks the request first (`get_for_update`), as `:approve` does, then checks the environment, the state (409
`not-pending`), and the ledger. Before, it read the row without a lock and took it only in `move`, so its eligibility would
have been checked against approvals that another transaction was changing. The comment is still checked first (422
`validation-failed`), before the database.

## Documents

- docs/01, "Approval of record": both calls take the same checks, a person decides once, one rejection ends the request, and
  the approvals row holds the decision and its group. The live Claude Doc of docs/01 was not edited: the handover lists the
  live docs of docs/01 and docs/02 as waiting for the owner, so only the export changed.
- docs/02: no sentence describes the rejection's checks or record beyond pointing at docs/01's "Approval of record", so it
  is unchanged.
- docs/12: the rollout window and the refused downgrade of `0014`.
- docs/14: step 5 is "who can approve or reject", with the rejection's details, and the figure says so (re-rendered).
- docs/16: the `approvals` table, its `decision` column, `ck_approvals_decision`, and the schema at head `0014`
  (`scripts/db-schema-doc.py`). The data-model figure is left as it was: it was read at head `0003` and shows no column that
  this change adds or removes.
- GLOSSARY: a row for a rejection and `decision`, and the migrations row through `0014` (it stopped at `0010`).
- `openapi.json`, docs/04 and the portal's `schema.generated.ts`, from the repository's generators. `samples.json` is
  unchanged: the samples test passes on it, and rewriting it would only move run-dependent values.

## Tests

On the Mac, PostgreSQL 16, database `cmapi_t779`; no cluster.

- `cmapi/tests/core/test_approvals.py`: before (main 307daf98), 3 failed (`ApprovalLedger` has no `reject`) and 36 passed;
  after, 39 passed.
- `cmapi/tests/service/test_reject_decision_779_780.py`: before, all 6 failed (the three refusal tests at the reject's 200,
  the approver-then-reject test, the row test with no approvals row, the migration test with no `0014`); after, 7 passed,
  with `test_a_database_at_0012_is_behind_this_code` (now `..._0013_...`, after #774 merged), added after the before-run.
- `cmapi/tests/service/test_decisions_story_18.py` (story #18, from PR #784): Opal's refused reject beside her refused
  approve (every table unchanged, `decision_state`), and the rejection's approvals row in the reject block. Before (main
  5d15e215), 1 failed (the reject answered 200) and 2 passed; after, 3 passed.

## What the review changed

Reviewer 1 was Codex (gpt-6.2-astra); reviewer 2 was Fable. Both ran on an export of f19279d8.

- **Who may reject stays who may approve (decision 1).** Reviewer 1 proposed that a rejection needs a seat that is open in
  the current assignment, while an approval may still move an earlier approver of two groups. Reviewer 2 refused it, and the
  test `test_who_may_reject_is_who_may_approve_and_the_group_is_one_still_open` holds the rule. The current assignment is one
  of several equal answers of the matching: an approver of approver-prod and approver-platform holds the prod seat only
  because approver-prod is the rule's first slot. Under the proposal a prod approver could complete that request and not
  reject it, and a platform approver could do both, by the order of two lines of approval-rules.yaml. GitLab gives the two
  actions one prerequisite ("You have permission to deploy to the protected environment", "Approve or reject a deployment",
  <https://docs.gitlab.com/ci/environments/deployment_approvals/>, fetched 2026-12-01).
- **The group of a rejection (decision 5).** Reviewer 1's case stands for the record: a rejecter of both groups was recorded
  for approver-prod, the group of the stored approval, while approver-platform was the one still needed. An approval stores
  the new assignment for every row; a rejection moves no approval, so its group is now one that `remaining()` names when the
  person is in one.
- **The reject operation's 409 examples** are the ledger's words for a rejection (`REJECT_DETAILS`, `core/docs.py`).
- **The owner of a service client.** Decision 4 says that the owner of the client that filed a request is refused. The
  ledger has the check, and no route gives it owners, for `:approve` as for `:reject`: cmapi keeps no record of who owns a
  client. This is older than #779. docs/14, "What is not built", says so, and it is filed as its own issue, #789 (Medium, security, waiting on the owner's decision on where client ownership comes from).

## What is not changed

- The audit event of a decision: its `detail` is `{"comment": ...}` for both, as before.
- The API's response shapes. `approval.approvals` lists approvals only. The reject operation's problem list gains
  `already-approved`, `self-approval` and `not-eligible`, so `openapi.json` and the generated documents change.
- The self-service rate (`core/kpi.py`): it reads `synced` requests only, and a rejected request is never synced.
