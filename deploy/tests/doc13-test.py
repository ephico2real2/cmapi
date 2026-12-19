#!/usr/bin/env python3
"""docs/13's run, read: what it says is what the wave's rulings and the owner's requirements say, and every path and subcommand it names exists. A runbook is run by hand, so nothing else holds it.
Then its blocks, run: each step in a plain bash, as pasted, on stubs of oc, git, sleep and every script, with each command it runs failing in turn. Each failure must end the step, leave the shell alive, write the stop
file and make the next step refuse. Then the same checks on mutants of the document: a mutant that passes is a rule this test cannot fail on. Then step 12 again with its background watch logging late (#118). No cluster. usage: doc13-test.py [<docs/13 file>] [--namespaces-only]. DOC13_BASH names another bash. Exit 1 on any failure."""
import functools, os, re, select, shutil, stat, subprocess, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ARGS = [arg for arg in sys.argv[1:] if arg != "--namespaces-only"]
PATH = ARGS[0] if ARGS else os.path.join(ROOT, "docs/13-crc-deployment.md")
DOC = open(PATH).read()
GUARD = open(os.path.join(ROOT, "deploy/crc-guard.py")).read()
PROOF = open(os.path.join(ROOT, "deploy/crc-proof.sh")).read()
MANIFESTS = os.path.join(ROOT, "deploy/manifests")


# Stands in for every command the run calls: logs its call, fails when that call is FAIL, and answers what the blocks read.
# STUB_WATCH_DELAY holds back the log of a watch, which runs in the background, as a busy machine does (#118). /bin/sleep, since sleep here is this stub.
STUB = r'''#!/usr/bin/env bash
key="$(basename "$0") $*"
case "$key" in "crc-guard.py watch "*) [ -z "${STUB_WATCH_DELAY:-}" ] || /bin/sleep "$STUB_WATCH_DELAY";; esac
# The proof is given the run's start in its environment (#425), which the call's key does not show.
case "$key" in "crc-proof.sh "*) printf '%s\n' "${CMAPI_PROOF_SINCE-unset}" >>"$CALLS.since";; esac
printf '%s\n' "$key" >>"$CALLS"
[ "$key" != "$FAIL" ] || exit 7
case "$key" in
  "crc-guard.py gate "*) [ ! -e "$2" ]; exit;;
  "crc-guard.py issuer") exit "$STUB_ISSUER";;
  "crc-guard.py preflight "*) printf '%s\n' "$PREFLIGHT";;
  "git status"*) printf '%s' "${STUB_DIRTY:-}";;
  "oc get sa "*) echo x;;
  "oc get secret cmapi-git-bot "*) echo present;;
  "oc get ns cmapi-imports"*|"oc get clusterrole,"*) printf '%s' "${STUB_LISTED:-}";;
esac
exit 0
'''


RUN_START = "2026-11-18T16:34:15Z"
CHECK_TOKEN = "oc get secret cmapi-reader-token -n cmapi-system"
DELETE_TOKEN = "oc delete secret cmapi-reader-token -n cmapi-system"
PREFLIGHT = RUN_START + " request headroom 3250 Mi, this step needs 768 Mi, leaving 2482 Mi; the stop line is 2048 Mi\nnote    : namespace cmapi-system exists: it is cmapi's only if an earlier step of this run made it"


def run_to_the_end(cmd, timeout=120, **kwargs):
    """subprocess.run that also outlasts everything cmd left in the background, so that none of it can log once this has returned (#118).
    Every descendant inherits the pipe's write end, and the read end sees end-of-file only when the last of them has gone. `wait` in the script cannot do this: a step's job is a child of the step's subshell."""
    read_end, write_end = os.pipe()
    try:
        try:
            done = subprocess.run(cmd, pass_fds=(write_end,), timeout=timeout, **kwargs)
        finally:
            os.close(write_end)
        if not select.select([read_end], [], [], timeout)[0]:
            raise TimeoutError(f"something {cmd} began is still running {timeout} s after it ended")
        return done
    finally:
        os.close(read_end)


def run_blocks(doc, steps, only=None, watch_delay="", failing=""):
    """Each step, or those in only, run with each of its commands failing. One string per rule a failure broke. watch_delay is STUB_WATCH_DELAY.
    failing narrows the failures to the commands starting so, and leaves out the dirty checkout: the late-watch checks run on every push and need no more."""
    out = []
    prelude = re.search(r"^## The run\n.*?```bash\n(.*?)```", doc, re.S | re.M)[1]
    work = tempfile.mkdtemp(prefix="doc13-run.")
    try:
        bin_dir = os.path.join(work, "bin"); deploy = os.path.join(work, "deploy"); os.mkdir(bin_dir); os.mkdir(deploy)
        names = [os.path.join(bin_dir, n) for n in ("oc", "git", "sleep")] + [os.path.join(deploy, "crc-guard.py")]
        names += [os.path.join(work, p) for p in set(re.findall(r"\b(?:deploy|examples)/[\w./-]+\.sh", "\n".join(steps.values())))]
        for n in names:
            os.makedirs(os.path.dirname(n), exist_ok=True)
            with open(n, "w") as f:
                f.write(STUB)
            os.chmod(n, os.stat(n).st_mode | stat.S_IXUSR)
        run_dir = os.path.join(work, "deploy", "rendered", "wave1-run"); os.makedirs(run_dir)
        stop = os.path.join(run_dir, "stop"); calls = os.path.join(work, "calls"); calls_next = calls + ".next"; script = os.path.join(work, "script")
        # Step 2's record, as crc-guard.py preflight prints it: its first time is the run's start, which step 23 gives the proof (#425).
        # Written here too, so that a step run alone finds what step 2 leaves.
        with open(os.path.join(run_dir, "preflight.txt"), "w") as f:
            f.write(PREFLIGHT + "\n")
        # What the issuer must answer for each step to pass, and what it must stop on.
        passes = {4: 10, 15: 10, 18: 0}
        wrong = {4: (0, 20), 15: (0, 20), 18: (10, 20)}

        def go(n, fail="", last="watch ended rc=0", then_next=True, **env):
            for f in (stop, calls, calls_next, calls + ".since"):
                if os.path.exists(f): os.unlink(f)
            with open(os.path.join(run_dir, "watch.log"), "w") as f:
                f.write(last + "\n")
            # The prelude with nothing failing: it defines what the steps use. Then the step, and the next step, pasted later, logging elsewhere.
            # A process keeps the CALLS it was forked with, so what the step began logs as the step's however late: a mark in one file would date a call by when it logged, not by who began it (#118).
            with open(script, "w") as f:
                f.write(prelude + "\n" + 'echo prelude >>"$CALLS"\n' + steps[n] + 'echo SURVIVED; export CALLS="$CALLS.next"\n' + (steps.get(n + 1, "") if then_next else "") + "echo SURVIVED_NEXT\n")
            r = run_to_the_end([os.environ.get("DOC13_BASH", "bash"), script], cwd=work, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                               env={**os.environ, "PATH": bin_dir + os.pathsep + os.environ["PATH"], "CALLS": calls, "FAIL": fail, "STUB_WATCH_DELAY": watch_delay, "STUB_ISSUER": str(env.pop("issuer", passes.get(n, 10))), "PREFLIGHT": PREFLIGHT, **env})
            log = open(calls).read().splitlines() if os.path.exists(calls) else []
            go.since = open(calls + ".since").read().splitlines() if os.path.exists(calls + ".since") else []
            at = log.index("prelude") if "prelude" in log else 0
            after = open(calls_next).read().splitlines() if os.path.exists(calls_next) else []
            return r, log[at + 1:], after, os.path.exists(stop)

        def stopped_right(label, n, r, step_calls, after, was_stopped, fail=""):
            alive = "SURVIVED_NEXT" in r.stdout
            if not alive: out.append(f"{label}: the shell did not survive step {n}")
            if not was_stopped: out.append(f"{label}: step {n} wrote no stop file")
            allowed = ("crc-guard.py gate ",) + (("crc-guard.py import-wait ",) if n + 1 == 16 else ())
            ran = [c for c in after if not c.startswith(allowed)]
            if ran: out.append(f"{label}: the step after {n} ran {ran[0][:80]}")
            if fail in step_calls:
                # What may still follow a failure: the same read retried, the realm sync's log, and a watch begun in the background just before, judged next.
                late = [c for c in step_calls[step_calls.index(fail) + 1:] if c != fail and c != "oc logs job/cmapi-realm-sync -n cmapi" and not c.startswith(("sleep ", "crc-guard.py watch "))]
                if late: out.append(f"{label}: step {n} ran on after it failed: {late[0][:80]}")
                # Where a watch's line falls says nothing, since it logs when it gets there. That it logged at all says it began, and only `watching`, the check on it, may fail with one begun.
                begun = [c for c in step_calls if c.startswith("crc-guard.py watch ")]
                if begun and not fail.startswith("crc-guard.py watching "): out.append(f"{label}: step {n} began the watch all the same")

        for n in sorted(only or steps):
            r, step_calls, after, was_stopped = go(n, then_next=False)
            if was_stopped or "SURVIVED_NEXT" not in r.stdout:
                out.append(f"step {n} does not pass when nothing fails: {r.stdout[-200:]} {r.stderr[-200:]}")
                continue
            for key in sorted(set(step_calls)):
                if key.startswith("crc-guard.py watch ") or not key.startswith(failing):      # a watch is in the background: `watching` is what sees it, in crc-guard-test.py
                    continue
                r2, sc, after2, st = go(n, fail=key)
                stopped_right(f"{key[:60]} failing", n, r2, sc, after2, st, fail=key)
                if n == 23 and DELETE_TOKEN in r2.stdout:
                    out.append("step 23 suggested deleting the legacy Secret after a failure")
                if n == 20 and key.startswith("oc wait job/") and "oc logs job/cmapi-realm-sync -n cmapi" not in sc:
                    out.append("a realm sync that failed lost its log")
            for bad in wrong.get(n, ()):
                r2, sc, after2, st = go(n, issuer=bad)
                stopped_right(f"the issuer answering {bad}", n, r2, sc, after2, st)
                if n == 15 and any(c.startswith("oc apply") for c in sc): out.append(f"the import was applied with the issuer answering {bad}")
            if n == 3:
                r2, sc, after2, st = go(n, STUB_LISTED="namespace/cmapi-system")
                stopped_right("something listed", n, r2, sc, after2, st)
            if n == 23:
                if any("cmapi-reader-token" in c for c in step_calls):
                    out.append("step 23 ran a command against the legacy Secret")
                if not 0 <= r.stdout.find(CHECK_TOKEN) < r.stdout.find(DELETE_TOKEN):
                    out.append("step 23 did not print the legacy Secret check and manual delete in order")
                # The proof was given step 2's first time, and nothing else (#425). With no record of step 2, the step stops.
                if go.since != [RUN_START]:
                    out.append(f"step 23 gives the proof CMAPI_PROOF_SINCE {go.since}, not step 2's first time {RUN_START}")
                os.unlink(os.path.join(run_dir, "preflight.txt"))
                r2, sc, after2, st = go(n)
                stopped_right("no preflight.txt from step 2", n, r2, sc, after2, st)
                if any(c.startswith("crc-proof.sh ") for c in sc): out.append("step 23 ran the proof with no record of the run's start")
                with open(os.path.join(run_dir, "preflight.txt"), "w") as f:
                    f.write(PREFLIGHT + "\n")
            if n == 24:
                r2, sc, after2, st = go(n, last="watch ended rc=3")
                stopped_right("a watch that ended rc=3", n, r2, sc, after2, st)
        if not failing:
            r2, sc, after2, st = go(1, STUB_DIRTY=" M x")
            if not st or "deploy/crc-trust.sh" in " ".join(sc): out.append("a dirty checkout does not stop the run")
    finally:
        shutil.rmtree(work)
    return out


KEYCLOAK_CA = "58E4A0F4B51C06119EA25526330BEA85885B0FD8"; INGRESS_CA = "C016211CBBB5CD072C3FFAC433221C38D1374E05"


def keychain_problems(doc):
    """The owner's keychain step, run: real certificates through real openssl, a stub of security that logs. Only a CA with its fingerprint can reach add-trusted-cert (#109)."""
    out = []
    blocks = re.findall(r"```bash\n(.*?)```", doc[doc.find("Steps only the owner can take"):doc.find("## The run\n")], re.S)
    add = next((b for b in blocks if "add-trusted-cert" in b), "")
    remove = next((b for b in blocks if "delete-certificate" in b), "")
    if not add or not remove:
        return ["the keychain step has no block to add with, or none to remove with"]
    if len(re.findall(r"add-trusted-cert", add)) != 1:
        out.append("more than one add-trusted-cert")
    for fp in (KEYCLOAK_CA, INGRESS_CA):
        if fp not in add or f"delete-certificate -Z {fp} " not in remove:
            out.append(f"the fingerprint {fp} is not both added by and removed by")
    if re.search(r"crc-ca", add):
        out.append("the step reads the bundle, which has been able to hold a site's certificate")
    lines = [l for l in remove.splitlines() if l.startswith("security ")]
    for i in range(0, len(lines), 2):
        if not (lines[i].startswith("security remove-trusted-cert ") and lines[i + 1:] and lines[i + 1].startswith("security delete-certificate -Z")):
            out.append(f"removal must clear the trust setting first, then the certificate: {lines[i][:60]}")
    w = tempfile.mkdtemp(prefix="doc13-keychain.")
    try:
        def cmd(*a, **k):
            return subprocess.run(a, cwd=w, capture_output=True, text=True, **k)
        def fingerprint(pem):
            return re.sub(r".*=|:", "", cmd("openssl", "x509", "-in", pem, "-noout", "-fingerprint", "-sha1").stdout.strip())
        for ca in ("a", "b"):
            cmd("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", f"{ca}.key", "-out", f"{ca}.pem", "-subj", f"/CN=test {ca} CA", "-days", "2")
        cmd("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", "leaf.key", "-out", "leaf.csr", "-subj", "/CN=*.apps-crc.testing")
        open(os.path.join(w, "ext"), "w").write("basicConstraints=critical,CA:FALSE\n")
        cmd("openssl", "x509", "-req", "-in", "leaf.csr", "-CA", "a.pem", "-CAkey", "a.key", "-CAcreateserial", "-days", "2", "-extfile", "ext", "-out", "leaf.pem")
        os.makedirs(os.path.join(w, "bin"))
        stub = os.path.join(w, "bin", "security")
        open(stub, "w").write('#!/bin/sh\necho "$*" >>"$CALLS"\nexit "${STUB_SECURITY_RC:-0}"\n'); os.chmod(stub, 0o755)
        fa, fb, fl = fingerprint("a.pem"), fingerprint("b.pem"), fingerprint("leaf.pem")
        def run(keycloak_file, ingress_file, want_a=fa, want_b=fb):
            run_dir = os.path.join(w, "run"); shutil.rmtree(run_dir, ignore_errors=True); os.makedirs(run_dir)
            shutil.copy(os.path.join(w, keycloak_file), os.path.join(run_dir, "keycloak-ca.pem")); shutil.copy(os.path.join(w, ingress_file), os.path.join(run_dir, "ingress-ca.pem"))
            calls = os.path.join(w, "calls")
            if os.path.exists(calls): os.unlink(calls)
            script = add.replace(KEYCLOAK_CA, want_a).replace(INGRESS_CA, want_b)
            subprocess.run([os.environ.get("DOC13_BASH", "bash"), "-c", script], cwd=w, capture_output=True, text=True, timeout=60,
                           env={**os.environ, "PATH": os.path.join(w, "bin") + os.pathsep + os.environ["PATH"], "RUN": run_dir, "CALLS": calls})
            added = open(calls).read().splitlines() if os.path.exists(calls) else []
            return [os.path.basename(c.split()[-1]) for c in added]
        if run("a.pem", "b.pem") != ["keycloak-ca.pem", "ingress-ca.pem"]:
            out.append("the two right CAs were not both trusted")
        if "keycloak-ca.pem" in run("leaf.pem", "b.pem", want_a=fl):
            out.append("the loop can trust a site's certificate: CA:FALSE, with its own fingerprint given")
        if "keycloak-ca.pem" in run("b.pem", "b.pem", want_a=fa):
            out.append("a CA with another fingerprint was trusted")
        # Both orders: openssl reads the first certificate alone, so a CA ahead of a site's certificate passes every check that reads one, and add-trusted-cert would still be given the file.
        for first, second in (("leaf.pem", "a.pem"), ("a.pem", "leaf.pem")):
            with open(os.path.join(w, "bundle.pem"), "w") as f:
                f.write(open(os.path.join(w, first)).read() + open(os.path.join(w, second)).read())
            if "keycloak-ca.pem" in run("bundle.pem", "b.pem"):
                out.append(f"a file holding {first} then {second} was trusted")
    finally:
        shutil.rmtree(w)
    return out


BUNDLE_FILES = ("cmapi-metadata-dev.yaml", "cmapi-quota-dev.yaml", "cmapi-limits-dev.yaml")
# Stands in for oc, gh, git and mktemp in the bundle's blocks: logs each call with its folder, clones the fixture, answers the reads from files,
# and makes temporary folders in the test's own (BSD mktemp -d on macOS does not follow TMPDIR).
BUNDLE_STUB = r'''#!/usr/bin/env bash
key="$(basename "$0") $*"
printf '%s|%s\n' "$PWD" "$key" >>"$CALLS"
case "$key" in "oc apply "*"--dry-run=server "*) [ -n "$DRY_RUN_FAILS" ] && exit 1;; esac
case "$key" in
  "mktemp -d") /usr/bin/mktemp -d "$WORK/tmp.XXXXXX";;
  "gh repo clone "*) mkdir -p "$4/policies/env" && cp -R "$FIXTURE" "$4/policies/env/dev";;
  "oc get validatingpolicies.policies.kyverno.io -o name") cat "$LIVE_NAMES";;
  "oc get validatingpolicies.policies.kyverno.io -o go-template="*policy-digest*) cat "$LIVE_DIGESTS";;
  "oc get validatingpolicies.policies.kyverno.io -o go-template="*) cat "$LIVE_STATUS";;
  "oc apply --dry-run=client -o name "*) cat "$FILE_NAMES";;
  "oc get validatingadmissionpolicies -o name") cat "$LIVE_VAPS";;
esac
exit 0
'''


def owner_secret_problems(doc, helper_source=None):
    """Run both owner token blocks on a controlling PTY (#549). Supply the token only once
    the prompt disables echo; record every external command's argv and oc's stdin.
    The clipboard deliberately holds the command, as it does after the owner copies it."""
    sections = tuple((number, doc[doc.find(start):doc.find(end)], secret) for number, start, end, secret in (
        (3, "**3. The bot account", "**The SSH key", "cmapi-git-bot"),
        (4, "**4. A read-only GHCR credential", "## The run\n", "cmapi-ghcr-pull"),
    ))
    helper = os.path.join(ROOT, "deploy/owner-secret.py")
    if helper_source is None and os.path.isfile(helper):
        helper_source = open(helper).read()
    script_secret = re.search(r"^PULL_SECRET=(\S+)$", open(os.path.join(ROOT, "deploy/crc-image.sh")).read(), re.M)
    # Unrelated document mutants have identical owner instructions. Run those once;
    # changes to either owner section, helper source or pull-secret name get fresh checks.
    return list(_owner_secret_problems(sections, helper_source, script_secret[1] if script_secret else None))


@functools.lru_cache(maxsize=None)
def _owner_secret_problems(sections, helper_source, pull_secret):
    import base64
    import errno
    import json
    import pty
    import signal
    import termios
    import time

    out = []
    token, user = r"ghp_stubtokenNeverOnAnArgument\$'!", "stub-user"
    for number, section, secret in sections:
        block = next((b for b in re.findall(r"```bash\n(.*?)```", section, re.S)
                      if "owner-secret.py" in b or secret in b), "")
        label = f"owner step {number}"
        if not block:
            out.append(f"{label} has no token-creation block")
            continue
        if "Terminal.app" not in section:
            out.append(f"{label} does not say to run in Terminal.app")
        with tempfile.TemporaryDirectory(prefix="doc13-owner.") as w:
            bin_dir = os.path.join(w, "bin"); os.mkdir(bin_dir)
            os.mkdir(os.path.join(w, "deploy"))
            if helper_source is not None:
                with open(os.path.join(w, "deploy/owner-secret.py"), "w") as f:
                    f.write(helper_source)
            # python3, oc and the legacy clipboard commands are the block's external
            # processes. The wrapper records argv before execing the real Python.
            stub = f"#!{sys.executable}\n" + r'''
import json, os, sys
name = os.path.basename(sys.argv[0])
with open(os.environ["W"] + "/argv", "a") as f:
    f.write(json.dumps([name] + sys.argv[1:]) + "\n")
case = os.environ["CASE"]
if name == "python3":
    if case == "echo-unavailable":
        import runpy, termios
        def cannot_control_echo(*args):
            raise termios.error("stub terminal cannot disable echo")
        termios.tcgetattr = cannot_control_echo
        sys.argv = sys.argv[1:]
        runpy.run_path(sys.argv[0], run_name="__main__")
        sys.exit(0)
    os.execv(sys.executable, [sys.executable] + sys.argv[1:])
if name == "pbpaste":
    print("copied-owner-command")
elif name == "pbcopy":
    sys.stdin.read()
elif sys.argv[1] == "whoami":
    sys.exit(1 if case == "login" else 0)
elif sys.argv[1] == "get":
    if case == "lookup":
        sys.exit(1)
    if case == "exists":
        print("secret/" + sys.argv[3])
elif sys.argv[1] == "create":
    payload = sys.stdin.read()
    with open(os.environ["W"] + "/stdin", "w") as f:
        f.write(payload)
    if case == "create":
        # A server diagnostic could contain submitted data. Do not echo it.
        print(payload, file=sys.stderr)
        sys.exit(1)
else:
    sys.exit(2)
'''
            for name in ("python3", "oc", "pbpaste", "pbcopy"):
                path = os.path.join(bin_dir, name)
                with open(path, "w") as f:
                    f.write(stub)
                os.chmod(path, 0o755)
            for case in ("success", "empty", "login", "exists", "lookup", "create", "no-terminal", "echo-unavailable"):
                for name in ("argv", "stdin"):
                    if os.path.exists(os.path.join(w, name)):
                        os.remove(os.path.join(w, name))
                args = [os.environ.get("DOC13_BASH", "bash"), "-c", block.replace("<github-user>", user)]
                env = {**os.environ, "PATH": bin_dir + os.pathsep + os.environ["PATH"], "W": w, "CASE": case}
                prompted, sent = False, False
                if case == "no-terminal":
                    r = subprocess.run(args, cwd=w, env=env, stdin=subprocess.DEVNULL,
                                       capture_output=True, start_new_session=True, timeout=10)
                    rc, output = r.returncode, r.stdout + r.stderr
                else:
                    pid, master = pty.fork()
                    if pid == 0:
                        os.chdir(w)
                        os.execvpe(args[0], args, env)
                    output, ended = b"", False
                    try:
                        deadline = time.monotonic() + 10
                        while time.monotonic() < deadline:
                            if not select.select([master], [], [], 0.1)[0]:
                                continue
                            try:
                                chunk = os.read(master, 65536)
                            except OSError as e:
                                if e.errno != errno.EIO:
                                    raise
                                ended = True
                                break
                            if not chunk:
                                ended = True
                                break
                            output += chunk
                            if b"(hidden): " in output and not sent:
                                prompted = True
                                if termios.tcgetattr(master)[3] & termios.ECHO:
                                    out.append(f"{label} leaves terminal echo enabled")
                                    break
                                os.write(master, (("" if case == "empty" else token) + "\n").encode())
                                sent = True
                        else:
                            out.append(f"{label} timed out at {case}")
                    finally:
                        # Also ends a mutant stuck waiting for input; never leave a child.
                        if not ended:
                            os.kill(pid, signal.SIGKILL)
                        _, status = os.waitpid(pid, 0)
                        rc = os.waitstatus_to_exitcode(status)
                        os.close(master)
                calls = [json.loads(line) for line in open(os.path.join(w, "argv"))] if os.path.exists(os.path.join(w, "argv")) else []
                creates = [call for call in calls if call[:2] == ["oc", "create"]]
                if token.encode() in output:
                    out.append(f"{label} printed the token at {case}")
                if any(token in arg for call in [args] + calls for arg in call):
                    out.append(f"{label} puts the token on an argument at {case}")
                if any(call[0] in ("pbpaste", "pbcopy") for call in calls):
                    out.append(f"{label} still uses the clipboard at {case}")
                if case == "success":
                    if rc or not prompted:
                        out.append(f"{label} did not create the Secret through a hidden prompt")
                    want = ["oc", "create", "secret", "generic", secret, "-n", "cmapi"]
                    want += (["--type=kubernetes.io/dockerconfigjson", "--from-file=.dockerconfigjson=/dev/stdin"]
                             if number == 4 else ["--from-file=token=/dev/stdin"])
                    if creates != [want] or (number == 4 and secret != pull_secret):
                        out.append(f"{label} changed the Secret name, type or key")
                    try:
                        payload = open(os.path.join(w, "stdin")).read()
                        if number == 4:
                            auths = json.loads(payload)["auths"]
                            valid = list(auths) == ["ghcr.io"] and base64.b64decode(auths["ghcr.io"]["auth"]).decode() == f"{user}:{token}"
                        else:
                            valid = payload == token
                        if not valid:
                            out.append(f"{label} changed the Secret contents")
                    except (OSError, ValueError, KeyError, TypeError):
                        out.append(f"{label} supplied no valid Secret on stdin")
                else:
                    if rc == 0 or b"STOP:" not in output:
                        out.append(f"{label} did not fail clearly at {case}")
                    if case != "create" and creates:
                        out.append(f"{label} created a Secret at {case}")
                    if case == "exists" and f"oc delete secret {secret} -n cmapi".encode() not in output:
                        out.append(f"{label} does not explain how to replace an existing Secret")
                    if case in ("login", "exists", "lookup") and prompted:
                        out.append(f"{label} prompted before checking {case}")
    return out


def bundle_problems(doc):
    """"cmapi's policy bundle on CRC" (#428), run: its four blocks in a plain bash on stubs, on a bundle of the renderer's own layout (the example
    prod bundle, named as dev). The apply names the three YAML files and never index.json, under its own field manager, after a server dry run;
    the stale list holds only dev's cmapi policies the files lack; each check of the verify block says yes on the right cluster and no on a wrong one;
    the rollback deletes the same three files."""
    out = []
    section = re.search(r"^### cmapi's policy bundle on CRC\n(.*?)(?=^##)", doc, re.S | re.M)
    blocks = re.findall(r"```bash\n(.*?)```", section[1], re.S) if section else []
    if len(blocks) != 4:
        return [f"\"cmapi's policy bundle on CRC\" has {len(blocks)} bash blocks, not 4: apply, stale, verify, rollback"]
    apply_block, stale_block, verify_block, rollback_block = blocks
    w = tempfile.mkdtemp(prefix="doc13-bundle.")
    try:
        fixture = os.path.join(w, "fixture"); os.makedirs(fixture); bin_dir = os.path.join(w, "bin"); os.makedirs(bin_dir)
        example = os.path.join(ROOT, "examples/cluster-configs/policies/env/prod")
        digests = {}
        for name in BUNDLE_FILES + ("index.json",):
            text = open(os.path.join(example, name.replace("-dev", "-prod"))).read().replace("-prod", "-dev")
            open(os.path.join(fixture, name), "w").write(text)
            for d in text.split("\n---\n") if name.endswith(".yaml") else ():
                m, g = re.search(r"^  name: (\S+)", d, re.M), re.search(r"cmapi\.net/policy-digest: (\S+)", d)
                if m and g:
                    digests[m[1]] = g[1]
        if len(digests) != 31:
            return [f"the fixture holds {len(digests)} rendered policies, not 31"]
        for n in ("oc", "gh", "git", "mktemp"):
            open(os.path.join(bin_dir, n), "w").write(BUNDLE_STUB); os.chmod(os.path.join(bin_dir, n), 0o755)
        def data(name, lines):
            path = os.path.join(w, name); open(path, "w").write("".join(l + "\n" for l in lines)); return path
        kind = "validatingpolicy.policies.kyverno.io/"
        good = {"LIVE_NAMES": [kind + n for n in digests] + [kind + "other-policy", kind + "cmapi-quota-rnd-quota-pods-max"],
                "FILE_NAMES": [kind + n for n in digests],
                "LIVE_STATUS": [f"{n} [Audit Warn] true" for n in digests] + ["other-policy [Deny] true"],
                "LIVE_DIGESTS": [f"{n} {g}" for n, g in digests.items()] + ["other-policy 0"],
                "LIVE_VAPS": ["validatingadmissionpolicy.admissionregistration.k8s.io/cmapi-deliverer-managed-only"]}
        def run(block, cwd, **change):
            calls = os.path.join(w, "calls")
            if os.path.exists(calls): os.unlink(calls)
            env = {**os.environ, "PATH": bin_dir + os.pathsep + os.environ["PATH"], "CALLS": calls, "FIXTURE": fixture, "MERGED": "4f2c1d0", "WORK": w}
            env.update({k: data(k, change.get(k, v)) for k, v in good.items()})
            env.update({k: v for k, v in change.items() if k not in good})
            r = subprocess.run([os.environ.get("DOC13_BASH", "bash"), "-c", block], cwd=cwd, env=env, capture_output=True, text=True, timeout=60)
            return r.stdout, [tuple(l.split("|", 1)) for l in open(calls).read().splitlines()] if os.path.exists(calls) else []
        three = " ".join("-f " + f for f in BUNDLE_FILES)
        # The apply: a checkout of the merged commit, then a server dry run and the apply, both naming the three files from the dev folder.
        _, calls = run(apply_block, w)
        ccfg = next((c.split()[4] for _, c in calls if c.startswith("gh repo clone ")), None)
        if ccfg is None:
            return ["the apply block clones no cmapi-cluster-configs"]
        need = lambda ok, label: ok or out.append(label)  # noqa: E731
        need(("git -C " + ccfg + " checkout --detach 4f2c1d0") in [c for _, c in calls], "the apply block does not check out the merged commit")
        applies = [(cwd, c) for cwd, c in calls if c.startswith("oc apply")]
        need([c for _, c in applies] == [f"oc apply --server-side --field-manager=cmapi-policies --dry-run=server {three}", f"oc apply --server-side --field-manager=cmapi-policies {three}"],
             f"the bundle is not a server dry run then a server-side apply as cmapi-policies of the three files: {[c for _, c in applies]}")
        need(all(os.path.realpath(cwd) == os.path.realpath(os.path.join(ccfg, "policies/env/dev")) for cwd, _ in applies), "the bundle is applied from another folder than policies/env/dev")
        # A server dry run that Kyverno or the API server refuses writes nothing: the apply waits on its exit status, not only on its line.
        _, calls = run(apply_block, w, DRY_RUN_FAILS="1")
        need([c for _, c in calls if c.startswith("oc apply") and "--dry-run=server" not in c] == [],
             "the bundle is applied after a server dry run that failed")
        # The stale list: dev's cmapi policies on the cluster that the files lack, and no other.
        stdout, _ = run(stale_block, fixture, LIVE_NAMES=good["LIVE_NAMES"] + [kind + "cmapi-quota-dev-quota-old-max"])
        need(stdout.split() == [kind + "cmapi-quota-dev-quota-old-max"], f"the stale list is not the one dev policy the files lack: {stdout.split()}")
        stdout, _ = run(stale_block, fixture)
        need(stdout.strip() == "", f"the stale list is not empty when the cluster holds the files' policies: {stdout.split()[:3]}")
        # The verify block: every line it prints on the right cluster, then a wrong cluster for each of its checks.
        right = "31 policies\ndigests: the files'\nno vpol-* policy\n"
        stdout, _ = run(verify_block, fixture)
        need(stdout.startswith(right), f"the verify block does not pass on the right cluster: {stdout[:160]!r}")
        first = next(iter(digests))
        # Each wrong cluster, and how its check must say no: by its own line, never only by another line printed beside the yes.
        lines = lambda s: s.splitlines()  # noqa: E731
        wrong = {"a policy in Deny": ({"LIVE_STATUS": [f"{first} [Deny] true"] + good["LIVE_STATUS"][1:]}, lambda s: f"NOT AUDIT OR NOT READY: {first} [Deny] true" in lines(s)),
                 "a policy not ready": ({"LIVE_STATUS": [f"{first} [Audit Warn] <no value>"] + good["LIVE_STATUS"][1:]}, lambda s: f"NOT AUDIT OR NOT READY: {first} [Audit Warn] <no value>" in lines(s)),
                 "a policy missing": ({"LIVE_STATUS": good["LIVE_STATUS"][1:]}, lambda s: "30 policies" in lines(s) and "31 policies" not in lines(s)),
                 "a digest that is not the file's": ({"LIVE_DIGESTS": [f"{first} 0"] + good["LIVE_DIGESTS"][1:]}, lambda s: "digests: the files'" not in lines(s)),
                 "a vpol-* policy": ({"LIVE_VAPS": good["LIVE_VAPS"] + ["validatingadmissionpolicy.admissionregistration.k8s.io/vpol-" + first]}, lambda s: "no vpol-* policy" not in lines(s))}
        # The digests' template reads the annotation only where a policy has annotations: oc's go-template stops at the first policy with none
        # ("index of untyped nil"), and a policy of another team sorted before cmapi-* would leave no line of cmapi's to compare.
        need("{{with .metadata.annotations}}{{index . \"cmapi.net/policy-digest\"}}{{end}}" in verify_block and "index .metadata.annotations" not in verify_block,
             "the digests' template indexes the annotations of a policy that may have none")
        for label, (change, said_no) in wrong.items():
            stdout, _ = run(verify_block, fixture, **change)
            need(said_no(stdout), f"the verify block does not say no to {label}: {stdout[:160]!r}")
        # The rollback: the same three files, from the same folder.
        _, calls = run(rollback_block, w, CCFG=ccfg)
        deletes = [(cwd, c) for cwd, c in calls if c.startswith("oc delete")]
        need([c for _, c in deletes] == [f"oc delete {three}"] and all(cwd.endswith("policies/env/dev") for cwd, _ in deletes),
             f"the rollback is not oc delete of the three files from policies/env/dev: {deletes}")
    finally:
        shutil.rmtree(w)
    return out


def namespace_problems(doc):
    """New test names, including the dry-run plan, obey CRC's configured name rules (#546).
    Historical measurements and infrastructure namespaces are outside these two passages."""
    import yaml
    sys.path.insert(0, os.path.join(ROOT, "cmapi/src"))
    from cmapi.core.metadata import MetadataKeys, value_matches, value_regex

    with open(os.path.join(MANIFESTS, "environments/crc/20-config.yaml")) as f:
        data = next(d["data"] for d in yaml.safe_load_all(f) if d and d.get("metadata", {}).get("name") == "cmapi-config")
    # The same loader as MetadataKeys.load, with the ConfigMap's embedded YAML instead of a file.
    keys = MetadataKeys(yaml.safe_load(data["metadata-keys.yaml"]))
    prefix, suffix = keys.prefix_key(), keys.suffix_key()
    assert prefix and suffix, "CRC must declare namespacePrefix and namespaceSuffix"
    prefix_rule, suffix_rule = keys.rules[prefix[0]][prefix[1]], keys.rules[suffix[0]][suffix[1]]
    pattern = value_regex(prefix_rule, keys.email_domains)
    assert pattern and suffix_rule.derived == "environment", "CRC's name rules changed"
    environment = yaml.safe_load(data["clusters.yaml"])["clusters"]["CRC"]["environment"]

    out = []
    name = r"([A-Za-z0-9]+(?:-[A-Za-z0-9]*)+)"
    for passage, examples in ((r"^\*\*Which test namespaces\.\*\* [\s\S]*?(?=\n\s*\n|\Z)", rf"`{name}`"),
                              (r"^\| A plan reads GitHub and writes nothing \|.*$", rf"(?:for |namespace )`{name}`")):
        found = re.search(passage, doc, re.M)
        names = set(re.findall(examples, found[0])) if found else set()
        if not names:
            out.append(f"no test namespace names in {passage}")
        for name in sorted(names):
            mnemonic = name.partition("-")[0]
            if not value_matches(pattern, mnemonic):
                out.append(f"test namespace {name}: {prefix[1]} must match {prefix_rule.pattern}")
            if not name.endswith(f"-{environment}"):
                out.append(f"test namespace {name}: {suffix[1]} requires the suffix -{environment}")
    return out


def steps_of(doc):
    steps = {}
    for m in re.finditer(r"^### Step (\d+):[^\n]*\n(.*?)(?=^##|\Z)", doc, re.S | re.M):
        steps[int(m[1])] = "\n".join(re.findall(r"```bash\n(.*?)```", m[2], re.S))
    return steps


def problems(doc, only=None):
    """One string per broken rule."""
    out = namespace_problems(doc)
    def need(ok, label):
        if not ok:
            out.append(label)
    steps = steps_of(doc)
    need(sorted(steps) == list(range(1, 26)), f"the steps are 1 to 25 in order: {sorted(steps)}")
    run = "\n".join(steps.values())
    need(run.count("cmapi-reader-token") == steps.get(23, "").count("cmapi-reader-token"), "legacy Secret outside step 23")
    # Ruling 13: every apply under one field manager. Lines are joined at a trailing backslash first.
    lines = re.sub(r"\\\n\s*", " ", run).splitlines()
    applies = [piece for line in lines for piece in re.split(r"&&|;", line) if re.search(r"\boc apply\b", piece)]
    need(len(applies) >= 9, f"{len(applies)} applies in the run")
    for piece in applies:
        need("--server-side" in piece and "--field-manager=cmapi-wave1" in piece, f"an apply without --server-side --field-manager=cmapi-wave1: {piece.strip()}")
        need(not re.search(r"-R\b.*environment|environment/?\"?\s+-R", piece), f"-R on the environment: {piece.strip()}")
    # #1044: the rollback deletes an object only by the receipt of its creation, so what a step creates is recorded: each file
    # that an apply names goes through apply-in-order.sh --record crc, by its name or by a loop over its folder, and secrets.sh
    # records the Secrets it creates.
    record = 'deploy/kind-import/apply-in-order.sh --record crc "{}" cmapi-wave1 oc'
    loops = [line for line in lines if line.strip().startswith("for f in ") and line.strip().endswith("; do " + record.format("$f") + "; done")]
    # First means on an earlier line of the same step: an apply that comes first creates the object, and leaves nothing to record.
    for body in steps.values():
        step_lines = re.sub(r"\\\n\s*", " ", body).splitlines()
        for i, line in enumerate(step_lines):
            earlier = step_lines[:i]
            for piece in re.split(r"&&|;", line):
                if not re.search(r"\boc apply\b", piece) or "--dry-run=server" in piece:
                    continue
                for target in re.findall(r'-f "([^"]+)"', piece):
                    if target.endswith(".yaml") or target == "$I":
                        recorded = any(record.format(target) in e for e in earlier)
                    else:
                        recorded = any(e in loops and '"' + target.rstrip("/") + '/"*.yaml' in e for e in earlier)
                    need(recorded, f"an apply of {target} whose new objects are not recorded first (#1044)")
    # #1153: what the run created goes by its receipt, never by its name (steps 18 and 20).
    need(not re.search(r"^\s*oc delete (keycloakrealmimport|job) ", run, re.M), "a step deletes what the run created by its name, not by its receipt (#1153)")
    need(" --record crc" in steps.get(11, ""), "secrets.sh does not record the Secrets it creates (#1044)")
    # The owner's requirement: a stop stops every later step. Each step is `( set -euo pipefail ... ); stopped $? N`: a subshell, so a failure never closes the terminal, and the stop written down,
    # so it holds for a step pasted later. Not `( ... ) || stopped`, which turns set -e off inside. Each looks at the stop file first; import-wait is given it, since it must withdraw an import on it.
    prelude = (re.search(r"^## The run\n.*?```bash\n(.*?)```", doc, re.S | re.M) or [None, ""])[1]
    need(not re.search(r"^\s*set -", prelude.split("( set -euo pipefail")[0], re.M), "set in the terminal's own shell")
    need('| tee -a "$STOP"' in prelude, "stopped does not write the stop file")
    for n, body in steps.items():
        shape = re.fullmatch(r"\( set -euo pipefail\n(.*)\n\); stopped \$\? (\d+)\n", body, re.S)
        need(shape and shape[2] == str(n), f"step {n} is not a subshell with set -euo pipefail ending in stopped $? {n}: {body[:40]!r}...{body[-30:]!r}")
        if not shape:
            continue
        inner = shape[1].splitlines()
        need(inner[0].strip().startswith('$G import-wait "$STOP"' if n == 16 else '$G gate "$STOP"'), f"step {n} does not start with the stop file: {inner[0][:60]}")
        # Under set -e, A && B carries on past a failed A, and only these forms may stand in a list.
        for line in inner:
            code = re.sub(r"\s+#.*$", "", line)
            need(not re.search(r"&&", code.replace("&& break", "")), f"step {n} hides a failure in an AND-list: {code.strip()[:70]}")
            need(not re.search(r"\|\|", re.sub(r"\|\| rc=\$\?|\] \|\| \{ .*; exit 1; \}", "", code)), f"step {n} hides a failure in an OR-list: {code.strip()[:70]}")
    # Nothing broad, and TLS on.
    for label, pattern in (("--all", r"\s--all\b"), ("a selector on a delete", r"delete[^\n]*(\s-l\s|--selector)"), ("--prune", r"--prune"), ("delete -f", r"delete[^\n]*\s-f\s"),
                           ("TLS off", r"(\s-k\s|--insecure|--tls-verify=false|verify=False|CERT_NONE)"), ("a credential on an argument", r"(\s-p\s+\"?\$|--password[= ]\"?\$)")):
        need(not re.search(pattern, run), f"{label} in the run")
    # Ruling 5 and the backup's term: image, then LDAP, then backup, then realm alone, then workloads. The import is one-shot, and it names the new groups: LDAP is settled first (#110). The realm sync ends before the workloads start (#184).
    order = [("crc-image.sh", 5), ("apply-test-identities.sh", 9), ("--remove-old-groups", 10), ("crc-backup.sh", 13), ("10-realm-import.yaml", 15), ("cluster.yaml", 19), ("20-realm-sync.yaml", 20), ("40-networkpolicy.yaml", 21), ("crc-proof.sh", 23)]
    for name, n in order:
        need(name in steps.get(n, ""), f"{name} is not in step {n}")
    need("--remove-old-groups" not in steps.get(9, "") and "--remove-test-identities" not in run, "step 9 removes something, or the run deletes the test users")
    for n in (9, 10):
        names = re.findall(r"apply-test-identities\.sh(?: [^\n|]*?)?(?= \||$)", steps.get(n, ""), re.M)
        need(names == {9: ["apply-test-identities.sh"], 10: ["apply-test-identities.sh --remove-old-groups"]}[n], f"step {n} calls the script another way: {names}")
    need("--dry-run=server" in steps.get(15, ""), "step 15 lost its server dry run")
    need("--issuer" in steps.get(11, "") and "--no-issuer-check" not in run, "secrets.sh without the issuer check")
    for n in (14, 17, 18, 22, 24):
        need(re.search(r'\$G compare "\$RUN/s0\.json"', steps.get(n, "")), f"step {n} does not compare with s0")
    need("$G watch" in steps.get(12, ""), "the watch does not start at step 12")
    need('$G watching "$STOP"' in steps.get(12, ""), "nothing checks that the watch began")
    need('rm -f "$RUN/watch.log.done"' in steps.get(12, ""), "a done file left from before would end the new watch at once")
    need("--issuer https://keycloak.apps-crc.testing/realms/cmapi " in steps.get(11, ""), "step 11 does not name this Keycloak's realm cmapi")
    # Every name resolves.
    subcommands = set(re.findall(r'sub\.add_parser\("([a-z-]+)"\)', GUARD)) | set(re.findall(r'p = sub\.add_parser\("([a-z-]+)"\)', GUARD))
    for sub in set(re.findall(r"\$G ([a-z-]+)", run)):
        need(sub in subcommands, f"crc-guard.py has no {sub}")
    # What the document says the CRC proof records is in the proof (#387): each quoted request, command or name in the parenthesis
    # that says so, a GET read as its path and `oc` as the proof's oc_.
    for claim in re.findall(r"\(([^()]*?\bthe CRC proof (?:records|makes|checks)[^()]*)\)", doc):
        for quoted in re.findall(r"`([^`]+)`", claim):
            said = re.sub(r"^GET ", "", re.sub(r"^oc ", "oc_ ", quoted))
            need(said in PROOF, f"docs/13 says the CRC proof records `{quoted}`, and deploy/crc-proof.sh does not hold it")
    for path in set(re.findall(r"\b(?:deploy|examples)/[\w./-]+\.(?:sh|py)", doc)):
        need(os.path.isfile(os.path.join(ROOT, path)), f"no file {path}")
    for sub, base in (("components", "components"), ("environment", "environments/crc")):
        for path in set(re.findall(r'\$R/' + sub + r'/([\w./-]+\.yaml)', run)):
            need(os.path.isfile(os.path.join(MANIFESTS, base, path)), f"no file {base}/{path}")
    # The two steps only the owner can take, and what must never be there.
    need("security add-trusted-cert" in doc and "security delete-certificate" in doc, "the owner's keychain step, in and out")
    out.extend(keychain_problems(doc))
    out.extend(bundle_problems(doc))
    out.extend(owner_secret_problems(doc))
    need("Sign in once as `cmapi.requester`" in doc, "the owner's LDAP sign-in")
    need("jsonpath={.data.cmapi\\.requester}' 2>/dev/null \\| base64 -d \\| pbcopy" in doc, "the owner's password to the clipboard")
    need("LDAP person" not in doc, "the owner signs in as an LDAP person, whom the realm cannot read any more")
    need("Secret `cmapi-ldap-test-users`" in doc and "--remove-test-identities" in doc, "the rollback's LDAP half")
    need("gitea" not in doc.lower(), "Gitea in the runbook")
    need("It is the owner's decision alone" in doc and "--delete-realm --owner-approved" in doc, "the owner's two decisions")
    need("REPORT TO THE OWNER NOW" in doc and "300 s" in doc, "the bound on a restart")
    # Slow next to the rest, and only worth saying once the document's shape holds.
    return out or run_blocks(doc, steps, only)


MUTANTS = {
    "a five-letter test mnemonic": ("`cmap-live-g-dev`", "`cmapi-live-g-dev`"),
    "a test name without the environment": ("`cmap-live-g-dev`", "`cmap-live-g`"),
    "a test name in another environment": ("`cmap-live-g-dev`", "`cmap-live-g-rnd`"),
    "another invalid test name beside the valid one": ("`cmap-live-g-dev`, created protected", "`cmap-live-g-dev` or `cmapi-live-h`, created protected"),
    "the dry-run plan's second name is stale": ("afterwards no namespace `abc-proof-plan-dev`", "afterwards no namespace `cmapi-proof-plan`"),
    "an apply with no field manager": (' --field-manager=cmapi-wave1 -f "$R/environment/"', ' -f "$R/environment/"'),
    "an apply not server-side": ('oc apply --server-side --field-manager=cmapi-wave1 -f "$R/environment/"', 'oc apply --field-manager=cmapi-wave1 -f "$R/environment/"'),
    "-R on the environment": ('--field-manager=cmapi-wave1 -f "$R/environment/"', '--field-manager=cmapi-wave1 -R -f "$R/environment/"'),
    "the backup without the gate": ('  $G gate "$STOP"\n  deploy/crc-backup.sh\n', "  deploy/crc-backup.sh\n"),
    "the workloads without the gate": ('  $G gate "$STOP"\n  deploy/kind-import/apply-in-order.sh --record crc "$R/components/cmapi/40-networkpolicy.yaml"', '  deploy/kind-import/apply-in-order.sh --record crc "$R/components/cmapi/40-networkpolicy.yaml"'),
    # #1044: what a step creates must be recorded for the rollback.
    "the database not recorded": ('  deploy/kind-import/apply-in-order.sh --record crc "$R/components/database-cnpg/cluster.yaml" cmapi-wave1 oc\n', ""),
    "the realm's import not recorded": ('  deploy/kind-import/apply-in-order.sh --record crc "$I" cmapi-wave1 oc\n', ""),
    "the environment recorded for its namespaces alone": ('for f in "$R/environment/"*.yaml; do deploy/kind-import/apply-in-order.sh --record crc "$f" cmapi-wave1 oc; done', 'deploy/kind-import/apply-in-order.sh --record crc "$R/environment/00-namespaces.yaml" cmapi-wave1 oc'),
    "the front door not recorded": (' "$R/components/portal/"*.yaml; do', '; do'),
    "the Secrets not recorded": ('--test-users --record crc', '--test-users'),
    "a broad delete": ("deploy/kind-import/receipts.sh delete crc KeycloakRealmImport/keycloak/cmapi", "oc delete keycloakrealmimport --all -n keycloak"),
    # #1153: steps 18 and 20 delete only by receipt, and a record that comes after its apply records nothing.
    "step 18's import deleted by name": ("deploy/kind-import/receipts.sh delete crc KeycloakRealmImport/keycloak/cmapi", "oc delete keycloakrealmimport cmapi -n keycloak"),
    "step 20's Job deleted by name": ("deploy/kind-import/receipts.sh delete crc Job/cmapi/cmapi-realm-sync", "oc delete job cmapi-realm-sync -n cmapi --ignore-not-found"),
    "step 23 executes the manual delete": ('); stopped $? 23', '  ' + DELETE_TOKEN + '\n); stopped $? 23'),
    "step 23 omits the check": (CHECK_TOKEN, "see the old Secret"),
    "the realm's import recorded after its apply": ('  deploy/kind-import/apply-in-order.sh --record crc "$I" cmapi-wave1 oc\n  oc apply --server-side --field-manager=cmapi-wave1 -f "$I"\n', '  oc apply --server-side --field-manager=cmapi-wave1 -f "$I"\n  deploy/kind-import/apply-in-order.sh --record crc "$I" cmapi-wave1 oc\n'),
    "TLS off": ('  deploy/crc-trust.sh --check\n', '  curl -k x\n  deploy/crc-trust.sh --check\n'),
    "the issuer check skipped": ("deploy/secrets.sh --issuer https://keycloak.apps-crc.testing/realms/cmapi --ca-file \"$CMAPI_CRC_CA\"", "deploy/secrets.sh --no-issuer-check"),
    "a compare dropped": ('$G compare "$RUN/s0.json" "$RUN/s3.json"', "true"),
    "a guard subcommand that does not exist": ('$G headroom --needs 672', '$G room --needs 672'),
    "a file that does not exist": ('"$R/components/database-cnpg/cluster.yaml"', '"$R/components/database-cnpg/db.yaml"'),
    "a script that does not exist": ("deploy/crc-reader-import.sh", "deploy/crc-reader.sh"),
    "the owner's keychain step gone": ("security add-trusted-cert", "something else"),
    "the GHCR command creates a git-bot Secret": ("python3 deploy/owner-secret.py ghcr '<github-user>'", "python3 deploy/owner-secret.py git-bot"),
    "the GHCR account missing": ("python3 deploy/owner-secret.py ghcr '<github-user>'", "python3 deploy/owner-secret.py ghcr"),
    "the git-bot command uses the clipboard again": ("python3 deploy/owner-secret.py git-bot", "pbpaste | oc create secret generic cmapi-git-bot -n cmapi --from-file=token=/dev/stdin"),
    "the loop trusts every certificate in the bundle again": ('trust_ca "$RUN/keycloak-ca.pem" 58E4A0F4B51C06119EA25526330BEA85885B0FD8\n', 'cd "$RUN" && awk \'/BEGIN CERTIFICATE/{n++} {print > ("crc-ca-" n ".pem")}\' crc-ca.pem && cd -\nfor pem in "$RUN"/crc-ca-*.pem; do security add-trusted-cert -r trustRoot -p ssl -k ~/Library/Keychains/login.keychain-db "$pem"; done\n'),
    "the keychain's CA check gone": ("""  case "$text" in *CA:TRUE*) ;; *) echo "STOP: $pem is not a CA"; return 1;; esac\n""", ""),
    "the keychain's fingerprint check gone": ("""  [ "$got" = "$want" ] || { echo "STOP: $pem is $got, not $want"; return 1; }\n""", ""),
    "the keychain's one-certificate check gone": ("""  [ "$(grep -c 'BEGIN CERTIFICATE' "$pem")" = 1 ] || { echo "STOP: $pem does not hold exactly one certificate"; return 1; }\n""", ""),
    "the certificate deleted without its trust setting": ('security remove-trusted-cert "$RUN/keycloak-ca.pem"\n', ""),
    "another fingerprint": ('trust_ca "$RUN/ingress-ca.pem" C016211CBBB5CD072C3FFAC433221C38D1374E05', 'trust_ca "$RUN/ingress-ca.pem" 2895AEB025C910D1375A73077E1F0DCDFD7363E8'),
    "the old groups removed in the step of the new": ('apply-test-identities.sh | tee "$RUN/ldap-identities.txt"', 'apply-test-identities.sh --remove-old-groups | tee "$RUN/ldap-identities.txt"'),
    "the test users removed by the run": ('apply-test-identities.sh --remove-old-groups | tee -a', 'apply-test-identities.sh --remove-test-identities | tee -a'),
    "the old groups' step dropped": ('  examples/cmapi-sso/ldap/apply-test-identities.sh --remove-old-groups | tee -a "$RUN/ldap-identities.txt"\n', ""),
    "the identities' step without the gate": ('  $G gate "$STOP"\n  examples/cmapi-sso/ldap/apply-test-identities.sh | tee', '  examples/cmapi-sso/ldap/apply-test-identities.sh | tee'),
    "the identities' script that does not exist": ('examples/cmapi-sso/ldap/apply-test-identities.sh | tee', 'examples/cmapi-sso/ldap/apply-identities.sh | tee'),
    "the import before the backup": ("### Step 13: the backup, immediately before the import\n\n```bash\n( set -euo pipefail\n  $G gate \"$STOP\"\n  deploy/crc-backup.sh\n", "### Step 13: the backup, immediately before the import\n\n```bash\n( set -euo pipefail\n  $G gate \"$STOP\"\n"),
    "set -e in the terminal's own shell": ("G=deploy/crc-guard.py; export", "set -euo pipefail\nG=deploy/crc-guard.py; export"),
    "a step with no errexit": ('( set -euo pipefail\n  $G gate "$STOP"\n  deploy/crc-backup.sh\n', '( set -uo pipefail\n  $G gate "$STOP"\n  deploy/crc-backup.sh\n'),
    "( ... ) || stopped, which turns set -e off inside": ("); stopped $? 13", ") || stopped $? 13"),
    "a failure that is only printed": ("); stopped $? 5", "); echo done"),
    "a step that closes the shell": ("); stopped $? 11", "); stopped $? 11 || exit 1"),
    "another step's number": ("); stopped $? 14", "); stopped $? 21"),
    "an AND-list": ('  deploy/crc-trust.sh --check\n  deploy/crc-trust.sh --mac-ca', '  deploy/crc-trust.sh --check && deploy/crc-trust.sh --mac-ca'),
    "stopped writes nothing": (' | tee -a "$STOP"; return', "; return"),
    "stopped closes the shell": ('tee -a "$STOP"; return "$1"; }', 'tee -a "$STOP"; exit "$1"; }'),
    "step 4 reads any answer as absent": ('  [ "$rc" = 10 ]\n  echo "absent: go on"', '  echo "absent: go on"'),
    "step 15 reads any answer as absent": ('  [ "$rc" = 10 ]\n  oc apply --server-side --dry-run=server', '  oc apply --server-side --dry-run=server'),
    "step 18 does not look at the realm": ('  $G issuer\n  echo "realm present"', '  echo "realm present"'),
    "something listed is only printed": ('  [ -z "$left" ] || { echo "STOP: this run did not make: $left"; exit 1; }\n', ""),
    "the realm sync's log lost": ('  rc=0; oc wait job/cmapi-realm-sync -n cmapi --for=condition=Complete --timeout=600s || rc=$?', '  oc wait job/cmapi-realm-sync -n cmapi --for=condition=Complete --timeout=600s'),
    "the realm sync's failure forgotten": ('  [ "$rc" = 0 ]\n', ""),
    "the watch's last line not asserted": ('  case "$last" in *"watch ended rc=0") ;; *) echo "STOP: the watch did not end clean"; exit 1;; esac\n', ""),
    "nothing checks the watch began": ('  $G watching "$STOP"\n', ""),
    "a stale done file ends the new watch": ('  rm -f "$RUN/watch.log.done"\n', ""),
    "the issuer of another host": ("--issuer https://keycloak.apps-crc.testing/realms/cmapi", "--issuer https://keycloak.example/realms/cmapi"),
    "the CRC proof said to record a request it does not make": ("`GET /apis/wgpolicyk8s.io/v1alpha2`", "`GET /apis/wgpolicyk8s.io/v1beta1`"),
    "the proof not given the run's start": ('  CMAPI_PROOF_SINCE=$since deploy/crc-proof.sh "$R"', '  deploy/crc-proof.sh "$R"'),
    "the run's start read from the snapshot of step 12": ("since=$(head -1 \"$RUN/preflight.txt\" | cut -d' ' -f1)", 'since=$(date -u -r "$RUN/s0.json" +%Y-%m-%dT%H:%M:%SZ)'),
    "the run's start read from the last line of step 2": ('since=$(head -1 "$RUN/preflight.txt"', 'since=$(tail -1 "$RUN/preflight.txt"'),
    "a lost record of the run's start excused": ("since=$(head -1 \"$RUN/preflight.txt\" | cut -d' ' -f1)", "since=$(head -1 \"$RUN/preflight.txt\" 2>/dev/null | cut -d' ' -f1 || true)"),
    "a dirty checkout is only printed": ('  [ -z "$(git status --porcelain)" ]\n', '  git status --porcelain\n'),
    # cmapi's policy bundle on CRC (#428)
    "the bundle applied as a folder, index.json too": ("--field-manager=cmapi-policies -f cmapi-metadata-dev.yaml -f cmapi-quota-dev.yaml -f cmapi-limits-dev.yaml\n```", "--field-manager=cmapi-policies -f .\n```"),
    "the bundle without its server dry run": ("oc apply --server-side --field-manager=cmapi-policies --dry-run=server -f cmapi-metadata-dev.yaml -f cmapi-quota-dev.yaml -f cmapi-limits-dev.yaml \\\n  && ", ""),
    "the apply not waiting on its dry run": (" \\\n  && oc apply --server-side --field-manager=cmapi-policies -f cmapi-metadata", "\noc apply --server-side --field-manager=cmapi-policies -f cmapi-metadata"),
    "the digests' template indexes absent annotations": ('{{with .metadata.annotations}}{{index . "cmapi.net/policy-digest"}}{{end}}', '{{index .metadata.annotations "cmapi.net/policy-digest"}}'),
    "the bundle without its field manager": ("oc apply --server-side --field-manager=cmapi-policies -f cmapi-metadata", "oc apply --server-side -f cmapi-metadata"),
    "the bundle applied client-side": ("oc apply --server-side --field-manager=cmapi-policies -f cmapi-metadata", "oc apply --field-manager=cmapi-policies -f cmapi-metadata"),
    "the bundle from the default branch": ('git -C "$CCFG" checkout --detach "$MERGED"\n', ""),
    "the stale list of every environment": ("grep -E '/cmapi-(metadata|quota|limits)-dev-'", "grep -E '/cmapi-'"),
    "the verify block takes any actions": ("!/ \\[Audit Warn\\] true$/", "!/ true$/"),
    "the digests' check always passes": ("\n  && echo \"digests: the files'\"", "\n  ; echo \"digests: the files'\""),
    "the vpol-* check always passes": ("grep '/vpol-' || echo", "grep '/vpol-' ; echo"),
    "the rollback deletes the folder": ("oc delete -f cmapi-metadata-dev.yaml -f cmapi-quota-dev.yaml -f cmapi-limits-dev.yaml", "oc delete -f ."),
}

# Each must fail by the run itself, with the watch logging late: (what to replace, with what, what the failure says). run_blocks is called directly, so the document's shape cannot be what catches them.
WATCH = 'nohup $G watch "$RUN/watch.log" "$STOP" "$RUN/s0.json" >"$RUN/watch.out" 2>&1 &\n'
SNAPSHOT = '  $G snapshot "$RUN/s0.json"\n  rm -f "$RUN/watch.log.done"\n  ' + WATCH
LATE_MUTANTS = {
    "a failed snapshot still begins the watch": (SNAPSHOT, '  $G snapshot "$RUN/s0.json" || rc=$?\n  rm -f "$RUN/watch.log.done"\n  ' + WATCH + '  [ "${rc:-0}" = 0 ]\n', "step 12 began the watch all the same"),
    "the watch begun before the snapshot": (SNAPSHOT, '  rm -f "$RUN/watch.log.done"\n  ' + WATCH + '  $G snapshot "$RUN/s0.json"\n', "step 12 began the watch all the same"),
    "the step after a stop begins a watch": ('  $G gate "$STOP"\n  deploy/crc-backup.sh\n', '  $G gate "$STOP" || rc=$?\n  ' + WATCH + '  [ "${rc:-0}" = 0 ]\n  deploy/crc-backup.sh\n', "the step after 12 ran crc-guard.py watch"),
}
# 0.02 s lands after the step's end in the same case, and 0.1 and 0.3 s in later cases, measured on the shipped harness (#118).
LATE_DELAYS = ("0.02", "0.1", "0.3")

if "--namespaces-only" in sys.argv:
    fails = namespace_problems(DOC)
    for f in fails:
        print("  FAIL " + f)
    print(f"doc13 namespace rules: {len(fails)} failures")
    sys.exit(1 if fails else 0)

fails = problems(DOC)
for f in fails:
    print("  FAIL " + f)
print(f"  {'ok  ' if not fails else 'FAIL'} docs/13 holds every rule")
survived = 0
if not fails:
    helper = open(os.path.join(ROOT, "deploy/owner-secret.py")).read()
    helper_mutants = {
        "the token on oc's argv": ('"--from-file=.dockerconfigjson=/dev/stdin"', '"--from-literal=.dockerconfigjson=" + token'),
        "the GHCR Secret named apart from crc-image.sh's": ('"cmapi-ghcr-pull"', '"ghcr-pull"'),
        "the GHCR Secret has the wrong type": ("--type=kubernetes.io/dockerconfigjson", "--type=Opaque"),
        "the GHCR credential for another registry": ('{"auths": {"ghcr.io":', '{"auths": {"docker.io":'),
        "an empty token accepted": ("if not token:", "if False:"),
        "the token prompt echoes": ("getpass.getpass(", "input("),
        "getpass falls back to echoed input": ('simplefilter("error",', 'simplefilter("default",'),
    }
    for name, (old, new) in helper_mutants.items():
        assert old in helper, (name, old)
        found = owner_secret_problems(DOC, helper.replace(old, new))
        print(f"  {'killed  ' if found else 'SURVIVED'} {name}" + (f" ({found[0][:90]})" if found else ""))
        survived += 0 if found else 1
    for name, (old, new) in MUTANTS.items():
        assert DOC.count(old) >= 1, (name, old)
        mutant = DOC.replace(old, new)
        # The blocks that changed, or two steps for a change to what they all use: the whole run has already passed, and it takes half a minute each.
        was, now = steps_of(DOC), steps_of(mutant)
        found = problems(mutant, [n for n in now if now[n] != was.get(n)] or [1, 9])
        print(f"  {'killed  ' if found else 'SURVIVED'} {name}" + (f" ({found[0][:90]})" if found else ""))
        survived += 0 if found else 1
    twelve = steps_of(DOC)
    for delay in LATE_DELAYS:
        late = run_blocks(DOC, twelve, [12], watch_delay=delay, failing="crc-guard.py ")
        for f in late:
            print(f"  FAIL the watch logging {delay} s late: " + f)
        print(f"  {'ok  ' if not late else 'FAIL'} step 12 holds with the watch logging {delay} s late")
        fails += late
    for name, (old, new, says) in LATE_MUTANTS.items():
        assert DOC.count(old) == 1, (name, old)
        mutant = DOC.replace(old, new)
        found = [f for f in run_blocks(mutant, steps_of(mutant), [12], watch_delay=LATE_DELAYS[-1], failing="crc-guard.py snapshot ") if says in f]
        print(f"  {'killed  ' if found else 'SURVIVED'} {name}, logging {LATE_DELAYS[-1]} s late" + (f" ({found[0][:90]})" if found else ""))
        survived += 0 if found else 1
print(f"doc13 cases failed: {len(fails)}, mutants survived: {survived}")
sys.exit(1 if fails or survived else 0)
