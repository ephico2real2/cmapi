"""#973: the drift read covers only what cmapi creates and owns, never a Role or RoleBinding that cmapi did not create.

The owner's decision 28 (2026-12-04): "cmapi should not concern itself with things that it didnt create or owned for the role
or clusterroles. It doenst have fo report drift on them." GET .../namespaces/{ns}/drift compares the objects of the namespace's
folder in Git with the cluster (core/plan_read.py, read_plan) and nothing else. #948 had made it list every live Role and
RoleBinding of the namespace that Git does not hold; these tests prove such objects are not listed, not even read, and leave
the namespace in-sync. The live RBAC reads of story #15 (GET .../roles, .../rolebindings) are reads, not drift, and keep
their own tests in test_live_reads_15.py.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_drift_owned_only_973.py -q -W ignore
"""
from __future__ import annotations

from cmapi.core.clients.kube import KubeError
from test_live_reads_15 import _drift_world, ok, put, two  # noqa: F401 (two: the fixture)

DRIFT = "/api/v1/clusters/CRC/namespaces/pay-dev/drift"
RBAC = "rbac.authorization.k8s.io"
ADMIN = {"apiGroup": RBAC, "kind": "ClusterRole", "name": "admin"}
MALLORY = [{"kind": "User", "apiGroup": RBAC, "name": "mallory"}]


def test_a_rolebinding_cmapi_did_not_create_is_not_drift(two, keys):
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "RoleBinding", "extra", "pay-dev", roleRef=ADMIN, subjects=MALLORY)
    body = ok(client, keys, DRIFT)
    assert (body["state"], body["differences"]) == ("in-sync", [])


def test_a_role_cmapi_did_not_create_is_not_drift(two, keys):
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "Role", "secrets-all", "pay-dev",
        rules=[{"apiGroups": [""], "resources": ["secrets"], "verbs": ["*"]}])
    body = ok(client, keys, DRIFT)
    assert (body["state"], body["differences"]) == ("in-sync", [])


def test_a_rolebinding_labelled_managed_by_hand_is_not_drift(two, keys):
    """cmapi.net/managed on an object that Git does not hold does not make it cmapi's: whoever may create a RoleBinding in the
    namespace sets its labels too. What cmapi created is what its folder in Git holds."""
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "RoleBinding", "old-grant", "pay-dev", metadata={"labels": {"cmapi.net/managed": "true"}},
        roleRef=ADMIN, subjects=MALLORY)
    body = ok(client, keys, DRIFT)
    assert (body["state"], body["differences"]) == ("in-sync", [])


def test_the_drift_read_does_not_list_roles_or_rolebindings_git_does_not_hold(two, keys, monkeypatch):
    """With no Role or RoleBinding in Git's folder, the drift read lists neither kind: a list of either that the cluster
    would refuse changes nothing, since it is never made."""
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    put(kube, "RoleBinding", "extra", "pay-dev", roleRef=ADMIN, subjects=MALLORY)
    listing, listed = kube.list, []

    def list_(kind, *args, **kwargs):
        if kind in ("Role", "RoleBinding"):
            listed.append(kind)
            raise KubeError(403, f"list {kind}", "forbidden")
        return listing(kind, *args, **kwargs)

    monkeypatch.setattr(kube, "list", list_)
    body = ok(client, keys, DRIFT)
    assert listed == []
    assert (body["state"], body["differences"]) == ("in-sync", [])
