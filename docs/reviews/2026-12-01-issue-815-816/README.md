# #815 and #816: how the request that a revert opens is planned

Part of story #19. The implementer was Opus 5.5 at `high`, and wrote every commit of the pull request. This record holds the
decision, its sources, and the options that were not taken. docs/01 is not changed: "the revert is a new request through the
same approval rules" (docs/01, the request states, `reverted`) stays the design, and this record says how cmapi reads it for
the rules' facts and for the identity checks. It follows #807 (PR #810, docs/reviews/2026-12-01-issue-807), which made the
caller of `:revert` the submitter of the new request.

## What was wrong

Both defects are in `open_revert` (`cmapi/src/cmapi/jobs/open_pr.py`, on main at e0a1eb14), the job that `:revert` queues.
Reviewer 1 (Codex) found them on PR #810, and reviewer 2 (Fable) measured that both predate #807, with a scratch test
(`review-810/r2-logs/test_r2_scratch_810.py.txt`).

- **#815 (Medium, security).** The rules were decided on facts with the constant `"automated": True` and no
  `requesterClient` (lines 115-118 and 143), whoever called `:revert`. docs/01 gives the rules these two facts "so agent
  requests can be routed differently". A rule that adds approvers for a person who starts a change (`not automated`), or for
  a named client (`requesterClient == "svc-payments-ci"`), added nothing: the scratch test's threshold of `add: 2` gave the
  inverse 1 seat where the caller's own request gets 3. An auto-approval policy that matches automated requests approved an
  inverse that a person had asked for.
- **#816 (Medium).** The job resolved the requester with `Pipeline.requester_for` on an identity it made up: the original
  requester's `sub` and username, `client_id` `cmapi-worker`, `employee_id` `revert`, and the role `cmapi-onboarding`
  (lines 144-147). That role is an automation role, so `resolve_requester` treated the identity as an automation account
  that names no person, and under `identity.requireOnBehalfOf: true` it refused it (422 `on-behalf-of-required`). The job
  failed at each attempt, after `:revert` had answered 200, and the inverse never opened. The checks never looked at the
  caller of `:revert`: the placeholder employee ID passed `requireEmployeeId` for everyone.

## Sources

| Source | What it says | Read |
|---|---|---|
| RFC 8693, section 1.1, <https://www.rfc-editor.org/rfc/rfc8693.txt> | "With delegation semantics, principal A still has its own identity separate from B, and it is explicitly understood that while B may have delegated some of its rights to A, any actions taken are being taken by A representing B." And: "When a principal is acting directly on its own behalf, for example, neither delegation nor impersonation are in play." | 2026-12-01 |
| RFC 9110, section 15.3.1, <https://www.rfc-editor.org/rfc/rfc9110.txt> | "The 200 (OK) status code indicates that the request has succeeded." Section 15.3.3 for comparison: "The 202 (Accepted) status code indicates that the request has been accepted for processing, but the processing has not been completed. The request might or might not eventually be acted upon, as it might be disallowed when processing actually takes place." | 2026-12-01 |
| docs/01, "Requester identity" | "A person's token without employee\_id is refused with 422 identity-incomplete; an automation account (a role in identity.automationRoles) needs none and is recorded as automated." | in the repository |
| docs/01, "Directory" | "Without onBehalfOf the client or account is itself the requester; identity.requireOnBehalfOf: true makes onBehalfOf mandatory for them again." | in the repository |
| docs/01, "Onboarding and automation accounts" | "Every request records whether it was automated, and approval rules get the facts automated and requesterClient, so agent requests can be routed differently; otherwise they follow the same rules, auto-approval included." | in the repository |
| docs/01, the request states | "reverted: :revert on a sync\_failed request; the revert is a new request through the same approval rules" | in the repository |
| cmapi, `ApprovalRules.decide` (`cmapi/src/cmapi/core/approvals.py`) and docs/reviews/2026-12-01-issue-26-operations/design.md, D3 | A request sent for someone "is decided twice: as sent, and as the starter's own request (`starterApprovalFacts` replace the facts about the sender). It must satisfy both, so delegation never lowers what the starter's own request needs" | in the repository |

## Decision

1. **The rules read the caller of `:revert` (#815).** `open_revert` keeps its facts as sent (the worker: `automated` true, no
   client, `reason` `revert`) and adds `starterApprovalFacts`, the caller's `automated` and `requesterClient` as its own
   request would state them (`initiator_facts`, `core/identity/checks.py`). `ApprovalRules.decide` then decides both and the
   request must satisfy both: every slot of each, with the larger count in a group both name, and no auto-approval unless
   the caller's own revert would get one. The facts are stored with the plan, so the decision that `submit` takes again is
   the same.
2. **`automated` is decided at `:revert` and carried in the job.** Whether a caller is automated depends on its roles
   (`identity.automationRoles`), which the job does not have. `:revert` decides it with `resolve_requester` and writes it in
   the payload's `initiator` (`revert_payload`).
3. **The caller's identity checks run at `:revert` (#816).** `Pipeline.revert_initiator` checks the caller as on its own
   request, with `resolve_requester`: a person's token needs `employee_id` where `identity.requireEmployeeId` is on (422
   `identity-incomplete`, and nothing is queued or recorded). `identity.requireOnBehalfOf` is met: the person the new request
   is for is the original requester, whom the reverted request names, so the caller names no one and no directory is read
   for it. The client's owners are then taken as #807 decided (`with_client_owners`).
4. **The job runs no identity check.** It builds the requester for the original requester directly, sent by the worker, as
   automated. The stored record keeps the shape it had (`employeeId` `revert`, `clientId` `cmapi-worker`): changing what it
   shows is a separate defect, filed as #823 (Low, Backlog).
5. **Older jobs.** A job queued before #807 holds `by` only: no `starterApprovalFacts`, and the worker's facts decide, as
   before; it now opens under `requireOnBehalfOf: true` too. A job queued by #807's version holds an `initiator` without
   `automated`: a service client counts as automated and anyone else as a person. That can only seat more approvers than the
   caller's own request (an automation account counted as a person meets `not automated` rules), never fewer.

### Why

- **"Through the same approval rules" means the rules see who asked.** docs/01 gives the rules `automated` and
  `requesterClient` "so agent requests can be routed differently". On the worker's constant facts every revert looked like
  an agent's request with no client, whoever asked, so a site's rule for people or for one client never applied to it.
- **The caller acts on its own behalf; the worker carries it out.** The caller of `:revert` acts "directly on its own behalf"
  (RFC 8693, section 1.1), with its own permission, `requests:retry`. The worker that opens the request is cmapi carrying out
  that call. cmapi already has one rule for a request that one party sends and another started: decide both, satisfy both
  (`ApprovalRules.decide`, the operations design's D3). Applying it here keeps every approver the worker's facts gave before
  (a rule about `automated` still adds its seats) and adds the caller's.
- **`reason` stays `revert` for the caller.** The operations design gives the starter's facts no `reason`, because the
  operation's reason is the sender's and the starter's own PATCH has none. Here the caller's own call is the revert: a
  policy that matches `reason: revert` describes what the caller asked for, so it reads the same fact on both sides.
- **A 200 must mean the revert will open.** RFC 9110 says a 200 "indicates that the request has succeeded"; the "might or
  might not eventually be acted upon" of an accepted request belongs to 202, which `:revert` does not answer. A rule that
  refuses the revert must refuse it at `:revert`, on the identity it is about, the caller. A check in the job sees only the
  worker, and its refusal reaches no one: the job retries and the caller holds a 200.
- **docs/01's identity rules, read for a revert.** "A person's token without employee\_id is refused" holds for the caller,
  who becomes a party to the new request (its submitter). `requireOnBehalfOf` exists so that a client or account is not
  "itself the requester"; the caller of `:revert` never is, since the request is for the original requester.

### Options not taken

| Option | Why not |
|---|---|
| Replace the worker's facts with the caller's (`automated` and `requesterClient` of the caller only) | It drops what the worker's facts gave before: a rule that adds approvers for automated requests would add nothing to a revert that a person asked for. Deciding both keeps every earlier seat |
| Set `reason: None` in the caller's facts, as the operations design does | The caller's own request is the revert itself. A policy for reverts would no longer approve one that it was written for, whoever asked |
| Recompute `automated` in the job from `kind` alone | It misses automation accounts (a person token with a role of `identity.automationRoles`), which docs/01 counts as automated. Only `:revert` has the roles. Kept as the reading of #807's payloads, which lack the field, because it never seats fewer approvers |
| Keep `requester_for` in the job and skip `requireOnBehalfOf` there | The checks would still run on an identity the worker made up and never on the caller; the placeholder employee ID would still pass `requireEmployeeId` for everyone |
| Refuse `:revert` under `requireOnBehalfOf` for a client caller | The client names no one because it need not: the request is for the original requester. Refusing would block the way out of `sync_failed` for a client that `requests:retry` allows |
| Answer `:revert` with 202 | It names the symptom, not the cause: the job would still fail for a reason the caller could have been told at once. `:revert` stays 200 (docs/02, the request actions) |

## Proof

`cmapi/tests/service/test_revert_plan_815_816.py`, against PostgreSQL 16 on `127.0.0.1:55432` (macOS, no cluster). Before the
fix: 9 failed, 4 passed. After: 13 passed. The logs are in the implementer's notes
(`workbench/cmapi/build-815/logs/before.test_revert_plan_815_816.log` and `after.*.log`).

| Test | Before the fix | After |
|---|---|---|
| `test_a_rule_about_the_caller_of_revert_adds_its_seats[a-person]`: `not automated` adds 2; amy reverts | 1 seat | 3 seats; `starterApprovalFacts` stored |
| `test_a_rule_about_the_caller_of_revert_adds_its_seats[a-named-client]`: `requesterClient == "svc-payments-ci"` adds 2; the client reverts | 1 seat | 3 seats |
| `test_a_rule_about_automated_requests_still_adds_its_seats_for_a_person` | passes (3) | passes (3): the worker's facts still count |
| `test_an_automation_account_is_decided_as_automated`: an operator with `cmapi-onboarding`, no employee ID | fails (no `automated` in the payload) | 1 seat; `:revert` 200 |
| `test_a_job_queued_before_807_keeps_the_earlier_reading` | passes (1 seat) | passes (1 seat, no `starterApprovalFacts`) |
| `test_a_job_queued_by_807_reads_automated_from_the_callers_kind[a-person]` / `[a-client]` | 1 / 1 | 3 / 1 |
| `test_the_inverse_opens_under_require_on_behalf_of` (a person, a client, an automation account) | the job fails: `on-behalf-of-required` | the inverse opens for jane |
| `test_a_job_queued_before_807_opens_under_require_on_behalf_of` | the job fails | opens |
| `test_a_person_without_an_employee_id_cannot_revert` | 200, queued | 422 `identity-incomplete`, nothing queued |
| `test_without_require_employee_id_a_person_without_one_can_revert` | passes | passes |

Also run after the fix, one file at a time: `test_revert_initiator_807.py` 9 passed, `test_revert_inverse_policy.py` 10,
`test_revert_hardening.py` 4, and the other files that call `:revert` (the PR body lists them with their counts).

Not tested: a real Keycloak, Argo CD or Git host (the service suite's fakes), and CRC.

## The coordinator's ruling (2026-12-02)

Reviewer 1: Codex, gpt-6.2-astra xhigh (two Low items, no fix; no test run, its sandbox refused `sysctl`). Reviewer 2: Fable 5.2
(`r2-report.md`): no High, Medium or security defect; no source change. Its `final.diff` adds to `test_revert_plan_815_816.py`
three cases and one assertion: a person's restore is not auto-approved with nobody (the worst case of #815, which no test held),
a #807-era job keeps a rule about its named client, and the 422 writes no event or audit row. The coordinator applied it with
`patch -p1 -F0` and found the file byte-identical to reviewer 2's (`cmp`). Reviewer 2 also probed `ApprovalRules.decide` over
264,000 rule files and payloads: 0 cases need less than either side. Filed: #831 (the beyond-tier summary, Low, pre-existing);
two items added to #823 (the caller's `employee_id` is not kept; the README's "never the requester" has one exception).
Reviewer 2's runs: `test_revert_plan_815_816.py` 16 passed (head 13), `test_revert_initiator_807.py` 9,
`test_revert_inverse_policy.py` 10, `test_revert_hardening.py` 4, `test_client_owners_789.py` 18.
