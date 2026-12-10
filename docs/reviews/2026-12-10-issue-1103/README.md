# #1103: every change of a folder writes the token issuer's RoleBinding

Parent: #24 (#895). sev:medium. Written by Opus 5.5 (the implementer): every commit of the pull request. Two reviewers follow,
as the change touches token issuance.

## What was wrong

Measured on CRC, run 50c (`workbench/cmapi/ob1-run50/logs/`):

- `cmap-live-g-dev` was delivered before #24. Its `token-issuer-rolebinding.yaml` held the RoleBinding `cmapi-token-issuer`,
  bound to `cmapi-system/cmapi-reader`.
- req-20261210-0003, the ServiceAccount `r50-token`, was applied and merged at 09:08:57Z (`events-c-4.txt`). Its plan changed
  `namespace.yaml`, adding the annotation `cmapi.net/token-serviceaccounts: r50-token`, and added `serviceaccounts.yaml`.
  The old binding stayed.
- `POST .../serviceaccounts/r50-token/tokens` at 09:09:12Z answered 422 `token-issuer-not-bound`, "The cluster refused the
  token issuer for r50-token in cmap-live-g-dev (HTTP 403)" (`tok50-issue.txt`).
- A namespace PATCH's dry run rewrote the file to the RoleBinding `cmapi-issuer` (`ops/ns-patch-dry.txt`). req-20261210-0004
  applied it with "1 removed object", the old binding. The token at 09:12:22Z was then 200 (`tok50-issue.txt`).

The cause: only `ManifestRenderer.render` wrote the binding, and only the namespace planner calls it. The access planner
(`core/access_plan.py`, `rerender`) builds its files from Git's folder plus the access files and the issuer's list. It never
wrote the binding. The code promised otherwise: "a folder's next change replaces that binding with this one"
(`core/render/manifests.py`), and docs/13 says the same.

## Which requests change a folder, and which had the gap

| Plan | Where | Issuer binding before #1103 |
|---|---|---|
| Namespace create, update, quota, limitrange, metadata, expiry, rightsizing, tiers-rerender, smoke | `Pipeline._plan_namespace`, `ManifestRenderer.render` | Written |
| ServiceAccount create and delete, role grant create and delete, SCC grant create and delete, ServiceAccount metadata PATCH and PUT (plugins `serviceaccounts`, `sa-grants`, `scc-grants`, `metadata`) | `access_plan._plan_access` | **Not written: the gap** |
| Namespace delete | `Pipeline._plan_delete` | Removes the folder |
| Adoption | `Pipeline._plan_adoption` | None, by design: "No new object: the renderer's `cmapi-token-issuer` RoleBinding is not part of an adoption. The first update of the namespace through cmapi adds it, and that plan shows it" (docs/reviews/2026-11-14-issue-26-adoption, D4) |
| Revert of a failed request | `jobs/open_pr.py`, `open_revert` | Writes back the folder as it was before the plan ("restores the folder as it was before the plan"), unchanged here |
| Rebuild after a restore | `Pipeline.plan_rebuild` | The branch's files, held to what the namespace renderer writes (`check_rebuilt`) |

So all eight access writes had the gap. A folder can be stale in two ways: it was delivered before #24 (the old binding), or
it was adopted (no binding). The adoption design's promise, "the first update ... adds it", also failed when the first update
was an access write.

## The research

- Kubernetes, RBAC, https://kubernetes.io/docs/reference/access-authn-authz/rbac/ (fetched 2026-12-10): "After you create a
  binding, you cannot change the Role or ClusterRole that it refers to. If you try to change a binding's `roleRef`, you get a
  validation error. If you do want to change the `roleRef` for a binding, you need to remove the binding object and create a
  replacement." So #24 gave the binding a new name. The change writes `cmapi-issuer`, and the object Git no longer holds
  (`cmapi-token-issuer`) is pruned, as #754 prunes it for a namespace change. No new mechanism is needed.
- Kubernetes, Controllers, https://kubernetes.io/docs/concepts/architecture/controller/ (fetched 2026-12-10): "Each controller
  tries to move the current cluster state closer to the desired state." cmapi's desired state is the folder it renders. An
  object that cmapi owns in every folder belongs to every rendering of that folder, not to one kind of request.

## The design

There is one function, `token_issuer_file` in `core/render/manifests.py`, and both planners call it:

- `ManifestRenderer.render` writes the file with it, in place of the inline document.
- `access_plan._plan_access`'s `rerender` merges it over the folder, beside `token_accounts`.

The binding keeps the request ID that the folder holds for it when nothing else of it changed. That is the renderer's rule
for every object. So a folder that is current gets back the text Git holds: no churn.

The binding goes along with a change and never makes one. An access write whose only change would be the binding is still
422 `no-change` (`changes.keys() <= {binding}`). Before #1103 the access plan never changed the binding, so this test is
exactly the old `if not changes`. Without it, a merge patch that changes no key of a ServiceAccount would become an
auto-approved request of the `metadata` plugin that rewrites the binding alone (the mutant run below shows this).

Nothing else changes:

- **Plan hash and dry run.** The file is part of the plan's `files` and `changes` as any other.
- **The confirming read and apply mode.** The binding is a RoleBinding, one of the `WRITTEN_KINDS`. `check_plan`,
  `read_plan` and the prune compare `files` with `previous`, whatever the plugin. This is the same path a namespace change
  takes; req-20261210-0004 took it on CRC.
- **Approval facts.** `AccessFolder` reads only `serviceaccounts.yaml` and `rolebindings.yaml`, so the binding is never a
  grant in `clusterRoles` or in `restored_access_facts`.

### Options not taken

| Option | Why not |
|---|---|
| The access planner calls the full `ManifestRenderer.render` | It renders the tier's objects again from today's catalog, so a ServiceAccount write would carry a quota change (#710). That breaks the access planner's rule: "a ServiceAccount write never carries a tier or a quota change" |
| A special case in the ServiceAccount create | Grants, SCC grants, deletes and metadata writes have the same gap |
| Bind the issuer from the token route | docs/01: writes go only through Git. The token request is the one direct call |
| An operation that re-renders every folder of before #24 | It does not cover an adopted folder's first access write, and the cause stays |
| Adoption writes the binding too | That reverses a recorded design decision (D4). After this fix, its "first update" adds the binding, whatever the update is |

## Behaviour of the namespace path: the parity check

`workbench/cmapi/out-1103/render_parity.py` renders with `origin/main`'s `manifests.py` and with this one. It compares the
files byte for byte and in key order, over ten shapes of the previous folder, each with `changes_quota` true and false:

- create;
- current;
- before #24;
- no binding file;
- the binding plus a document added by hand;
- the binding in flow style;
- the binding only in `rolebindings.yaml`;
- the binding of another instance;
- the binding without a request ID;
- two copies.

18 of 20 are the same. The two that differ are the binding without a request ID: `main` raises
`KeyError: 'cmapi.net/request-id'`, and this one renders. The same KeyError still hits any other object that Git holds without
its request ID. That is filed as #1104 (sev:low, Backlog).

## Tests

`cmapi/tests/service/test_issuer_binding_1103.py` (PostgreSQL 16, local; no cluster):

| Test | Before the fix | After |
|---|---|---|
| `test_every_access_write_writes_the_issuer_binding_of_24[before-24-changed]`: all eight access writes replace the old binding, with the namespace renderer's text | fails: `None` for each write | passes |
| `test_every_access_write_writes_the_issuer_binding_of_24[no-binding-added]`: the same, adding the binding to a folder without one | fails | passes |
| `test_a_serviceaccount_made_in_a_folder_of_before_24_gets_its_token`: run 50c end to end, in apply mode | fails: 422 `token-issuer-not-bound`, with the CRC detail | passes: 200; `cmapi-issuer` live, `cmapi-token-issuer` pruned |
| `test_a_folder_already_current_keeps_the_binding_as_git_holds_it`: no churn | passes | passes; fails with the mutant that drops the kept request ID |
| `test_a_metadata_write_that_changes_nothing_is_still_no_change_in_a_folder_of_before_24` | passes | passes; fails with the mutant `if not changes` (200, auto-approved by `team-metadata`) |

The runs are in `workbench/cmapi/out-1103/`: `before.txt`, `before-vv.txt`, `after.txt`, `mutant-guard.txt`,
`mutant-keep-id.txt`, `render-parity.txt`, `core-after.txt` and `service-subset-after.txt`.

The wider runs, local:

- 31 service test files, the access, token, render and apply ones with this one: 762 passed.
- `tests/core`: 1440 passed, 117 skipped.

CI runs the full suite. Not run: CRC or kind.
