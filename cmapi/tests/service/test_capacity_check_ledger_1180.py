"""#1180: POST /api/v1/capacity:check with `namespace` sizes the increase from the cluster's quota ledger.

The route read the namespace's quota with its own rules and then added the increase to the ledger's total. A quantity that
cmapi cannot read, in any namespace of the cluster, answered 500, and where the two rules differed the increase was wrong.

Every check here asks for the dev tier `small` (8 cores, 16 GiB) on CRC. Its limits in dev are its size x overcommit
(test_capacity_302.py): 64 cores x 2 = 128 cores, and 256 GiB x 1.25 = 320 GiB.
"""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from cmapi.core import capacity_backend
from cmapi.core.db.models import CapacityReservationRow, ChangeRequestRow, JobRow
from cmapi.plugins.capacity import router as capacity_router
from test_flow import OLA, auth

GiB = 2**30
MANAGED = {"cmapi.net/managed": "true", "cmapi.net/env": "dev", "cmapi.net/team": "payments"}
CPU_LIMIT, MEMORY_LIMIT = 128, 320                                # cores and GiB


def namespace(kube, name: str, managed: bool = True) -> None:
    kube.objects["Namespace", "", name] = {"metadata": {"name": name, "labels": MANAGED if managed else {}}}


def quota(kube, ns: str, name: str, hard: dict[str, str], used: dict[str, str] | None = None, managed: bool = True,
          **spec) -> None:
    kube.objects["ResourceQuota", ns, name] = {
        "metadata": {"namespace": ns, "name": name, "labels": MANAGED if managed else {}},
        "spec": {"hard": hard, **spec}, "status": {"used": used or {}}}


@pytest.fixture
def check(world):
    """Asks whether the dev tier `small` fits, after the cluster's watch has listed what the test seeded."""
    client, ctx, _, kube, _, keys = world
    namespace(kube, "orders")

    def ask(ns: str | None = "orders"):
        cache = ctx.registry.cache("CRC")
        cache._list("Namespace")
        cache._list("ResourceQuota")
        res = client.post("/api/v1/capacity:check", json={"clusterId": "CRC", "tier": "small", "namespace": ns},
                          headers=auth(keys, "ola", **OLA))
        assert res.status_code == 200, res.text
        return res.json()

    ask.kube, ask.ctx = kube, ctx
    return ask


# ---- a quantity that cmapi cannot read

@pytest.mark.parametrize("value,used,status,asked", [
    ("12x", {}, "unknown", 8000),                                   # no live requests yet: the commitment is not known
    ("1e999999", {"requests.cpu": "1"}, "exceeded", 7000),          # counts at its live request, 1 core: 121 + 8 > 128
])
def test_an_unreadable_quota_of_the_namespace_counts_at_its_live_requests(check, value, used, status, asked):
    quota(check.kube, "orders", "q", {"requests.cpu": value}, used)
    namespace(check.kube, "large")
    quota(check.kube, "large", "q", {"requests.cpu": "121"}, {"requests.cpu": "1"})
    data = check()
    assert (data["status"], data["asked"]["cpu"], data["fresh"]) == (status, asked, status != "unknown")
    assert ("status.used" in (data["reason"] or "")) is (status == "unknown")


@pytest.mark.parametrize("value", ["12x", "1e2147483647"])
def test_an_unreadable_quota_of_another_namespace_leaves_the_increase_alone(check, value):
    quota(check.kube, "orders", "q", {"requests.cpu": "2", "requests.memory": "4Gi"})
    namespace(check.kube, "broken")
    quota(check.kube, "broken", "q", {"requests.cpu": value}, {"requests.cpu": "3"})
    data = check()
    assert data["asked"] == {"cpu": 6000, "memory": 12 * GiB}
    assert data["status"] == "fits" and data["commitment"]["cpu"] == round((8 + 3) / CPU_LIMIT, 3)


# ---- ordinary quotas: the whole answer is what it was before #1180

def answer(cpu: int, memory: int, committed_cpu: int, committed_memory: int) -> dict:
    """The whole answer, given the increase in millicores and GiB, and the cluster's commitment after it in cores and GiB."""
    ratios = {"cpu": round(committed_cpu / CPU_LIMIT, 3), "memory": round(committed_memory / MEMORY_LIMIT, 3)}
    return {"clusterId": "CRC", "environment": "dev", "namespace": "orders", "status": "fits", "fresh": True,
            "bindingResource": max(ratios, key=ratios.get), "commitment": ratios, "reserved": {"cpu": 0, "memory": 0},
            "asked": {"cpu": cpu, "memory": memory * GiB}, "source": "simulated", "reason": None}


@pytest.mark.parametrize("quotas,expected", [
    ([], answer(8000, 16, 8, 16)),
    ([{"requests.cpu": "2", "requests.memory": "4Gi"}], answer(6000, 12, 8, 16)),
    ([{"requests.cpu": "1500m", "requests.memory": "4Gi", "pods": "10"}], answer(6500, 12, 8, 16)),
    ([{"requests.cpu": "8", "requests.memory": "16Gi"}], answer(0, 0, 8, 16)),
    ([{"requests.cpu": "16", "requests.memory": "32Gi"}], answer(0, 0, 16, 32)),                  # a decrease asks for nothing
    ([{"requests.cpu": "2"}], answer(6000, 16, 8, 16)),                                           # no memory quota
    ([{"requests.cpu": "4", "requests.memory": "4Gi"}, {"requests.cpu": "2", "requests.memory": "8Gi"}],
     answer(6000, 12, 8, 16)),                                                                    # the smallest of each binds
])
def test_ordinary_quotas_answer_as_before(check, quotas, expected):
    for i, hard in enumerate(quotas):
        quota(check.kube, "orders", f"q{i}", hard)
    assert check() == expected


def test_a_quota_of_one_scope_is_left_out_as_before(check):
    quota(check.kube, "orders", "terminating", {"requests.cpu": "2"}, scopes=["Terminating"])
    quota(check.kube, "orders", "high", {"requests.cpu": "2"},
          scopeSelector={"matchExpressions": [{"scopeName": "PriorityClass", "operator": "In", "values": ["high"]}]})
    assert check() == answer(8000, 16, 8, 16)


# ---- the answers that change on purpose: the increase and the total it is added to now follow the same rules

def test_the_cpu_and_memory_names_bound_the_namespace_too(check):
    quota(check.kube, "orders", "q", {"cpu": "2", "memory": "4Gi"})
    assert check() == answer(6000, 12, 8, 16)                        # before: 8000 and 16 GiB, over 2 cores already counted


def test_the_smaller_of_two_names_binds_across_quotas(check):
    quota(check.kube, "orders", "long", {"requests.cpu": "4"})
    quota(check.kube, "orders", "short", {"cpu": "2"})
    assert check() == answer(6000, 16, 8, 16)                        # before: 4000


def test_an_unmanaged_quota_is_in_neither_the_increase_nor_the_total(check):
    quota(check.kube, "orders", "theirs", {"requests.cpu": "2"}, managed=False)
    assert check() == answer(8000, 16, 8, 16)                        # before: 6000


def test_a_smaller_unmanaged_quota_does_not_hide_the_managed_one(check):
    quota(check.kube, "orders", "ours", {"requests.cpu": "4"})
    quota(check.kube, "orders", "theirs", {"requests.cpu": "2"}, managed=False)
    assert check() == answer(4000, 16, 8, 16)                        # before: 6000


def test_a_scope_selector_with_no_expression_is_unscoped(check):
    quota(check.kube, "orders", "q", {"requests.cpu": "2"}, scopeSelector={"matchExpressions": []})
    assert check() == answer(6000, 16, 8, 16)                        # before: 8000


def test_a_managed_quota_counts_in_a_namespace_without_the_managed_label(check):
    namespace(check.kube, "orders", managed=False)
    quota(check.kube, "orders", "q", {"requests.cpu": "2"})
    assert check() == answer(6000, 16, 8, 16)                        # before: 8000


def test_with_no_ledger_the_answer_is_unknown_and_shows_the_whole_size(check, monkeypatch):
    quota(check.kube, "orders", "q", {"requests.cpu": "2"})
    monkeypatch.setattr(check.ctx.registry.clusters["CRC"], "ledger", None)
    data = check()
    assert (data["status"], data["fresh"], data["commitment"]) == ("unknown", False, None)
    assert data["asked"] == {"cpu": 8000, "memory": 16 * GiB}        # before: 6000
    assert "ledger has not started" in data["reason"]


# ---- review of PR #1193: the increase is sized in the check's own snapshot

@pytest.mark.parametrize("before,after,other,status,asked,ratio", [
    ("8", "1", "121", "exceeded", 7000, 1.008),      # sized over the earlier 8 cores it was `warn`, 0 asked, 0.953
    ("1", "8", "120", "warn", 0, 1.0),               # sized over the earlier 1 core it was `exceeded`, 7000 asked, 1.055
])
def test_the_increase_is_sized_in_the_snapshot_that_is_summed(check, monkeypatch, before, after, other, status, asked, ratio):
    """The namespace's quota changes after the route has started and before the check sums the ledger (F1)."""
    quota(check.kube, "orders", "q", {"cpu": before})
    namespace(check.kube, "large")
    quota(check.kube, "large", "q", {"cpu": other})
    ledger = check.ctx.registry.clusters["CRC"].ledger
    snapshot = ledger.snapshot

    def changed_just_before(names):
        quota(check.kube, "orders", "q", {"cpu": after})
        check.ctx.registry.cache("CRC")._list("ResourceQuota")
        return snapshot(names)

    monkeypatch.setattr(ledger, "snapshot", changed_just_before)
    data = check()
    assert (data["status"], data["fresh"], data["asked"]["cpu"], data["commitment"]["cpu"]) == (status, True, asked, ratio)


def test_a_check_without_target_sizes_no_increase(check):
    """The plan, reservation and approval paths pass no target: their deltas are the caller's, and nothing else is read."""
    quota(check.kube, "orders", "q", {"cpu": "2"})
    check()                                                         # lists the quota
    backend = check.ctx.pipeline.capacity
    plain = backend.check("CRC", "dev", 6, 0, namespace="orders")
    sized = backend.check("CRC", "dev", 0, 0, namespace="orders", target={"cpu": Decimal(8), "memory": Decimal(0)})
    assert plain.increase is None and sized.increase == {"cpu": 6, "memory": 0}
    assert (plain.status, plain.fresh, plain.binding_resource, plain.detail) == \
           (sized.status, sized.fresh, sized.binding_resource, sized.detail)
    with pytest.raises(ValueError, match="needs the namespace"):
        backend.check("CRC", "dev", 0, 0, target={"cpu": Decimal(8), "memory": Decimal(0)})


def test_the_namespaces_own_hold_is_left_out_and_every_other_hold_counts(check, monkeypatch):
    def hold(ns: str | None, cpu: int) -> SimpleNamespace:
        return SimpleNamespace(namespace=ns, cpu=Decimal(cpu), memory=0, target_cpu=None, target_memory=None)

    quota(check.kube, "orders", "q", {"cpu": "2"})
    rows = [hold("orders", 80), hold("other", 3), hold(None, 4)]    # its own, another namespace's, a placement's
    monkeypatch.setattr(check.ctx.pipeline.capacity, "_holds", lambda *args: rows)
    data = check()
    assert data["asked"]["cpu"] == 6000 and data["reserved"] == {"cpu": 7000, "memory": 0}
    assert data["commitment"]["cpu"] == round((2 + 7 + 6) / CPU_LIMIT, 3)


def test_a_cluster_that_drops_during_the_namespace_lookup_answers_unknown(check, monkeypatch):
    """The registry clears the cache of a cluster that drops (#402). Read twice, the second read was None: 500 (F2)."""
    st = check.ctx.registry.clusters["CRC"]

    class Dropping:
        environment = st.environment

        @property
        def cache(self):
            cache = st.cache
            monkeypatch.setattr(st, "cache", None)
            monkeypatch.setattr(st, "ledger", None)
            return cache

    monkeypatch.setattr(capacity_router, "_scoped_cluster", lambda *args: Dropping())
    data = check()
    assert (data["status"], data["fresh"], data["commitment"]) == ("unknown", False, None)
    assert data["asked"] == {"cpu": 8000, "memory": 16 * GiB}


def test_a_quota_past_what_cmapi_writes_out_is_not_read_before_the_cluster_has_a_size(check, monkeypatch):
    """1e5000 cores passes the ledger and fails where its figure is written out (#1174). With no size the check answers
    unknown before it reads the ledger, as it did before #1180; the route's own earlier read answered 500 (F3)."""
    quota(check.kube, "orders", "q", {"cpu": "1e5000"})
    monkeypatch.setattr(capacity_backend, "cluster_size", lambda st: (None, None))
    data = check()
    assert (data["status"], data["fresh"], data["commitment"]) == ("unknown", False, None)


def test_unknown_shows_the_whole_size_never_part_of_an_increase(check):
    """One quota of the namespace cannot be counted, the other bounds 4 cores: 4000 was the increase over the part that
    cmapi reads, which is not the increase (F4)."""
    quota(check.kube, "orders", "broken", {"cpu": "12x"})
    quota(check.kube, "orders", "other", {"requests.cpu": "4"})
    data = check()
    assert (data["status"], data["fresh"], data["commitment"]) == ("unknown", False, None)
    assert data["asked"] == {"cpu": 8000, "memory": 16 * GiB}


def test_an_increase_under_one_millicore_or_one_byte_is_rounded_up(check):
    """The check counted it, so `asked` does not say 0 (F5)."""
    quota(check.kube, "orders", "q", {"cpu": "7.9995", "memory": "17179869183.5"})
    assert check()["asked"] == {"cpu": 1, "memory": 1}


# ---- the route only reads

def test_the_check_records_no_request_no_hold_and_no_job(check):
    def rows() -> list[int]:
        with check.ctx.db.session() as s:
            return [s.query(t).count() for t in (ChangeRequestRow, CapacityReservationRow, JobRow)]

    quota(check.kube, "orders", "q", {"requests.cpu": "2"})
    before = rows()
    assert check()["asked"]["cpu"] == 6000
    assert rows() == before
