"""PR #1206's review (#1202), reviewer 2: which UID the 409 of a delete names, and what a request says while it waits.

No PostgreSQL: the `pruning` case of test_prune_uid_1155_review, whose storage, lease and cluster are doubles.

Kubernetes v1.31.4 writes a failed UID precondition of a delete in two wordings (fetched 2026-12-19; v1.35.0 has the same):
- "Precondition failed: UID in precondition: %v, UID in object meta: %v"
  https://github.com/kubernetes/kubernetes/blob/v1.31.4/pkg/registry/core/namespace/storage/storage.go#L155-L160
  https://github.com/kubernetes/kubernetes/blob/v1.31.4/staging/src/k8s.io/apiserver/pkg/storage/interfaces.go#L146-L151
- "the UID in the precondition (%s) does not match the UID in record (%s). The object might have been deleted and then
  recreated"
  https://github.com/kubernetes/kubernetes/blob/v1.31.4/staging/src/k8s.io/apiserver/pkg/registry/rest/delete.go#L85-L86
The Namespace's delete reaches the second through the generic store (storage.go#L254), for a namespace that is terminating
with no finalizer left.
"""
import json

import pytest

from cmapi.core.clients.kube import KubeError
from test_prune_resource_version_1202 import version_conflict
from test_prune_uid_1155_review import NEW, OLD, namespace, pruning  # noqa: F401  (pruning is a fixture)

THIRD = "33333333-3333-4333-a333-333333333333"
OBJECT_META = f"Precondition failed: UID in precondition: {OLD}, UID in object meta: {NEW}"
IN_RECORD = (f"the UID in the precondition ({OLD}) does not match the UID in record ({NEW}). The object might have been "
             "deleted and then recreated")


def status(message):
    """The body of the API server's 409, as KubeClient gives it to KubeError."""
    return json.dumps({"kind": "Status", "apiVersion": "v1", "metadata": {}, "status": "Failure", "reason": "Conflict",
                       "message": f'Operation cannot be fulfilled on namespaces "payments-dev": {message}', "code": 409})


@pytest.mark.parametrize("message", [OBJECT_META, IN_RECORD])
def test_the_found_uid_is_read_from_each_wording_of_a_failed_uid_precondition(message):
    assert KubeError(409, "namespaces", status(message)).found_uid == NEW


@pytest.mark.parametrize("message", [
    "Precondition failed: ResourceVersion in precondition: 2, ResourceVersion in object meta: 3",
    "the ResourceVersion in the precondition (2) does not match the ResourceVersion in record (3). The object might have "
    "been modified"])
def test_a_failed_version_precondition_names_no_uid(message):
    assert KubeError(409, "namespaces", status(message)).found_uid is None


def test_the_409_note_names_the_uid_that_the_api_server_found_not_a_later_reads(pruning):
    """#1052, and #1155's review (F3): the note says which UID the API server found. The read after the 409 can find a third
    namespace under the name, and that one is not what the server refused the delete for."""
    case = pruning()
    case.deliverer.get_object.side_effect = [case.live, namespace(case.name, THIRD)]
    case.deliverer.delete.side_effect = KubeError(409, "namespaces", status(OBJECT_META))
    case.run()
    note = case.events[-1].note
    assert case.row.status == "sync_failed" and f"finding UID {NEW} under the name" in note, note


def test_a_namespace_gone_after_the_conflict_is_never_a_timeout(pruning):
    """The clock that an outage started is at its end when the conflict comes, and the namespace is gone by then. That is
    the end the request waits for: the next poll confirms it, and the request never says the namespace could not be deleted."""
    case = pruning()
    version_conflict(case, lambda: case.kube.delete("Namespace", None, case.name))
    case.job.payload["unreachable_since"] = "2000-01-01T00:00:00+00:00"
    case.run()
    assert case.row.status == "awaiting_prune", case.events[-1].note
    case.run()
    assert case.row.status == "synced" and not case.job.payload
    case.deliverer.delete.assert_called_once()
