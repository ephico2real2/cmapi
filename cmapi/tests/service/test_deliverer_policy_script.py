"""deploy/tests/deliverer-policy-test.sh must fail when RBAC alone no longer refuses cluster-admin and an SCC that is not
allowlisted, though the policy still refuses them (#898): each layer of the deliverer's containment is measured on its own.

The script measures a kind cluster. Here it runs against a stand-in kubectl that answers as the API server does for a
RoleBinding's server-side apply: RBAC's bind check first, then validating admission. A server-side apply is a PATCH, which
RoleBinding storage serves with Update (kubernetes release-1.31, pkg/registry/rbac/rolebinding/policybased/storage.go:
BindingAuthorized, then ConfirmNoEscalation, wrapped into the updated object by rest.WrapUpdatedObjectInfo), and the generic
registry's Store.Update builds that object before it calls createValidation or updateValidation. The stand-in reads the bind
rules and the allowlist from the deliverer file the script applies, so a file whose ClusterRole lets the worker bind every
ClusterRole is answered as a cluster would answer it. It models the two layers for the script's own logic only: the policy's
CEL is measured on kind, by the script, in CI.
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "deploy/tests/deliverer-policy-test.sh"
DELIVERER = ROOT / "deploy/manifests/environments/crc/deliverer/00-cmapi-deliverer.yaml"
pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash")

KUBECTL = r'''
import json, os, pathlib, sys
import yaml

state = pathlib.Path(os.environ["DLV_STUB_STATE"])
args = [a for a in sys.argv[1:] if not a.startswith("--kubeconfig")]
if args[:2] == ["config", "current-context"]:
    print("kind-stand-in")
    sys.exit(0)
if args[0] != "apply":                       # get, wait and delete: nothing there, nothing to do
    sys.exit(0)
source = args[args.index("-f") + 1]
docs = [d for d in yaml.safe_load_all(sys.stdin.read() if source == "-" else pathlib.Path(source).read_text()) if d]
if "--dry-run=server" not in args:           # the admin's writes: keep what the two layers read
    for d in docs:
        if (d["kind"], d["metadata"]["name"]) in (("ClusterRole", "cmapi-deliverer"), ("ClusterRole", "dlv-proof-bind-all"),
                                                  ("ValidatingAdmissionPolicy", "cmapi-deliverer-managed-only")):
            (state / (d["kind"] + "-" + d["metadata"]["name"] + ".json")).write_text(json.dumps(d))
    sys.exit(0)


def refuse(text):
    sys.stderr.write("Error from server (Forbidden): " + text + "\n")
    sys.exit(1)


obj = docs[0]
if obj["kind"] != "RoleBinding":
    refuse('clusterrolebindings.rbac.authorization.k8s.io "x" is forbidden: User cannot patch resource "clusterrolebindings"')
ref, subjects, ns = obj["roleRef"], obj.get("subjects") or [], obj["metadata"]["namespace"]
rules = [r for f in state.glob("ClusterRole-*.json") for r in json.loads(f.read_text())["rules"]]
if not any("bind" in r["verbs"] and r["resources"] == [ref["kind"].lower() + "s"]
           and (not r.get("resourceNames") or ref["name"] in r["resourceNames"]) for r in rules):
    refuse('rolebindings.rbac.authorization.k8s.io "x" is forbidden: user is attempting to grant RBAC permissions not currently held')
policy = json.loads((state / "ValidatingAdmissionPolicy-cmapi-deliverer-managed-only.json").read_text())["spec"]
allowed = json.loads(next(v["expression"] for v in policy["variables"] if v["name"] == "grantableClusterRoles"))


def only(name):
    return all(s == {"kind": "ServiceAccount", "name": name, "namespace": "cmapi-system"} for s in subjects)


admitted = ns == "dlv-managed" and (
    (ref["kind"] == "ClusterRole" and ref["name"] == "cmapi-issuer" and only("cmapi-issuer"))
    or (ref["kind"] == "ClusterRole" and ref["name"] == "cmapi-token-issuer" and only("cmapi-reader"))
    or (bool(subjects) and all(s["kind"] == "ServiceAccount" and s.get("namespace", ns) == ns for s in subjects)
        and (ref["kind"] == "Role" or (ref["kind"] == "ClusterRole" and ref["name"] in allowed))))
if not admitted:
    refuse("rolebindings.rbac.authorization.k8s.io \"x\" is forbidden: ValidatingAdmissionPolicy 'cmapi-deliverer-managed-only' "
           "with binding 'cmapi-deliverer-managed-only' denied request: refused")
'''


def measure(tmp_path, deliverer):
    """The script's run against the stand-in, with `deliverer` as the file it applies."""
    bin_dir, state = tmp_path / "bin", tmp_path / "state"
    for d in (bin_dir, state):
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir()
    kubectl = bin_dir / "kubectl"
    kubectl.write_text(f"#!{sys.executable}\n{KUBECTL}")
    kubectl.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "DLV_STUB_STATE": str(state)}
    return subprocess.run(["bash", str(SCRIPT), str(tmp_path / "kubeconfig"), str(deliverer)], env=env, capture_output=True,
                          text=True, timeout=120)


def test_the_script_passes_the_deliverer_file_as_it_is(tmp_path):
    r = measure(tmp_path, DELIVERER)
    assert r.returncode == 0 and "deliverer policy: every case as it must be" in r.stdout, r.stdout + r.stderr
    assert "ok   refused by rbac: cluster-admin" in r.stdout and "ok   refused by policy: cluster-admin" in r.stdout


def test_the_script_fails_when_rbac_alone_no_longer_refuses_cluster_admin(tmp_path):
    """A ClusterRole whose bind rule lost its names binds every ClusterRole ("For resourceNames, an empty set means that
    everything is allowed", kubernetes.io RBAC). The policy still refuses cluster-admin, so a case that accepts a refusal
    by either layer passes on a file with one layer gone."""
    docs = [d for d in yaml.safe_load_all(DELIVERER.read_text()) if d]
    rules = next(d for d in docs if d["kind"] == "ClusterRole" and d["metadata"]["name"] == "cmapi-deliverer")["rules"]
    named = [r for r in rules if "admin" in r.get("resourceNames", [])]
    assert len(named) == 1, "the allowlist's bind rule"
    del named[0]["resourceNames"]
    mutant = tmp_path / "deliverer-bind-every-clusterrole.yaml"
    mutant.write_text(yaml.safe_dump_all(docs))
    r = measure(tmp_path, mutant)
    assert r.returncode == 1, "the script passed a deliverer that may bind cluster-admin:\n" + r.stdout + r.stderr
    assert "FAIL refused by policy, not by rbac: cluster-admin" in r.stdout, r.stdout
