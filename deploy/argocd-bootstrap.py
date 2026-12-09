#!/usr/bin/env python3
"""deploy/argocd-bootstrap.py: cmapi's Argo CD Core (#64, #65): install it, measure it, and take it away again, deleting only what it
created. Needs PyYAML (the cmapi venv) and kubectl (kind) or oc (CRC).

  --target kind [--context kind-cmapi-test] [--kubeconfig FILE]   a kind cluster: the context's nodes must all be kind's
  --target crc                                                     CRC: the current context's `oc` must talk to
                                                                   https://api.crc.testing:6443; every later call names that context
                                                                   and server, so switching contexts meanwhile changes nothing

  preflight                  the target guard, and that nothing of this install is there without its receipt
  install [--environment crc] [--without-netpol]
                             the objects below, in this order, each created with a receipt or, when its receipt is current, updated
  top                        the node's CPU and memory, and each Argo CD pod's, with where the numbers came from
  rollback --yes [--orphan-applications]
                             every object this install created, in reverse order, each only while its receipt's uid is the live one,
                             but the namespace and the CRDs, which it keeps and names with the commands that delete them

The order (deploy/manifests/README.md, "Argo CD"): namespace cmapi-argocd; the three CRDs of core-install.yaml at the pinned commit,
checked by SHA-256; the containment policy, then the controller's narrowed ClusterRole (so the controller never holds the write
without the policy); the reader's Role on Applications; Argo CD Core; with --environment, that environment's AppProject and
ApplicationSet (deploy/manifests/bootstrap/<env>/). --without-netpol leaves out Core's four NetworkPolicies, and deletes this
install's own from an earlier run, for Podman's kind only, where they drop the pods' DNS replies (measured in the deployment
design, D8, and again in #64: "lookup argocd-repo-server on 10.96.0.10:53: dial udp 10.96.0.10:53: i/o timeout" from the
ApplicationSet controller); CRC keeps them.

Receipts (the method of #1038): a create's answer gives the object's uid, which is written to a file of its own under
$CMAPI_RECEIPTS (default ~/.local/state/cmapi/receipts)/argocd-<target>/. An object found without a receipt that holds its uid is not
this install's: install stops before its first write, and rollback leaves it and says so. A rollback deletes with the receipt's uid
and the live resourceVersion as preconditions, so the API server refuses (409) a delete of anything else at that name.

Rollback never deletes a namespace or a CRD: cmapi-argocd and the three argoproj.io CRDs are kept, each named with the command that
checks it and the command that deletes it, for a person to run after checking (deleting a namespace or a CRD deletes everything in
it, which no receipt covers; crc-rollback.sh keeps its namespaces for the same reason). It starts only when nothing of its files is
someone else's: an object of the files whose live uid is not its receipt's, or in the namespace an ApplicationSet, AppProject or
Argo CD credential that is not this install's, stops it before its first write. It never deletes a delivered namespace. While an
Application exists it stops, since deleting one deletes its namespace once approved; --orphan-applications first checks that every
ApplicationSet is this install's and every Application one of theirs, then deletes each ApplicationSet with propagationPolicy Orphan
and each Application with Argo CD's own finalizers removed, which leaves every namespace and object it delivered where it is. Prints
what it does; exits 0 when every object of the install but the kept ones is gone, 1 on a stop or when anything else is left (an
Argo CD object anywhere included), 2 on a usage error."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Iterable

try:
    import yaml
except ImportError:                                              # the Mac's /usr/local/bin/python3 has no PyYAML
    sys.exit("argocd-bootstrap.py needs PyYAML: run it with the cmapi venv's python (docs/13, \"Argo CD\")")

HERE = Path(__file__).resolve().parent
MANIFESTS = HERE / "manifests"
NAMESPACE = "cmapi-argocd"
CRC_SERVER = "https://api.crc.testing:6443"
FIELD_MANAGER = "cmapi-argocd-bootstrap"
# The release cmapi runs (deploy/tests/argocd-vendor-test.py holds the same three values and checks the core file against them).
CORE_URL = ("https://raw.githubusercontent.com/argoproj/argo-cd/70204ad7508c42758f196a6fdbf81e6e798ad51a/"
            "manifests/core-install.yaml")
CORE_SHA256 = "6eb366a0a0719a82ea084e382ce09ac67be53da3c3190c2ede8f82e4102e87d6"
CONTROLLER = f"system:serviceaccount:{NAMESPACE}:argocd-application-controller"
WORKLOADS = (("statefulset", "argocd-application-controller"), ("deployment", "argocd-repo-server"),
             ("deployment", "argocd-redis"), ("deployment", "argocd-applicationset-controller"))
STOP_LINE_MI = 2048                                              # build-tracker, "Memory on CRC": stop under 2 GiB of headroom
# On kind, each Argo CD pod runs as this UID in group 0, as OpenShift runs one: "By default, {product-title} runs containers using
# an arbitrarily assigned user ID", and files it writes "must be owned by the root group" (openshift-docs enterprise-4.18,
# modules/images-create-guide-openshift.adoc, "Support arbitrary user ids"). CRC assigns its own UID from the namespace's range, so
# the shipped file sets none; on kind, redis's image would then run as root, which runAsNonRoot refuses (measured: "container has
# runAsNonRoot and image will run as root"). Not a UID of OpenShift's ranges (1000660000 and up): Podman's kind cannot map one
# ("cannot setuid to unmapped uid 1000660000 in user namespace", measured), so the design's arbitrary 54321 (D2, logs/arb-uid.log).
KIND_UID = 54321


class Stop(Exception):
    """A guard refused: nothing after it runs."""


def say(line: str) -> None:
    print(f"argocd-bootstrap: {line}", flush=True)


# --------------------------------------------------------------------------------------------------------------- the cluster

class Cluster:
    """kubectl or oc with every call pinned to the target, never the shell's current context."""

    def __init__(self, a: argparse.Namespace):
        self.target = a.target
        if a.target == "crc":
            self.base = shlex.split(os.environ.get("CMAPI_OC", "oc"))
            self.scope = "argocd-crc"
        else:
            kubeconfig = a.kubeconfig or os.environ.get("KUBECONFIG")
            if not kubeconfig:
                raise Stop("--target kind needs --kubeconfig (or KUBECONFIG): never the shell's default file")
            self.base = ["kubectl", "--kubeconfig", kubeconfig, "--context", a.context]
            self.scope = f"argocd-{a.context}"

    # What an API server under load answers for a moment (measured on kind with 30 Applications syncing: "the server doesn't
    # have a resource type \"applications\" in group \"argoproj.io\"" while the CRD was served): asked again, never read as an answer.
    TRANSIENT = ("the server doesn't have a resource type", "TLS handshake timeout", "i/o timeout", "connection refused",
                 "the server is currently unable to handle the request", "etcdserver: request timed out")

    def run(self, *args: str, stdin: str | None = None, check: bool = True, attempts: int = 4) -> subprocess.CompletedProcess:
        for n in range(1, attempts + 1):
            p = subprocess.run([*self.base, *args], input=stdin, capture_output=True, text=True, timeout=300)
            if p.returncode == 0 or n == attempts or not any(t in p.stderr for t in self.TRANSIENT):
                break
            time.sleep(3 * n)
        if check and p.returncode != 0:
            raise Stop(f"{' '.join(args[:4])}: {p.stderr.strip()[:400]}")
        return p

    def json(self, *args: str) -> Any:
        return json.loads(self.run(*args, "-o", "json").stdout)

    def raw(self, path: str) -> Any:
        return json.loads(self.run("get", "--raw", path).stdout)

    def guard(self) -> None:
        """The target is the cluster it names, before any read that matters and before every write. On CRC the context checked is
        then named in every later call, with CRC's server: a run takes minutes, and a context switched meanwhile in another shell
        (oc login, oc config use-context) would otherwise send the rest of it to another cluster with another cluster's token."""
        if self.target == "crc":
            context = self.run("config", "current-context").stdout.strip()
            server = self.run("--context", context, "whoami", "--show-server").stdout.strip() if context else ""
            if server != CRC_SERVER:
                raise Stop(f"oc's context {context!r} talks to {server!r}, not CRC ({CRC_SERVER}): nothing done")
            self.base = [*self.base, "--context", context, "--server", CRC_SERVER]
            say(f"target CRC: {server}, context {context}")
            return
        nodes = self.json("get", "nodes")["items"]
        ids = [n.get("spec", {}).get("providerID", "") for n in nodes]
        if not nodes or not all(i.startswith("kind://") for i in ids):
            raise Stop(f"the context's nodes are not all kind's (providerIDs {ids}): nothing done")
        say(f"target kind: {', '.join(i.split('/')[-1] for i in ids)}")


# --------------------------------------------------------------------------------------------------------------- the objects

def docs_of(path: Path) -> list[dict]:
    return [d for d in yaml.safe_load_all(path.read_text()) if d]


def crds() -> list[dict]:
    """The three CRDs of the pinned core-install.yaml, after its SHA-256 matches. Tried again on a transient failure (#609)."""
    for n in range(1, 6):
        try:
            with urllib.request.urlopen(CORE_URL, timeout=60) as r:
                raw = r.read()
            break
        except OSError as exc:
            if n == 5:
                raise Stop(f"cannot download {CORE_URL}: {exc}") from exc
            time.sleep(2 * n)
    got = hashlib.sha256(raw).hexdigest()
    if got != CORE_SHA256:
        raise Stop(f"core-install.yaml has SHA-256 {got}, not {CORE_SHA256}: nothing applied")
    return [d for d in yaml.safe_load_all(raw) if d and d.get("kind") == "CustomResourceDefinition"]


def plan(environment: str | None, without_netpol: bool, target: str = "crc") -> list[dict]:
    """Every object of the install, in the order it is created. The policy comes before the controller's role, and both before
    Argo CD itself, so the controller never runs without the role or holds the role without its containment. On kind each
    workload gets OpenShift's kind of identity (KIND_UID), which CRC gives it by admission."""
    b = MANIFESTS / "bootstrap"
    out = docs_of(b / "00-namespace.yaml") + crds()
    out += docs_of(b / "30-containment/10-managed-only-policy.yaml")
    out += docs_of(b / "30-containment/20-controller-rbac.yaml")
    out += docs_of(b / "30-containment/30-reader-applications.yaml")
    out += [d for d in docs_of(b / "20-argocd/argocd-core.yaml") if not (without_netpol and d["kind"] == "NetworkPolicy")]
    if target == "kind":
        for d in out:
            if d["kind"] in ("Deployment", "StatefulSet"):
                d["spec"]["template"]["spec"].setdefault("securityContext", {}).update(runAsUser=KIND_UID, runAsGroup=0)
    if environment:
        folder = b / environment
        if not folder.is_dir():
            raise Stop(f"no {folder.relative_to(HERE.parent)}")
        out += [d for f in sorted(folder.glob("*.yaml")) for d in docs_of(f)]
    return out


def key(doc: dict) -> tuple[str, str, str, str]:
    """(group, kind, namespace or "", name)."""
    group = doc["apiVersion"].rpartition("/")[0]
    meta = doc["metadata"]
    return group, doc["kind"], meta.get("namespace", ""), meta["name"]


def label(k: tuple[str, str, str, str]) -> str:
    group, kind, ns, name = k
    return f"{kind}{'.' + group if group else ''}/{name}{' in ' + ns if ns else ''}"


class Receipts:
    """One file per object this install created, holding the uid the API server gave it."""

    def __init__(self, scope: str):
        root = os.environ.get("CMAPI_RECEIPTS") or os.path.join(
            os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "cmapi", "receipts")
        self.dir = Path(root) / scope

    def path(self, k: tuple[str, str, str, str]) -> Path:
        group, kind, ns, name = k
        return self.dir / f"{group or 'core'}.{kind}.{ns or '-'}.{name}"

    def uid(self, k: tuple[str, str, str, str]) -> str | None:
        p = self.path(k)
        return p.read_text().strip() if p.exists() else None

    def record(self, k: tuple[str, str, str, str], uid: str) -> None:
        if not re.fullmatch(r"[0-9a-f-]{36}", uid):
            raise Stop(f"no uid in the answer to the create of {label(k)}")
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.path(k).with_suffix(f".new.{os.getpid()}")
        tmp.write_text(uid + "\n")
        tmp.replace(self.path(k))                     # rename(2): a receipt is never seen half written


def api_path(c: Cluster, k: tuple[str, str, str, str], cache: dict[str, Any]) -> str:
    """The object's URL, from the API server's discovery: what a delete with preconditions goes to."""
    group, kind, ns, name = k
    gv = next((d["apiVersion"] for d in cache.get("docs", []) if key(d)[:2] == (group, kind)), None)
    if gv is None:
        raise Stop(f"no apiVersion known for {label(k)}")
    base = f"/api/{gv}" if not group else f"/apis/{gv}"
    if base not in cache:
        cache[base] = c.raw(base)
    res = next((r for r in cache[base]["resources"] if r["kind"] == kind and "/" not in r["name"]), None)
    if res is None:
        raise Stop(f"{base} serves no {kind}")
    return f"{base}/namespaces/{ns}/{res['name']}/{name}" if res["namespaced"] else f"{base}/{res['name']}/{name}"


def live(c: Cluster, doc: dict) -> dict | None:
    """The object as the API server holds it, or None. Read with the kind's full name, so another group's kind of that name is
    never the one read."""
    group, kind, ns, name = key(doc)
    args = ["get", f"{kind}.{group}" if group else kind, name, "--ignore-not-found", "-o", "json"] + (["-n", ns] if ns else [])
    out = c.run(*args, check=False)
    if out.returncode != 0:
        if "the server doesn't have a resource type" in out.stderr and group and not served(c, group, kind):
            return None                                 # a CR whose CRD is not there yet: not there either
        raise Stop(f"cannot read {label(key(doc))}: {out.stderr.strip()[:300]}")
    return json.loads(out.stdout) if out.stdout.strip() else None


def served(c: Cluster, group: str, kind: str) -> bool:
    """Whether a CRD of this group and kind is there: the one case where "no resource type" means the object is absent. Any other
    case of that answer is the API server's moment, never an absence (a rollback would otherwise skip an object it made)."""
    crds = c.json("get", "customresourcedefinitions.apiextensions.k8s.io")["items"]
    return any(d["spec"]["group"] == group and d["spec"]["names"]["kind"] == kind for d in crds)


# --------------------------------------------------------------------------------------------------------------- commands

def survey(c: Cluster, r: Receipts, docs: list[dict]) -> tuple[list[tuple[dict, dict | None]], list[str]]:
    """Each object with its live state, and every one that is there without this install's receipt."""
    found, foreign = [], []
    for d in docs:
        obj = live(c, d)
        if obj is not None and obj["metadata"]["uid"] != r.uid(key(d)):
            foreign.append(f"{label(key(d))} (uid {obj['metadata']['uid']}, receipt {r.uid(key(d)) or 'none'})")
        found.append((d, obj))
    return found, foreign


def preflight(c: Cluster, a: argparse.Namespace) -> list[tuple[dict, dict | None]]:
    c.guard()
    r = Receipts(c.scope)
    found, foreign = survey(c, r, plan(getattr(a, "environment", None), getattr(a, "without_netpol", False), c.target))
    if foreign:
        raise Stop("these are there and this install did not create them; nothing done:\n  " + "\n  ".join(foreign))
    say(f"{sum(o is None for _, o in found)} object(s) to create, {sum(o is not None for _, o in found)} of this install's to update; "
        f"receipts in {r.dir}")
    return found


def requests_mi(docs: Iterable[dict]) -> int:
    """The memory requests of these workloads, in Mi (each container's; the init containers run before, not beside)."""
    total = 0
    for d in docs:
        if d["kind"] in ("Deployment", "StatefulSet"):
            for ctr in d["spec"]["template"]["spec"]["containers"]:
                mem = ctr.get("resources", {}).get("requests", {}).get("memory", "0Mi")
                total += int(mem.removesuffix("Mi")) if mem.endswith("Mi") else int(mem.removesuffix("Gi")) * 1024
    return total


def crc_headroom(c: Cluster, needs: int) -> None:
    """crc-guard.py headroom on the cluster this run is pinned to (its oc calls take this run's context and server): stop unless
    the node's request headroom less `needs` Mi stays at or above the stop line."""
    guard = subprocess.run([sys.executable, str(HERE / "crc-guard.py"), "headroom", "--needs", str(needs)],
                           env={**os.environ, "CMAPI_OC": shlex.join(c.base)})
    if guard.returncode != 0:
        raise Stop(f"crc-guard.py headroom refused {needs} Mi of requests (the stop line is {STOP_LINE_MI} Mi): nothing done")


def install(c: Cluster, a: argparse.Namespace) -> None:
    found = preflight(c, a)
    if c.target == "crc":
        # Every workload of the install, the ones there already included: an update rolls a Deployment out with its new pod
        # started before the old one stops ("Max Surge ... The absolute number is calculated from the percentage by rounding
        # up. The default value is 25%", kubernetes.io, Deployments; Core's Deployments set no strategy, so one pod of one), and for
        # that while the node holds both pods' requests.
        crc_headroom(c, requests_mi(d for d, _ in found))
    top(c, "before the install")
    r = Receipts(c.scope)
    for d, obj in found:
        k = key(d)
        if obj is None:
            created = c.run("create", "-f", "-", "-o", "json", stdin=json.dumps(d))
            r.record(k, json.loads(created.stdout)["metadata"]["uid"])
            say(f"created {label(k)}")
            if d["kind"] == "CustomResourceDefinition":
                established(c, d["metadata"]["name"])
        else:
            # Ours (its receipt holds the live uid), so taking over every field of the file is right: --force-conflicts. The uid
            # checked goes with it: if another object was made at that name since, the API server refuses the apply ("metadata.uid:
            # ... field is immutable").
            update = {**d, "metadata": {**d["metadata"], "uid": obj["metadata"]["uid"]}}
            c.run("apply", "--server-side", f"--field-manager={FIELD_MANAGER}", "--force-conflicts", "-f", "-",
                  stdin=json.dumps(update))
            say(f"updated {label(k)}")
    if a.without_netpol:
        # This install's own NetworkPolicies from an earlier run with them go too: on Podman's kind they stop the pods' DNS.
        cache: dict[str, Any] = {"docs": [d for d, _ in found]}
        left: list[str] = []
        for d in docs_of(MANIFESTS / "bootstrap/20-argocd/argocd-core.yaml"):
            if d["kind"] == "NetworkPolicy":
                cache["docs"].append(d)
                delete_recorded(c, r, d, cache, left)
        if left:
            raise Stop("NetworkPolicies of Core that are not this install's are there: " + "; ".join(left))
    for kind, name in WORKLOADS:
        c.run("rollout", "status", f"{kind}/{name}", "-n", NAMESPACE, "--timeout=300s")
    say("Argo CD Core is rolled out: " + ", ".join(n for _, n in WORKLOADS))
    top(c, "after the install")


def established(c: Cluster, crd: str, seconds: int = 60) -> None:
    """Waits for a new CRD to be served. Not `kubectl wait --for=condition=Established` alone: on a CRD the API server has not
    given conditions yet, it fails at once (kubectl 1.37.1, measured: ".status.conditions accessor error: <nil> is of the type
    <nil>") instead of waiting."""
    deadline = time.monotonic() + seconds
    while True:
        conditions = c.json("get", "crd", crd).get("status", {}).get("conditions") or []
        if any(x.get("type") == "Established" and x.get("status") == "True" for x in conditions):
            return
        if time.monotonic() > deadline:
            raise Stop(f"CRD {crd} is not Established after {seconds} s")
        time.sleep(1)


# Argo CD's own finalizers on an Application, each also with a "/<policy or stage>" suffix (v3.5.9,
# pkg/apis/application/v1alpha1/application_defaults.go: ResourcesFinalizerName, PreDeleteFinalizerName, PostDeleteFinalizerName).
# While one is there, deleting the Application deletes what it delivered or runs its hooks. Any other finalizer is another
# controller's, and stays.
ARGO_APP_FINALIZERS = ("resources-finalizer.argocd.argoproj.io", "pre-delete-finalizer.argocd.argoproj.io",
                       "post-delete-finalizer.argocd.argoproj.io")
# The label of Argo CD's repository and cluster credentials ("Repository details are stored in secrets", declarative-setup.md).
SECRET_TYPE = "argocd.argoproj.io/secret-type"
# The reasons the API server gives a failed request (k8s.io/apimachinery, metav1.StatusReason), which kubectl prints as
# "Error from server (<reason>): ...". A failed Secret write shows one of these and nothing else of kubectl's stderr: the rest can
# quote the request, and a reason read from that text with a pattern would be the text's to choose.
STATUS_REASONS = ("AlreadyExists", "BadRequest", "Conflict", "Expired", "Forbidden", "Gone", "InternalError", "Invalid",
                  "MethodNotAllowed", "NotAcceptable", "NotFound", "RequestEntityTooLarge", "ServerTimeout",
                  "ServiceUnavailable", "Timeout", "TooManyRequests", "Unauthorized", "UnsupportedMediaType")


def argo_items(c: Cluster, resource: str) -> list[dict]:
    """The objects of one of Argo CD's kinds in the namespace; none when its CRD or the namespace is not there."""
    if not c.run("get", "crd", resource, "--ignore-not-found", "-o", "name").stdout.strip():
        return []
    if not c.run("get", "namespace", NAMESPACE, "--ignore-not-found", "-o", "name").stdout.strip():
        return []
    return c.json("get", resource, "-n", NAMESPACE)["items"]


def delete_exactly(c: Cluster, k: tuple[str, str, str, str], uid: str, cache: dict[str, Any], propagation: str | None = None,
                   version: str | None = None) -> None:
    """A delete the API server refuses (409) unless the object at that name still has this uid, and, given one, this
    resourceVersion: then nothing written to it since it was read (a finalizer put back) can ride along with the delete."""
    preconditions = {"uid": uid, **({"resourceVersion": version} if version else {})}
    body: dict[str, Any] = {"apiVersion": "meta.k8s.io/v1", "kind": "DeleteOptions", "preconditions": preconditions}
    if propagation:
        body["propagationPolicy"] = propagation
    out = c.run("delete", "--raw", api_path(c, k, cache), "-f", "-", stdin=json.dumps(body), check=False)
    if out.returncode != 0:
        raise Stop(f"{label(k)} was not deleted: it changed since it was read, or the delete failed ({out.stderr.strip()[:200]}); "
                   "it is left as it is: run the rollback again")


def rollback_docs() -> list[dict]:
    """Every object any install of this file could have made: the environment's too, whatever --environment the install had, and
    the repository credential that repo-credential creates with its own receipt."""
    docs = plan(None, False)
    envs = sorted(p for p in (MANIFESTS / "bootstrap").iterdir() if p.is_dir() and not p.name[0].isdigit())
    docs += [d for e in envs for f in sorted(e.glob("*.yaml")) for d in docs_of(f)]
    docs.append({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": REPO_SECRET, "namespace": NAMESPACE}})
    return docs


def not_this_installs(c: Cluster, r: Receipts, docs: list[dict]) -> list[str]:
    """What a rollback would delete, or take with the namespace, that this install did not create: an object of the plan whose live
    uid is not its receipt's, and, in the namespace, an ApplicationSet, an AppProject or an Argo CD credential (a Secret labelled
    argocd.argoproj.io/secret-type) that the plan does not name or whose receipt does not hold its uid: another party's use of
    this Argo CD. Applications are rollback's own rule. Reads only; never a Secret's data."""
    _, foreign = survey(c, r, docs)
    planned = {key(d) for d in docs}
    for resource in ("applicationsets.argoproj.io", "appprojects.argoproj.io"):
        for obj in argo_items(c, resource):
            k = key(obj)
            if k not in planned and r.uid(k) != obj["metadata"]["uid"]:
                foreign.append(f"{label(k)} (uid {obj['metadata']['uid']}, not in this install's files)")
    if c.run("get", "namespace", NAMESPACE, "--ignore-not-found", "-o", "name").stdout.strip():
        rows = c.run("get", "secrets", "-n", NAMESPACE, "-l", SECRET_TYPE,
                     "-o", 'jsonpath={range .items[*]}{.metadata.name}{" "}{.metadata.uid}{"\\n"}{end}').stdout.split("\n")
        for name, uid in (row.split() for row in rows if row.strip()):
            k = ("", "Secret", NAMESPACE, name)
            if k not in planned and r.uid(k) != uid:
                foreign.append(f"{label(k)} (uid {uid}, an Argo CD credential this tooling did not create)")
    return foreign


def orphan_applications(c: Cluster, r: Receipts) -> None:
    """Deletes this install's ApplicationSets and their Applications, and nothing they delivered. Every check comes before the
    first write: each ApplicationSet must be this install's (its receipt holds its uid), and each Application owned by one of them
    (its controller owner reference holds that ApplicationSet's uid) or receipted by an earlier run of this that stopped part-way;
    anything else stops it. Each Application's uid is then receipted, so a run stopped after the ApplicationSets are gone (the
    garbage collector then drops their children's owner references) can be run again. Then each ApplicationSet is deleted with
    propagationPolicy Orphan, which leaves its Applications, and each Application with Argo CD's own finalizers removed first, so
    that its resources finalizer never runs ("when the Application is deleted, all of its deployed resources will also be
    deleted", Argo CD v3.5.9, applicationset/Application-Deletion.md); another controller's finalizer stays. Each write names what
    it checked: the finalizers' patch as a JSON-patch test of the uid and the finalizers read, and the Application's delete as
    preconditions on the uid and the resourceVersion the patch left, so a finalizer put back in between makes the delete fail
    (409) and the Application stay. An Application already being deleted gets no delete: once Argo CD's finalizers are gone it
    goes by itself."""
    sets = argo_items(c, "applicationsets.argoproj.io")
    apps = argo_items(c, "applications.argoproj.io")
    ours = {s["metadata"]["uid"] for s in sets if r.uid(key(s)) == s["metadata"]["uid"]}
    foreign = [f"{label(key(s))} (uid {s['metadata']['uid']}, receipt {r.uid(key(s)) or 'none'})" for s in sets
               if s["metadata"]["uid"] not in ours]
    for app in apps:
        meta = app["metadata"]
        owned = any(ref.get("controller") is True and ref.get("kind") == "ApplicationSet" and ref.get("uid") in ours
                    for ref in meta.get("ownerReferences") or [])
        if not owned and r.uid(key(app)) != meta["uid"]:
            foreign.append(f"{label(key(app))} (uid {meta['uid']}, no ApplicationSet of this install owns it)")
    if foreign:
        raise Stop("--orphan-applications deletes only this install's ApplicationSets and their Applications, and these are not; "
                   "nothing done:\n  " + "\n  ".join(foreign))
    for app in apps:
        r.record(key(app), app["metadata"]["uid"])
    cache: dict[str, Any] = {"docs": sets + apps}
    for s in sets:
        name = s["metadata"]["name"]
        delete_exactly(c, key(s), s["metadata"]["uid"], cache, propagation="Orphan")
        c.run("wait", "--for=delete", f"applicationsets.argoproj.io/{name}", "-n", NAMESPACE, "--timeout=120s")
        say(f"deleted ApplicationSet {name} with its Applications orphaned")
    for app in apps:
        now = live(c, app)
        if now is None:
            continue
        meta, name = now["metadata"], now["metadata"]["name"]
        if meta["uid"] != app["metadata"]["uid"]:
            raise Stop(f"Application {name} was replaced (uid {meta['uid']}, receipt {app['metadata']['uid']}): left as it is")
        finalizers = meta.get("finalizers") or []
        keep = [f for f in finalizers if f.split("/", 1)[0] not in ARGO_APP_FINALIZERS]
        if keep != finalizers:
            patch = [{"op": "test", "path": "/metadata/uid", "value": meta["uid"]},
                     {"op": "test", "path": "/metadata/finalizers", "value": finalizers},
                     {"op": "replace", "path": "/metadata/finalizers", "value": keep}]
            patched = c.run("patch", "applications.argoproj.io", name, "-n", NAMESPACE, "--type=json", "-p", json.dumps(patch),
                            "-o", "json")
            meta = json.loads(patched.stdout)["metadata"]
        kept = f" (kept another controller's: {', '.join(keep)})" if keep else ""
        if meta.get("deletionTimestamp"):
            say(f"Application {name} was already being deleted; without Argo CD's finalizers it goes by itself, and what it "
                f"delivered stays{kept}")
            continue
        delete_exactly(c, key(now), meta["uid"], cache, propagation="Orphan", version=meta["resourceVersion"])
        say(f"deleted Application {name} without Argo CD's finalizers: what it delivered stays{kept}")


def rollback(c: Cluster, a: argparse.Namespace) -> None:
    if not a.yes:
        raise Stop("nothing done: pass --yes")
    c.guard()
    r = Receipts(c.scope)
    docs = rollback_docs()
    # Before the first write: it starts only when nothing of its files is someone else's and no one else uses this Argo CD
    # (install's rule, the other way round), so it never stops half-way on what it could have seen.
    foreign = not_this_installs(c, r, docs)
    if foreign:
        raise Stop("these are there and this install did not create them; a rollback would take Argo CD away from under them. "
                   "Nothing done:\n  " + "\n  ".join(foreign))
    apps = argo_items(c, "applications.argoproj.io")
    if apps and not a.orphan_applications:
        names = ", ".join(x["metadata"]["name"] for x in apps)
        raise Stop(f"{len(apps)} Application(s) still deliver namespaces ({names}); deleting one deletes its namespace once "
                   "approved. Delete each namespace through a cmapi delete request first, or pass --orphan-applications to "
                   "leave every namespace and object they delivered as it is. Nothing done")
    if a.orphan_applications:
        orphan_applications(c, r)
    cache: dict[str, Any] = {"docs": docs}
    left: list[str] = []
    # Reverse order: the environment's objects, Core, the reader's Role, the controller's role, then the policy. The CRDs and the
    # namespace are kept (below).
    ordered = [d for d in reversed(docs) if d["kind"] not in ("CustomResourceDefinition", "Namespace")]
    workloads_gone = False
    for d in ordered:
        if d["kind"] in ("ClusterRoleBinding", "ClusterRole") and not workloads_gone:
            # Core is deleted by now: its pods go before the controller's role and the policy, so the controller never runs
            # without its containment (the policy is deleted last of the three).
            c.run("wait", "--for=delete", "pod", "-l", "app.kubernetes.io/part-of=argocd", "-n", NAMESPACE, "--timeout=180s",
                  check=False)
            workloads_gone = True
        delete_recorded(c, r, d, cache, left)
    kept = keep_parents(c, docs, left)
    if kept:
        say("kept, never deleted by a rollback; a person checks each and deletes it:\n  " + "\n  ".join(kept))
    if left:
        raise Stop("rollback incomplete; left as they are:\n  " + "\n  ".join(left))
    say("rollback done: every object of this install is gone, but the namespace and the CRDs kept above")


def keep_parents(c: Cluster, docs: list[dict], left: list[str]) -> list[str]:
    """The namespace and the three CRDs stay, whatever their receipts say: deleting a namespace deletes everything in it, and
    deleting a CRD deletes every object of it in every namespace, and no receipt covers those; the receipts name this install's
    own objects, never what was put beside them, and a check made before the delete cannot hold until it lands. crc-rollback.sh
    (#1038) keeps cmapi-imports and cmapi-system for the same reason. Each is named with the command that checks it and the one
    that deletes it, exactly as this run reaches the cluster; an Argo CD object still there anywhere is in `left`."""
    kept = []
    for d in docs:
        if d["kind"] not in ("Namespace", "CustomResourceDefinition") or live(c, d) is None:
            continue
        name = d["metadata"]["name"]
        if d["kind"] == "Namespace":
            look, delete = ["get", "all,configmaps,secrets,serviceaccounts,rolebindings", "-n", name], ["delete", "namespace", name]
        else:
            remaining = sorted(f"{x['metadata'].get('namespace', '')}/{x['metadata']['name']}"
                               for x in c.json("get", name, "--all-namespaces")["items"])
            if remaining:
                left.append(f"{len(remaining)} {name} object(s) remain, which no rollback deletes: {', '.join(remaining)}")
            look, delete = ["get", name, "--all-namespaces"], ["delete", "customresourcedefinition", name]
        kept.append(f"{label(key(d))}: check {shlex.join([*c.base, *look])}; then {shlex.join([*c.base, *delete])}")
    return kept


def delete_recorded(c: Cluster, r: Receipts, d: dict, cache: dict[str, Any], left: list[str]) -> bool:
    """Deletes the object when its live uid is its receipt's, with that uid and the live resourceVersion as preconditions. True when
    it is gone (or was never there); False, with the reason in `left`, when it is left."""
    k = key(d)
    obj = live(c, d)
    if obj is None:
        return True
    uid, version = obj["metadata"]["uid"], obj["metadata"]["resourceVersion"]
    if uid != r.uid(k):
        left.append(f"{label(k)}: not this install's (uid {uid}, receipt {r.uid(k) or 'none'}); check it and delete it by hand")
        return False
    options: dict[str, Any] = {"apiVersion": "meta.k8s.io/v1", "kind": "DeleteOptions",
                               "preconditions": {"uid": uid, "resourceVersion": version}}
    if d["kind"] == "ApplicationSet":
        # Orphan: an Application it generated after the check above stays, and keeps its namespace, instead of going with it.
        options["propagationPolicy"] = "Orphan"
    body = json.dumps(options)
    # The answer of a delete is the object, which for a Secret holds its data: never printed.
    out = c.run("delete", "--raw", api_path(c, k, cache), "-f", "-", stdin=body, check=False)
    if out.returncode != 0:
        left.append(f"{label(k)}: changed since it was read, or its delete failed: {out.stderr.strip()[:200]}")
        return False
    if d["kind"] in ("Namespace", "CustomResourceDefinition"):
        # Finalizers keep these a while (a namespace's contents, a CRD's stored objects): the rollback ends when they are gone.
        resource = f"{d['kind']}.{k[0]}" if k[0] else d["kind"]
        gone = c.run("wait", "--for=delete", f"{resource}/{k[3]}", "--timeout=300s", check=False)
        if gone.returncode != 0 and "not found" not in gone.stderr:
            left.append(f"{label(k)}: deleted, and still there after 300 s")
            return False
    say(f"deleted {label(k)}")
    return True


# --------------------------------------------------------------------------------------------------------------- repository

REPO_SECRET = "cmapi-cluster-configs-repo"


def repo_credential(c: Cluster, a: argparse.Namespace) -> None:
    """Argo CD's read of the configuration repository: Secret cmapi-cluster-configs-repo, labelled
    argocd.argoproj.io/secret-type=repository ("Repository details are stored in secrets", Argo CD v3.5.9,
    operator-manual/declarative-setup.md, "Repositories"), holding a read-only deploy key. The key is read from a file the operator
    names and goes to the API server inside the request body on stdin: never an argument, an environment variable or a line of
    output, and a failed write shows only the API server's reason (Invalid, Conflict, ...), never kubectl's words, which can quote
    the request. Refused: a key with a passphrase (Argo CD has no way to give one), a key that is not ed25519, a repository URL other
    than the ApplicationSet's, for github.com an argocd-ssh-known-hosts-cm that is not the reviewed file's word for word (one more
    key, a wildcard or a hashed host line would decide which server Argo CD trusts as GitHub: "In order for Argo CD to connect via
    SSH the public key(s) for each repository server must be pre-configured", the same page) or a reviewed file that lacks a key
    GitHub publishes (api.github.com/meta: a rotation to review into the file first), and a Secret of that name this tooling did
    not create. An update names the uid it checked, so it cannot land on another Secret made at that name since."""
    c.guard()
    appset = next(d for d in docs_of(MANIFESTS / "bootstrap/crc/60-applicationset.yaml") if d["kind"] == "ApplicationSet")
    url = a.url or appset["spec"]["generators"][0]["git"]["repoURL"]
    if c.target == "crc" and url != appset["spec"]["generators"][0]["git"]["repoURL"]:
        raise Stop(f"{url} is not the repository CRC's ApplicationSet reads: nothing done")
    m = re.fullmatch(r"git@([A-Za-z0-9.-]+):[A-Za-z0-9._/-]+\.git", url)
    if not m:
        raise Stop(f"{url} is not an SSH repository URL of the form git@host:owner/repo.git")
    host = m.group(1)
    key_file = Path(a.key_file).expanduser()
    public = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", str(key_file)], capture_output=True, text=True)
    if public.returncode != 0:
        raise Stop(f"{key_file} is not a private key without a passphrase: {public.stderr.strip()[:200]}")
    if not public.stdout.startswith("ssh-ed25519 "):
        raise Stop(f"{key_file} is a {public.stdout.split()[0]} key, not ed25519 (docs/19's rule for cmapi's keys)")
    fingerprint = subprocess.run(["ssh-keygen", "-lf", "-"], input=public.stdout, capture_output=True, text=True).stdout.split()[1]
    if host == "github.com":
        name, core = "argocd-ssh-known-hosts-cm", MANIFESTS / "bootstrap/20-argocd/argocd-core.yaml"
        reviewed = next(d["data"]["ssh_known_hosts"] for d in docs_of(core)
                        if d["kind"] == "ConfigMap" and d["metadata"]["name"] == name)
        installed = c.json("get", "configmap", name, "-n", NAMESPACE)["data"]["ssh_known_hosts"]
        if installed != reviewed:
            raise Stop(f"{name} in {NAMESPACE} is not the reviewed file's ({core.relative_to(HERE.parent)}): a key added, changed or "
                       f"removed there decides which server Argo CD trusts as {host}. Install the file again, or review the change "
                       "into it first; nothing done")
        with urllib.request.urlopen("https://api.github.com/meta", timeout=30) as r:          # TLS verified by default
            published = {line.split()[1] for line in json.load(r)["ssh_keys"]}
        pinned = {parts[2] for parts in (line.split() for line in reviewed.splitlines()) if len(parts) >= 3 and parts[0] == host}
        if published - pinned:
            raise Stop(f"the reviewed {name} lacks {len(published - pinned)} of the keys GitHub publishes for {host} "
                       "(api.github.com/meta): compare them with GitHub's published fingerprints, then review them into the file")
        say(f"{host}: {name} is the reviewed file's, and holds the {len(published)} keys GitHub publishes")
    secret = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
              "metadata": {"name": REPO_SECRET, "namespace": NAMESPACE,
                           "labels": {"argocd.argoproj.io/secret-type": "repository", "app.kubernetes.io/part-of": "cmapi"}},
              "data": {"type": base64.b64encode(b"git").decode(), "url": base64.b64encode(url.encode()).decode(),
                       "sshPrivateKey": base64.b64encode(key_file.read_bytes()).decode()}}
    r = Receipts(c.scope)
    k = key(secret)

    def write(*args: str) -> str:
        """kubectl with the Secret on stdin. On a failure its words are not shown: they can quote what was sent."""
        out = c.run(*args, "-f", "-", stdin=json.dumps(secret), check=False)
        if out.returncode != 0:
            reason = next((name for line in out.stderr.splitlines() for name in STATUS_REASONS
                           if line.startswith(f"Error from server ({name}):")), f"kubectl exit {out.returncode}")
            raise Stop(f"{args[0]} of Secret {REPO_SECRET} failed ({reason}); kubectl's message is not shown, since it can quote "
                       "the request")
        return out.stdout.strip()
    # The uid alone, never the Secret's data: what is there is read without its key.
    uid = c.run("get", "secret", REPO_SECRET, "-n", NAMESPACE, "--ignore-not-found", "-o", "jsonpath={.metadata.uid}").stdout.strip()
    if not uid:
        r.record(k, write("create", "-o", "jsonpath={.metadata.uid}"))
        say(f"created Secret {REPO_SECRET} in {NAMESPACE} for {url}, deploy key {fingerprint}")
    elif uid == r.uid(k):
        secret["metadata"]["uid"] = uid                # "metadata.uid: ... field is immutable" if another Secret is there now
        write("apply", "--server-side", f"--field-manager={FIELD_MANAGER}", "--force-conflicts", "-o", "name")
        say(f"replaced the key of Secret {REPO_SECRET} for {url}: deploy key {fingerprint}")
    else:
        raise Stop(f"Secret {REPO_SECRET} in {NAMESPACE} is there and this tooling did not create it: nothing done")


# --------------------------------------------------------------------------------------------------------------- top

def _metrics(text: str, name: str) -> dict[tuple[str, ...], float]:
    """Prometheus text format: the samples of one metric, keyed by their (namespace, pod) labels, or () for a node's."""
    out: dict[tuple[str, ...], float] = {}
    for line in text.splitlines():
        if not line.startswith(name):
            continue
        m = re.match(r'^(\w+)(?:\{([^}]*)\})? (\S+)', line)
        if not m or m.group(1) != name:
            continue
        labels = dict(re.findall(r'(\w+)="([^"]*)"', m.group(2) or ""))
        k = (labels["namespace"], labels["pod"]) if "pod" in labels else ()
        out[k] = out.get(k, 0.0) + float(m.group(3))
    return out


def top(c: Cluster, when: str) -> None:
    """kubectl top / oc adm top when the cluster serves the Metrics API; otherwise the kubelet's own resource metrics through the
    API server, which is what metrics-server reads ("Metrics Server collects resource metrics from Kubelets",
    kubernetes-sigs/metrics-server README), with CPU as the rate between two samples 15 s apart."""
    has_api = c.run("get", "--raw", "/apis/metrics.k8s.io/v1beta1/nodes", check=False).returncode == 0
    if has_api:
        cmd = ("adm", "top") if c.target == "crc" else ("top",)
        say(f"top ({when}, Metrics API):\n" + c.run(*cmd, "node").stdout.rstrip())
        pods = c.run(*cmd, "pod", "-n", NAMESPACE, check=False)
        if pods.returncode == 0:
            say(f"top pods in {NAMESPACE} ({when}):\n" + pods.stdout.rstrip())
        return
    for node in c.json("get", "nodes")["items"]:
        name = node["metadata"]["name"]
        path = f"/api/v1/nodes/{name}/proxy/metrics/resource"
        t1, s1 = time.time(), c.run("get", "--raw", path).stdout
        time.sleep(15)
        t2, s2 = time.time(), c.run("get", "--raw", path).stdout
        cpu1, cpu2 = _metrics(s1, "node_cpu_usage_seconds_total"), _metrics(s2, "node_cpu_usage_seconds_total")
        mem = _metrics(s2, "node_memory_working_set_bytes")
        alloc = node["status"]["allocatable"]
        say(f"top ({when}, kubelet /metrics/resource, no Metrics API on this cluster): node {name} "
            f"cpu {round((cpu2[()] - cpu1[()]) / (t2 - t1) * 1000)}m of {alloc['cpu']}, "
            f"memory working set {round(mem[()] / 2**20)}Mi of {round(int(alloc['memory'].removesuffix('Ki')) / 1024)}Mi")
        pc1, pc2 = _metrics(s1, "container_cpu_usage_seconds_total"), _metrics(s2, "container_cpu_usage_seconds_total")
        pm = _metrics(s2, "container_memory_working_set_bytes")
        for (ns, pod), b in sorted(pm.items()):
            if ns == NAMESPACE:
                rate = (pc2.get((ns, pod), 0) - pc1.get((ns, pod), 0)) / (t2 - t1) * 1000
                say(f"  pod {pod}: cpu {round(rate)}m, memory working set {round(b / 2**20, 1)}Mi")
    described = c.run("describe", "node").stdout
    alloc = re.search(r"Allocated resources:.*?\n\s+cpu\s+(\S+ \S+).*?\n\s+memory\s+(\S+ \S+)", described, re.S)
    if alloc:
        say(f"requests on the node ({when}): cpu {alloc.group(1)}, memory {alloc.group(2)}")


# --------------------------------------------------------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--target", choices=("kind", "crc"), required=True)
    p.add_argument("--context", default="kind-cmapi-test", help="kind only (default kind-cmapi-test)")
    p.add_argument("--kubeconfig", help="kind only")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("preflight")
    i = sub.add_parser("install")
    i.add_argument("--environment", choices=("crc",))
    i.add_argument("--without-netpol", action="store_true")
    sub.add_parser("top")
    rc = sub.add_parser("repo-credential")
    rc.add_argument("--key-file", required=True, help="the read-only deploy key's private half (ed25519, no passphrase)")
    rc.add_argument("--url", help="kind only: another SSH repository URL than CRC's ApplicationSet reads")
    rb = sub.add_parser("rollback")
    rb.add_argument("--yes", action="store_true")
    rb.add_argument("--orphan-applications", action="store_true")
    a = p.parse_args(argv)
    if a.target == "crc" and getattr(a, "without_netpol", False):
        p.error("--without-netpol is for Podman's kind only: CRC keeps Core's NetworkPolicies")
    if getattr(a, "environment", None) == "crc" and a.target != "crc":
        p.error("--environment crc installs CRC's AppProject and ApplicationSet: with --target crc only")
    try:
        c = Cluster(a)
        if a.cmd == "preflight":
            preflight(c, a)
        elif a.cmd == "install":
            install(c, a)
        elif a.cmd == "top":
            c.guard()
            top(c, "now")
        elif a.cmd == "repo-credential":
            repo_credential(c, a)
        else:
            rollback(c, a)
    except Stop as exc:
        print(f"argocd-bootstrap: STOP: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
