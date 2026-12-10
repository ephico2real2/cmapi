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
for every object. A file that holds that binding alone keeps Git's text, a comment or another layout too, as the renderer
keeps an object alone in its own file (`ManifestRenderer.render`, the kept objects). So a folder that is current gets back the
text Git holds: no churn. The first head wrote the file again whatever Git held, so an access write in a folder whose file
carries a comment changed it for nothing, where `main` had kept it (Codex's F2; the runs below).

The binding goes along with a change and never makes one, and neither does the Namespace's list for the issuer
(`token_accounts`). An access write changes the ServiceAccounts or their grants: one that changes neither
`serviceaccounts.yaml` nor `rolebindings.yaml` is 422 `no-change`, as a write of a namespace's `.../metadata` that changes no
key is refused although its renderer would bring the folder up to date (`Pipeline._plan_namespace`, #710). Without the check,
a merge patch that changes no key of a ServiceAccount would become an auto-approved request of the `metadata` plugin that
rewrites the binding alone (the mutant run below shows this). The first head's check, `changes.keys() <= {binding}`, kept the
old `if not changes`, which let the same patch through where Git's `namespace.yaml` lists no account: 200, `namespace.yaml`
and the binding changed, auto-approved by `team-metadata` (measured in dev). The shipped prod instance has the same policy,
`environments: ['*']` and `keyClasses: [team]` (`examples/instances/prod/approval-rules.yaml`), and a patch that changes no
key has no key class, which `ApprovalRules._matches` takes as a subset of `[team]` (read, not run in prod). Reviewer 1's
probe P2 measured the same on `main`, with `namespace.yaml` alone; reviewer 2 changed the check and added the test below.

The file is cmapi's and written whole, as every file a planner writes. A document added to it by hand goes with the next
change of the folder, now an access write's too, and apply mode prunes its object. Codex's F1 asked to refuse such a write
(409). Measured on `main` (`workbench/cmapi/review-1105-r2-notes/out/codex-probes-main.txt`): a namespace change dropped a
ServiceAccount added by hand to `token-issuer-rolebinding.yaml` and pruned it; the same for one added to `namespace.yaml`;
and an access write dropped a RoleBinding added to `serviceaccounts.yaml` and pruned it. Only the access write's issuer file
was kept, because the access planner did not write that file. So this change makes the two planners agree on the file, and
the rule it follows is `main`'s for every file cmapi writes. A refusal on the access path alone would make the two disagree.
One on both paths would cover this file alone, while `namespace.yaml`, the tier's files, `serviceaccounts.yaml` and
`rolebindings.yaml` keep the same property, and it would have cmapi police objects it did not create (the owner's decision
28). Whether cmapi should ever keep a document added by hand to one of its files is a question for every file, and a defect
of its own (sev:low, Backlog). Measured on this head: an auto-approved team-key change of a
ServiceAccount pruned a RoleBinding held in the issuer's file (`workbench/cmapi/review-1105-r2-notes/out/probes-head.txt`,
C4).

Nothing else changes:

- **Plan hash and dry run.** The file is part of the plan's `files` and `changes` as any other.
- **The confirming read and apply mode.** The binding is a RoleBinding, one of the `WRITTEN_KINDS`. `check_plan`,
  `read_plan` and the prune compare `files` with `previous`, whatever the plugin. This is the same path a namespace change
  takes; req-20261210-0004 took it on CRC. Locally, a ServiceAccount create in a folder of before #24 and in one with no
  binding ended synced on the confirming read ("1 removed object absent" for the old binding), and `GET .../drift` then
  answered `in-sync` with no difference (`workbench/cmapi/review-1105-r2-notes/out/probes-head.txt`, C1).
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

The reviewers' run (`workbench/cmapi/review-1105-notes/scripts/parity.py`: 24 shapes, `changes_quota` true and false, the
request ID given and `(planned)`) found 76 of 96 the same with the reviewers' fixes (84 on the first head). The 20 that differ
are five shapes of a binding edited by hand. In three, this one writes the issuer's binding with the request's ID:

- no request ID: `main` raises `KeyError`, as above;
- `annotations: null`: `main` raises `AttributeError: 'NoneType' object has no attribute 'pop'` (`_without_request_id`);
- a request ID that is no string (`123`): `main` writes it back, which no cluster takes: "The keys and the values in the map
  must be strings" (Kubernetes, Annotations, https://kubernetes.io/docs/concepts/overview/working-with-objects/annotations/,
  fetched 2026-12-10).

In the other two, the current binding in flow style and with its keys in another order, this one keeps Git's text and
`main` wrote it again: the same object, so no change (Codex's F2).

`cmapi/tests/core/test_token_issuer_file_1103.py` holds these shapes; a binding that differs in its subject, role, namespace,
label or instance; a document added by hand, which goes; and the rule for two copies, the last in the folder's order
deciding the kept ID, as the renderer's loop reads them.

## Tests

`cmapi/tests/service/test_issuer_binding_1103.py` (PostgreSQL 16, local; no cluster):

| Test | Before the fix | After |
|---|---|---|
| `test_every_access_write_writes_the_issuer_binding_of_24[before-24-changed]`: all eight access writes replace the old binding, with the namespace renderer's text | fails: `None` for each write | passes |
| `test_every_access_write_writes_the_issuer_binding_of_24[no-binding-added]`: the same, adding the binding to a folder without one | fails | passes |
| `test_a_serviceaccount_made_in_a_folder_of_before_24_gets_its_token`: run 50c end to end, in apply mode | fails: 422 `token-issuer-not-bound`, with the CRC detail | passes: 200; `cmapi-issuer` live, `cmapi-token-issuer` pruned |
| `test_a_folder_already_current_keeps_the_binding_as_git_holds_it`: no churn | passes | passes; fails with the mutant that drops the kept request ID |
| `test_a_metadata_write_that_changes_nothing_is_still_no_change_in_a_folder_of_before_24` | passes | passes; fails with the mutant `if not changes` (200, auto-approved by `team-metadata`) |
| `test_a_metadata_write_that_changes_nothing_is_no_change_where_the_namespace_lists_no_account[before-24]`, `[no-binding]` (reviewer 2) | fails on the first head and with `if not changes`: 200, `namespace.yaml` and the binding changed, auto-approved by `team-metadata` | passes |
| `test_a_current_binding_with_a_comment_keeps_gits_text` (Codex's F2, reviewer 2) | fails on the first head: each access write changes the file | passes |

`cmapi/tests/core/test_token_issuer_file_1103.py` (reviewer 1, updated by reviewer 2), `token_issuer_file` alone: 13 pass.
On the first head, `test_a_current_binding_in_another_layout_keeps_gits_text` fails (F2) and the other 12 pass. 3 fail under
the mutant that reads the kept ID as `main`'s loop does: KeyError for no request ID, AttributeError for `annotations: null`,
and `123` kept. On `main` the file cannot import `token_issuer_file`.

The runs are in `workbench/cmapi/out-1103/`: `before.txt`, `before-vv.txt`, `after.txt`, `mutant-guard.txt`,
`mutant-keep-id.txt`, `render-parity.txt`, `core-after.txt` and `service-subset-after.txt`.

The wider runs, local:

- 31 service test files, the access, token, render and apply ones with this one: 762 passed.
- `tests/core`: 1440 passed, 117 skipped.

CI runs the full suite. Not run: CRC or kind.
