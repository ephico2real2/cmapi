"""#950: the drift read honours the annotation cmapi.net/unmanaged-exception on a Role or RoleBinding that Git does not hold.

docs/02, "Rules for every read": "An exception is acknowledged by an annotation on the object itself
(cmapi.net/unmanaged-exception), never by an allowlist inside cmapi." The live RBAC reads already show it (`exception` of
GET .../rolebindings). Since #948 the drift read lists each Role and RoleBinding that Git does not hold, and each one made the
state `drift`, acknowledged or not. The owner, decision 25 (2026-12-04): an acknowledged one is still listed, with the
annotation's value, and does not by itself make the state `drift`.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_drift_exception_950.py -q -W ignore
"""
from __future__ import annotations

from test_drift_unheld_rbac_935 import ADMIN, DEPLOYER, DRIFT, RBAC, _platform
from test_live_reads_15 import BINDING_YAML, _drift_world, ok, put, two  # noqa: F401 (two: the fixture)

EXCEPTION = "cmapi.net/unmanaged-exception"
NOTE = "SEC-1234: vendor support until 2027-01-31, approved by sec-team"


def _row(obj: str, exception: str | None) -> dict:
    return {"object": obj, "field": "", "git": None, "live": "present", "removal": False, "exception": exception}


def test_an_acknowledged_rolebinding_is_listed_and_the_namespace_is_in_sync(two, keys):
    """The issue's proof: a RoleBinding that Git does not hold, with the annotation, is listed with its value; the state is
    in-sync, since no difference that nobody acknowledged is left."""
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "RoleBinding", "vendor", "pay-dev", metadata={"annotations": {EXCEPTION: NOTE}}, roleRef=ADMIN,
        subjects=[{"kind": "User", "apiGroup": RBAC, "name": "vendor-1"}])
    body = ok(client, keys, DRIFT)
    assert body["state"] == "in-sync"
    assert body["differences"] == [_row("RoleBinding/vendor", NOTE)]


def test_the_same_rolebinding_without_the_annotation_is_drift(two, keys):
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "RoleBinding", "vendor", "pay-dev", roleRef=ADMIN,
        subjects=[{"kind": "User", "apiGroup": RBAC, "name": "vendor-1"}])
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert body["differences"] == [_row("RoleBinding/vendor", None)]


def test_an_acknowledged_role_is_listed_and_the_namespace_is_in_sync(two, keys):
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "Role", "secrets-read", "pay-dev", metadata={"annotations": {EXCEPTION: NOTE}},
        rules=[{"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"]}])
    body = ok(client, keys, DRIFT)
    assert body["state"] == "in-sync"
    assert body["differences"] == [_row("Role/secrets-read", NOTE)]


def test_an_empty_annotation_acknowledges_nothing(two, keys):
    """As the live reads read it (core/live_read.py binding_row: the value `or None`): an empty value is no exception."""
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "RoleBinding", "vendor", "pay-dev", metadata={"annotations": {EXCEPTION: ""}}, roleRef=ADMIN,
        subjects=DEPLOYER)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert body["differences"] == [_row("RoleBinding/vendor", None)]


def test_one_unacknowledged_object_beside_an_acknowledged_one_is_drift(two, keys):
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "Role", "secrets-read", "pay-dev", metadata={"annotations": {EXCEPTION: NOTE}},
        rules=[{"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"]}])
    put(kubes["CRC"], "RoleBinding", "extra", "pay-dev", roleRef=ADMIN, subjects=DEPLOYER)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert body["differences"] == [_row("Role/secrets-read", NOTE), _row("RoleBinding/extra", None)]


def test_an_acknowledged_object_does_not_hide_a_difference_from_git(two, keys):
    """The annotation acknowledges the object it is on and nothing else: a quota that differs from Git is still drift."""
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    kubes["CRC"].objects[("ResourceQuota", "pay-dev", "pay-dev-quota")]["spec"]["hard"]["requests.cpu"] = "8"
    put(kubes["CRC"], "RoleBinding", "vendor", "pay-dev", metadata={"annotations": {EXCEPTION: NOTE}}, roleRef=ADMIN,
        subjects=DEPLOYER)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert {"object": "ResourceQuota/pay-dev-quota", "field": "spec.hard.requests.cpu", "git": "4", "live": "8",
            "removal": False, "exception": None} in body["differences"]
    assert _row("RoleBinding/vendor", NOTE) in body["differences"]


def test_the_annotation_on_a_rolebinding_git_holds_acknowledges_nothing(two, keys):
    """An object that Git holds is cmapi's, not unmanaged: the annotation does not turn its difference from Git into an
    exception, so a hand edit of a binding that Git holds stays drift."""
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    git.branches["main"]["clusters/CRC/namespaces/pay-dev/rolebinding-viewers.yaml"] = BINDING_YAML.format(name="viewers")
    git._sha("main")
    put(kube, "RoleBinding", "viewers", "pay-dev", metadata={"annotations": {EXCEPTION: NOTE}}, roleRef=ADMIN,
        subjects=[{"kind": "Group", "name": "payments-admins", "apiGroup": RBAC}])
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    [diff] = body["differences"]
    assert (diff["object"], diff["field"], diff["exception"]) == ("RoleBinding/viewers", "roleRef and subjects", None)


def test_the_platform_bindings_stay_out_beside_an_acknowledged_one(two, keys):
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    _platform(kube)
    put(kube, "RoleBinding", "vendor", "pay-dev", metadata={"annotations": {EXCEPTION: NOTE}}, roleRef=ADMIN,
        subjects=DEPLOYER)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "in-sync"
    assert body["differences"] == [_row("RoleBinding/vendor", NOTE)]
