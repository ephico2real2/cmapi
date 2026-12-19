"""#1157 and #1165: two defects of jobs/watch_sync.py, each proven with the service fakes and the real state machine.

#1157: a prune whose reader answers while the deliverer is unreachable must still end at syncTimeout. docs/01 gives
awaiting_prune the move "sync_failed (the cluster cannot be read for `syncTimeout`)". Before the fix the reader's answer
cleared the clock on every poll, so the deliverer's failure always started a new one and the request kept its lock.

#1165: a Pod or a PersistentVolumeClaim in a folder is read with the reader's list and an exact name, as ServiceAccounts
and RoleBindings are. Every shipped reader grants list, not get, on both kinds, so a named GET answers 403 and the read
reported an object that exists as unreadable."""
from __future__ import annotations

import importlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from cmapi.core.clients.kube import ClusterUnreachable, KubeError
from cmapi.core.lifecycle import State, transition
from cmapi.core.plan_read import read_plan
from conftest import FakeKube

watch = importlib.import_module("cmapi.jobs.watch_sync")
UID = "11111111-1111-4111-a111-111111111111"
TIMEOUT = 30


def _namespace(name: str) -> dict:
    return {"apiVersion": "v1", "kind": "Namespace",
            "metadata": {"name": name, "uid": UID, "labels": {"cmapi.net/managed": "true"}}}


def _confirmed_delete(monkeypatch, *, name: str, on_cluster: bool, confirmed: bool, deliverer) -> SimpleNamespace:
    """A delete in awaiting_prune in apply mode. The reader is a FakeKube; `deliverer` is what the deliverer factory does."""
    kube = FakeKube()
    if on_cluster:
        kube.apply(_namespace(name))
    row = SimpleNamespace(request_id="delete", cluster_id="CRC", action="delete", namespace=name,
                          status="awaiting_prune", plan={"facts": {"namespaceUid": UID}})
    events = [SimpleNamespace(event="prune_confirm", note="confirmed")] if confirmed else []
    repo, jobs = Mock(), Mock()
    repo.get.return_value = row
    repo.events.side_effect = lambda request_id: events

    def move(request, event, by, note):
        request.status = transition(State(request.status), event).after.value

    repo.move.side_effect = move
    monkeypatch.setattr(watch, "RequestRepo", lambda s: repo)
    monkeypatch.setattr(watch, "JobRepo", lambda s: jobs)
    cache = SimpleNamespace(client=kube)
    ctx = SimpleNamespace(
        registry=SimpleNamespace(cache=lambda cluster_id: cache, get=lambda cluster_id: SimpleNamespace(policy=None)),
        delivery=SimpleNamespace(mode_for=lambda policy: "apply", poll_seconds=1, sync_timeout_seconds=TIMEOUT),
        deliverer_factory=lambda cluster_id: deliverer(kube),
        pipeline=SimpleNamespace(workload_counts=lambda *a, **kw: (0, 0)))
    job = SimpleNamespace(job_id=1, request_id="delete", payload={}, attempts=1, last_error=None)
    return SimpleNamespace(ctx=ctx, row=row, job=job, jobs=jobs, kube=kube, run=lambda: watch.prune(ctx, None, job))


def _no_deliverer(kube):
    raise ClusterUnreachable("the deliverer's API server does not answer")


def _deliverer_that_cannot_read(kube):
    deliverer = Mock(wraps=kube)
    deliverer.get_object.side_effect = ClusterUnreachable("the deliverer's API server does not answer")
    return deliverer


def _stale_clock(job) -> None:
    """The clock of the first failed read, moved back past syncTimeout: as if every poll since had failed."""
    job.payload["unreachable_since"] = (datetime.now(timezone.utc) - timedelta(seconds=2 * TIMEOUT)).isoformat()


@pytest.mark.parametrize("name, on_cluster, deliverer", [
    ("payments-dev", True, _no_deliverer),                                  # the deliverer cannot be built
    ("payments-dev", True, _deliverer_that_cannot_read),                    # the deliverer cannot read what it deletes
    ("cmapi-smoke-0123456789abcdef-dev", False, _no_deliverer),             # a smoke delete's absence read
], ids=["deliverer-factory", "deliverer-read", "smoke-absence-read"])
def test_an_unreachable_deliverer_ends_the_prune_at_sync_timeout_although_the_reader_answers(monkeypatch, name, on_cluster,
                                                                                               deliverer):
    case = _confirmed_delete(monkeypatch, name=name, on_cluster=on_cluster, confirmed=True, deliverer=deliverer)
    case.run()
    assert case.row.status == "awaiting_prune"                  # within syncTimeout: a wait
    assert "unreachable_since" in case.job.payload
    _stale_clock(case.job)
    case.run()
    assert case.row.status == "sync_failed"                     # docs/01: "the cluster cannot be read for `syncTimeout`"
    case.jobs.done.assert_called_with(case.job)
    if on_cluster:
        assert case.kube.get_object("Namespace", None, name) is not None      # nothing deleted


def test_the_operators_wait_clears_the_clock(monkeypatch):
    """No prune confirmation yet: every read this poll needs succeeded, so a later outage starts its own clock."""
    case = _confirmed_delete(monkeypatch, name="payments-dev", on_cluster=True, confirmed=False, deliverer=_no_deliverer)
    case.job.payload["unreachable_since"] = "2000-01-01T00:00:00+00:00"
    case.run()
    assert case.row.status == "awaiting_prune"
    assert "unreachable_since" not in case.job.payload


def test_a_poll_whose_reads_all_succeed_is_not_ended_by_an_old_clock(monkeypatch):
    case = _confirmed_delete(monkeypatch, name="payments-dev", on_cluster=True, confirmed=True,
                             deliverer=lambda kube: Mock(wraps=kube))
    _stale_clock(case.job)
    case.run()
    assert case.row.status == "synced"                          # deleted, and a read found it gone
    assert case.kube.get_object("Namespace", None, "payments-dev") is None
    assert "unreachable_since" not in case.job.payload


def test_smoke_absence_get_times_out(monkeypatch):
    """The reader sees no smoke namespace and the deliverer's own read of it fails: that read, not only the factory, is on
    the clock (review of PR #1169, C4)."""
    name = "cmapi-smoke-0123456789abcdef-dev"
    client = _deliverer_that_cannot_read(FakeKube())
    case = _confirmed_delete(monkeypatch, name=name, on_cluster=False, confirmed=True, deliverer=lambda kube: client)
    case.run()
    client.get_object.assert_called_once_with("Namespace", None, name)
    assert case.row.status == "awaiting_prune"
    assert "unreachable_since" in case.job.payload
    _stale_clock(case.job)
    case.run()
    assert client.get_object.call_count == 2
    assert case.row.status == "sync_failed"
    case.jobs.done.assert_called_once_with(case.job)
    client.delete.assert_not_called()


@pytest.mark.parametrize("first, second", [
    ("deliverer", "counts"), ("counts", "deliverer"), ("counts", "recovered"),
])
def test_smoke_timeout_follows_incomplete_polls(monkeypatch, first, second):
    """A smoke prune has one clock: a failed workload count and a failed deliverer are the same outage, and only a poll whose
    every read succeeded ends it (review of PR #1169, finding 1)."""
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(watch, "datetime", Clock)
    monkeypatch.setattr(watch, "smoke_birth", lambda *args: UID)
    name = "cmapi-smoke-0123456789abcdef-dev"
    case = _confirmed_delete(monkeypatch, name=name, on_cluster=True, confirmed=True,
                             deliverer=lambda kube: Mock(wraps=kube))
    counts = Mock(side_effect=watch.Problem(503, "cluster-unreachable", "cannot list pods"))
    case.ctx.pipeline.workload_counts = counts
    available = case.ctx.deliverer_factory

    def poll(failure):
        case.ctx.deliverer_factory = _no_deliverer if failure == "deliverer" else available
        case.run()

    poll(first)
    assert case.row.status == "awaiting_prune"
    now += timedelta(seconds=TIMEOUT)
    if second == "recovered":
        # The reader still sees it, the deliverer sees no target: no count is needed, and every read succeeded.
        absent = Mock()
        absent.get_object.return_value = None
        case.ctx.deliverer_factory = lambda cid: absent
        case.run()
        assert case.row.status == "awaiting_prune"
        assert counts.call_count == 1
        absent.delete.assert_not_called()
        now += timedelta(seconds=1)
        poll("counts")
        assert case.row.status == "awaiting_prune"
        assert counts.call_count == 2
        now += timedelta(seconds=TIMEOUT)
        poll("counts")
    else:
        poll(second)
    assert case.row.status == "sync_failed"
    case.jobs.done.assert_called_once_with(case.job)
    assert case.kube.get_object("Namespace", None, name) is not None


@pytest.mark.parametrize("kind", ["Pod", "PersistentVolumeClaim"])
def test_a_pod_or_pvc_in_a_folder_is_read_by_the_list_the_reader_is_granted(kind):
    reader = Mock()
    reader.get_object.side_effect = KubeError(403, f"/api/v1/namespaces/dev/{kind.lower()}s/demo", "Forbidden")
    reader.list.return_value = {"items": [{"metadata": {"name": "other"}}, {"metadata": {"name": "demo"}}]}
    files = {"demo.yaml": f"apiVersion: v1\nkind: {kind}\nmetadata: {{namespace: dev, name: demo}}\n"}

    found = read_plan(watch._live(reader), "dev", files)
    assert found.ok, found.summary()
    reader.list.assert_called_once_with(kind, namespace="dev")
    reader.get_object.assert_not_called()

    reader.list.return_value = {"items": [{"metadata": {"name": "other"}}]}
    missing = read_plan(watch._live(reader), "dev", files)
    assert [(d.object, d.plan, d.live) for d in missing.differences] == [(f"{kind}/demo", "present", None)]
