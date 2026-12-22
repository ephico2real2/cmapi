"""The review of PR #1177 (#1175): what reviewer 1 (Codex) found and reviewer 2 (Fable) kept, amended or added.

- F1: the check and placement decide on the ledger snapshot that they sum, so a quota that becomes uncounted after the first
  read stops the answer instead of showing headroom.
- F2: a list whose admission fails midway leaves the cache and the ledger holding the same quotas, so nothing leaks.
- F3: live requests above 2**63-1 are not taken as a commitment, and GET /api/v1/capacity answers. Since #1174 that is the
  limit of every reader (capacity_ledger.LARGEST), not of the live requests alone.
- F5: the row's warning says only what capacity did: counted at the live requests, or not counted yet; never for a scoped quota.
- F7: where the two names of a resource report different uses, the larger counts.
"""
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from cmapi.core.capacity import CapacitySettings
from cmapi.core.capacity_backend import read_quotas
from cmapi.core.capacity_ledger import LARGEST, recount
from cmapi.core.clients.kube import WatchCache
from cmapi.core.db.repo import ReservationRepo
from cmapi.core.placement import Ask, PlacementSettings, rank
from cmapi.plugins.capacity.placement import candidate
from test_capacity_ledger_302 import ledger_of, quota
from test_capacity_unknown_393 import facts_for
from conftest import FakeKube
from test_ob3_capacity_302 import connected
from test_quota_list_bad_row_1159_1167 import good, load, rows_of, seed  # noqa: F401

KIND = "ResourceQuota"


# F1
def interrupt_snapshot(monkeypatch, st):
    original = st.ledger.snapshot

    def snapshot(names):
        q = quota("a", {"requests.cpu": "1e999999"}, used={})
        st.cache._event(KIND, {"type": "MODIFIED", "object": q})
        return original(names)

    monkeypatch.setattr(st.ledger, "snapshot", snapshot)


def test_final_snapshot_stops_auto_approval(world, monkeypatch):
    _, ctx, _, kube, _, _ = world
    st = ctx.registry.get("CRC")
    kube.objects[KIND, "a", "q"] = quota("a", {"cpu": "128"})
    st.cache._list(KIND)
    interrupt_snapshot(monkeypatch, st)
    result = ctx.pipeline.capacity.check("CRC", "dev", 8, 16 * 2**30)
    decision = ctx.pipeline.cfg.approvals.decide(facts_for(result))
    assert (result.status, result.fresh, decision.auto, decision.auto_fallback) == (
        "unknown", False, None, "capacity"
    )
    assert "status.used" in result.detail["reason"]


def test_placement_rejects_the_same_snapshot(monkeypatch):
    _, st, _ = connected()
    interrupt_snapshot(monkeypatch, st)
    monkeypatch.setattr(ReservationRepo, "active", lambda *args: [])
    ctx = SimpleNamespace(capacity=CapacitySettings({}), cfg=SimpleNamespace(metadata=SimpleNamespace(team_key="team")))
    now = datetime.now(timezone.utc)
    latest = SimpleNamespace(rows={}, complete_at=now, detail=None)
    ask = Ask("dev", None, Decimal(1), Decimal(1), 1)
    item = candidate(ctx, st, None, ask, latest, None)
    ranked, excluded = rank(ask, [item], PlacementSettings({}), now=now, stale_after=60)
    assert ranked == []
    assert excluded[0].reason == "partial-data" and "status.used" in excluded[0].detail


# F2
def test_failed_relist_cannot_leave_an_uncounted_quota(world):
    _, ctx, _, kube, _, _ = world
    cache, ledger = ctx.registry.quota_watch("CRC")
    cache._list(KIND)
    kube.objects[KIND, "a", "q"] = quota("a", {"cpu": "12x"}, used={})
    broken = quota("b", {"cpu": "1"})
    broken["status"] = ["invalid map"]
    kube.objects[KIND, "b", "q"] = broken
    with pytest.raises((AttributeError, TypeError, ValueError)):
        cache._list(KIND)
    kube.objects.pop((KIND, "a", "q"))
    kube.objects.pop((KIND, "b", "q"))
    cache._list(KIND)
    assert ledger.totals() == recount(cache.all(KIND))
    assert read_quotas(ctx.registry, "CRC").state == "ok"


def test_a_list_that_fails_midway_keeps_the_cache_and_its_hook_on_the_same_keys():
    """The rule for any hook, not only the ledger: what `admit` took is in the cache, so the next list can drop it."""
    kube, taken = FakeKube(), set()

    def admit(kind, key, value):
        if value["metadata"]["name"] == "bad":
            raise RuntimeError("an admission that fails")
        taken.add(key)
        return value

    cache = WatchCache(kube, admit=admit, dropped=lambda kind, key: taken.discard(key))
    kube.objects[KIND, "a", "old"] = quota("a", {"cpu": "1"}, name="old")
    cache._list(KIND)
    del kube.objects[KIND, "a", "old"]
    for name in ("new", "bad", "late"):
        kube.objects[KIND, "a", name] = quota("a", {"cpu": "1"}, name=name)
    with pytest.raises(RuntimeError):
        cache._list(KIND)
    assert {f"a/{q['metadata']['name']}" for q in cache.all(KIND)} == taken == {"a/new"}
    del kube.objects[KIND, "a", "bad"], kube.objects[KIND, "a", "new"]
    cache._list(KIND)
    assert {f"a/{q['metadata']['name']}" for q in cache.all(KIND)} == taken == {"a/late"}


def test_a_relist_keeps_the_order_of_the_list():
    """The quota list shows the last managed quota of a namespace in the cache's order, so a relist still sets the list's
    order: `z` was cached first, and the list now gives `b` before it."""
    kube = FakeKube()
    cache = WatchCache(kube)
    kube.objects[KIND, "a", "z"] = quota("a", {"cpu": "1"}, name="z")
    cache._list(KIND)
    del kube.objects[KIND, "a", "z"]
    kube.objects[KIND, "a", "b"] = quota("a", {"cpu": "1"}, name="b")
    kube.objects[KIND, "a", "z"] = quota("a", {"cpu": "2"}, name="z")
    cache._list(KIND)
    assert [q["metadata"]["name"] for q in cache.all(KIND)] == ["b", "z"]


# F3
@pytest.mark.parametrize("key,used", [("cpu", "1e400"), ("requests.memory", "1e5000")])
def test_unsafe_live_value_cannot_take_down_capacity(good, key, used):
    client, ctx, kube, headers, _ = good
    seed(kube, "orders", {key: "12x"}, {key: used})
    load(ctx)
    response = rows_of(client, headers, "/api/v1/capacity")
    cluster = next(c for c in response.json()["clusters"] if c["clusterId"] == "CRC")
    assert cluster["state"] == "loading" and cluster["cpu"]["headroom"] is None
    assert ctx.pipeline.capacity.check("CRC", "dev", 1, 0).status == "unknown"


@pytest.mark.parametrize("used,committed,uncounted", [
    ({"cpu": str(LARGEST)}, LARGEST, 0),                                 # the largest quantity that Kubernetes documents
    ({"cpu": str(LARGEST + 1)}, 0, 1),                                   # one more: not taken, so not counted yet
    ({"cpu": "1e400", "requests.cpu": "3"}, 3, 0),                       # the other name is readable, and counts
    ({"cpu": "1e999999"}, 0, 1),                                         # past the ledger's nano-units (#1171)
])
def test_live_requests_count_up_to_the_largest_kubernetes_quantity(used, committed, uncounted):
    q = quota("a", {"cpu": "12x"}, used=used)
    t = ledger_of(q).totals()
    assert (t.committed["cpu"], t.uncounted) == (committed, uncounted)
    assert t == recount([q])


def test_a_readable_hard_beside_a_use_above_the_largest_quantity_is_committed_and_its_use_is_not_known():
    """#1174 decided the range that this review left to it: the limit is every reader's, so such a use is one that cmapi
    cannot read. The hard value is committed as before; the use was summed as 1e30 cores, and is now not known."""
    q = quota("a", {"cpu": "4"}, used={"cpu": "1e30"})
    t = ledger_of(q).totals()
    assert (t.committed["cpu"], t.quota_used("cpu"), t.uncounted) == (4, None, 0)


# F5
@pytest.mark.parametrize("scoped,used", [(True, {"requests.cpu": "3"}), (False, {}), (False, {"requests.cpu": "bad"})])
def test_warning_only_claims_a_fallback_that_was_counted(good, scoped, used):
    client, ctx, kube, headers, _ = good
    seed(kube, "orders", {"requests.cpu": "12x"}, used)
    if scoped:
        kube.objects[KIND, "orders", "q"]["spec"]["scopes"] = ["NotBestEffort"]
    load(ctx)
    row = next(x for x in rows_of(client, headers).json()["items"] if x["name"] == "orders")
    [problem] = row["problems"]
    assert problem["code"] == "quantity-unreadable"
    assert "Capacity counts" not in problem["detail"]
    if not scoped:
        assert "status.used" in problem["detail"] and "unknown" in problem["detail"]
        assert "no readable status.used" in read_quotas(ctx.registry, "CRC").detail


def test_scoped_short_alias_keeps_its_original_row(good):
    client, ctx, kube, headers, _ = good
    seed(kube, "orders", {"cpu": "12x", "pods": "10"}, {"cpu": "3", "pods": "1"})
    kube.objects[KIND, "orders", "q"]["spec"]["scopeSelector"] = {
        "matchExpressions": [{"scopeName": "PriorityClass", "operator": "Exists"}]}
    load(ctx)
    row = next(x for x in rows_of(client, headers).json()["items"] if x["name"] == "orders")
    assert "problems" not in row and row["used"] == 0.1
    assert read_quotas(ctx.registry, "CRC").totals.scoped_quotas == 1


def test_only_the_resource_with_a_live_value_is_counted(good):
    client, ctx, kube, headers, _ = good
    seed(kube, "orders", {"cpu": "12x", "memory": "-1"}, {"cpu": "3"})
    load(ctx)
    row = next(x for x in rows_of(client, headers).json()["items"] if x["name"] == "orders")
    [problem] = row["problems"]
    assert "counts its cpu at" in problem["detail"]
    assert "unknown until status.used is readable for memory" in problem["detail"]
    assert read_quotas(ctx.registry, "CRC").state == "loading"


# F7
def test_a_stale_zero_alias_cannot_erase_the_only_hard_names_live_value():
    q = quota("a", {"cpu": "12x"}, used={"requests.cpu": "0", "cpu": "3"})
    t = ledger_of(q).totals()
    assert t.committed["cpu"] == t.quota_used("cpu") == 3
    assert t == recount([q])


# C7
def test_mixed_alias_both_binds_and_warns(good):
    client, ctx, kube, headers, _ = good
    seed(kube, "orders", {"requests.cpu": "4", "cpu": "1e999999"}, {"requests.cpu": "1", "cpu": "1"})
    load(ctx)
    row = next(x for x in rows_of(client, headers).json()["items"] if x["name"] == "orders")
    assert ctx.registry.get("CRC").ledger.namespace_committed("orders")["cpu"] == 4
    [problem] = row["problems"]
    assert problem["code"] == "quantity-unreadable" and "cpu of ResourceQuota q" in problem["detail"]
    assert "live requests" not in problem["detail"]
