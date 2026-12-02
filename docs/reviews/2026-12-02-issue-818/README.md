# Decision record: #818, a PR whose base is changed after cmapi opened it

Author: Opus 5.5 high (implementer). Found while fixing #812 (`docs/reviews/2026-12-01-issue-812/README.md`, "Filed, not fixed
here").

## The defect

#812 made `open_pr` open, or take up, only a PR into the default branch. After that, nothing read the base again:

- `PrStatus` (`core/ports.py`) had no base. `GitHubProvider.pr_status` and `GiteaProvider.pr_status` returned the state, the
  checks and the head.
- `GitHubProvider.merge` PUTs `/pulls/{n}/merge` with `sha`, `merge_method` and `commit_title`, and Gitea's merge POSTs `Do`,
  `head_commit_id` and the title. Neither names a base, so the merge lands on the base the PR has at that moment.
- `jobs/merge.py` `_merged` checks that the folder at the merge sha is the plan's. A merge into `release` has the plan's folder
  at its merge sha. After an apply the request became `synced` ("applied and confirmed by a read before the merge") while
  `main` never held the change. In argocd and gitops mode the request became `merged`, and `watch_sync` then waited on `main`.
- The hand-merge paths (`pr_checks` and `apply` finding `state == "merged"`) went through the same gate.

Measured before the fix: `tests/service/test_pr_base_changed_818.py` on the code of `origin/main` (ffe25b73), with the
base-aware test doubles of this change. 8 failed: in apply mode the request ended `synced` after a merge into `release`; in
argocd mode it ended `sync_failed` after a merge into `release`; a hand merge into `release` ended `sync_failed`; and
`PrStatus` had no `base`.

## Sources (fetched 2026-12-01)

GitHub REST API, version 2022-11-28, https://docs.github.com/en/rest/pulls/pulls?apiVersion=2022-11-28:

- Update a pull request, body `base`: "The name of the branch you want your changes pulled into. This should be an existing
  branch on the current repository." And: "You cannot update the base branch on a pull request to point to another
  repository."
- Merge a pull request, body: `commit_title` ("Title for the automatic commit message."), `commit_message`, `sha` ("SHA that
  pull request head must match to allow merge."), `merge_method`. No base. 409: "Conflict if sha was provided and pull
  request head did not match".
- Get a pull request: the response carries `base`, whose `ref` is required. Of `merge_commit_sha`: "Before merging a pull
  request, the merge_commit_sha attribute holds the SHA of the test merge commit"; after a merge it is the merge commit, the
  squashed commit "on the base branch", or the commit "the base branch was updated to".

GitHub, "Changing the base branch of a pull request",
https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/proposing-changes-to-your-work-with-pull-requests/changing-the-base-branch-of-a-pull-request:
"When you change the base branch of your pull request, some commits may be removed from the timeline. Review comments may
also become outdated".

GitHub, "Automatically merging a pull request",
https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/automatically-merging-a-pull-request:
"Auto-merge is disabled if someone without write permissions pushes new changes to the head branch or switches the base
branch." GitHub's own merge automation stops on a base switch; it does not switch the base back.

Gitea, `release/v1.25`:

- `routers/api/v1/repo/pull.go`, `EditPullRequest`: `if !pr.HasMerged && len(form.Base) != 0 && form.Base != pr.BaseBranch`
  then `pull_service.ChangeTargetBranch`. A base changes while the PR is not merged.
- `modules/structs/pull.go`, `EditPullRequestOption.Base`: "The new base branch for the pull request".
- `services/forms/repo_form.go`, `MergePullRequestForm`: `Do`, `MergeTitleField`, `MergeMessageField`, `MergeCommitID`,
  `HeadCommitID`, `ForceMerge`, `MergeWhenChecksSucceed`, `DeleteBranchAfterMerge`. No base.
- `services/convert/pull.go`: `Base: &api.PRBranchInfo{Name: pr.BaseBranch, Ref: pr.BaseBranch, ...}`.

## Decision: refuse, and check that the default branch holds every merge

Option (a) of the brief, with a check after the merge.

1. `PrStatus` carries `base`, the PR's base as the host reports it. Both adapters fill it on every read, open or finished.
2. An open PR whose base is not the default branch is never merged (`jobs/delivery.py` `retargeted`). It is read at each step
   that could lead to a merge:
   - `pr_checks`: the request is `failed`, the PR closed with the reason. Nothing applied or merged.
   - `apply`, once, just before `apply_started`: the same, with nothing applied. The read is made only when an apply is about
     to start, so a wait on the cluster makes no host call (`test_an_apply_that_waits_on_the_cluster_reads_no_pr`). A PR that
     this read finds merged goes through 3 before anything is applied (review of #830): a person can change the base and
     merge the PR there with its branch kept, and then the branch, its folder and the merge check all still pass.
   - `merge`: before an apply, `failed` and the PR closed. After one (argocd and gitops never get here after an apply; apply
     mode does), `merge_failed`: the PR and the branch are kept, the reason is on the PR, and `:retry` merges once a person
     sets the base back. This is F1: the cluster holds the change, so the request never becomes failed.
   A base the host does not report is refused too.
3. Every merge the host reports is checked against the default branch (`merged_elsewhere`): the default branch must hold the
   merge sha (`contains` on a fresh fetch). This covers a hand merge, the break-glass merge of docs/01 ("lets the platform
   team merge in cluster-configs while cmapi is down"), and the window between the merge job's read and its PUT: the merge
   pins only the head (`sha`), so a base changed in that window takes the merge.
   - The default branch holds it: adopted through `_merged`, as before. A merge into `release` that was then merged on into
     `main` counts, because `main` holds it.
   - The base is another branch: before an apply the request is `failed`, with the reason as a comment on the merged PR
     (`end_merged_elsewhere`); a merged PR cannot be closed. After an apply it is handled as a PR closed unmerged (Fable 1.3):
     a new PR from the same branch into the default branch, merged by the next merge job (by the same job before #834). After an `apply_started` that has not
     reached `applied`, it is `sync_failed`, as any refusal there.
   - The base is the default branch and the default branch does not hold the merge: `GitUnavailable`, retried with the
     worker's backoff. The host reports a merge into the default branch, so the read is behind it. After five attempts the
     worker's failure handling ends the request. In the window case the base read before the PUT was the default branch, so
     this is how the job finds out: the retry reads the PR again, sees it merged into `release`, and handles it as above.
4. The timeline records each case as `pr_retargeted`, with `base` (and `merge_sha` for a merge) in `detail` (docs/16).

Rejected: **(b) set the base back with PATCH, then check the head and the plan hash again before merging.** A person with
write access made the change on purpose; cmapi would undo it without asking and could fight a second change. GitHub's own
auto-merge reacts to a base switch by turning itself off, not by switching the base back. #812 left a person's PR as it was
for the same reason. And (b) still needs the check after the merge, because the PATCH and the merge are two calls.

Rejected: **the base alone after the merge, without `contains`.** Whether GitHub lets a merged PR's base be changed is not
documented; Gitea refuses it (`!pr.HasMerged`). The default branch holding the merge sha is the fact `synced` claims, so it is
what the gate reads. The base only names where the merge went.

Not measured: whether GitHub's Git read can lag its merge answer. If it does, the retry in 3 covers it. No GitHub repository was
used; every result is from StubGitHub over a real bare repository on the Mac.

## Also changed here

- `GiteaProvider.merge`, with no `merge_commit_sha` in the PR, returned the default branch's head. After a merge into another
  base that would read as a merge `main` holds. It now returns the head of the PR's base.
- #827 item 3 (Low): StubGitHub's merge lands on the PR's base and its PATCH changes an open PR's base (422 for a closed PR or
  a branch that does not exist). FakeGit's merge lands on the PR's base, its `pr_status` reports it, and `retarget(n, base)`
  changes it. The doubles of `test_delivery_states_review.py` carry a base and the default branch.

## Tests

`cmapi/tests/service/test_pr_base_changed_818.py`, 13 tests: 11 on StubGitHub over a real bare repository and the real worker
loop, 2 on Gitea with a stub transport. The author wrote 8 of them; the review of #830 added the 5 of the last three rows.

| Test | What it shows |
|---|---|
| base moved to `release` after open, apply and argocd | `failed`, no merge into `release` or `main`, nothing applied, the PR closed with the reason |
| base moved after the apply | `merge_failed`, PR kept, no merge; base set back and `:retry`: `synced`, one merge, into `main` |
| base moved between the read and the merge, apply | the merge lands on `release`; the job retries ("main does not hold it yet"), finds it, opens PR #2 into `main` and ends `synced` |
| the same, argocd | `failed` after the retry; no second PR, nothing applied |
| a person merges it into `release` by hand | `failed`, a comment on the PR, `main` untouched |
| Gitea | `pr_status` reports `base`; a merge with no merge sha returns the base's head, never `main`'s |
| base moved to `release` after the checks passed, still open or merged there by hand with the branch kept | `failed` at the apply job, no `apply_started`, nothing applied, no second PR, nothing in `main` |
| the host reports no base for the open PR, apply and argocd | `failed` at the apply or the merge job, no merge, nothing applied |
| the host reports a merge into `main` and the read of `main` never shows it | five attempts, then `merge_failed` with the PR kept; never `pr_retargeted`, no second PR |

| Run | Result |
|---|---|
| `test_pr_base_changed_818.py` before the fix (the production code of ffe25b73, the test doubles of this change) | 8 failed |
| `test_pr_base_changed_818.py` after the fix | 8 passed |
| `test_delivery_states_review.py` (its doubles now carry a base) | 10 passed |
| `test_pr_base_812.py` | 12 passed |
| `test_gitea_review.py` | 7 passed |
| `test_flow.py` (FakeGit) | 20 passed |
| `test_git_layer.py` (StubGitHub, real Git) | 89 passed |
| `test_delivery_states_db_review.py`, `test_review_e_recovery.py`, `test_review_288_f7.py`, `test_review_288_f1.py` | 3, 23, 1 and 1 passed |
| `test_non_utf8_review_647.py`, `test_delete_whole_folder_616.py`, `test_reconcile_rebuild_762.py`, `test_delivery_review_1130.py` | 19, 33, 24 and 2 passed |
| `test_github_actions_ci.py`, `test_git_host_redaction_424.py` | 67 and 144 passed |

Each file ran alone against PostgreSQL 16 on `127.0.0.1:55432`, on the Mac, with no cluster. The full suite runs in CI.

## The coordinator's ruling (2026-12-02)

Reviewer 1: Codex, gpt-6.2-astra xhigh (nine findings; no test run, its sandbox refused `sysctl`). Reviewer 2: Fable 5.2
(`r2-report.md`). The coordinator read the production hunk of `final.diff` (`jobs/apply.py`: the status read before
`apply_started` goes to `_adopt_merged`, so a PR merged into another base meanwhile ends the request failed with nothing
applied), applied it with `patch -p1 -F0` and found the three files byte-identical to reviewer 2's tree (`cmp`).

Accepted: one finding, narrowed (above). Rejected for this PR: reviewer 1's patch, which strands a started apply in
`sync_failed` and adds a host call per apply poll. Filed: #834 (High: a merge whose reply is lost strands an applied request in
`merge_failed`, pre-existing, with a second route added here; started at once), #835 (Medium, owner decision: `synced` read at the
merge sha, not main's tip), #836 (Medium: a hand merge racing `pr_checks` or `merge`), #837 (six Low items).

Reviewer 2's runs: `test_pr_base_changed_818.py` head 8 passed, final 13 passed (the fix's test fails on head);
`test_pr_base_812.py` 12, `test_flow.py` 20, `test_delivery_states_review.py` 10, `test_review_e_recovery.py` 23,
`test_git_layer.py` 89 on head and final.
