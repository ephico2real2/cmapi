# #858 and #861: a merge that may have happened never releases the lock before a read says what happened

Part of #19. #858 was found by reviewer 1 (Codex) on PR #844 and measured by reviewer 2 (Fable) with probe f3
(`review-844/r2-probes/test_r2_probes_844.py`); it predates #844. #861 was found by the implementer while reading
`routers/requests.py` for this fix: the same harm, by a person's `:cancel`. The implementer (Opus 5.5, high) wrote this
record and every commit of the change on 2026-12-02, from `origin/main` at `fb823b4a`.

## The defects

**#858.** The merge job (`jobs/merge.py`) PUTs the merge. When the host merges and its reply is lost, #834's read back of the
PR decides; when that read fails too, the attempt raises and the worker retries. The worker's retries are bounded by
`MAX_ATTEMPTS = 5` (`worker.py`). If every read of the PR fails until the fifth attempt (an outage that starts during the
merge and outlasts the job), `Worker._record_failure` ended the request as for any job out of attempts:

- before an apply (argocd mode, and every delete): `failed`, the lock released, `git_cleanup` queued, which deletes the
  branch, while `main` holds the change. A `:retry` then plans against a `main` that already holds it (reviewer 2: `superseded`);
- after an apply: `merge_failed`, the lock, the PR and the branch kept, and `:retry` adopts the merge. This was already right.

**#861.** In the same window the attempt that merged has rolled back, so the request still reads `pr_open`. `:cancel`
refused only after `apply_started` (`routers/requests.py`), so it was accepted: `cancelled`, the lock released, and the
cleanup deleted the branch of a merged PR. The comment above the merge's row lock ("a :cancel takes the same lock, so it
waits for the merge and is then refused") held only when the attempt committed.

## Sources (read 2026-12-02)

Bernstein, Hadzilacos and Goodman, *Concurrency Control and Recovery in Database Systems*, chapter 7, "Distributed
Recovery", section 7.3 "Atomic Commitment", page 225 (Microsoft Research's copy,
https://www.microsoft.com/en-us/research/wp-content/uploads/2016/05/chapter7.pdf, a scan, read page by page):

- "A very important consequence of AC3 is that each process can unilaterally decide Abort at any time, if it has not yet
  voted Yes. On the other hand, after voting Yes a process cannot take unilateral action."
- "The period between the moment a process votes Yes and the moment it has received sufficient information to know what the
  decision will be is called the *uncertainty period* for that process. [...] During this period the process does not know
  whether it will eventually decide Commit or Abort, nor can it unilaterally decide Abort."
- Scenario I: "p cannot reach a decision until after the communication failure has been repaired." Then: "When a process
  must await the repair of failures before proceeding, we say that it is *blocked*. [...] A transaction may remain
  unterminated, uselessly consuming resources (such as holding locks), for arbitrarily long at the blocked process's site."
- Scenario II: when it recovers, "it cannot reach a decision on its own. It must communicate with other processes to find
  out what the decision was."

PostgreSQL documentation, current version, `PREPARE TRANSACTION`, https://www.postgresql.org/docs/current/sql-prepare-transaction.html: a transaction in
doubt "continues to hold whatever locks it held", and its `COMMIT PREPARED` or `ROLLBACK PREPARED` "can be issued from any
session, not only the one that executed the original transaction".

GitHub REST API, version 2022-11-28, https://docs.github.com/en/rest/pulls/pulls?apiVersion=2022-11-28: "Check if a pull
request has been merged": "The HTTP status of the response indicates whether or not the pull request has been merged";
204 "Response if pull request has been merged". "Merge a pull request": 405 "Method Not Allowed if merge cannot be
performed". "Get a pull request" returns `merged` (boolean, required) and `state` (`open`, `closed`). The PR read back is
the documented answer, as #834's record already says.

Malcolm Featonby, "Making retries safe with idempotent APIs", Amazon Builders' Library,
https://aws.amazon.com/builders-library/making-retries-safe-with-idempotent-APIs/: after "the provisioning process
receives no response", "It's not clear whether the singleton workload is running or not."

"Timeouts, retries, and backoff with jitter", by Marc (`@mbrooker`), AWS Builder Center (2019),
https://builder.aws.com/content/3EumjoZascWd1oZiEgL8ORlv3qE/timeouts-retries-and-backoff-with-jitter: "To avoid retrying for
too long, implementations typically cap their backoff to a maximum value."

cmapi's design, docs/01 "Request lifecycle":

- "Git cannot bypass cmapi. [...] Once a change is applied and not yet merged (applied, merge\_failed), no event can cancel,
  fail or supersede the request, so the namespace's lock holds while the cluster is ahead of `main`."
- The state table: pr\_open "Moves to applied (apply mode), merged, failed, superseded, cancelled (until an apply starts),
  sync\_failed (an apply that did not finish)", and holds the lock. merge\_failed is "Applied, and the merge did not
  happen", and moves only to merged. failed: "The PR could not be opened after 5 attempts with backoff, CI failed, or
  someone closed the PR".
- The figure: "merge refused, or 5 attempts --> merge\_failed (lock); :retry merges".

docs/02, "Git delivery", the same figure, and the apply sequence: "refused at 11 or 12, or 5 attempts: merge\_failed, PR and
branch kept, lock held, :retry". The worker jobs table: merge "adopts a merge the host already made; merge\_failed after an
apply".

## Decision: the merge PUT is cmapi's "vote Yes"; from then on only a read ends the request

cmapi and the Git host are the two processes of the textbook's atomic commitment. Before the merge PUT, cmapi can still
decide Abort on its own: fail the request, or let a person cancel it. Once the PUT is sent, the host decides, and until a
read of the PR says what it decided cmapi is uncertain: it "cannot take unilateral action", and it must "communicate with
other processes to find out what the decision was". Blocking costs "holding locks", which is here exactly the guarantee
docs/01 asks for while `main` may hold a change. So:

1. **`merge_started` before the PUT** (`jobs/delivery.py` `mark_merge_started`, called from `jobs/merge.py`). Before an
   apply, the merge job commits a `merge_started` event, with the head, in its own transaction under the request's row lock,
   after its fence and before its own session takes the lock for the PUT. It outlives an attempt that rolls back, as
   `apply_started` does before an apply's first write (Fable 1.4). A `:cancel` that won the lock first is seen there, and
   nothing merges. A retry of the same head adds no second event.
2. **The worker never fails a request after `merge_started` without a read** (`Worker._record_failure`). When the merge job's
   attempts run out and the request is `pr_open` with `merge_started`, it stays `pr_open`: the lock, the PR and the branch
   kept, a `merge_unconfirmed` event, and a `merge_recheck` job, pinned to the same head, after `RECHECK_SECONDS`.
3. **`merge_recheck` is the read, and only the read** (`jobs/merge.py`). It sends no merge. Merged: the same handling as the
   merge job's own read (`_finished`): a merge the default branch holds is adopted (the post-merge check, `merged`, then
   `watch_sync`), a merge into another base is never adopted (#818). Closed: `failed`, nothing merged. Open: the merge did not
   happen, and the request fails with the reason on the PR, as a merge job out of attempts always did. A read that fails is
   retried with the worker's backoff; out of attempts, the worker queues the next `merge_recheck`. So the request waits for as
   long as the host cannot be read, the CmapiGitUnavailable alert firing for the outage meanwhile, and once a read answers it
   ends as before #858, with no more PUTs than before: one merge job, five attempts.
4. **`:cancel` is refused after `merge_started`** (#861), with 409 `invalid-transition`, as after `apply_started`.
5. **After an apply nothing changes**: `merge_failed`, which docs/01 already documents with the lock, the PR and the branch
   kept, and `:retry` adopts the merge (`test_7_2_c`, and the apply-mode tests below).
3. **`:cancel` is refused after `merge_started`** (#861), with 409 `invalid-transition`, as after `apply_started`.
4. **After an apply nothing changes**: `merge_failed`, which docs/01 already documents with the lock, the PR and the branch
   kept, and `:retry` adopts the merge (`test_7_2_c`, and the apply-mode tests below).

`RECHECK_SECONDS` is the worker's longest backoff step, 405 seconds: the outage has outlasted the whole ladder, and the ladder
is already capped there ("Timeouts, retries, and backoff with jitter").

What it rests on in docs/01, unchanged: `pr_open` holds the lock and moves to `merged`, so a request that waits in `pr_open`
and is then adopted takes only documented transitions. docs/01 lists `failed` for a PR that "could not be opened after 5
attempts", never for a merge whose outcome is unknown; and `cancelled` "until an apply starts", which this narrows to "until
an apply starts or a merge is sent". The decided rules hold: a merge into another base is never adopted (#818, `_finished`
unchanged), and nothing is rolled back (#286): no state change on the cluster or in Git is undone, the request only waits.

What changed in the observable behaviour, and only there:

- argocd mode, and every delete: a merge job out of attempts after its PUT leaves the request `pr_open` until a read: adopted
  when the host merged, `failed` as before when the PR is open or closed. #838's bound holds: one merge job, five PUTs
  (`test_a_merge_in_progress_that_never_ends_stops_after_five_attempts`, unchanged, passes).
- `:cancel` of a `pr_open` request after its merge PUT answers 409.
- A merge job out of attempts before any PUT (the host down at the first read, nothing sent) is `failed` as before
  (`test_a_host_down_before_any_merge_was_sent_still_fails_the_request`), and a `:cancel` before the merge job runs is
  accepted as before (`test_a_cancel_before_the_merge_job_runs_still_cancels`).

### Options rejected

- **Reuse `merge_failed` before an apply** (the brief's second option). docs/01 defines merge\_failed as "Applied, and the
  merge did not happen", and its alert `CmapiMergeFailed` as the cluster ahead of `main`; neither holds in argocd mode, where
  nothing is applied before the merge. It needs a new `(pr_open, merge_failed)` transition, which docs/01's state table does
  not have, and it waits for a person's `:retry` where a read settles the case by itself.
- **`sync_failed` through the existing `(pr_open, sync_timeout)`.** docs/01 gives that edge to "an apply that did not finish";
  `:retry` from `sync_failed` with no merge sha queues an apply, and `:revert` is offered. A third meaning for that state.
- **A new state** (`merge_unconfirmed`). The brief prefers an existing state, and `pr_open` already holds the lock and moves
  to `merged`: what was missing was a mark that survives the rollback, not a state.
- **Carry the doubt in the job** (an exception type, or a flag the worker writes on the job's payload). A later attempt that
  fails at its first read cannot tell that an earlier attempt sent the PUT, and a flag written after the attempt races a
  `:cancel` waiting on the row lock. The event committed before the PUT is the only mark both the worker and `:cancel` can
  trust, the same reasoning as `apply_started`.
- **A new merge job as the re-check** (this change's first version, measured and retracted). It read the PR first and, finding
  it open, merged again with five fresh attempts: a host that keeps answering "Merge already in progress" got five more PUTs
  every cycle, with no end. `test_a_merge_in_progress_that_never_ends_stops_after_five_attempts[argocd-failed]` (#838's
  bound) failed on it. A read-only `merge_recheck` keeps the bound and still ends the doubt only by a read.

## Tests

`cmapi/tests/service/test_merge_unconfirmed_858.py`, 12 tests, on StubGitHub over a real bare repository and the real worker
loop (`drive`). The merge PUT is intercepted at the HTTP client, as reviewer 2's probe f3 does: attempts before `on` answer
502 with nothing merged, attempt `on` merges on the host and answers 502, and from then on `GET /pulls/{n}` fails.

| Test | What it shows |
|---|---|
| f3 (5, always) and (1, always), apply and argocd | after 12 jobs: `merge_failed` (apply) or `pr_open` (argocd), never `failed`; one merge, `main` holding the plan; the branch at its head; the lock held; `:cancel` 409. argocd: `merge_started`, `merge_unconfirmed`, no `pr_failed`, a `merge_recheck` queued with the head, no merge and no cleanup queued. Then the host answers: argocd adopts it with no `:retry`, apply after `:retry`; one merge, no second PUT, "adopted"; `merged` (argocd; Argo CD is not in this world) or `synced` (apply) |
| f3 (5, once), apply and argocd | the last attempt's read back fails once: argocd adopts it with the next read, apply after `:retry` |
| a merge that never happened | five PUTs, nothing merged: one `merge_recheck` finds the PR open, `failed`, the PR closed and the branch deleted, no sixth PUT |
| a cancel after a merge whose answer was lost | after one merge attempt: 409, `pr_open`, the branch and the lock kept (#861) |
| a host down before any merge was sent | five failed reads of the PR and no PUT: `failed` as before, no `merge_started` |
| a cancel before the merge job runs | accepted as before; the merge job then merges nothing |
| one `merge_started` per head | five attempts at one head write it once |
| `RECHECK_SECONDS` | the longest backoff step |

| Run | Result |
|---|---|
| `test_merge_unconfirmed_858.py` before the fix: the production code of `fb823b4a` (`origin/main`) with this file | 7 failed, 5 passed |
| the same on the fix (`ab53a574`) | 12 passed |
| `test_merge_readback_834_836.py`, `test_pr_base_changed_818.py`, `test_flow.py`, `test_review_e_recovery.py`, `test_delivery_states_review.py` | 28, 13, 20, 23 and 10 passed |
| `test_git_layer.py`, `test_review_288_f7.py`, `test_review_a_concurrency.py`, `test_review_i_crosscheck.py`, `test_third_pass_fixes.py`, `test_pr40_convergence.py`, `test_second_pass_converged.py`, `test_third_pass_converged.py`, `test_git_webhook_783.py`, `test_api_samples.py` | 89, 1, 13, 12, 31, 9, 17, 18, 20 and 3 passed |

Before the fix, each failure was the defect or the missing mechanism: `failed` where `pr_open` was due, for (5, always) and
(1, always) in argocd mode (#858); `failed` where the next read adopts the merge, for (5, once) in argocd mode; `:cancel`
answered 200 (#861); no `merge_started` event; no `RECHECK_SECONDS`. The merge that never happened also ended `failed`
before the fix, without the read: the test fails there on the missing `merge_recheck`, not on the outcome. The five that
passed before are the ones whose behaviour this change keeps: the three apply-mode cases (`merge_failed`, then `:retry`
adopts), a host down before any merge was sent (`failed`), and a cancel before the merge job runs (`cancelled`).

The first version of this change re-checked with a new merge job; `test_merge_readback_834_836.py` measured it at 1 failed,
27 passed (#838's bound, see "Options rejected"), and the read-only `merge_recheck` replaced it before the commit.

Each file ran alone against PostgreSQL 16 on `127.0.0.1:55432`, on the Mac, with no cluster, the one-minute load under 16.
Not tested: a real GitHub or Gitea host, kind, CRC, two workers racing a `:cancel` against a merge attempt in real time (the
test cancels between attempts, where the rolled-back attempt leaves the request), and the full suite, which CI runs.
docs/02 is a live document and is not edited here: its worker jobs table has no row for `merge_recheck` yet.
