# #924: apply mode writes and prunes only the kinds that cmapi writes

**Severity:** Medium, security: the write scope of the only cluster write path. It predates PR #901. Found by reviewer 2 of
PR #901 (observation C). Parent: #23.

## What was wrong

`_outside` (`cmapi/src/cmapi/core/sync.py`) admitted every namespaced kind of `RESOURCES`, the client's table of API paths,
as a kind that a delivery may write or delete. That table also holds the kinds cmapi only reads: Pod and
PersistentVolumeClaim (capacity), PolicyReport (the policy view) and, since PR #901, Role and ClusterRole. #901 refused Role
and ClusterRole by name; the other three still passed. A folder is whatever Git holds, and the renderer keeps
`serviceaccounts.yaml` and `rolebindings.yaml` as Git holds them, and drops each file it does not write. So:

- a Pod that a person added to `serviceaccounts.yaml` was server-side applied by the deliverer, and
- a Pod in a hand-written `pod.yaml` was deleted from the cluster at the namespace's next change, because the renderer drops
  that file and the prune deletes each object the plan removes.

Both were measured on PostgreSQL through both apply paths, before the fix (see "Tests").

## The fix

| File | Change |
|---|---|
| `cmapi/src/cmapi/core/render/manifests.py` | `WRITTEN_KINDS`: Namespace and the token issuer's RoleBinding (the renderer), `OBJECT_FILE_STEM` (ResourceQuota, LimitRange), `ACCESS_KINDS` (ServiceAccount, RoleBinding) |
| `cmapi/src/cmapi/core/access.py` | `ACCESS_KINDS`, the kind of each access file; `AccessFolder.read` and `ACCESS_FILES` take it from there |
| `cmapi/src/cmapi/core/sync.py` | `_not_written` refuses a kind outside `WRITTEN_KINDS` with `kind-not-written`; `scoped_documents` (apply) and `scoped_removals` (prune) check it before `_outside`, so every refused kind has the code (review); `scoped_documents` also refuses a write whose apiVersion is not its path's (`_other_version`, review); `check_plan` checks every write and every removal before the first write |
| `cmapi/src/cmapi/jobs/apply.py`, `jobs/watch_sync.py` | Both paths call `check_plan` before the first write |
| `cmapi/src/cmapi/core/docs.py`, `core/problem_docs.py` | The problem type `kind-not-written` (409), returned by no operation, documented at `/problems/kind-not-written` |
| `cmapi/src/cmapi/core/clients/kube.py` | The comment that called `RESOURCES` the set a delivery may write |

## Decisions

**D1: an allowlist of the kinds cmapi writes, apart from the read table.** As the issue asks. The design states what a folder
holds (docs/01, "What cmapi writes to Git": `namespace.yaml`, one file per ResourceQuota and LimitRange,
`serviceaccounts.yaml`, `rolebindings.yaml`, `token-issuer-rolebinding.yaml`), and the deliverer is granted exactly those
five resources (`deploy/manifests/environments/crc/deliverer/00-cmapi-deliverer.yaml`). Kubernetes' least-privilege rule:
"Only permissions explicitly required for their operation should be used" (kubernetes.io, RBAC Good Practices, "Least
privilege", <https://kubernetes.io/docs/concepts/security/rbac-good-practices/>, fetched 2026-12-04). Argo CD names the
same pattern for a deliverer: AppProject `namespaceResourceWhitelist`, "Deny all namespaced-scoped resources from being
created, except for Deployment and StatefulSet" (<https://argo-cd.readthedocs.io/en/stable/operator-manual/project.yaml>,
fetched 2026-12-04). On CRC the ClusterRole already refuses a Pod; cmapi's own check makes the rule hold for a deliverer
with wider grants, and refuses before the first write instead of after part of the plan.

**D2: one source of truth.** `WRITTEN_KINDS` is built beside the renderer from its tables, and
`test_the_written_kinds_are_the_kinds_the_renderers_write_and_the_deliverer_may_write` holds it equal, in both directions,
to the kinds a namespace with a ServiceAccount and a grant has in Git, the kinds the deliverer applied for it, and the
resources the deliverer's ClusterRole may create. A kind added to one and not the others fails that test.

**D3: removals are checked before the first write too.** Before, `prune_objects` refused after `apply_folder` had written:
the request ended `sync_failed` with the plan applied in part. Now `check_plan` refuses the whole plan first, so the PR path
ends `failed` with nothing applied and the merged path `sync_failed` with nothing written. This changes one case that #756
already refused (a removed kind with no API path, such as a ConfigMap): it is now refused before the apply rather than after.
`apply_folder` and `prune_objects` still check on their own, as the one write path. The PR case of
`test_apply_prune_scope_754.py::test_a_removed_object_that_names_another_namespace_is_never_deleted_there` expected the old
order (applied, then `sync_failed`); it now expects `failed` with nothing applied, and its merged case is unchanged.

**D4: the drift view and the read are unchanged.** `_outside` keeps its checks and its words; the drift getter
(`plugins/sync`) and `read_plan` still read a Pod a folder holds. Only the writes and the deletes are scoped.

**D5: a problem code, returned by no operation.** The apply runs in the worker, so no HTTP answer carries it. As
`prune-confirmation-missing` and `expiry-delete-already-opened` are, the code is registered so that
`/problems/kind-not-written` documents it, and the note of the request names it.

**Out of scope:** the API-group check of a prune (B9, Low) stays with #753: the allowlist matches the kind's name, not its
group. Plan-time refusal (a 409 at submit) was not added: the plan does not know the delivery mode, and in gitops and argocd
modes the deliverer applies the folder with its own grants.

## Tests

`cmapi/tests/service/test_apply_kind_scope_924.py`, 12 cases, run on PostgreSQL 16 at `127.0.0.1:55432/cmapi_fp_924` with
`venv-merged`. No cluster was used: the cluster is `FakeKube`.

- On `origin/main` at `06568806` with only the test added: 12 failed. The deliverer wrote a Pod (PR path and merged path),
  deleted a Pod (both paths), seven unit cases did not raise (Pod, PVC and PolicyReport in apply and in prune, and the
  three together), and `WRITTEN_KINDS` did not exist.
- With the fix: 12 passed.

The cases:

- `test_a_kind_cmapi_only_reads_refuses_the_whole_apply_before_the_first_write` (Pod, PVC, PolicyReport),
  `test_a_folder_with_a_pod_a_pvc_and_a_policy_report_writes_nothing` and
  `test_a_removal_of_a_kind_cmapi_only_reads_is_refused_before_the_first_delete` (Pod, PVC, PolicyReport);
- `test_a_pod_kept_in_a_folder_file_is_never_applied` and `test_a_pod_whose_file_the_change_drops_is_never_deleted`, each
  through the PR path and the merged path;
- `test_the_written_kinds_are_the_kinds_the_renderers_write_and_the_deliverer_may_write` (D2).
