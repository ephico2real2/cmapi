# Decision record: #855, the ID of a lost request whose branch is deleted given again after a restore

Author: Opus 5.5 high (implementer). Part of #26, criterion 3; follows #797 (PR #848, `92c3b591`). Found by reviewer 2 of
PR #848 (probe `review-848/r2-evidence/test_r2_probe.py`).

## The defect

#797 made `RequestRepo.next_id(today, *, in_git)` number past the request IDs that the bot branches name
(`Pipeline.ids_in_git`, one `list_branches` per submit). A request that reached Git and then ended has no branch:

- `git_cleanup` deletes the branch after the merge (`jobs/git_cleanup.py`; `KEEP` holds neither `merged` nor `synced`);
- for a request that ended unmerged (failed, cancelled, superseded) it closes the open PR and deletes the branch.

After a database restore that loses such a request's row, nothing that `next_id` read names its ID, so the next create the same
day is given it again. Main's merge commit still names the ID: the bot's commit, the merge's second parent, carries
`Cmapi-Request-Id`, and GitHub's merge commit is titled `Merge cmapi/<cluster>/<requestId>` (`GitHubProvider.merge`). The
audit trail of the lost change then points at another request's row. Measured on main `92c3b591` with this change's tests
(`before.txt`): a request ran to `synced`, `git_cleanup` deleted its branch, its row was removed as a restore removes it, and
the next create got `req-20261202-0001` again.

## Sources (fetched 2026-12-02)

- GitHub REST API 2022-11-28, Pulls, List pull requests,
  https://docs.github.com/en/rest/pulls/pulls?apiVersion=2022-11-28#list-pull-requests:
  `state`: "Either open, closed, or all to filter by state. Default: open"; `sort`: "Default: created. Can be one of:
  created, updated, popularity, long-running"; `direction`: "Default: desc when sort is created or sort is not specified,
  otherwise asc"; `per_page`: "The number of results per page (max 100)". In the response, `created_at` is "required,
  string, format: date-time" and `head.ref` is "required, string".
- GitHub REST API 2022-11-28, Commits, List commits,
  https://docs.github.com/en/rest/commits/commits?apiVersion=2022-11-28#list-commits:
  `sha`: "SHA or branch to start listing commits from. Default: the repository's default branch (usually main)"; `since`:
  "Only show results that were last updated after the given time", with "Due to limitations of Git, timestamps must be
  between 1970-01-01 and 2099-12-31 (inclusive)"; `per_page`: "The number of results per page (max 100)". The page does not
  say which date `since` compares, nor whether the walk stops at an older commit. `commit.message` is "required, string": the
  message's text, not its trailers.
- GitHub, Using pagination in the REST API,
  https://docs.github.com/en/rest/using-the-rest-api/using-pagination-in-the-rest-api?apiVersion=2022-11-28: "The URL for the
  next page is followed by `rel="next"`", and "Once the `link` header no longer includes a link to the next page, all of the
  results are returned."
- GitHub, Permissions required for fine-grained personal access tokens,
  https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens:
  "`GET /repos/{owner}/{repo}/pulls` | read" under "Repository permissions for "Pull requests""; "`GET
  /repos/{owner}/{repo}/commits` | read" under "Contents". The bot's token holds both already (`core/git/github.py`, module
  docstring).
- GitHub, Rate limits for the REST API,
  https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api?apiVersion=2022-11-28: "All of these
  requests count towards your personal rate limit of 5,000 requests per hour."
- git-log(1), https://git-scm.com/docs/git-log: `--since=<date>`: "Show commits more recent than a specific date";
  `--since-as-filter=<date>`: "Show all commits more recent than <date>. This visits all commits in the range, rather than
  stopping at the first commit which is older than <date>." `%(trailers[:<option>,...])`: "display the trailers of the body as
  interpreted by git-interpret-trailers"; `key=<key>`: "only show trailers with specified <key>. Matching is done
  case-insensitively"; `valueonly`: "only show the value part of the trailer".
- git-interpret-trailers(1), https://git-scm.com/docs/git-interpret-trailers: "A trailer block is a group of one or more lines
  that (i) is all trailers, or (ii) contains at least one Git-generated or user-configured trailer and consists of at least 25%
  trailers. The trailer block is by definition at the end of the commit message", and "The trailer block needs to be preceded
  by a blank line".
- Gitea `release/v1.25`, `routers/api/v1/repo/pull.go`, `ListPullRequests`: `state` "enum: [open, closed, all]"; `sort`
  "enum: [oldest, recentupdate, recentclose, leastupdate, mostcomment, leastcomment, priority]", passed as `SortType`.
  `models/issues/pull_list.go`, `PullRequests`: `applySorts(findSession, opts.SortType, 0)`; `models/issues/issue_search.go`,
  `applySorts`, the default case: `sess.Desc("issue.created_unix").Desc("issue.id")`. With no `sort`, newest first.
- Gitea `release/v1.25`, `routers/api/v1/repo/commits.go`, `GetAllCommits`: `since`: "Only commits after this date will be
  returned (ISO 8601 format)", read by `baseCommit.CommitsByRange(..., not, since, until)`.

## Options

Each is weighed on the brief's three points: the cost per submit, correctness after a restore, and failing closed.

| Option | Cost per submit | Correct after a restore | Fails closed | Decision |
|---|---|---|---|---|
| (a) Read the day's `Cmapi-Request-Id` trailers from main: `git log --since` on the worker's clone, List commits with `since` and `sha=main` in the API process | One call while the day has at most 100 commits on main (a request is two: the bot's commit and the merge) | **Not assured.** The bot's commit is dated at its approval (`GitWorkspace._build`), so a request created today has a commit dated today, but `--since` stops "at the first commit which is older": a commit on main whose committer date is behind its parent's (a skewed clock, `--committer-date-is-author-date`) hides every commit of the day behind it, and the read returns a short list as if complete. GitHub does not document how its `since` walks. `--since-as-filter` walks the whole history at every submit | Yes for an error; **no** for the short list above, which is silent | Rejected |
| (b) Read the day's PRs, every state, newest first by `created_at`, until the first PR created before the day | One call while the day has at most 100 PRs | Yes. Each request that reaches Git and ends keeps its PR, merged or closed; a merged PR is how its merge commit reached main (nothing in cmapi pushes to the default branch: `core/git/workspace.py`, docstring). `created_at` is the host's own time, sorted by the host, so no commit date or clock of cmapi's decides what is read. The read names the ID by the head branch's last segment, as `ids_in_git` and `git_reconcile` read a branch | Yes: a host error, a body that is not the list, an entry that is not a PR, or a list out of order is `GitUnavailable`, 502 `git-unavailable` | **Chosen** |
| (c) Cache what (a) or (b) reads, per process | Fewer calls | A cache read before a request's PR was opened misses that PR, and it lives in the API pod's memory, which a database restore does not reset. Being current needs a read per submit, which is (b) | Only if it reads | Rejected |
| Per-request branches under `refs/heads` | — | — | — | Rejected already by reviewer 2 of #848: they fire GitHub events and CI |

Why (b) and not (a), in short: (a) reads the record the issue names, but its stop depends on commit dates that the host walks
in an order it does not document, and it fails open when a date is out of order. (b) reads the PR that made each merge commit,
by a field and an order that both hosts document, and its stop is in cmapi's code, which refuses a list that is out of that
order. (b) also covers a request that ended unmerged, whose closed PR names its ID while main does not: giving that ID again
would leave two PRs from one branch name, the closed one describing another change.

What (b) does not cover: a commit that a person pushes to main by hand with a `Cmapi-Request-Id` trailer and no PR. cmapi never
writes one, and a person who copies a lost request's commit to main has also left the request's record outside cmapi's flow.

**Cost.** #848 set one host call per submit (the branch list). This adds a second: one page of the PR list, read before the
day's advisory lock as the branch list is, so the lock never waits on the host. No single REST call gives both lists, and the
PR list cannot replace the branch list: a branch pushed before its PR opened has no PR yet. A submit is a person's or an
automation's action, far below the token's "5,000 requests per hour".

**The window.** `since` is the start of cmapi's UTC day less `PR_CLOCK_MARGIN` (one hour, `core/pipeline.py`). `created_at`
is the host's clock and the day is cmapi's; a host clock behind cmapi's would date the day's first PRs the day before. An hour
is far past the skew of two NTP-synchronised clocks, and `next_id` counts only the day's IDs, so the hour before adds nothing
but a few entries to the page.

## What changed

- `HostGitProvider.pr_branches(prefix, since)` and `heads_created_since` (`core/git/base.py`): the head branch under the
  prefix of each PR of the host's list, newest first, down to the first one created before `since`. The iteration stops
  there, so no later page is asked for. A PR newer than the one before it is `GitUnavailable` ("the list is not newest first"),
  and so is an entry with no head branch or no time with its zone.
- `GitHubProvider.pr_branches`: `GET /pulls?state=all&sort=created&direction=desc`, 100 to a page, through `_page_batches`
  (the Link header, the cap of 100 pages, a 200 that is not a list). REST in both processes, as every PR call is.
- `GiteaProvider.pr_branches`: `GET /pulls?state=all` with no sort, Gitea's default order, through `_list_pages`.
- `Pipeline.ids_in_git`: the IDs of the branches and of the day's PRs. A host that cannot give either refuses the submit with
  502 `git-unavailable`, as #848 does for the branch list. `RequestRepo.next_id` is unchanged.
- `docs/16-data-model.md`, the `request_id` row. docs/01 and docs/02 are unchanged.
- Tests: `gitserver.StubGitHub` lists PRs by `state`, newest first by `created_at`, in pages; `FakeGit.pr_branches`; the
  redaction test of #424 calls `pr_branches` on both adapters.

No migration: nothing in the schema changes.

## Proof

Service tests, PostgreSQL 16 on `127.0.0.1:55432`, real Git (a bare repository through the Git layer) and GitHub's PR paths
(`gitserver.StubGitHub`). No cluster was used. One file at a time.

`cmapi/tests/service/test_lost_id_history_855.py`, 16 tests: each failed on main `92c3b591` with this change's tests
(`before.txt`: 16 failed) and passes with the change (`after.txt`: 16 passed).

- `test_a_merged_request_lost_by_the_restore_never_has_its_id_given_again`, the issue's proof (reviewer 2's probe): the
  request reaches `synced`, its branch is deleted, main's `Cmapi-Request-Id` trailer names it, its row is lost; the next
  create gets a higher ID. On main: `('req-20261202-0001', 'req-20261202-0001')`.
- `test_a_request_whose_pr_was_closed_and_whose_branch_is_deleted_never_has_its_id_given_again`: the same, unmerged.
- `test_a_pr_that_the_hosts_clock_dates_just_before_the_day_still_counts`: a PR dated 30 minutes before cmapi's day.
- `test_a_submit_is_refused_when_the_host_cannot_list_the_prs`: 502 `git-unavailable` and no row. On main: 202.
- GitHub's list: open, closed and merged alike, another prefix ignored, and two pages for 120 PRs of the window and 130 older
  ones, not three; a PR at `since` exactly is read; a list out of order, a 200 that is not the list (seven shapes) and a host
  error are `GitUnavailable`. Gitea's: `state=all`, no `sort`, two pages of 50 for 60 and 60.

Mutants of the fix, each run against that file and reverted (`after.txt`): reading from the start of the day with no margin
fails the clock test; dropping the order check fails the out-of-order test; reading on past the first older PR fails both
page-count tests. A first version of the clock test placed the PR half the margin before the day, so a margin of 0 still
passed it; its offset is now a fixed 30 minutes.

Re-run with the change (`after.txt`): `test_next_id_797.py` 19 passed, `test_reconcile_rebuild_762.py` 24, `test_git_layer.py`
89, `test_flow.py` 20, `test_review_771.py` 16, `test_git_host_redaction_424.py` 144 (it now calls `pr_branches` on both
adapters), `test_merge_readback_834_836.py` 28, `test_pr_base_812.py` 12, `test_gitea_review.py` 12.

CI on the first head (run 46868053721) failed three of #797's tests of the late push. They hid the lost request's branch while
its PR stayed open, and the day's PR list now reads that PR, so the ID was not given again and push_branch's refusal was never
reached. The late push they model is a worker caught by the restore, which pushes the branch and only then opens the PR, so
the tests now hide the PR too until the push lands. The second line of #797 is still proven by them.

Not tested: the real GitHub and Gitea APIs (the stubs answer as the quoted documentation and source describe), a real Gitea's
`created_at` format, and the restore of a real PostgreSQL backup (a restore is simulated by deleting the rows, as in #762's and
#797's tests). Not run on CRC or kind.
