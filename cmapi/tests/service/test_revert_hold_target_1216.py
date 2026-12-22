"""#1216: a watch update between sizing a restore and submitting it changes the increase to reserve."""
import pytest

from cmapi.worker import Worker
from test_capacity_reservations_62 import holds
from test_catalog_drift_710 import NAME, OWN, SMALL, created, patch
from test_flow import OPAL, auth
from test_one_limit_1174 import restored_with
from test_quota_list_bad_row_1159_1167 import load, seed
from test_revert_sizing import lowered_then_sync_failed, stored_plan, view

GI = 2**30
QUOTA = ("ResourceQuota", NAME, OWN)


def revert_during_update(world, monkeypatch, *, other_cpu, live_memory, next_hard=SMALL):
    """Restore 32 cores and 64Gi. Update the live quota after the first check, before validation and submit."""
    client, ctx, _, kube, _, keys = world
    low = lowered_then_sync_failed(world)
    seed(kube, "other", {"requests.cpu": other_cpu}, {})
    small = kube.objects[QUOTA]
    hard = {"requests.cpu": "32", "requests.memory": live_memory}
    kube.objects[QUOTA] = {**small, "spec": {"hard": hard}, "status": {"used": {}}}
    load(ctx)

    restore_facts = ctx.pipeline.restore_facts
    first = []

    def check_then_update(*args, **kwargs):
        result = restore_facts(*args, **kwargs)
        first.append(result[0].status)
        kube.objects[QUOTA] = {**small, "spec": {"hard": next_hard}}
        load(ctx)
        return result

    monkeypatch.setattr(ctx.pipeline, "restore_facts", check_then_update)
    assert client.post(f"/api/v1/requests/{low}:revert", headers=auth(keys, "opal", **OPAL)).status_code == 200
    assert Worker(ctx, "w").run_one()
    assert len(first) == 1, view(world, low)["events"]
    return first[0], view(world, low)


@pytest.mark.parametrize("unread", ["1e30", "12x"])
def test_revert_refused_when_the_watch_recovers(world, monkeypatch, unread):
    """The first check cannot count memory. Once readable, the restore commits 132 of 128 cores."""
    first, after = revert_during_update(world, monkeypatch, other_cpu="100", live_memory=unread)
    assert first == "unknown"
    assert after["status"] == "sync_failed"
    assert not any(e["event"] == "revert_opened" for e in after["events"])
    assert any(e["event"] == "error" and "cpu would exceed the cluster" in e["note"] for e in after["events"])


@pytest.mark.parametrize("live_memory", ["16Gi", "64Gi"])
def test_revert_keeps_warn_and_holds_the_new_increase(world, monkeypatch, live_memory):
    """The restore still commits 112 cores, even when it initially needed no increase in either resource."""
    first, after = revert_during_update(world, monkeypatch, other_cpu="80", live_memory=live_memory)
    assert first == "warn"
    [rid] = [e["note"] for e in after["events"] if e["event"] == "revert_opened"]
    plan = stored_plan(world, rid)
    assert plan["facts"]["capacity"] == "warn" and plan["facts"]["capacityFresh"]
    assert plan["capacity"]["status"] == "warn" and plan["capacity"]["cpu"] == 112 / 128
    [hold] = holds(world[1])
    assert (hold.request_id, hold.cpu, hold.memory) == (rid, 24, 48 * GI)
    assert (hold.target_cpu, hold.target_memory) == (32, 64 * GI)


def test_revert_counts_nothing_while_the_target_is_already_live_at_submit(world, monkeypatch):
    """The row is kept with no amount (#1221): it counts 0 while the target is live, and the difference if the quota drops."""
    target = {"requests.cpu": "32", "requests.memory": "64Gi"}
    first, after = revert_during_update(world, monkeypatch, other_cpu="80", live_memory="16Gi", next_hard=target)
    assert first == "warn"
    [rid] = [e["note"] for e in after["events"] if e["event"] == "revert_opened"]
    [hold] = holds(world[1])
    assert (hold.request_id, hold.restore, hold.cpu, hold.memory) == (rid, True, 0, 0)
    assert (hold.target_cpu, hold.target_memory) == (32, 64 * GI)
    cap = world[1].pipeline.capacity.check("CRC", "dev", 0, 0)
    assert cap.detail["reserved"] == {"cpu": 0.0, "memory": 0} and cap.detail["cpu"] == 112 / 128


def test_initial_check_sizes_the_restore_in_its_own_snapshot(world, monkeypatch):
    """If 32 cores go live as the check starts, adding the earlier 24 again would refuse 136 of 128 cores."""
    _, ctx, _, kube, _, _ = world
    target = {"requests.cpu": "32", "requests.memory": "64Gi"}
    current, restored = restored_with(world, target)
    seed(kube, "other", {"requests.cpu": "80"}, {})
    load(ctx)
    check = ctx.pipeline.capacity.check

    def rise_then_check(*args, **kwargs):
        kube.objects[QUOTA] = {**kube.objects[QUOTA], "spec": {"hard": target}}
        load(ctx)
        return check(*args, **kwargs)

    monkeypatch.setattr(ctx.pipeline.capacity, "check", rise_then_check)
    cap, _, _, _, hold = ctx.pipeline.restore_facts("CRC", "dev", NAME, current, restored)
    assert cap.status == "warn" and cap.detail["cpu"] == 112 / 128
    assert (hold.cpu, hold.memory) == (0, 0)


def test_plan_keeps_the_increase_over_git(world):
    """Git holds small (8 cores, 16Gi). A live 16 cores and 32Gi must not shrink the plan's increase to large."""
    _, ctx, _, kube, _, _ = world
    created(world)
    hard = {"requests.cpu": "16", "requests.memory": "32Gi"}
    kube.objects[QUOTA] = {**kube.objects[QUOTA], "spec": {"hard": hard}}
    load(ctx)
    response = patch(world, {"tier": "large"}, dry_run=False)
    assert response.status_code == 202, response.text
    rid = response.json()["requestId"]
    assert stored_plan(world, rid)["capacity"]["cpu"] == round((16 + 24) / 128, 3)
    [hold] = holds(ctx)
    assert (hold.request_id, hold.cpu, hold.memory, hold.pods) == (rid, 24, 48 * GI, 150)
    assert (hold.target_cpu, hold.target_memory) == (32, 64 * GI)
