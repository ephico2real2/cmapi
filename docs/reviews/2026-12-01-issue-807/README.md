# #807: the person who asks for a revert is the submitter of the inverse request

Part of story #19, and of #18 for the client owners. The implementer was Opus 5.5 at `high`, and wrote every commit of the
pull request. This record holds the decision, its sources, and the options that were not taken. docs/01 is not changed: its
"the revert is a new request through the same approval rules" stays the design, and this record says how cmapi reads it.

## What was wrong

`POST /api/v1/requests/{id}:revert` needs `requests:retry`. It queued the job `open_revert` with the caller's display name
only (`payload={"by": who.username}`). The job built the new request's requester from the original row's `requester_sub`
alone (`jobs/open_pr.py`, before this change lines 143-146). So the request that the revert opens named the original
requester and no one else. Under a rule with `selfApproval: false`:

- a person with `requests:retry` and a seat in the approving group called `:revert` and then approved the inverse alone;
- a service client that called `:revert` lost its owners (`identity.clientOwners`, #789), so its owner could approve.

Found by reviewer 1 (Codex) on PR #801 and rated Medium, security, by reviewer 2 (Fable), who measured that the inverse held
neither the initiator nor any owners (`review-801/r2-report.md`, finding 2). It predates #801 and needs no service client.

## The question

docs/01 leaves it open: is the person who asks for a revert a party to the inverse request, so that under
`selfApproval: false` they may not approve it? The state table says only "reverted: :revert on a sync_failed request; the
revert is a new request through the same approval rules" (docs/01, the request states), and "Approval of record" says the
approver is "not the requester, not the person who started the operation, and not an owner of the svc client that asked".

## Sources

| Source | What it says | Read |
|---|---|---|
| NIST SP 800-53 Rev. 5.2.0, AC-5 Separation of Duties, OSCAL catalog <https://raw.githubusercontent.com/usnistgov/oscal-content/main/nist.gov/SP800-53/rev5/json/NIST_SP-800-53_rev5_catalog.json> (catalog version 5.2.0, last modified 2026-10-22) | Control: "Identify and document [duties of individuals]; and Define system access authorizations to support separation of duties." Discussion: "Separation of duties addresses the potential for abuse of authorized privileges and helps to reduce the risk of malevolent activity without collusion. Separation of duties includes dividing mission or business functions and support functions among different individuals or roles" | 2026-12-01 |
| The same catalog, CM-5(4) Dual Authorization | "Enforce dual authorization for implementing changes to [organization-defined system components and system-level information]." Discussion: "Organizations employ dual authorization to help ensure that any changes to selected system components and information cannot occur unless two qualified individuals approve and implement such changes." | 2026-12-01 |
| RFC 8693, section 1.1, <https://www.rfc-editor.org/rfc/rfc8693.txt> | "With delegation semantics, principal A still has its own identity separate from B, and it is explicitly understood that while B may have delegated some of its rights to A, any actions taken are being taken by A representing B." And: "When a principal is acting directly on its own behalf, for example, neither delegation nor impersonation are in play." | 2026-12-01 |
| GitHub Docs, "Reverting a pull request", <https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/incorporating-changes-from-a-pull-request/reverting-a-pull-request> | "Reverting a merged pull request creates a new pull request that reverts the original merge commit." "You must have write permissions in the repository." The page does not say whose pull request the new one is | 2026-12-01 |
| GitHub Docs, "Approving a pull request with required reviews", <https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/reviewing-changes-in-pull-requests/approving-a-pull-request-with-required-reviews> | "Pull request authors cannot approve their own pull requests." | 2026-12-01 |
| GitHub Docs, "About protected branches", <https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches> | With "Require approval of the most recent reviewable push": "the most recent reviewable push must be approved by someone other than the person who pushed it" | 2026-12-01 |
| cmapi, `ApprovalRules.decide` (`cmapi/src/cmapi/core/approvals.py`) | A delegated request "must satisfy both, so delegation never lowers what the starter's own request needs (RFC 8693, section 1.1: the delegate acts with rights the starter delegated, no more)" | in the repository |

## Decision

**The caller of `:revert` is the submitter of the inverse request.** The original requester stays its requester, the person
the request is for. Under `selfApproval: false` the ledger refuses both, and the owners of the caller's service client.

1. `:revert` records the authenticated caller in the job: `initiator: {sub, username, kind, clientId}`, beside `by`
   (`revert_payload`, `core/identity/checks.py`). When the caller is a service client with an entry in
   `identity.clientOwners`, its owners are resolved then and carried as `clientOwners` (`Pipeline.with_client_owners`), as
   when a client files a request (#789's decision 2: a later change of the setting moves no one).
2. `open_revert` builds the inverse's requester from it (`with_initiator`): the record holds `submittedBy`, `submittedBySub`
   and, for a client, `submittedByClient` and `clientOwners` (`Requester.record`). `RequestRepo.ledger` already reads these
   keys, so the ledger is unchanged: under `selfApproval: false` it refuses `submittedBySub` and the owners; under
   `selfApproval: true` it clears both, as before.
3. A requester who reverts their own request is the requester only, as when they file one: no submitter is recorded.
4. A job queued before this version holds only `by`. It runs as before: the original requester alone. These jobs are few
   (an `open_revert` runs within seconds of `:revert`), and the job cannot know who sent it.
5. A client with an entry whose owners cannot be read is refused at `:revert` with 503 `idp-unavailable`, and nothing is
   queued: an owner is never dropped (#789). A person's `:revert` reads no directory.
6. The refusal's detail names the submitter: "The submitter, the operation starter or a client owner cannot approve" (or
   "reject"). It said "The operation starter or client owner", which did not fit a tool that files for a person either.
7. One revert is queued for a request at a time, and its job names one submitter. While it is queued, the same caller asking
   again gets the first call's answer (200) and nothing more is recorded. Any other caller, and every caller while a job from
   before this version is queued, is refused with 409 `invalid-transition`, "A revert of ... is already queued". Before the
   review a second caller got 200 with a `revert_requested` event and an audit row of their own, while the new request held
   the first caller alone. RFC 9110, section 15.5.10 (<https://www.rfc-editor.org/rfc/rfc9110.txt>, read 2026-12-01): "The
   409 (Conflict) status code indicates that the request could not be completed due to a conflict with the current state of
   the target resource." It is also the answer the second caller gets once the job has run (the request is `reverted`).

### Why

- **AC-5.** The control asks for "dividing mission or business functions ... among different individuals". The function is a
  change to a namespace: one person asks for it, another approves it. A revert is such a change: "a new request through the
  same approval rules" (docs/01), with its own plan, its own approvals and its own pull request. When the person who asks for
  it may approve it, one individual holds both functions, which is what `selfApproval: false` exists to prevent. CM-5(4) says
  the same of changes in general: they "cannot occur unless two qualified individuals approve and implement such changes".
- **The industry's form of the same rule.** GitHub opens a revert as a new pull request, and its required reviews exclude
  the pull request's author and, with the push rule on, the person who pushed last. Both are the person who started the
  change, not only the person who first wrote the code.
- **RFC 8693, as cmapi already applies it.** The caller of `:revert` is not jane's delegate: jane did not ask for the revert.
  The caller acts "directly on its own behalf", with its own permission (`requests:retry`), and the request it starts is for
  jane's namespace. So it is a party with "its own identity separate from" jane, which is what `submittedBySub` records for a
  tool that files for a person. `ApprovalRules.decide` and #789's `starterClientOwners` follow the rule that a second party on
  a request lowers no check. Leaving the caller out lowered one.

### Options not taken

| Option | Why not |
|---|---|
| Keep today's reading: the inverse names the original requester only | It is the defect. One person with `requests:retry` and an approving seat changes an environment that forbids self-approval |
| Make the caller the requester of the inverse | It loses who the namespace's change is for. The requester is the person the request is for (docs/14, "Who a request is from"); the Namespace keeps `cmapi.net/requested-by-user` of the original, and `:cancel` by the requester would move to the caller. The submitter field exists for this case |
| Resolve the client's owners in the job, not at `:revert` | The owners would be the ones of the moment the worker runs, not of the moment the client asked, and a directory outage would fail the job after the caller had an answer of 200. Taken at `:revert`, they follow #789's rule and a 503 tells the caller at once |
| Carry the whole identity (`Identity.record()`) in the job | The job needs only the stable identifiers. Names, email and employee ID would be copied into the jobs table for nothing |
| Also refuse the original request's submitter and its client owners on the inverse | They did not ask for the revert. The original's rule refused them on the original; on the inverse the parties are the requester and the caller of `:revert` |
| Refuse every old job (queued before this version) | It would leave a `sync_failed` request with a queued revert that never runs. The window is the seconds between `:revert` and the worker, during a rollout |
| A new job kind for a job that names its initiator, and a migration `0016` that keeps one pending revert across both kinds (reviewer 1 on PR #810) | It closes one window: an `open_revert` that the new API queues while the worker of the release before still runs, which opens the new request for the original requester alone. `cmapi-api` and `cmapi-worker` are two Deployments of one image in the same sync wave (`deploy/manifests/components/cmapi/20-api.yaml`, `30-worker.yaml`), so the window is the rollout of the release that brings this change, once, and inside it a revert is handled as every revert was before. The cost is a schema revision, a second kind for every later reader of the queue, and a job that an old worker cannot run: it fails it at each attempt (`no handler for job kind`). Not taken; the window is stated here instead |
| Record a second caller as a second submitter | The record and the ledger hold one submitter (`submittedBySub`). The second caller is told that the revert is queued and stays free to approve it, which is what two people asking for one revert should lead to |

## Proof

`cmapi/tests/service/test_revert_initiator_807.py`, against PostgreSQL 16 on `127.0.0.1:55432` (macOS, no cluster). The
outputs before and after are in the implementer's notes; the PR body has the counts.

| Test | Before the fix | After |
|---|---|---|
| `test_the_person_who_reverts_cannot_approve_the_inverse`: jane's request synced, then `sync_failed`; amy (`cmapi-operator`, `cmapi-approver`, approver-platform) reverts; amy's `:approve` of the inverse | 200, approved | 409 `self-approval`; lee approves, 200 |
| `test_a_requester_who_reverts_their_own_request_is_the_requester_only`: jane, an operator, reverts her own request | passes (written after the first before run; no second party either way) | passes: no `submittedBy`, and "Requesters cannot approve" |
| `test_an_owner_of_the_client_that_reverts_cannot_approve_the_inverse` (by username and by group) | 200 | 409; the snapshot is the one of `:revert`'s time |
| `test_a_client_whose_owners_cannot_be_read_cannot_revert` | 200, queued | 503 `idp-unavailable`, nothing queued |
| `test_self_approval_true_still_lets_the_initiator_approve` | fails before the approval (no `submittedBySub` stored) | 200 for the initiator and for a client owner |
| `test_a_job_queued_before_this_version_still_runs_as_before` | passes | passes: the earlier reading, amy's 200 |

Not tested: a real Keycloak, Argo CD or Git host (the service suite's fakes), and CRC.

## The coordinator's ruling (2026-12-01)

Reviewer 1: Codex, gpt-6.2-astra xhigh (four Medium findings; no test run, its sandbox refused `sysctl`). Reviewer 2: Fable 5.2
(`r2-report.md`). The coordinator read the production hunk of `final.diff` (`:revert` queues first; a revert already queued
answers the same caller as before and refuses anyone else with 409 `invalid-transition`), applied it with `patch -p1 -F0` and
found the four files byte-identical to reviewer 2's tree (`cmp`).

| Finding | Ruling |
|---|---|
| R1 1: two callers revert the same request and both get 200 | Accepted, narrowed (decision 7): the unique index `uq_jobs_pending` decides the race; no row lock and no extra read |
| R1 2: an older worker drops the initiator; a new job kind and migration 0016 | Rejected: the window is the one rollout that ships this change, inside which a revert runs as before (Options not taken) |
| R1 3: the inverse is planned with `automated: true` and no client | Pre-existing (`jobs/open_pr.py:115-118,143`, on main before this PR): filed #815 (Medium, security), started at once |
| R1 4: `open_revert` fails under `requireOnBehalfOf: true` | Pre-existing (`jobs/open_pr.py:145-147`): filed #816 (Medium) |
| R2: three Low items | Filed #817 |

Reviewer 2's runs: `test_revert_initiator_807.py` 9 passed (head's route: 2 failed), `test_client_owners_789.py` 18,
`test_revert_inverse_policy.py` 10, `test_revert_hardening.py` 4, and the 15 other files that call `:revert` passed.
