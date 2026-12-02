# #834 and #836: a merge that the host or a person already made is adopted, never counted as a failure

Part of #19. Found by the review of #830 (`docs/reviews/2026-12-02-issue-818/README.md`, "The coordinator's ruling"): #834 by
reviewer 1 (Codex, finding 2) and measured by reviewer 2 (Fable, item A, probes `f2_*`); #836 by reviewer 1 (finding 7) and
measured by reviewer 2 (item F, probes `f7_*`). Both predate #830. The implementer (Opus 5.5, high) wrote this record and every
commit of the change on 2026-12-02. It started on the branch of #830 (`fix/818-pr-base-changed`), which changes the same
files, and merged `origin/main` once #830 landed (`be723fab`).

## The defects

**#834.** The merge job (`jobs/merge.py`) PUTs the merge, and an error of that call (a timeout, a 5xx after the merge) raised
out of the job. The worker retried it, and the retry's first read of the PR found the merge and adopted it
(`test_7_2_f_the_host_merged_and_the_answer_was_lost_the_merge_is_adopted`). Two routes skipped that read:

1. The last attempt. After five attempts the worker ends the job (`worker.py` `_record_failure`): `applied` becomes
   `merge_failed`, and `pr_open` (argocd) becomes `failed`, while `main` holds the change.
2. A new PR that replaces a closed one. After an apply, a PR closed by a person, or merged into another base (#818), is
   replaced by a new PR from the same branch (`_reopen`, Fable 1.3), and the same job then merged it. The new PR's number was
   written to the row in the job's transaction. A lost reply rolled the transaction back, so the retry read the old PR, opened
   a third one, and its merge check found `main` already holding the plan: `merge_failed` on PR 3, three PRs, one merge
   (reviewer 2, probe `f2_closed_after_apply_reply_lost`, on main and on #830's head alike).

**#836.** A person merges cmapi's PR into `main` by hand while `pr_checks` or `merge` runs, after its first read of the PR. The
merge check then finds `main` already holding the plan, and the merge itself is refused because the PR is merged. Nothing read
the PR again: `superseded` at `pr_checks`, `superseded` at the merge check of `merge`, `failed` at the merge (reviewer 2, probe
`f7_competing_hand_merge`, three placements, on main and on #830's head alike). The apply job already read the PR again at its
refusals (#448, `_adopt_merged`).

## Sources (read 2026-12-02)

GitHub REST API, version 2022-11-28, "Merge a pull request", https://docs.github.com/en/rest/pulls/pulls?apiVersion=2022-11-28:

- "Merges a pull request into the base branch."
- 405: "Method Not Allowed if merge cannot be performed".
- 409: "Conflict if sha was provided and pull request head did not match".
- The page gives no status or message for a PR that is merged already. A merged PR is one whose merge "cannot be performed",
  so 405 is the documented class; its text is not documented, and cmapi does not decide from it.
- "Check if a pull request has been merged": 204 "Response if pull request has been merged", 404 "Not Found if pull request
  has not been merged". The PR's own state is the documented answer to "did it merge".

Gitea `release/v1.25`, https://github.com/go-gitea/gitea/blob/release/v1.25/:

- `routers/api/v1/repo/pull.go`, `MergePullRequest`: `} else if errors.Is(err, pull_service.ErrHasMerged) {` then
  `ctx.APIError(http.StatusMethodNotAllowed, "The PR is already merged")`; and `if errors.Is(err, pull_service.ErrIsClosed) {`
  then `ctx.APIErrorNotFound()`.
- `services/pull/check.go`, `CheckPullMergeable`: `if pr.HasMerged { return ErrHasMerged }` comes before
  `} else if pr.Issue.IsClosed { return ErrIsClosed }`. A merged PR answers 405, a closed one 404.
- cmapi's `GiteaProvider.merge` raises `GitUnavailable` for any answer other than 200, so on Gitea both are errors, not
  refusals.

Trunk, "GitHub API failures", https://docs.trunk.io/merge-queue/reference/github-api-failures (a third party; GitHub does not
document this message): 405 "Merge already in progress": "GitHub considers a merge of this PR underway. The PR may have merged
anyway, so check the base branch's commit history for your PR's commit before re-submitting."

GitHub changelog, 2026-09-30, "GitHub async merge API generally available",
https://github.blog/changelog/2026-09-30-github-async-merge-api-generally-available: the async API is "now the recommended path
for programmatically merging pull requests"; the post does not change the synchronous `PUT .../merge` that cmapi calls.
Moving to it is not part of this fix.

## Decision: the PR's state decides, read back before a failure or a refusal counts

Neither host's answer to the merge says that nothing merged: GitHub's 405 is "merge cannot be performed", a merged PR
included; Gitea's 405 says "already merged" and cmapi's Gitea adapter cannot tell it from an outage; a lost reply carries no
answer at all. The PR's state is what both hosts document as the answer. So:

1. **The merge job reads the PR back** (`jobs/delivery.py` `merged_meanwhile`) when the merge check refuses, and when the merge
   PUT raises anything (a refusal, a 405, a 5xx, a timeout). A PR the host reports merged goes to the same handling as a PR the
   job's first read finds merged (`_finished`): a merge the default branch holds is adopted through `_merged` (the post-merge
   check, then `merged`, and `synced` after an apply); a merge into another base is never adopted (#818). A PR not merged
   leaves the refusal or the error as it was. A read back that fails raises, and the retry reads the PR first.
2. **`pr_checks` reads the PR back when its merge check refuses**, and a merged PR goes to the hand-merge handling it already had
   for its first read (`_hand_merge`). Its other refusals do not follow from a merge, by reading the code (the tests race the
   merge check only): the branch head falls back to the approved head when a merge deleted the branch, and `main`'s folder is
   read only as the validators' previous state.
3. **The new PR that replaces a closed one commits before its merge.** `_finished` opens it, ends the job and queues the next
   merge job, which reads the new PR first. A lost reply then rolls back only that attempt, and the row still names the new PR.
   The new PR's merge also gets its own five attempts.
4. **GitHub's 405 "Merge already in progress" is transient** (`GitHubProvider.merge`, #838): a retry after a lost reply can
   reach GitHub while its first merge still runs, and a non-transient refusal before an apply closes the PR. The read back
   covers a merge that has finished; this covers one still running. The text is not GitHub's documented contract, so the
   source is Trunk's page; a wrong match only waits with the worker's backoff, which ends in `merge_failed` as before.

Rejected: **reviewer 1's `replacement` flag** (`review-830/codex-fix.diff`, `_finished_pr`), which ends a replacement PR closed
again in `merge_failed` and commits the new PR through `jobs.retry(job, ..., 0)`. A person closing the new PR is the same case as
closing the first, and Fable 1.3 opens a new PR for it; the retry keeps the old job's spent attempts. A new job keeps the
behaviour and gives the new PR its own attempts.

Rejected: **reviewer 1's read of the PR before every apply attempt** (the same diff, `apply.py`). Reviewer 2 measured that it
strands a started apply in `sync_failed` and adds a host call per apply poll (`r2-report.md`, finding 1); #830 ruled it out. The
apply job is unchanged here.

Rejected: **deciding from the 405's text.** GitHub documents no message for a merged PR, and Gitea's adapter does not surface
the status. The read back costs one call, only on a refusal or an error.

## What stays as it was

- #818: a PR merged into another base is never adopted; before an apply the request fails with the reason on the PR, after one
  a new PR opens into the default branch (`test_a_hand_merge_into_another_base_that_races_the_merge_is_never_adopted`).
- A merge the PUT made that the default branch does not hold is still retried, then `merge_failed` (#818). #837 item I, a base
  changed on the fifth attempt, stays Low and open.
- A PR that the read back finds open, or closed unmerged, keeps the refusal or the error exactly as before.

## Also changed here

- #839 (Low; the test doubles, which these tests need). StubGitHub (`tests/service/gitserver.py`) merged a PR that was merged
  or closed already, as a second merge commit; it now answers 405, as GitHub documents for a merge that "cannot be
  performed". Its `pr_state` failure mode, named in its comment, was never served; `GET /pulls/{n}` now serves it. FakeGit
  (`tests/service/conftest.py`) failed an `assert` on a merge of a merged PR; it now raises `NotMergeable`.
- #830's record, decision 3: the new PR into the default branch is "merged by the next merge job".
- `docs/13-crc-deployment.md`, "No branch protection": a hand merge into `main` is adopted also when it races a job.

## Tests

`cmapi/tests/service/test_merge_readback_834_836.py`, 18 tests: 13 on StubGitHub over a real bare repository and the real
worker loop, 2 on FakeGit with the real worker loop, 3 on the GitHub adapter with a stub transport.

| Test | What it shows |
|---|---|
| a reply lost on the last attempt, apply and argocd | four errors, then the host merges and the reply is lost: `synced` (apply) or `merged` (argocd), the merge read back ("adopted"), one merge, one PR |
| a reply lost on the new PR that replaces a closed one | `synced` on PR 2, two PRs, one merge (reviewer 2's `f2_closed_after_apply_reply_lost`) |
| the same after a merge into `release` | `synced` on PR 2 into `main`, PR 2's merge recorded, `pr_retargeted` for the merge into `release` (`f2_merged_elsewhere_reply_lost`) |
| the merge and its read back both fail | the retry reads PR 2, committed before its merge, and adopts it: `synced`, two PRs, one merge |
| a hand merge into `main` racing `pr_checks`' merge check, `merge`'s merge check, and `merge`'s PUT; apply and argocd | the person's merge adopted after one job, never `superseded`; `synced` in apply mode (reviewer 2's `f7_*`) |
| a hand merge into `release` racing the PUT, apply and argocd | never adopted (#818): `failed` with the reason on the PR before an apply; PR 2 into `main` and `synced` after one |
| FakeGit: a reply lost on the last attempt; a hand merge just before the PUT | `synced`, the merge adopted |
| the adapter: 405 "Merge already in progress", "Pull Request is not mergeable", a required check "is expected" | transient, not transient, transient (#838) |

| Run | Result |
|---|---|
| `test_merge_readback_834_836.py` before the fix: the production code of `722c0bdb` (#830's head) with this change's tests and test doubles | 16 failed, 2 passed (the two adapter cases already classified right) |
| the same after the fix, and again on the head with `origin/main` (`be723fab`) merged in | 18 passed, 18 passed |
| CI's service job on that head (run 46827887053) | 1 failed, 3925 passed: this file's merge-into-`release` test asserted that PR 2's merge sha differs from the merge into `release`; both merge commits had the same tree, parents, message and second, so the same sha. The assertion was wrong and is removed (#849); PR 2's merge being the one recorded stays asserted |
| `test_pr_base_changed_818.py`, `test_flow.py` (FakeGit), `test_review_e_recovery.py`, `test_delivery_states_review.py` | 13, 20, 23 and 10 passed |
| `test_git_layer.py` (StubGitHub, real Git) | 89 passed |
| `test_pr_base_812.py`, `test_reconcile_applied_813.py`, `test_review_288_f4.py`, `test_second_pass.py`, `test_git_webhook_783.py` | 12, 14, 1, 29 and 20 passed |
| `test_delete_whole_folder_616.py`, `test_non_utf8_review_647.py`, `test_non_utf8_names_626.py`, `test_gitea_review.py`, `test_delivery_states_db_review.py` | 33, 19, 17, 7 and 3 passed |

Before the fix, each failure was the defect: `merge_failed` or `failed` after the reply lost on the last attempt, `merge_failed`
on PR 3 after a replacement PR's lost reply, `superseded`, `superseded` and `merge_failed` or `failed` for the three race
placements, and `transient` False for "Merge already in progress". The argocd race into `release` ended `failed` before too, but
through the host's 405 and a close of the merged PR, without the reason on the PR.

Each file ran alone against PostgreSQL 16 on `127.0.0.1:55432`, on the Mac, with no cluster, the one-minute load under 16. The
regression files ran on the fix before `origin/main` was merged in; `origin/main` changed none of the files this change touches.
Not tested: a real GitHub or Gitea host, kind, CRC, and the full suite, which CI runs.

## The coordinator's ruling (2026-12-02)

Reviewer 1: Codex, gpt-6.2-astra xhigh (3 High, 3 Medium; no test run, its sandbox refused `sysctl`). Reviewer 2: Fable 5.2
(`r2-report.md`). The coordinator read both production hunks of `final.diff` (`GitHubProvider.merge`: a 200 without a readable
`sha` is `GitUnavailable`, so the read-back covers it; `_reopen` refuses the PR it was asked to replace, which ends a job chain
measured at 30 merge jobs in 30 worker turns), applied it with `patch -p1 -F0` and found the three files byte-identical to
reviewer 2's tree (`cmp`). None of reviewer 1's code is taken.

| R1 finding | Ruling |
|---|---|
| F1 (High): a bad 200 on the fifth attempt | Accepted, narrowed to Low, fixed in the adapter (also `{"sha": null}`) |
| F2 (High): a PR merged into `release` credited once it reaches main | Rejected: it is #835, decided; this PR made the rule consistent (before it, two of four placements already adopted) |
| F3 (High): retries exhaust with the PUT sent and the PR unreadable | Premise true, predates this PR (`worker.py:161`): filed as #858 (Medium), a state-machine decision |
| F4-F6 (Medium) | Low: filed in #859 with four more items |

Two sentences of this record say more than the code does: "never counted as a failure" holds only while a read-back succeeds
within the worker's five attempts (#858), and "raises anything" means the exceptions the job catches. Reviewer 2's runs:
`test_merge_readback_834_836.py` head 18, final 28 passed (8 new fail on head's code); `test_pr_base_changed_818.py` 13,
`test_flow.py` 20, `test_review_e_recovery.py` 23, `test_delivery_states_review.py` 10, `test_git_layer.py` 89 on head and final.
