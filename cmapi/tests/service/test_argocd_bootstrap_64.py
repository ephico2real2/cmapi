"""#64 and #65: cmapi's Argo CD Core (deploy/manifests/bootstrap/) holds only what cmapi delivers, and agrees with its sources.

The controller's narrowed ClusterRole, Argo CD's resource.inclusions, the AppProject's whitelists and the containment policy each
name the kinds cmapi renders into a namespace's folder (core/render/manifests.py, WRITTEN_KINDS). A kind added to the renderer and
not to these would be refused or unseen by Argo CD on a real cluster, and one added to these and not to the renderer would widen
what the controller may write: both fail here. The policy is the chart's reviewed one, keyed to the controller. Static: no cluster,
no database; deploy/tests/argocd-containment-test.sh measures the same files on a kind cluster."""
from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from cmapi.core.render.manifests import WRITTEN_KINDS, folder
from cmapi.core.sync import application_name

ROOT = Path(__file__).resolve().parents[3]
BOOT = ROOT / "deploy/manifests/bootstrap"
CRC = ROOT / "deploy/manifests/environments/crc"
CHART = ROOT / "deploy/helm/cmapi"
CONTROLLER = "system:serviceaccount:cmapi-argocd:argocd-application-controller"
# The worker reads one Application per namespace (the deployment design, D1): the template it must be given in argocd mode.
APPLICATION_TEMPLATE = "cluster-configs-{clusterId}-{namespace}"
# The API group and the resource of each kind cmapi writes (core/clients/kube.py, RESOURCES).
GROUP = {"Namespace": "", "ResourceQuota": "", "LimitRange": "", "ServiceAccount": "", "RoleBinding": "rbac.authorization.k8s.io"}
PLURAL = {"Namespace": "namespaces", "ResourceQuota": "resourcequotas", "LimitRange": "limitranges",
          "ServiceAccount": "serviceaccounts", "RoleBinding": "rolebindings"}


def docs(path: Path) -> list[dict]:
    return [d for d in yaml.safe_load_all(path.read_text()) if d]


def one(path: Path, kind: str) -> dict:
    found = [d for d in docs(path) if d["kind"] == kind]
    assert len(found) == 1, f"{path.name}: {len(found)} {kind}"
    return found[0]


def config(name: str) -> dict:
    return yaml.safe_load(next(yaml.safe_load_all((CRC / "20-config.yaml").read_text()))["data"][name])


def test_the_kinds_are_the_ones_cmapi_renders():
    assert set(GROUP) == set(WRITTEN_KINDS), "a kind added to the renderer needs its group and resource here, and in each file below"


def test_the_controller_role_holds_only_the_kinds_cmapi_renders():
    """#65: nothing on admissionregistration.k8s.io, no wildcard, no update, no non-resource URL; RBAC objects only as rolebindings
    and bind on named roles."""
    role = one(BOOT / "30-containment/20-controller-rbac.yaml", "ClusterRole")
    rules = role["rules"]
    text = json.dumps(rules)
    assert "*" not in text and "nonResourceURLs" not in text and "admissionregistration" not in text
    objects = [rule for rule in rules if "delete" in rule["verbs"]]
    assert {(g, r) for rule in objects for g in rule["apiGroups"] for r in rule["resources"]} == {(GROUP[k], PLURAL[k]) for k in WRITTEN_KINDS}
    for rule in objects:
        assert rule["verbs"] == ["get", "list", "watch", "create", "patch", "delete"], rule
        assert "resourceNames" not in rule
    binds = [r for r in rules if r["verbs"] == ["bind"]]
    assert {(tuple(r["resources"]), bool(r.get("resourceNames"))) for r in binds} == {(("clusterroles",), True), (("roles",), False)}
    others = [r for r in rules if r not in objects and r["verbs"] != ["bind"]]
    assert others == [{"apiGroups": ["authorization.k8s.io"], "resources": ["selfsubjectaccessreviews"], "verbs": ["create"]}]
    crb = one(BOOT / "30-containment/20-controller-rbac.yaml", "ClusterRoleBinding")
    assert crb["roleRef"]["name"] == role["metadata"]["name"]
    assert [f"system:serviceaccount:{s['namespace']}:{s['name']}" for s in crb["subjects"]] == [CONTROLLER]


def test_the_controller_binds_exactly_what_the_worker_binds():
    """The roles a RoleBinding in a folder may name: the token issuers' and what access.yaml allowlists, the same as the worker's
    deliverer in apply mode (environments/crc/deliverer/, test_crc_deliverer_binds_what_crc_access_allows)."""
    def bind_names(path: Path) -> set[str]:
        role = next(d for d in docs(path) if d["kind"] == "ClusterRole")
        return {n for r in role["rules"] if r["verbs"] == ["bind"] and r["resources"] == ["clusterroles"] for n in r["resourceNames"]}
    assert bind_names(BOOT / "30-containment/20-controller-rbac.yaml") == bind_names(CRC / "deliverer/00-cmapi-deliverer.yaml")


def test_argo_cd_watches_only_the_kinds_cmapi_renders():
    cm = next(d for d in docs(BOOT / "20-argocd/argocd-core.yaml") if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "argocd-cm")
    assert cm["data"]["resource.respectRBAC"] == "strict"
    included = {(g, k) for rule in yaml.safe_load(cm["data"]["resource.inclusions"]) for g in rule["apiGroups"] for k in rule["kinds"]}
    assert included == {(GROUP[k], k) for k in WRITTEN_KINDS}
    assert all("clusters" not in rule for rule in yaml.safe_load(cm["data"]["resource.inclusions"])), "every cluster, the in-cluster one"


def test_the_core_file_holds_nothing_cluster_scoped():
    """Upstream's `*` on `*` ClusterRole and its binding, and the CRDs, are not in the core file (deploy/tests/argocd-vendor-test.py)."""
    kinds = {d["kind"] for d in docs(BOOT / "20-argocd/argocd-core.yaml")}
    assert not kinds & {"ClusterRole", "ClusterRoleBinding", "CustomResourceDefinition"}
    assert all(d["metadata"].get("namespace") == "cmapi-argocd" for d in docs(BOOT / "20-argocd/argocd-core.yaml"))


def test_the_project_allows_only_the_kinds_cmapi_renders_and_no_reserved_namespace():
    project = one(BOOT / "crc/50-appproject.yaml", "AppProject")["spec"]
    cluster = {(r["group"], r["kind"]) for r in project["clusterResourceWhitelist"]}
    namespaced = {(r["group"], r["kind"]) for r in project["namespaceResourceWhitelist"]}
    assert cluster == {("", "Namespace")}
    assert cluster | namespaced == {(GROUP[k], k) for k in WRITTEN_KINDS}
    reserved = config("instance.yaml")["instance"]["namespaces"]["reservedPatterns"]
    denied = {d["namespace"][1:] for d in project["destinations"] if d["namespace"].startswith("!")}
    blacklisted = {r["name"] for r in project["clusterResourceBlacklist"] if r["kind"] == "Namespace"}
    policy = one(BOOT / "30-containment/10-managed-only-policy.yaml", "ValidatingAdmissionPolicy")
    regex = next(v["expression"] for v in policy["spec"]["validations"] if "reserved name" in v["message"])
    in_policy = {p.replace(".*", "*") for p in re.search(r'matches\("\^\((.*)\)\$"\)', regex).group(1).split("|")}
    assert set(reserved) <= in_policy
    assert denied == blacklisted == in_policy | {"cmapi-argocd"}
    assert {d["server"] for d in project["destinations"]} == {"https://kubernetes.default.svc"}


def test_the_applicationset_makes_the_application_the_worker_reads():
    """One Application per folder of clusters/CRC/namespaces/, named as application_name names it, from the repository the worker
    writes, with Delete=confirm at the application level (a commit cannot remove it) and server-side apply."""
    appset = one(BOOT / "crc/60-applicationset.yaml", "ApplicationSet")
    project = one(BOOT / "crc/50-appproject.yaml", "AppProject")
    git = config("instance.yaml")["instance"]["git"]
    generator = appset["spec"]["generators"][0]["git"]
    template = appset["spec"]["template"]
    assert generator["repoURL"] == template["spec"]["source"]["repoURL"] == git["url"]
    assert project["spec"]["sourceRepos"] == [git["url"]]
    assert generator["directories"] == [{"path": folder("CRC", "*").rstrip("/")}]
    assert template["spec"]["project"] == project["metadata"]["name"]
    for ns in ("payments-dev", "abc-rnd"):
        assert template["metadata"]["name"].replace("{{.path.basename}}", ns) == application_name(APPLICATION_TEMPLATE, "CRC", ns)
    options = template["spec"]["syncPolicy"]["syncOptions"]
    assert "Delete=confirm" in options and "ServerSideApply=true" in options
    assert not [o for o in options if o.startswith("Prune=")], "Prune=confirm stays on the Namespace: a revoked grant is pruned at once"
    assert template["spec"]["syncPolicy"]["automated"] == {"prune": True, "selfHeal": True}
    assert "namespace" not in template["spec"]["destination"]
    # The design's finalizer keeps no Application under the default sync policy (measured in #64): its presence would only say so.
    assert "finalizers" not in appset["metadata"] and "syncPolicy" not in appset["spec"]


def test_the_reader_reads_applications_in_one_namespace_only():
    role = one(BOOT / "30-containment/30-reader-applications.yaml", "Role")
    assert role["metadata"]["namespace"] == "cmapi-argocd"
    assert role["rules"] == [{"apiGroups": ["argoproj.io"], "resources": ["applications"], "verbs": ["get", "list", "watch"]}]
    binding = one(BOOT / "30-containment/30-reader-applications.yaml", "RoleBinding")
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "cmapi-reader", "namespace": "cmapi-system"}]


def test_the_controller_policy_is_the_charts(tmp_path):
    """The chart's reviewed containment (deploy/helm/cmapi/templates/rbac.yaml) with delivery.mode=argocd and the controller's identity:
    the same spec; only its name differs, so that it stands beside the worker's policy on CRC until #84."""
    if shutil.which("helm") is None:
        pytest.skip("helm")
    ca = tmp_path / "ca.crt"
    ca.write_text("-----BEGIN CERTIFICATE-----\nx\n-----END CERTIFICATE-----\n")
    r = subprocess.run(["helm", "template", "cmapi", str(CHART), "-n", "cmapi", "-f", str(ROOT / "deploy/environments/crc.yaml"),
                        "--set", "cmapi.digest=sha256:" + "a" * 64, "--set", "cmapi_portal.digest=sha256:" + "b" * 64,
                        "--set-file", f"trustedCA.certificates={ca}", "--set", "delivery.mode=argocd",
                        "--set", "delivery.hubDeliverer.enabled=false", "--set", f"argocd.controllerServiceAccount={CONTROLLER}",
                        "--set", "argocd.namespace=cmapi-argocd"], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    chart = {d["kind"]: d for d in yaml.safe_load_all(r.stdout) if d and d["kind"].startswith("ValidatingAdmissionPolicy")}
    plain = {d["kind"]: d for d in docs(BOOT / "30-containment/10-managed-only-policy.yaml")}
    assert set(plain) == {"ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding"}
    assert plain["ValidatingAdmissionPolicy"]["spec"] == chart["ValidatingAdmissionPolicy"]["spec"]
    assert plain["ValidatingAdmissionPolicy"]["spec"]["matchConditions"] == [
        {"name": "only-the-deliverer", "expression": f'request.userInfo.username == "{CONTROLLER}"'}]
    binding = plain["ValidatingAdmissionPolicyBinding"]["spec"]
    assert binding == {**chart["ValidatingAdmissionPolicyBinding"]["spec"], "policyName": "cmapi-argocd-managed-only"}
    assert binding["validationActions"] == ["Deny"]
    assert plain["ValidatingAdmissionPolicy"]["metadata"]["name"] == "cmapi-argocd-managed-only" != "cmapi-deliverer-managed-only"


def test_the_policy_comes_before_the_role_it_contains(monkeypatch):
    """deploy/argocd-bootstrap.py creates in the order plan() returns: the policy and its binding, then the controller's role and
    binding, then Argo CD, so the controller never holds the write without its containment. Read from plan() itself, not from where
    the file names appear in its text (#1079's review); the CRDs, downloaded by plan(), are left out here."""
    spec = importlib.util.spec_from_file_location("argocd_bootstrap", ROOT / "deploy/argocd-bootstrap.py")
    boot = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(boot)
    monkeypatch.setattr(boot, "crds", lambda: [])
    for target in ("crc", "kind"):
        order = [(d["kind"], d["metadata"]["name"]) for d in boot.plan("crc", False, target)]
        first = {kind: next(i for i, (k, _) in enumerate(order) if k == kind) for kind in ("StatefulSet", "Deployment")}
        policy = order.index(("ValidatingAdmissionPolicyBinding", "cmapi-argocd-managed-only"))
        assert order.index(("ValidatingAdmissionPolicy", "cmapi-argocd-managed-only")) < policy
        role = order.index(("ClusterRoleBinding", "cmapi-argocd-application-controller"))
        assert policy < order.index(("ClusterRole", "cmapi-argocd-application-controller")) < role
        assert role < min(first.values()), f"{target}: a workload before the controller's role: {order}"
