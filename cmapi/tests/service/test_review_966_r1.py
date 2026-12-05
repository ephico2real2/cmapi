"""Reviewer 1 of PR #966 (#950): what cmapi.net/unmanaged-exception must NOT acknowledge, and what must not change.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_review_966_r1.py -q -W ignore
"""
from __future__ import annotations

import pytest

from cmapi.core.access import EXCEPTION_ANNOTATION, exception_of, grants_digest
from cmapi.core.clients.kube import KubeError
from cmapi.core.live_read import binding_row
from cmapi.core.plan_read import Difference, read_plan, unheld_rbac
from test_drift_unheld_rbac_935 import ADMIN, DEPLOYER, DRIFT, RBAC
from test_live_reads_15 import BINDING_YAML, NS_YAML, QUOTA_YAML, _drift_world, call, ok, put, two  # noqa: F401

NOTE = "SEC-1: acknowledged"
ACK = {"annotations": {EXCEPTION_ANNOTATION: NOTE}}
FOLDER = "clusters/CRC/namespaces/pay-dev"


def _vendor(kube, name="vendor", **meta) -> None:
    put(kube, "RoleBinding", name, "pay-dev", metadata=meta or ACK, roleRef=ADMIN, subjects=DEPLOYER)


# --------------------------------------------------------------------------- 1. security: what it cannot acknowledge

@pytest.mark.parametrize("kind", ["Role", "RoleBinding"])
def test_a_refused_list_beside_an_acknowledged_binding_is_drift(two, keys, monkeypatch, kind):
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    _vendor(kube)
    listing = kube.list

    def list_(k, *args, **kwargs):
        if k == kind:
            raise KubeError(403, f"list {k}", "forbidden")
        return listing(k, *args, **kwargs)

    monkeypatch.setattr(kube, "list", list_)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    refused = [d for d in body["differences"] if d["object"] == f"{kind}/*"]
    assert len(refused) == 1 and refused[0]["exception"] is None


def test_a_drifted_key_beside_an_acknowledged_binding_is_drift(two, keys):
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="other")
    _vendor(kubes["CRC"])
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift" and body["driftedKeys"]
    assert all(d["exception"] is None for d in body["differences"] if d["object"] != "RoleBinding/vendor")


def test_the_annotation_on_the_namespace_and_the_quota_acknowledges_nothing(two, keys):
    """The annotation on a Namespace or a ResourceQuota is not read: their differences from Git stay drift."""
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    kube.objects[("Namespace", "", "pay-dev")]["metadata"]["annotations"] = {EXCEPTION_ANNOTATION: NOTE}
    quota = kube.objects[("ResourceQuota", "pay-dev", "pay-dev-quota")]
    quota["metadata"]["annotations"] = {EXCEPTION_ANNOTATION: NOTE}
    quota["spec"]["hard"]["requests.cpu"] = "8"
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert [(d["object"], d["exception"]) for d in body["differences"]] == [("ResourceQuota/pay-dev-quota", None)]


def test_a_namespace_git_dropped_is_a_removal_whatever_is_annotated(two, keys):
    client, _, git, kubes = two
    kube = kubes["CRC"]
    put(kube, "Namespace", "gone-dev", metadata={"labels": {"cmapi.net/managed": "true"}, **ACK})
    put(kube, "RoleBinding", "vendor", "gone-dev", metadata=ACK, roleRef=ADMIN, subjects=DEPLOYER)
    body = ok(client, keys, "/api/v1/clusters/CRC/namespaces/gone-dev/drift")
    assert body["state"] == "drift"
    assert body["differences"] == [{"object": "Namespace/gone-dev", "field": "", "git": None, "live": "present",
                                    "removal": True, "exception": None, "digest": None, "acknowledgement": None}]


def test_a_binding_git_holds_that_the_cluster_lacks_is_drift_beside_an_acknowledged_one(two, keys):
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    git.branches["main"][f"{FOLDER}/rolebinding-viewers.yaml"] = BINDING_YAML.format(name="viewers")
    git._sha("main")
    _vendor(kube)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert {"object": "RoleBinding/viewers", "field": "", "git": "present", "live": None, "removal": False,
            "exception": None, "digest": None, "acknowledgement": None} in body["differences"]


def test_a_binding_git_holds_whose_subjects_were_changed_is_drift_though_annotated(two, keys):
    """Same roleRef as Git, one subject added by hand, and the annotation: the live copy of a Git-held binding."""
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    git.branches["main"][f"{FOLDER}/rolebinding-viewers.yaml"] = BINDING_YAML.format(name="viewers")
    git._sha("main")
    put(kube, "RoleBinding", "viewers", "pay-dev", metadata=ACK,
        roleRef={"apiGroup": RBAC, "kind": "ClusterRole", "name": "view"},
        subjects=[{"kind": "Group", "name": "payments-admins", "apiGroup": RBAC},
                  {"kind": "User", "name": "mallory", "apiGroup": RBAC}])
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert [(d["object"], d["field"], d["exception"]) for d in body["differences"]] == \
        [("RoleBinding/viewers", "roleRef and subjects", None)]


def test_a_binding_git_holds_in_another_namespaces_name_is_drift(two, keys):
    """Git's document names another namespace, so the live binding of the same name is unheld and may be acknowledged; the
    document itself stays a difference, so the state is drift."""
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    git.branches["main"][f"{FOLDER}/rolebinding-viewers.yaml"] = \
        BINDING_YAML.format(name="viewers").replace("namespace: pay-dev", "namespace: elsewhere")
    git._sha("main")
    _vendor(kube, name="viewers")
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert any(d["object"] == "RoleBinding/viewers" and d["exception"] is None for d in body["differences"])


@pytest.mark.parametrize("annotations", [{EXCEPTION_ANNOTATION: 7}, {EXCEPTION_ANNOTATION: None}, {EXCEPTION_ANNOTATION: True},
                                         {EXCEPTION_ANNOTATION: ["x"]}, [EXCEPTION_ANNOTATION], "x", None,
                                         {"cmapi.net/unmanaged-exception ": "x"}, {"CMAPI.NET/unmanaged-exception": "x"}])
def test_a_value_that_is_no_text_acknowledges_nothing(two, keys, annotations):
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "RoleBinding", "vendor", "pay-dev", metadata={"annotations": annotations}, roleRef=ADMIN,
        subjects=DEPLOYER)
    body = ok(client, keys, DRIFT)
    assert body["state"] == "drift"
    assert [(d["object"], d["exception"]) for d in body["differences"]] == [("RoleBinding/vendor", None)]


def test_a_whitespace_value_has_no_digest(two, keys):
    """A value of one space is an exception in both reads alike (exception_of), and, with no digest, drift (decision 26)."""
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    put(kubes["CRC"], "RoleBinding", "vendor", "pay-dev", metadata={"annotations": {EXCEPTION_ANNOTATION: " "}},
        roleRef=ADMIN, subjects=DEPLOYER)
    body = ok(client, keys, DRIFT)
    row = body["differences"][0]
    assert (body["state"], row["exception"], row["acknowledgement"]) == ("drift", " ", "no-digest")


def test_an_other_kind_is_never_listed_or_acknowledged():
    """unheld_rbac asks for Roles and RoleBindings only."""
    asked: list[str] = []

    def list_kind(kind):
        asked.append(kind)
        return [{"kind": kind, "metadata": {"name": "x", "annotations": {EXCEPTION_ANNOTATION: NOTE}}}]

    out = unheld_rbac(list_kind, "pay-dev", {})
    assert asked == ["Role", "RoleBinding"]
    assert [(d.object, d.exception) for d in out] == [("Role/x", NOTE), ("RoleBinding/x", NOTE)]


# --------------------------------------------------------------------------- 2. the live RBAC reads: as before

def _old(b):
    """binding_row's reading on origin/main b6fab6b0, core/live_read.py:89."""
    return b["annotations"].get(EXCEPTION_ANNOTATION) or None


@pytest.mark.parametrize("annotations", [{}, {EXCEPTION_ANNOTATION: ""}, {EXCEPTION_ANNOTATION: " "},
                                         {EXCEPTION_ANNOTATION: "x"}, {"other": "x"}, {EXCEPTION_ANNOTATION: "0"}])
def test_binding_row_reads_the_annotation_as_main_did(annotations):
    """core/clients/access.py `_meta` gives binding_row a dict of str to str, always (its `_map`)."""
    b = {"annotations": annotations, "labels": {}, "subjects": [{"kind": "User", "name": "u"}]}
    row = binding_row("RoleBinding", b)
    assert row["exception"] == _old(b) == exception_of(annotations)
    assert bool(row["findings"]) == (_old(b) is None)


def test_binding_row_without_an_annotations_key_still_raises():
    with pytest.raises(KeyError):
        binding_row("RoleBinding", {"labels": {}, "subjects": []})


def test_the_constant_is_no_longer_in_the_client_module_and_nothing_imports_it_there():
    import cmapi.core.clients.access as client_access
    assert not hasattr(client_access, "EXCEPTION_ANNOTATION")
    assert EXCEPTION_ANNOTATION == "cmapi.net/unmanaged-exception"


def test_the_live_rolebindings_read_shows_the_exception_as_before(two, keys):
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    user = [{"kind": "User", "apiGroup": RBAC, "name": "u1"}]
    for name, value in (("a-none", None), ("b-empty", ""), ("c-space", " "), ("d-text", NOTE)):
        put(kube, "RoleBinding", name, "pay-dev", roleRef=ADMIN, subjects=user,
            metadata={} if value is None else {"annotations": {EXCEPTION_ANNOTATION: value}})
    from cmapi.core.context import AppContext  # noqa: F401
    import time
    for _ in range(50):
        rows = {r["name"]: r for r in ok(client, keys, "/api/v1/clusters/CRC/namespaces/pay-dev/rolebindings")["items"]}
        if len(rows) >= 4:
            break
        time.sleep(0.1)
    assert {n: r["exception"] for n, r in rows.items()} == {"a-none": None, "b-empty": None, "c-space": " ", "d-text": NOTE}
    assert {n: bool(r["findings"]) for n, r in rows.items()} == {"a-none": True, "b-empty": True, "c-space": False,
                                                                 "d-text": False}


# --------------------------------------------------------------------------- 3. the read that ends a request

def test_view_is_the_five_keys_it_was():
    assert Difference("RoleBinding/x", "", None, "present", exception=NOTE).view() == \
        {"object": "RoleBinding/x", "field": "", "plan": None, "live": "present", "removal": False}


def test_read_plan_never_reads_the_annotation():
    """A request whose plan differs from the cluster ends the same way with every object annotated."""
    files = {"namespace.yaml": NS_YAML, "quota.yaml": QUOTA_YAML, "rb.yaml": BINDING_YAML.format(name="viewers")}
    previous = {**files, "old.yaml": BINDING_YAML.format(name="old")}

    def world(meta):
        return {("Namespace", None, "pay-dev"): {"kind": "Namespace", "metadata": {
                    "name": "pay-dev", "labels": {"cmapi.net/managed": "true", "cmapi.net/team": "payments"}, **meta}},
                ("ResourceQuota", "pay-dev", "pay-dev-quota"): {"metadata": {"name": "pay-dev-quota", **meta},
                                                                "spec": {"hard": {"requests.cpu": "8"}}},
                ("RoleBinding", "pay-dev", "viewers"): {"metadata": {"name": "viewers", **meta}, "roleRef": ADMIN,
                                                        "subjects": DEPLOYER},
                ("RoleBinding", "pay-dev", "old"): {"metadata": {"name": "old", **meta}, "roleRef": ADMIN,
                                                    "subjects": DEPLOYER}}

    plain, annotated = world({}), world(ACK)
    for child_metadata in (False, True):
        a = read_plan(lambda *i: plain.get(i), "pay-dev", files, previous, child_metadata=child_metadata)
        b = read_plan(lambda *i: annotated.get(i), "pay-dev", files, previous, child_metadata=child_metadata)
        assert a == b and not a.ok and not a.only_removals and a.summary() == b.summary()
        assert len(a.differences) == 3 and all(d.exception is None for d in a.differences)
        assert [d.view() for d in a.differences] == [d.view() for d in b.differences]
    only = {k: v for k, v in annotated.items() if k[2] != "viewers" or True}
    only[("ResourceQuota", "pay-dev", "pay-dev-quota")]["spec"]["hard"]["requests.cpu"] = "4"
    only[("RoleBinding", "pay-dev", "viewers")].update(
        roleRef={"apiGroup": RBAC, "kind": "ClusterRole", "name": "view"},
        subjects=[{"kind": "Group", "name": "payments-admins", "apiGroup": RBAC}])
    left = read_plan(lambda *i: only.get(i), "pay-dev", files, previous)
    assert left.only_removals and [d.object for d in left.differences] == ["RoleBinding/old"]


# --------------------------------------------------------------------------- 5. what an acknowledgement covers (decision 26)

def test_an_acknowledgement_is_of_what_the_object_grants(two, keys):
    """Inverted by the owner's decision 26: the exception carries the digest of the grants it acknowledged, so widening the
    Role's rules or adding a subject to the binding after it makes each row changed-since-acknowledged, and the state drift."""
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, cpu="4", team="payments")
    rules = [{"apiGroups": [""], "resources": ["pods"], "verbs": ["get"]}]
    binding = {"roleRef": {"apiGroup": RBAC, "kind": "Role", "name": "support"},
               "subjects": [{"kind": "User", "apiGroup": RBAC, "name": "vendor-1"}]}
    role_ack = {"annotations": {EXCEPTION_ANNOTATION: f"{grants_digest('Role', {'rules': rules}, 'pay-dev')} {NOTE}"}}
    binding_ack = {"annotations": {EXCEPTION_ANNOTATION: f"{grants_digest('RoleBinding', binding, 'pay-dev')} {NOTE}"}}
    put(kube, "Role", "support", "pay-dev", metadata=role_ack, rules=rules)
    put(kube, "RoleBinding", "vendor", "pay-dev", metadata=binding_ack, **binding)
    before = ok(client, keys, DRIFT)
    assert before["state"] == "in-sync"
    assert [d["acknowledgement"] for d in before["differences"]] == ["acknowledged", "acknowledged"]
    kube.objects[("Role", "pay-dev", "support")]["rules"] = [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["*"]}]
    kube.objects[("RoleBinding", "pay-dev", "vendor")]["subjects"] = [
        *binding["subjects"], {"kind": "User", "apiGroup": RBAC, "name": "mallory"}]
    after = ok(client, keys, DRIFT)
    assert after["state"] == "drift"
    assert [(d["object"], d["acknowledgement"]) for d in after["differences"]] == [
        ("Role/support", "changed-since-acknowledged"), ("RoleBinding/vendor", "changed-since-acknowledged")]
