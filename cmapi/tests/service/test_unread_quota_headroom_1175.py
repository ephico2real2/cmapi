"""#1175: a cpu or memory quantity that the capacity ledger cannot read no longer shows headroom that is not there.

docs/02, "Accuracy controls": "a quota cmapi cannot parse counts at the namespace's live requests, with a warning". The live
requests are the quota's own `status.used`, which Kubernetes defines as "the current observed total usage of the resource in
the namespace" (k8s.io/api core/v1 ResourceQuotaStatus). `cpu` and `memory` are "Same as `requests.cpu`" and "Same as
`requests.memory`" (kubernetes.io, Resource Quotas), so the aliases count the same way.

Before the fix the ledger dropped such a quantity: the namespace committed nothing for the resource, and nothing warned.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from cmapi.core.capacity_ledger import recount
from test_capacity_302 import body, crc, load_crc
from test_capacity_ledger_302 import ledger_of, quota
from test_quota_list_bad_row_1159_1167 import good, load, rows_of, seed  # noqa: F401  (the fixture `good`)

GI = 2**30
UNREADABLE = ["12x", "1e999999", "1e2147483647"]          # no quantity; past the ledger's nano-units (#1171); past qty


# ---- the ledger counts the quota at the namespace's live requests

@pytest.mark.parametrize("bad", UNREADABLE)
@pytest.mark.parametrize("key,used,resource,live", [("requests.cpu", "3", "cpu", Decimal(3)),
                                                    ("cpu", "3", "cpu", Decimal(3)),
                                                    ("requests.memory", "2Gi", "memory", Decimal(2 * GI)),
                                                    ("memory", "2Gi", "memory", Decimal(2 * GI))])
def test_an_unreadable_hard_counts_at_the_namespaces_live_requests(bad, key, used, resource, live):
    led = ledger_of(quota("a", {key: bad}, used={key: used}), quota("b", {"requests.cpu": "8", "requests.memory": "8Gi"}))
    assert led.namespace_committed("a")[resource] == live, "the quota's status.used, not 0"
    t = led.totals()
    assert t.committed[resource] == live + (8 if resource == "cpu" else 8 * GI)
    assert t.quota_used(resource) == live, "b reports 0, a reports its live requests"
    assert t.uncounted == 0
    assert t == recount([quota("a", {key: bad}, used={key: used}),
                         quota("b", {"requests.cpu": "8", "requests.memory": "8Gi"})])


def test_a_readable_name_beside_an_unreadable_one_still_binds():
    """Kubernetes enforces both names, so the readable one is an upper bound of what the quota lets the namespace commit."""
    led = ledger_of(quota("a", {"requests.cpu": "4", "cpu": "1e999999"}, used={"requests.cpu": "1", "cpu": "1"}))
    assert led.namespace_committed("a")["cpu"] == 4


def test_the_live_requests_bind_when_they_are_below_another_quotas_hard():
    """Several unscoped quotas count at the smallest: the unreadable one stands at its live requests among them."""
    led = ledger_of(quota("a", {"requests.cpu": "12x"}, name="bad", used={"requests.cpu": "2"}),
                    quota("a", {"requests.cpu": "6"}, name="good", used={"requests.cpu": "2"}))
    assert led.namespace_committed("a")["cpu"] == 2


# ---- with no live requests, the commitment is not known: never more headroom than exists

def test_an_unreadable_hard_without_live_requests_is_uncounted_and_recounts_the_same():
    q = quota("a", {"cpu": "12x"}, used={})
    led = ledger_of(q, quota("b", {"requests.cpu": "8"}))
    assert led.totals().uncounted == 1
    assert led.totals() == recount([q, quota("b", {"requests.cpu": "8"})])
    led.admit("ResourceQuota", "a/q", quota("a", {"cpu": "12x"}, used={"cpu": "1"}))      # the quota controller reports
    assert led.totals().uncounted == 0 and led.namespace_committed("a")["cpu"] == 1
    led.dropped("ResourceQuota", "a/q")
    assert led.totals().uncounted == 0 and led.totals().committed["cpu"] == 8


def test_a_scoped_quota_never_makes_the_commitment_unknown():
    led = ledger_of(quota("a", {"cpu": "12x"}, used={}, scopes=["BestEffort"]))
    assert led.totals().uncounted == 0 and led.totals().scoped_quotas == 1


def test_capacity_says_loading_and_the_check_says_unknown_while_a_quota_is_uncounted(world):
    client, ctx, _, kube, _, keys = world
    load_crc(ctx, kube, quotas=[quota("cmapi-live-a", {"requests.cpu": "8"}),
                                quota("cmapi-live-b", {"cpu": "12x"}, used={})])
    cluster = next(c for c in body(client, keys)["clusters"] if c["clusterId"] == "CRC")
    assert cluster["state"] == "loading", cluster
    assert "status.used" in cluster["stateDetail"], cluster
    assert cluster["cpu"]["committed"] is None and cluster["cpu"]["headroom"] is None, "never a headroom over a guess"
    cap = ctx.pipeline.capacity.check("CRC", "dev", 1, GI)
    assert cap.status == "unknown" and cap.fresh is False and "status.used" in cap.detail["reason"], cap
    # Once the quota controller reports the namespace's requests, the figures come back.
    kube.objects[("ResourceQuota", "cmapi-live-b", "q")] = quota("cmapi-live-b", {"cpu": "12x"}, used={"cpu": "3"})
    crc(ctx).cache._list("ResourceQuota")
    cluster = next(c for c in body(client, keys)["clusters"] if c["clusterId"] == "CRC")
    assert cluster["state"] == "ok" and cluster["cpu"]["committed"] == 11_000, cluster


# ---- the warning: the quota list's `problems`, where #1159 already warns

@pytest.mark.parametrize("key", ["cpu", "memory"])
def test_an_unreadable_alias_is_named_on_its_row_with_how_capacity_counts_it(good, key):
    client, ctx, kube, headers, before = good
    seed(kube, "orders", {key: "1e999999", "pods": "10"}, {key: "1", "pods": "5"})
    load(ctx)
    items = {r["name"]: r for r in rows_of(client, headers).json()["items"]}
    assert {k: items[k] for k in before} == before
    assert items["orders"]["problems"] == [
        {"code": "quantity-unreadable",
         "detail": f"cmapi cannot read {key} of ResourceQuota q: a quantity does not parse, or used over hard is out of "
                   f"range. `used` leaves it out. Capacity counts its {key} at the namespace's live requests (status.used)"}]
    assert items["orders"]["used"] == 0.5
