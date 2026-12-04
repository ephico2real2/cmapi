"""C7, C6, C8, C10: the chart as rendered, the entry points, and what the docs name."""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
import tomllib
import importlib

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]
CHART, CRC = ROOT / "deploy/helm/cmapi", ROOT / "deploy/environments/crc.yaml"
PEM = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"
pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm")


def render(tmp_path):
    (tmp_path / "ca.crt").write_text(PEM)
    r = subprocess.run(["helm", "template", "cmapi", str(CHART), "-n", "cmapi", "-f", str(CRC), "--set", "cmapi.digest=sha256:" + "a" * 64, "--set", "cmapi_portal.digest=sha256:" + "b" * 64,
                        "--set-file", f"trustedCA.certificates={tmp_path / 'ca.crt'}"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return [d for d in yaml.safe_load_all(r.stdout) if d]


@pytest.fixture
def docs(tmp_path):
    return render(tmp_path)


def render_apply(tmp_path, *values):
    """The apply deviation, with more values files (YAML text) after CRC's; the CompletedProcess."""
    (tmp_path / "ca.crt").write_text(PEM)
    extra = []
    for i, text in enumerate(values):
        (tmp_path / f"extra-{i}.yaml").write_text(text)
        extra += ["-f", str(tmp_path / f"extra-{i}.yaml")]
    return subprocess.run(["helm", "template", "cmapi", str(CHART), "-n", "cmapi", "-f", str(CRC), *extra, "--set", "cmapi.digest=sha256:" + "a" * 64, "--set", "cmapi_portal.digest=sha256:" + "b" * 64,
                           "--set-file", f"trustedCA.certificates={tmp_path / 'ca.crt'}", "--set", "delivery.mode=apply",
                           "--set", "delivery.hubDeliverer.enabled=true", "--set", "delivery.hubDeliverer.acknowledgeDirectWrites=true"], capture_output=True, text=True)


@pytest.fixture
def deviation(tmp_path):
    """The apply deviation, which CRC's values no longer select: the write identity and its containment policy."""
    r = render_apply(tmp_path)
    assert r.returncode == 0, r.stderr
    return [d for d in yaml.safe_load_all(r.stdout) if d]


def find(docs, kind, name=None):
    return [d for d in docs if d["kind"] == kind and (name is None or d["metadata"]["name"] == name)]


def test_only_declared_objects_leave_namespace_cmapi(docs):
    outside = sorted((d["kind"], d["metadata"].get("namespace", "<cluster>"), d["metadata"]["name"]) for d in docs if d["metadata"].get("namespace") != "cmapi")
    print(outside)
    allowed_kc = {("KeycloakRealmImport", "keycloak", "cmapi"), ("Secret", "keycloak", "cmapi-realm-secrets")}
    assert not [o for o in outside if o[1] in ("keycloak", "ldap-testing") and o not in allowed_kc]
    assert not [o for o in outside if o[1] not in ("keycloak", "cmapi-imports", "<cluster>")]


SCC_ROLE = "system:openshift:scc:"
RBAC = "rbac.authorization.k8s.io"


def grantable(docs):
    """The ClusterRoles the rendered access.yaml lets a team grant, then the ClusterRole of each SCC it lets a team grant."""
    access = yaml.safe_load(find(docs, "ConfigMap", "cmapi-config")[0]["data"]["access.yaml"])
    roles = set(access["clusterRoles"]) | {r for env in access["environments"].values() for r in env.get("clusterRoles", [])}
    sccs = set(access["sccs"]) | {s for env in access["environments"].values() for s in env.get("sccs", [])}
    return sorted(roles) + [SCC_ROLE + s for s in sorted(sccs)]


def policy_variables(docs):
    spec = find(docs, "ValidatingAdmissionPolicy", "cmapi-deliverer-managed-only")[0]["spec"]
    return {v["name"]: v["expression"] for v in spec["variables"]}


def bind_rules(docs):
    """Each rule of the deliverer's ClusterRole that lets it bind a role it does not hold, or escalate one."""
    return [r for r in find(docs, "ClusterRole", "cmapi-deliverer")[0]["rules"] if {"bind", "escalate", "*"} & set(r["verbs"])]


def test_deliverer_binds_only_the_allowlist_and_only_in_managed_namespaces(deviation):
    """It pinned bind to cmapi-token-issuer alone, until ServiceAccount grants needed more (#898). Now: bind on the token issuer's two roles (cmapi-issuer, #24, and the reserved cmapi-token-issuer),
    on exactly the ClusterRoles access.yaml allowlists and the ClusterRoles of its SCCs, and on Roles; nothing else, never with
    an empty resourceNames ("an empty set means that everything is allowed", kubernetes.io RBAC), never cluster-admin, and no
    write of a role or a ClusterRoleBinding. The admission policy holds every RoleBinding to the managed namespaces and to the
    same names (deploy/tests/deliverer-policy-test.sh measures it on kind)."""
    names = grantable(deviation)
    assert names == ["admin", "edit", "view", SCC_ROLE + "anyuid", SCC_ROLE + "nonroot-v2"], "the default allowlists (story #23)"
    rules = bind_rules(deviation)
    assert all(r["verbs"] == ["bind"] and r["apiGroups"] == [RBAC] for r in rules), rules
    on_cluster_roles = [r for r in rules if r["resources"] == ["clusterroles"]]
    assert all(r.get("resourceNames") for r in on_cluster_roles), "a bind rule with no names binds every ClusterRole"
    bound = sorted(n for r in on_cluster_roles for n in r["resourceNames"])
    assert bound == sorted(["cmapi-issuer", "cmapi-token-issuer", *names]) and "cluster-admin" not in bound
    assert [r for r in rules if r["resources"] != ["clusterroles"]] == [{"apiGroups": [RBAC], "resources": ["roles"], "verbs": ["bind"]}]
    writes = [r for r in find(deviation, "ClusterRole", "cmapi-deliverer")[0]["rules"] if r["apiGroups"] in ([RBAC], ["*"])]
    assert {res for r in writes for res in r["resources"]} == {"rolebindings", "clusterroles", "roles"}, "no ClusterRoleBinding"
    assert all(r["verbs"] == ["bind"] for r in writes if r["resources"] != ["rolebindings"]), "a role is bound, never written"
    variables = policy_variables(deviation)
    assert json.loads(variables["grantableClusterRoles"]) == names
    grant = variables["serviceAccountGrant"]
    assert 'object.subjects.all(s, s.kind == "ServiceAccount" && (!has(s.namespace) || s.namespace == namespaceObject.metadata.name))' in grant
    assert 'object.roleRef.kind == "Role"' in grant and 'object.roleRef.name in variables.grantableClusterRoles' in grant
    # Every RoleBinding the worker writes is matched, and the first rule refuses one outside a managed namespace.
    spec = find(deviation, "ValidatingAdmissionPolicy", "cmapi-deliverer-managed-only")[0]["spec"]
    assert {"apiGroups": [RBAC], "apiVersions": ["v1"], "operations": ["CREATE", "UPDATE", "DELETE"], "resources": ["rolebindings"]} in spec["matchConstraints"]["resourceRules"]
    assert "namespaceObject.metadata.labels" in variables["labels"]
    assert spec["validations"][0]["expression"] == '"cmapi.net/managed" in variables.labels && variables.labels["cmapi.net/managed"] == "true"'
    assert "|| variables.serviceAccountGrant" in spec["validations"][-1]["expression"]


def test_an_environments_lists_widen_the_deliverer_and_an_empty_allowlist_leaves_only_the_token_issuer(tmp_path):
    """access.yaml's environments replace the lists for their environment, so the deliverer may bind the union; sorted and
    unique. With every list empty, no bind rule on ClusterRoles is written but the token issuer's: never an empty resourceNames."""
    r = render_apply(tmp_path, "access:\n  environments:\n    dev: {clusterRoles: [view, monitoring-edit], sccs: [restricted-v2]}\n")
    assert r.returncode == 0, r.stderr
    docs = [d for d in yaml.safe_load_all(r.stdout) if d]
    names = ["admin", "edit", "monitoring-edit", "view", SCC_ROLE + "anyuid", SCC_ROLE + "nonroot-v2", SCC_ROLE + "restricted-v2"]
    assert grantable(docs) == names and json.loads(policy_variables(docs)["grantableClusterRoles"]) == names
    assert sorted(n for rule in bind_rules(docs) for n in rule.get("resourceNames", [])) == sorted(["cmapi-issuer", "cmapi-token-issuer", *names])

    r = render_apply(tmp_path, "access: {clusterRoles: [], sccs: []}\n")
    assert r.returncode == 0, r.stderr
    docs = [d for d in yaml.safe_load_all(r.stdout) if d]
    assert json.loads(policy_variables(docs)["grantableClusterRoles"]) == []
    assert [(rule["resources"], rule.get("resourceNames")) for rule in bind_rules(docs)] == [
        (["clusterroles"], ["cmapi-issuer", "cmapi-token-issuer"]), (["roles"], None)]


@pytest.mark.parametrize("values, said", [
    ("access: {clusterRoles: [view, cluster-admin]}\n", "access names cluster-admin among its clusterRoles"),
    ("access:\n  environments: {dev: {clusterRoles: [cluster-admin]}}\n", "access names cluster-admin among its clusterRoles"),
    ("access: {clusterRoles: [\"system:openshift:scc:privileged\"]}\n", "access names system:openshift:scc:privileged among its clusterRoles"),
    ("access: {sccs: [Privileged]}\n", "/access/sccs/0"),
    ("access: {clusterRoles: [edit, edit]}\n", "/access/clusterRoles"),
])
def test_the_chart_refuses_an_allowlist_the_deliverer_must_not_bind(tmp_path, values, said):
    """cluster-admin is never granted (cmapi's access checks refuse a role that may write RBAC objects, escalate, bind or
    impersonate), so the deliverer is never let bind it; an SCC's ClusterRole goes through sccs; names are RBAC's."""
    r = render_apply(tmp_path, values)
    assert r.returncode != 0 and said in r.stderr, r.stderr[-400:]


def test_the_chart_refuses_cmapis_own_clusterroles_as_access_py_does(tmp_path):
    """cmapi's own ClusterRoles are bound to cmapi's ServiceAccounts alone: cmapi-issuer in a team's namespace would let its
    ServiceAccount create any ServiceAccount's token there, outside the issuer's admission policy (#919's review). The render
    refuses each, in the top list and in an environment's, by the names core/access.py refuses; and every ClusterRole this
    chart creates or lets the deliverer bind for cmapi's own identities is one of them."""
    for name in ("cmapi-deliverer", "cmapi-issuer", "cmapi-reader", "cmapi-token-issuer"):
        for values in (f"access: {{clusterRoles: [view, {name}]}}\n", f"access:\n  environments: {{dev: {{clusterRoles: [{name}]}}}}\n"):
            r = render_apply(tmp_path, values)
            assert r.returncode != 0 and f"access names {name} among its clusterRoles: it is cmapi's own ClusterRole" in r.stderr, \
                values + r.stderr[-400:]
    r = render_apply(tmp_path)
    assert r.returncode == 0, r.stderr
    docs = [d for d in yaml.safe_load_all(r.stdout) if d]
    own = {d["metadata"]["name"] for d in docs if d["kind"] == "ClusterRole"}
    deliverer = next(d for d in docs if d["kind"] == "ClusterRole" and d["metadata"]["name"] == "cmapi-deliverer")
    own |= {n for rule in deliverer["rules"] for n in rule.get("resourceNames", []) if n.startswith("cmapi-")}
    from cmapi.core.access import RESERVED_CLUSTER_ROLES
    assert own == {"cmapi-deliverer", "cmapi-issuer", "cmapi-token-issuer"} and own <= set(RESERVED_CLUSTER_ROLES), own


def test_the_policy_admits_the_same_grants_for_argo_cd(tmp_path):
    """The policy contains whichever identity applies Git main: in argocd mode Argo CD's controller applies the same
    rolebindings.yaml, so it gets the same grant clause (and RBAC of its own, outside this chart)."""
    (tmp_path / "ca.crt").write_text(PEM)
    r = subprocess.run(["helm", "template", "cmapi", str(CHART), "-n", "cmapi", "-f", str(CRC), "--set", "cmapi.digest=sha256:" + "a" * 64,
                        "--set", "cmapi_portal.digest=sha256:" + "b" * 64, "--set-file", f"trustedCA.certificates={tmp_path / 'ca.crt'}",
                        "--set", "delivery.mode=argocd", "--set", "argocd.controllerServiceAccount=system:serviceaccount:openshift-gitops:argocd-application-controller"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    docs = [d for d in yaml.safe_load_all(r.stdout) if d]
    assert not find(docs, "ClusterRole", "cmapi-deliverer")
    assert json.loads(policy_variables(docs)["grantableClusterRoles"]) == grantable(docs)


def test_deliverer_is_contained_by_an_admission_policy(deviation):
    vap = find(deviation, "ValidatingAdmissionPolicy", "cmapi-deliverer-managed-only")
    assert vap, "RBAC alone: create, patch and delete on rolebindings and namespaces in every namespace on a shared cluster"
    assert "system:serviceaccount:cmapi:cmapi-worker" in vap[0]["spec"]["matchConditions"][0]["expression"]
    assert find(deviation, "ValidatingAdmissionPolicyBinding", "cmapi-deliverer-managed-only")[0]["spec"]["validationActions"] == ["Deny"]


def test_api_port_is_not_open_to_every_namespace(docs):
    rules = find(docs, "NetworkPolicy", "cmapi-metrics")[0]["spec"]["ingress"]
    api = [r for r in rules if any(p["port"] == 8080 for p in r["ports"])][0]
    assert api.get("from"), "a rule with no from: any pod on the shared cluster reaches 8080"


def test_every_container_has_requests_and_limits(docs):
    missing = []
    for d in docs:
        if d["kind"] in ("Deployment", "Job"):
            for c in d["spec"]["template"]["spec"]["containers"]:
                res = c.get("resources") or {}
                for side in ("requests", "limits"):
                    for k in ("cpu", "memory"):
                        if k not in (res.get(side) or {}):
                            missing.append((d["kind"], d["metadata"]["name"], side, k))
    db = find(docs, "Cluster", "cmapi-db")[0]["spec"]["resources"]
    if "cpu" not in db.get("limits", {}):
        missing.append(("Cluster", "cmapi-db", "limits", "cpu"))
    assert not missing, missing


def test_restricted_scc_shape(docs):
    for d in docs:
        if d["kind"] in ("Deployment", "Job"):
            pod = d["spec"]["template"]["spec"]
            assert pod["securityContext"]["runAsNonRoot"] is True and "runAsUser" not in pod["securityContext"] and "fsGroup" not in pod["securityContext"]
            assert pod["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"
            for c in pod["containers"]:
                sc = c["securityContext"]
                assert sc["allowPrivilegeEscalation"] is False and sc["capabilities"]["drop"] == ["ALL"] and "runAsUser" not in sc


def test_no_secret_value_in_values_files():
    bad = []
    for f in [CRC, CHART / "values.yaml"]:
        for i, line in enumerate(f.read_text().splitlines(), 1):
            if re.search(r"(?i)(password|secret|token)\s*:\s*\S+", line) and "Secret" not in line and "#" not in line.split(":")[0]:
                if not re.search(r"directorySecret|credentialSecret|bindSecret|existingSecret|CMAPI_", line):
                    bad.append((f.name, i, line.strip()))
    assert not bad, bad


def test_placeholder_trust_bundle_does_not_render():
    r = subprocess.run(["helm", "template", "cmapi", str(CHART), "-n", "cmapi", "-f", str(CRC), "--set", "cmapi.digest=sha256:" + "a" * 64,
                        "--set", "cmapi_portal.digest=sha256:" + "b" * 64],
                       capture_output=True, text=True)
    assert r.returncode != 0 and "placeholder" in r.stderr, "the rendered ca-bundle.crt holds the placeholder text; httpx.Client(verify=that) raises SSLError at startup"


def test_release_script_fills_the_trust_bundle_as_crc_yaml_says():
    assert "trustedCA.certificates" in (ROOT / "deploy/release-crc.sh").read_text()


def test_realm_import_grants_the_sync_clients_their_roles(docs):
    realm = find(docs, "KeycloakRealmImport", "cmapi")[0]["spec"]["realm"]
    users = {u["username"]: u for u in realm.get("users", [])}
    assert users.get("service-account-cmapi-realm-admin", {}).get("clientRoles") == {"realm-management": ["realm-admin"]}, \
        "realm_sync signs in as cmapi-realm-admin; nothing grants it realm-admin before its first call"
    assert users["service-account-cmapi-directory"]["clientRoles"] == {"realm-management": ["view-users", "query-users"]}


def test_every_scope_a_client_names_is_defined_in_the_import(docs):
    realm = find(docs, "KeycloakRealmImport", "cmapi")[0]["spec"]["realm"]
    defined = {s["name"] for s in realm["clientScopes"]}
    named = {x for c in realm["clients"] for x in c.get("defaultClientScopes", []) + c.get("optionalClientScopes", [])}
    assert named <= defined, f"named but not defined: {sorted(named - defined)}"


def test_every_console_script_resolves():
    scripts = tomllib.loads((ROOT / "cmapi/pyproject.toml").read_text())["project"]["scripts"]
    bad = []
    for name, target in scripts.items():
        mod = target.split(":")[0]
        try:
            importlib.import_module(mod)
        except ImportError as exc:
            bad.append((name, str(exc)))
    assert not bad, bad


@pytest.mark.parametrize("path,text", [
    ("docs/10-architecture-review.md", "`tests/core/test_auth.py`"),
    ("docs/10-architecture-review.md", "cmapi/tests/core/test_api_contract.py"),
    ("docs/10-architecture-review.md", "proven on kind"),
    ("docs/10-architecture-review.md", "`autoscaling.keda.enabled`"),
    ("docs/10-architecture-review.md", "part of `deploy/check.sh`"),
    ("cmapi/src/cmapi/core/git/github.py", "Proven against a fake transport in the unit tests"),
    ("CRC-BUILD-STATUS.md", "`deploy/release-crc.sh --no-portal` (flag still to add), `helm install cmapi-git`"),
])
def test_docs_do_not_claim_what_is_not_there(path, text):
    assert text not in (ROOT / path).read_text()


def test_image_bakes_the_kubeconform_schemas_by_checksum():
    c = (ROOT / "cmapi/Containerfile").read_text()
    assert "CMAPI_KUBECONFORM_SCHEMAS" in c and "SCHEMAS_COMMIT=" in c and c.count("-v1:") >= 4, \
        "CliValidator then fetches raw.githubusercontent.com/.../master at every plan; CRC-BUILD-STATUS says that is unverified from a pod"


# ---- #205: exact redirect URIs for the public clients

def test_the_chart_gives_the_portal_client_exact_redirect_uris(docs):
    realm = find(docs, "KeycloakRealmImport", "cmapi")[0]["spec"]["realm"]
    portal = next(c for c in realm["clients"] if c["clientId"] == "cmapi-portal")
    assert portal["redirectUris"] == ["https://cmapi.apps-crc.testing/", "https://cmapi.apps-crc.testing/index.html"]
    assert [u for c in realm["clients"] for u in (c.get("redirectUris") or []) if "*" in u] == []


@pytest.mark.parametrize("key,uri,message", [
    ("portalRedirects", "https://cmapi-portal.apps-crc.testing/*", "has a wildcard"),
    ("portalRedirects", "*", "has a wildcard"),
    ("docsRedirects", "https://cmapi.apps-crc.testing/docs/*", "has a wildcard"),
    ("portalRedirects", "http://cmapi-portal.apps-crc.testing/", "must be an https URI"),
    ("portalRedirects", "http://localhost.evil.example/", "must be an https URI"),
    ("portalRedirects", "cmapi-portal://callback", "must be an https URI"),
    # Keycloak matches a loopback URI with no port against each port, so the port is required (review finding F1)
    ("portalRedirects", "http://localhost/", "must be an https URI"),
    ("portalRedirects", "http://127.0.0.1/", "must be an https URI"),
    ("portalRedirects", "http://[::1]/", "must be an https URI"),
    ("docsRedirects", "http://localhost/", "must be an https URI"),
    ("docsRedirects", "http://127.0.0.1/", "must be an https URI"),
    ("docsRedirects", "http://[::1]/", "must be an https URI"),
    # not a URI that a browser sends
    ("portalRedirects", "https://", "must be an https URI"),
    ("portalRedirects", "https:///callback", "must be an https URI"),
    ("portalRedirects", "https://cmapi-portal.apps-crc.testing/a b", "must be an https URI"),
    ("portalRedirects", "https://cmapi-portal.apps-crc.testing/\nhttps://evil.example/", "must be an https URI"),
    ("portalRedirects", "https://CMAPI-PORTAL.apps-crc.testing/", "must be an https URI"),
    ("portalRedirects", "https://cmapi-portal.apps-crc.testing", "must be an https URI"),
    ("portalRedirects", "https://cmapi-portal.apps-crc.testing/#x", "has a fragment"),
])
def test_the_chart_refuses_a_redirect_uri_that_is_not_exact(tmp_path, key, uri, message):
    (tmp_path / "ca.crt").write_text(PEM)
    r = subprocess.run(["helm", "template", "cmapi", str(CHART), "-n", "cmapi", "-f", str(CRC), "--set", "cmapi.digest=sha256:" + "a" * 64, "--set", "cmapi_portal.digest=sha256:" + "b" * 64,
                        "--set-file", f"trustedCA.certificates={tmp_path / 'ca.crt'}", "--set-json",
                        f"keycloak.realm.{key}={__import__('json').dumps([uri])}"], capture_output=True, text=True)
    assert r.returncode != 0 and message in r.stderr and f"keycloak.realm.{key}" in r.stderr, r.stderr[-400:]


def test_the_chart_takes_a_localhost_redirect_for_a_local_realm(tmp_path):
    (tmp_path / "ca.crt").write_text(PEM)
    r = subprocess.run(["helm", "template", "cmapi", str(CHART), "-n", "cmapi", "-f", str(CRC), "--set", "cmapi.digest=sha256:" + "a" * 64, "--set", "cmapi_portal.digest=sha256:" + "b" * 64,
                        "--set-file", f"trustedCA.certificates={tmp_path / 'ca.crt'}", "--set-json",
                        'keycloak.realm.portalRedirects=["http://localhost:5173/","http://127.0.0.1:5173/index.html","http://[::1]:5173/"]'],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-400:]
