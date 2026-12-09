#!/usr/bin/env python3
"""deploy/tests/argocd-vendor-test.py [--write] [--upstream FILE]: Argo CD Core as cmapi installs it (#64), checked against upstream.

deploy/manifests/bootstrap/20-argocd/argocd-core.yaml is upstream's manifests/core-install.yaml of Argo CD v3.5.9, fetched at the
release's commit and checked by SHA-256, with the changes below and nothing else. This test applies the same changes to the
upstream file and compares the result object by object with the file in the tree, so a hand edit that is not one of the listed
changes fails here, and so does a changed upstream file. --write regenerates the file from upstream (the only way it is written).
--upstream reads a local copy instead of downloading; its SHA-256 is checked all the same.

The changes, each for a reason the deployment design names (docs/reviews/2026-11-05-deployment-design.md, D2):
  1. The three CRDs are left out: deploy/argocd-bootstrap.py creates them from the same verified file, server-side or by create,
     since a client-side apply of the ApplicationSet CRD fails ("metadata.annotations: Too long", measured in the design).
  2. Upstream's ClusterRole and ClusterRoleBinding argocd-application-controller (`*` on `*`, bound to namespace argocd) are left
     out: 30-containment/ holds the narrowed role, bound to namespace cmapi-argocd (#65).
  3. Every namespaced object names namespace cmapi-argocd, as `kubectl apply -n` would.
  4. Each image is pinned by digest (the Argo CD image's cosign signature verified, out-64 research), and pulled IfNotPresent: a
     digest never changes, and Always would make every pod start depend on the registry answering.
  5. Redis's fixed runAsUser 999 is removed: OpenShift's restricted-v2 assigns a UID from the namespace's range and refuses a
     fixed one outside it; the image runs under an arbitrary UID (measured in the design, logs/arb-uid.log).
  6. Requests and limits on every container (upstream sets none): the design's numbers, above each measured idle working set.
  7. argocd-cm: resource.respectRBAC strict, and resource.inclusions naming only the kinds cmapi renders, so the controller
     neither lists nor watches any other kind (on CRC, 277 listable kinds, most of them other projects').
Exit 0 when the tree matches, 1 when it does not, 2 on a bad download."""
from __future__ import annotations

import argparse
import copy
import hashlib
import sys
import time
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
TARGET = ROOT / "deploy/manifests/bootstrap/20-argocd/argocd-core.yaml"
VERSION = "v3.5.9"
COMMIT = "70204ad7508c42758f196a6fdbf81e6e798ad51a"          # refs/tags/v3.5.9, read with the GitHub API on 2026-12-09
URL = f"https://raw.githubusercontent.com/argoproj/argo-cd/{COMMIT}/manifests/core-install.yaml"
SHA256 = "6eb366a0a0719a82ea084e382ce09ac67be53da3c3190c2ede8f82e4102e87d6"
NAMESPACE = "cmapi-argocd"
# The multi-architecture index digests, read with skopeo on 2026-12-09. The Argo CD one carries a cosign signature from
# argoproj/argo-cd's release workflow at COMMIT; redis is upstream's pin, the Docker official image mirrored on public.ecr.aws.
IMAGES = {
    f"quay.io/argoproj/argocd:{VERSION}":
        f"quay.io/argoproj/argocd:{VERSION}@sha256:3b7416d6a448f3cb9c445fb72f90b4f76be204f4541cd146115e53c8534a8d5a",
    "public.ecr.aws/docker/library/redis:8.2.3-alpine":
        "public.ecr.aws/docker/library/redis:8.2.3-alpine@sha256:08ad0b1d280850169a790dba1393ff7a90aef951fc19632cf4d3ce4f78e679ba",
}
# Memory as the design decided (D2, Opus's figures), each above the working set measured on kind with 30 Applications (controller
# 89.8 Mi, ApplicationSet controller 39.1 Mi, repo-server 29.2 Mi, Redis 4.8 Mi; docs/reviews/2026-12-09-issue-64-argocd-kind).
# CPU requests at or above the highest 15-second rate measured there (controller 27m, ApplicationSet controller 50m while it made 30
# Applications and 0 to 9m otherwise, Redis 0 to 28m, repo-server 0 to 5m), and no CPU limit: a limit throttles a sync and buys
# nothing on a node whose scarce resource is memory (CRC: the 2 GiB stop line).
RESOURCES = {
    "argocd-application-controller": {"requests": {"cpu": "50m", "memory": "128Mi"}, "limits": {"memory": "512Mi"}},
    "argocd-repo-server": {"requests": {"cpu": "10m", "memory": "64Mi"}, "limits": {"memory": "256Mi"}},
    "argocd-applicationset-controller": {"requests": {"cpu": "25m", "memory": "48Mi"}, "limits": {"memory": "128Mi"}},
    "argocd-redis": {"requests": {"cpu": "25m", "memory": "16Mi"}, "limits": {"memory": "64Mi"}},
}
# The kinds cmapi writes to a namespace's folder (cmapi/src/cmapi/core/render/manifests.py, WRITTEN_KINDS), by API group.
# cmapi/tests/service/test_argocd_bootstrap_64.py holds this list equal to WRITTEN_KINDS and to the narrowed ClusterRole.
INCLUSIONS = [
    {"apiGroups": [""], "kinds": ["Namespace", "ResourceQuota", "LimitRange", "ServiceAccount"]},
    {"apiGroups": ["rbac.authorization.k8s.io"], "kinds": ["RoleBinding"]},
]
DROPPED = {("ClusterRole", "argocd-application-controller"), ("ClusterRoleBinding", "argocd-application-controller")}
CLUSTER_SCOPED = {"CustomResourceDefinition", "ClusterRole", "ClusterRoleBinding"}

HEADER = f"""\
# Argo CD Core {VERSION} for cmapi (#64), in namespace {NAMESPACE}: upstream's manifests/core-install.yaml at commit
# {COMMIT}, SHA-256 {SHA256},
# with the changes listed in deploy/tests/argocd-vendor-test.py and nothing else. Generated by that script (--write); edit the
# script, never this file. The CRDs come from the same file through deploy/argocd-bootstrap.py, and the controller's ClusterRole
# from 30-containment/.
"""


def fetch(url: str, attempts: int = 5) -> bytes:
    """The upstream file, tried again on a transient failure: raw.githubusercontent.com answers 503 now and then (#609)."""
    for n in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return r.read()
        except OSError as exc:
            if n == attempts:
                raise
            print(f"  retry {n}: {exc}", file=sys.stderr)
            time.sleep(2 * n)
    raise AssertionError("unreachable")


def upstream(path: str | None) -> list[dict]:
    raw = Path(path).read_bytes() if path else fetch(URL)
    got = hashlib.sha256(raw).hexdigest()
    if got != SHA256:
        print(f"ERROR: core-install.yaml has SHA-256 {got}, not {SHA256}", file=sys.stderr)
        sys.exit(2)
    return [d for d in yaml.safe_load_all(raw) if d]


def pod_spec(doc: dict) -> dict:
    return doc["spec"]["template"]["spec"]


def transform(docs: list[dict]) -> list[dict]:
    out = []
    for doc in docs:
        kind, name = doc["kind"], doc["metadata"]["name"]
        if kind == "CustomResourceDefinition" or (kind, name) in DROPPED:          # changes 1 and 2
            continue
        doc = copy.deepcopy(doc)
        if kind not in CLUSTER_SCOPED:
            doc["metadata"]["namespace"] = NAMESPACE                                 # change 3
        if kind in ("Deployment", "StatefulSet"):
            spec = pod_spec(doc)
            for c in spec.get("initContainers", []) + spec["containers"]:
                if c["image"] not in IMAGES:
                    raise SystemExit(f"ERROR: {kind}/{name} runs {c['image']}, which has no pinned digest here")
                c["image"] = IMAGES[c["image"]]                                       # change 4
                c["imagePullPolicy"] = "IfNotPresent"
                c["resources"] = copy.deepcopy(RESOURCES[name])                       # change 6
            if name == "argocd-redis":
                spec["securityContext"].pop("runAsUser")                              # change 5
        if kind == "ConfigMap" and name == "argocd-cm":
            data = doc.setdefault("data", {})
            data["resource.respectRBAC"] = "strict"                                   # change 7
            data["resource.inclusions"] = yaml.safe_dump(INCLUSIONS, sort_keys=False)
        out.append(doc)
    return out


class _Dumper(yaml.SafeDumper):
    """Multi-line strings as block literals, as upstream writes them, so the file reads like the YAML it came from."""


_Dumper.add_representer(str, lambda d, s: d.represent_scalar("tag:yaml.org,2002:str", s, style="|" if "\n" in s else None))


def dump(docs: list[dict]) -> str:
    return HEADER + "".join("---\n" + yaml.dump(d, Dumper=_Dumper, sort_keys=False, width=1000) for d in docs)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--write", action="store_true", help="regenerate the file in the tree from upstream")
    p.add_argument("--upstream", help="a local copy of core-install.yaml (its SHA-256 is checked)")
    a = p.parse_args()
    want = transform(upstream(a.upstream))
    if a.write:
        TARGET.write_text(dump(want))
        print(f"wrote {TARGET.relative_to(ROOT)}: {len(want)} objects")
        return 0
    have = [d for d in yaml.safe_load_all(TARGET.read_text()) if d]
    fails = 0
    keys = lambda ds: [(d["kind"], d["metadata"]["name"]) for d in ds]                  # noqa: E731
    if keys(have) != keys(want):
        print(f"  FAIL the objects differ: tree {keys(have)}, upstream with the changes {keys(want)}")
        fails += 1
    for h, w in zip(have, want):
        ok = h == w
        print(f"  {'ok  ' if ok else 'FAIL'} {h['kind']}/{h['metadata']['name']}")
        fails += not ok
    # The properties the changes exist for, asserted on the file itself, so a broken transform cannot pass by matching itself.
    for d in have:
        if d["kind"] in ("Deployment", "StatefulSet"):
            spec = pod_spec(d)
            for c in spec.get("initContainers", []) + spec["containers"]:
                pinned = "@sha256:" in c["image"] and c.get("resources", {}).get("limits", {}).get("memory")
                print(f"  {'ok  ' if pinned else 'FAIL'} {d['metadata']['name']}/{c['name']}: by digest, with a memory limit")
                fails += not pinned
            fixed = "runAsUser" in (spec.get("securityContext") or {})
            print(f"  {'FAIL' if fixed else 'ok  '} {d['metadata']['name']}: no fixed runAsUser")
            fails += fixed
        if d["kind"] in ("ClusterRole", "ClusterRoleBinding", "CustomResourceDefinition"):
            print(f"  FAIL {d['kind']}/{d['metadata']['name']} is cluster-scoped: the core file holds none")
            fails += 1
    print(f"{len(have)} objects, {fails} failure(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
