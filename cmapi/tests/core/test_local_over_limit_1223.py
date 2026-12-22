"""#1223 in the local reference app (examples/local/app.py): on a cluster over its limit, a change is refused only for a
resource that it raises, as in the service (core/capacity_backend.py, refuse_raised).

Kubernetes' quota admission compares the new usage, masked to the resources whose usage the request increases, with each
one's own hard limit (apiserver, admission/plugin/resourcequota/controller.go, v1.35.0, L611-L617). Before the fix the app
refused every plan on an `exceeded` cluster, so a label change, or the lowering that would bring the cluster back under its
limit, was refused.
"""
from __future__ import annotations

import pytest

from conftest import person
from test_local_dry_run_613 import local  # noqa: F401 - a fixture

OLA = person("ola", roles={"cmapi-requester"})
NS = {"cmapi.net/team": "payments", "cmapi.net/cost-center": "cc-4410", "app.ephico2real.com/component": "api"}
DL = {"cmapi.net/team-dl": "payments-team@ephico2real.com"}


@pytest.fixture
def small(local, monkeypatch):  # noqa: F811 - the fixture above
    """payments-dev in Git on tier small (8 cores, 16Gi); the files are not validated here (no kubeconform or kyverno)."""
    monkeypatch.setattr(local.VALIDATOR, "validate", lambda *a, **kw: [])
    local.GIT.read_folder.return_value = ({}, None)
    local.CLUSTER.managed_namespaces.return_value = []
    created = local.plan_namespace(OLA, "OCP_LOCAL", {"namespace": "payments-dev", "tier": "small", "labels": NS,
                                                      "annotations": DL}, action="create")
    local.GIT.read_folder.return_value = (dict(created["files"]), "sha")
    return local


def committed(local, cpu: str, memory: str) -> None:  # noqa: F811
    """What the cluster's managed quotas commit, of 128 cores and 320Gi (local/config: 64 cores and 256Gi, dev overcommit)."""
    local.CLUSTER.managed_namespaces.return_value = [{"cpu": ["0", cpu], "memory": ["0", memory]}]


def update(local, body):  # noqa: F811
    return local.plan_namespace(OLA, "OCP_LOCAL", {"namespace": "payments-dev", **body}, action="update")


def custom(cpu: str, memory: str) -> dict:
    return {"tier": "custom", "quota": {"requests.cpu": cpu, "requests.memory": memory, "pods": "50"}}


@pytest.mark.parametrize("body", [{"labels": {"cmapi.net/cost-center": "cc-9000"}}, custom("4", "8Gi")],
                         ids=["label", "lower"])
def test_a_change_that_raises_nothing_is_planned_on_a_cluster_over_its_limit(small, body):
    committed(small, "132", "324Gi")
    plan = update(small, body)
    assert plan["capacity"].status == "exceeded" and plan["facts"]["capacity"] == "exceeded"


def test_a_memory_raise_that_fits_is_planned_while_cpu_is_over(small):
    committed(small, "132", "100Gi")
    plan = update(small, custom("8", "20Gi"))
    assert plan["capacity"].status == "exceeded" and plan["capacity"].over == ("cpu",)


@pytest.mark.parametrize("body, memory, resource", [(custom("9", "8Gi"), "100Gi", "cpu"), (custom("8", "20Gi"), "317Gi", "memory")],
                         ids=["cpu-raised-memory-lowered", "memory-raised-past-its-limit"])
def test_a_raise_of_a_resource_over_its_limit_is_refused(small, body, memory, resource):
    """132 of 128 cores in both; the refusal names the raised resource that does not fit, not the one furthest over."""
    committed(small, "132", memory)
    with pytest.raises(small.Problem) as refused:
        update(small, body)
    assert refused.value.code == "capacity-exceeded" and refused.value.detail == f"{resource} would exceed the cluster"


# The change is sized from the quota that Git holds, as the service sizes it (core/pipeline.py, #710): not from today's catalog
# (Codex's review of #1223, finding 2).
def test_a_label_change_that_renders_a_grown_tier_is_refused_for_the_raise(small, monkeypatch):
    """The catalog's small grew to 9 cores since Git's 8: the label change renders 9, a raise of 1 core over the limit."""
    committed(small, "132", "100Gi")
    monkeypatch.setitem(small.CFG.tiers.resolve("dev", "small").quota, "requests.cpu", "9")
    with pytest.raises(small.Problem) as refused:
        update(small, {"labels": {"cmapi.net/cost-center": "cc-9000"}})
    assert refused.value.code == "capacity-exceeded" and refused.value.detail == "cpu would exceed the cluster"


def test_lowering_an_existing_custom_quota_is_planned_over_the_limit(small):
    small.GIT.read_folder.return_value = (dict(update(small, custom("8", "20Gi"))["files"]), "sha")
    committed(small, "132", "324Gi")
    plan = update(small, custom("4", "8Gi"))
    assert plan["facts"]["capacity"] == "exceeded"
