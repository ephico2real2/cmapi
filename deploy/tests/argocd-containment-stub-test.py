#!/usr/bin/env python3
"""deploy/tests/argocd-containment-stub-test.py: deploy/tests/argocd-containment-test.sh's own guards, on a stub kubectl; no cluster.
Needs PyYAML.

The containment test runs on a shared kind cluster, so it must never delete or overwrite what it did not create, and a probe that
failed must never pass as a denial (#1079's review, M4 and M5):
  - a refusal before its first write (--installed with the policy missing; a namespace acn-* there and not terminating; in CI form,
    any object of the bootstrap files already there) deletes nothing and writes nothing;
  - when a create fails part-way, the cleanup deletes only what this run created, each object by its own uid as a precondition;
  - a `kubectl auth can-i` that printed nothing (an error: kubectl exits 1 then too) is a failure, never the denial it looks like.
Prints one line per case; exit 1 on any failure."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy/tests/argocd-containment-test.sh"
fails = 0

# The stub: answers each kubectl call from the scenario in $STUB_SCENARIO (JSON) and logs it, with its stdin, to $STUB_LOG.
STUB = r'''
import json, os, sys
import yaml
args = [a for a in sys.argv[1:] if not a.startswith("--kubeconfig")]
sc = json.loads(os.environ["STUB_SCENARIO"])
stdin = sys.stdin.read() if "-" in args else ""
calls = sum(1 for _ in open(os.environ["STUB_LOG"]))
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(json.dumps({"args": args, "stdin": stdin}) + "\n")
POLICY = "ValidatingAdmissionPolicy 'cmapi-argocd-managed-only' with binding 'cmapi-argocd-managed-only' denied request"
def out(text="", rc=0, err=""):
    sys.stdout.write(text); sys.stderr.write(err); sys.exit(rc)
if args[:2] == ["config", "current-context"]:
    out("kind-stub\n")
if args[0] == "get":
    if "-f" in args:                                   # get -f FILE --ignore-not-found -o name: what is there of a file
        name = os.path.basename(args[args.index("-f") + 1])
        out("".join(line + "\n" for line in sc.get("present_files", {}).get(name, [])))
    what = " ".join(args[1:3])
    if what in sc.get("present", {}):
        out(sc["present"][what])
    out("")
if args[0] == "wait":
    out("", sc.get("wait_rc", 0), "timed out waiting for the condition\n" if sc.get("wait_rc") else "")
if args[0] == "create":
    src = args[args.index("-f") + 1]
    docs = [d for d in yaml.safe_load_all(stdin if src == "-" else open(src).read()) if d]
    printed, rc, err = [], 0, ""
    for d in docs:
        name = d["metadata"]["name"]
        if name in sc.get("already_exists", []):
            rc, err = 1, err + f'Error from server (AlreadyExists): {d["kind"]} "{name}" already exists\n'
            continue
        uid = "%08d-0000-4000-8000-%012d" % (calls, len(printed))
        printed.append("|".join([d["apiVersion"], d["kind"], d["metadata"].get("namespace", ""), name, uid]) + "\n")
        if "-o" in args and "jsonpath" not in args[args.index("-o") + 1]:
            printed[-1] = f'{d["kind"].lower()}/{name}\n'
    out("".join(printed), rc, err)
if args[:2] == ["auth", "can-i"]:
    probe = " ".join(a for a in args[2:] if not a.startswith("--as"))
    if probe == sc.get("can_i_error"):
        out("", 1, "error: the server could not be reached\n")
    out("no\n", 1)
if "--dry-run=server" in args:
    out("", 1, f"Error from server (Forbidden): admission webhook: {POLICY}: failed expression\n")
out("")
'''


def check(ok: bool, what: str) -> None:
    global fails
    print(f"  {'ok  ' if ok else 'FAIL'} {what}")
    fails += not ok


def run(tmp: Path, scenario: dict, *mode: str) -> tuple[subprocess.CompletedProcess, list[dict]]:
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    stub = bindir / "kubectl"
    stub.write_text(f"#!{sys.executable}\n" + STUB)
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    log = tmp / "calls.jsonl"
    log.write_text("")
    p = subprocess.run(["bash", str(SCRIPT), str(tmp / "kubeconfig"), *mode], capture_output=True, text=True, timeout=120,
                       stdin=subprocess.DEVNULL,
                       env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "STUB_LOG": str(log),
                            "STUB_SCENARIO": json.dumps(scenario)})
    return p, [json.loads(line) for line in log.read_text().splitlines()]


def writes(calls: list[dict]) -> list[list[str]]:
    """Every call that changes the cluster: a create, an apply, a label, a delete, except a server dry run."""
    return [c["args"] for c in calls if c["args"][0] in ("create", "apply", "delete", "label", "annotate", "patch", "replace")
            and "--dry-run=server" not in c["args"]]


def main() -> int:
    vap = "validatingadmissionpolicy.admissionregistration.k8s.io/cmapi-argocd-managed-only\n"
    installed = {"present": {"validatingadmissionpolicy cmapi-argocd-managed-only": vap,
                             "validatingadmissionpolicy/cmapi-argocd-managed-only --ignore-not-found": vap,
                             "clusterrole/cmapi-argocd-application-controller --ignore-not-found":
                                 "clusterrole.rbac.authorization.k8s.io/cmapi-argocd-application-controller\n",
                             "clusterrolebinding/cmapi-argocd-application-controller --ignore-not-found":
                                 "clusterrolebinding.rbac.authorization.k8s.io/cmapi-argocd-application-controller\n"}}
    with tempfile.TemporaryDirectory(prefix="argocd-containment-stub-") as d:
        tmp = Path(d)

        print("a refusal before the first write writes nothing and deletes nothing:")
        p, calls = run(tmp, {}, "--installed")
        check(p.returncode == 2 and not writes(calls), f"--installed with no policy: exit {p.returncode}, writes {writes(calls)}")
        scenario = {**installed, "present": {**installed["present"], "ns acn-managed": "|acn-managed"}, "wait_rc": 1}
        p, calls = run(tmp, scenario, "--installed")
        check(p.returncode != 0 and not writes(calls),
              f"a namespace acn-managed there, not terminating: exit {p.returncode}, writes {writes(calls)}")
        p, calls = run(tmp, {"present_files": {"20-controller-rbac.yaml": [
            "clusterrolebinding.rbac.authorization.k8s.io/cmapi-argocd-application-controller"]}})
        check(p.returncode == 2 and not writes(calls),
              f"CI form, a ClusterRoleBinding of the files already there: exit {p.returncode}, writes {writes(calls)}")

        print("a failed create cleans up only what this run created:")
        p, calls = run(tmp, {"already_exists": ["cmapi-argocd-managed-only"]})
        created = [c for c in calls if c["args"][0] == "create"]
        deletes = [c for c in calls if c["args"][:2] == ["delete", "--raw"]]
        named = [c["args"][2] for c in deletes]
        check(p.returncode != 0 and named == ["/api/v1/namespaces/cmapi-argocd"],
              f"the policy's file failed: only the namespace this run created is deleted ({named}, exit {p.returncode})")
        body = json.loads(deletes[0]["stdin"]) if deletes else {}
        check(bool(created) and body.get("preconditions", {}).get("uid", "").count("-0000-4000-8000-") == 1,
              f"by its uid as a precondition ({body})")
        check(not [c for c in calls if c["args"][0] == "delete" and c["args"][1] != "--raw"],
              "and nothing is deleted by name alone")

        print("a fixture namespace someone made after the check:")
        p, calls = run(tmp, {**installed, "already_exists": ["acn-managed"]}, "--installed")
        quota = [c for c in calls if c["args"][0] == "create" and "ResourceQuota" in c["stdin"]]
        deletes = [c["args"] for c in calls if c["args"][0] == "delete" and "--dry-run=server" not in c["args"]]
        check(p.returncode != 0 and not quota and not deletes,
              f"acn-managed answers AlreadyExists: no quota is sent into it and nothing is deleted (exit {p.returncode}, "
              f"quota creates {len(quota)}, deletes {deletes})")

        print("a can-i probe that failed is not a denial:")
        p, calls = run(tmp, {**installed, "can_i_error": "impersonate users"}, "--installed")
        line = next((x for x in p.stdout.splitlines() if "can-i impersonate users" in x), "")
        check(line.strip().startswith("FAIL"), f"an empty answer with exit 1: {line.strip()!r}")
        line = next((x for x in p.stdout.splitlines() if "can-i impersonate groups" in x), "")
        check(line.strip().startswith("ok"), f"a real 'no' with exit 1 is still a denial: {line.strip()!r}")
        deletes = [c["args"][2] for c in calls if c["args"][:2] == ["delete", "--raw"]]
        check(deletes == ["/api/v1/namespaces/acn-managed/resourcequotas/acn-quota", "/api/v1/namespaces/acn-unmanaged",
                          "/api/v1/namespaces/acn-managed"] and not [c for c in writes(calls) if c[0] not in ("create", "delete")],
              f"--installed: the cleanup deletes its three fixtures, in reverse, and nothing installed ({deletes})")
    print(f"{fails} failure(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
