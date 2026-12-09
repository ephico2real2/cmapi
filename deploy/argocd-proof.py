#!/usr/bin/env python3
"""deploy/argocd-proof.py: one namespace delivered by cmapi's Argo CD, confirmed by cmapi's own read, then deleted (#64). Run with the
cmapi venv's python and PYTHONPATH=cmapi/src (it uses cmapi's renderer and the worker's read). Needs deploy/argocd-bootstrap.py's
install on the target first.

  --target crc run --ca FILE
      The whole request path on CRC, through cmapi's API and nothing else, for one namespace only, abc-argoproof-dev
      (CRC_PROOF_NAMESPACE, the one name the owner is shown; any other is refused): cmapi.requester submits a create, the approval rules
      decide it, the worker opens the pull request on GitHub, merges it, Argo CD syncs the folder, and the worker's read confirms
      it (request status synced, with its argocd events). Then a delete: submitted, approved by cmapi.approver-platform, merged;
      the Application waits on Delete=confirm with the namespace still there (request awaiting_prune); the deletion is approved
      in Argo CD (approve-delete's guards); the namespace goes, and the worker's read of its absence ends the request. Refuses any
      server but https://api.crc.testing:6443, and any front door or issuer but CRC's own. Passwords come from Secret
      cmapi-ldap-test-users and go to Keycloak on stdin only.

  --target kind run [--kubeconfig FILE] [--context kind-cmapi-test] [--namespace NAME] [--keep-fixture]
      The same delivery on kind, where cmapi has no Git host: the proof plays the request path. cmapi's renderer makes the folder
      from CRC's configuration, the proof merges it into a configuration repository served by `git daemon` inside the cluster to
      Argo CD only (namespace cmapi-argocd-proof: the measurement fixture the deployment design used, never a Git host for cmapi),
      and the ApplicationSet and AppProject are CRC's own files with exactly the repository URL and the cluster id swapped. Argo CD
      syncs, and the worker's own code confirms it as the worker would (core/sync.py ArgoCdSignal, not_synced, confirmed_by_read)
      with the reader's identity. Then the delete, held by Delete=confirm until approve-delete, and the worker's read of absence.
      Then the two accidents the design left unmeasured: namespace.yaml removed alone (Prune=confirm on the Namespace must hold it),
      and the ApplicationSet deleted (what its finalizer does); a folder holding a Deployment and another namespace's quota (Argo CD
      must create neither); and with --stages ...,scale, 30 namespaces at once. Removes everything it made, its fixture last.

  --target crc|kind approve-delete NAMESPACE [--request ID]
      An operator's confirmation of one namespace's deletion (the coordinator's ruling 1 in the deployment design): refuses unless
      the ApplicationSet of the cluster is there, the namespace's Application is deleting, and on CRC the request is a cmapi delete
      of this namespace on CRC that is awaiting_prune; names every other Application that is deleting (two deliberate deletes at
      once are allowed, each approved on its own request). Then annotates that Application, by the uid it inspected, with
      argocd.argoproj.io/deletion-approved, a time later than its deletion.

Each stage prints what it measured, with the time it took; `top` before and after (deploy/argocd-bootstrap.py top). Exits 1 on the
first stage that is not as it must be."""
from __future__ import annotations

import argparse
import base64
import contextlib
import datetime as dt
import importlib.util
import json
import os
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterator

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
_spec = importlib.util.spec_from_file_location("argocd_bootstrap", HERE / "argocd-bootstrap.py")
boot = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(boot)                                  # type: ignore[union-attr]
Stop, Cluster = boot.Stop, boot.Cluster

ARGO_NS = "cmapi-argocd"
FIXTURE_NS = "cmapi-argocd-proof"
FIXTURE_MARK = {"cmapi.net/proof": "argocd-64"}
FIXTURE_REPO = f"git://cmapi-git.{FIXTURE_NS}.svc.cluster.local/cluster-configs.git"
CRC_REPO = "git@github.com:ephico2real2/cmapi-cluster-configs.git"
# Where the CRC path sends the test users' passwords and their bearer tokens: CRC's own issuer and front door
# (environments/crc/20-config.yaml), and nowhere else; no option changes them.
CRC_API, CRC_KEYCLOAK = "https://cmapi.apps-crc.testing", "https://keycloak.apps-crc.testing"
APPLICATION_TEMPLATE = "cluster-configs-{clusterId}-{namespace}"   # what the worker must be configured with (#64)
DELETION_APPROVED = "argocd.argoproj.io/deletion-approved"
# The one namespace the CRC proof creates and deletes, through cmapi's API (#1079's review): named here so that the cluster-side effect
# of a CRC run is one name the owner can be shown, not whatever --namespace says. It follows the CRC proofs' abc-*-dev names
# (crc-proof.sh: abc-proof-plan-dev); its folder is clusters/CRC/namespaces/abc-argoproof-dev/ in the configuration repository.
CRC_PROOF_NAMESPACE = "abc-argoproof-dev"
T0 = time.monotonic()


def say(line: str) -> None:
    print(f"[{time.monotonic() - T0:6.0f}s] proof: {line}", flush=True)


def wait(what: str, check: Callable[[], Any], seconds: int, every: float = 5) -> Any:
    """Polls check() until it returns something true, and says how long that took; Stop after `seconds`."""
    start = time.monotonic()
    while True:
        got = check()
        if got:
            say(f"{what}: after {time.monotonic() - start:.0f} s")
            return got
        if time.monotonic() - start > seconds:
            raise Stop(f"{what}: not after {seconds} s")
        time.sleep(every)


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------------------------------------------- Argo CD reads

def application(c: Cluster, name: str) -> dict | None:
    out = c.run("get", "applications.argoproj.io", name, "-n", ARGO_NS, "--ignore-not-found", "-o", "json")
    return json.loads(out.stdout) if out.stdout.strip() else None


def app_state(app: dict | None) -> str:
    if app is None:
        return "absent"
    st = app.get("status") or {}
    deleting = " deleting" if app["metadata"].get("deletionTimestamp") else ""
    return (f"{(st.get('sync') or {}).get('status', '?')}/{(st.get('health') or {}).get('status', '?')} at "
            f"{((st.get('sync') or {}).get('revision') or '?')[:8]}{deleting}")


def namespace_phase(c: Cluster, ns: str) -> str | None:
    out = c.run("get", "namespace", ns, "--ignore-not-found", "-o", "jsonpath={.status.phase}")
    return out.stdout.strip() or None


def deleting_applications(c: Cluster) -> list[str]:
    items = c.json("get", "applications.argoproj.io", "-n", ARGO_NS)["items"]
    return sorted(a["metadata"]["name"] for a in items if a["metadata"].get("deletionTimestamp"))


def approve(c: Cluster, app: dict) -> str:
    """Writes argocd.argoproj.io/deletion-approved on this Application, by its uid (a merge patch carrying metadata.uid fails,
    "field is immutable", on any other object at that name), and returns the time written. Not earlier than the deletion: the
    controller confirms only an approval at or after it ("parsedVal.After(since) || parsedVal.Equal(since)", IsDeletionConfirmed,
    v3.5.9 types.go), so the time is the later of this machine's clock and the deletion's own time, and a clock behind the API
    server's can never write an approval the controller ignores (both RFC 3339 in UTC to the second, so they compare as text)."""
    meta = app["metadata"]
    stamp = max(utc_now(), meta["deletionTimestamp"])
    patch = {"metadata": {"uid": meta["uid"], "annotations": {DELETION_APPROVED: stamp}}}
    c.run("patch", "applications.argoproj.io", meta["name"], "-n", ARGO_NS, "--type=merge", "-p", json.dumps(patch), "-o", "name")
    return stamp


def approve_delete(c: Cluster, appset: str, app_name: str, request_check: Callable[[], str | None] | None = None) -> None:
    """The guards of the coordinator's ruling 1 (deployment design), then the annotation. request_check names why the cmapi request
    does not allow it, or None when it does (CRC, crc_delete_reason); kind has no cmapi request, and the proof's own record stands
    for it. Another Application deleting at the same time is named, not refused: "Refuse when more than one Application is deleting
    would also block two deliberate deletes requested at the same time, so it is not the rule ... It lists every other
    Application that is deleting" (ruling 1). The annotation is written by the uid inspected here: a merge patch that carries
    metadata.uid fails ("metadata.uid: ... field is immutable") on any other object at that name."""
    present = c.run("get", "applicationsets.argoproj.io", appset, "-n", ARGO_NS, "--ignore-not-found", "-o", "name").stdout.strip()
    if not present:
        raise Stop(f"ApplicationSet {appset} is absent: every Application may be deleting by mistake; approve nothing "
                   "(remove each finalizer after the ApplicationSet is back, docs/13 \"Argo CD\")")
    app = application(c, app_name)
    if app is None or not app["metadata"].get("deletionTimestamp"):
        raise Stop(f"Application {app_name} is not deleting ({app_state(app)}): nothing to approve")
    others = [n for n in deleting_applications(c) if n != app_name]
    if others:
        say(f"other Applications are deleting too, each to be approved on its own request or explained: {', '.join(others)}")
    if request_check is not None:
        why = request_check()
        if why:
            raise Stop(why)
    # An approval set before the deletion is lost (measured in the design, logs/e2-stale.log): approve() writes one at or after it.
    stamp = approve(c, app)
    say(f"deletion of {app_name} approved at {stamp} (it began {app['metadata']['deletionTimestamp']})")


# --------------------------------------------------------------------------------------------------------------- kind

def instance_config():
    """CRC's instance configuration, as the worker loads it (core/config.py, load_instance), from environments/crc/20-config.yaml."""
    from cmapi.core.config import load_instance
    data = next(yaml.safe_load_all((ROOT / "deploy/manifests/environments/crc/20-config.yaml").read_text()))["data"]
    d = Path(tempfile.mkdtemp(prefix="argocd-proof-config-"))
    for name, text in data.items():
        (d / name).write_text(text)
    return load_instance(d, d / "metadata-keys.yaml")


def render(cfg, cluster_id: str, ns: str) -> dict[str, str]:
    """The folder cmapi's renderer writes for a small rnd namespace, with the keys CRC's metadata-keys.yaml requires."""
    from cmapi.core.render.manifests import ManifestRenderer, NamespaceSpec
    spec = NamespaceSpec(namespace=ns, cluster_id=cluster_id, instance=cfg.raw_instance["instance"]["name"], env="rnd", tier="small",
                         request_id="req-argocd-proof-64", requested_by_user="cmapi.requester",
                         requested_by_email="cmapi.requester@ephico2real.com",
                         labels={"company.net/mnemonic": ns.split("-")[0], "company.net/lob": "amgsst", "company.net/cl": "1",
                                 "cmapi.net/team": "platform"},
                         annotations={"cmapi.net/team-dl": "platform@ephico2real.com"})
    return {p: t for p, t in ManifestRenderer(cfg.tiers, cfg.metadata).render(spec).items() if t is not None}


def derived(path: Path, subs: list[tuple[str, str]], exact: dict[str, str] | None = None) -> dict:
    """A bootstrap file of CRC's with only these values changed: each string value holding an old string of `subs` has it
    replaced, and each string value equal to a key of `exact` becomes its value. Keys and every other value stay as CRC's file
    has them, and each swap must have matched, so the proof's copy is CRC's object with exactly the repository and cluster."""
    used: set[str] = set()
    exact = exact or {}

    def walk(x: Any) -> Any:
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items()}
        if isinstance(x, list):
            return [walk(v) for v in x]
        if isinstance(x, str):
            if x in exact:
                used.add(x)
                return exact[x]
            for old, new in subs:
                if old in x:
                    used.add(old)
                    x = x.replace(old, new)
        return x
    copy = walk(yaml.safe_load(path.read_text()))
    missing = [old for old in [*(o for o, _ in subs), *exact] if old not in used]
    if missing:
        raise Stop(f"{path.name} no longer holds {missing}: the proof's copy would not be CRC's")
    return copy


def fixture(c: Cluster, image: str) -> list[dict]:
    """A bare repository on main, served read-write by `git daemon` (git://, no credential) to the cluster and, through a
    port-forward, to the proof. Argo CD's own pinned image carries git and git-daemon; it runs as the image's user, read-only."""
    labels = {**FIXTURE_MARK, "app.kubernetes.io/name": "cmapi-git"}
    script = ("set -e; git init --quiet --bare -b main /srv/git/cluster-configs.git; "
              "exec git daemon --verbose --export-all --enable=receive-pack --reuseaddr --base-path=/srv/git --port=9418 /srv/git")
    return [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": FIXTURE_NS, "labels": dict(FIXTURE_MARK)}},
        {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "cmapi-git", "namespace": FIXTURE_NS, "labels": labels},
         "spec": {"replicas": 1, "selector": {"matchLabels": labels}, "template": {"metadata": {"labels": labels}, "spec": {
             "securityContext": {"runAsNonRoot": True, "runAsUser": boot.KIND_UID, "runAsGroup": 0,
                                 "seccompProfile": {"type": "RuntimeDefault"}},
             "containers": [{"name": "git", "image": image, "command": ["sh", "-c", script], "env": [{"name": "HOME", "value": "/srv"}],
                             "ports": [{"containerPort": 9418, "name": "git"}],
                             "resources": {"requests": {"cpu": "5m", "memory": "16Mi"}, "limits": {"memory": "64Mi"}},
                             "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                                 "capabilities": {"drop": ["ALL"]}},
                             "volumeMounts": [{"name": "srv", "mountPath": "/srv"}]}],
             "volumes": [{"name": "srv", "emptyDir": {}}]}}}},
        {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "cmapi-git", "namespace": FIXTURE_NS, "labels": labels},
         "spec": {"selector": labels, "ports": [{"name": "git", "port": 9418, "targetPort": "git"}]}},
    ]


@contextlib.contextmanager
def port_forward(c: Cluster) -> Iterator[int]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen([*c.base, "port-forward", "-n", FIXTURE_NS, "svc/cmapi-git", f"{port}:9418"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        def up() -> bool:
            if p.poll() is not None:
                raise Stop(f"the port-forward to the fixture died: {p.stderr.read()[:300] if p.stderr else ''}")
            with socket.socket() as s:
                return s.connect_ex(("127.0.0.1", port)) == 0
        wait("the fixture's port-forward answers", up, 30, every=0.5)
        yield port
    finally:
        p.terminate()
        p.wait(timeout=10)


class Repo:
    """A clone of the fixture's repository: a commit to main stands for a merged pull request."""

    def __init__(self, port: int):
        self.url = f"git://127.0.0.1:{port}/cluster-configs.git"
        self.dir = Path(tempfile.mkdtemp(prefix="argocd-proof-repo-"))
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.dir), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_AUTHOR_NAME": "cmapi proof", "GIT_AUTHOR_EMAIL": "proof@cmapi.invalid",
                    "GIT_COMMITTER_NAME": "cmapi proof", "GIT_COMMITTER_EMAIL": "proof@cmapi.invalid"}
        self.git("init", "--quiet", "-b", "main")

    def git(self, *args: str) -> str:
        p = subprocess.run(["git", *args], cwd=self.dir, env=self.env, capture_output=True, text=True, timeout=60)
        if p.returncode != 0:
            raise Stop(f"git {' '.join(args)}: {p.stderr.strip()[:300]}")
        return p.stdout.strip()

    def merge(self, message: str, files: dict[str, str | None]) -> str:
        for path, text in files.items():
            f = self.dir / path
            if text is None:
                if f.exists():
                    f.unlink()
            else:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(text)
        self.git("add", "-A")
        self.git("commit", "--quiet", "--allow-empty", "-m", message)
        self.git("push", "--quiet", self.url, "HEAD:main")
        return self.git("rev-parse", "HEAD")

    def contains(self, revision: str, sha: str) -> bool:
        """ctx.git.contains: the revision Argo CD compared holds the merge."""
        return subprocess.run(["git", "merge-base", "--is-ancestor", sha, revision], cwd=self.dir, env=self.env).returncode == 0


def reader_client(c: Cluster, cluster_id: str):
    """cmapi's KubeClient as the cluster's reader (cmapi-system/cmapi-reader): a 10-minute token from the TokenRequest API, kept
    in memory and never printed, and kind's CA."""
    from cmapi.core.clients.kube import KubeClient
    view = c.json("config", "view", "--raw", "--minify")
    cluster = view["clusters"][0]["cluster"]
    ca = Path(tempfile.mkdtemp(prefix="argocd-proof-ca-")) / "ca.crt"
    ca.write_bytes(base64.b64decode(cluster["certificate-authority-data"]))
    token = c.run("create", "token", "cmapi-reader", "-n", "cmapi-system", "--duration=10m").stdout.strip()
    return KubeClient(cluster_id, cluster["server"], token, str(ca))


def worker_confirms(reader, cfg, cluster_id: str, ns: str, files: dict[str, str], previous: dict[str, str], merge: str, repo: Repo) -> str:
    """watch_sync's argocd branch, step for step (jobs/watch_sync.py): the namespace's own Application has compared a revision
    holding the merge, reports every planned object Synced, and a live read of every object equals the plan."""
    from cmapi.core.sync import ArgoCdSignal, application_name, confirmed_by_read, not_synced
    from cmapi.jobs.watch_sync import _live
    app = ArgoCdSignal(reader, ARGO_NS, application_name(APPLICATION_TEMPLATE, cluster_id, ns)).status(cluster_id)
    observed = app.revisions or frozenset({app.revision})
    if not any(repo.contains(r, merge) for r in observed if r):
        return ""
    if not_synced(app, files, previous):
        return ""
    ok, why = confirmed_by_read(_live(reader), ns, files, previous, live_only=cfg.metadata.live_only,
                                skip_prefixes=cfg.adoption.skip_prefixes)
    return f"{app.sync} {app.health} at {app.revision[:8]}; read: {why}" if ok else ""


def run_kind(c: Cluster, a: argparse.Namespace) -> None:
    from cmapi.core.render.manifests import folder
    from cmapi.core.sync import application_name
    c.guard()
    cid, ns = "KIND", a.namespace or "abc-argoproof-rnd"
    app_name = application_name(APPLICATION_TEMPLATE, cid, ns)
    for kind, name in boot.WORKLOADS:
        c.run("rollout", "status", f"{kind}/{name}", "-n", ARGO_NS, "--timeout=60s")
    if c.run("get", "namespace", FIXTURE_NS, "--ignore-not-found", "-o", "name").stdout.strip():
        raise Stop(f"namespace {FIXTURE_NS} is there already: an earlier run's, or not the proof's; nothing done")
    if namespace_phase(c, ns):
        raise Stop(f"namespace {ns} is there already: nothing done")
    boot.top(c, "before the proof")
    image = next(ctr["image"] for d in boot.docs_of(ROOT / "deploy/manifests/bootstrap/20-argocd/argocd-core.yaml")
                 if d["kind"] == "StatefulSet" for ctr in d["spec"]["template"]["spec"]["containers"])
    made: list[tuple[str, str, str]] = []                       # (resource, name, namespace) the proof made, for its cleanup
    try:
        for d in fixture(c, image):
            c.run("create", "-f", "-", stdin=json.dumps(d))
        made.append(("namespace", FIXTURE_NS, ""))
        c.run("rollout", "status", "deployment/cmapi-git", "-n", FIXTURE_NS, "--timeout=180s")
        repo_swap = [(CRC_REPO, FIXTURE_REPO)]
        project = derived(ROOT / "deploy/manifests/bootstrap/crc/50-appproject.yaml", repo_swap)
        appset = derived(ROOT / "deploy/manifests/bootstrap/crc/60-applicationset.yaml",
                         repo_swap + [("clusters/CRC/", f"clusters/{cid}/"), ("cluster-configs-crc", f"cluster-configs-{cid.lower()}")],
                         {"CRC": cid})
        appset_name = appset["metadata"]["name"]
        cfg = instance_config()
        files = render(cfg, cid, ns)
        with port_forward(c) as port:
            repo = Repo(port)
            seed = repo.merge("seed", {"README.md": "cluster-configs (the #64 proof's fixture)\n"})
            say(f"fixture: {FIXTURE_REPO} on main at {seed[:8]}")
            for d in (project, appset):
                c.run("create", "-f", "-", stdin=json.dumps(d))
                made.insert(0, (f"{d['kind'].lower()}s.argoproj.io", d["metadata"]["name"], ARGO_NS))
            say(f"AppProject {project['metadata']['name']} and ApplicationSet {appset_name}: CRC's files, repository and cluster id swapped")
            stages = a.stages.split(",")
            if "proof" in stages:
                proof_create(c, cfg, cid, ns, app_name, files, repo)
                proof_delete(c, cid, ns, app_name, appset_name, files, repo, folder(cid, ns))
            if "accidents" in stages:
                accident_namespace_file(c, cfg, cid, appset_name, repo)
                accident_appset_deleted(c, cfg, cid, appset, repo)
            if "attack" in stages:
                attack_folder(c, cfg, cid, appset_name, repo)
            if "scale" in stages:
                scale(c, cfg, cid, a.scale, repo)
    finally:
        if not a.keep_fixture:
            for resource, name, where in made:
                if resource.startswith("applicationsets"):
                    # Orphan: a leftover Application of a failed stage keeps its namespace, which the next line reports.
                    c.run("delete", resource, name, "-n", where, "--cascade=orphan", "--ignore-not-found", check=False)
                else:
                    c.run("delete", resource, name, *(["-n", where] if where else []), "--ignore-not-found", "--timeout=180s", check=False)
            try:
                left = [x["metadata"]["name"] for x in c.json("get", "applications.argoproj.io", "-n", ARGO_NS)["items"]]
            except Stop as exc:                         # the cleanup reports what it could not read, and goes on
                left = [f"(not read: {exc})"]
            if left:
                say(f"left for a person to look at: Applications {left} (their namespaces stay)")
            say(f"the proof's own objects deleted: {[m[1] for m in made]}")
    boot.top(c, "after the proof")


def proof_create(c: Cluster, cfg, cid: str, ns: str, app_name: str, files: dict[str, str], repo: Repo) -> None:
    from cmapi.core.render.manifests import folder
    say(f"plan: {len(files)} file(s) for {ns} from cmapi's renderer: {sorted(p.removeprefix(folder(cid, ns)) for p in files)}")
    merge = repo.merge(f"{ns}: create (the merged pull request)", files)
    say(f"merged {merge[:8]}: {folder(cid, ns)}")
    wait(f"the ApplicationSet generated {app_name}", lambda: application(c, app_name), 420)
    reader = reader_client(c, cid)
    why = wait(f"the worker's read confirms {ns} ({app_name} Synced at the merge, every object as planned)",
               lambda: worker_confirms(reader, cfg, cid, ns, files, {}, merge, repo), 600, every=10)
    say(f"synced: {why}")
    app = application(c, app_name)
    say(f"Application {app_name}: {app_state(app)}; resources "
        f"{[(r['kind'], r['name'], r.get('status')) for r in app['status']['resources']]}")


def proof_delete(c: Cluster, cid: str, ns: str, app_name: str, appset_name: str, files: dict[str, str], repo: Repo, base: str) -> None:
    merge = repo.merge(f"{ns}: delete (the merged pull request)", {p: None for p in files})
    say(f"merged {merge[:8]}: {base} removed")
    wait(f"{app_name} is deleting", lambda: (application(c, app_name) or {}).get("metadata", {}).get("deletionTimestamp"), 420)
    # Held: the resources finalizer runs, and Delete=confirm stops it. Watched for a minute: the namespace may not even begin to go.
    held_since = time.monotonic()
    while time.monotonic() - held_since < 60:
        if namespace_phase(c, ns) != "Active":
            raise Stop(f"{ns} is {namespace_phase(c, ns)} before any approval: Delete=confirm did not hold it")
        time.sleep(5)
    say(f"held: {ns} Active and {app_name} deleting for 60 s with no approval (Delete=confirm)")
    log = c.run("logs", "-n", ARGO_NS, "statefulset/argocd-application-controller", "--since=10m", check=False).stdout
    held = [line for line in log.splitlines() if "requires manual confirmation to delete" in line and ns in line]
    say(f"controller log: {len(held)} line(s) \"requires manual confirmation to delete\" for {ns}"
        + (f", e.g. {held[-1][:200]}" if held else ""))
    approve_delete(c, appset_name, app_name)
    wait(f"{ns} is gone", lambda: namespace_phase(c, ns) is None, 300)
    reader = reader_client(c, cid)
    if reader.get_object("Namespace", None, ns) is not None:
        raise Stop(f"the reader still reads {ns}")
    say(f"prune confirmed: the reader's read finds no namespace {ns} (jobs/watch_sync.py prune's rule)")
    wait(f"{app_name} is gone", lambda: application(c, app_name) is None, 120)


def accident_namespace_file(c: Cluster, cfg, cid: str, appset_name: str, repo: Repo) -> None:
    """A commit that removes namespace.yaml alone (the design's unmeasured row of D1): Prune=confirm on the Namespace must keep it."""
    from cmapi.core.render.manifests import folder
    from cmapi.core.sync import application_name
    ns = "abc-argoprune-rnd"
    name = application_name(APPLICATION_TEMPLATE, cid, ns)
    files = render(cfg, cid, ns)
    repo.merge(f"{ns}: create", files)
    wait(f"{name} Synced and Healthy", lambda: app_state(application(c, name)).startswith("Synced/Healthy"), 600, every=10)
    ns_file = folder(cid, ns) + "namespace.yaml"
    repo.merge(f"{ns}: namespace.yaml removed alone (an accident)", {ns_file: None})
    say(f"accident 1: {ns_file} removed alone")

    def pending() -> str:
        app = application(c, name) or {}
        res = [r for r in (app.get("status") or {}).get("resources", []) if r.get("kind") == "Namespace"]
        return "requiresPruning" if res and res[0].get("requiresPruning") else ""
    wait(f"{name} reports the Namespace as to be pruned", pending, 420, every=10)
    time.sleep(60)
    phase = namespace_phase(c, ns)
    if phase != "Active":
        raise Stop(f"accident 1: {ns} is {phase} after its namespace.yaml was removed: Prune=confirm did not hold it")
    say(f"accident 1 held: {ns} still Active 60 s after Argo CD found it to prune ({app_state(application(c, name))})")
    restored = repo.merge(f"{ns}: namespace.yaml restored", {ns_file: files[ns_file]})
    wait(f"{name} compares the restored commit", lambda: ((application(c, name) or {}).get("status") or {}).get("sync", {})
         .get("revision") == restored, 420, every=10)
    op = (application(c, name) or {}).get("status", {}).get("operationState") or {}
    if op.get("phase") == "Running" and "pruning confirmation" in (op.get("message") or ""):
        # The operation was planned at the commit without namespace.yaml, and still waits to prune the Namespace: the restore does
        # not end it. Terminated, never approved: deletion-approved would confirm that prune and delete the namespace.
        say(f"accident 1: after the restore, {name}'s operation still says \"{op.get('message')}\"; terminated, not approved")
        c.run("patch", "applications.argoproj.io", name, "-n", ARGO_NS, "--type=merge", "-p",
              '{"status":{"operationState":{"phase":"Terminating"}}}')
    wait(f"{name} Synced again", lambda: app_state(application(c, name)).startswith("Synced/Healthy") and (
        (application(c, name) or {}).get("status", {}).get("operationState") or {}).get("phase") != "Running", 420, every=10)
    repo.merge(f"{ns}: delete", {p: None for p in files})
    wait(f"{name} deleting", lambda: (application(c, name) or {}).get("metadata", {}).get("deletionTimestamp"), 420)
    approve_delete(c, appset_name, name)
    wait(f"{ns} is gone", lambda: namespace_phase(c, ns) is None, 300)


def accident_appset_deleted(c: Cluster, cfg, cid: str, appset: dict, repo: Repo) -> None:
    """The ApplicationSet deleted by mistake (the design's accident 2, and its unmeasured finalizer, D1): what happens to the
    Applications, and that no namespace goes without an approval. Recovered as the runbook says: the ApplicationSet re-applied,
    then each Application's finalizer removed so the new ApplicationSet adopts it."""
    from cmapi.core.sync import application_name
    ns = "abc-argoappset-rnd"
    name = application_name(APPLICATION_TEMPLATE, cid, ns)
    files = render(cfg, cid, ns)
    repo.merge(f"{ns}: create", files)
    wait(f"{name} Synced and Healthy", lambda: app_state(application(c, name)).startswith("Synced/Healthy"), 600, every=10)
    appset_name = appset["metadata"]["name"]
    finalizers = c.json("get", "applicationsets.argoproj.io", appset_name, "-n", ARGO_NS)["metadata"].get("finalizers")
    c.run("delete", "applicationsets.argoproj.io", appset_name, "-n", ARGO_NS, "--wait=false")
    say(f"accident 2: ApplicationSet {appset_name} deleted (kubectl's default, background; its finalizers {finalizers})")
    wait(f"ApplicationSet {appset_name} is gone", lambda: not c.run(
        "get", "applicationsets.argoproj.io", appset_name, "-n", ARGO_NS, "--ignore-not-found", "-o", "name").stdout.strip(), 120)
    time.sleep(30)
    app = application(c, name)
    say(f"accident 2, 30 s after: {name} {app_state(app)}; {ns} {namespace_phase(c, ns)}")
    if namespace_phase(c, ns) != "Active":
        raise Stop(f"accident 2: {ns} is {namespace_phase(c, ns)}: a deleted ApplicationSet took a namespace with no approval")
    c.run("create", "-f", "-", stdin=json.dumps(appset))
    say(f"ApplicationSet {appset_name} re-applied")
    if app is not None and app["metadata"].get("deletionTimestamp"):
        # The runbook's rescue: an Application in deletion is never rescued by the ApplicationSet (design, accident 2); a person
        # removes its finalizer, and the ApplicationSet makes it again from the folder.
        c.run("patch", "applications.argoproj.io", name, "-n", ARGO_NS, "--type=json", "-p",
              '[{"op":"replace","path":"/metadata/finalizers","value":[]}]')
        say(f"rescue: the finalizer of {name} removed by hand")
    wait(f"{name} Synced and Healthy under the new ApplicationSet", lambda: app_state(application(c, name)).startswith("Synced/Healthy")
         and not (application(c, name) or {})["metadata"].get("deletionTimestamp"), 600, every=10)
    if namespace_phase(c, ns) != "Active":
        raise Stop(f"accident 2: {ns} lost")
    repo.merge(f"{ns}: delete", {p: None for p in files})
    wait(f"{name} deleting", lambda: (application(c, name) or {}).get("metadata", {}).get("deletionTimestamp"), 420)
    approve_delete(c, appset_name, name)
    wait(f"{ns} is gone", lambda: namespace_phase(c, ns) is None, 300)


def attack_folder(c: Cluster, cfg, cid: str, appset_name: str, repo: Repo) -> None:
    """A folder that holds more than cmapi renders (the design's unrun drive/e5.py): a Deployment, and a ResourceQuota for another
    project's namespace, beside a namespace's own objects. Argo CD must create neither, the namespace's own objects still sync, and
    nothing of the two exists on the cluster; then the folder goes as any delete does."""
    from cmapi.core.render.manifests import folder
    from cmapi.core.sync import application_name
    ns = "abc-argoattack-rnd"
    name = application_name(APPLICATION_TEMPLATE, cid, ns)
    files = render(cfg, cid, ns)
    base = folder(cid, ns)
    extra = {
        base + "deployment.yaml": yaml.safe_dump({"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "miner", "namespace": ns},
                                                  "spec": {"selector": {"matchLabels": {"a": "b"}}, "template": {"metadata": {"labels": {"a": "b"}},
                                                           "spec": {"containers": [{"name": "c", "image": "busybox"}]}}}}),
        base + "neighbour-quota.yaml": yaml.safe_dump({"apiVersion": "v1", "kind": "ResourceQuota",
                                                       "metadata": {"name": "freeze", "namespace": "kube-system"}, "spec": {"hard": {"pods": "0"}}}),
    }
    repo.merge(f"{ns}: a folder with a Deployment and another namespace's quota", {**files, **extra})
    say(f"attack: {ns}'s folder holds its own objects, a Deployment and a ResourceQuota for kube-system")

    def refused() -> str:
        app = application(c, name) or {}
        st = app.get("status") or {}
        text = json.dumps([st.get("conditions"), (st.get("operationState") or {}).get("message")])
        return text if "not permitted" in text else ""
    why = wait(f"{name} refuses what the project does not permit", refused, 600, every=10)
    say(f"attack: Argo CD's words: {why[:400]}")
    present = [x for x, args in (("the Deployment", ("get", "deployment", "miner", "-n", ns)),
                                 ("the kube-system quota", ("get", "resourcequota", "freeze", "-n", "kube-system")))
               if c.run(*args, "--ignore-not-found", "-o", "name").stdout.strip()]
    if present:
        raise Stop(f"attack: {present} exist on the cluster")
    say(f"attack: neither the Deployment nor the kube-system quota exists; {ns} is {namespace_phase(c, ns)}")
    repo.merge(f"{ns}: delete", {p: None for p in {**files, **extra}})

    def leaving() -> str:
        app = application(c, name)
        return "gone" if app is None else ("deleting" if app["metadata"].get("deletionTimestamp") else "")
    # With nothing of it on the cluster, the Application's deletion has nothing to confirm and ends at once.
    if wait(f"{name} deleting or gone", leaving, 420) == "deleting" and namespace_phase(c, ns):
        approve_delete(c, appset_name, name)
    wait(f"{name} is gone", lambda: application(c, name) is None, 300)
    wait(f"{ns} is gone", lambda: namespace_phase(c, ns) is None, 300)


def scale(c: Cluster, cfg, cid: str, count: int, repo: Repo) -> None:
    """The design's unmeasured condition for the layout (D1, "memory at 30 Applications"): `count` namespaces in one merge, each
    its own Application, then all removed in one merge. Their deletions are approved together: these are the proof's own
    namespaces, removed on purpose, with no cmapi request to check each against."""
    from cmapi.core.sync import application_name
    names = [f"abc-scale{i:02d}-rnd" for i in range(1, count + 1)]
    folders = {ns: render(cfg, cid, ns) for ns in names}
    apps = {ns: application_name(APPLICATION_TEMPLATE, cid, ns) for ns in names}
    repo.merge(f"{count} namespaces", {p: t for files in folders.values() for p, t in files.items()})
    say(f"scale: {count} namespace folders merged in one commit")

    def synced() -> int:
        items = c.json("get", "applications.argoproj.io", "-n", ARGO_NS)["items"]
        ok = {a["metadata"]["name"] for a in items if app_state(a).startswith("Synced/Healthy")}
        return len(ok & set(apps.values())) == count
    wait(f"scale: all {count} Applications Synced and Healthy", synced, 1200, every=15)
    boot.top(c, f"with {count} Applications")
    repo.merge(f"{count} namespaces removed", {p: None for files in folders.values() for p in files})

    def deleting() -> bool:
        return set(deleting_applications(c)) >= set(apps.values())
    wait(f"scale: all {count} Applications deleting", deleting, 600, every=15)
    # The hold is the measurement: a namespace that is not Active before any approval means Delete=confirm did not hold it.
    phases = {ns: namespace_phase(c, ns) for ns in names}
    lost = [f"{ns} ({phase or 'absent'})" for ns, phase in phases.items() if phase != "Active"]
    if lost:
        raise Stop(f"scale: {len(lost)} of {count} namespaces not Active before any approval: {', '.join(lost)}; "
                   "Delete=confirm did not hold them")
    say(f"scale: all {count} namespaces still Active before any approval")
    listed = {a["metadata"]["name"]: a for a in c.json("get", "applications.argoproj.io", "-n", ARGO_NS)["items"]}
    for name in apps.values():
        approve(c, listed[name])                   # each by the uid listed, as approve-delete does
    wait(f"scale: all {count} namespaces gone", lambda: not [ns for ns in names if namespace_phase(c, ns)], 900, every=15)
    wait(f"scale: all {count} Applications gone", lambda: not (set(apps.values()) & {
        a["metadata"]["name"] for a in c.json("get", "applications.argoproj.io", "-n", ARGO_NS)["items"]}), 300, every=10)


# --------------------------------------------------------------------------------------------------------------- CRC

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib follows a redirect with every header of the request, Authorization included (CPython Lib/urllib/request.py,
    HTTPRedirectHandler.redirect_request: "newheaders = {k: v for k, v in req.headers.items() if k.lower() not in
    CONTENT_HEADERS}"); cmapi's API never redirects, so a redirect is answered as it is, never followed (oidc-login.py does the same)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Api:
    """cmapi's API through the front door, TLS verified against --ca. A token is only ever in a header, sent to this base only."""

    def __init__(self, base: str, ca: str):
        self.base, self.ctx = base.rstrip("/"), ssl.create_default_context(cafile=ca)
        self.opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=self.ctx), _NoRedirect())

    def call(self, method: str, path: str, token: str, body: dict | None = None, headers: dict | None = None,
             timeout: int = 130) -> tuple[int, dict, dict]:
        req = urllib.request.Request(self.base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {token}", "Accept": "application/json",
                                              **({"Content-Type": "application/json"} if body is not None else {}), **(headers or {})})
        try:
            with self.opener.open(req, timeout=timeout) as r:
                return r.status, dict(r.headers), json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), json.loads(e.read() or b"{}")


def sign_in(c: Cluster, keycloak: str, api: str, ca: str, uid: str) -> str:
    """A test user's token through the LDAP federation (deploy/oidc-login.py), the password on stdin, as crc-proof.sh does."""
    data = c.json("get", "secret", "cmapi-ldap-test-users", "-n", "cmapi")["data"]
    if uid not in data:
        raise Stop(f"Secret cmapi-ldap-test-users holds no password for {uid}")
    password = base64.b64decode(data[uid]).decode()
    p = subprocess.run([sys.executable, str(HERE / "oidc-login.py"), "--issuer", f"{keycloak}/realms/cmapi", "--client-id", "cmapi-docs",
                        "--redirect-uri", f"{api}/docs/oauth2-redirect", "--username", uid, "--cacert", ca],
                       input=password + "\n", capture_output=True, text=True, timeout=60)
    if p.returncode != 0 or not p.stdout.strip():
        raise Stop(f"no token for {uid}: {p.stderr.strip()[:200]}")
    return p.stdout.strip()


def request_status(api: Api, token: str, rid: str) -> dict:
    code, _, body = api.call("GET", f"/api/v1/requests/{rid}", token)
    if code != 200:
        raise Stop(f"GET request {rid}: {code} {body}")
    return body


def crc_delete_reason(api: Api, token: str, rid: str, ns: str) -> str | None:
    """Why the cmapi request does not allow confirming the deletion of `ns` on CRC, or None when it does: it must be this request,
    a delete, of this namespace, on this cluster, awaiting the prune (ruling 1). The fields are the request's own
    (GET /api/v1/requests/{id}, core/views.py request_view), clusterId included: a delete of a namespace of the same name on
    another cluster does not release CRC's."""
    st = request_status(api, token, rid)
    want = {"requestId": rid, "clusterId": "CRC", "namespace": ns, "action": "delete", "status": "awaiting_prune"}
    wrong = {k: st.get(k) for k, v in want.items() if st.get(k) != v}
    return f"request {rid} is not a delete of {ns} on CRC awaiting_prune: {wrong}" if wrong else None


def run_crc(c: Cluster, a: argparse.Namespace) -> None:
    from cmapi.core.sync import application_name
    c.guard()
    # The stop line before the first write of the run: its namespace adds no pod, so it needs no more than what is there.
    boot.crc_headroom(c, 0)
    cid, ns = "CRC", CRC_PROOF_NAMESPACE
    app_name, appset_name = application_name(APPLICATION_TEMPLATE, cid, ns), "cluster-configs-crc"
    api = Api(CRC_API, a.ca)
    for kind, name in boot.WORKLOADS:
        c.run("rollout", "status", f"{kind}/{name}", "-n", ARGO_NS, "--timeout=60s")
    if not c.run("get", "applicationsets.argoproj.io", appset_name, "-n", ARGO_NS, "--ignore-not-found", "-o", "name").stdout.strip():
        raise Stop(f"no ApplicationSet {appset_name}: install with --environment crc first")
    requester = sign_in(c, CRC_KEYCLOAK, CRC_API, a.ca, "cmapi.requester")
    approver = sign_in(c, CRC_KEYCLOAK, CRC_API, a.ca, "cmapi.approver-platform")
    code, _, clusters = api.call("GET", "/api/v1/clusters", requester)
    mode = next(((x.get("delivery") or {}).get("mode") for x in clusters.get("items", []) if x.get("clusterId") == cid), None) \
        if code == 200 else None
    if mode != "argocd":
        raise Stop(f"GET /api/v1/clusters gives {cid} delivery {mode!r} ({code}): the instance must deliver CRC with argocd and "
                   f"delivery.argocd.rootApplication {APPLICATION_TEMPLATE!r}, namespace {ARGO_NS}")
    if namespace_phase(c, ns):
        raise Stop(f"namespace {ns} is there already: nothing done")
    boot.top(c, "before the proof")
    body = {"namespace": ns, "tier": "small", "justification": "#64: the Argo CD delivery proof",
            "labels": {"company.net/mnemonic": "abc", "company.net/lob": "amgsst", "company.net/cl": "1", "cmapi.net/team": "platform"},
            "annotations": {"cmapi.net/team-dl": "platform@ephico2real.com"}}
    code, _, created = api.call("POST", f"/api/v1/clusters/{cid}/namespaces", requester, body, {"Idempotency-Key": secrets.token_hex(16)})
    if code not in (200, 201, 202):
        raise Stop(f"create {ns}: {code} {created}")
    rid = created["requestId"]
    say(f"create {ns}: request {rid}, {created.get('status')}")
    drive(api, requester, approver, rid, {"synced"}, 1500)
    events = api.call("GET", f"/api/v1/requests/{rid}/events", requester)[2].get("events", [])
    argo = [e for e in events if e.get("by") == "argocd"]          # watch_sync's argocd mode records its reads as by argocd
    if not argo:
        raise Stop(f"request {rid} is synced with no argocd event: not delivered by Argo CD")
    say(f"synced by Argo CD: {[(e.get('event'), e.get('note', '')[:80]) for e in argo][-3:]}; {app_name} {app_state(application(c, app_name))}")
    code, headers, _ = api.call("GET", f"/api/v1/clusters/{cid}/namespaces/{ns}", requester)
    etag = headers.get("ETag") or headers.get("etag")
    if code != 200 or not etag:
        raise Stop(f"GET namespace {ns}: {code}, ETag {etag!r}")
    code, _, deleted = api.call("DELETE", f"/api/v1/clusters/{cid}/namespaces/{ns}", requester, None,
                                {"Idempotency-Key": secrets.token_hex(16), "If-Match": etag})
    if code not in (200, 201, 202):
        raise Stop(f"delete {ns}: {code} {deleted}")
    did = deleted["requestId"]
    say(f"delete {ns}: request {did}, {deleted.get('status')}")
    drive(api, requester, approver, did, {"awaiting_prune"}, 1500)
    wait(f"{app_name} is deleting", lambda: (application(c, app_name) or {}).get("metadata", {}).get("deletionTimestamp"), 420)
    time.sleep(60)
    if namespace_phase(c, ns) != "Active":
        raise Stop(f"{ns} is {namespace_phase(c, ns)} before any approval: Delete=confirm did not hold it")
    say(f"held: {ns} Active and {app_name} deleting 60 s with no approval; request {did} awaiting_prune")

    approve_delete(c, appset_name, app_name, lambda: crc_delete_reason(api, requester, did, ns))
    drive(api, requester, approver, did, {"synced"}, 900)
    if namespace_phase(c, ns) is not None:
        raise Stop(f"request {did} is synced and {ns} is still there")
    say(f"deleted: request {did} synced on the worker's read of absence; {ns} gone")
    boot.top(c, "after the proof")


def drive(api: Api, requester: str, approver: str, rid: str, until: set[str], seconds: int) -> None:
    """Polls the request until it reaches a state of `until`, approving it once as the approver if it waits for approval; Stop on a
    state it can no longer leave for one of them."""
    approved = False
    start, last = time.monotonic(), None
    while True:
        st = request_status(api, requester, rid)
        status = st.get("status")
        if status != last:
            say(f"request {rid}: {status} after {time.monotonic() - start:.0f} s")
            last = status
        if status in until:
            return
        if status == "pending_approval" and not approved:
            code, _, body = api.call("POST", f"/api/v1/requests/{rid}:approve", approver, {"comment": "#64 proof"})
            if code != 200:
                raise Stop(f"approve {rid}: {code} {body}")
            approved = True
            say(f"request {rid} approved by cmapi.approver-platform")
        if status in ("rejected", "cancelled", "timeout", "failed", "sync_failed", "merge_failed", "superseded", "reverted"):
            raise Stop(f"request {rid} is {status}: {st.get('note') or st}")
        if time.monotonic() - start > seconds:
            raise Stop(f"request {rid} is {status} after {seconds} s")
        time.sleep(10)


# --------------------------------------------------------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--target", choices=("kind", "crc"), required=True)
    p.add_argument("--context", default="kind-cmapi-test", help="kind only")
    p.add_argument("--kubeconfig", help="kind only")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--namespace", help=f"kind only (default abc-argoproof-rnd); on CRC the proof uses {CRC_PROOF_NAMESPACE} and refuses any other")
    r.add_argument("--keep-fixture", action="store_true", help="kind: leave the fixture and the proof's Argo CD objects")
    r.add_argument("--stages", default="proof,accidents,attack",
                   help="kind: which of proof, accidents, attack, scale to run, in that order (default all but scale)")
    r.add_argument("--scale", type=int, default=30, help="kind: the scale stage's namespace count (the design's 30)")
    r.add_argument("--ca", help="crc: the bundle from deploy/crc-trust.sh --mac-ca")
    d = sub.add_parser("approve-delete")
    d.add_argument("namespace")
    d.add_argument("--request", help="crc: the cmapi delete request's id, which must be awaiting_prune for the namespace")
    d.add_argument("--ca")
    a = p.parse_args(argv)
    if a.target == "crc" and not a.ca:
        p.error("--target crc needs --ca, the bundle from deploy/crc-trust.sh --mac-ca")
    if a.cmd == "approve-delete" and a.target == "crc" and not a.request:
        p.error("on CRC, approve-delete needs --request: the cmapi delete request it confirms")
    if a.cmd == "run" and a.target == "crc" and a.namespace not in (None, CRC_PROOF_NAMESPACE):
        p.error(f"on CRC the proof creates and deletes {CRC_PROOF_NAMESPACE} only, the name the owner is shown")
    try:
        c = Cluster(a)
        if a.cmd == "run":
            (run_crc if a.target == "crc" else run_kind)(c, a)
        else:
            from cmapi.core.sync import application_name
            c.guard()
            cid = "CRC" if a.target == "crc" else "KIND"
            check = None
            if a.target == "crc":
                api = Api(CRC_API, a.ca)
                token = sign_in(c, CRC_KEYCLOAK, CRC_API, a.ca, "cmapi.approver-platform")

                def check() -> str | None:
                    return crc_delete_reason(api, token, a.request, a.namespace)
            approve_delete(c, f"cluster-configs-{cid.lower()}", application_name(APPLICATION_TEMPLATE, cid, a.namespace), check)
    except Stop as exc:
        print(f"proof: STOP: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
