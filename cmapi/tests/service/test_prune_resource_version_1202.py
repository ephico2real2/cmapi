"""A Namespace can lose its managed label without changing its UID (#1202).

Kubernetes checks both DeleteOptions preconditions before a Namespace delete and passes
both to GuaranteedUpdate (v1.31.4, source quoted in #1202 on 2026-12-19):
https://github.com/kubernetes/kubernetes/blob/v1.31.4/pkg/registry/core/namespace/storage/storage.go#L154-L180
"""
import json
from copy import deepcopy
from functools import partial

import httpx
import pytest

from cmapi.core.clients.kube import ClusterUnreachable, KubeClient, KubeError
from test_flow import run_jobs
from test_prune_uid_1051 import KEY, confirm_prune, delete_awaiting_prune, view
from test_prune_uid_1155_review import NEW, OLD, pruning


def racing_server(case, monkeypatch, change):
    """Race the first DELETE. The reader saw an older version than the deliverer."""
    case.live["metadata"]["resourceVersion"] = "reader"
    read = case.kube.get_object
    monkeypatch.setattr(case.kube, "get_object", lambda *args: deepcopy(read(*args)))
    sent = []

    def handle(request):
        meta = case.live["metadata"]
        if request.method == "GET":
            if not sent:
                meta["resourceVersion"] = "first"
            return httpx.Response(200, json={"metadata": meta})
        assert request.method == "DELETE"
        conditions = json.loads(request.content)["preconditions"]
        sent.append(conditions)
        if len(sent) == 1:
            change(meta)
            meta["resourceVersion"] = "second"
        if any(meta[key] != value for key, value in conditions.items()):
            return httpx.Response(409, json={"reason": "Conflict"})
        case.kube.delete("Namespace", None, case.name)
        return httpx.Response(200)

    monkeypatch.setattr(httpx, "Client", partial(httpx.Client, transport=httpx.MockTransport(handle)))
    case.ctx.deliverer_factory = lambda cid: KubeClient(cid, "https://test.invalid", "test-marker")
    return sent


@pytest.mark.parametrize("smoke", [False, True])
def test_label_removed_before_delete(pruning, monkeypatch, smoke):
    case = pruning(smoke)
    sent = racing_server(case, monkeypatch, lambda meta: meta.pop("labels"))
    case.run()
    live = case.kube.get_object("Namespace", None, case.name)
    assert live is not None and "labels" not in live["metadata"]
    assert sent == [{"uid": OLD, "resourceVersion": "first"}]
    assert case.row.status == "sync_failed" and "not cmapi-managed" in case.events[-1].note
    assert all(e.event != "pruned" for e in case.events)


def test_status_change_retries_at_next_poll(pruning, monkeypatch):
    case = pruning()
    sent = racing_server(case, monkeypatch, lambda meta: None)
    case.run()
    assert case.row.status == "awaiting_prune"
    case.jobs.retry.assert_called_once()
    assert case.events[-1].event == "prune_waiting" and "resourceVersion" in case.events[-1].note
    assert sent == [{"uid": OLD, "resourceVersion": "first"}]
    # Another update after the conflict read. The next DELETE must use the next poll's GET.
    case.live["metadata"]["resourceVersion"] = "third"
    case.run()
    assert sent[1:] == [{"uid": OLD, "resourceVersion": "third"}]
    assert case.row.status == "synced" and not case.job.payload
    assert sum(e.event == "pruned" for e in case.events) == 1


def test_replacement_with_opaque_conflict_is_refused(pruning, monkeypatch):
    case = pruning()
    racing_server(case, monkeypatch, lambda meta: meta.update(uid=NEW))
    case.run()
    assert case.kube.get_object("Namespace", None, case.name)["metadata"]["uid"] == NEW
    assert case.row.status == "sync_failed"
    assert all(part in case.events[-1].note for part in ("409", OLD, NEW, "nothing deleted"))
    case.jobs.retry.assert_not_called()


def test_repeated_conflicts_time_out_even_with_a_misleading_message(pruning):
    case = pruning()
    meta = case.live["metadata"]
    meta["resourceVersion"] = "1"

    def conflict(*args, **kwargs):
        meta["resourceVersion"] = str(int(meta["resourceVersion"]) + 1)
        raise KubeError(409, "namespaces", f"UID in object meta: {NEW}")

    case.deliverer.delete.side_effect = conflict
    case.run()
    assert case.row.status == "awaiting_prune"
    assert "unreachable_since" in case.job.payload
    case.job.payload["unreachable_since"] = "2000-01-01T00:00:00+00:00"
    case.run()
    assert case.row.status == "sync_failed"
    assert "resourceVersion" in case.events[-1].note and NEW not in case.events[-1].note
    case.jobs.done.assert_called_once_with(case.job)


def test_unreachable_conflict_read_uses_the_same_clock(pruning):
    case = pruning()
    case.live["metadata"]["resourceVersion"] = "1"
    case.deliverer.delete.side_effect = KubeError(409, "namespaces", "conflict")
    case.deliverer.get_object.side_effect = [case.live, ClusterUnreachable("offline")]
    case.run()
    assert case.row.status == "awaiting_prune" and "unreachable_since" in case.job.payload
    case.deliverer.close.assert_called_once()


@pytest.mark.parametrize("target", [None, {}, {"resourceVersion": ""}, {"resourceVersion": 1}])
def test_no_delete_without_a_checked_version(pruning, target):
    case = pruning()
    if target is not None:
        target = {"metadata": {"uid": OLD, "labels": {"cmapi.net/managed": "true"}, **target}}
    case.deliverer.get_object.return_value = target
    case.run()
    case.deliverer.delete.assert_not_called()
    assert case.row.status != "synced"


@pytest.mark.parametrize("remove_label", [True, False])
def test_confirmed_prune_across_transactions(world, monkeypatch, remove_label):
    """Exercise the persisted job, event history and request through the service."""
    _, ctx, _, kube, _, _ = world
    rid = delete_awaiting_prune(world)
    send = kube.delete

    def race(*args, **kwargs):
        monkeypatch.setattr(kube, "delete", send)
        meta = kube.objects[KEY]["metadata"]
        meta["resourceVersion"] = "changed"
        if remove_label:
            meta["labels"].pop("cmapi.net/managed")
        return send(*args, **kwargs)

    monkeypatch.setattr(kube, "delete", race)
    confirm_prune(world)
    assert run_jobs(ctx, limit=1) == ["prune"]
    assert KEY in kube.objects
    if remove_label:
        assert view(world, rid)["status"] == "sync_failed"
    else:
        assert view(world, rid)["status"] == "awaiting_prune"
        assert run_jobs(ctx, limit=1) == ["prune"]
        assert KEY not in kube.objects and view(world, rid)["status"] == "synced"
