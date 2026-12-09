#!/usr/bin/env python3
"""deploy/tests/argocd-bootstrap-test.py: deploy/argocd-bootstrap.py's guards, on stubs; no cluster. Needs PyYAML.

  - --target crc stops at the server check when oc talks to any other server, before any other call (the scripts' rule for CRC,
    deploy/kind-import/common.sh check_hub), and --target kind stops when a node is not kind's.
  - An object of the install that is there without this install's receipt stops the install before its first write.
  - A rollback deletes an object only when the live uid is its receipt's, and sends that uid and the live resourceVersion as
    preconditions; anything else at that name is left and named.
  - A rollback stops while an Application exists, unless --orphan-applications, which deletes each ApplicationSet with its
    Applications orphaned and each Application with its finalizer removed first.
Prints one line per case; exit 1 on any failure."""
from __future__ import annotations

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
        self.stdin: list[str | None] = []

    def run(self, *args: str, stdin: str | None = None, check: bool = True, attempts: int = 4):
        self.calls.append(args)
        self.stdin.append(stdin)
        out, rc = next((v for k, v in sorted(self.answers.items(), key=lambda kv: -len(kv[0])) if args[:len(k)] == k), ("", 0))
        if check and rc:
            raise boot.Stop(f"{args}: rc {rc}")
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
    stub(bindir, "oc", f'echo "oc $*" >> {log}\ncase "$*" in "whoami --show-server") echo https://api.other.example:6443;; esac\n')
    p = subprocess.run([sys.executable, str(SCRIPT), "--target", "crc", "preflight"], capture_output=True, text=True,
                       env={**os.environ, "CMAPI_OC": str(bindir / "oc")})
    calls = log.read_text().splitlines() if log.exists() else []
    check(p.returncode == 1 and "not CRC" in p.stderr, f"crc: another server stops the run ({p.stderr.strip()[:120]})")
    check(calls == ["oc whoami --show-server"], f"crc: nothing is called after the server check ({calls})")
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
    fake = Fake({**answers, ("get", "crd", "applicationsets.argoproj.io"): ("crd", 0),
                 ("get", "applicationsets.argoproj.io"): (json.dumps({"items": [{"metadata": {"name": "cluster-configs-crc"}}]}), 0)})
    boot.orphan_applications(fake)
    ops = [c for c in fake.calls if c[0] in ("delete", "patch")]
    check(ops[0][:3] == ("delete", "applicationsets.argoproj.io", "cluster-configs-crc") and "--cascade=orphan" in ops[0],
          f"the ApplicationSet goes with its Applications orphaned ({ops[0] if ops else None})")
    check(ops[1][0] == "patch" and '"value":[]' in ops[1][-1] and ops[2][0] == "delete",
          "each Application loses its finalizer before its delete, so what it delivered stays")
    print(f"{fails} failure(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
