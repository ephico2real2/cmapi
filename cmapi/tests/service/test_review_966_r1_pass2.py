"""Reviewer 1 of PR #966, second pass (d43723a7, decision 26): can a widened object read as acknowledged?

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_review_966_r1_pass2.py -q -W ignore
"""
from __future__ import annotations

import copy

import pytest

from cmapi.core.access import EXCEPTION_ANNOTATION, acknowledged_digest, grants_digest
from cmapi.core.plan_read import Difference
from test_drift_unheld_rbac_935 import DRIFT, RBAC
from test_live_reads_15 import NS_YAML, _drift_world, ok, put, two  # noqa: F401 (two: the fixture)

NS = "pay-dev"
RULE = {"apiGroups": [""], "resources": ["secrets"], "resourceNames": ["one"], "verbs": ["get"]}
ROLE = {"rules": [RULE, {"apiGroups": ["apps"], "resources": ["deployments"], "verbs": ["get", "list"]}]}
BINDING = {"roleRef": {"apiGroup": RBAC, "kind": "Role", "name": "support"},
           "subjects": [{"kind": "User", "apiGroup": RBAC, "name": "vendor-1"},
                        {"kind": "ServiceAccount", "name": "robot"}]}


def _role(change) -> dict:
    role = copy.deepcopy(ROLE)
    change(role["rules"])
    return role


def _binding(change) -> dict:
    binding = copy.deepcopy(BINDING)
    change(binding)
    return binding


# --------------------------------------------------------------------------- 1. every widening changes the digest

@pytest.mark.parametrize("change", [
    lambda r: r[0].pop("resourceNames"),                                   # one name -> every name (ResourceNameMatches)
    lambda r: r[0].update(resourceNames=[]),
    lambda r: r[0]["resourceNames"].append("two"),
    lambda r: r[0]["verbs"].append("*"),
    lambda r: r[0].update(verbs=["*"]),
    lambda r: r[0]["verbs"].append("list"),
    lambda r: r[0]["apiGroups"].append("*"),
    lambda r: r[0]["resources"].append("secrets/status"),
    lambda r: r[0]["resources"].append("*"),
    lambda r: r[0].update(nonResourceURLs=["/metrics"]),
    lambda r: r.append({"apiGroups": [""], "resources": ["pods/exec"], "verbs": ["create"]}),
    lambda r: r.__setitem__(slice(None), [{"apiGroups": ["", "apps"], "resources": ["secrets", "deployments"],
                                           "resourceNames": ["one"], "verbs": ["get", "list"]}]),   # the two rules merged
    lambda r: r[0].update(resources=["Secrets"]),                           # case is kept: the authorizer compares exactly
    lambda r: r[0].update(resources=["secrets "]),
    lambda r: r[0].update(resources=['secrets","verbs":["*"],"x":["']),      # JSON text in a name stays one string
], ids=lambda c: None)
def test_each_change_of_a_roles_rules_changes_its_digest(change):
    assert grants_digest("Role", _role(change), NS) != grants_digest("Role", ROLE, NS)


@pytest.mark.parametrize("change", [
    lambda b: b["roleRef"].update(kind="ClusterRole"),                     # Role support -> ClusterRole support
    lambda b: b["roleRef"].update(name="admin"),
    lambda b: b["roleRef"].update(apiGroup="other.io"),
    lambda b: b["subjects"].append({"kind": "User", "apiGroup": RBAC, "name": "mallory"}),
    lambda b: b["subjects"].append({"kind": "Group", "apiGroup": RBAC, "name": "system:authenticated"}),
    lambda b: b["subjects"][0].update(kind="Group"),                       # User vendor-1 -> Group vendor-1
    lambda b: b["subjects"][0].update(name="Vendor-1"),
    lambda b: b["subjects"][1].update(namespace="other"),                  # robot of pay-dev -> robot of other
    lambda b: b["subjects"][1].update(kind="User"),                        # ServiceAccount robot -> User robot
    lambda b: b["subjects"][1].update(name="default"),
], ids=lambda c: None)
def test_each_change_of_a_bindings_grant_changes_its_digest(change):
    assert grants_digest("RoleBinding", _binding(change), NS) != grants_digest("RoleBinding", BINDING, NS)


def test_what_the_api_server_defaults_and_what_rbac_ignores_keeps_the_digest():
    """kubernetes v1.31.0 pkg/apis/rbac/v1/defaults.go (SetDefaults_RoleBinding, SetDefaults_Subject); the authorizer's
    appliesToUser (pkg/registry/rbac/validation/rule.go) takes the binding's namespace for a ServiceAccount with none."""
    same = _binding(lambda b: (b["roleRef"].pop("apiGroup"), b["subjects"][0].pop("apiGroup"),
                               b["subjects"][1].update(apiGroup="", namespace=NS), b["subjects"].reverse(),
                               b["subjects"].append(dict(b["subjects"][0]))))
    assert grants_digest("RoleBinding", same, NS) == grants_digest("RoleBinding", BINDING, NS)
    assert grants_digest("RoleBinding", BINDING, "other") != grants_digest("RoleBinding", BINDING, NS)
    role = _role(lambda r: (r.reverse(), r.append(dict(r[0])), r[0]["verbs"].reverse(), r[0]["verbs"].append("get"),
                            r[1].update(nonResourceURLs=[])))
    assert grants_digest("Role", role, NS) == grants_digest("Role", ROLE, NS)
    assert grants_digest("Role", ROLE, NS) != grants_digest("RoleBinding", ROLE, NS)


# --------------------------------------------------------------------------- the value: no prefix, case or space trick

D = "sha256:" + "ab" * 32


@pytest.mark.parametrize("value,found", [
    (D, D), (f"{D} reason", D), (f"{D}\treason", D), (f"{D}\nreason", D), (f"{D} sha256:{'cd' * 32}", D),
    (f" {D}", None), (f"\n{D}", None), (D.upper(), None), ("SHA256:" + "ab" * 32, None), (D + "a", None), (D[:-1], None),
    (D + ":x", None), (D + "-", None), (f"x {D}", None), ("sha256:" + "AB" * 32, None), ("sha512:" + "ab" * 64, None),
    (D.replace("sha256:", "sha256: "), None), ("", None), (None, None),
])
def test_the_digest_of_a_value_is_at_its_start_whole_and_lowercase(value, found):
    assert acknowledged_digest(value) == found


def test_only_the_objects_own_digest_now_acknowledges():
    other = "sha256:" + "cd" * 32
    assert Difference("Role/x", "", None, "present", exception=f"{D} r", digest=D).acknowledgement == "acknowledged"
    assert Difference("Role/x", "", None, "present", exception=f"{other} {D}", digest=D).acknowledgement == \
        "changed-since-acknowledged"
    assert Difference("Role/x", "", None, "present", exception=f"{D[:-1]} {D}", digest=D).acknowledgement == "no-digest"
    assert Difference("Role/x", "", None, "present", exception=f"{D} r", digest=None).acknowledgement == \
        "changed-since-acknowledged"
    assert Difference("Role/x", "", None, "present", digest=D).acknowledgement is None


# --------------------------------------------------------------------------- 3. what the digest does not cover (as built)

def _ack(kind: str, grants: dict, reason: str = "SEC-1") -> dict:
    return {"annotations": {EXCEPTION_ANNOTATION: f"{grants_digest(kind, grants, NS)} {reason}"}}


def test_whoever_widens_the_object_can_acknowledge_it_again_in_the_same_write(two, keys):
    """As built, and docs/02 must not say otherwise: one write that widens the Role and puts the new digest in the annotation
    leaves the state in-sync at every read. cmapi stores nothing, so nothing says the acknowledgement was renewed."""
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    narrow = {"rules": [{"apiGroups": [""], "resources": ["pods"], "verbs": ["get"]}]}
    wide = {"rules": [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["*"]}]}
    put(kube, "Role", "support", NS, metadata=_ack("Role", narrow), **narrow)
    assert ok(client, keys, DRIFT)["state"] == "in-sync"
    put(kube, "Role", "support", NS, metadata=_ack("Role", wide), **wide)          # one PATCH: the rules and the annotation
    body = ok(client, keys, DRIFT)
    assert (body["state"], body["differences"][0]["acknowledgement"]) == ("in-sync", "acknowledged")


def test_a_bindings_digest_does_not_cover_the_clusterrole_it_names(two, keys):
    """As built (decision 26: "a RoleBinding's roleRef and subjects"): the ClusterRole that an acknowledged RoleBinding names
    is widened, and the binding's row and the state stay the same."""
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    put(kube, "ClusterRole", "vendor-read", rules=[{"apiGroups": [""], "resources": ["pods"], "verbs": ["get"]}])
    binding = {"roleRef": {"apiGroup": RBAC, "kind": "ClusterRole", "name": "vendor-read"},
               "subjects": [{"kind": "User", "apiGroup": RBAC, "name": "vendor-1"}]}
    put(kube, "RoleBinding", "vendor", NS, metadata=_ack("RoleBinding", binding), **binding)
    before = ok(client, keys, DRIFT)
    kube.objects[("ClusterRole", "", "vendor-read")]["rules"] = [{"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]}]
    after = ok(client, keys, DRIFT)
    assert before["state"] == after["state"] == "in-sync" and before["differences"] == after["differences"]


def test_a_role_that_an_acknowledged_binding_names_is_its_own_row(two, keys):
    """A Role of the namespace that Git does not hold has its own row and digest, so widening it is drift though the binding's
    digest is unchanged."""
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    narrow = {"rules": [{"apiGroups": [""], "resources": ["pods"], "verbs": ["get"]}]}
    put(kube, "Role", "support", NS, metadata=_ack("Role", narrow), **narrow)
    put(kube, "RoleBinding", "vendor", NS, metadata=_ack("RoleBinding", BINDING), **copy.deepcopy(BINDING))
    assert ok(client, keys, DRIFT)["state"] == "in-sync"
    kube.objects[("Role", NS, "support")]["rules"] = [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["*"]}]
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert [(d["object"], d["acknowledgement"]) for d in body["differences"]] == \
        [("Role/support", "changed-since-acknowledged"), ("RoleBinding/vendor", "acknowledged")]
