"""#1180: POST /api/v1/capacity:check with `namespace` sizes the increase from the cluster's quota ledger.

The route read the namespace's quota with its own rules and then added the increase to the ledger's total. A quantity that
cmapi cannot read, in any namespace of the cluster, answered 500, and where the two rules differed the increase was wrong.

Every check here asks for the dev tier `small` (8 cores, 16 GiB) on CRC. Its limits in dev are its size x overcommit
(test_capacity_302.py): 64 cores x 2 = 128 cores, and 256 GiB x 1.25 = 320 GiB.
"""
from __future__ import annotations

import pytest

from cmapi.core.db.models import CapacityReservationRow, ChangeRequestRow, JobRow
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


# ---- the route only reads

def test_the_check_records_no_request_no_hold_and_no_job(check):
    def rows() -> list[int]:
        with check.ctx.db.session() as s:
            return [s.query(t).count() for t in (ChangeRequestRow, CapacityReservationRow, JobRow)]

    quota(check.kube, "orders", "q", {"requests.cpu": "2"})
    before = rows()
    assert check()["asked"]["cpu"] == 6000
    assert rows() == before
