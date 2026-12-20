"""Controls for the review of PR #1177 (#1175), from reviewer 1 (Codex): unreadable hard values in every spelling, 4,000 seeded
watch transitions against a recount, the changes of `status.used`, and the wire of readable quotas (set WIRE_DIR to save the
response bodies and compare them between two checkouts)."""
import os
import random
from decimal import Decimal
from pathlib import Path
import pytest
from cmapi.core.capacity import CapacitySettings
from cmapi.core.capacity_backend import SimulatedCapacity, read_quotas
from cmapi.core.capacity_ledger import CapacityLedger, recount
from cmapi.core.clients.kube import WatchCache
from conftest import FakeKube
from test_capacity_ledger_302 import quota, ledger_of
from test_ob3_capacity_302 import connected
from test_quota_list_bad_row_1159_1167 import good, load, rows_of, seed  # noqa: F401

K = "ResourceQuota"


@pytest.mark.parametrize("res", ["cpu", "memory"])
@pytest.mark.parametrize("long", [False, True])
@pytest.mark.parametrize("bad", ["-1", "-1m", "12x", "1e999991", "1e2147483647", None, []])
def test_bad_hard(res, long, bad):
    k = "requests." + res if long else res
    other = res if long else "requests." + res
    for u in (k, other):
        for value in ("0", "2", "0.001"):
            q = quota("x", {k: bad}, used={u: value})
            led = ledger_of(q)
            t = led.totals()
            assert t.committed[res] == t.quota_used(res) == Decimal(value)
            assert not t.uncounted and t == recount([q])


def test_resync_and_namespace_delete():
    cache_kube = FakeKube()
    led = CapacityLedger()
    cache = WatchCache(cache_kube, admit=led.admit, dropped=led.dropped)
    cache._list(K)
    data = cache_kube.objects
    rng = random.Random(1177)
    states = [({"cpu": "x"}, {}, 1), ({"memory": "-2"}, {"memory": "x"}, 1),
              ({"cpu": "x", "requests.memory": "x"}, {}, 1), ({"cpu": "4"}, {}, 0),
              ({"cpu": "x", "requests.cpu": "2"}, {}, 0), ({"cpu": "x"}, {"requests.cpu": "2"}, 0)]
    counts = {}
    for step in range(4000):
        key = K, rng.choice("abc"), rng.choice("pqr")
        before = key in data
        event = rng.randrange(10)
        if event < 2:
            q = data.pop(key, quota(key[1], {}, name=key[2]))
            counts.pop(key, None)
            change = "DELETED"
        else:
            hard, used, n = rng.choice(states)
            managed, scoped = rng.random() < 0.9, rng.random() < 0.15
            q = quota(key[1], hard, name=key[2], used=used, managed=managed, scopes=["BestEffort"] if scoped else [])
            data[key] = q
            counts[key] = n if managed and not scoped else 0
            change = "MODIFIED" if before else "ADDED"
        if rng.random() < 0.15:
            cache._list(K)
        else:
            cache._event(K, {"type": change, "object": q})
        assert led.totals().uncounted == sum(counts.values()), step
        assert led.totals() == recount(data.values()) == recount(cache.all(K))
    data.clear()
    data[K,"x","q"] = quota("x", {"cpu":"bad"}, used={})
    cache._list(K)
    cache._event("Namespace", {"type":"DELETED", "object":{"metadata":{"name":"x"}}})
    assert led.totals().uncounted == 1
    data.clear()
    cache._list(K)
    assert led.totals().uncounted == 0


def test_used_changes():
    reg, st, _ = connected()
    backend = SimulatedCapacity(reg, CapacitySettings({}))
    for hard, used, unknown, expected, usage in [
        ("x", "bad", True, 0, None), ("x", "-1", True, 0, None), ("x", "1e999999", True, 0, None),
        ("x", "8", False, 8, 8), ("x", "bad", True, 0, None), ("4", "bad", False, 4, None),
        ("4", "20", False, 4, 20), ("4", "0", False, 4, 0),
    ]:
        q = quota("a", {"cpu": hard}, used={"cpu": used})
        st.cache._event(K, {"type":"MODIFIED", "object":q})
        read = read_quotas(reg, "C1")
        assert (read.state == "loading") == unknown
        assert st.ledger.namespace_committed("a")["cpu"] == expected
        cap = backend.check("C1", "dev", 1, 0)
        assert (cap.status, cap.fresh) == (("unknown", False) if unknown else ("fits", True))
        if unknown:
            assert read.totals is None
        else:
            assert read.totals.quota_used("cpu") == usage


def test_wire(good):
    client, ctx, kube, headers, _ = good
    seed(kube, "mixed", {"cpu":"4", "requests.cpu":"6", "memory":"2Gi", "pods":"10"},
         {"cpu":"2", "requests.cpu":"2", "memory":"1Gi", "pods":"2"})
    seed(kube, "short", {"memory":"100Mi", "cpu":"75m"}, {"memory":"1Mi", "cpu":"0"})
    seed(kube, "new", {"requests.memory":"4Gi"}, {})
    seed(kube, "scoped", {"cpu":"2"}, {"cpu":"1"})
    kube.objects[K,"scoped","q"]["spec"]["scopes"] = ["NotBestEffort"]
    kube.objects[K,"mixed","second"] = quota("mixed", {"cpu":"8"}, name="second")
    load(ctx)
    watch, ledger = ctx.registry.quota_watch("CRC")
    watch.clock = lambda: 1797659280.0
    watch._list(K)
    assert ledger.totals().committed == {"cpu":Decimal("5.075"), "memory":6*2**30+100*2**20}
    for url in ("quotas", "quotas:export", "quotas:suggest?q=mi", "capacity"):
        response = rows_of(client, headers, "/api/v1/" + url)
        if "WIRE_DIR" in os.environ:
            (Path(os.environ["WIRE_DIR"]) / url.replace(":", "-")).write_bytes(response.content)
