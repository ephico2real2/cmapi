"""#950: the drift read honours the annotation cmapi.net/unmanaged-exception on a Role or RoleBinding that Git does not hold.

docs/02, "Rules for every read": "An exception is acknowledged by an annotation on the object itself
(cmapi.net/unmanaged-exception), never by an allowlist inside cmapi." The live RBAC reads already show it (`exception` of
GET .../rolebindings). Since #948 the drift read lists each Role and RoleBinding that Git does not hold, and each one made the
state `drift`, acknowledged or not. The owner, decision 25 (2026-12-04): an acknowledged one is still listed, with the
annotation's value, and does not by itself make the state `drift`. Decision 26 (2026-12-04): the value starts with the digest
of what the object grants (a Role's rules; a RoleBinding's roleRef and subjects); the drift read computes it live, and an
object whose digest differs, or whose exception has none, counts as drift.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_drift_exception_950.py -q -W ignore
"""
from __future__ import annotations

from typing import Any

from cmapi.core.access import EXCEPTION_ANNOTATION, grants_digest
from test_drift_unheld_rbac_935 import ADMIN, DEPLOYER, DRIFT, RBAC, _platform
from test_live_reads_15 import BINDING_YAML, _drift_world, ok, put, two  # noqa: F401 (two: the fixture)

REASON = "SEC-1234: vendor support until 2027-01-31, approved by sec-team"
VENDOR = {"roleRef": ADMIN, "subjects": [{"kind": "User", "apiGroup": RBAC, "name": "vendor-1"}]}
READ_SECRETS = {"rules": [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"]}]}


def _digest(kind: str, grants: dict[str, Any]) -> str:
    return grants_digest(kind, grants, "pay-dev")


def _ack(kind: str, grants: dict[str, Any], reason: str = REASON) -> dict[str, Any]:
    """The metadata of an object acknowledged as it grants now: `sha256:<hex> <reason>`."""
    return {"annotations": {EXCEPTION_ANNOTATION: f"{_digest(kind, grants)} {reason}"}}


def _row(obj: str, digest: str, exception: str | None = None, acknowledgement: str | None = None) -> dict:
    return {"object": obj, "field": "", "git": None, "live": "present", "removal": False, "exception": exception,
            "digest": digest, "acknowledgement": acknowledgement}


def test_an_acknowledged_rolebinding_is_listed_and_the_namespace_is_in_sync(two, keys):
    """The issue's proof: a RoleBinding that Git does not hold, acknowledged with its digest, is listed with the value; the
    state is in-sync, since no difference that nobody acknowledged is left."""
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    meta = _ack("RoleBinding", VENDOR)
    put(kubes["CRC"], "RoleBinding", "vendor", "pay-dev", metadata=meta, **VENDOR)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "in-sync"
    assert body["differences"] == [_row("RoleBinding/vendor", _digest("RoleBinding", VENDOR),
                                        meta["annotations"][EXCEPTION_ANNOTATION], "acknowledged")]


def test_the_same_rolebinding_without_the_annotation_is_drift_and_shows_its_digest(two, keys):
    """Each row carries the live digest, so the portal or a person can copy it into the annotation."""
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "RoleBinding", "vendor", "pay-dev", **VENDOR)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert body["differences"] == [_row("RoleBinding/vendor", _digest("RoleBinding", VENDOR))]


def test_an_acknowledged_role_is_listed_and_the_namespace_is_in_sync(two, keys):
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "Role", "secrets-read", "pay-dev", metadata=_ack("Role", READ_SECRETS), **READ_SECRETS)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "in-sync"
    assert [(d["object"], d["acknowledgement"]) for d in body["differences"]] == [("Role/secrets-read", "acknowledged")]


def test_an_exception_with_no_digest_is_drift(two, keys):
    """Decision 26: an acknowledgement that names no digest acknowledges nothing it can check."""
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "RoleBinding", "vendor", "pay-dev", metadata={"annotations": {EXCEPTION_ANNOTATION: REASON}}, **VENDOR)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert body["differences"] == [_row("RoleBinding/vendor", _digest("RoleBinding", VENDOR), REASON, "no-digest")]


def test_a_widened_role_after_its_acknowledgement_is_drift(two, keys):
    """Decision 26: what is acknowledged is what the Role granted then. Widened to secrets:*, it is changed since."""
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    put(kube, "Role", "secrets-read", "pay-dev", metadata=_ack("Role", READ_SECRETS), **READ_SECRETS)
    assert ok(client, keys, DRIFT)["state"] == "in-sync"
    wide = {"rules": [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["*"]}]}
    kube.objects[("Role", "pay-dev", "secrets-read")]["rules"] = wide["rules"]
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    [row] = body["differences"]
    assert (row["acknowledgement"], row["digest"]) == ("changed-since-acknowledged", _digest("Role", wide))


def test_a_subject_added_after_the_acknowledgement_is_drift(two, keys):
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    put(kube, "RoleBinding", "vendor", "pay-dev", metadata=_ack("RoleBinding", VENDOR), **VENDOR)
    kube.objects[("RoleBinding", "pay-dev", "vendor")]["subjects"] = [
        *VENDOR["subjects"], {"kind": "User", "apiGroup": RBAC, "name": "mallory"}]
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert [d["acknowledgement"] for d in body["differences"]] == ["changed-since-acknowledged"]


def test_reordering_rules_and_subjects_keeps_the_acknowledgement(two, keys):
    """The canonical form ignores what grants nothing: the order of rules, of subjects and of each rule's lists, a repeat,
    and the apiGroups the API server defaults."""
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    rules = {"rules": [{"apiGroups": [""], "resources": ["pods", "secrets"], "verbs": ["get", "list"]},
                       {"apiGroups": ["apps"], "resources": ["deployments"], "verbs": ["get"]}]}
    binding = {"roleRef": ADMIN, "subjects": [{"kind": "User", "apiGroup": RBAC, "name": "vendor-1"},
                                              {"kind": "ServiceAccount", "name": "ci", "namespace": "pay-dev"}]}
    put(kube, "Role", "support", "pay-dev", metadata=_ack("Role", rules),
        rules=[{"verbs": ["get"], "resources": ["deployments"], "apiGroups": ["apps"]},
               {"apiGroups": [""], "resources": ["secrets", "pods", "pods"], "verbs": ["list", "get"]}])
    put(kube, "RoleBinding", "vendor", "pay-dev", metadata=_ack("RoleBinding", binding),
        roleRef={"kind": "ClusterRole", "name": "admin"},
        subjects=[{"kind": "ServiceAccount", "name": "ci"}, {"kind": "User", "name": "vendor-1"},
                  {"kind": "User", "apiGroup": RBAC, "name": "vendor-1"}])
    body = ok(client, keys, DRIFT)
    assert body["state"] == "in-sync"
    assert [(d["object"], d["acknowledgement"]) for d in body["differences"]] == [
        ("Role/support", "acknowledged"), ("RoleBinding/vendor", "acknowledged")]


def test_an_empty_annotation_acknowledges_nothing(two, keys):
    """As the live reads read it (core/live_read.py binding_row: the value `or None`): an empty value is no exception."""
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "RoleBinding", "vendor", "pay-dev", metadata={"annotations": {EXCEPTION_ANNOTATION: ""}}, **VENDOR)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert body["differences"] == [_row("RoleBinding/vendor", _digest("RoleBinding", VENDOR))]


def test_one_unacknowledged_object_beside_an_acknowledged_one_is_drift(two, keys):
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "Role", "secrets-read", "pay-dev", metadata=_ack("Role", READ_SECRETS), **READ_SECRETS)
    put(kubes["CRC"], "RoleBinding", "extra", "pay-dev", roleRef=ADMIN, subjects=DEPLOYER)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert [(d["object"], d["acknowledgement"]) for d in body["differences"]] == [
        ("Role/secrets-read", "acknowledged"), ("RoleBinding/extra", None)]


def test_an_acknowledged_object_does_not_hide_a_difference_from_git(two, keys):
    """The annotation acknowledges the object it is on and nothing else: a quota that differs from Git is still drift."""
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    kubes["CRC"].objects[("ResourceQuota", "pay-dev", "pay-dev-quota")]["spec"]["hard"]["requests.cpu"] = "8"
    put(kubes["CRC"], "RoleBinding", "vendor", "pay-dev", metadata=_ack("RoleBinding", VENDOR), **VENDOR)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert {"object": "ResourceQuota/pay-dev-quota", "field": "spec.hard.requests.cpu", "git": "4", "live": "8",
            "removal": False, "exception": None, "digest": None, "acknowledgement": None} in body["differences"]
    assert [d["acknowledgement"] for d in body["differences"] if d["object"] == "RoleBinding/vendor"] == ["acknowledged"]


def test_the_annotation_on_a_rolebinding_git_holds_acknowledges_nothing(two, keys):
    """An object that Git holds is cmapi's, not unmanaged: the annotation does not turn its difference from Git into an
    exception, so a hand edit of a binding that Git holds stays drift."""
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    git.branches["main"]["clusters/CRC/namespaces/pay-dev/rolebinding-viewers.yaml"] = BINDING_YAML.format(name="viewers")
    git._sha("main")
    grants = {"roleRef": ADMIN, "subjects": [{"kind": "Group", "name": "payments-admins", "apiGroup": RBAC}]}
    put(kube, "RoleBinding", "viewers", "pay-dev", metadata=_ack("RoleBinding", grants), **grants)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    [diff] = body["differences"]
    assert (diff["object"], diff["field"], diff["exception"], diff["acknowledgement"]) == \
        ("RoleBinding/viewers", "roleRef and subjects", None, None)


def test_the_platform_bindings_stay_out_beside_an_acknowledged_one(two, keys):
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    _platform(kube)
    put(kube, "RoleBinding", "vendor", "pay-dev", metadata=_ack("RoleBinding", VENDOR), **VENDOR)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "in-sync"
    assert [d["object"] for d in body["differences"]] == ["RoleBinding/vendor"]


def test_the_digest_is_of_the_canonical_form():
    """The canonical form of core/access.py grants_digest, written out: anyone can compute the same digest without cmapi."""
    import hashlib
    import json
    role = {"rules": [{"verbs": ["list", "get", "get"], "resources": ["pods"]}]}
    form = {"kind": "Role", "rules": [{"apiGroups": [], "nonResourceURLs": [], "resourceNames": [], "resources": ["pods"],
                                       "verbs": ["get", "list"]}]}
    text = json.dumps(form, sort_keys=True, separators=(",", ":")).encode()
    assert grants_digest("Role", role, "x") == "sha256:" + hashlib.sha256(text).hexdigest()
    binding = {"roleRef": {"kind": "Role", "name": "r"}, "subjects": [{"kind": "ServiceAccount", "name": "ci"}]}
    form = {"kind": "RoleBinding", "roleRef": {"apiGroup": RBAC, "kind": "Role", "name": "r"},
            "subjects": [{"apiGroup": "", "kind": "ServiceAccount", "name": "ci", "namespace": "x"}]}
    text = json.dumps(form, sort_keys=True, separators=(",", ":")).encode()
    assert grants_digest("RoleBinding", binding, "x") == "sha256:" + hashlib.sha256(text).hexdigest()
    assert grants_digest("ClusterRole", role, "x") is None
