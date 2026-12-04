# #923: the ServiceAccount routes check permissions as the namespace routes do

Story #23's routes (PR #901) kept two gaps that the review of #908 closed for the namespace routes. Reviewer 1 of #901 found
them (finding 10); reviewer 2 ruled them a separate fix of the shared helpers. Written by Opus 5.5, 2026-12-04.

## What was wrong

- **A replay skipped the permission.** `_write` (`cmapi/src/cmapi/plugins/serviceaccounts/router.py`) called
  `_replay(c, who, key, raw)` with no permission. A replay returns the request as it is now, and the plan that checks the
  permission of a first call never runs for it. So a caller whose role was narrowed to another environment after the first
  call still got the dev request back (202), with its events, approvals and pull request.
- **An unmapped cluster skipped the read check.** `_read` checked `objects:read` only `if st.policy:`. A cluster with no
  clusters.yaml entry has no policy, so a role limited to dev read its ServiceAccounts, grants, SCC grants and metadata.

## The fix: reuse #908's helpers, not a second version

| Gap | #908's rule | Now |
|---|---|---|
| Replay | `_replay(..., permission)` in `plugins/namespaces/router.py`, which checks the permission in `row.env`, the request's environment | `_write` passes the route's `permission` (`serviceaccounts:write` or `grants:write`): all eight writes of the four plugins go through it |
| Unmapped cluster | `require_read` in `plugins/namespaces/reads.py` | `_read` calls it: the five reads of the four plugins go through it |

`core/live_read.py` `scoped` holds the same unmapped-cluster rule for the live reads of story #15. The two helpers agree;
merging them is not in this issue.

## Sources (read 2026-12-04)

- OWASP Authorization Cheat Sheet, "Validate the Permissions on Every Request",
  https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html: "Permission should be validated correctly on
  every request", and "Validating permissions correctly on just the majority of requests is insufficient." A replay is a
  request: it returns the request's state now, so it is checked now.
- IETF draft-ietf-httpapi-idempotency-key-header-09 (21 November 2026),
  https://datatracker.ietf.org/doc/html/draft-ietf-httpapi-idempotency-key-header: section 2.6, "The resource SHOULD respond
  with a response consistent with the request being completed according to the user's intent." The draft has no
  authorization section, so nothing in it exempts a duplicate from the resource's own access control.
- docs/14, "Step 4: the environment limit": "The route checks the permission again when it knows the environment of the
  object: the environment of the cluster, or of the stored request."

## Proof

`cmapi/tests/service/test_serviceaccounts_authz_923.py`, on PostgreSQL 16 `cmapi_fp_923`, fakes only:

- `test_a_replay_checks_the_routes_permission_in_the_requests_environment`, one case per write (create and delete a
  ServiceAccount, create and remove a grant and an SCC grant, PATCH and PUT of its metadata): the first call 202, the role
  narrowed to rnd, the replay of the same key 403 `environment-forbidden`.
- `test_a_cluster_without_an_environment_needs_an_unrestricted_read`: with the cluster's policy removed, a dev-only reader
  gets 403 `environment-forbidden` on each of the five reads, and an unrestricted role 200.

Before (origin/main 06568806, the fix stashed): 9 failed, eight `assert (202 == 403)` and one `assert (200 == 403)`
(`evidence/before.txt`). After, each file alone: `test_serviceaccounts_authz_923.py` 9 passed, `test_serviceaccounts_23.py` 32
passed, `test_namespace_subresources.py` 51 passed (`evidence/after.txt`). Not run: CRC and kind (no cluster was touched), the
full service suite (CI is the gate). The before run overlapped another session's single-file run on its own database.
