#!/usr/bin/env python3
"""deploy/tests/git-bot-probe-test.py [<git-bot-probe.py>] [--no-mutants]: deploy/git-bot-probe.py (#1094) on a stub oc and a stub
GitHub over local TLS. Each answer it must stop on, that it passes on 200s alone, that the token goes nowhere but the Authorization
header of a GET to the API, and that its settings are CRC's. Then the same cases on mutants of the probe: a mutant that survives is a
claim the cases cannot fail on. No cluster and no GitHub. Standard library, openssl, and PyYAML for CRC's settings.
GIT_BOT_PROBE_PYTHON runs the probe with another Python (docs/13 runs it with the Mac's python3)."""
import ast, base64, http.server, importlib.util, json, os, random, shutil, socket, ssl, string, subprocess, sys, tempfile, threading

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
PROBE = next((a for a in sys.argv[1:] if not a.startswith("--")), os.path.join(ROOT, "deploy", "git-bot-probe.py"))
PYTHON = os.environ.get("GIT_BOT_PROBE_PYTHON", sys.executable)
W = tempfile.mkdtemp(prefix="git-bot-probe-test.")
STATE, REQUESTS, OC_ARGV = (os.path.join(W, n) for n in ("state.json", "requests.log", "oc-argv.log"))
TOKEN = "github_pat_" + "".join(random.Random(1094).choices(string.ascii_letters + string.digits + "_", k=82))
REPO = "/repos/ephico2real2/cmapi-cluster-configs"
RUN = REPO + "/actions/runs/7"
PATHS = {"repo": REPO, "pulls": REPO + "/pulls?state=all&per_page=1",
         "runs": REPO + "/actions/workflows/ci.yml/runs?event=pull_request&per_page=1",
         "jobs": RUN + "/jobs?filter=latest&per_page=1", "run": RUN, "statuses": REPO + "/commits/main/statuses?per_page=1"}
ALL = ["repo", "pulls", "runs", "jobs", "run", "statuses"]
# GitHub's answer in run 50 (#1094), and its permission header ("Troubleshooting the REST API", read 2026-12-09).
NOT_ACCESSIBLE = '{"message":"Resource not accessible by personal access token","documentation_url":"https://docs.github.com/rest","status":"403"}'


def forbidden(permission):
    return [403, {"X-Accepted-GitHub-Permissions": permission}, NOT_ACCESSIBLE]


def ok_state():
    return {"repo": [200, {}, json.dumps({"full_name": "ephico2real2/cmapi-cluster-configs", "default_branch": "main", "private": True})],
            "pulls": [200, {}, "[]"], "runs": [200, {}, json.dumps({"total_count": 1, "workflow_runs": [{"id": 7, "event": "pull_request"}]})],
            "jobs": [200, {}, json.dumps({"total_count": 0, "jobs": []})], "run": [200, {}, json.dumps({"id": 7})], "statuses": [200, {}, "[]"]}


class GitHub(http.server.BaseHTTPRequestHandler):
    def answer(self):
        with open(REQUESTS, "a") as f:
            f.write(json.dumps({"method": self.command, "path": self.path, "auth": self.headers.get("Authorization"),
                                "version": self.headers.get("X-GitHub-Api-Version"), "agent": self.headers.get("User-Agent")}) + "\n")
        name = next((n for n, p in PATHS.items() if p == self.path), None)
        status, headers, body = json.load(open(STATE)).get(name, [404, {}, '{"message":"Not Found"}'])
        # ECHO: a host that repeats the credential it was sent, at a place where a cut of the message would split it.
        body = body.replace("ECHO", self.headers.get("Authorization", ""))
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v.replace("PORT", str(PORT)))
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = answer

    def log_message(self, *a):
        pass


def tls_server():
    sh = lambda *a: subprocess.run(a, check=True, capture_output=True, cwd=W)
    # Python 3.13 and later verify with VERIFY_X509_STRICT, so the CA and the server carry the extensions RFC 5280 asks for.
    sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.crt", "-subj", "/CN=probe test CA", "-days", "2",
       "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    sh("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", "s.key", "-out", "s.csr", "-subj", "/CN=localhost")
    with open(os.path.join(W, "ext"), "w") as f:
        f.write("subjectAltName=DNS:localhost\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
                "extendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n")
    sh("openssl", "x509", "-req", "-in", "s.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial", "-out", "s.crt", "-days", "2", "-extfile", "ext")
    sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "o.key", "-out", "other.crt", "-subj", "/CN=other CA", "-days", "2",
       "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GitHub)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain(os.path.join(W, "s.crt"), os.path.join(W, "s.key"))
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


OC = r'''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["STUB_OC_ARGV"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
if os.environ.get("STUB_OC_RC", "0") != "0":
    print('Error from server (NotFound): secrets "cmapi-git-bot" not found', file=sys.stderr); sys.exit(int(os.environ["STUB_OC_RC"]))
sys.stdout.write(os.environ.get("STUB_OC_OUT", ""))
'''

PORT = tls_server()
with open(os.path.join(W, "oc"), "w") as f:
    f.write(OC)
os.chmod(os.path.join(W, "oc"), 0o755)
B64 = base64.b64encode(TOKEN.encode()).decode()
ENV = {**os.environ, "CMAPI_OC": os.path.join(W, "oc"), "STUB_OC_ARGV": OC_ARGV, "STUB_OC_OUT": B64,
       "CMAPI_GITHUB_API": f"https://localhost:{PORT}", "SSL_CERT_FILE": os.path.join(W, "ca.crt")}


class Ran:
    def __init__(self, r):
        self.rc, self.out, self.err = r.returncode, r.stdout, r.stderr
        self.requests = [json.loads(l) for l in open(REQUESTS)] if os.path.exists(REQUESTS) else []
        self.oc = [json.loads(l) for l in open(OC_ARGV)] if os.path.exists(OC_ARGV) else []

    def paths(self):
        return [q["path"] for q in self.requests]

    def stops(self):
        return [l for l in self.err.splitlines() if l.startswith("STOP: ")]

    def clean(self):
        """No twelve characters of the token in a row anywhere it printed, and no traceback."""
        printed = self.out + self.err
        return "Traceback" not in printed and not any(TOKEN[i:i + 12] in printed for i in range(len(TOKEN) - 11))


def run(probe, state=None, **env):
    with open(STATE, "w") as f:
        json.dump(state or ok_state(), f)
    for p in (REQUESTS, OC_ARGV):
        if os.path.exists(p):
            os.unlink(p)
    try:
        r = subprocess.run([PYTHON, probe], env={**ENV, **env}, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        r = subprocess.CompletedProcess([], 124, "", "timeout")
    return Ran(r)


def with_answer(**answers):
    s = ok_state(); s.update(answers); return s


def crc_settings_problems(probe):
    """The probe's constants are what CRC's worker uses: a change there must change the probe too."""
    import yaml
    spec = importlib.util.spec_from_file_location("probe_under_test", probe)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    env = yaml.safe_load(open(os.path.join(ROOT, "deploy/manifests/environments/crc/10-env.yaml")))["data"]
    config = yaml.safe_load(open(os.path.join(ROOT, "deploy/manifests/environments/crc/20-config.yaml")))["data"]
    git = yaml.safe_load(config["instance.yaml"])["instance"]["git"]
    adapter = ast.parse(open(os.path.join(ROOT, "cmapi/src/cmapi/core/git/github.py")).read())
    default = next(n.value.value for c in adapter.body if isinstance(c, ast.ClassDef) and c.name == "GitHubProvider"
                   for n in c.body if isinstance(n, ast.Assign) and [t.id for t in n.targets if isinstance(t, ast.Name)] == ["CI_WORKFLOW"])
    out = []
    if m.GITHUB_API != env["CMAPI_GIT_URL"]: out.append(f"GITHUB_API {m.GITHUB_API} is not CRC's CMAPI_GIT_URL {env['CMAPI_GIT_URL']}")
    if m.REPOSITORY != git["repository"]: out.append(f"REPOSITORY {m.REPOSITORY} is not CRC's {git['repository']}")
    if m.WORKFLOW != (git.get("ciWorkflow") or default): out.append(f"WORKFLOW {m.WORKFLOW} is not CRC's {git.get('ciWorkflow') or default}")
    if git.get("hostChecks", True) is not True: out.append("CRC's hostChecks is off: the probe asks for the Actions permission all the same")
    if (env["CMAPI_GIT_PROVIDER"], m.NAMESPACE, m.SECRET) != ("github", "cmapi", "cmapi-git-bot"): out.append("not CRC's provider or Secret")
    return out


def cases(probe):
    """Yields (label, passed)."""
    r = run(probe)
    yield ("all 200: passes, with every call of host checks, each a GET to the API with the token as a Bearer",
           r.rc == 0 and r.paths() == [PATHS[n] for n in ALL] and {q["method"] for q in r.requests} == {"GET"}
           and all(q["auth"] == "Bearer " + TOKEN and q["version"] == "2022-11-28" and q["agent"] for q in r.requests)
           and "ok    Actions: read" in r.out and "not checked: Commit statuses: Read and write" in r.out and r.clean())
    yield ("the token is read by oc and is on no command line",
           r.oc == [["get", "secret", "cmapi-git-bot", "-n", "cmapi", "-o", "jsonpath={.data.token}"]]
           and TOKEN not in json.dumps(r.oc) and B64 not in json.dumps(r.oc))
    r = run(probe, with_answer(runs=[200, {}, json.dumps({"total_count": 0, "workflow_runs": []})]))
    yield ("no pull_request run yet: passes, and says the run's jobs were not read",
           r.rc == 0 and r.paths() == [PATHS[n] for n in ("repo", "pulls", "runs", "statuses")] and "has no pull_request run yet" in r.out and r.clean())
    r = run(probe, with_answer(runs=forbidden("actions=read")))
    yield ("a 403 on the runs list (run 50): stops, names Actions: Read and GitHub's own words, and still reads the statuses",
           r.rc == 1 and len(r.stops()) == 1 and "needs Actions: Read." in r.stops()[0] and "Resource not accessible by personal access token" in r.err
           and "GitHub says the call needs actions=read" in r.err and PATHS["statuses"] in r.paths() and "Commit statuses" not in r.err and r.clean())
    r = run(probe, with_answer(jobs=forbidden("actions=read")))
    yield "a 403 on a run's jobs: stops, names Actions: Read", r.rc == 1 and len(r.stops()) == 1 and "needs Actions: Read." in r.err and r.clean()
    r = run(probe, with_answer(statuses=forbidden("statuses=read")))
    yield ("a 403 on the statuses: stops, names Commit statuses: Read and write",
           r.rc == 1 and len(r.stops()) == 1 and "needs Commit statuses: Read and write." in r.err and r.clean())
    r = run(probe, with_answer(pulls=forbidden("pull_requests=read")))
    yield "a 403 on the pull requests: stops, names Pull requests: Read and write", r.rc == 1 and "needs Pull requests: Read and write." in r.err and r.clean()
    r = run(probe, with_answer(runs=forbidden("actions=read"), statuses=forbidden("statuses=read")))
    yield ("Actions and Commit statuses both missing: one run names both",
           r.rc == 1 and len(r.stops()) == 2 and "needs Actions: Read." in r.err and "needs Commit statuses: Read and write." in r.err and r.clean())
    r = run(probe, with_answer(repo=[401, {}, '{"message":"Bad credentials"}']))
    yield "a 401: stops at once, the token expired or revoked", r.rc == 1 and r.paths() == [REPO] and "expired, revoked" in r.err and r.clean()
    r = run(probe, with_answer(repo=[404, {}, '{"message":"Not Found"}']))
    yield ("a 404 on the repository: stops at once, names the token's repository access",
           r.rc == 1 and r.paths() == [REPO] and "Repository access must list ephico2real2/cmapi-cluster-configs" in r.err and r.clean())
    r = run(probe, with_answer(runs=[404, {}, '{"message":"Not Found"}']))
    yield "a 404 on the runs list: stops, names Actions: Read and the workflow file", r.rc == 1 and "needs Actions: Read." in r.err and "no workflow ci.yml" in r.err and r.clean()
    r = run(probe, with_answer(runs=[403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1765324800"}, '{"message":"API rate limit exceeded"}']))
    yield ("a spent rate limit: stops, says so, and names no permission",
           r.rc == 1 and "rate limit is spent until 1765324800" in r.err and "needs Actions" not in r.err and r.clean())
    r = run(probe, with_answer(pulls=[502, {}, "<html>Bad Gateway</html>"]))
    yield "a 502: stops, GitHub's own failure and not a permission", r.rc == 1 and "GitHub's own failure" in r.err and "needs Pull" not in r.err and r.clean()
    r = run(probe, with_answer(repo=[301, {"Location": "https://localhost:PORT/elsewhere"}, '{"message":"Moved Permanently"}']))
    yield ("a redirect: stops, and is not followed",
           r.rc == 1 and r.paths() == [REPO] and "follows no redirect" in r.err and r.clean())
    r = run(probe, with_answer(runs=[200, {}, "<html>a portal's sign-in page</html>"]))
    yield "a 200 that is not JSON: stops", r.rc == 1 and "not JSON" in r.err and r.clean()
    r = run(probe, CMAPI_GITHUB_API=f"https://localhost:{closed_port()}")
    yield "nothing listening: stops with what it could not reach, no traceback", r.rc == 1 and "no answer from https://localhost:" in r.err and r.clean()
    r = run(probe, SSL_CERT_FILE=os.path.join(W, "other.crt"))
    yield ("a certificate of another CA: stops before any request, TLS is never off",
           r.rc == 1 and not r.requests and "no answer from" in r.err and "SSLCertVerificationError" in r.err and r.clean())
    r = run(probe, CMAPI_GITHUB_API=f"http://localhost:{PORT}")
    yield "a plain-HTTP API: refused before the token is read", r.rc == 2 and not r.oc and not r.requests and r.clean()
    r = run(probe, STUB_OC_RC="1")
    yield "oc cannot read the Secret: stops, names it", r.rc == 1 and "could not read Secret cmapi/cmapi-git-bot" in r.err and not r.requests and r.clean()
    r = run(probe, STUB_OC_OUT="")
    yield "the Secret holds no token: stops, the owner's step 3", r.rc == 1 and "has no token" in r.err and not r.requests and r.clean()
    r = run(probe, STUB_OC_OUT=base64.b64encode((TOKEN + "\n").encode()).decode())
    yield ("a token with a line break: stops before any request, and it is not printed",
           r.rc == 1 and "line break" in r.err and not r.requests and r.clean())
    # GitHub's message is cut at 200 characters. The token starts at 177, so a cut before the redaction would print 23 of its characters.
    r = run(probe, with_answer(runs=[403, {}, json.dumps({"message": "x" * 170 + "ECHO"})]))
    yield "a host that repeats the token across the cut: nothing of it printed", r.rc == 1 and "[the token]" in r.err and r.clean()
    problems = crc_settings_problems(probe)
    yield f"the probe's settings are CRC's: {problems}", not problems


def score(probe):
    return [(label, bool(ok)) for label, ok in cases(probe)]


MUTANTS = {
    "a 403 passes": ("if answer.status != 200:", "if answer.status not in (200, 403):"),
    "the permission not named": ("The bot's token needs {permission.name}: {permission.needed}.", "The bot's token needs a permission."),
    "a 401 read as a permission": ("if answer.status == 401:", "if False:"),
    "a rate limit read as a permission": ('if answer.status in (403, 429) and answer.headers.get("x-ratelimit-remaining") == "0":', "if False:"),
    "a 5xx read as a permission": ("if answer.status >= 500:", "if False:"),
    "a redirect read as a permission": ("if 300 <= answer.status < 400:", "if False:"),
    "the statuses not read": ("self.read(COMMIT_STATUSES, ", "(lambda *a: None)(COMMIT_STATUSES, "),
    "the runs of any event": ("/runs?event=pull_request&per_page=1", "/runs?per_page=1"),
    "the jobs never read": ("if listed and isinstance(listed[0], dict)", "if False and isinstance(listed[0], dict)"),
    "the repository's refusal read on": ("            raise Stop(refused[0])\n", "            pass\n"),
    "TLS verification off": ("self.tls = ssl.create_default_context()", "self.tls = ssl._create_unverified_context()"),
    "plain HTTP allowed": ('if parts.scheme != "https" or', 'if parts.scheme not in ("https", "http") or'),
    "the token read before the URL is checked": ("        api_parts(api)\n    except Usage", "        pass\n    except Usage"),
    "nothing redacted": ('return text.replace(self.token, "[the token]").replace(repr(self.token)[1:-1], "[the token]")', "return text"),
    "the cut before the redaction": ('return " ".join(self.redact(text).split())[:200]', 'return self.redact(" ".join(text.split())[:200])'),
    "a network failure is a traceback": ("except (OSError, http.client.HTTPException) as e:", "except http.client.HTTPException as e:"),
    "the token not checked": ("if not TOKEN_TEXT.fullmatch(token):", "if False:"),
    "the token stripped": ('token = base64.b64decode(encoded, validate=True).decode("ascii")', 'token = base64.b64decode(encoded, validate=True).decode("ascii").strip()'),
    "an empty Secret read as a token": ("if not encoded:", "if False:"),
    "another workflow": ('WORKFLOW = "ci.yml"', 'WORKFLOW = "ci.yaml"'),
}

try:
    rows = score(PROBE)
    bad = [l for l, ok in rows if not ok]
    for l, ok in rows:
        print(("  ok   " if ok else "  FAIL ") + l)
    survived = 0
    if "--no-mutants" not in sys.argv and not bad:
        text = open(PROBE).read()
        for name, (old, new) in MUTANTS.items():
            assert text.count(old) == 1, (name, old, text.count(old))
            m = os.path.join(W, "mutant.py")
            with open(m, "w") as f:
                f.write(text.replace(old, new))
            # To the first wrong case and no further.
            f = next((l for l, ok in cases(m) if not ok), None)
            print(f"  {'killed  ' if f else 'SURVIVED'} {name}" + (f" ({f[:70]})" if f else ""), flush=True)
            survived += 0 if f else 1
    print(f"probe cases failed: {len(bad)}, mutants survived: {survived}")
    sys.exit(1 if bad or survived else 0)
finally:
    shutil.rmtree(W, ignore_errors=True)
