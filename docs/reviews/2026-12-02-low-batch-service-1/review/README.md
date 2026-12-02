# PR #904: review and the coordinator's ruling (2026-12-02)

The astra-builder trial (the owner's decision 11): Codex gpt-6.2-astra built the batch, Opus 5.5 ran its tests. Reviewer 1:
Fable (`reviewer-1-fable.md`). Reviewer 2: a separate Opus 5.5 that did not write it (`reviewer-2-final-fix.diff`). Two
reviewers: #875 E/F are on the worker's write path and #381 concerns a bearer token.

| Finding | Ruling |
|---|---|
| F1 (Medium, introduced by this PR): `_pr_history` restarted on any drift, so one PR created between two page reads gave a submit 502 (Gitea lists newest first) | **Accepted**, reviewer 1's read: re-read the previous page, skip a PR created during the read, re-read a pair whose `X-Total-Count` differ (three times at most), refuse a second page from a host with no count. Reviewer 2 added the full-page rule (Gitea builds the count and Link header before it reads the page, so a full page always reads the next one). Residual: 32 of 20,280 two-change cases lose a PR, each involving a PR deletion, which needs a repository admin (`reqAdmin`, Gitea `routers/api/v1/api.go:1523`) |
| F2 (Low, predates the PR): an error text with NUL defeats failure recording | Filed #911 |
| F3, F4, F5 (Low, in lines this PR changes): stale "moves only the PR check" texts, two long lines, a test gap | **Accepted** and fixed; `openapi.json` and the portal schema regenerated (two descriptions) |
| Reviewer 2: `list_branches` can skip a branch at a page boundary | Filed #913 (Low, same class as #868) |

The coordinator's own suggestion on F1 (yield the re-read's unseen entries, no restart) is retracted: reviewer 1 showed it needs a
skip of created PRs and the count check, or it loses more PRs than the PR's code.

Tests (reviewer 2, PostgreSQL 16, one file at a time): `test_lost_id_history_855.py` 53 passed, `test_git_webhook_783.py` 21,
`test_api_docs.py` 26, `test_data_model_doc.py` 2; the full-page test fails without its two lines; doc-citations 0 problems.
