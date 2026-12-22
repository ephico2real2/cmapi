"""#1174: one limit for every reader of a quantity. A quantity above 2**63-1 is one that cmapi cannot read, as `12x` is: it
is named, and counted as the code counts any unread value (#1175: at the namespace's live requests).

Before, each reader had its own idea of too large. `cpu: 1e5000` in one managed quota failed every plan of its cluster,
POST /capacity:check and GET /api/v1/capacity (ValueError in the ledger's `amount`), `1e400` gave an infinite commitment, and
admitting `1e200000` held the watch cache's lock for 3.7 s.

Kubernetes keeps such a value: apimachinery v0.34.0 caps only a quantity with a binary suffix at 2**63-1 ("8Ei" is stored as
9223372036854775807) and stores "1e400" as "10e399" (pkg/api/resource/quantity.go, ParseQuantity). So it can arrive.
"""
import math
import time
from decimal import Decimal
from types import SimpleNamespace

import pytest
import yaml

from cmapi.core.capacity import CapacitySettings
from cmapi.core.capacity_backend import SimulatedCapacity
from cmapi.core.capacity_ledger import LARGEST, nano_units, quota_facts, read_quantity, recount
from cmapi.core.clients.nodes import reduce_node
from cmapi.core.db.models import ChangeRequestRow
from cmapi.core.errors import Problem
from cmapi.plugins.capacity.router import cluster_view
from cmapi.worker import Worker
from test_capacity_ledger_302 import ledger_of, quota
from test_catalog_drift_710 import BASE, NAME, OWN, QUOTA_FILE, created, stored_facts
from test_flow import OLA, OPAL, auth, run_jobs
from test_ob3_capacity_302 import connected
from test_prune_uid_1051 import confirm_prune, delete_awaiting_prune, replace_namespace
from test_quota_list_bad_row_1159_1167 import load, seed
from test_revert_sizing import lowered_then_sync_failed, view

TOO_LARGE = ["9223372036854775808", "8Ei", "10E", "1e19", "1e400", "1e5000", "9" * 30 + "e999970"]
NAMES = [("requests.cpu", "cpu"), ("cpu", "cpu"), ("requests.memory", "memory"), ("memory", "memory")]


# ---- the reader

@pytest.mark.parametrize("value", ["9223372036854775807", "7Ei", "9E", "9223372036854775807000m", "0", "1n"])
def test_a_quantity_up_to_the_limit_is_read(value):
    assert read_quantity(value) is not None and nano_units(value) is not None


@pytest.mark.parametrize("value", [*TOO_LARGE, "9223372036854775807.000000001", "12x", None, []])
def test_a_quantity_above_the_limit_is_not_read(value):
    assert read_quantity(value) is None and nano_units(value) is None


def test_the_limit_is_the_largest_quantity_that_kubernetes_documents():
    assert LARGEST == 2**63 - 1 and read_quantity(str(LARGEST)) == LARGEST and read_quantity(str(LARGEST + 1)) is None


# ---- the ledger

@pytest.mark.parametrize("value", TOO_LARGE)
@pytest.mark.parametrize("key,resource", NAMES)
def test_a_hard_value_above_the_limit_counts_at_the_live_requests(key, resource, value):
    q = quota("a", {key: value}, used={key: "3"})
    facts, totals = quota_facts(q), ledger_of(q).totals()
    assert (totals.committed[resource], totals.uncounted) == (3, 0)
    assert facts.at_requests == (resource,) and key in facts.list_unread
    assert totals == recount([q])


@pytest.mark.parametrize("value", ["1e400", "1e5000"])
def test_a_hard_value_above_the_limit_with_no_use_is_not_counted_yet(value):
    q = quota("a", {"cpu": value}, used={})
    totals = ledger_of(q).totals()
    assert (totals.committed["cpu"], totals.uncounted) == (0, 1)


@pytest.mark.parametrize("used", ["1e19", "1e30", "1e400", "1e5000"])
def test_a_use_above_the_limit_is_no_use(used):
    """The hard value that cmapi reads is committed, and the use is not known: never a partial sum."""
    totals = ledger_of(quota("a", {"cpu": "4"}, used={"cpu": used})).totals()
    assert (totals.committed["cpu"], totals.quota_used("cpu"), totals.used_missing["cpu"], totals.uncounted) == (4, None, 1, 0)


@pytest.mark.parametrize("key", ["requests.cpu", "requests.memory", "pods"])
def test_a_use_above_the_limit_is_named_on_the_list(key):
    """As a use that does not parse is (#1159): the key is left out of `used` and named. It was named before too, as a ratio
    past a float; the test holds the line that names it now."""
    facts = quota_facts(quota("a", {key: "10"}, used={key: "1e400"}))
    assert facts.list_unread == (key,) and facts.list_usage == 0.0


@pytest.mark.parametrize("value", ["9223372036854775808", "1e19", "1e400", "9" * 30 + "e999970"])
def test_a_pods_value_above_the_limit_is_named_on_the_list(value):
    facts = quota_facts(quota("a", {"pods": value, "requests.cpu": "4"}, used={"pods": "5", "requests.cpu": "1"}))
    assert facts.list_unread == ("pods",) and facts.list_usage == 0.25


def test_admitting_a_very_long_quantity_is_quick():
    """3.7 s on main for 1e200000, in the conversion to nano-units, under the watch cache's lock."""
    start = time.perf_counter()
    for value in ("1e200000", "1e999999"):
        assert quota_facts(quota("a", {"cpu": value, "pods": value}, used={"cpu": value})).list_unread == ("pods", "cpu")
    assert time.perf_counter() - start < 1.0


def test_a_node_whose_allocatable_is_above_the_limit_does_not_count():
    node = reduce_node({"status": {"allocatable": {"cpu": "1e5000", "memory": "8Gi"}}})
    assert (node.cpu, node.memory) == (None, 8 * 2**30 * 10**9)


# ---- #1174's three readers of the totals, with no database

def one_extreme_quota(value: str, used: dict):
    """The cluster of `connected` (16 cores, its one quota commits them all), and a second namespace with one extreme quota."""
    reg, st, kube = connected()
    kube.objects["ResourceQuota", "b", "q"] = quota("b", {"cpu": value}, used=used)
    st.cache._list("ResourceQuota")
    return reg, st


@pytest.mark.parametrize("value", ["1e19", "1e400", "1e5000"])
def test_every_plan_of_the_cluster_is_still_checked(value):
    reg, _ = one_extreme_quota(value, {"cpu": "2"})
    cap = SimulatedCapacity(reg, CapacitySettings({})).check("C1", "dev", 1, 0)
    # 16 cores of the first quota, 2 of live requests and the plan's 1, over the cluster's 16 cores times the overcommit.
    limit = 16 * CapacitySettings({}).env("dev").overcommit["cpu"]
    assert cap.status != "unknown" and cap.fresh
    assert cap.detail["cpu"] == round(float(Decimal(19) / limit), 3) and math.isfinite(cap.detail["memory"])


@pytest.mark.parametrize("value", ["1e400", "1e5000"])
def test_a_plan_is_not_known_while_the_extreme_quota_reports_no_use(value):
    reg, _ = one_extreme_quota(value, {})
    cap = SimulatedCapacity(reg, CapacitySettings({})).check("C1", "dev", 1, 0)
    assert (cap.status, cap.fresh) == ("unknown", False) and "status.used" in cap.detail["reason"]


@pytest.mark.parametrize("value", ["1e19", "1e400", "1e5000"])
def test_get_capacity_shows_the_cluster(value):
    reg, st = one_extreme_quota(value, {"cpu": "2"})
    view = cluster_view(SimpleNamespace(capacity=CapacitySettings({}), registry=reg), st, "dev")
    assert (view["state"], view["cpu"]["committed"], view["cpu"]["quotaUsed"]) == ("ok", 18000, 2000)
    assert math.isfinite(view["cpu"]["commitment"])


def test_get_capacity_says_loading_while_the_extreme_quota_reports_no_use():
    reg, st = one_extreme_quota("1e5000", {})
    view = cluster_view(SimpleNamespace(capacity=CapacitySettings({}), registry=reg), st, "dev")
    assert view["state"] == "loading" and "status.used" in view["stateDetail"] and view["cpu"]["committed"] is None


# ---- through the API, with the database

@pytest.mark.parametrize("where", ["orders", "other"])
@pytest.mark.parametrize("value", ["1e400", "1e5000"])
def test_capacity_check_and_get_capacity_answer_through_the_api(world, where, value):
    client, ctx, _, kube, _, keys = world
    headers = auth(keys, "ola", **OLA)
    seed(kube, "orders", {"requests.cpu": "1"}, {"requests.cpu": "1"})
    seed(kube, where, {"cpu": value}, {"cpu": "2"})
    load(ctx)
    for body in ({"clusterId": "CRC", "tier": "small", "namespace": "orders"}, {"clusterId": "CRC", "tier": "small"}):
        res = client.post("/api/v1/capacity:check", json=body, headers=headers)
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["status"] == "fits" and data["reason"] is None
        assert all(isinstance(data["commitment"][r], float) for r in ("cpu", "memory")), data
    res = client.get("/api/v1/capacity", headers=headers)
    assert res.status_code == 200, res.text
    cluster = next(c for c in res.json()["clusters"] if c["clusterId"] == "CRC")
    assert cluster["state"] == "ok" and cluster["cpu"]["commitment"] is not None
    assert ctx.pipeline.capacity.check("CRC", "dev", 1, 0).status == "fits"


# ---- a revert, which writes back a folder that Git held (review of PR #1199, reviewer 1's R1 and R2)

def restored_with(world, hard: dict) -> tuple[dict, dict]:
    """Git's folder of payments-dev (tier small: 8 cores, 16Gi, 50 pods), and that folder with `hard` in its quota: what a
    revert would write back."""
    client, ctx, git, kube, validator, keys = world
    created(world)
    cache = ctx.registry.cache("CRC")
    cache._list("Namespace")
    cache._list("ResourceQuota")
    current = {p: c for p, c in git.branches["main"].items() if p.startswith(BASE)}
    rq = yaml.safe_load(current[QUOTA_FILE])
    rq["spec"]["hard"].update(hard)
    return current, {**current, QUOTA_FILE: yaml.safe_dump(rq, sort_keys=False)}


@pytest.mark.parametrize("hard", [
    {"requests.cpu": "1e30"},                                   # it was sized as unknown; the cases below raised
    {"requests.cpu": "1e30", "requests.memory": "32Gi"},        # R1: submit then stored `fits` for the 16Gi that it could size
    {"requests.cpu": "9223372036854775808"},
    {"requests.cpu": "1e400"}, {"requests.cpu": "1e5000"}, {"requests.cpu": "1e999999"},        # R2: OverflowError, Overflow
    {"requests.cpu": "9" * 30 + "e999970"},
    {"requests.cpu": "12x"},                                    # R2: ValueError
    {"requests.memory": "1e400"},
    {"pods": "12x"}, {"pods": "1e19"},
    {"requests.storage": "1e19"},                               # every key: the facts of the revert read them all
])
def test_a_revert_does_not_restore_a_quantity_that_cmapi_cannot_read(world, hard):
    """Refused before anything is sized or compared, with the key named: no capacity answer, no approval fact and no hold is
    made from a value that cmapi cannot read. It was `unknown` for 1e30 alone, which submit's check of the hold replaced by
    `fits` when another resource was raised too, and an unhandled error from 1e400 on and for `12x`."""
    client, ctx, git, kube, validator, keys = world
    current, restored = restored_with(world, hard)
    with pytest.raises(Problem) as refused:
        ctx.pipeline.restore_facts("CRC", "dev", NAME, current, restored)
    key = next(iter(hard))
    assert (refused.value.status, refused.value.code) == (422, "validation-failed"), refused.value
    assert f"{key} of ResourceQuota {OWN}" in refused.value.detail and len(refused.value.detail) <= 300


def second_quota(hard: dict, *, managed: bool) -> str:
    labels = {"cmapi.net/managed": "true"} if managed else {}
    return yaml.safe_dump({"apiVersion": "v1", "kind": "ResourceQuota",
                           "metadata": {"name": "second", "namespace": NAME, "labels": labels}, "spec": {"hard": hard}})


def test_a_second_quota_that_cmapi_manages_is_read_too(world):
    """Its CPU and memory are in the total that the restore is sized from, so its quantity is refused as the own quota's is.
    It answered unknown."""
    client, ctx, git, kube, validator, keys = world
    current, restored = restored_with(world, {})
    restored[BASE + "resourcequota-second.yaml"] = second_quota({"requests.cpu": "1e30"}, managed=True)
    with pytest.raises(Problem) as refused:
        ctx.pipeline.restore_facts("CRC", "dev", NAME, current, restored)
    assert refused.value.code == "validation-failed" and "requests.cpu of ResourceQuota second" in refused.value.detail


def test_a_quota_that_is_not_cmapis_does_not_refuse_the_revert(world):
    """Neither the namespace's own quota nor one that cmapi manages: no total and no fact is taken from it, so its quantity
    is not cmapi's to refuse. The same before."""
    client, ctx, git, kube, validator, keys = world
    current, restored = restored_with(world, {"requests.memory": "32Gi"})
    restored[BASE + "resourcequota-second.yaml"] = second_quota({"requests.cpu": "12x"}, managed=False)
    cap, facts, usage, beyond, hold = ctx.pipeline.restore_facts("CRC", "dev", NAME, current, restored)
    assert (cap.status, cap.fresh, hold.cpu, hold.memory) == ("fits", True, 0, 16 * 2**30)


def test_a_revert_to_a_quota_that_cmapi_reads_is_sized_as_before(world):
    client, ctx, git, kube, validator, keys = world
    current, restored = restored_with(world, {"requests.memory": "32Gi", "pods": str(LARGEST)})
    cap, facts, usage, beyond, hold = ctx.pipeline.restore_facts("CRC", "dev", NAME, current, restored)
    assert (cap.status, cap.fresh) == ("fits", True)
    assert (hold.cpu, hold.memory) == (0, 16 * 2**30) and facts["quotaIncreasePct"] > 100


def test_the_revert_job_opens_no_request_for_such_a_quota_and_names_the_quantity(world):
    """Through the worker, as a revert runs. The reverted request wrote small over large; its stored folder, which the revert
    writes back, holds 1e30 cores beside large's 64Gi. The job fails as it does for capacity-exceeded: the request stays
    sync_failed and its events say why. It opened a request whose capacity read `fits`, fresh, for the 48Gi alone (R1)."""
    client, ctx, git, kube, validator, keys = world
    low = lowered_then_sync_failed(world)
    with ctx.db.session() as s:
        row = s.get(ChangeRequestRow, low)
        prev = dict(row.plan["prev"])
        rq = yaml.safe_load(prev[QUOTA_FILE])
        assert rq["spec"]["hard"]["requests.memory"] == "64Gi", "the plan's prev is tier large"
        rq["spec"]["hard"]["requests.cpu"] = "1e30"
        prev[QUOTA_FILE] = yaml.safe_dump(rq, sort_keys=False)
        row.plan = {**row.plan, "prev": prev}
    assert client.post(f"/api/v1/requests/{low}:revert", headers=auth(keys, "opal", **OPAL)).status_code == 200
    assert Worker(ctx, "w").run_one()
    after = view(world, low)
    opened = [e["note"] for e in after["events"] if e["event"] == "revert_opened"]
    assert not opened, {k: v for k, v in stored_facts(world, opened[0]).items() if k.startswith("capacity")}
    assert after["status"] == "sync_failed", after["status"]
    assert any(e["event"] == "error" and "open_revert" in e["note"] and f"requests.cpu of ResourceQuota {OWN}" in e["note"]
               for e in after["events"]), after["events"]


def test_refused_delete_revert_warns_that_retry_resumes_delete(world):
    """Review of PR #1199, reviewer 1's third report, F2. The reverted request is a delete whose prune was confirmed and then
    refused: the namespace was made again, with a new UID. Its stored folder holds 1e30 cores, so the revert is refused. The
    other action, :retry, queues the prune again (routers/requests.py), so the error says so. It named the quantity only."""
    client, ctx, git, kube, validator, keys = world
    rid = delete_awaiting_prune(world)
    replace_namespace(kube)
    confirm_prune(world)
    run_jobs(ctx, limit=5)
    assert view(world, rid)["status"] == "sync_failed"
    with ctx.db.session() as s:
        row = s.get(ChangeRequestRow, rid)
        prev = dict(row.plan["prev"])
        rq = yaml.safe_load(prev[QUOTA_FILE])
        rq["spec"]["hard"]["requests.cpu"] = "1e30"
        prev[QUOTA_FILE] = yaml.safe_dump(rq, sort_keys=False)
        row.plan = {**row.plan, "prev": prev}
    assert client.post(f"/api/v1/requests/{rid}:revert", headers=auth(keys, "opal", **OPAL)).status_code == 200
    assert Worker(ctx, "w").run_one()
    after = view(world, rid)
    assert after["status"] == "sync_failed"
    assert any(e["event"] == "error" and ":retry resumes the delete" in e["note"] and "requests.cpu" in e["note"]
               and OWN in e["note"] for e in after["events"]), after["events"]


def test_delete_revert_warning_survives_long_quota_name(world, monkeypatch):
    """Review of PR #1199, reviewer 1's fourth report. The event keeps the first 200 characters of the error while the job
    is tried again and 300 on the fifth, the last attempt (worker.py). The warning comes first, so it is whole in each; a
    long quota name is cut. A lone quota may have any name (own_quota), here 182 characters."""
    client, ctx, git, kube, validator, keys = world
    rid = delete_awaiting_prune(world)
    replace_namespace(kube)
    confirm_prune(world)
    run_jobs(ctx, limit=5)
    assert view(world, rid)["status"] == "sync_failed"
    name = ".".join(["a" * 60] * 3)
    with ctx.db.session() as s:
        row = s.get(ChangeRequestRow, rid)
        prev = dict(row.plan["prev"])
        rq = yaml.safe_load(prev[QUOTA_FILE])
        rq["metadata"]["name"] = name
        rq["spec"]["hard"]["requests.cpu"] = "1e30"
        prev[QUOTA_FILE] = yaml.safe_dump(rq, sort_keys=False)
        row.plan = {**row.plan, "prev": prev}
    monkeypatch.setattr("cmapi.worker.BACKOFF", (0,) * 5)
    assert client.post(f"/api/v1/requests/{rid}:revert", headers=auth(keys, "opal", **OPAL)).status_code == 200
    worker = Worker(ctx, "w")
    for _ in range(5):
        assert worker.run_one()
    after = view(world, rid)
    assert after["status"] == "sync_failed"
    warning = "Revert refused. :retry resumes the delete. To keep the namespace, seek operator review."
    prefix = f"Problem: {warning} requests.cpu of ResourceQuota {name}"
    notes = [e["note"] for e in after["events"] if e["event"] == "error" and warning in e["note"]]
    assert notes.count(f"open_revert: {prefix[:200]}; retrying") == 4
    assert notes.count(prefix[:300]) == 1


def test_bookmark_can_change_unknown_without_changing_ledger(world):
    """Review of PR #1199, reviewer 1's fourth report. `unknown` can also come from a quota watch that is stale. A BOOKMARK
    makes the watch fresh again and changes no quota, so the check of the hold at submit answers `fits` with the same ledger
    and the same increase. This is what the code does today: an unchanged ledger alone does not keep `unknown`."""
    client, ctx, git, kube, validator, keys = world
    current, restored = restored_with(world, {"requests.memory": "32Gi"})
    cache, ledger = ctx.registry.quota_watch("CRC")
    before = ledger.totals()
    with cache._lock:
        cache.state["ResourceQuota"].last_good = cache.clock() - cache.RELIST_SECONDS - 5
    cap, _, _, _, hold = ctx.pipeline.restore_facts("CRC", "dev", NAME, current, restored)
    assert (cap.status, cap.fresh) == ("unknown", False)
    assert hold is not None
    cache._event("ResourceQuota", {"type": "BOOKMARK", "object": {"metadata": {"resourceVersion": "123"}}})
    assert ledger.totals() == before
    with ctx.db.session() as s:
        checked = ctx.pipeline.capacity.reserve_check(s, "CRC", "dev", hold)
    assert (checked.status, checked.fresh) == ("fits", True)


def test_submit_keeps_unknown_when_the_cluster_cannot_be_counted(world, monkeypatch):
    """Another namespace's quota remains uncountable through both checks. Submit rechecks the original increase and stores
    unknown, fresh=False. A drop in the restored namespace's live quota can instead leave the increase too small, as recorded
    in the third review, F1 (#1216)."""
    client, ctx, git, kube, validator, keys = world
    low = lowered_then_sync_failed(world)
    seed(kube, "other", {"requests.cpu": "1e30"}, {})           # no status.used: the cluster's commitment is not known
    load(ctx)
    rechecked = []
    reserve_check = ctx.pipeline.capacity.reserve_check

    def spy(session, cluster_id, environment, hold, **kw):
        cap = reserve_check(session, cluster_id, environment, hold, **kw)
        rechecked.append((float(hold.cpu), float(hold.memory), cap.status, cap.fresh))
        return cap

    monkeypatch.setattr(ctx.pipeline.capacity, "reserve_check", spy)
    assert client.post(f"/api/v1/requests/{low}:revert", headers=auth(keys, "opal", **OPAL)).status_code == 200
    assert Worker(ctx, "w").run_one()
    opened = [e["note"] for e in view(world, low)["events"] if e["event"] == "revert_opened"]
    assert len(opened) == 1, view(world, low)["events"]
    assert rechecked == [(24.0, 48.0 * 2**30, "unknown", False)], "submit checked the hold of large over small"
    facts = stored_facts(world, opened[0])
    assert (facts["capacity"], facts["capacityFresh"]) == ("unknown", False), facts
