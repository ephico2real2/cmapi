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
from cmapi.plugins.capacity.router import cluster_view
from test_capacity_ledger_302 import ledger_of, quota
from test_catalog_drift_710 import BASE, NAME, QUOTA_FILE, created
from test_flow import OLA, auth
from test_ob3_capacity_302 import connected
from test_quota_list_bad_row_1159_1167 import load, seed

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


def test_a_revert_to_a_quota_that_cmapi_cannot_read_is_not_sized(world):
    """Git's quota has no status.used to count an unread hard value at. The increase is then not known, so the check answers
    unknown and the approval rules read no `fits` (the ledger: "no reader may sum it"). Before, 1e30 cores were summed, and a
    value that cmapi could not read at all counted 0 and answered `fits`."""
    client, ctx, git, kube, validator, keys = world
    created(world)
    cache = ctx.registry.cache("CRC")
    cache._list("Namespace")
    cache._list("ResourceQuota")
    current = {p: c for p, c in git.branches["main"].items() if p.startswith(BASE)}
    cap, *_ = ctx.pipeline.restore_facts("CRC", "dev", NAME, current, current)
    assert (cap.status, cap.fresh) == ("fits", True)
    rq = yaml.safe_load(current[QUOTA_FILE])
    rq["spec"]["hard"]["requests.cpu"] = "1e30"
    restored = {**current, QUOTA_FILE: yaml.safe_dump(rq, sort_keys=False)}
    cap, *_ = ctx.pipeline.restore_facts("CRC", "dev", NAME, current, restored)
    assert (cap.status, cap.fresh) == ("unknown", False) and "cannot read" in cap.detail["reason"]
