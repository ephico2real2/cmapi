"""#1223: an overfull cluster still accepts changes that add no CPU or memory."""
import pytest

from test_capacity_reservations_62 import holds
from test_catalog_drift_710 import LABEL, NAME, OWN, patch
from test_flow import AMY, auth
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


# Each resource on its own (review of #1223, reviewer 1): Kubernetes' quota admission compares the new usage, masked to the
# resources whose usage the request increases, with each one's own hard limit (apiserver, admission/plugin/resourcequota/
# controller.go, v1.35.0, L611-L617). A cluster over its CPU limit still takes a memory raise that fits.
GI = 2**30


@pytest.fixture
def over_on_cpu(world):
    """132 of 128 cores, and 116 of 320 GiB: over the limit on CPU alone."""
    _, ctx, _, kube, _, _ = world
    custom_on(world, {"requests.cpu": "8", "requests.memory": "16Gi"})
    seed(kube, "other", {"requests.cpu": "124", "requests.memory": "100Gi"}, {})
    load(ctx)
    return world


def test_raising_memory_that_fits_is_accepted_while_cpu_is_over(over_on_cpu):
    response = patch(over_on_cpu, {"quota": {"requests.cpu": "8", "requests.memory": "17Gi"}}, dry_run=False)
    assert response.status_code == 202, response.text
    rid = response.json()["requestId"]
    assert stored_plan(over_on_cpu, rid)["facts"]["capacity"] == "exceeded"
    [hold] = holds(over_on_cpu[1])
    assert (hold.request_id, hold.cpu, hold.memory) == (rid, 0, GI)
    approve_all(over_on_cpu, rid)
    assert view(over_on_cpu, rid)["status"] == "approved"


def test_raising_cpu_while_lowering_memory_is_refused_while_cpu_is_over(over_on_cpu):
    response = patch(over_on_cpu, {"quota": {"requests.cpu": "9", "requests.memory": "8Gi"}}, dry_run=False)
    assert response.status_code == 422 and response.json()["code"] == "capacity-exceeded", response.text
    assert response.json()["detail"] == "cpu would exceed the cluster"


def test_the_refusal_names_the_raised_resource_that_does_not_fit(world):
    """CPU is the further over (132 of 128), but the change raises memory alone, to 321 of 320 GiB."""
    _, ctx, _, kube, _, _ = world
    custom_on(world, {"requests.cpu": "8", "requests.memory": "16Gi"})
    seed(kube, "other", {"requests.cpu": "124", "requests.memory": "304Gi"}, {})
    load(ctx)
    response = patch(world, {"quota": {"requests.cpu": "8", "requests.memory": "17Gi"}}, dry_run=False)
    assert response.status_code == 422 and response.json()["code"] == "capacity-exceeded", response.text
    assert response.json()["detail"] == "memory would exceed the cluster"


@pytest.mark.parametrize("other_memory, approved", [("100Gi", True), ("304Gi", False)], ids=["cpu-over", "memory-over"])
def test_approval_refuses_only_when_the_held_resource_is_over(world, other_memory, approved):
    """A memory raise planned at warn (112 of 128 cores), so a person approves it. Before the approval, others take the cluster
    over on CPU alone (the hold still fits), or over on memory too (16 + 304 + the held 1 GiB is 321 of 320)."""
    client, ctx, _, kube, _, keys = world
    custom_on(world, {"requests.cpu": "8", "requests.memory": "16Gi"})
    seed(kube, "other", {"requests.cpu": "104", "requests.memory": "100Gi"}, {})
    load(ctx)
    response = patch(world, {"quota": {"requests.cpu": "8", "requests.memory": "17Gi"}}, dry_run=False)
    assert response.status_code == 202, response.text
    rid = response.json()["requestId"]
    assert stored_plan(world, rid)["facts"]["capacity"] == "warn"
    assert view(world, rid)["status"] == "pending_approval"
    seed(kube, "other", {"requests.cpu": "124", "requests.memory": other_memory}, {})
    load(ctx)
    if approved:
        approve_all(world, rid)
        assert view(world, rid)["status"] == "approved"
        return
    last = None
    for who in ("amy", "pat", "pia"):
        last = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, who, **AMY))
        if last.status_code != 200:
            break
    assert last.status_code == 422 and last.json()["detail"] == "memory would exceed the cluster", last.text
    assert view(world, rid)["status"] == "pending_approval"


def test_revert_that_raises_only_memory_is_opened_while_cpu_is_over(world):
    """The live quota holds 32 cores and 16Gi; restoring large (32 cores, 64Gi) raises memory alone, while others commit 100
    cores: 132 of 128 cores, 64 of 320 GiB."""
    _, ctx, _, kube, _, _ = world
    low = lowered_then_sync_failed(world)
    quota = kube.objects["ResourceQuota", NAME, OWN]
    quota["spec"]["hard"].update({"requests.cpu": "32", "requests.memory": "16Gi"})
    seed(kube, "other", {"requests.cpu": "100"}, {})
    load(ctx)

    rid = revert_once(world, low)
    assert rid, view(world, low)["events"]
    assert stored_plan(world, rid)["facts"]["capacity"] == "exceeded"
    [hold] = holds(ctx)
    assert (hold.request_id, hold.restore, hold.cpu, hold.memory) == (rid, True, 0, 48 * GI)
    approve_all(world, rid)
    assert view(world, rid)["status"] == "approved"


def test_a_change_over_the_limit_waits_for_a_person(over_limit):
    """dev's count for a change is 0, so a label change on a cluster that fits needs nobody. Over the limit, the engine adds
    the approver that `capacity == "warn"` adds near it (approvals.py, _added; #1223)."""
    response = patch(over_limit, LABEL, dry_run=False)
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "pending_approval", response.json()


def test_tighter_cpu_alias_does_not_turn_a_memory_raise_into_a_cpu_raise(over_on_cpu, monkeypatch):
    """medium says `requests.cpu: 16` and `cpu: 8`: the smaller binds (binding_hard), so moving from 8 cores raises memory
    alone (Codex's review of #1223, finding 1)."""
    ctx = over_on_cpu[1]
    medium = ctx.cfg.tiers.resolve("dev", "medium")
    monkeypatch.setitem(medium.quota, "cpu", "8")
    response = patch(over_on_cpu, {"tier": "medium"}, dry_run=False)
    assert response.status_code == 202, response.text
    [hold] = holds(ctx)
    assert (hold.cpu, hold.memory) == (0, 16 * GI)
