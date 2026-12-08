"""Story #15: the live reads on two clusters with read-only credentials, every result with a valid clusterId.

Two stand-in clusters, as two FakeKube: CRC (environment dev) serves OpenShift's security.openshift.io and user.openshift.io,
like an OpenShift cluster; KIND_B (environment rnd) serves neither, like the kind cluster cmapi-test. Each is imported by its
own Secret and read through its own client. The reads: GET /clusters/{id} and /health (core), rbac-read, identity-read and
sync (docs/02, "Endpoint catalog")."""
from __future__ import annotations

import shutil
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from conftest import AUDIENCE, DB_URL, ISSUER, UNLIMITED, FakeGit, FakeKube, FakeValidator, Keys
from fastapi.testclient import TestClient

from cmapi.core.auth import Authenticator, Jwks
from cmapi.core.clients.kube import KubeError
from cmapi.core.context import build_context
from cmapi.core.ratelimit import RateLimiter
from cmapi.core.registry import ImportSource
from cmapi.main import create_app
from cmapi.settings import Settings

OCP = {"security.openshift.io/v1", "user.openshift.io/v1"}
VIEWER = dict(roles=["cmapi-viewer"], groups=["/cmapi/app-cmapi-rbac-viewer"])
BOT_RND = dict(roles=["cmapi-bot-rnd"], groups=[])                  # objects:read in rnd only
CLUSTERS = ("CRC", "KIND_B")


class TwoSecrets(ImportSource):
    """One import Secret for each stand-in cluster, each with its own token."""

    def list(self):
        return [{"name": f"cmapi-cluster-{cid.lower().replace('_', '-')}",
                 "labels": {"cmapi.net/secret-type": "cluster", "cmapi.net/cluster-id": cid}, "annotations": {},
                 "data": {"apiUrl": f"https://{cid.lower()}.example:6443", "token": f"reader-token-of-{cid.lower()}-0123456789"}}
                for cid in CLUSTERS]


def _config(test_config: Path, tmp_path: Path, kind_b: str = "") -> Path:
    d = tmp_path / "config"
    shutil.copytree(test_config, d)
    (d / "clusters.yaml").write_text("clusters:\n  CRC:\n    environment: dev\n    gitopsPath: clusters/CRC\n"
                                     "    simulatedCapacity: {cpu: 64, memory: 256Gi}\n"
                                     f"  KIND_B:\n    environment: rnd\n    gitopsPath: clusters/KIND_B\n{kind_b}")
    return d


@contextmanager
def two_clusters(config_dir: Path, keys: Keys, monkeypatch):
    """The app with two imported clusters: yields (client, ctx, git, {cluster ID: its FakeKube})."""
    git = FakeGit()
    kubes = {cid: FakeKube(cluster_id=cid) for cid in CLUSTERS}
    kubes["CRC"].served_groups = set(OCP)
    monkeypatch.setenv("CMAPI_DATABASE_URL", DB_URL)
    s = Settings(config_dir=config_dir, database_url=DB_URL, git_provider="gitea", git_url="https://git.test/api/v1",
                 git_token="t", cursor_key="k", link_key="l", metrics_port=0, imports_dir=None,
                 kube_token_file=Path("/nonexistent"), kube_ca_file=Path("/nonexistent"))
    import cmapi.core.context as context_mod
    monkeypatch.setattr(context_mod, "make_provider", lambda *a, **k: git)
    monkeypatch.setattr(context_mod, "CliValidator", lambda *a, **k: FakeValidator())
    ctx = build_context(s, start_registry=False, import_source=TwoSecrets())
    ctx.registry.client_factory = lambda cid, *a, **k: kubes[cid]
    ctx.registry.start_caches = True
    ctx.registry.refresh()
    for cid in CLUSTERS:
        assert ctx.registry.clusters[cid].status == "connected", ctx.registry.clusters[cid].findings
        ctx.registry.cache(cid).wait_ready(5)
        ctx.registry.clusters[cid].nodes.wait_ready(5)
    ctx.deliverer_factory = lambda cid: kubes[cid]
    ctx.auth = Authenticator(ISSUER, AUDIENCE, Jwks(ISSUER, "https://keycloak.test/certs", fetch=lambda url: [keys.jwk]))
    ctx.limiter = RateLimiter(limits=dict(UNLIMITED))
    try:
        with TestClient(create_app(s, ctx)) as client:
            yield client, ctx, git, kubes
    finally:
        ctx.registry.stop()


@pytest.fixture
def two(test_config, fresh_db, keys, monkeypatch, tmp_path):
    with two_clusters(_config(test_config, tmp_path), keys, monkeypatch) as w:
        yield w


def call(client, keys, path, who=VIEWER, user="vera"):
    return client.get(path, headers={"Authorization": f"Bearer {keys.token(user, **who)}"})


def ok(client, keys, path, who=VIEWER, user="vera") -> dict[str, Any]:
    r = call(client, keys, path, who, user)
    assert r.status_code == 200, (path, r.text)
    return r.json()


def put(kube: FakeKube, kind: str, name: str, namespace: str | None = None, **fields: Any) -> None:
    meta = {"name": name, **({"namespace": namespace} if namespace else {}), "creationTimestamp": "2026-12-01T10:00:00Z",
            **fields.pop("metadata", {})}
    kube.objects[(kind, namespace or "", name)] = {"kind": kind, "metadata": meta, **fields}


def seed(kube: FakeKube, tag: str) -> None:
    """The same shape of access on each cluster, with names that say which cluster they came from."""
    put(kube, "Role", f"reader-{tag}", "payments-dev",
        rules=[{"apiGroups": [""], "resources": ["pods"], "verbs": ["get", "list"]}])
    put(kube, "RoleBinding", f"pay-admins-{tag}", "payments-dev", roleRef={"apiGroup": "rbac.authorization.k8s.io",
                                                                           "kind": "ClusterRole", "name": "admin"},
        subjects=[{"kind": "Group", "name": "payments-admins", "apiGroup": "rbac.authorization.k8s.io"},
                  {"kind": "Group", "name": "payments-admins", "apiGroup": "rbac.authorization.k8s.io"},   # named twice
                  {"kind": "ServiceAccount", "name": "deployer"},                                       # no namespace
                  {"kind": "User", "name": "pdoe", "apiGroup": "rbac.authorization.k8s.io"}],
        metadata={"labels": {"cmapi.net/managed": "true"}})
    put(kube, "ClusterRole", "admin", aggregationRule={"clusterRoleSelectors": [{"matchLabels": {"a": "b"}}]},
        rules=[{"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]}])
    put(kube, "ClusterRole", f"scc-anyuid-user-{tag}",
        rules=[{"apiGroups": ["security.openshift.io"], "resources": ["securitycontextconstraints"], "verbs": ["use"],
                "resourceNames": ["anyuid"]}])
    put(kube, "ClusterRoleBinding", f"anyuid-{tag}",
        roleRef={"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": f"scc-anyuid-user-{tag}"},
        subjects=[{"kind": "Group", "name": "payments-admins", "apiGroup": "rbac.authorization.k8s.io"},
                  {"kind": "ServiceAccount", "name": "orphan"}],
        metadata={"annotations": {"kubectl.kubernetes.io/last-applied-configuration": "{...}"}})
    put(kube, "SecurityContextConstraints", "anyuid", priority=10, users=[], groups=["system:cluster-admins"],
        allowPrivilegedContainer=False, runAsUser={"type": "RunAsAny"}, seLinuxContext={"type": "MustRunAs"},
        volumes=["configMap", "secret"])
    put(kube, "SecurityContextConstraints", "privileged", priority=None, users=["pdoe"], groups=["payments-admins"],
        allowPrivilegedContainer=True, runAsUser={"type": "RunAsAny"}, volumes=["*"])
    put(kube, "User", "pdoe", fullName="Pat Doe", identities=["ldap:pdoe"])
    put(kube, "User", "PDoe", identities=[])
    put(kube, "Group", "payments-admins", users=["pdoe", "zed", "pdoe"])
    put(kube, "Group", "empty", users=None)


def ids(client, keys) -> set[str]:
    return {c["clusterId"] for c in ok(client, keys, "/api/v1/clusters")["items"]}


# --------------------------------------------------------------------------- core: one cluster and its health

def test_one_cluster_and_its_health_on_each_cluster(two, keys):
    client, ctx, git, kubes = two
    for cid in CLUSTERS:
        view = ok(client, keys, f"/api/v1/clusters/{cid}")
        listed = next(c for c in ok(client, keys, "/api/v1/clusters")["items"] if c["clusterId"] == cid)
        assert view == listed and view["status"] == "connected"
        health = ok(client, keys, f"/api/v1/clusters/{cid}/health")
        assert (health["clusterId"], health["status"], health["healthy"]) == (cid, "connected", True)
        assert [w["kind"] for w in health["watches"]] == ["Namespace", "ResourceQuota", "LimitRange"]
        assert all(w["state"] == "ok" and w["asOf"] for w in health["watches"])
        assert health["nodes"]["state"] == "ok" and health["nodes"]["total"] == 0
    r = call(client, keys, "/api/v1/clusters/NOPE/health")
    assert r.status_code == 404 and r.json()["code"] == "cluster-not-found"
    assert call(client, keys, "/api/v1/clusters/NOPE").json()["code"] == "cluster-not-found"


def test_health_of_a_cluster_that_dropped_says_so_without_a_call(two, keys):
    client, ctx, git, kubes = two
    kubes["KIND_B"].unreachable = True
    ctx.registry.refresh()
    kubes["KIND_B"].calls.clear()
    health = ok(client, keys, "/api/v1/clusters/KIND_B/health")
    assert (health["status"], health["healthy"], health["watches"]) == ("unreachable", False, [])
    assert health["findings"] and health["findings"][0]["fix"]
    assert kubes["KIND_B"].calls == [], "the health read makes no call to the cluster"


# --------------------------------------------------------------------------- rbac-read and identity-read on two clusters

RBAC_PATHS = ("namespaces/payments-dev/roles", "namespaces/payments-dev/rolebindings", "clusterroles", "clusterrolebindings",
              "sccs", "users", "groups", "users/pdoe/bindings", "groups/payments-admins/bindings")
# Every route of the live reads that checks the cluster's environment (D6): each has its own check.
LIVE_PATHS = (*RBAC_PATHS, "users/pdoe", "groups/payments-admins", "sync", "namespaces/pay-dev/drift")
# What a binding of a live read carries: the object's metadata, its role and subjects, and whether cmapi made it. Nothing
# more: the reads "show who has what and pass no judgement on objects cmapi did not create" (the owner's decision 29,
# 2026-12-05), so no finding and no field for cmapi.net/unmanaged-exception (#986).
BINDING_FIELDS = {"clusterId", "name", "namespace", "labels", "annotations", "createdAt", "roleRef", "subjects", "managedBy"}


def test_every_read_answers_on_both_clusters_with_a_valid_cluster_id(two, keys):
    client, ctx, git, kubes = two
    for cid, kube in kubes.items():
        seed(kube, cid.lower())
    known = ids(client, keys)
    for cid in CLUSTERS:
        for path in RBAC_PATHS:
            body = ok(client, keys, f"/api/v1/clusters/{cid}/{path}")
            assert body["clusterId"] == cid and cid in known
            assert all(item["clusterId"] == cid for item in body["items"]), (cid, path)
            assert all(cov["state"] in ("ok", "not-served") for cov in body["coverage"]), (cid, path, body["coverage"])
    # Each cluster's objects are its own: the names carry the cluster they were made on.
    for cid in CLUSTERS:
        roles = ok(client, keys, f"/api/v1/clusters/{cid}/namespaces/payments-dev/roles")["items"]
        assert [r["name"] for r in roles] == [f"reader-{cid.lower()}"]


def test_a_rolebinding_reads_as_the_authorizer_matches_it(two, keys):
    client, ctx, git, kubes = two
    seed(kubes["CRC"], "crc")
    [b] = ok(client, keys, "/api/v1/clusters/CRC/namespaces/payments-dev/rolebindings")["items"]
    assert b["subjects"] == [
        {"kind": "Group", "name": "payments-admins", "namespace": None, "apiGroup": "rbac.authorization.k8s.io"},
        {"kind": "ServiceAccount", "name": "deployer", "namespace": "payments-dev", "apiGroup": None},
        {"kind": "User", "name": "pdoe", "namespace": None, "apiGroup": "rbac.authorization.k8s.io"}]
    assert b["managedBy"] == "cmapi" and b["roleRef"]["name"] == "admin"
    assert set(b) == BINDING_FIELDS, "the User subject is listed, and no finding is made of it"
    crbs = {x["name"]: x for x in ok(client, keys, "/api/v1/clusters/CRC/clusterrolebindings")["items"]}
    sa = next(s for s in crbs["anyuid-crc"]["subjects"] if s["kind"] == "ServiceAccount")
    assert sa["namespace"] is None, "a ClusterRoleBinding gives a ServiceAccount subject no namespace"
    assert crbs["anyuid-crc"]["annotations"] == {}, "kubectl's copy of the object is not kept"
    roles = {x["name"]: x for x in ok(client, keys, "/api/v1/clusters/CRC/clusterroles")["items"]}
    assert roles["admin"]["aggregated"] is True and roles["admin"]["rules"][0]["verbs"] == ["*"]


def test_the_reads_pass_no_judgement_on_objects_cmapi_did_not_create(two, keys):
    """The owner's decision 29 (2026-12-05, under decision 28): a binding that cmapi did not create, here one that names a
    User directly, reads with its role, its subjects and who made it, and no finding. cmapi.net/unmanaged-exception is an
    annotation like any other: it shows in `annotations` and changes nothing else. The grant paths stay as they were."""
    client, _, _, kubes = two
    kube = kubes["CRC"]
    seed(kube, "crc")
    user = {"apiGroup": "rbac.authorization.k8s.io", "kind": "User", "name": "vic"}
    admin = {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "admin"}
    acknowledged = {"cmapi.net/unmanaged-exception": "agreed with the platform team"}
    put(kube, "RoleBinding", "vic-admin", "payments-dev", roleRef=admin, subjects=[user])
    put(kube, "RoleBinding", "vic-admin-acked", "payments-dev", roleRef=admin, subjects=[user],
        metadata={"annotations": acknowledged})
    put(kube, "ClusterRoleBinding", "vic-view", roleRef={**admin, "name": "view"}, subjects=[user])
    for path in RBAC_PATHS:
        for item in ok(client, keys, f"/api/v1/clusters/CRC/{path}")["items"]:
            assert not {"findings", "exception"} & set(item), (path, item)
    bindings = {b["name"]: b for b in ok(client, keys, "/api/v1/clusters/CRC/namespaces/payments-dev/rolebindings")["items"]}
    crbs = {b["name"]: b for b in ok(client, keys, "/api/v1/clusters/CRC/clusterrolebindings")["items"]}
    assert all(set(b) == BINDING_FIELDS for b in (*bindings.values(), *crbs.values()))
    plain, acked = bindings["vic-admin"], bindings["vic-admin-acked"]
    assert (plain["managedBy"], plain["subjects"]) == (None, [{**user, "namespace": None}])
    assert acked["annotations"] == acknowledged
    assert {**acked, "name": "vic-admin", "annotations": {}} == plain, "the annotation changes nothing but itself"
    grants = ok(client, keys, "/api/v1/clusters/CRC/users/vic/bindings")["items"]
    assert sorted((g["kind"], g["name"], g["path"], g["via"], g["managedBy"]) for g in grants
                  if g["kind"] != "SecurityContextConstraints") == [
        ("ClusterRoleBinding", "vic-view", "direct", None, None),
        ("RoleBinding", "vic-admin", "direct", None, None),
        ("RoleBinding", "vic-admin-acked", "direct", None, None)]
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    assert set(schemas["BindingView"]["properties"]) == BINDING_FIELDS, "the contract has no field for a judgement"


def test_an_openshift_kind_on_plain_kubernetes_is_not_served_never_empty(two, keys):
    client, ctx, git, kubes = two
    seed(kubes["KIND_B"], "b")
    for path, kind in (("sccs", "SecurityContextConstraints"), ("users", "User"), ("groups", "Group")):
        body = ok(client, keys, f"/api/v1/clusters/KIND_B/{path}")
        [cov] = [c for c in body["coverage"] if c["kind"] == kind]
        assert body["items"] == [] and cov["state"] == "not-served" and "not OpenShift" in cov["detail"]
    for path in ("users/pdoe", "groups/payments-admins"):
        r = call(client, keys, f"/api/v1/clusters/KIND_B/{path}")
        assert r.status_code == 503 and r.json()["code"] == "read-unavailable" and r.json()["state"] == "not-served"
    assert not any("User" in c or "Group" == c or "SecurityContextConstraints" in c for c in kubes["KIND_B"].calls), \
        "no list of a kind that discovery does not serve"


def test_a_kind_the_reader_may_not_list_is_forbidden_not_empty(two, keys):
    client, ctx, git, kubes = two
    seed(kubes["CRC"], "crc")
    kubes["CRC"].forbidden_kinds = {"User", "ClusterRoleBinding"}
    body = ok(client, keys, "/api/v1/clusters/CRC/users")
    [cov] = [c for c in body["coverage"] if c["kind"] == "User"]
    assert body["items"] == [] and cov["state"] == "forbidden" and "list and watch" in cov["detail"]
    r = call(client, keys, "/api/v1/clusters/CRC/users/pdoe")
    assert r.status_code == 503 and r.json()["state"] == "forbidden"
    grants = ok(client, keys, "/api/v1/clusters/CRC/users/pdoe/bindings")
    assert {c["kind"]: c["state"] for c in grants["coverage"]}["ClusterRoleBinding"] == "forbidden"
    assert not any(g["kind"] == "ClusterRoleBinding" for g in grants["items"])


def test_users_and_groups_are_byte_exact_and_deduplicated(two, keys):
    client, ctx, git, kubes = two
    seed(kubes["CRC"], "crc")
    user = ok(client, keys, "/api/v1/clusters/CRC/users/pdoe")
    assert user["user"] == {"clusterId": "CRC", "name": "pdoe", "namespace": None, "labels": {}, "annotations": {},
                            "createdAt": "2026-12-01T10:00:00Z", "fullName": "Pat Doe", "identities": ["ldap:pdoe"],
                            "groups": ["payments-admins"]}
    assert ok(client, keys, "/api/v1/clusters/CRC/users/PDoe")["user"]["groups"] == [], "case matters"
    r = call(client, keys, "/api/v1/clusters/CRC/users/nobody")
    assert r.status_code == 404 and r.json()["code"] == "object-not-found"
    groups = {g["name"]: g["users"] for g in ok(client, keys, "/api/v1/clusters/CRC/groups")["items"]}
    assert groups == {"empty": [], "payments-admins": ["pdoe", "zed"]}
    assert ok(client, keys, "/api/v1/clusters/CRC/groups/payments-admins")["group"]["users"] == ["pdoe", "zed"]


def test_a_users_grants_name_their_path(two, keys):
    client, ctx, git, kubes = two
    seed(kubes["CRC"], "crc")
    body = ok(client, keys, "/api/v1/clusters/CRC/users/pdoe/bindings")
    got = sorted(((g["kind"], g["name"], g["namespace"], g["path"], g["via"]) for g in body["items"]), key=repr)
    assert got == sorted([
        ("RoleBinding", "pay-admins-crc", "payments-dev", "direct", None),
        ("RoleBinding", "pay-admins-crc", "payments-dev", "group", "payments-admins"),
        ("ClusterRoleBinding", "anyuid-crc", None, "group", "payments-admins"),
        ("SecurityContextConstraints", "privileged", None, "scc-users", None),
        ("SecurityContextConstraints", "privileged", None, "scc-groups", "payments-admins"),
        ("SecurityContextConstraints", "anyuid", None, "scc-rbac", "ClusterRoleBinding//anyuid-crc"),
        # admin's wildcard rule grants use on every SCC, in the RoleBinding's namespace only
        ("SecurityContextConstraints", "anyuid", "payments-dev", "scc-rbac", "RoleBinding/payments-dev/pay-admins-crc"),
        ("SecurityContextConstraints", "privileged", "payments-dev", "scc-rbac", "RoleBinding/payments-dev/pay-admins-crc")],
        key=repr)
    assert body["subject"] == "pdoe" and body["page"]["total"] == 8
    group = ok(client, keys, "/api/v1/clusters/CRC/groups/payments-admins/bindings")
    assert sorted(((g["name"], g["path"], g["via"]) for g in group["items"]), key=repr) == sorted([
        ("pay-admins-crc", "direct", None), ("anyuid-crc", "direct", None), ("privileged", "scc-groups", None),
        ("anyuid", "scc-rbac", "ClusterRoleBinding//anyuid-crc"),
        ("anyuid", "scc-rbac", "RoleBinding/payments-dev/pay-admins-crc"),
        ("privileged", "scc-rbac", "RoleBinding/payments-dev/pay-admins-crc")], key=repr)


def test_pages_follow_the_list_contract_and_a_cursor_is_bound_to_its_cluster(two, keys):
    client, ctx, git, kubes = two
    for cid, kube in kubes.items():
        for n in range(30):
            put(kube, "ClusterRole", f"role-{n:02d}", rules=[])
    first = ok(client, keys, "/api/v1/clusters/CRC/clusterroles?limit=25")
    assert len(first["items"]) == 25 and first["page"]["total"] == 30 and first["letters"] == {"R": 30}
    second = ok(client, keys, f"/api/v1/clusters/CRC/clusterroles?limit=25&cursor={first['page']['nextCursor']}")
    assert [i["name"] for i in second["items"]] == [f"role-{n}" for n in range(25, 30)]
    r = call(client, keys, f"/api/v1/clusters/KIND_B/clusterroles?limit=25&cursor={first['page']['nextCursor']}")
    assert r.status_code == 400 and r.json()["code"] == "invalid-cursor"
    assert [i["name"] for i in ok(client, keys, "/api/v1/clusters/CRC/clusterroles?q=role-2")["items"]][:1] == ["role-20"]


# --------------------------------------------------------------------------- every list of one cluster names it (#1037)
# docs/02, "API contract": "every body carries clusterId". Each item of a list names its cluster, so a list of one cluster names
# it at the top as well: an empty page is an answer about that cluster too.

REQUESTER = dict(roles=["cmapi-requester"], groups=["/cmapi/app-cmapi-rbac-requester"])     # namespaces:write, adoption's
# The lists under /api/v1/clusters/{id}/ that named no cluster at the top before #1037, each with a caller that may read it.
ONE_CLUSTER_LISTS = {"namespaces": VIEWER, "namespaces/pay-dev/serviceaccounts": VIEWER,
                     "adoption/candidates": REQUESTER, "adoption/skipped": REQUESTER}


def _managed_folder(git: FakeGit, cid: str) -> None:
    """pay-dev's folder in Git for the cluster: the ServiceAccounts are listed only in a namespace that cmapi manages."""
    git.branches["main"][f"clusters/{cid}/namespaces/pay-dev/namespace.yaml"] = NS_YAML
    git._sha("main")


_SCHEMAS = "#/components/schemas/"
ONE_CLUSTER = "/api/v1/clusters/{cluster_id}/"


def _envelope_shapes(schema: dict, components: dict, seen: frozenset[str] = frozenset()) -> list[tuple[set, set]]:
    """Each shape that a body of this schema may take, as (its properties, its required properties): the schema's own, with
    every allOf part and its $ref (which apply together) and with one alternative of each anyOf and oneOf. Only the envelope is
    read, never a property's own schema. A $ref already on the path adds nothing, so a schema that composes itself ends."""
    shapes = [(set(schema.get("properties", {})), set(schema.get("required", [])))]
    parts = list(schema.get("allOf", []))
    ref = schema.get("$ref")
    if ref is not None and ref not in seen:
        assert ref.startswith(_SCHEMAS), ref
        parts.append(components[ref[len(_SCHEMAS):]])
        seen = seen | {ref}
    for group in [[part] for part in parts] + [schema[k] for k in ("anyOf", "oneOf") if k in schema]:
        branches = [shape for part in group for shape in _envelope_shapes(part, components, seen)]
        shapes = [(props | more, required | also) for props, required in shapes for more, also in branches]
    return shapes


def _one_cluster_lists(spec: dict) -> dict[str, bool]:
    """Each GET under /api/v1/clusters/{cluster_id}/ whose answer can be a list (`items`), and whether every such shape of it
    has a required `clusterId` at the top."""
    named: dict[str, bool] = {}
    for path, ops in spec["paths"].items():
        if not path.startswith(ONE_CLUSTER) or "get" not in ops:
            continue
        media = ops["get"]["responses"]["200"].get("content", {}).get("application/json")
        if media is None:
            continue
        lists = [(props, required) for props, required in _envelope_shapes(media["schema"], spec["components"]["schemas"])
                 if "items" in props]
        if lists:
            named[path] = all("clusterId" in props and "clusterId" in required for props, required in lists)
    return named


def test_every_list_of_one_cluster_has_a_required_cluster_id_in_the_document(two):
    """The rule in the document the app serves: each GET under /api/v1/clusters/{cluster_id}/ that answers a list (`items`)
    has a required `clusterId` at the top, so a list added later cannot leave it out."""
    client, ctx, git, kubes = two
    named = _one_cluster_lists(client.get("/openapi.json").json())
    covered = {"namespaces", "namespaces/{ns}/serviceaccounts", "adoption/candidates", "adoption/skipped", "clusterroles"}
    assert {ONE_CLUSTER + p for p in covered} <= set(named), sorted(named)
    assert [path for path, has in named.items() if not has] == []


@pytest.mark.parametrize(("answer", "named"), [
    ({"$ref": _SCHEMAS + "WidgetList"}, False),
    ({"anyOf": [{"$ref": _SCHEMAS + "WidgetList"}, {"type": "null"}]}, False),
    ({"allOf": [{"$ref": _SCHEMAS + "WidgetList"}]}, False),
    ({"allOf": [{"$ref": _SCHEMAS + "WidgetList"}, {"$ref": _SCHEMAS + "Named"}]}, True),
    ({"oneOf": [{"allOf": [{"$ref": _SCHEMAS + "WidgetList"}, {"$ref": _SCHEMAS + "Named"}]}, {"$ref": _SCHEMAS + "WidgetList"}]},
     False),
    ({"$ref": _SCHEMAS + "Loop"}, False),
], ids=["flat", "anyOf-null", "allOf-unnamed", "allOf-named", "oneOf-one-unnamed", "recursive"])
def test_the_document_rule_reads_a_list_composed_with_anyof_allof_or_oneof(answer, named):
    """Codex's review of #1042: the rule read only a list's own properties, so the same list wrapped in anyOf (FastAPI's form of
    `WidgetList | None`) or allOf passed with no clusterId. Shown on the committed document with one GET added in memory; a
    schema that composes itself ends."""
    import json

    spec = json.loads((Path(__file__).resolve().parents[2] / "contract" / "openapi.json").read_text())
    spec["components"]["schemas"].update({
        "WidgetList": {"type": "object", "properties": {"items": {"type": "array"}}, "required": ["items"]},
        "Named": {"type": "object", "properties": {"clusterId": {"type": "string"}}, "required": ["clusterId"]},
        "Loop": {"anyOf": [{"$ref": _SCHEMAS + "Loop"}, {"$ref": _SCHEMAS + "WidgetList"}]},
    })
    spec["paths"][ONE_CLUSTER + "widgets"] = {"get": {"responses": {"200": {
        "description": "Widgets", "content": {"application/json": {"schema": answer}}}}}}
    assert _one_cluster_lists(spec)[ONE_CLUSTER + "widgets"] is named


@pytest.mark.parametrize("path", list(ONE_CLUSTER_LISTS))
def test_an_empty_list_of_one_cluster_still_names_it(two, keys, path):
    client, ctx, git, kubes = two
    known = ids(client, keys)
    for cid in CLUSTERS:
        _managed_folder(git, cid)
        body = ok(client, keys, f"/api/v1/clusters/{cid}/{path}", ONE_CLUSTER_LISTS[path], "rita")
        assert (body.get("clusterId"), body["items"]) == (cid, []) and cid in known, (cid, path, body)


def test_a_list_of_one_cluster_names_the_cluster_its_items_are_on(two, keys):
    client, ctx, git, kubes = two
    for cid, kube in kubes.items():
        _managed_folder(git, cid)
        kube.live_watch = True                  # the namespace list reads the watch cache: each apply is its watch event
        kube.apply({"kind": "Namespace", "metadata": {"name": "pay-dev", "labels": {"cmapi.net/managed": "true",
                                                                                     "cmapi.net/adopt": "true"}}})
        kube.apply({"kind": "Namespace", "metadata": {"name": "abc-rnd", "labels": {"cmapi.net/adopt": "true"}}})
        put(kube, "ServiceAccount", "builder", "pay-dev")
        deadline = time.monotonic() + 5
        while ctx.registry.cache(cid).get("Namespace", None, "pay-dev") is None:
            assert time.monotonic() < deadline, f"{cid}: the watch never delivered pay-dev"
            time.sleep(0.05)
    for cid in CLUSTERS:
        for path, who in ONE_CLUSTER_LISTS.items():
            body = ok(client, keys, f"/api/v1/clusters/{cid}/{path}", who, "rita")
            assert body.get("clusterId") == cid and body["items"], (cid, path, body)
            assert all(item.get("clusterId", cid) == cid for item in body["items"]), (cid, path)


def test_a_role_limited_to_another_environment_reads_only_its_own_cluster(two, keys):
    client, ctx, git, kubes = two
    r = call(client, keys, "/api/v1/clusters/CRC/clusterroles", BOT_RND, "bot")
    assert r.status_code == 403 and r.json()["code"] == "environment-forbidden"
    assert call(client, keys, "/api/v1/clusters/KIND_B/clusterroles", BOT_RND, "bot").status_code == 200
    r = call(client, keys, "/api/v1/clusters/CRC/users/pdoe", dict(roles=[], groups=[]), "nobody")
    assert r.status_code == 403 and r.json()["code"] == "forbidden"


def test_a_cluster_with_no_environment_is_read_only_by_an_unrestricted_role(test_config, fresh_db, keys, monkeypatch, tmp_path):
    d = _config(test_config, tmp_path)
    (d / "clusters.yaml").write_text("clusters:\n  CRC:\n    environment: dev\n    gitopsPath: clusters/CRC\n"
                                     "    simulatedCapacity: {cpu: 64, memory: 256Gi}\n")
    with two_clusters(d, keys, monkeypatch) as (client, ctx, git, kubes):
        assert ctx.registry.clusters["KIND_B"].policy is None
        assert call(client, keys, "/api/v1/clusters/KIND_B/clusterroles").status_code == 200
        for path in LIVE_PATHS:
            r = call(client, keys, f"/api/v1/clusters/KIND_B/{path}", BOT_RND, "bot")
            assert r.status_code == 403 and r.json()["code"] == "environment-forbidden", path
            assert "no clusters.yaml entry" in r.json()["detail"], path


def test_a_cluster_that_is_not_connected_is_503_not_empty(two, keys):
    client, ctx, git, kubes = two
    kubes["KIND_B"].unreachable = True
    ctx.registry.refresh()
    for path in ("clusterroles", "users", "namespaces/payments-dev/drift"):
        r = call(client, keys, f"/api/v1/clusters/KIND_B/{path}")
        assert r.status_code == 503 and r.json()["code"] == "cluster-unreachable", (path, r.text)


def test_a_new_client_gives_the_reads_a_new_cache(two, keys):
    """A relist that rotates the token builds a new client; the access cache made with the old one is dropped with it."""
    client, ctx, git, kubes = two
    seed(kubes["CRC"], "crc")
    ok(client, keys, "/api/v1/clusters/CRC/clusterroles")
    first = ctx.registry.clusters["CRC"].access
    assert first is not None and first.client is kubes["CRC"]
    replacement = FakeKube(cluster_id="CRC")
    replacement.served_groups = set(OCP)
    put(replacement, "ClusterRole", "only-on-the-new-client", rules=[])
    ctx.registry.client_factory = lambda cid, *a, **k: replacement if cid == "CRC" else kubes[cid]
    ctx.registry._fingerprints["CRC"] = "rotated"
    ctx.registry.refresh()
    names = [i["name"] for i in ok(client, keys, "/api/v1/clusters/CRC/clusterroles")["items"]]
    assert names == ["only-on-the-new-client"] and ctx.registry.clusters["CRC"].access is not first


# --------------------------------------------------------------------------- sync

def test_sync_in_apply_mode_is_not_applicable(two, keys):
    client, ctx, git, kubes = two
    body = ok(client, keys, "/api/v1/clusters/CRC/sync")
    assert (body["clusterId"], body["mode"], body["state"], body["applications"]) == ("CRC", "apply", "not-applicable", [])


def _argocd(kube: FakeKube, apps: dict[str, dict[str, Any]], forbidden: bool = False) -> None:
    def get(path, params=None):
        if forbidden:
            raise KubeError(403, path, "forbidden")
        return apps.get(path.rsplit("/", 1)[-1])
    kube.get = get


def test_sync_reads_the_root_application_live(test_config, fresh_db, keys, monkeypatch, tmp_path):
    d = _config(test_config, tmp_path, kind_b="    delivery: argocd\n")
    with two_clusters(d, keys, monkeypatch) as (client, ctx, git, kubes):
        app = {"status": {"sync": {"status": "OutOfSync", "revision": "abc123"}, "health": {"status": "Healthy"},
                          "operationState": {"phase": "Succeeded", "message": "successfully synced"},
                          "reconciledAt": "2026-12-02T10:00:00Z",
                          "conditions": [{"type": "SyncError", "message": "x" * 400}],
                          "resources": [{"kind": "Namespace", "name": "a-dev", "status": "Synced"},
                                        {"kind": "Namespace", "name": "b-dev", "status": "OutOfSync", "requiresPruning": True}]}}
        _argocd(kubes["KIND_B"], {"cluster-configs-kind-b": app})
        body = ok(client, keys, "/api/v1/clusters/KIND_B/sync")
        [a] = body["applications"]
        assert (body["mode"], body["state"], a["name"], a["namespace"]) == ("argocd", "read", "cluster-configs-kind-b",
                                                                           "openshift-gitops")
        assert (a["state"], a["sync"], a["health"], a["revision"], a["resources"]) == ("found", "OutOfSync", "Healthy",
                                                                                       "abc123", 2)
        assert a["outOfSync"] == [{"kind": "Namespace", "namespace": None, "name": "b-dev", "status": "OutOfSync",
                                   "requiresPruning": True}]
        assert len(a["conditions"][0]["message"]) == 300
        _argocd(kubes["KIND_B"], {})
        assert ok(client, keys, "/api/v1/clusters/KIND_B/sync")["applications"][0]["state"] == "not-found"
        _argocd(kubes["KIND_B"], {}, forbidden=True)
        assert ok(client, keys, "/api/v1/clusters/KIND_B/sync")["applications"][0]["state"] == "forbidden"


# --------------------------------------------------------------------------- drift

NS_YAML = """apiVersion: v1
kind: Namespace
metadata:
  name: pay-dev
  labels: {cmapi.net/managed: "true", cmapi.net/team: payments}
"""
QUOTA_YAML = """apiVersion: v1
kind: ResourceQuota
metadata: {name: pay-dev-quota, namespace: pay-dev}
spec: {hard: {requests.cpu: "4"}}
"""


def _drift_world(git: FakeGit, kube: FakeKube, cpu: str, team: str) -> None:
    git.branches["main"]["clusters/CRC/namespaces/pay-dev/namespace.yaml"] = NS_YAML
    git.branches["main"]["clusters/CRC/namespaces/pay-dev/resourcequota-pay-dev-quota.yaml"] = QUOTA_YAML
    git._sha("main")
    put(kube, "Namespace", "pay-dev", metadata={"labels": {"cmapi.net/managed": "true", "cmapi.net/team": team}})
    put(kube, "ResourceQuota", "pay-dev-quota", "pay-dev", spec={"hard": {"requests.cpu": cpu}})


def test_drift_compares_git_with_the_live_cluster(two, keys):
    client, ctx, git, kubes = two
    _drift_world(git, kubes["CRC"], cpu="4", team="payments")
    body = ok(client, keys, "/api/v1/clusters/CRC/namespaces/pay-dev/drift")
    assert (body["clusterId"], body["namespace"], body["state"], body["differences"], body["driftedKeys"]) == \
        ("CRC", "pay-dev", "in-sync", [], [])
    assert body["gitCommit"] == git.heads["main"]
    _drift_world(git, kubes["CRC"], cpu="8", team="other")
    body = ok(client, keys, "/api/v1/clusters/CRC/namespaces/pay-dev/drift")
    assert body["state"] == "drift"
    assert {"object": "ResourceQuota/pay-dev-quota", "field": "spec.hard.requests.cpu", "git": "4", "live": "8",
            "removal": False} in body["differences"]
    assert {"kind": "label", "key": "cmapi.net/team", "git": "payments", "live": "other"} in body["driftedKeys"]


def test_drift_of_a_namespace_git_dropped_and_of_one_nobody_has(two, keys):
    client, ctx, git, kubes = two
    put(kubes["CRC"], "Namespace", "gone-dev", metadata={"labels": {"cmapi.net/managed": "true"}})
    body = ok(client, keys, "/api/v1/clusters/CRC/namespaces/gone-dev/drift")
    assert body["state"] == "drift" and body["differences"] == [
        {"object": "Namespace/gone-dev", "field": "", "git": None, "live": "present", "removal": True}]
    r = call(client, keys, "/api/v1/clusters/CRC/namespaces/nobody-dev/drift")
    assert r.status_code == 404 and r.json()["code"] == "object-not-found"
    kubes["CRC"].add_unmanaged_namespace("theirs")
    assert call(client, keys, "/api/v1/clusters/CRC/namespaces/theirs/drift").status_code == 404


# --------------------------------------------------------------------------- the reader's grants

@pytest.mark.parametrize("path", ["deploy/manifests/environments/crc/reader/00-cmapi-reader.yaml", "deploy/kind-import/reader.yaml"])
def test_the_reader_may_list_and_watch_each_kind_of_the_access_cache_and_get_none(path):
    """The access cache lists and watches (core/clients/access.py) and gets no object, so the reader gets list and watch on each
    of its kinds and no get (least privilege), on CRC and on kind alike."""
    import yaml

    from cmapi.core.clients.access import KINDS
    from cmapi.core.clients.kube import LISTED_RESOURCES, RESOURCES

    root = Path(__file__).resolve().parents[3]
    roles = [d for d in yaml.safe_load_all((root / path).read_text()) if d and d["kind"] in ("Role", "ClusterRole")]
    # Permissions add up ("Permissions are purely additive", Kubernetes, "Using RBAC Authorization"), so a look at the rules
    # of the access cache's kinds alone would pass a manifest with one more rule: no rule of any Role names a wildcard or a
    # Secret, and the ClusterRole holds exactly the resources below, each read-only.
    for manifest in roles:
        for rule in manifest["rules"]:
            assert not any("*" in value for field in ("apiGroups", "resources", "verbs") for value in rule.get(field, ())), \
                (path, rule)
            assert "secrets" not in rule.get("resources", ()), (path, rule)
    role, = [r for r in roles if r["kind"] == "ClusterRole"]
    assert all("nonResourceURLs" not in rule for rule in role["rules"]), path
    granted = {(g, r, v) for rule in role["rules"] for g in rule["apiGroups"] for r in rule["resources"] for v in rule["verbs"]}
    read = {
        "": {"namespaces", "resourcequotas", "limitranges", "pods", "persistentvolumeclaims", "serviceaccounts", "nodes"},
        "wgpolicyk8s.io": {"policyreports", "clusterpolicyreports"},
        "policies.kyverno.io": {"validatingpolicies"},
        "rbac.authorization.k8s.io": {"roles", "rolebindings", "clusterroles", "clusterrolebindings"},
        "user.openshift.io": {"users", "groups"},
        "security.openshift.io": {"securitycontextconstraints"},
    }
    assert {(g, r) for g, r, _ in granted} == {(g, r) for g, resources in read.items() for r in resources}, \
        f"{path}: the reader's ClusterRole reads another resource than these; a new one is added here with its reason"
    assert all(v in {"get", "list", "watch"} for _, _, v in granted), path
    for kind in KINDS:
        url = (RESOURCES.get(kind) or LISTED_RESOURCES[kind])[0]
        group, plural = url.split("/")[2], url.rsplit("/", 1)[1]
        # Story #23's grants also get a Role or ClusterRole by name (access_plan._role; test_serviceaccounts_23).
        extra = {"get"} if kind in ("Role", "ClusterRole") else set()
        assert {v for g, r, v in granted if (g, r) == (group, plural)} == {"list", "watch"} | extra, (kind, path)


# --------------------------------------------------------------------------- the review of PR #907

def test_every_live_route_checks_its_permission_and_the_environment(two, keys):
    """Each route has its own check: one that lost it would still pass a test of another route."""
    client, _, _, _ = two
    base = "/api/v1/clusters/CRC"
    nobody = dict(roles=[], groups=[])
    for suffix in ("", "/health"):
        assert call(client, keys, base + suffix, nobody).status_code == 403
        assert call(client, keys, base + suffix, BOT_RND).status_code == 200, "clusters:read is not limited by environment"
    for path in LIVE_PATHS:
        response = call(client, keys, f"{base}/{path}", BOT_RND)
        assert response.status_code == 403, (path, response.text)
        assert response.json()["code"] == "environment-forbidden", path
        assert call(client, keys, f"{base}/{path}", nobody).status_code == 403, path


def test_a_service_account_is_matched_as_the_authorizer_matches_it(two, keys):
    """kubernetes v1.31.0 rule.go, appliesToUser: a ServiceAccount subject matches the user
    system:serviceaccount:<namespace>:<name>; serviceaccount/util.go, MakeGroupNames: its two groups."""
    client, _, _, kubes = two
    kube = kubes["CRC"]
    seed(kube, "crc")
    put(kube, "SecurityContextConstraints", "ns-only", groups=["system:serviceaccounts:payments-dev"])
    put(kube, "ClusterRoleBinding", "all-accounts", subjects=[{"kind": "Group", "name": "system:serviceaccounts"}],
        roleRef={"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "view"})
    # A binding that names the ServiceAccount twice, as itself and as a User, is one direct grant.
    put(kube, "RoleBinding", "twice", "payments-dev", roleRef={"apiGroup": "rbac.authorization.k8s.io", "kind": "Role",
                                                               "name": "reader-crc"},
        subjects=[{"kind": "ServiceAccount", "name": "deployer", "namespace": "payments-dev"},
                  {"kind": "User", "name": "system:serviceaccount:payments-dev:deployer"}])
    result = ok(client, keys, "/api/v1/clusters/CRC/users/system:serviceaccount:payments-dev:deployer/bindings")
    paths = sorted((r["name"], r["namespace"], r["path"], r["via"]) for r in result["items"] if r["path"] != "scc-rbac")
    assert paths == [("all-accounts", None, "group", "system:serviceaccounts"),
                     ("ns-only", None, "scc-groups", "system:serviceaccounts:payments-dev"),
                     ("pay-admins-crc", "payments-dev", "direct", None),
                     ("twice", "payments-dev", "direct", None)]
    # admin's wildcard rule, bound in payments-dev, grants use on every SCC there.
    assert {(r["name"], r["namespace"]) for r in result["items"] if r["path"] == "scc-rbac"} == {
        ("anyuid", "payments-dev"), ("privileged", "payments-dev"), ("ns-only", "payments-dev")}
    # The ServiceAccount subject of a ClusterRoleBinding that names no namespace matches nobody; another namespace's
    # ServiceAccount of the same name has only the group of every ServiceAccount.
    other = ok(client, keys, "/api/v1/clusters/CRC/users/system:serviceaccount:other:deployer/bindings")["items"]
    assert [(r["name"], r["path"]) for r in other] == [("all-accounts", "group")]
    assert ok(client, keys, "/api/v1/clusters/CRC/users/system:serviceaccount:orphan/bindings")["items"] == []


def test_an_scc_rule_must_match_in_every_part():
    from cmapi.core.live_read import scc_uses

    base = {"apiGroups": ["security.openshift.io"], "resources": ["securitycontextconstraints"],
            "verbs": ["use"], "resourceNames": []}
    for key, other in (("apiGroups", "unrelated"), ("resources", "pods"), ("verbs", "get"), ("resourceNames", "*")):
        assert scc_uses([{**base, key: [other]}], ["anyuid"]) == [], key     # "*" is no wildcard in resourceNames
    assert scc_uses([base], ["anyuid"]) == ["anyuid"]


def test_the_users_of_a_page_get_their_groups_from_one_pass_over_the_groups(two, keys, monkeypatch):
    from cmapi.plugins import identity_read

    client, _, _, kubes = two
    seed(kubes["CRC"], "crc")
    monkeypatch.setattr(identity_read, "groups_of", lambda *args: pytest.fail("every group is read again for each user"))
    users = ok(client, keys, "/api/v1/clusters/CRC/users")["items"]
    assert {u["name"]: u["groups"] for u in users} == {"pdoe": ["payments-admins"], "PDoe": []}
    kubes["CRC"].forbidden_kinds.add("Group")
    two[1].registry.clusters["CRC"].access.sync()
    users = ok(client, keys, "/api/v1/clusters/CRC/users")["items"]
    assert {u["name"]: u["groups"] for u in users} == {"pdoe": None, "PDoe": None}, "groups that cannot be read are null"


# ---- the access cache and its watches

def _loop_until(watch, kind: str, waits: int) -> list[float]:
    """Run the kind's watch loop in this thread until it has waited `waits` times; the seconds of each wait."""
    waited: list[float] = []

    def wait(seconds):
        waited.append(seconds)
        if len(waited) == waits:
            watch.stop()
        return watch._stop.is_set()

    watch._stop.wait = wait
    watch._loop(kind)
    return waited


def _refused_watch(kind, resource_version, timeout_seconds=300):
    raise KubeError(403, f"watch {kind}", "watch refused")


def test_a_refusal_stays_through_a_retry_that_fails_another_way():
    """Listed, then refused, then the retry times out: the objects listed before the refusal are not served again."""
    from cmapi.core.clients.access import AccessCache
    from cmapi.core.clients.kube import ClusterUnreachable

    kube = FakeKube()
    kube.served_groups = set(OCP)
    put(kube, "User", "known")
    cache = AccessCache(kube)
    cache.sync()
    assert [u["name"] for u in cache.read("User").items] == ["known"]
    watch, listing, lists = cache.watches["user.openshift.io/v1"], kube.list, []

    def first_list_only(kind, *args, **kwargs):
        lists.append(kind)
        if len(lists) > 1:
            raise ClusterUnreachable("the retry timed out")
        return listing(kind, *args, **kwargs)

    kube.list, kube.watch = first_list_only, _refused_watch
    _loop_until(watch, "User", 2)                 # list, refused watch, wait, a list that times out, wait
    read = cache.read("User")
    assert (read.state, read.items) == ("forbidden", ()), "a timeout does not give the grant back"
    kube.list = listing
    watch._list("User")
    assert [u["name"] for u in cache.read("User").items] == ["known"], "a list that succeeds does"


def test_a_reader_that_may_list_and_not_watch_backs_off():
    """rolebindings before story #15: `list` alone (#748). Each list succeeds and each watch is refused."""
    from cmapi.core.clients.kube import ClusterUnreachable, WatchCache

    kube = FakeKube()
    kube.watch = _refused_watch
    watch = WatchCache(kube, ("RoleBinding",))
    assert _loop_until(watch, "RoleBinding", 4) == [1.0, 2.0, 4.0, 8.0]
    assert kube.calls.count("RoleBinding") == 4, "one list for each wait, not one a second"

    # A watch that a connection cut is no refusal: the list that follows starts the backoff again, as before.
    def cut(kind, resource_version, timeout_seconds=300):
        raise ClusterUnreachable("the connection was reset")

    kube.watch = cut
    assert _loop_until(WatchCache(kube, ("RoleBinding",)), "RoleBinding", 3) == [1.0, 1.0, 1.0]


def test_discovery_that_ends_after_stop_makes_no_watch():
    from cmapi.core.clients.access import AccessCache

    cache = AccessCache(FakeKube())
    cache.stop()
    cache._arrange(start=False)                   # what the discovery loop does when its pass ends
    assert cache.watches == {}, "a watch made now would never be stopped"


def test_rbac_is_listed_while_discovery_has_not_answered():
    import threading

    from cmapi.core.clients.access import AccessCache

    kube, answer = FakeKube(), threading.Event()
    put(kube, "ClusterRole", "admin", rules=[])
    kube.served = lambda group_version: answer.wait(30) and False
    cache = AccessCache(kube)
    cache.start()
    try:
        cache.wait_answered(("ClusterRole",), 3)
        assert cache.read("ClusterRole").state == "ok"
        assert cache.read("User").state == "loading"
    finally:
        answer.set()
        cache.stop()


def test_the_first_wait_is_one_wait_for_the_cache(monkeypatch):
    from cmapi.core.clients import access

    cache = access.AccessCache(FakeKube())
    cache._thread = object()                      # a started cache, without its thread:
    cache._started_at = 10.0                      # started 9 seconds ago, and User has no answer yet
    monkeypatch.setattr(access.time, "monotonic", lambda: 19.0)
    monkeypatch.setattr(cache, "_answered", lambda kind: pytest.fail("a later read waited again"))
    cache.wait_answered(("User",), 8)


def test_a_cluster_that_refuses_discovery_answers_kind_by_kind(monkeypatch):
    from cmapi.core.clients.access import AccessCache

    kube = FakeKube()
    put(kube, "Group", "known", users=[])
    kube.forbidden_kinds.add("User")

    def refused(group_version):
        raise KubeError(403, f"/apis/{group_version}", "discovery forbidden")

    monkeypatch.setattr(kube, "served", refused)
    cache = AccessCache(kube)
    cache.sync()
    assert cache.read("User").state == "forbidden"
    assert [g["name"] for g in cache.read("Group").items] == ["known"]


# ---- sync and drift

@contextmanager
def _argocd_by_namespace(test_config, keys, monkeypatch, tmp_path):
    """KIND_B delivered by Argo CD with one Application for each namespace, and one managed namespace, pay-dev."""
    from dataclasses import replace

    d = _config(test_config, tmp_path, kind_b="    delivery: argocd\n")
    with two_clusters(d, keys, monkeypatch) as (client, ctx, git, kubes):
        ctx.delivery = replace(ctx.delivery, argocd_root_application="app-{namespace}")
        put(kubes["KIND_B"], "Namespace", "pay-dev", metadata={"labels": {"cmapi.net/managed": "true"}})
        ctx.registry.cache("KIND_B")._list("Namespace")
        yield client, ctx, kubes["KIND_B"]


def test_sync_reads_the_application_of_each_managed_namespace(test_config, fresh_db, keys, monkeypatch, tmp_path):
    with _argocd_by_namespace(test_config, keys, monkeypatch, tmp_path) as (client, ctx, kube):
        put(kube, "Application", "app-pay-dev", ctx.delivery.argocd_namespace, status={"sync": {"status": "Synced"}})
        [app] = ok(client, keys, "/api/v1/clusters/KIND_B/sync")["applications"]
        assert (app["name"], app["state"], app["sync"]) == ("app-pay-dev", "found", "Synced")
        # A watch cache that has not listed holds no namespace: no answer, never "no Application".
        ctx.registry.cache("KIND_B").state["Namespace"].last_good = None
        r = call(client, keys, "/api/v1/clusters/KIND_B/sync")
        assert r.status_code == 503, r.text
        assert (r.json()["code"], r.json()["retryAfter"]) == ("cluster-unreachable", 5)


def test_sync_holds_one_page_of_applications_at_most(test_config, fresh_db, keys, monkeypatch, tmp_path):
    """The Argo CD namespace holds every Application of the instance: 501 here, two pages, one of them the cluster's."""
    import gc
    import weakref

    class Listed(dict):
        """An Application as the client hands it over: a dict that a weak reference can follow."""

    with _argocd_by_namespace(test_config, keys, monkeypatch, tmp_path) as (client, ctx, kube):
        argocd = ctx.delivery.argocd_namespace
        put(kube, "Application", "app-pay-dev", argocd, status={"sync": {"status": "Synced"}})
        for n in range(500):
            put(kube, "Application", f"other-{n:03}", argocd, status={"resources": [{"kind": "Namespace", "name": "x"}]})
        listing, handed, held = kube.list, [], []

        def pages(kind, *args, **kwargs):
            if kind != "Application":
                return listing(kind, *args, **kwargs)
            gc.collect()
            held.append(sum(1 for ref in handed if ref() is not None))      # of the pages before this one
            out = listing(kind, *args, **kwargs)
            out["items"] = [Listed(o) for o in out["items"]]
            handed.extend(weakref.ref(o) for o in out["items"])
            return out

        monkeypatch.setattr(kube, "list", pages)
        [app] = ok(client, keys, "/api/v1/clusters/KIND_B/sync")["applications"]
        assert (app["name"], app["state"], app["sync"]) == ("app-pay-dev", "found", "Synced")
        assert len(handed) == 501 and held[0] == 0
        assert held[1] <= 1, f"{held[1]} Applications of the first page were still held when the second was asked for"


BINDING_YAML = """apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {{name: {name}, namespace: pay-dev}}
roleRef: {{apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: view}}
subjects: [{{kind: Group, name: payments-admins, apiGroup: rbac.authorization.k8s.io}}]
"""


def _calls(monkeypatch, kube: FakeKube) -> list[tuple[str, str]]:
    """Each list and each get of one object that the cluster is asked for from now on, as (kind, name or "list")."""
    made: list[tuple[str, str]] = []
    listing, getting = kube.list, kube.get_object

    def list_(kind, *args, **kwargs):
        made.append((kind, "list"))
        return listing(kind, *args, **kwargs)

    def get_object(kind, namespace, name):
        made.append((kind, name))
        return getting(kind, namespace, name)

    monkeypatch.setattr(kube, "list", list_)
    monkeypatch.setattr(kube, "get_object", get_object)
    return made


def test_one_drift_read_makes_each_call_once(two, keys, monkeypatch):
    client, _, git, kubes = two
    _drift_world(git, kubes["CRC"], "4", "payments")
    role = {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "view"}
    for name in ("view-a", "view-b", "view-c"):
        git.branches["main"][f"clusters/CRC/namespaces/pay-dev/rolebinding-{name}.yaml"] = BINDING_YAML.format(name=name)
        put(kubes["CRC"], "RoleBinding", name, "pay-dev", roleRef=role,
            subjects=[{"kind": "Group", "name": "payments-admins", "apiGroup": "rbac.authorization.k8s.io"}])
    git._sha("main")
    made = _calls(monkeypatch, kubes["CRC"])
    body = ok(client, keys, "/api/v1/clusters/CRC/namespaces/pay-dev/drift")
    assert (body["state"], body["differences"]) == ("in-sync", [])
    assert "3 RoleBindings" in body["compared"]
    assert sorted(made) == [("Namespace", "pay-dev"), ("ResourceQuota", "pay-dev-quota"), ("RoleBinding", "list")]


def test_drift_reads_only_the_namespace_and_the_objects_in_it(two, keys, monkeypatch):
    """A folder is whatever Git holds: a document that names another Namespace, a cluster-scoped kind or a name that is no
    path segment is a difference, never a read of that object."""
    client, _, git, kubes = two
    kube = kubes["CRC"]
    _drift_world(git, kube, "4", "payments")
    put(kube, "Namespace", "other", metadata={"labels": {"cmapi.net/team": "theirs"}})
    put(kube, "Node", "node-1", metadata={"labels": {"zone": "a"}})
    folder = "clusters/CRC/namespaces/pay-dev"
    git.branches["main"][f"{folder}/namespace.yaml"] = NS_YAML.replace("name: pay-dev", "name: other")
    git.branches["main"][f"{folder}/node.yaml"] = "apiVersion: v1\nkind: Node\nmetadata: {name: node-1, labels: {zone: b}}\n"
    git.branches["main"][f"{folder}/quota-up.yaml"] = QUOTA_YAML.replace("name: pay-dev-quota", "name: ../other")
    git._sha("main")
    made = _calls(monkeypatch, kube)
    body = ok(client, keys, "/api/v1/clusters/CRC/namespaces/pay-dev/drift")
    assert sorted(made) == [("Namespace", "pay-dev"), ("ResourceQuota", "pay-dev-quota")]
    assert body["state"] == "drift" and body["driftedKeys"] == [], "another Namespace's document is not compared with this one"
    unread = {d["object"]: d["live"] for d in body["differences"] if d["git"] == "readable"}
    assert set(unread) == {"Namespace/other", "Node/node-1", "ResourceQuota/../other"}
    assert "is not pay-dev" in unread["Namespace/other"] and "not a namespaced kind" in unread["Node/node-1"]
    assert "theirs" not in str(body) and "label zone" not in str(body), "no value of an object outside the namespace"


def test_drift_of_a_namespace_that_cannot_be_read_and_has_no_folder_is_not_a_404(two, keys, monkeypatch):
    client, _, _, kubes = two

    def refused(kind, namespace, name):
        raise KubeError(500, f"get {kind}", "etcdserver: request timed out")

    monkeypatch.setattr(kubes["CRC"], "get_object", refused)
    r = call(client, keys, "/api/v1/clusters/CRC/namespaces/pay-dev/drift")
    assert (r.status_code, r.json()["code"]) == (503, "cluster-unreachable"), r.text
    assert "Cannot read Namespace pay-dev" in r.json()["detail"]
