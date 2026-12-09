#!/usr/bin/env python3
"""deploy/tests/argocd-proof-test.py: the guards of deploy/argocd-proof.py's approve-delete, and the request driver of its CRC path, on
stubs; no cluster, no cmapi. Needs PyYAML.

approve-delete is the one step that releases a namespace's deletion, so it refuses (the coordinator's ruling 1 in the deployment
design): the ApplicationSet absent, the Application not deleting, and on CRC a cmapi request that is not this namespace's delete on CRC
awaiting_prune (clusterId included, #1079's review, H2). Another Application deleting is named, not refused (ruling 1). When it does
approve, it writes by the uid it inspected a time not earlier than the deletion. The CRC proof creates only its named namespace. The
CRC driver approves a request once, and stops on a state the request cannot leave. Prints one line per case; exit 1 on any failure."""
from __future__ import annotations

import contextlib
import importlib.util
import io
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
APP_UID = "33333333-3333-4333-8333-333333333333"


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


def app(name: str, deleting: str | None, uid: str = APP_UID) -> dict:
    meta = {"name": name, "uid": uid, **({"deletionTimestamp": deleting} if deleting else {})}
    return {"metadata": meta, "status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy"}}}


def approvals(fake: Fake) -> list[tuple[str, ...]]:
    """Each write that can carry argocd.argoproj.io/deletion-approved."""
    return [c for c in fake.calls if c[0] in ("annotate", "patch", "apply", "replace")]


def refused(case: str, fake: Fake, request_check=None, why: str = "") -> None:
    try:
        proof.approve_delete(fake, "cluster-configs-crc", APP, request_check)
        check(False, f"refused: {case}")
    except proof.Stop as exc:
        check(why in str(exc) and not approvals(fake), f"refused, and nothing approved: {case} ({str(exc)[:90]})")


def fake_sync() -> None:
    """cmapi's application_name, which the proof imports from cmapi: this test runs without cmapi on the path."""
    sync = types.ModuleType("cmapi.core.sync")
    sync.application_name = lambda template, cid, ns: template.format(clusterId=cid.lower(), namespace=ns)   # type: ignore[attr-defined]
    sys.modules["cmapi.core.sync"] = sync


@contextlib.contextmanager
def patched(**names):
    """The proof module's names replaced for the block, then put back."""
    old = {n: getattr(proof, n) for n in names}
    for n, v in names.items():
        setattr(proof, n, v)
    try:
        yield
    finally:
        for n, v in old.items():
            setattr(proof, n, v)


def cli_request_check(body: dict) -> str | None:
    """What `--target crc approve-delete abc-argoproof-dev --request req-1` checks the request with, given GET request's body."""
    captured = {}

    class Guarded:
        def __init__(self, a):
            pass

        def guard(self) -> None:
            pass

    class RequestApi:
        def __init__(self, base: str, ca: str):
            pass

        def call(self, method: str, path: str, token: str, *a, **k):
            return 200, {}, dict(body)
    with patched(Cluster=Guarded, Api=RequestApi, sign_in=lambda *a, **k: "token",
                 approve_delete=lambda c, appset, name, check: captured.update(check=check)):
        proof.main(["--target", "crc", "approve-delete", "abc-argoproof-dev", "--request", "req-1", "--ca", "/dev/null"])
    return captured["check"]()


def scale_lost_namespace() -> None:
    """scale() measures that Delete=confirm holds every namespace of one removal merge: one namespace Terminating before any approval
    stops the stage, and nothing is approved (#1079's review, M5). Stubs: cmapi's application_name, the renderer, top and the repo."""
    proof.render = lambda cfg, cid, ns: {f"clusters/{cid}/namespaces/{ns}/namespace.yaml": "kind: Namespace\n"}
    proof.boot.top = lambda c, when: None
    names = [f"abc-scale{i:02d}-rnd" for i in (1, 2, 3)]

    class Cluster:
        def __init__(self, lost: str | None):
            self.removed, self.calls, self.lost = False, [], lost

        def run(self, *args: str, stdin: str | None = None, check: bool = True):
            self.calls.append(args)
            out = ""
            if args[:2] == ("get", "namespace"):
                approved = any(c[0] in ("annotate", "patch") for c in self.calls)
                out = "" if approved else ("Terminating" if args[2] == self.lost else "Active")
            return subprocess.CompletedProcess(args, 0, out, "")

        def json(self, *args: str):
            if any(c[0] in ("annotate", "patch") for c in self.calls):
                return {"items": []}                               # approved: the Applications go
            status = {"sync": {"status": "Synced", "revision": "abc"}, "health": {"status": "Healthy"}}
            deleting = {"deletionTimestamp": "2026-12-09T08:00:00Z"} if self.removed else {}
            return {"items": [{"metadata": {"name": f"cluster-configs-kind-{ns}", "uid": f"uid-{ns}", **deleting}, "status": status}
                              for ns in names]}

    class Repo:
        def __init__(self, c: Cluster):
            self.c = c

        def merge(self, message: str, files: dict) -> str:
            self.c.removed = all(v is None for v in files.values())
            return "abc"
    c = Cluster(lost=names[1])
    try:
        proof.scale(c, None, "KIND", len(names), Repo(c))
        stopped = ""
    except proof.Stop as exc:
        stopped = str(exc)
    approvals = [x for x in c.calls if x[0] in ("annotate", "patch")]
    check(names[1] in stopped and "not Active before any approval" in stopped, f"a namespace not held stops the stage ({stopped[:120]!r})")
    check(not approvals, f"and approves nothing ({len(approvals)} approval(s))")
    c = Cluster(lost=None)
    proof.scale(c, None, "KIND", len(names), Repo(c))
    uids = [json.loads(x[x.index("-p") + 1])["metadata"]["uid"] if x[0] == "patch" else None
            for x in c.calls if x[0] in ("annotate", "patch")]
    check(uids == [f"uid-{ns}" for ns in names], f"every namespace held: each approved by the uid listed, as approve-delete does ({uids})")


def crc_run_guards() -> None:
    """The CRC run checks the stop line before its first write, sends tokens and passwords only to CRC's own front door and issuer,
    and never follows a redirect with a token."""
    import http.server
    import ssl
    import threading
    signed_in: list[str] = []

    class Guarded:
        def __init__(self, a):
            pass

        def guard(self) -> None:
            pass

        def run(self, *args: str, **kwargs):
            return subprocess.CompletedProcess(args, 0, "x", "")

    class Unreachable:
        def __init__(self, base: str, ca: str):
            pass

        def call(self, *args, **kwargs):
            return 503, {}, {}

    def refuse(c, needs):
        raise proof.Stop(f"crc-guard.py headroom refused {needs} Mi")
    real = getattr(proof.boot, "crc_headroom", None)
    proof.boot.crc_headroom = refuse
    try:
        with patched(Cluster=Guarded, Api=Unreachable, sign_in=lambda c, k, api, ca, uid: signed_in.append(uid) or "token"), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            rc = proof.main(["--target", "crc", "run", "--ca", "/dev/null"])
    finally:
        if real is None:
            del proof.boot.crc_headroom
        else:
            proof.boot.crc_headroom = real
    check(rc == 1 and "headroom refused" in err.getvalue() and not signed_in,
          f"run: the headroom check refuses before any sign-in or request ({rc}, signed in {signed_in})")

    for argv in (["run", "--ca", "/dev/null", "--api", "https://cmapi.example.net"],
                 ["approve-delete", "abc-argoproof-dev", "--request", "req-1", "--ca", "/dev/null", "--keycloak", "https://sso.example.net"]):
        with patched(Cluster=lambda a: (_ for _ in ()).throw(proof.Stop("no cluster in a stub test"))), \
                contextlib.redirect_stderr(io.StringIO()):
            try:
                rc = proof.main(["--target", "crc", *argv])
            except SystemExit as exc:
                rc = exc.code
        check(rc == 2, f"{argv[0]} {argv[-2]} {argv[-1]}: refused before any call; tokens and passwords go only to CRC's (exit {rc})")

    seen: list[str | None] = []

    class Quiet(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

    class Elsewhere(Quiet):
        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")
    target = http.server.HTTPServer(("127.0.0.1", 0), Elsewhere)

    class Redirects(Quiet):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{target.server_port}/stolen")
            self.end_headers()
    front = http.server.HTTPServer(("127.0.0.1", 0), Redirects)
    for s in (target, front):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        with patched(ssl=types.SimpleNamespace(create_default_context=lambda cafile=None: ssl.create_default_context())):
            code, _, _ = proof.Api(f"http://127.0.0.1:{front.server_port}", "/dev/null").call("GET", "/api/v1/requests/req-1", "TOKEN")
    finally:
        for s in (target, front):
            s.shutdown()
    check(code == 302 and not seen, f"a redirect from the front door is answered, not followed with the token ({code}, sent on {seen})")


def main() -> int:
    fake_sync()
    print("approve-delete:")
    deleting = "2026-12-09T08:00:00Z"
    refused("the ApplicationSet is absent", Fake(False, [app(APP, deleting)]), why="is absent")
    refused("the Application is not deleting", Fake(True, [app(APP, None)]), why="is not deleting")
    refused("the Application does not exist", Fake(True, []), why="is not deleting")
    refused("the cmapi request is not awaiting_prune", Fake(True, [app(APP, deleting)]),
            lambda: "request req-1 is synced for abc-argoproof-dev, not a delete awaiting_prune", why="not a delete awaiting_prune")
    other = "cluster-configs-crc-other-dev"
    fake, said, stopped = Fake(True, [app(APP, deleting), app(other, deleting, "44444444-4444-4444-8444-444444444444")]), io.StringIO(), ""
    with contextlib.redirect_stdout(said):
        try:
            proof.approve_delete(fake, "cluster-configs-crc", APP, lambda: None)
        except proof.Stop as exc:
            stopped = str(exc)
    check(not stopped and len(approvals(fake)) == 1 and other in said.getvalue(),
          f"two deliberate deletes at once: this one approved on its request, the other named (ruling 1) ({stopped[:80]!r})")
    fake = Fake(True, [app(APP, deleting), app("cluster-configs-crc-neighbour-dev", None, "55555555-5555-4555-8555-555555555555")])
    proof.approve_delete(fake, "cluster-configs-crc", APP, lambda: None)
    notes = approvals(fake)
    body = json.loads(notes[0][notes[0].index("-p") + 1]) if notes and "-p" in notes[0] else {}
    check(len(notes) == 1 and notes[0][:3] == ("patch", "applications.argoproj.io", APP)
          and body.get("metadata", {}).get("uid") == APP_UID,
          f"approved: one write, on {APP} alone, by the uid it inspected ({notes})")
    stamp = body.get("metadata", {}).get("annotations", {}).get(proof.DELETION_APPROVED, "")
    check(stamp >= deleting, f"the approval ({stamp}) is not earlier than the deletion ({deleting})")
    ahead = "2099-01-01T00:00:00Z"                                 # the API server's clock far ahead of this machine's
    fake = Fake(True, [app(APP, ahead)])
    proof.approve_delete(fake, "cluster-configs-crc", APP, lambda: None)
    notes = approvals(fake)
    sent = json.loads(notes[0][notes[0].index("-p") + 1]) if notes and "-p" in notes[0] else {}
    stamp = sent.get("metadata", {}).get("annotations", {}).get(proof.DELETION_APPROVED, "")
    check(stamp >= ahead, f"a deletion stamped later than this machine's clock: the approval is not earlier than it ({stamp})")

    print("the CRC request check (approve-delete --request):")
    request = {"requestId": "req-1", "clusterId": "CRC", "namespace": "abc-argoproof-dev", "action": "delete", "status": "awaiting_prune"}
    check(cli_request_check(request) is None, "a delete of this namespace on CRC awaiting_prune allows it")
    for field, value in (("clusterId", "OTHER"), ("namespace", "abc-other-dev"), ("action", "create"), ("status", "synced"),
                         ("requestId", "req-2")):
        why = cli_request_check({**request, field: value})
        check(bool(why), f"{field} {value}: refused ({(why or '')[:90]})")

    print("the CRC proof's namespace:")
    with patched(Cluster=lambda a: (_ for _ in ()).throw(proof.Stop("no cluster in a stub test"))), \
            contextlib.redirect_stderr(io.StringIO()):
        try:
            rc = proof.main(["--target", "crc", "run", "--ca", "/dev/null", "--namespace", "payments-dev"])
        except SystemExit as exc:
            rc = exc.code
    check(rc == 2, f"run --namespace payments-dev on CRC: a usage error before any call (exit {rc})")

    print("the CRC run's guards (#1079's review, M2):")
    crc_run_guards()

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
