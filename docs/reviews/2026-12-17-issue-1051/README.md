# Decision record: #1051, every delete's prune removes the Namespace its plan recorded, and no other

Author: Fable 5.2 (implementer, owner decision 57). Parent: #765 (PR #1047). It also closes #1052, the same line of code.

## The defect

In `apply` delivery the worker deletes the Namespace of a merged delete after an operator's `POST /admin/prune:confirm`
(`prune`, `cmapi/src/cmapi/jobs/watch_sync.py`). Only cluster-onboard's smoke delete sent a UID with that delete (#765). Every
other delete was sent by name. A namespace that someone deleted and made again under the same name, between the delete's plan
and the prune, was deleted with everything in it. The check before it (`cmapi.net/managed: "true"`) does not stop that: a
namespace made again from the same manifest carries the label.

Measured on `main` (`c2d8bb98`) by this change's tests: 5 of 5 failed. Three of them end with the replacement, or a namespace
with no UID on record, deleted.

## Sources (fetched 2026-12-17)

- Kubernetes API reference, DeleteOptions, https://kubernetes.io/docs/reference/kubernetes-api/common-definitions/delete-options/
  (last modified December 17, 2026): `preconditions`: "Must be fulfilled before a deletion is carried out. If not possible, a
  409 Conflict status will be returned."
- Kubernetes API reference, Preconditions, https://kubernetes.io/docs/reference/kubernetes-api/definitions/preconditions-v1-meta/
  (last modified December 17, 2026): "Preconditions must be fulfilled before an operation (update, delete, etc.) is carried
  out." `uid`: "Specifies the target UID."
- kubernetes/kubernetes `release-1.31` (OpenShift 4.18's Kubernetes), `pkg/registry/core/namespace/storage/storage.go`,
  `Delete`: a UID that is not the namespace's answers
  `apierrors.NewConflict(..., fmt.Errorf("Precondition failed: UID in precondition: %v, UID in object meta: %v", ...))`.
  The same function answers a namespace that is already terminating with the namespace and no error, so a 409 to this delete
  is the precondition's. (This retracts what the implementer first assumed from memory: that a terminating namespace also
  answers 409. The 1.31 source refutes it.)

## Decisions

| # | Decision | Why |
|---|---|---|
| 1 | One path. The smoke delete's precondition (`KubeClient.delete(..., uid=)`, #765) now serves every delete. The only difference is where the UID comes from: the smoke delete's from its own create's record, every other delete's from its plan | The issue's mandate: reuse #1047's mechanism, no second one |
| 2 | The UID is read when the delete is planned, by a live read (`Pipeline.live_namespace_uid`), and stored as the plan's fact `namespaceUid`. The three planners of a delete record it: `_plan_delete` (a person's delete, an expiry delete, the smoke delete), `plan_rebuild`, and the revert of a create (`jobs/open_pr.py`) | The approvers judge the namespace as the plan read it (its age, its pods and PVCs), so that object is the one approved. A live read, not the watch cache, which may be behind. A cluster that does not answer is 503, as the plan's count of pods and PVCs already is, on the line before |
| 3 | The prune compares the recorded UID with the UID that the reader and the deliverer each read, and refuses a difference before any write. The UID is still sent as the precondition, for a replacement made between those reads and the delete; the API server's 409 is refused the same way, with the server's text in the note (#1052) | The read gives a clear note in the common case; the precondition closes the window that no read can |
| 4 | A refusal uses the existing path (`_not_managed`): nothing is deleted, the request is `sync_failed`, and the note names both UIDs and what a person does: `:revert` to keep the namespace, or delete it by hand and `:retry`, which reads its absence | No new state or event |
| 5 | **A delete planned before this change** has no `namespaceUid`. Its prune refuses, with the same two ways forward. The same holds for a delete whose plan found no namespace on the cluster, when one is there at the prune | cmapi cannot tell that the namespace is the one approved, and the owner's rule is never to delete what cmapi did not create. The cost is one manual step for the deletes in `awaiting_prune` at the upgrade. Recording the UID at the prune instead would bind the delete to whatever is there then, which is the defect |
| 6 | `namespaceUid` is not added to `KNOWN_FACTS` (`core/expression.py`) | It is a record for the prune, not something an approval rule should read; a rule that names it is refused at load, as for `smokeCreate` |

## What it does not cover

- `argocd` and `gitops` delivery: cmapi sends no delete there (Argo CD or the deliverer prunes), so there is no delete of
  cmapi's to bind. In those modes a managed replacement under the name keeps the request waiting, as before.
- A real cluster: the precondition's 409 is proven on the fake cluster only (`FakeKube.delete`, written from the source
  quoted above). CRC delivers in `apply` mode, so a CRC run can prove it.

## After review (reviewer 1 Codex gpt-6.3-astra, reviewer 2 Opus 5.5)

| # | Change | Why |
|---|---|---|
| 7 | The plan reads the Namespace live before and after it counts the pods and PVCs, with one client, and records the age, the counts and the UID of that one object (`Pipeline.delete_facts`). A UID that changed between the two reads is 412 | A namespace replaced while the delete was planned gave the plan the old one's counts and the new one's UID: the approval was decided for one object and bound to another. The age and the expiry delete's `Prune=confirm` check now read the same live object, not the watch cache |
| 8 | The expiry delete is opened only when the plan's UID is the one the expiry check scanned (412 otherwise; the next check reads again) | The scan's dates and notices were for the object it read |
| 9 | An answer for an existing Namespace without a usable UID is 503 at the plan, and the prune compares the reader's and the deliverer's UID each against the record, naming which read differed | It read as "no namespace" at the plan, and the prune's set of UIDs failed on a malformed one and lost which read disagreed |
| 10 | A Terminating Namespace whose UID is known to differ from the record is refused at once. A Terminating one with the recorded UID, or with none on record, is waited for, as before | Someone else's delete of another object under the name could hold the request for ever |
| 11 | The 409's note starts with the outcome and both UIDs: the recorded one and the one the API server names in its message (`KubeError.found_uid`), or `unknown` | The note kept only the first 200 characters of the error, which cut the second UID, and a smoke step quotes only 200 characters of the note. Both of Kubernetes' checks write "UID in object meta: <uid>" (release-1.31 `pkg/registry/core/namespace/storage/storage.go` Delete, and `staging/src/k8s.io/apiserver/pkg/storage/interfaces.go` `Preconditions.Check`, fetched 2026-12-18) |

The claim of decision 1 is narrowed: cluster-onboard's smoke delete keeps the UID of its own create's record (#1047), and does
not also require the plan's `namespaceUid`.

## Proof

`cmapi/tests/service/test_prune_uid_1051.py`, PostgreSQL 16, the fake cluster, `apply` mode: 5 failed on `main`
(`c2d8bb98`), 5 passed with the change.

93 related service files (deletes, prunes, reverts, reconcile, expiry, the smoke test, the deliverers) with the change: 1922
passed, 4 failed, 8 skipped. The 4 were tests, not the code: three test doubles of the deliverer whose `delete` took no
`uid`, and the smoke test that expected the precondition's 409 to reach the generic failure path (#1052's defect). After
those four were updated, the 14 files of the prune and of the changed tests: 290 passed. Doc citations: 13 moved, 0 problems.
