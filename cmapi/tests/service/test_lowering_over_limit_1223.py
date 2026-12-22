"""#1223: an overfull cluster still accepts changes that add no CPU or memory."""
import pytest

from test_capacity_reservations_62 import holds
from test_catalog_drift_710 import LABEL, NAME, OWN, patch
from test_quota_list_bad_row_1159_1167 import load, seed
from test_revert_hold_target_1216 import revert_during_update
from test_revert_sizing import approve_all, custom_on, lowered_then_sync_failed, revert_once, stored_plan, view


def assert_exceeded(world, rid, cpu):
    plan = stored_plan(world, rid)
    assert plan["facts"]["capacity"] == "exceeded" and plan["facts"]["capacityFresh"]
    assert plan["capacity"]["status"] == "exceeded"
    assert plan["capacity"]["cpu"] == round(cpu / 128, 3)


@pytest.fixture
def over_limit(world):
    """132 of 128 cores and 324 of 320 GiB already committed."""
    _, ctx, _, kube, _, _ = world
    custom_on(world, {"requests.cpu": "8", "requests.memory": "16Gi"})
    seed(kube, "other", {"requests.cpu": "124", "requests.memory": "308Gi"}, {})
    load(ctx)
    return world


@pytest.mark.parametrize("change", [LABEL, {"quota": {"requests.cpu": "4"}}], ids=["label", "lower"])
def test_plan_that_raises_nothing_is_accepted(over_limit, change):
    response = patch(over_limit, change, dry_run=False)
    assert response.status_code == 202, response.text
    assert_exceeded(over_limit, response.json()["requestId"], 132)
    assert holds(over_limit[1]) == []


@pytest.mark.parametrize("quota", [{"requests.cpu": "9"}, {"requests.memory": "17Gi"}])
def test_increasing_either_resource_is_still_refused(over_limit, quota):
    response = patch(over_limit, {"quota": quota}, dry_run=False)
    assert response.status_code == 422 and response.json()["code"] == "capacity-exceeded", response.text


@pytest.mark.parametrize("live_cpu", [32, 40], ids=["unchanged", "lower"])
def test_revert_that_raises_nothing_can_be_opened_and_approved(world, live_cpu):
    """Git holds 8 cores. Restoring 32 raises the Git value, but adds nothing to the live commitment."""
    _, ctx, _, kube, _, _ = world
    low = lowered_then_sync_failed(world)
    quota = kube.objects["ResourceQuota", NAME, OWN]
    quota["spec"]["hard"].update({"requests.cpu": str(live_cpu), "requests.memory": "64Gi"})
    seed(kube, "other", {"requests.cpu": "100"}, {})
    load(ctx)

    rid = revert_once(world, low)
    assert rid, view(world, low)["events"]
    assert_exceeded(world, rid, 100 + live_cpu)
    [hold] = holds(ctx)
    assert (hold.request_id, hold.restore, hold.cpu, hold.memory, hold.target_cpu) == (rid, True, 0, 0, 32)
    assert view(world, rid)["status"] == "pending_approval"
    approve_all(world, rid)
    assert view(world, rid)["status"] == "approved"


def test_submit_refuses_a_revert_that_now_raises_quota(world, monkeypatch):
    """32 cores are live at planning, then only 8 at submit. Restoring 32 would commit 132 of 128 cores."""
    first, after = revert_during_update(world, monkeypatch, other_cpu="100", live_memory="64Gi")
    assert first == "exceeded"
    assert after["status"] == "sync_failed"
    assert not any(e["event"] == "revert_opened" for e in after["events"])
    assert any(e["event"] == "error" and "cpu would exceed the cluster" in e["note"] for e in after["events"])
