#!/usr/bin/env python3
"""deploy/tests/argocd-proof-test.py: the guards of deploy/argocd-proof.py's approve-delete, and the request driver of its CRC path, on
stubs; no cluster, no cmapi. Needs PyYAML.

approve-delete is the one step that releases a namespace's deletion, so it refuses (the coordinator's ruling 1 in the deployment
design): the ApplicationSet absent, the Application not deleting, another Application deleting, and on CRC a cmapi request that is
not this namespace's delete awaiting_prune. When it does approve, the time it writes is not earlier than the deletion. The CRC driver
approves a request once, and stops on a state the request cannot leave. Prints one line per case; exit 1 on any failure."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("argocd_proof", ROOT / "deploy/argocd-proof.py")
proof = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proof)                                   # type: ignore[union-attr]
fails = 0
APP = "cluster-configs-crc-abc-argoproof-dev"


def check(ok: bool, what: str) -> None:
    global fails
    print(f"  {'ok  ' if ok else 'FAIL'} {what}")
    fails += not ok


class Fake:
    """Answers get applicationsets/applications as the case sets them; records annotate calls."""

    def __init__(self, appset: bool, apps: list[dict]):
        self.appset, self.apps, self.calls = appset, apps, []

    def run(self, *args: str, stdin: str | None = None, check: bool = True):
        self.calls.append(args)
        out = ""
        if args[:2] == ("get", "applicationsets.argoproj.io"):
            out = "applicationset.argoproj.io/cluster-configs-crc" if self.appset else ""
        elif args[:2] == ("get", "applications.argoproj.io") and len(args) > 2 and not args[2].startswith("-"):
            out = json.dumps(next((a for a in self.apps if a["metadata"]["name"] == args[2]), None) or "") if any(
                a["metadata"]["name"] == args[2] for a in self.apps) else ""
        return subprocess.CompletedProcess(args, 0, out, "")

    def json(self, *args: str):
        return {"items": self.apps}


def app(name: str, deleting: str | None) -> dict:
    meta = {"name": name, **({"deletionTimestamp": deleting} if deleting else {})}
    return {"metadata": meta, "status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy"}}}


def refused(case: str, fake: Fake, request_check=None, why: str = "") -> None:
    try:
        proof.approve_delete(fake, "cluster-configs-crc", APP, request_check)
        check(False, f"refused: {case}")
    except proof.Stop as exc:
        annotated = [c for c in fake.calls if c[0] == "annotate"]
        check(why in str(exc) and not annotated, f"refused, and nothing annotated: {case} ({str(exc)[:90]})")


def scale_lost_namespace() -> None:
    """scale() measures that Delete=confirm holds every namespace of one removal merge: one namespace Terminating before any approval
    stops the stage, and nothing is approved (#1079's review, M5). Stubs: cmapi's application_name, the renderer, top and the repo."""
    sync = types.ModuleType("cmapi.core.sync")
    sync.application_name = lambda template, cid, ns: template.format(clusterId=cid.lower(), namespace=ns)   # type: ignore[attr-defined]
    sys.modules["cmapi.core.sync"] = sync
    proof.render = lambda cfg, cid, ns: {f"clusters/{cid}/namespaces/{ns}/namespace.yaml": "kind: Namespace\n"}
    proof.boot.top = lambda c, when: None
    names = [f"abc-scale{i:02d}-rnd" for i in (1, 2, 3)]

    class Cluster:
        def __init__(self):
            self.removed, self.calls = False, []

        def run(self, *args: str, stdin: str | None = None, check: bool = True):
            self.calls.append(args)
            out = ""
            if args[:2] == ("get", "namespace"):
                approved = any(c[0] == "annotate" for c in self.calls)
                out = "" if approved else ("Terminating" if args[2] == names[1] else "Active")
            return subprocess.CompletedProcess(args, 0, out, "")

        def json(self, *args: str):
            if any(c[0] == "annotate" for c in self.calls):
                return {"items": []}                               # approved: the Applications go
            status = {"sync": {"status": "Synced", "revision": "abc"}, "health": {"status": "Healthy"}}
            deleting = {"deletionTimestamp": "2026-12-09T08:00:00Z"} if self.removed else {}
            return {"items": [{"metadata": {"name": f"cluster-configs-kind-{ns}", **deleting}, "status": status} for ns in names]}

    class Repo:
        def __init__(self, c: Cluster):
            self.c = c

        def merge(self, message: str, files: dict) -> str:
            self.c.removed = all(v is None for v in files.values())
            return "abc"
    c = Cluster()
    try:
        proof.scale(c, None, "KIND", len(names), Repo(c))
        stopped = ""
    except proof.Stop as exc:
        stopped = str(exc)
    approvals = [x for x in c.calls if x[0] == "annotate"]
    check(names[1] in stopped and "not Active before any approval" in stopped, f"a namespace not held stops the stage ({stopped[:120]!r})")
    check(not approvals, f"and approves nothing ({len(approvals)} annotation(s))")


def main() -> int:
    print("approve-delete:")
    deleting = "2026-12-09T08:00:00Z"
    refused("the ApplicationSet is absent", Fake(False, [app(APP, deleting)]), why="is absent")
    refused("the Application is not deleting", Fake(True, [app(APP, None)]), why="is not deleting")
    refused("the Application does not exist", Fake(True, []), why="is not deleting")
    refused("another Application is deleting too", Fake(True, [app(APP, deleting), app("cluster-configs-crc-other-dev", deleting)]),
            why="other Applications are deleting")
    refused("the cmapi request is not awaiting_prune", Fake(True, [app(APP, deleting)]),
            lambda: "request req-1 is synced for abc-argoproof-dev, not a delete awaiting_prune", why="not a delete awaiting_prune")
    fake = Fake(True, [app(APP, deleting), app("cluster-configs-crc-neighbour-dev", None)])
    proof.approve_delete(fake, "cluster-configs-crc", APP, lambda: None)
    notes = [c for c in fake.calls if c[0] == "annotate"]
    stamp = notes[0][-2].split("=", 1)[1] if notes else ""
    check(len(notes) == 1 and notes[0][2] == APP and notes[0][-1] == "--overwrite", f"approved: one annotation, on {APP} alone")
    check(stamp >= deleting, f"the approval ({stamp}) is not earlier than the deletion ({deleting})")

    print("the CRC request driver:")

    class Api:
        def __init__(self, states: list[str]):
            self.states, self.approvals = states, 0

        def call(self, method: str, path: str, token: str, body=None, headers=None, timeout: int = 130):
            if path.endswith(":approve"):
                self.approvals += 1
                return 200, {}, {}
            return 200, {}, {"status": self.states.pop(0) if len(self.states) > 1 else self.states[0]}
    proof.time.sleep = lambda s: None                                # no waiting in a stub test
    api = Api(["pending_approval", "pending_approval", "approved", "pr_open", "merged", "awaiting_prune"])
    proof.drive(api, "requester", "approver", "req-1", {"awaiting_prune"}, 60)
    check(api.approvals == 1, f"a request waiting for approval is approved once ({api.approvals})")
    api = Api(["pending_approval", "rejected"])
    try:
        proof.drive(api, "requester", "approver", "req-2", {"synced"}, 60)
        check(False, "a rejected request stops the proof")
    except proof.Stop as exc:
        check("rejected" in str(exc), "a rejected request stops the proof")
    api = Api(["merged", "sync_failed"])
    try:
        proof.drive(api, "requester", "approver", "req-3", {"synced"}, 60)
        check(False, "a sync_failed request stops the proof")
    except proof.Stop as exc:
        check("sync_failed" in str(exc), "a sync_failed request stops the proof")

    print("the scale stage (kind):")
    scale_lost_namespace()
    print(f"{fails} failure(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
