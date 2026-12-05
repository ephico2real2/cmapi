"""#935: the drift read reports each Role and RoleBinding of a managed namespace that Git does not hold.

The approved admin grant (the owner, 2026-12-02) names its risk: "admin can create Roles and RoleBindings in this namespace
outside Git; the drift read reports them" (mockups/portal/Main.dc.html, ADMIN_RISK). GET .../namespaces/{ns}/drift compared
only the objects of Git's folder (read_plan), so such an object was in no list. It is a difference now, `present` on the
cluster and absent in Git; the RoleBindings that OpenShift makes in every namespace are not.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_drift_unheld_rbac_935.py -q -W ignore
"""
from __future__ import annotations

from cmapi.core.access import grants_digest
from cmapi.core.clients.kube import KubeError
from test_live_reads_15 import BINDING_YAML, _drift_world, ok, put, two  # noqa: F401 (two: the fixture)

DRIFT = "/api/v1/clusters/CRC/namespaces/pay-dev/drift"
RBAC = "rbac.authorization.k8s.io"
ADMIN = {"apiGroup": RBAC, "kind": "ClusterRole", "name": "admin"}
DEPLOYER = [{"kind": "ServiceAccount", "name": "deployer", "namespace": "pay-dev"}]
MALLORY = [{"kind": "User", "apiGroup": RBAC, "name": "mallory"}]


def _platform(kube) -> None:
    """What OpenShift's controllers make in every namespace (openshift-controller-manager, release-4.18, project_policy.go)."""
    put(kube, "RoleBinding", "system:image-pullers", "pay-dev", roleRef={"apiGroup": RBAC, "kind": "ClusterRole",
                                                                         "name": "system:image-puller"},
        subjects=[{"kind": "Group", "apiGroup": RBAC, "name": "system:serviceaccounts:pay-dev"}])
    put(kube, "RoleBinding", "system:image-builders", "pay-dev", roleRef={"apiGroup": RBAC, "kind": "ClusterRole",
                                                                          "name": "system:image-builder"},
        subjects=[{"kind": "ServiceAccount", "name": "builder", "namespace": "pay-dev"}])
    put(kube, "RoleBinding", "system:deployers", "pay-dev", roleRef={"apiGroup": RBAC, "kind": "ClusterRole",
                                                                     "name": "system:deployer"}, subjects=DEPLOYER)


def test_a_rolebinding_made_outside_git_is_a_difference(two, keys):
    """The issue's proof: a managed namespace whose folder has no RoleBinding `extra`, and a live RoleBinding `extra`."""
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "RoleBinding", "extra", "pay-dev", roleRef=ADMIN,
        subjects=[{"kind": "User", "apiGroup": RBAC, "name": "mallory"}])
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert body["differences"] == [{"object": "RoleBinding/extra", "field": "", "git": None, "live": "present", "removal": False,
                                    "exception": None, "acknowledgement": None,
                                    "digest": grants_digest("RoleBinding", {"roleRef": ADMIN, "subjects": MALLORY}, "pay-dev")}]


def test_a_role_made_outside_git_is_a_difference(two, keys):
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "Role", "secrets-all", "pay-dev",
        rules=[{"apiGroups": [""], "resources": ["secrets"], "verbs": ["*"]}])
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert body["differences"] == [{"object": "Role/secrets-all", "field": "", "git": None, "live": "present", "removal": False,
                                    "exception": None, "acknowledgement": None, "digest": grants_digest(
                                        "Role", {"rules": [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["*"]}]},
                                        "pay-dev")}]


def test_the_rolebindings_git_holds_and_the_platforms_are_not_differences(two, keys):
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    git.branches["main"]["clusters/CRC/namespaces/pay-dev/rolebinding-viewers.yaml"] = BINDING_YAML.format(name="viewers")
    git._sha("main")
    put(kube, "RoleBinding", "viewers", "pay-dev", roleRef={"apiGroup": RBAC, "kind": "ClusterRole", "name": "view"},
        subjects=[{"kind": "Group", "name": "payments-admins", "apiGroup": RBAC}])
    _platform(kube)
    put(kube, "RoleBinding", "elsewhere", "other-ns", roleRef=ADMIN, subjects=DEPLOYER)    # another namespace's: not read
    body = ok(client, keys, DRIFT)
    assert (body["state"], body["differences"]) == ("in-sync", [])


def test_a_platform_name_that_grants_more_is_a_difference(two, keys):
    """Under a platform binding's name, another subject or another role is a grant that someone made: removing subjects is
    the documented way to turn one off ("remove subjects to disable"), adding one is not."""
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    _platform(kube)
    kube.objects[("RoleBinding", "pay-dev", "system:deployers")]["subjects"] = [
        *DEPLOYER, {"kind": "ServiceAccount", "name": "ci", "namespace": "pay-dev"}]
    kube.objects[("RoleBinding", "pay-dev", "system:image-builders")]["roleRef"] = ADMIN
    kube.objects[("RoleBinding", "pay-dev", "system:image-pullers")]["subjects"] = []          # turned off: still the platform's
    body = ok(client, keys, DRIFT)
    assert [d["object"] for d in body["differences"]] == ["RoleBinding/system:deployers", "RoleBinding/system:image-builders"]


def test_a_rolebinding_labelled_managed_by_hand_is_not_a_removal(two, keys):
    """cmapi.net/managed on an object that Git does not hold says nothing of Git: whoever may create a RoleBinding in the
    namespace (admin) sets its labels too, and no prune removes an object for that label. So the binding is `present`, never
    a `removal`, which would read as cmapi's own grant on its way out (review of #948)."""
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "RoleBinding", "old-grant", "pay-dev", metadata={"labels": {"cmapi.net/managed": "true"}},
        roleRef=ADMIN, subjects=[{"kind": "User", "apiGroup": RBAC, "name": "mallory"}])
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert body["differences"] == [{"object": "RoleBinding/old-grant", "field": "", "git": None, "live": "present",
                                    "removal": False, "exception": None, "acknowledgement": None,
                                    "digest": grants_digest("RoleBinding", {"roleRef": ADMIN, "subjects": MALLORY}, "pay-dev")}]


def test_a_role_list_the_cluster_refuses_is_a_difference_not_an_empty_namespace(two, keys, monkeypatch):
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    listing = kube.list

    def list_(kind, *args, **kwargs):
        if kind == "Role":
            raise KubeError(403, "list Role", "forbidden")
        return listing(kind, *args, **kwargs)

    monkeypatch.setattr(kube, "list", list_)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    [unread] = body["differences"]
    assert (unread["object"], unread["git"]) == ("Role/*", "readable") and unread["live"].startswith("cannot read:")


def test_a_rolebinding_list_the_cluster_refuses_is_a_difference(two, keys, monkeypatch):
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    put(kube, "RoleBinding", "extra", "pay-dev", roleRef=ADMIN, subjects=DEPLOYER)
    listing = kube.list

    def list_(kind, *args, **kwargs):
        if kind == "RoleBinding":
            raise KubeError(403, "list RoleBinding", "forbidden")
        return listing(kind, *args, **kwargs)

    monkeypatch.setattr(kube, "list", list_)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    [unread] = body["differences"]
    assert (unread["object"], unread["git"]) == ("RoleBinding/*", "readable") and unread["live"].startswith("cannot read:")
