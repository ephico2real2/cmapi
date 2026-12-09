#!/usr/bin/env python3
"""deploy/tests/argocd-bootstrap-test.py: deploy/argocd-bootstrap.py's guards, on stubs; no cluster. Needs PyYAML.

  - --target crc stops at the server check when oc talks to any other server, before any other call (the scripts' rule for CRC,
    deploy/kind-import/common.sh check_hub), and --target kind stops when a node is not kind's.
  - An object of the install that is there without this install's receipt stops the install before its first write.
  - A rollback deletes an object only when the live uid is its receipt's, and sends that uid and the live resourceVersion as
    preconditions; anything else at that name is left and named.
  - A rollback stops while an Application exists, unless --orphan-applications, which deletes each ApplicationSet with its
    Applications orphaned and each Application with Argo CD's own finalizers removed first.
  - A rollback writes nothing when anything it would delete, or the namespace would take with it, is not this install's (an object
    of the files with another uid; another party's ApplicationSet, AppProject, Argo CD credential or Application), keeps the
    namespace while anything of the files in it was left, and fails when anything is left (#1079's review, H1).
Prints one line per case; exit 1 on any failure."""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy/argocd-bootstrap.py"
spec = importlib.util.spec_from_file_location("argocd_bootstrap", SCRIPT)
boot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boot)                                    # type: ignore[union-attr]
fails = 0


def check(ok: bool, what: str) -> None:
    global fails
    print(f"  {'ok  ' if ok else 'FAIL'} {what}")
    fails += not ok


def stub(folder: Path, name: str, body: str) -> Path:
    f = folder / name
    f.write_text("#!/usr/bin/env bash\n" + body)
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return f


class Fake:
    """A Cluster whose run() answers from a table: (args prefix) -> (stdout, returncode). Every call is recorded."""

    def __init__(self, answers: dict[tuple[str, ...], tuple[str, int]], target: str = "kind"):
        self.answers, self.calls, self.target, self.scope = answers, [], target, "argocd-test"
        self.base = ["oc"] if target == "crc" else ["kubectl"]
        self.stdin: list[str | None] = []

    def run(self, *args: str, stdin: str | None = None, check: bool = True, attempts: int = 4):
        self.calls.append(args)
        self.stdin.append(stdin)
        out, rc = next((v for k, v in sorted(self.answers.items(), key=lambda kv: -len(kv[0])) if args[:len(k)] == k), ("", 0))
        if check and rc:
            raise boot.Stop(f"{' '.join(args[:4])}: {out.strip()[:400]}")            # Cluster.run's own message
        return subprocess.CompletedProcess(args, rc, "" if rc else out, out if rc else "")

    def json(self, *args: str):
        return json.loads(self.run(*args, "-o", "json").stdout)

    def raw(self, path: str):
        return json.loads(self.run("get", "--raw", path).stdout)

    def guard(self) -> None:
        pass


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="argocd-bootstrap-test-"))
    os.environ["CMAPI_RECEIPTS"] = str(tmp / "receipts")

    print("the target guards:")
    bindir = tmp / "bin"
    bindir.mkdir()
    log = tmp / "calls"
    stub(bindir, "oc", f'echo "oc $*" >> {log}\ncase "$*" in "config current-context") echo ctx-a;; '
                       '*"whoami --show-server") echo https://api.other.example:6443;; esac\n')
    p = subprocess.run([sys.executable, str(SCRIPT), "--target", "crc", "preflight"], capture_output=True, text=True,
                       env={**os.environ, "CMAPI_OC": str(bindir / "oc")})
    calls = log.read_text().splitlines() if log.exists() else []
    check(p.returncode == 1 and "not CRC" in p.stderr, f"crc: another server stops the run ({p.stderr.strip()[:120]})")
    check(calls == ["oc config current-context", "oc --context ctx-a whoami --show-server"],
          f"crc: nothing is called after the server check ({calls})")
    pinned_context(bindir, tmp)
    log.unlink(missing_ok=True)
    nodes = json.dumps({"items": [{"spec": {"providerID": "aws:///us-east-1a/i-0abc"}}]})
    stub(bindir, "kubectl", f'echo "kubectl $*" >> {log}\ncase "$*" in *"get nodes -o json") echo \'{nodes}\';; esac\n')
    p = subprocess.run([sys.executable, str(SCRIPT), "--target", "kind", "--kubeconfig", "/dev/null", "preflight"], capture_output=True,
                       text=True, env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"})
    calls = log.read_text().splitlines() if log.exists() else []
    check(p.returncode == 1 and "not all kind's" in p.stderr, f"kind: a node that is not kind's stops the run ({p.stderr.strip()[:120]})")
    check(len(calls) == 1 and calls[0].endswith("get nodes -o json"), f"kind: nothing is called after the node check ({calls})")

    print("receipts:")
    receipts = boot.Receipts("argocd-test")
    ns = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "cmapi-argocd"}}
    cm = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "argocd-cm", "namespace": "cmapi-argocd"}}
    ours, theirs = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
    receipts.record(boot.key(ns), ours)
    check(receipts.uid(boot.key(ns)) == ours, "a recorded uid reads back")
    try:
        receipts.record(boot.key(cm), "not-a-uid")
        check(False, "an answer with no uid is refused")
    except boot.Stop:
        check(True, "an answer with no uid is refused")
    boot.crds = lambda: []                                          # no download in a stub test
    live = lambda uid: (json.dumps({"metadata": {"uid": uid, "resourceVersion": "42"}}), 0)   # noqa: E731
    fake = Fake({("get", "Namespace", "cmapi-argocd"): live(ours), ("get", "ConfigMap", "argocd-cm"): live(theirs)})
    fake.scope = "argocd-test"
    _, foreign = boot.survey(fake, receipts, [ns, cm])
    check([f.split(" (")[0] for f in foreign] == ["ConfigMap/argocd-cm in cmapi-argocd"], f"an object without its receipt is named ({foreign})")
    check(not any(c[0] in ("create", "apply", "delete") for c in fake.calls), "the survey writes nothing")

    # "No resource type" is an absence only when no CRD serves the kind: under load the API server says it of a served CRD too
    # (measured on kind), and a rollback that read it as absent would skip an object it made.
    nores = ('error: the server doesn\'t have a resource type "applicationsets" in group "argoproj.io"', 1)
    appset = {"apiVersion": "argoproj.io/v1alpha1", "kind": "ApplicationSet", "metadata": {"name": "x", "namespace": "cmapi-argocd"}}
    crd = json.dumps({"items": [{"spec": {"group": "argoproj.io", "names": {"kind": "ApplicationSet"}}}]})
    fake = Fake({("get", "ApplicationSet.argoproj.io"): nores, ("get", "customresourcedefinitions.apiextensions.k8s.io"): (crd, 0)})
    try:
        boot.live(fake, appset)
        check(False, "a served kind's 'no resource type' is not read as absent")
    except boot.Stop:
        check(True, "a served kind's 'no resource type' is not read as absent")
    fake = Fake({("get", "ApplicationSet.argoproj.io"): nores,
                 ("get", "customresourcedefinitions.apiextensions.k8s.io"): (json.dumps({"items": []}), 0)})
    check(boot.live(fake, appset) is None, "with no CRD for it, the kind's objects are absent")

    print("rollback:")
    discovery = json.dumps({"resources": [{"name": "namespaces", "kind": "Namespace", "namespaced": False},
                                          {"name": "configmaps", "kind": "ConfigMap", "namespaced": True}]})
    fake = Fake({("get", "Namespace", "cmapi-argocd"): live(ours), ("get", "ConfigMap", "argocd-cm"): live(theirs),
                 ("get", "--raw", "/api/v1"): (discovery, 0)})
    left: list[str] = []
    cache = {"docs": [ns, cm]}
    boot.delete_recorded(fake, receipts, cm, cache, left)
    check(not [c for c in fake.calls if c[0] == "delete"] and "not this install's" in left[0], "an object of another uid is left and named")
    boot.delete_recorded(fake, receipts, ns, cache, left)
    deletes = [(c, s) for c, s in zip(fake.calls, fake.stdin) if c[0] == "delete"]
    check(len(deletes) == 1 and deletes[0][0][:3] == ("delete", "--raw", "/api/v1/namespaces/cmapi-argocd"), f"ours is deleted by its URL ({deletes})")
    body = json.loads(deletes[0][1]) if deletes else {}
    check(body.get("preconditions") == {"uid": ours, "resourceVersion": "42"}, f"with the uid and the live version as preconditions ({body})")

    app = json.dumps({"items": [{"metadata": {"name": "cluster-configs-crc-abc-rnd"}}]})
    answers = {("get", "crd", "applications.argoproj.io"): ("customresourcedefinition.apiextensions.k8s.io/applications.argoproj.io", 0),
               ("get", "namespace", "cmapi-argocd"): ("namespace/cmapi-argocd", 0), ("get", "applications.argoproj.io"): (app, 0)}
    fake = Fake(answers)

    class A:
        yes, orphan_applications = True, False
    try:
        boot.rollback(fake, A())
        check(False, "a rollback with an Application left stops")
    except boot.Stop as exc:
        check("still deliver namespaces" in str(exc), "a rollback with an Application left stops")
    check(not any(c[0] in ("delete", "patch") for c in fake.calls), "and deletes nothing")
    rollback_ownership()
    credential(tmp)
    reinstall()
    print(f"{fails} failure(s)")
    return 1 if fails else 0


# ------------------------------------------------------------------------------------------- rollback: whose objects (H1)
NS_UID, CM_UID, SET_UID, APP_UID = ("11111111-1111-4111-8111-%012d" % n for n in (1, 2, 3, 4))
OTHER = "99999999-9999-4999-8999-999999999999"
SET = {"apiVersion": "argoproj.io/v1alpha1", "kind": "ApplicationSet", "metadata": {"name": "cluster-configs-crc", "namespace": "cmapi-argocd"}}
NS_KEY = ("", "Namespace", "", "cmapi-argocd")
CM_KEY = ("", "ConfigMap", "cmapi-argocd", "argocd-cm")
SET_KEY = ("argoproj.io", "ApplicationSet", "cmapi-argocd", "cluster-configs-crc")


def meta(uid: str, **more) -> dict:
    return {"uid": uid, "resourceVersion": "7", **more}


def application(uid: str, owner: str | None, finalizers: list[str]) -> dict:
    refs = [{"apiVersion": "argoproj.io/v1alpha1", "kind": "ApplicationSet", "name": "cluster-configs-crc", "uid": owner,
             "controller": True, "blockOwnerDeletion": True}] if owner else []
    return {"apiVersion": "argoproj.io/v1alpha1", "kind": "Application",
            "metadata": {"name": "cluster-configs-crc-abc-rnd", "namespace": "cmapi-argocd",
                         **meta(uid, ownerReferences=refs, finalizers=finalizers)}}


def cluster(namespace_uid: str, apps: list[dict], sets: list[dict], extra: dict | None = None) -> dict:
    """A cluster's answers: the namespace with this uid, these Applications and ApplicationSets in it, argocd-cm as this install's."""
    items = lambda objs: (json.dumps({"items": objs}), 0)                                                      # noqa: E731
    core = json.dumps({"resources": [{"name": "namespaces", "kind": "Namespace", "namespaced": False},
                                     {"name": "configmaps", "kind": "ConfigMap", "namespaced": True},
                                     {"name": "secrets", "kind": "Secret", "namespaced": True}]})
    argo = json.dumps({"resources": [{"name": "applications", "kind": "Application", "namespaced": True},
                                     {"name": "applicationsets", "kind": "ApplicationSet", "namespaced": True},
                                     {"name": "appprojects", "kind": "AppProject", "namespaced": True}]})
    answers = {("get", "crd", "applications.argoproj.io"): ("crd/applications.argoproj.io", 0),
               ("get", "crd", "applicationsets.argoproj.io"): ("crd/applicationsets.argoproj.io", 0),
               ("get", "namespace", "cmapi-argocd"): ("namespace/cmapi-argocd", 0),
               ("get", "Namespace", "cmapi-argocd"): (json.dumps({"metadata": meta(namespace_uid)}), 0),
               ("get", "ConfigMap", "argocd-cm"): (json.dumps({"metadata": meta(CM_UID)}), 0),
               ("get", "applications.argoproj.io"): items(apps), ("get", "applicationsets.argoproj.io"): items(sets),
               ("get", "--raw", "/api/v1"): (core, 0), ("get", "--raw", "/apis/argoproj.io/v1alpha1"): (argo, 0)}
    if apps:
        answers[("get", "Application.argoproj.io", apps[0]["metadata"]["name"])] = (json.dumps(apps[0]), 0)
    if sets:
        answers[("get", "ApplicationSet.argoproj.io", sets[0]["metadata"]["name"])] = (json.dumps(sets[0]), 0)
    return {**answers, **(extra or {})}


def rollback_case(case: str, answers: dict, receipted: dict, orphan: bool = False) -> tuple[Fake, str]:
    fake = Fake(answers)
    fake.scope = f"rb-{case}"
    r = boot.Receipts(fake.scope)
    for k, uid in receipted.items():
        r.record(k, uid)

    class A:
        yes, orphan_applications = True, orphan
    try:
        boot.rollback(fake, A())
        return fake, ""
    except boot.Stop as exc:
        return fake, str(exc)


def writes(fake: Fake) -> list[tuple[str, ...]]:
    return [c for c in fake.calls if c[0] in ("delete", "patch", "apply", "create", "annotate", "label")]


def rollback_ownership() -> None:
    """#1079's review, H1: a rollback deletes only this install's objects, checks all of them before its first write, and never
    deletes the namespace while it holds anything the rollback left."""
    set_ours = {**SET, "metadata": {**SET["metadata"], **meta(SET_UID)}}
    ours = {NS_KEY: NS_UID, CM_KEY: CM_UID, SET_KEY: SET_UID}

    fake, stopped = rollback_case("no-receipts", cluster(OTHER, [application(APP_UID, OTHER, [])],
                                                          [{**SET, "metadata": {**SET["metadata"], **meta(OTHER)}}]), {}, orphan=True)
    check(bool(stopped) and not writes(fake), f"--orphan-applications on a namespace with no receipt: stops, writes nothing "
                                                f"({writes(fake)[:2]}; {stopped[:80]!r})")

    fake, stopped = rollback_case("foreign-app", cluster(NS_UID, [application(APP_UID, None, [])], [set_ours]), ours, orphan=True)
    check("cluster-configs-crc-abc-rnd" in stopped and not writes(fake),
          f"an Application no ApplicationSet of this install owns: stops before the first write ({writes(fake)[:2]})")

    argo_finalizers = ["resources-finalizer.argocd.argoproj.io", "post-delete-finalizer.argocd.argoproj.io/cleanup"]
    app = application(APP_UID, SET_UID, [*argo_finalizers, "example.com/keep"])
    patched = {**app, "metadata": {**app["metadata"], "resourceVersion": "8", "finalizers": ["example.com/keep"]}}
    fake, stopped = rollback_case("orphan", cluster(NS_UID, [app], [set_ours], {("patch", "applications.argoproj.io"):
                                                                               (json.dumps(patched), 0)}), ours, orphan=True)
    ops = [(c, s) for c, s in zip(fake.calls, fake.stdin) if c[0] in ("delete", "patch")]
    set_delete = next((json.loads(s) for c, s in ops if c[:3] == ("delete", "--raw",
                       "/apis/argoproj.io/v1alpha1/namespaces/cmapi-argocd/applicationsets/cluster-configs-crc")), {})
    check(set_delete.get("propagationPolicy") == "Orphan" and set_delete.get("preconditions") == {"uid": SET_UID},
          f"this install's ApplicationSet goes, its Applications orphaned, by its uid ({set_delete})")
    patch = next((json.loads(c[c.index("-p") + 1]) for c, _ in ops if c[0] == "patch"), [])
    check(patch[-1:] == [{"op": "replace", "path": "/metadata/finalizers", "value": ["example.com/keep"]}]
          and {"op": "test", "path": "/metadata/uid", "value": APP_UID} in patch
          and {"op": "test", "path": "/metadata/finalizers", "value": [*argo_finalizers, "example.com/keep"]} in patch,
          f"the Application loses Argo CD's finalizers only, under a test of its uid and finalizers ({patch})")
    check(boot.Receipts(fake.scope).uid(("argoproj.io", "Application", "cmapi-argocd", "cluster-configs-crc-abc-rnd")) == APP_UID,
          "its uid is receipted before the first write, so a run stopped part-way can be run again")
    orphan_races(set_ours, ours)

    fake, stopped = rollback_case("foreign-cm", cluster(NS_UID, [], [], {("get", "ConfigMap", "argocd-cm"):
                                                                         (json.dumps({"metadata": meta(OTHER)}), 0)}), ours)
    check("ConfigMap/argocd-cm" in stopped and not writes(fake),
          f"an object of the files with another uid: stops before the first write, so the namespace never takes it ({writes(fake)[:2]})")

    project = {"apiVersion": "argoproj.io/v1alpha1", "kind": "AppProject", "metadata": {"name": "team-x", "namespace": "cmapi-argocd",
                                                                                         **meta(OTHER)}}
    fake, stopped = rollback_case("foreign-project", cluster(NS_UID, [], [], {
        ("get", "crd", "appprojects.argoproj.io"): ("crd/appprojects.argoproj.io", 0),
        ("get", "appprojects.argoproj.io"): (json.dumps({"items": [project]}), 0)}), ours)
    check("AppProject.argoproj.io/team-x" in stopped and not writes(fake),
          f"another party's AppProject in the namespace: stops before the first write ({writes(fake)[:2]})")

    fake, stopped = rollback_case("foreign-credential", cluster(NS_UID, [], [], {
        ("get", "secrets", "-n", "cmapi-argocd", "-l"): (f"team-x-repo {OTHER}\n", 0)}), ours)
    check("Secret/team-x-repo" in stopped and not writes(fake),
          f"an Argo CD credential this tooling did not create: stops before the first write ({writes(fake)[:2]})")

    fake, stopped = rollback_case("conflict", cluster(NS_UID, [], [], {
        ("delete", "--raw", "/api/v1/namespaces/cmapi-argocd/configmaps/argocd-cm"): ("Conflict: the object has been modified", 1)}), ours)
    namespace_deleted = [c for c in fake.calls if c[:3] == ("delete", "--raw", "/api/v1/namespaces/cmapi-argocd")]
    check("rollback incomplete" in stopped and "ConfigMap/argocd-cm" in stopped and not namespace_deleted,
          f"a delete in the namespace that failed: the namespace stays and the rollback fails ({stopped[:100]!r})")

    fake, stopped = rollback_case("set-orphaned", cluster(NS_UID, [], [set_ours]), ours)
    body = next((json.loads(s) for c, s in zip(fake.calls, fake.stdin) if c[:3] == ("delete", "--raw",
                 "/apis/argoproj.io/v1alpha1/namespaces/cmapi-argocd/applicationsets/cluster-configs-crc")), {})
    check(body.get("propagationPolicy") == "Orphan",
          f"#1087: with no Application, this install's ApplicationSet still goes with propagationPolicy Orphan (an Application it "
          f"makes meanwhile surviving: rollback_keeps_parents) ({body})")

    fake, stopped = rollback_case("clean", cluster(NS_UID, [], []), ours)
    deleted = [c[2] for c in fake.calls if c[:2] == ("delete", "--raw")]
    check(not stopped and deleted == ["/api/v1/namespaces/cmapi-argocd/configmaps/argocd-cm"],
          f"this install's own objects: each deleted, the namespace kept, and the rollback done ({deleted}; {stopped[:80]!r})")
    rollback_keeps_parents(ours)



# ------------------------------------------------------------------------------------------- the orphan path's finalizer race (final pass)
class Racing(Fake):
    """One Application whose state moves as the orphan path writes to it: the finalizers' patch answers version 8; with
    `put_back`, a controller then puts Argo CD's resources finalizer back at version 9 before the delete; with `terminating`, the
    Application was being deleted already. A delete checks its preconditions as the API server does (409 on a mismatch)."""

    def __init__(self, answers: dict, app: dict, put_back: bool = False):
        super().__init__(answers)
        self.app, self.put_back, self.deleted_with = json.loads(json.dumps(app)), put_back, None

    def run(self, *args: str, stdin: str | None = None, check: bool = True, attempts: int = 4):
        name = self.app["metadata"]["name"]
        if args[:3] == ("get", "Application.argoproj.io", name):
            self.calls.append(args)
            self.stdin.append(stdin)
            return subprocess.CompletedProcess(args, 0, "" if self.deleted_with is not None else json.dumps(self.app), "")
        if args[:3] == ("patch", "applications.argoproj.io", name):
            self.calls.append(args)
            self.stdin.append(stdin)
            ops = json.loads(args[args.index("-p") + 1])
            self.app["metadata"]["finalizers"] = next(o["value"] for o in ops if o["op"] == "replace")
            self.app["metadata"]["resourceVersion"] = "8"
            answer = json.dumps(self.app)
            if self.put_back:
                self.app["metadata"]["finalizers"] = ["resources-finalizer.argocd.argoproj.io"]
                self.app["metadata"]["resourceVersion"] = "9"
            return subprocess.CompletedProcess(args, 0, answer, "")
        if args[:2] == ("delete", "--raw") and args[2].endswith(f"/applications/{name}"):
            self.calls.append(args)
            self.stdin.append(stdin)
            want = json.loads(stdin)["preconditions"]
            meta = self.app["metadata"]
            if want.get("uid") != meta["uid"] or want.get("resourceVersion", meta["resourceVersion"]) != meta["resourceVersion"]:
                err = "Operation cannot be fulfilled on applications.argoproj.io: the object has been modified (Conflict)"
                if check:
                    raise boot.Stop(err)
                return subprocess.CompletedProcess(args, 1, "", err)
            self.deleted_with = list(meta.get("finalizers") or [])
            return subprocess.CompletedProcess(args, 0, "{}", "")
        return super().run(*args, stdin=stdin, check=check, attempts=attempts)


def orphan_races(set_ours: dict, ours: dict) -> None:
    """The orphan path never runs a finalizer it removed (Codex's final pass on #1079): the Application's delete names the
    resourceVersion the finalizers' patch left, so a finalizer put back in between makes it fail and the Application stays; and an
    Application already being deleted gets no delete once its finalizers are gone."""
    class A:
        yes, orphan_applications = True, True
    app = application(APP_UID, SET_UID, ["resources-finalizer.argocd.argoproj.io"])
    fake = Racing(cluster(NS_UID, [app], [set_ours]), app, put_back=True)
    fake.scope = "rb-race-put-back"
    r = boot.Receipts(fake.scope)
    for k, uid in ours.items():
        r.record(k, uid)
    try:
        boot.rollback(fake, A())
        stopped = ""
    except boot.Stop as exc:
        stopped = str(exc)
    check(bool(stopped) and fake.deleted_with is None,
          f"a finalizer put back after the patch: the delete fails and the Application stays (deleted with {fake.deleted_with}; "
          f"{stopped[:70]!r})")

    terminating = application(APP_UID, SET_UID, ["resources-finalizer.argocd.argoproj.io"])
    terminating["metadata"]["deletionTimestamp"] = "2026-12-09T08:00:00Z"
    fake = Racing(cluster(NS_UID, [terminating], [set_ours]), terminating)
    fake.scope = "rb-race-terminating"
    r = boot.Receipts(fake.scope)
    for k, uid in ours.items():
        r.record(k, uid)
    try:
        boot.rollback(fake, A())
    except boot.Stop:
        pass
    deletes = [c for c in fake.calls if c[:2] == ("delete", "--raw") and "/applications/" in c[2]]
    check(not deletes, f"an Application already being deleted: its finalizers removed, and no delete sent after ({len(deletes)})")


# ------------------------------------------------------------------------------------------- rollback keeps the parents (final pass)
CRDS = ("applications.argoproj.io", "applicationsets.argoproj.io", "appprojects.argoproj.io")


class Stateful(Fake):
    """A cluster that changes while the rollback runs (Codex's final pass on #1079): an Application appears when the ApplicationSet
    is deleted with propagationPolicy Orphan (one the ApplicationSet made after the rollback's first list), or right after the
    first empty list of a CRD's objects in every namespace."""

    def __init__(self, answers: dict, when: str):
        super().__init__(answers)
        self.when, self.apps = when, []

    def appear(self) -> None:
        if not self.apps:
            self.apps.append(application("88888888-8888-4888-8888-888888888888", None, []))

    def run(self, *args: str, stdin: str | None = None, check: bool = True, attempts: int = 4):
        if args[:2] == ("get", "applications.argoproj.io"):
            items = list(self.apps)
            self.calls.append(args)
            self.stdin.append(stdin)
            if "--all-namespaces" in args and not items and self.when == "after-empty-list":
                self.appear()
            return subprocess.CompletedProcess(args, 0, json.dumps({"items": items}), "")
        out = super().run(*args, stdin=stdin, check=check, attempts=attempts)
        if (args[:2] == ("delete", "--raw") and args[2].endswith("/applicationsets/cluster-configs-crc")
                and json.loads(stdin or "{}").get("propagationPolicy") == "Orphan" and self.when == "on-orphan"):
            self.appear()
        return out


def rollback_keeps_parents(ours: dict) -> None:
    """Rollback never deletes the namespace or a CRD, so nothing the receipts do not cover goes with them: an Application made
    during the rollback, a ConfigMap someone put in the namespace, an object made between a CRD's empty list and its delete. Each
    parent is named with the commands that check it and delete it."""
    import io
    crd_docs = [{"apiVersion": "apiextensions.k8s.io/v1", "kind": "CustomResourceDefinition", "metadata": {"name": n}} for n in CRDS]
    real = boot.crds
    boot.crds = lambda: [dict(d) for d in crd_docs]
    crd_uids = {n: "aaaaaaaa-aaaa-4aaa-8aaa-%012d" % i for i, n in enumerate(CRDS)}
    receipts = {**ours, **{("apiextensions.k8s.io", "CustomResourceDefinition", "", n): u for n, u in crd_uids.items()}}
    set_ours = {**SET, "metadata": {**SET["metadata"], **meta(SET_UID)}}
    extra = {("get", "appprojects.argoproj.io"): (json.dumps({"items": []}), 0),
             ("get", "--raw", "/apis/apiextensions.k8s.io/v1"):
             (json.dumps({"resources": [{"name": "customresourcedefinitions", "kind": "CustomResourceDefinition", "namespaced": False}]}), 0),
             **{("get", "CustomResourceDefinition.apiextensions.k8s.io", n): (json.dumps({"metadata": meta(u)}), 0)
                for n, u in crd_uids.items()}}

    def parent_deletes(fake: Fake) -> list[str]:
        return [c[2] for c in fake.calls if c[:2] == ("delete", "--raw") and (
            c[2] == "/api/v1/namespaces/cmapi-argocd" or c[2].startswith("/apis/apiextensions.k8s.io/v1/customresourcedefinitions/"))]
    try:
        cases = (("an Application made during the rollback", "on-orphan", {}),
                 ("the same, with a ConfigMap someone put in the namespace", "on-orphan",
                  {("get", "configmaps", "-n", "cmapi-argocd"): ("configmap/team-x-settings\n", 0)}),
                 ("an Application made right after a CRD's empty list", "after-empty-list", {}))
        for case, when, more in cases:
            fake = Stateful(cluster(NS_UID, [], [set_ours], {**extra, **more}), when)
            fake.scope = f"rb-parents-{when}-{len(more)}"
            r = boot.Receipts(fake.scope)
            for k, uid in receipts.items():
                r.record(k, uid)

            class A:
                yes, orphan_applications = True, False
            said = io.StringIO()
            try:
                with contextlib.redirect_stdout(said):
                    boot.rollback(fake, A())
                stopped = ""
            except boot.Stop as exc:
                stopped = str(exc)
            app_deletes = [c[2] for c in fake.calls if c[:2] == ("delete", "--raw") and "/applications/" in c[2]]
            commands = said.getvalue()
            check(not parent_deletes(fake) and not app_deletes and "kubectl delete namespace cmapi-argocd" in commands
                  and all(f"kubectl delete customresourcedefinition {n}" in commands for n in CRDS)
                  and (when == "after-empty-list" or "rollback incomplete" in stopped),
                  f"{case}: no Namespace or CRD delete ({parent_deletes(fake)}), the Application untouched ({app_deletes}), each "
                  f"parent named with its delete command, incomplete when an Argo CD object remains ({stopped[:60]!r})")
    finally:
        boot.crds = real


# ------------------------------------------------------------------------------------------- the repository credential (M1)
def credential(tmp: Path) -> None:
    """#1079's review, M1: repo-credential trusts GitHub only through the reviewed known-hosts file, word for word; a failed write
    of the Secret shows the API server's reason and never kubectl's words; an update names the uid it checked. A throwaway key made
    here, no account; GitHub's published keys are the reviewed file's, from a stub of api.github.com/meta."""
    import io
    key_file = tmp / "throwaway_ed25519"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "argocd-bootstrap-test", "-f", str(key_file)], check=True)
    name = "argocd-ssh-known-hosts-cm"
    reviewed = next(d["data"]["ssh_known_hosts"] for d in boot.docs_of(boot.MANIFESTS / "bootstrap/20-argocd/argocd-core.yaml")
                    if d["kind"] == "ConfigMap" and d["metadata"]["name"] == name)
    # api.github.com/meta lists ssh_keys as "<type> <key>" (GitHub's REST API, "Get GitHub meta information")
    github = [f"{parts[1]} {parts[2]}" for parts in (line.split() for line in reviewed.splitlines())
              if len(parts) >= 3 and parts[0] == "github.com"]
    boot.urllib.request.urlopen = lambda url, timeout=0: contextlib.nullcontext(io.BytesIO(json.dumps({"ssh_keys": github}).encode()))
    known = lambda text: (json.dumps({"data": {"ssh_known_hosts": text}}), 0)                                  # noqa: E731
    extra = "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHJldmlld2VyLTItbm90LWdpdGh1YnMta2V5LWF0LWFsbA\n"

    def run_main(fake: Fake) -> tuple[int, str]:
        out = io.StringIO()
        real = boot.Cluster
        boot.Cluster = lambda a: fake
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                rc = boot.main(["--target", "crc", "repo-credential", "--key-file", str(key_file)])
        finally:
            boot.Cluster = real
        return rc, out.getvalue()

    def secret_writes(fake: Fake) -> list[tuple[str, ...]]:
        return [c for c in fake.calls if c[0] in ("create", "apply", "replace", "patch")]

    fake = Fake({("get", "configmap", name): known(reviewed + extra)})
    fake.scope = "cred-extra"
    rc, said = run_main(fake)
    check(rc == 1 and not secret_writes(fake),
          f"a known-hosts file with one more github.com key than the reviewed one: refused, no Secret written ({secret_writes(fake)})")

    marker = "c2VjcmV0LWJ5dGVzLW9mLXRoZS1kZXBsb3kta2V5"
    fake = Fake({("get", "configmap", name): known(reviewed),
                 ("create",): (f'Error from server (Invalid): Secret "cmapi-cluster-configs-repo" is invalid: data: "{marker}"', 1)})
    fake.scope = "cred-failed"
    rc, said = run_main(fake)
    check(rc == 1 and marker not in said and "Invalid" in said,
          f"a failed create: the reason shown, not kubectl's words ({said.strip().splitlines()[-1][:160] if said.strip() else ''!r})")

    live_uid = "66666666-6666-4666-8666-666666666666"
    # A reason kubectl's stderr chooses is not a reason (Codex's final pass): only one of the API server's own is shown.
    for case, answers, receipted in (
            ("create", {("get", "configmap", name): known(reviewed),
                        ("create",): ("Error from server (SYNTHETIC_PRIVATE_MARKER): refused", 1)}, False),
            ("update", {("get", "configmap", name): known(reviewed), ("get", "secret", "cmapi-cluster-configs-repo"): (live_uid, 0),
                        ("apply",): ("Error from server (SYNTHETIC_PRIVATE_MARKER): refused", 1)}, True)):
        fake = Fake(answers)
        fake.scope = f"cred-marker-{case}"
        if receipted:
            boot.Receipts(fake.scope).record(("", "Secret", "cmapi-argocd", "cmapi-cluster-configs-repo"), live_uid)
        rc, said = run_main(fake)
        check(rc == 1 and "SYNTHETIC_PRIVATE_MARKER" not in said and "kubectl exit 1" in said,
              f"a failed {case} whose stderr names its own reason: neither output stream shows it "
              f"({said.strip().splitlines()[-1][:110] if said.strip() else ''!r})")
    fake = Fake({("get", "configmap", name): known(reviewed),
                 ("get", "secret", "cmapi-cluster-configs-repo"): (live_uid, 0),
                 ("get", "Secret", "cmapi-cluster-configs-repo"): (json.dumps({"metadata": {"uid": live_uid}}), 0)})
    fake.scope = "cred-update"
    boot.Receipts(fake.scope).record(("", "Secret", "cmapi-argocd", "cmapi-cluster-configs-repo"), live_uid)
    rc, said = run_main(fake)
    sent = [json.loads(s) for c, s in zip(fake.calls, fake.stdin) if c[0] == "apply"]
    check(rc == 0 and len(sent) == 1 and sent[0]["metadata"].get("uid") == live_uid,
          f"an update of this tooling's Secret names the uid it checked ({[s['metadata'].get('uid') for s in sent]})")
    secret_line = key_file.read_text().splitlines()[2][:24]         # a line of the key's own random body
    check(secret_line not in said and all(secret_line not in " ".join(c) for c in fake.calls),
          "and neither the output nor any argument holds the key")
    for f in (key_file, key_file.with_suffix(".pub")):
        f.unlink()



# ------------------------------------------------------------------------------------------- the CRC target and a reinstall (M2, M3)
def pinned_context(bindir: Path, tmp: Path) -> None:
    """#1079's review, M2: on CRC, every call after the server check names the context checked and CRC's server, so a context
    switched in another shell meanwhile changes nothing; and --environment crc is refused on kind before any call."""
    import argparse
    log, state = tmp / "pinned-calls", tmp / "current-context"
    state.write_text("ctx-a\n")
    oc = stub(bindir, "oc-pinned", f'echo "oc $*" >> {log}\ncase "$*" in "config current-context") cat {state};; '
                                   '*"whoami --show-server") echo https://api.crc.testing:6443;; esac\n')
    old = os.environ.get("CMAPI_OC")
    os.environ["CMAPI_OC"] = str(oc)
    try:
        c = boot.Cluster(argparse.Namespace(target="crc", context="", kubeconfig=None))
        c.guard()
        state.write_text("ctx-b\n")                       # another shell: oc config use-context ctx-b
        c.run("get", "namespace", "cmapi-argocd", "--ignore-not-found", "-o", "name")
    finally:
        os.environ.pop("CMAPI_OC") if old is None else os.environ.__setitem__("CMAPI_OC", old)
    calls = log.read_text().splitlines()
    check(calls[-1] == f"oc --context ctx-a --server {boot.CRC_SERVER} get namespace cmapi-argocd --ignore-not-found -o name",
          f"crc: a call after the check names the context checked and CRC's server ({calls[-1]!r})")

    real = boot.Cluster
    boot.Cluster = lambda a: (_ for _ in ()).throw(boot.Stop("no cluster in a stub test"))
    try:
        with open(os.devnull, "w") as quiet, contextlib.redirect_stderr(quiet):
            rc = boot.main(["--target", "kind", "--kubeconfig", "/dev/null", "install", "--environment", "crc"])
    except SystemExit as exc:
        rc = exc.code
    finally:
        boot.Cluster = real
    check(rc == 2, f"--target kind install --environment crc: a usage error before any call (exit {rc})")


def reinstall() -> None:
    """#1079's review, M2 and M3: a reinstall on CRC asks crc-guard for the requests of every workload, the ones there included (a
    Deployment's update starts its new pod before the old one stops), and writes nothing when refused; an update applies the uid
    it checked, so it cannot take over another object made at that name since."""
    import argparse
    deployment = next(d for d in boot.docs_of(boot.MANIFESTS / "bootstrap/20-argocd/argocd-core.yaml")
                      if d["kind"] == "Deployment" and d["metadata"]["name"] == "argocd-repo-server")
    there = {"metadata": {"uid": "77777777-7777-4777-8777-777777777777", "resourceVersion": "9"}}
    asked: list[list[str]] = []
    real = (boot.preflight, boot.top, boot.subprocess.run)
    boot.preflight = lambda c, a: [(deployment, there)]
    boot.top = lambda c, when: None

    def guard_says_no(argv, *args, **kwargs):
        asked.append([str(x) for x in argv])
        return subprocess.CompletedProcess(argv, 1, "", "")
    boot.subprocess.run = guard_says_no
    a = argparse.Namespace(environment=None, without_netpol=False)
    try:
        fake = Fake({}, target="crc")
        try:
            boot.install(fake, a)
            stopped = ""
        except boot.Stop as exc:
            stopped = str(exc)
        needs = [x[x.index("--needs") + 1] for x in asked if "headroom" in x]
        check(bool(stopped) and needs == [str(boot.requests_mi([deployment]))] and not writes(fake),
              f"crc: a reinstall asks for the requests of the workloads there too ({needs}, of {boot.requests_mi([deployment])} Mi), "
              f"and writes nothing when refused ({writes(fake)})")
        boot.subprocess.run = real[2]
        fake = Fake({}, target="kind")
        boot.install(fake, a)
        sent = [json.loads(s) for c, s in zip(fake.calls, fake.stdin) if c[0] == "apply"]
        check(len(sent) == 1 and sent[0]["metadata"].get("uid") == there["metadata"]["uid"],
              f"an update applies the uid it checked ({[s['metadata'].get('uid') for s in sent]})")
    finally:
        boot.preflight, boot.top, boot.subprocess.run = real


if __name__ == "__main__":
    sys.exit(main())
