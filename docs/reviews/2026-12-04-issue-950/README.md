# #950: the drift read honours `cmapi.net/unmanaged-exception`

Written by Opus 5.5, 2026-12-04.

## What was asked

Since #948 (#935), `GET .../namespaces/{ns}/drift` lists each Role and RoleBinding of the namespace that Git does not hold,
and each one made the state `drift`. Adoption leaves a namespace's RoleBindings unmanaged (docs/02, adoption: "Not adopted:
ServiceAccounts, RoleBindings, SCC grants (they stay unmanaged ...)"), and cmapi has no route that adopts a RoleBinding, so an
adopted namespace with hand-made bindings never read `in-sync` again (reviewer 2 of #948).

The owner, decision 25 (2026-12-04), on #950: "honour cmapi.net/unmanaged-exception in the drift read, as docs/02's provenance
rule ('An exception is acknowledged by an annotation on the object itself (cmapi.net/unmanaged-exception), never by an
allowlist inside cmapi') and plugins/rbac_read already do. An acknowledged binding is listed but does not make the state
drift. Record-at-adoption is rejected (an allowlist inside cmapi)."

## What it does

- A Role or RoleBinding that Git does not hold and that carries `cmapi.net/unmanaged-exception` is still a difference, with
  the annotation's value as its new `exception` field (`DriftDifference.exception`, as `BindingView.exception` of the live
  RBAC reads). It does not by itself make the state `drift`: `state` is `drift` when a drifted key, or a difference whose
  `exception` is null, is left.
- The annotation is read one way for both reads: `core/access.py`, `exception_of` (the value, or None when it is absent or
  empty), which `core/live_read.py` `binding_row` and `core/plan_read.py` `unheld_rbac` call. The constant moved from
  `core/clients/access.py` to `core/access.py` beside it, because `plan_read` is pure (tests/core runs it without the
  Kubernetes client) and `core/clients/access.py` imports the client. An empty value acknowledges nothing, as `binding_row`
  already read it (`.get(...) or None`).
- What the annotation does not do: it acknowledges only the object it is on. On an object that Git holds it changes nothing
  (that object is cmapi's, so its difference from Git stays drift); it never hides a difference of another object, a
  drifted key, or a list the cluster refused (`Role/*`, `RoleBinding/*`). The three RoleBindings OpenShift makes in every
  namespace stay left out, as before.
- `Difference.view()` is unchanged: the reads that end a request (`read_plan` in `jobs/watch_sync.py` and `ops/`) never set
  `exception`, and their recorded differences keep their shape.

## Who may acknowledge, and what that means

Whoever may write the object may write its annotations. Kubernetes, RBAC, "User-facing roles",
https://kubernetes.io/docs/reference/access-authn-authz/rbac/ (read 2026-12-04): admin "If used in a RoleBinding, allows
read/write access to most resources in a namespace, including the ability to create roles and role bindings within the
namespace." So a ServiceAccount granted admin can make a RoleBinding and acknowledge it in the same write, turning the state
from `drift` to `in-sync`. It cannot hide the object: the row stays in `differences` with the value it wrote, and for a
RoleBinding `GET .../rolebindings` shows the same `exception`. cmapi does not check the value; it says who acknowledged the exception and
why only as far as its writer put that in.

Two limits, found by reviewer 1 (`cmapi/tests/service/test_review_966_r1.py`). The ServiceAccount can acknowledge any Role or
RoleBinding of the namespace that Git does not hold, not only one it made. And the acknowledgement is of the object by its
name, not of what it grants: after it, a change of the RoleBinding's subjects or of the Role's rules leaves the state
`in-sync` and the row the same. `GET .../rolebindings` and `.../roles` show what the object grants now.

This is the design's choice, not a gap: docs/02 puts the acknowledgement "on the object itself ... never by an allowlist
inside cmapi", and the owner rejected the allowlist (record at adoption). It is the same trade Argo CD makes with its own
per-object annotation. Argo CD, "Compare Options", "Ignoring Resources That Are Extraneous",
https://github.com/argoproj/argo-cd/blob/master/docs/user-guide/compare-options.md (last changed in a864d7052fa0, read
2026-12-04): "You may wish to
exclude resources from the app's overall sync status under certain circumstances ... This can be done by adding this
annotation on the resource you wish to exclude: `argocd.argoproj.io/compare-options: IgnoreExtraneous`", and "This only
affects the sync status." cmapi goes one step further than that page states: the acknowledged object stays listed with the
value, so a reader sees each exception and its reason. docs/02's provenance rule now says so plainly.

## Proof

`cmapi/tests/service/test_drift_exception_950.py`, on the two stand-in clusters of `test_live_reads_15.py`, PostgreSQL 16
`cmapi_fp_935`: an acknowledged RoleBinding (listed with its value, `in-sync`), the same without the annotation (`drift`), an
acknowledged Role, an empty value (`drift`), an unacknowledged object beside an acknowledged one (`drift`, both listed), an
acknowledged object beside a quota that differs from Git (`drift`), the annotation on a RoleBinding Git holds (`drift`, no
exception), and the platform's bindings left out beside an acknowledged one.

| Run | Before (origin/main b6fab6b0, the new test file only) | After |
|---|---|---|
| `test_drift_exception_950.py` | 8 failed (`'drift' == 'in-sync'`, `KeyError: 'exception'`, the rows without `exception`) | 8 passed |
| `test_drift_unheld_rbac_935.py` (its rows now carry `"exception": null`) | - | 7 passed |
| `test_live_reads_15.py` (two drift rows carry `"exception": null`) | - | 34 passed |
| tests/core `test_read_plan_751.py`, `test_removed_objects_754.py`, `test_read_plan_review_1130.py` | - | 17, 6, 4 passed |
| `test_api_contract.py`, `test_api_samples.py`, `test_api_docs.py`, `test_doc_citations.py` | - | 7, 3, 26, 23 passed |

The samples' scenario adds one acknowledged RoleBinding, `vendor-support`, before the drift sample. Only
`sync_namespace_drift` was taken from a run with `CMAPI_WRITE_SAMPLES=1` (its `readAt` kept as main had it); every other
sample is kept as main has it, as #935 did. Then the contract (`CMAPI_WRITE_CONTRACT=1`, `-k committed_contract`), docs/04's
examples (`scripts/api-examples-doc.py --write`, `--check` ok) and the portal's types (`npm run -s api:types`, `--check` ok)
were written again. Citations: `scripts/doc-citations.py --relocate` moved four docs/16 citations of `core/access.py`; no cited
text changed; `--check` 0 problems. Evidence: `evidence/`.

**Not run:** CRC and kind (no cluster touched); the portal's `tsc` and its browser checks (the portal reads no drift field;
the generated types only gain `exception`); the full service suite (CI is the gate). The live Claude Doc "Technical Design
v2" needs the same docs/02 edits; the coordinator makes them.
