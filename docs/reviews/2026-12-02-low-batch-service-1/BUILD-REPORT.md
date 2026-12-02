# Service batch 1 build report

The worktree is on `fix/low-batch-service-1` at `c295a31c`. All six issues have working-tree changes and regression tests. I read the six issue bodies, the review-863 report and its probe file. The source quotations below were read on 2026-12-02. The tokensave index reported a different worktree and 30 stale files, so I verified the service code against this checkout.

## Test evidence

The required load gate was refused before any service test ran.

```console
$ sysctl -n vm.loadavg
sysctl: sysctl fmt -1 1024 1: Operation not permitted
```

This blocks both the fail-before and pass-after run for **every** service test below, including tests without a database fixture. No socket was attempted. The per-item descriptions give the behavior the tests exercise, based on source inspection. There are no observed pytest results. The brief's command for each named file, from the worktree root, is

```sh
(cd cmapi && PYTHONDONTWRITEBYTECODE=1 CMAPI_MIGRATE_WAIT_SECONDS=0 \
  CMAPI_TEST_DATABASE_URL=postgresql://cmapi:cmapi@127.0.0.1:55432/cmapi_t779 \
  PYTHONPATH=src:tests/service \
  /Users/olasumbo/gitRepos/workbench/cmapi/wt-655-outputs/venv-merged/bin/python \
  -m pytest "tests/service/$file" -q -W ignore -p no:cacheprovider)
```

## #865 — malformed branch entries

Gitea constructs both protected and unprotected branch records with `Name: branchName` and `Commit: ToPayloadCommit(ctx, repo, c)`. The payload converter sets `ID: c.ID.String()`. These fields are available on every successful conversion of a listed branch. [ToBranch](https://github.com/go-gitea/gitea/blob/release/v1.25/services/convert/convert.go) · [ToPayloadCommit](https://github.com/go-gitea/gitea/blob/release/v1.25/services/convert/git_commit.go)

Changed `cmapi/src/cmapi/core/git/gitea.py` to validate the name and commit ID before prefix filtering. An invalid entry anywhere in the list raises `GitUnavailable`. The existing submit path maps that error to HTTP 502 with code `git-unavailable`. [Pipeline.ids_in_git](https://github.com/ephico2real2/cmapi/blob/c295a31c/cmapi/src/cmapi/core/pipeline.py#L299-L304)

In `cmapi/tests/service/test_lost_id_history_855.py`, the parameterized adapter test covers missing and malformed fields. A separate submit test serves a matching branch without a commit and checks the HTTP status and problem code. The baseline indexes the missing commit directly. Both runs were blocked by the load gate.

## #866 — the name of a deleted PR head

Gitea serializes `Name string` as `json:"label"`. Its list converter initializes the name from `pr.HeadBranch` and sets `apiPullRequest.Head.Ref = pr.HeadBranch` inside `if exist`. Otherwise the ref can identify Gitea's internal pull ref. [PRBranchInfo](https://github.com/go-gitea/gitea/blob/release/v1.25/modules/structs/pull.go) · [ToAPIPullRequests](https://github.com/go-gitea/gitea/blob/release/v1.25/services/convert/pull.go)

I retract the premise that manually deleting a branch normally leaves its Gitea PR open. The delete path removes the ref and processes the push update, which calls `AdjustPullsCausedByBranchDeleted`. For each affected head PR the adjustment calls `issue_service.CloseIssue(ctx, pr.Issue, doer, "")`. A cmapi request can still hold its recorded open PR until a worker observes the close. A host list can also encounter the interval before adjustment or a failed close. Those are source-based inferences. [Branch deletion](https://github.com/go-gitea/gitea/blob/release/v1.25/services/repository/branch.go) · [Push processing](https://github.com/go-gitea/gitea/blob/release/v1.25/services/repository/push.go) · [PR adjustment](https://github.com/go-gitea/gitea/blob/release/v1.25/services/pull/pull.go)

Changed `core/git/gitea.py` and `core/git/base.py` under `cmapi/src/cmapi/`. Gitea matches and returns the label. The shared matcher still checks the source repository and base, and defaults to the ref for GitHub. Updated the list stubs in `test_operations_review_774.py` and `test_pr_base_812.py`. In `test_lost_id_history_855.py`, both public methods must return the same named branch when the host lists an open PR with a synthetic ref. The baseline prefix and equality comparisons miss it. Both runs were blocked.

## #868 — movement across an offset boundary

Gitea's pulls handler accepts `page` and `limit` and passes `ListOptions: listOptions` to the model. The query calls `applySorts(findSession, opts.SortType, 0)` and `db.SetSessionPagination(findSession, opts)`. Its default order is `sess.Desc("issue.created_unix").Desc("issue.id")`. The ID breaks timestamp ties. The route exposes no keyset cursor or snapshot. Deterministic ordering still lets a deletion move an entry to the preceding page. [GET pulls](https://github.com/go-gitea/gitea/blob/release/v1.25/routers/api/v1/repo/pull.go) · [PullRequests query](https://github.com/go-gitea/gitea/blob/release/v1.25/models/issues/pull_list.go) · [Ordering](https://github.com/go-gitea/gitea/blob/release/v1.25/models/issues/issue_search.go)

Changed `core/git/gitea.py`. For PR history only, fetch the next page, then reread the previous page and compare its ordered PR numbers before consuming the next one. Restart once on drift and retain already observed numbers and heads. Repeated drift refuses numbering. A window ending on the first page still takes one call. This detects the specified deletion but does not provide a server-side snapshot.

In `test_lost_id_history_855.py`, the transport deletes entry 50 immediately before answering page 2. The baseline skips PR 51. The assertion requires every observed or surviving head, including 50 and 51. A second test deletes again on the retry and requires `GitUnavailable`. The existing cutoff test checks the verification read and that page 3 stays unread. Both runs were blocked.

## #875 — worker failure, row lock, webhook and job table

- **E.** The baseline catches `except LeaseLost as lost` around failure recording. The session wrapper executes `s.rollback()` when recording raises, which preserves the earlier claim. Changed `cmapi/src/cmapi/worker.py` to log the recording exception with job ID and kind and release the claim in a fresh transaction. The conditional update matches worker and lease generation. The job remains pending with normal backoff so a recording failure cannot immediately spin the worker. A database outage during that recovery can still leave lease expiry as the fallback. [Worker.run_one](https://github.com/ephico2real2/cmapi/blob/c295a31c/cmapi/src/cmapi/worker.py#L138-L152) · [Session rollback](https://github.com/ephico2real2/cmapi/blob/c295a31c/cmapi/src/cmapi/core/db/__init__.py#L43-L53)
- **F.** The request repository says, “The row, locked until this transaction ends: what a decision reads before it counts anything.” Failure recording now uses `get_for_update` before the error event on both retry and exhaustion. [RequestRepo.get_for_update](https://github.com/ephico2real2/cmapi/blob/c295a31c/cmapi/src/cmapi/core/db/repo.py#L84-L89)
- **G.** The baseline dispatches only `JobRepo(s).hasten("pr_checks", request_id)`. Changed `cmapi/src/cmapi/core/webhooks.py` to also hasten a waiting merge recheck for the matched request. Both use the existing eligibility check, including `JobRow.attempts == 0`. The same transaction writes one receipt and one event for the delivery. Updated the webhook descriptions in `docs/16-data-model.md`. [Receiver](https://github.com/ephico2real2/cmapi/blob/c295a31c/cmapi/src/cmapi/core/webhooks.py#L178-L205) · [JobRepo.hasten](https://github.com/ephico2real2/cmapi/blob/c295a31c/cmapi/src/cmapi/core/db/repo.py#L408-L422)
- **I.** The handler says, “This job makes no merge: it reads the PR.” Added the trigger, close and readback decision, backoff and later requeue to the job table in `docs/02-technical-design-v2.md`. [merge_recheck](https://github.com/ephico2real2/cmapi/blob/c295a31c/cmapi/src/cmapi/jobs/merge.py#L66-L100) · [Worker scheduling](https://github.com/ephico2real2/cmapi/blob/c295a31c/cmapi/src/cmapi/worker.py#L174-L181)

`test_review_e_recovery.py` commits cancellation in a separate transaction and injects a stale failure decision that raises a real invalid transition. It checks the released claim, delayed retry, preserved cancellation and structured log. Its lock test tries `FOR UPDATE NOWAIT` in another session immediately before the event and requires PostgreSQL lock error 55P03 on attempts 1 and 5. `test_git_webhook_783.py` checks the scheduled recheck's timestamp, event and duplicate delivery. `test_merge_recheck_review_863.py` checks the job row in the design table. All before and after runs were blocked.

## #878 — request event names

The rebuild writer calls `repo.event(row, "rebuilt", …)`. Delivery defines `ADOPTION_STALE = "adoption-plan-stale"` and `ADOPTION_LABEL_REMOVED = "adoption-label-removed"` and writes both. The lifecycle defines `PLAN_FAILED = "plan_failed"`. The two source references to that enum member are its definition and the transition table. The submit path selects the automatic-approval or needs-approval event. [Rebuild](https://github.com/ephico2real2/cmapi/blob/c295a31c/cmapi/src/cmapi/core/rebuild.py#L283) · [Adoption](https://github.com/ephico2real2/cmapi/blob/c295a31c/cmapi/src/cmapi/jobs/delivery.py#L235-L239) · [Lifecycle](https://github.com/ephico2real2/cmapi/blob/c295a31c/cmapi/src/cmapi/core/lifecycle.py#L33-L60) · [Submit](https://github.com/ephico2real2/cmapi/blob/c295a31c/cmapi/src/cmapi/core/pipeline.py#L964-L967)

I inspected the service's event and move calls, including the first-event and transition forwarding in the repository. Updated the event column in `docs/16-data-model.md` and documented the unwritten lifecycle event separately. The new test in `test_data_model_doc.py` parses the source, resolves literal and named note values, includes lifecycle enum values and checks the event column specifically. This prevents a mention elsewhere in the guide from masking a missing name. The baseline column lacks all three notes. Both runs were blocked.

## #381 — bearer-free Swagger proof

I retract the suggestion that disabling request snippets hides Curl. Swagger UI 5.34.1 says, “When disabled, the legacy curl snippet will be used.” The snippet component renders `isExpanded && <div className="curl-command">`. The configuration supports enabling that component with `requestSnippets.defaultExpanded` false. That controls initial visibility. Expanding it can still reveal credentials. [Pinned configuration](https://github.com/swagger-api/swagger-ui/blob/v5.34.1/docs/usage/configuration.md) · [Live response](https://github.com/swagger-api/swagger-ui/blob/v5.34.1/src/core/components/live-response.jsx) · [Snippet component](https://github.com/swagger-api/swagger-ui/blob/v5.34.1/src/core/plugins/request-snippets/request-snippets.jsx)

FastAPI 0.162.2 calls `current_swagger_ui_parameters.update(swagger_ui_parameters)` and emits the options as JSON in the SwaggerUIBundle configuration. Swagger UI merges nested options with its defaults. Changed `cmapi/src/cmapi/main.py` to start snippets collapsed and both proof rows in `docs/13-crc-deployment.md` to capture only the identity response. The guide requires stopping before capture if a token is visible. [FastAPI HTML builder](https://github.com/fastapi/fastapi/blob/0.162.2/fastapi/openapi/docs.py) · [Swagger UI option merging](https://github.com/swagger-api/swagger-ui/blob/v5.34.1/src/core/config/merge.js)

Extended the served-configuration assertion in `test_api_docs.py` to require both options. The baseline emits neither. Both runs were blocked. A browser check would sign in, execute GET /api/v1/me, wait for its 200 and expected identity to render, and then evaluate the following boolean before capturing only the response body. The assertion can report a fixed error message without logging the matched text, a trace or a failure screenshot.

```js
const exposesToken = await page.evaluate(() => /Bearer\s+eyJ/i.test(document.body.innerText))
if (exposesToken) throw new Error("Visible bearer credential; capture stopped")
```

## Found

**Low — stale restore guidance.** `docs/02-technical-design-v2.md:2393` says a lost request with no branch is outside #855's coverage. Compare `Pipeline.ids_in_git` in `cmapi/src/cmapi/core/pipeline.py:301`, which reads the day's PR heads as well as live branches, and the merged/closed PR restore cases in `test_lost_id_history_855.py`. This is a separate table row from #875 I.

## Not done and why

The service regressions and existing module suites have no fail-before or pass-after output because the sandbox denied the required load check. The live Swagger browser check and real-host behavior were not exercised. H remains an owner decision. No commit, push, PR or cluster operation was performed.

The required documentation check completed successfully.

```console
$ /Users/olasumbo/gitRepos/workbench/cmapi/wt-655-outputs/venv-merged/bin/python scripts/doc-citations.py --check
doc-citations: 0 problems
```

An in-memory Python syntax parse covered all 13 changed Python files. `git diff --check` exited 0.
