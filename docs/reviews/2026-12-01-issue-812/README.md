# Decision record: #812, open_pr takes up only a PR into the default branch

Author: Opus 5.5 high (implementer). Found by reviewer 1 (Codex) on PR #802 and ruled general by reviewer 2 (Fable), section 6 of
`review-802/r2-report.md` in the coordinator's workbench.

## The defect

`GitHubProvider.find_pr` asked GitHub for the open PRs from `owner:cmapi/<cluster>/<rid>` with no `base`, and `open_pr` took up
the one it got. A person's PR from the bot branch into another base (`release`, say) was adopted as the request's PR. The worker
then merges it by number. The merge endpoint names no base, so the change lands on that other branch, while `merge_check`,
`_merged` and `watch_sync` read the default branch. The Gitea adapter had the same gap: `find_pr` matched the head alone.

## Sources (fetched 2026-12-01)

GitHub REST API, version 2022-11-28, https://docs.github.com/en/rest/pulls/pulls?apiVersion=2022-11-28:

- List pull requests, query `head`: "Filter pulls by head user or head organization and branch name in the format of
  user:ref-name or organization:ref-name."
- List pull requests, query `base`: "Filter pulls by base branch name. Example: gh-pages."
- Create a pull request, body `base`: "The name of the branch you want the changes pulled into. This should be an existing
  branch on the current repository."
- Create a pull request, 422: "Validation failed, or the endpoint has been spammed." The page says nothing about whether a
  second open PR from one head into another base is allowed.
- Merge a pull request, body: `commit_title`, `commit_message`, `sha` ("SHA that pull request head must match to allow merge"),
  `merge_method`. No base.
- Update a pull request, body `base`: "The name of the branch you want your changes pulled into." A PR's base can change after
  it opens.

Gitea, `routers/api/v1/repo/pull.go` on `release/v1.25`, https://raw.githubusercontent.com/go-gitea/gitea/release/v1.25/routers/api/v1/repo/pull.go:

- `ListPullRequests` takes `base_branch`: "Filter by target base branch of the pull request".
- `CreatePullRequest` refuses a duplicate with `GetUnmergedPullRequest(ctx, headRepo.ID, Repository.ID, headRef, baseRef, ...)`
  and answers 409 `ErrPullRequestAlreadyExists`. It compares the head and the base, so a PR from the same head into another base
  does not block a new one into the default branch.

## Decision: open the request's own PR into the default branch

The request's PR is the open PR from its branch into the default branch. That is the contract `HostGitProvider.find_pr` already
stated. A PR into another base is not the request's, so it is neither adopted nor refused as a conflict:

- `find_pr` asks for `base=<default branch>` (GitHub `base`, Gitea `base_branch`) and checks `base.ref` of every answer again, so a
  host or version that ignores the filter still never returns one.
- `open_pr` then finds none and POSTs the request's PR into the default branch, as it always did.
- If the host refuses that POST because of the other PR (a 422 on GitHub), the retry through `find_pr` finds none either. The 422
  is raised as `PlatformRefused`, and the request is never moved onto the other PR.
- `open_pr` leaves the person's PR as it is. `git_reconcile`, which lists open PRs into every base, still closes it as a
  duplicate once the request has its own PR, as it closed any second PR from a bot branch before this change (#819).

Rejected: **refuse whenever a PR from the branch into another base exists.** It would stop a request on a PR that does not
touch the default branch. The person who opened it would have to close it first, though nothing of cmapi's depends on it. Gitea
allows both PRs side by side, and the refusal would add a state that only an operator can clear. Opening the request's own PR
keeps the fix inside the adapter and keeps the behaviour the same for every PR into the default branch.

GitHub's answer to a second PR from one head into another base is not documented on the page above, and it was not measured
here: no throwaway GitHub repository was used. Both answers are tested. StubGitHub opens it by default, as Gitea does;
`one_pr_per_head=True` refuses it with 422.

## Behaviour kept

- A PR into the default branch is found, adopted and head-checked exactly as before (`test_git_layer.py`,
  `test_reconcile_rebuild_762.py`).
- Two open PRs from the branch into the default branch are still refused ("one is expected").
- `list_open` is unchanged: `git_reconcile` and the reconcile operation still see every open PR from a bot branch. #819 records
  the stall that leaves.

## Also fixed here

- #820 (Low): Gitea's `find_pr` read one page of 50 open PRs and did not check the status. It now reads every page through
  `_list_pages`, as `list_open` does. It sits in the lines this change edits.

## Filed, not fixed here

- #818 (Medium): a PR whose base a person changes after cmapi opened it is merged into that base. `pr_status` and `merge` never
  read the base, and after an apply `_merged` records the request `synced`. It touches `PrStatus`, the merge job and the
  hand-merge paths, outside this change.
- #819 (Low, Backlog): `git_reconcile` counts a PR into another base as the request's PR, so an approved request with only that
  PR is not re-queued for `open_pr`.

## Tests

`cmapi/tests/service/test_pr_base_812.py`, six tests: four on GitHub with StubGitHub over a real bare repository, two on Gitea with
a stub transport. StubGitHub now gives each PR a base, filters `GET /pulls` by `base`, refuses a duplicate per head and base, and
has `seed_pr(ref, base)` for a person's PR. FakeGit (`tests/service/conftest.py`) gives each PR a base and finds only one into
`main`.

| Run | Result |
|---|---|
| `test_pr_base_812.py` before the fix (the stub change only) | 6 failed: `find_pr` returned the PR into `release`; no refusal raised; "2 open PRs ... one is expected"; no `base` in the query; Gitea returned PR #7 into `release`; Gitea missed page 2 |
| `test_pr_base_812.py` after the fix | 6 passed |
| `test_git_layer.py` after the fix | 89 passed |
| `test_reconcile_rebuild_762.py` after the fix | 24 passed |
| `test_git_host_redaction_424.py` after the fix | 144 passed |
| `test_branch_name_in_url_path.py` after the fix | 17 passed |
| `test_gitea_review.py`, `test_flow.py`, `test_operations_review_774.py` after the fix (FakeGit, Gitea stub) | 7, 20 and 20 passed |

Each file ran alone against PostgreSQL 16 on `127.0.0.1:55432`, on the Mac, with no cluster.
