# Decision record: #797, a request ID given again after a database restore (and #814 item 1)

Author: Opus 5.5 high (implementer). Part of #762 and of story #26, criterion 3. Also fixes #814 item 1.

## The defect

`RequestRepo.next_id` (`cmapi/src/cmapi/core/db/repo.py`, main `be723fab`) took the day's advisory lock, read
`max(request_id)` over the day's rows as text, and returned one past it. Two faults:

1. **The database was the only source.** After a restore it can lack requests whose bot branches `cmapi/<cluster>/<requestId>`
   and PRs are still in Git. The next submit was given the ID of one of them. Measured on main with this change's tests
   (`before.txt`): a request delivered to an open PR, its row removed as a restore removes it, then a second create on the
   same day got `req-20261202-0001`, the lost request's ID.

   What then followed, read in the code:
   - `GitWorkspace.push_branch` found the branch. Its trailer names the same ID, so it was taken as "this request's own stale
     attempt" and replaced with a lease (`core/git/workspace.py`, `push_branch`). The Gitea stand-in deleted and rewrote it.
     The test `test_a_lost_branch_that_git_shows_only_after_the_id_was_given_is_refused_not_replaced` measured this on main:
     the new request reached `pr_open` on the lost request's PR.
   - `open_pr` then took up the lost request's open PR (`find_pr` by branch). Its title and body describe the lost change.
   - `find-unrecorded` (`ops/__init__.py`) and `git_reconcile` look a branch up by its request ID. The ID now has a row, so the
     lost branch was no longer reported for the rebuild. `git_reconcile` would close the lost PR as a duplicate of the new
     row's PR, and delete the branch once the new row ended, since its head is cmapi's for that ID. The only record of the lost
     change would be gone.
2. **The order was the text's (#814 item 1).** Under any collation, `"req-20991231-9999"` sorts after
   `"req-20991231-10000"`, so after those two the next ID was `-10000` again (`before.txt`: `'req-20991231-10000' ==
   'req-20991231-10001'` failed).

## Sources (fetched 2026-12-02)

- PostgreSQL 16, Collation Support, https://www.postgresql.org/docs/16/collation.html: "When the database system has to
  perform an ordering or a character classification, it uses the collation of the input expression", and in the C collation
  "sorting is done strictly by character code byte values". A digit string is compared character by character, not as a
  number.
- PostgreSQL 16, Numeric Types, https://www.postgresql.org/docs/16/datatype-numeric.html: `bigint` holds "-9223372036854775808
  to +9223372036854775807" (19 digits); `numeric` holds "up to 131072 digits before the decimal point". `REQUEST_ID` allows 27
  digits, so the number is cast to `numeric`.
- GitHub REST API 2022-11-28, Git references, List matching references,
  https://docs.github.com/en/rest/git/refs?apiVersion=2022-11-28#list-matching-references: "Returns an array of references
  from your Git database that match the supplied name. The :ref in the URL must be formatted as heads/<branch name> for
  branches". The page names no pagination parameter.
- GitHub, Permissions required for fine-grained personal access tokens,
  https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens:
  "`GET /repos/{owner}/{repo}/git/matching-refs/{ref}` | read", under Contents. The bot's token already has Contents read and
  write (`core/git/github.py`, module docstring).
- git-ls-remote(1), https://git-scm.com/docs/git-ls-remote: "Each pattern is interpreted as a glob ... which is matched against
  the 'tail' of a ref, starting either from the start of the ref ... or from a slash separator". The worker's list is
  `ls-remote --heads origin 'refs/heads/cmapi/*'`, as `git_reconcile` already reads it per cluster.
- GitHub, Creating and deleting branches within your repository,
  https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/proposing-changes-to-your-work-with-pull-requests/creating-and-deleting-branches-within-your-repository:
  "If the branch is associated with an open pull request, deleting the branch closes the pull requests."
- Gitea `release/v1.25`, `services/repository/push.go`, `pushDeleteBranch` calls
  `pull_service.AdjustPullsCausedByBranchDeleted`, whose comment in `services/pull/pull.go` reads "close all the pull requests
  who's head branch is the branch". It skips a PR that has issue dependencies left (`IsErrDependenciesLeft`); a bot PR has none.
- ULID specification, https://github.com/ulid/spec: an 80-bit randomness component from a "Cryptographically secure source of
  randomness, if possible"; within one millisecond "the `random` component is incremented by 1 bit".
- cmapi's own design, docs/01, "Database recovery": "a reconcile job rebuilds requests already in Git (pr\_open and later) from
  the bot's branches and PR bodies, which carry the request ID and plan hash". Git, not the restored database, is the record of
  the requests a restore loses.

## Options

| Option | What it guarantees | Cost | Decision |
|---|---|---|---|
| (a) Read the bot branches at each submit and number past them | No ID that a branch names is given: a lost request keeps its ID, its branch and PR, and stays visible to the reconcile operation | One host call per submit, read before the day's lock | **Chosen** |
| (b) A reserved-ID table, filled from the host's list at start and after each reconcile | None after a restore: the table is in the database, so a restore puts it back to the backup's contents, and is stale for exactly the window that matters | A table and a migration | Rejected |
| (c) `push_branch` refuses a head that names the same ID with another plan hash | The lost branch is never replaced and its PR never taken up. The ID is still given, so the reconcile cannot rebuild the lost request (its ID now has a row), and the new request fails | None | **Kept as a second line**, not as the fix |
| (d) IDs that need no counter (a ULID or a random suffix) | Collision-resistant without reading Git | Changes the `req-YYYYMMDD-NNNN` format that REQUEST_ID, the API, the annotations and every record use; the brief asks for a numeric order | Rejected |

Why (a) holds after a restore: a branch whose request the database lacks was pushed by a worker before the restore, since a
worker pushes only for a row it read. A list read at the submit therefore holds every such branch, except one that a worker
caught in the middle of a job pushes after the list was read. Option (c) covers that one.

An open PR needs no list of its own. GitHub and Gitea close a PR when its head branch is deleted (sources above), so an open
PR from this repository's branch has its branch, and the branch list holds its ID. A fork's PR is never the request's PR
(#812): `find_pr` does not return it.

Every cluster's branches count, not only this instance's registered clusters. An ID is unique in `change_requests` whatever
the cluster, and `git_reconcile` and `find-unrecorded` match a branch to its row by the ID alone: a lost request on cluster A
and a new one with its ID on cluster B would hide A's branch from the rebuild, and `git_reconcile` would close A's PR as a
duplicate of B's. A branch of another instance that shares the repository only makes this instance skip a number.

## What changed

- `RequestRepo.next_id(today, *, in_git)`: one past the day's highest number, by value, that the database (`max(cast(substr(...)
  as numeric))` over the day's rows that are digits after the prefix) or `in_git` holds. A number past the 27 digits that
  `request_id` holds raises: only a branch that someone named that way can lead there.
- `Pipeline.ids_in_git()`: the last segment of each branch under `cmapi/`, as `git_reconcile` reads a branch's request ID.
  `Pipeline.submit` reads it before `next_id` takes the day's advisory lock, so the lock never waits on the host. A host that
  cannot give the list refuses the submit with 502 `git-unavailable`: an ID given without it could be a lost request's. A
  rebuilt request (`claim_id`) does not read it.
- `GitHubProvider.list_branches`: the worker still asks Git (`ls-remote`); the API process, which has no Git layer, asks List
  matching references with `heads/<prefix>`, following a Link header if GitHub sends one (`_pages`).
- `GitWorkspace.push_branch` and `recreate`, and `GiteaProvider.push_request_branch`: a head that is not adopted is replaced
  only when its trailers name this request **and this plan hash** (`GitWorkspace._own_attempt`). A request's plan hash is set
  when it is recorded and never changes (`jobs/delivery.py`, `rendered`, checks the rendered files against it), so a head
  naming the request with another plan hash was never this request's attempt. It is refused (`BranchRefused`, the request
  fails, `cmapi_git_orphans_total{kind="foreign_branch",action="refused"}`) and left as it is. This narrows the arbitration of
  #286, row 3: "this request's stale attempt" now means its request ID and its plan hash. Three tests that wrote a stale
  attempt "of another plan" now write it of this plan with other files, and each gains the refused case.
- A lost commit whose plan hash equals the new request's is the same change, files and all (the request ID is in the files'
  annotations): the adoption test decides it, as before.
- `docs/16-data-model.md`, the `request_id` row, says where the number comes from. docs/01 and docs/02 are unchanged.

No migration: nothing in the schema changes.

## Proof

Service tests, PostgreSQL 16 on `127.0.0.1:55432`, real Git (a bare repository through the Git layer) and GitHub's PR paths
(`StubGitHub`). No cluster was used. `cmapi/tests/service/test_next_id_797.py`, each failing on main (`before.txt`) and passing
with the change (`after.txt`):

- `test_the_next_number_after_9999_and_10000_is_10001_not_10000_again` (#814 item 1).
- `test_the_next_number_counts_past_every_id_of_the_day_that_git_holds`: another day's ID and a name that is not a request ID
  do not count.
- `test_a_submit_after_a_restore_never_takes_the_id_of_the_lost_request_whose_branch_is_in_git` (the issue's proof): the second
  create gets a higher ID, its own branch and PR; the lost branch's head and PR are as they were; the reconcile operation still
  reports the lost branch (`namespace-held`, since the new request holds the namespace).
- `test_a_lost_branch_that_git_shows_only_after_the_id_was_given_is_refused_not_replaced`: the branch hidden while the list is
  read and back before `push_branch`; the request fails with `branch_refused`, the branch and PR are untouched.
- `test_a_submit_is_refused_when_git_cannot_list_the_branches`: 502 `git-unavailable`, no row.
- `test_the_api_process_lists_the_bot_branches_through_rest`: List matching references, and a host error is `GitUnavailable`.

Not tested: the real GitHub API (the stub answers as the documentation describes), a real Gitea, and the restore of a real
PostgreSQL backup (a restore is simulated by deleting the rows, as in #762's tests). Not run on CRC or kind.

## The coordinator's ruling (2026-12-02)

Reviewer 1: Codex, gpt-6.2-astra xhigh (3 High, 2 Medium; no test run, its sandbox refused `sysctl`). Reviewer 2: Fable 5.2
(`r2-report.md`). The coordinator read every production hunk of `final.diff` (`attempt_of` and `of_another_plan` on the
providers; `git_cleanup` and `git_reconcile` keep a lost request's branch and PRs; a branch list that is not a list is 502),
applied it with `patch -p1 -F0` and found the eight files byte-identical to reviewer 2's tree (`cmp`).

| R1 finding | Ruling |
|---|---|
| High: a late push after the branch list is read; reserve a ref per ID | Window narrowed to Low (only a worker already past its fence at the restore; each Git command is capped at 120 s). Reservation refs rejected as over-build: a permanent branch per request fires GitHub's `create` event and CI on every submit, and makes the API write to Git |
| High: cleanup destroys the lost branch after `BranchRefused` | Accepted as Medium, narrowed: this PR's gap (measured on head: both jobs deleted it). Fixed, and the cross-cluster case reviewer 1 missed too |
| Medium: a malformed 200 read as an empty list | Accepted (measured on head: 202 and request 0001); moved into the providers |
| High: Gitea deletes a moved head; Medium: a Gitea PR outlives its branch | Predate this PR; filed in #856 |

Filed: #855 (Medium: the ID of a lost request with no branch is given again; its merged commit still names it) and #856 (Low items).
Reviewer 2's runs: `test_next_id_797.py` head 6, final 19 passed (13 new tests fail on head's source); `test_gitea_review.py` head
9, final 12; `test_reconcile_rebuild_762.py` 24, `test_git_layer.py` 89, `test_second_pass.py` 29, `test_flow.py` 20.
