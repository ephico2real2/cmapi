#!/usr/bin/env python3
"""The manifests job: nothing floating, each download verified, render's result checked positively, and each test the review
added actually run. From the review of PR #89. Needs PyYAML in this Python. usage: ci-guard.py [<ci.yml>]. Exit 1 on any failure."""
import os, re, sys
import yaml
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, ".github/workflows/ci.yml")
ci = yaml.safe_load(open(path)); job = ci["jobs"]["manifests"]
steps = job["steps"]; fails = []
def check(ok, label):
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok: fails.append(label)
# The two jobs that run the core tests build issuerpolicy/main.go, the API server's admission CEL (#895): each sets up the exact Go
# of its go.mod by a pinned action before its Test step, which requires Go rather than skip, and the module's sums lock each module.
GO_MOD = "cmapi/tests/core/issuerpolicy/go.mod"
module = open(os.path.join(ROOT, GO_MOD)).read()
go_line = re.search(r"^go (\d+\.\d+\.\d+)$", module, re.M)
check(go_line is not None and not re.search(r"^(toolchain|replace)\s", module, re.M), "issuerpolicy Go: an exact go line, no toolchain or replace")
for jid in ("reference-code", "service-shard"):    # service-shard: the service tests in shards (#1074)
    js = ci["jobs"][jid]["steps"]
    setup = [s for s in js if s.get("uses", "").startswith("actions/setup-go@")]
    test = next((s for s in js if s.get("name") == "Test"), None)
    check(len(setup) == 1 and re.fullmatch(r"actions/setup-go@[0-9a-f]{40}", setup[0]["uses"]) is not None
          and go_line is not None and str((setup[0].get("with") or {}).get("go-version")) == go_line.group(1)
          and "issuerpolicy/go.sum" in str((setup[0].get("with") or {}).get("cache-dependency-path"))
          and test is not None and js.index(setup[0]) < js.index(test) and (test.get("env") or {}).get("CMAPI_REQUIRE_GO") == "1",
          f"{jid}: issuerpolicy's Go set up, pinned and required")
sums = {tuple(l.split()[:2]) for l in open(os.path.join(ROOT, GO_MOD[:-3] + "sum")).read().splitlines() if re.fullmatch(r"\S+ \S+ h1:\S+=", l)}
deps = re.findall(r"^\s*(?:require\s+)?(\S+) (v\S+)(?: // indirect)?$", module, re.M)
check(bool(deps) and all((n, v + x) in sums for n, v in deps for x in ("", "/go.mod")), "issuerpolicy go.sum: every module and its go.mod hashed")
check(job["runs-on"] == "ubuntu-24.04", "the runner is a named release, not ubuntu-latest")
envs = [v for s in steps for v in (s.get("env") or {}).values() if "raw.githubusercontent" in v]
check(envs and not [e for e in envs if re.search(r"/(master|main)/", e)], "the schema URLs are pinned by commit, not master or main")
runs = "\n".join(s.get("run", "") for s in steps)
downloads = re.findall(r"curl -fsSL --retry \d+ -o (\S+) (\S+)", runs)    # --retry: a transient 503 is tried again (#609)
check(len(downloads) >= 3, f"{len(downloads)} downloads")
for out, url in downloads:
    check(re.search(r'echo "[0-9a-f]{64}  ' + re.escape(out) + r'" \| sha256sum -c -', runs) is not None, f"{out} is verified by SHA-256")
check(ci.get("permissions") == {"contents": "read"} and "permissions" not in job, "contents: read, no widening in the job")
co = next(s for s in steps if s.get("uses", "").startswith("actions/checkout"))
check((co.get("with") or {}).get("persist-credentials") is False, "persist-credentials: false")
check(all(re.search(r"@[0-9a-f]{40}", s["uses"]) for s in steps if "uses" in s), "actions by full SHA")
check("https://dl.k8s.io" in runs, "kubectl is pinned too: the runner's floats with the runner image")
check("deploy/render-test.sh" in runs, "render.sh's result is checked, not only the absence of the placeholder")
for script in ("deploy/tests/ldap-identities-test.sh", "deploy/secrets-test.sh", "deploy/tests/ci-guard.py", "deploy/tests/ci-guard-mutants.py", "deploy/tests/download-retry-test.py", "deploy/tests/doc12-test.py", "deploy/tests/kind-test-stubbed.sh", "deploy/tests/db-probe-test.py", "deploy/tests/mutate-secrets.py", "deploy/tests/np-reach-test.sh", "deploy/tests/deliverer-policy-test.sh", "deploy/tests/crc-guard-test.py", "deploy/tests/crc-scripts-test.sh", "deploy/tests/crc-backup-test.sh", "deploy/tests/doc13-test.py", "deploy/tests/realm-test.py", "deploy/tests/oidc-login-test.py", "deploy/tests/tree-hygiene.py",
               "deploy/tests/argocd-vendor-test.py", "deploy/tests/argocd-bootstrap-test.py", "deploy/tests/argocd-proof-test.py", "deploy/tests/argocd-containment-test.sh",
               "deploy/tests/argocd-containment-stub-test.py",
               "deploy/tests/loadtest-stack-test.sh", "deploy/tests/handover-test.py", "deploy/tests/apply-in-order-test.sh",
               "deploy/tests/alert-rules-test.py", "dashboards/convert.py --check"):
    check(script in runs, f"the job runs {script}")
# #90, twice now: GNU's stat -f writes the file system's details on stdout before it fails, so "stat -f ... || stat -c ..." on Linux gives both. -c goes first, wherever a script reads a mode.
bsd_first = [f"{os.path.relpath(os.path.join(d, f), ROOT)}:{n}" for d, _, fs in os.walk(os.path.join(ROOT, "deploy")) for f in fs if f.endswith((".sh", ".py")) and f != "ci-guard.py"
             for n, line in enumerate(open(os.path.join(d, f), errors="replace"), 1) if not line.lstrip().startswith("#") and re.search(r"\bstat -f\b", line) and not re.search(r"\bstat -c\b.*\bstat -f\b", line)]
check(not bsd_first, f"stat -c before stat -f: {bsd_first}")
shellchecked = next(s["run"] for s in steps if s.get("name") == "Shellcheck")
# The chart path's two scripts leave with the charts (Wave 4), and this job has never checked them.
charts = ("deploy/baseline-crc.sh", "deploy/release-crc.sh")
scripts = [os.path.relpath(os.path.join(d, f), ROOT) for d, _, fs in os.walk(os.path.join(ROOT, "deploy")) for f in fs if f.endswith(".sh") and "helm" not in d]
check("deploy/tests/kind-test-stubs/*" in shellchecked, "shellcheck covers the kind-test stubs")
check("examples/cmapi-sso/ldap/apply-test-identities.sh" in shellchecked, "shellcheck covers the script that writes to the shared LDAP")
for f in sorted(set(scripts) - set(charts)):
    check(f in shellchecked or f.rsplit("/", 1)[0] + "/*.sh" in shellchecked, f"shellcheck covers {f}")
# The images job (#545): the only job that may write, with only what it needs; it pushes from main alone, one manifest per tag.
images = ci["jobs"].get("images") or {}
isteps = images.get("steps") or []
check(images.get("runs-on") == "ubuntu-24.04", "images: the runner is a named release")
check(images.get("permissions") == {"contents": "read", "packages": "write", "id-token": "write", "attestations": "write"}, "images: contents read; packages, id-token and attestations write; nothing else")
check([n for n, j in ci["jobs"].items() if "permissions" in j] == ["images"], "images is the only job that widens the token")
check(bool(isteps) and all(re.search(r"@[0-9a-f]{40}$", s["uses"]) for s in isteps if "uses" in s), "images: actions by full SHA")
ico = next((s for s in isteps if s.get("uses", "").startswith("actions/checkout")), {})
check((ico.get("with") or {}).get("persist-credentials") is False, "images: persist-credentials: false")
publish_if = "github.event_name == 'push' && github.ref == 'refs/heads/main' && github.repository == 'ephico2real2/cmapi'"
check(images.get("if") == publish_if, "only a main push in the upstream repository starts the write-enabled job")
pr = ci["jobs"].get("images-pr", {})
check(pr.get("if") == "github.event_name == 'pull_request'" and "permissions" not in pr, "PR builds inherit contents: read")
matrix = (images.get("strategy") or {}).get("matrix", {}).get("include", [])
check({entry["name"] for entry in matrix} == {"cmapi", "cmapi-portal"}, "publisher builds both images")
def build_step(steps):
    return next((s for s in steps if s.get("uses", "").startswith("docker/build-push-action@")), {})
pr_steps = pr.get("steps", [])
pr_builds = [s for s in pr_steps if s.get("uses", "").startswith("docker/build-push-action@")]
tag_suffix = ":pr-${{ steps.meta.outputs.commit }}"
archive_paths = []
check(len(pr_builds) == len(matrix), "PR exports one archive per published image")
for entry in matrix:
    name = entry["name"]
    archive = "${{ runner.temp }}/" + name + ".tar"
    archive_paths.append(archive)
    pr_build = next((s["with"] for s in pr_builds if s["with"].get("file") == entry["file"]), {})
    check(pr_build.get("context") == entry["context"] and pr_build.get("platforms") == "linux/amd64"
          and pr_build.get("tags") == f"ghcr.io/ephico2real2/{name}{tag_suffix}"
          and pr_build.get("push") is False and pr_build.get("outputs") == f"type=docker,dest={archive}",
          f"images-pr: {name} is exported locally with the tested commit tag")
upload = next(s for s in pr_steps if s.get("uses", "").startswith("actions/upload-artifact@"))
check(all(pr_steps.index(build) < pr_steps.index(upload) for build in pr_builds)
      and set(upload["with"]["path"].splitlines()) == set(archive_paths)
      and upload["with"].get("if-no-files-found") == "error" and "if" not in upload and "continue-on-error" not in upload,
      "images-pr uploads both Docker archives together after both builds")
bw = build_step(isteps).get("with", {})
check(bw.get("outputs") == "type=image,name=${{ env.IMAGE }},push-by-digest=true,name-canonical=true,push=true"
      and "tags" not in bw, "the build exports by digest before making a deployable tag")
check(bw.get("provenance") is False and bw.get("sbom") is False, "images: no buildx attestations, so a tag is one manifest")
check(bw.get("platforms") == "linux/amd64", "images: linux/amd64, CRC's platform")
check(all(a in bw.get("build-args", "") for a in ("GIT_COMMIT=${{ steps.meta.outputs.commit }}", "BUILD_VERSION=${{ steps.meta.outputs.version }}")), "images: the build args of the revision label and the version")
check("commit=$(git rev-parse --short=10 HEAD)" in "\n".join(s.get("run", "") for s in isteps), "images: the commit is the 10-character one crc-image.sh and crc-proof.sh compare")
attest = next((s for s in isteps if s.get("uses", "").startswith("actions/attest@")), {}).get("with") or {}
check(attest.get("subject-digest") == "${{ steps.build.outputs.digest }}" and attest.get("subject-name") == "${{ env.IMAGE }}", "images: the attestation is of the pushed digest")
verify = next((s for s in isteps if "imagetools inspect" in s.get("run", "")), {})
verify_run = verify.get("run", "")
check('ref="$IMAGE@$DIGEST"' in verify_run and verify_run.count('imagetools inspect "$ref"') == 2
      and verify.get("env", {}).get("DIGEST") == "${{ steps.build.outputs.digest }}",
      "the descriptor and label are read from the same pushed digest")
sign = next((s for s in isteps if s.get("uses", "").startswith("actions/attest@")), {})
publish = next((s for s in isteps if "imagetools create" in s.get("run", "")), {})
check(bool(sign and verify and publish) and isteps.index(build_step(isteps)) < isteps.index(verify) < isteps.index(sign) < isteps.index(publish)
      and 'imagetools create --prefer-index=false --tag "$tag" "$IMAGE@$DIGEST"' in publish["run"]
      and publish.get("env", {}).get("DIGEST") == "${{ steps.build.outputs.digest }}" and "if" not in publish,
      "only a verified, successfully attested digest becomes the deployment tag")
# #655: the dependency audit runs on every change with the command a developer runs, and what the image and the service tests
# install comes from the hashed lock, so the audited set is the shipped one. Nothing in the workflow can skip the audit or
# hide its failure, and the audit asks OSV with no ignore list (the review of #658).
audit = ci["jobs"].get("dependency-audit") or {}
asteps = audit.get("steps") or []
check(audit.get("runs-on") == "ubuntu-24.04" and not {"if", "permissions", "continue-on-error", "env", "container"} & set(audit),
      "dependency-audit: a named runner, every pull request and push, contents: read, and its failure fails the workflow")
check(bool(asteps) and all(re.search(r"@[0-9a-f]{40}$", s["uses"]) for s in asteps if "uses" in s), "dependency-audit: actions by full SHA")
audit_runs = [s for s in asteps if "cmapi/audit.sh" in s.get("run", "")]
check(len(audit_runs) == 1 and audit_runs[0]["run"].strip() == "cmapi/audit.sh python" and set(audit_runs[0]) <= {"name", "run"},
      "dependency-audit: runs cmapi/audit.sh, with no if, continue-on-error, env or shell on the step")
check(not [k for k in (ci.get("env") or {}) if k.startswith(("PIP_", "CMAPI_AUDIT"))] and all("env" not in s for s in asteps),
      "dependency-audit: no environment variable configures pip, pip-audit or the audit")
def code_of(path):
    return "\n".join(line for line in open(os.path.join(ROOT, path)) if not line.lstrip().startswith("#"))
audit_sh, osv_audit = code_of("cmapi/audit.sh"), code_of("cmapi/audit/osv_audit.py")
check('"--vulnerability-service", "osv"' in osv_audit and '"--strict"' in osv_audit and "audit/osv_audit.py" in audit_sh
      and not re.search(r"ignore-vuln|--osv-url|--dry-run|--skip-editable|PIP_AUDIT", audit_sh + osv_audit),
      "the audit asks OSV, strictly, with no ignore list")
# Every line of audit.sh that installs, wherever pip_install or pip stands in it (`if pip_install ... &&` too), beside the
# function itself: its one pip install only passes the caller's arguments on.
audit_installs = [line.strip() for line in audit_sh.splitlines() if re.search(r"\bpip_install\b|\bpip[0-9.]*\s+(?:-\S+\s+)*install\b", line)
                  and not line.startswith("pip_install() {") and line.strip() != '"$1" -m pip install --quiet --disable-pip-version-check "${@:2}"']
check(len([line for line in audit_installs if "--require-hashes --no-deps" in line]) == 5
      and all("--require-hashes" in line or {"--no-deps", "--no-index"} <= set(line.split()) for line in audit_installs)
      and len(re.findall(r'-r "\$root/examples/local/requirements\.txt"', audit_sh)) == 2
      and "1) failed+=" in audit_sh and "*) unaudited+=" in audit_sh
      and "((${#failed[@]})) && exit 1" in audit_sh and "((${#unaudited[@]})) && exit 3" in audit_sh,
      "audit.sh installs every set by hash (the audit tools', the image's, the service tests', the reference code's, the SDK generator's; #961), and fails on an advisory (1) and on a set that was not audited (3)")
# #658: a new venv has the pip its interpreter bundles (25.0.1 on the runner, in six advisories). Every venv of the audit is
# made by venv(), which puts the lock's pip in it by hash before anything is installed or audited.
venv_body = re.search(r"^venv\(\) \{\n(.*?)^\}", audit_sh, re.M | re.S)
locked_pip = code_of("cmapi/locked-pip.sh")
check(bool(venv_body) and '"$here/locked-pip.sh" "$work/$1/bin/python" ||' in venv_body.group(1)
      and len(re.findall(r"-m venv\b", audit_sh)) == 1 and "-m venv" in venv_body.group(1)
      and re.search(r"pip install [^\n]*--require-hashes --no-deps -r \"\$entry\"", locked_pip) is not None
      and "/requirements.txt\"" in locked_pip and "awk '/^pip==/" in locked_pip,
      "every venv of the audit gets the lock's pip, by hash, before it is used")
# #958, #961: an install that resolves takes whatever PyPI published last; opentelemetry-api 1.46.0 broke FastAPI 0.162.2 on
# its release day. Every pip command of every workflow beside ci.yml (continuation lines joined, comments dropped) is one of two
# forms: a hashed lock, wheels only (pip, "Secure installs": "Hashes are required for all dependencies"), or a local package
# with no dependencies and no index ("install your project using pip and --no-deps"). --no-index also stops a build from
# fetching its backend, which pip's build isolation would take unhashed from the index.
# A pip line is found by how pip is run, whatever follows it: `pip --cache-dir X install` has no "pip install" in it, and
# uvx, pipx and `python -m venv --upgrade-deps` ("the latest version in PyPI", docs.python.org/3/library/venv.html) install
# too. Such a line is one simple command, `<python> -m pip install ...` or `<python> -m pip check`, with the verb right after
# pip: a second command behind && or ; would pass on the first one's flags.
workflows = os.path.dirname(os.path.abspath(path))
PIP_RUN = r"(?:^|[\s/\"'=(])(?:pip[x0-9.]*|easy_install|uvx?)(?=[\s\"']|$)|setup\.py(?=\s|$)|--upgrade-deps\b"
def pip_lines(steps):
    code = "\n".join(re.sub(r"\\\n\s*", " ", s.get("run", "")) for s in steps)
    lines = [line.split("#", 1)[0].strip() for line in code.splitlines()]
    return [line for line in lines if re.search(PIP_RUN, line)]
def pip_form_ok(line):
    words = set(line.split())
    if re.search(r"://|git\+|[;&|`]|\$\(|(?:^|\s)(?:-i|--index-url|--extra-index-url|-f|--find-links|"
                 r"--trusted-host|--no-require-hashes|-U|--upgrade|--pre|-c|--constraint)(?:[=\s]|$)", line):
        return False
    command = re.fullmatch(r"\S+ -m pip (check|install \S.*)", line)
    if not command:
        return False
    if command[1] == "check":
        return True
    return ({"--require-hashes", "--no-deps", "--only-binary", ":all:", "-r"} <= words
            or ({"--no-deps", "--no-index"} <= words and "-r" not in words and "--requirement" not in words))
wf_files = sorted(f for f in os.listdir(workflows) if f.endswith((".yml", ".yaml")))
wf = {f: yaml.safe_load(open(os.path.join(workflows, f))) for f in wf_files}
check("api-contract-report.yml" in wf, f"the reusable report workflow is beside ci.yml: {wf_files}")
for f in wf_files:
    loose = [line for j in (wf[f].get("jobs") or {}).values() for line in pip_lines(j.get("steps") or []) if not pip_form_ok(line)]
    check(not loose, f"{f}: every pip command installs a hashed lock, or a local package with no dependencies and no index (#961): {loose}")
# The jobs that install cmapi's sets, exactly, in order, as whole lines: a commented or echoed lock line, "|| true", one more
# install or a missing pip check fails here. service-shard and front-door install cmapi as the image does (cmapi/Containerfile);
# service-shard adds the test tools from the reference code's lock, which is the image's at every shared version (below).
lock = "python -m pip install --require-hashes --no-deps --only-binary :all: -r "
editable = "python -m pip install --no-deps --no-build-isolation --no-index -e cmapi"
expected = {
    ("ci.yml", "reference-code"): [lock + "examples/local/requirements.txt", "python -m pip check"],
    ("ci.yml", "service-shard"): [lock + "cmapi/requirements.txt", lock + "examples/local/requirements.txt", editable, "python -m pip check",
                            '"$RUNNER_TEMP/sdk-generator/bin/python" -m pip install --require-hashes --no-deps --only-binary :all: -r cmapi-sdk/requirements.txt',
                            '"$RUNNER_TEMP/sdk-generator/bin/python" -m pip check'],
    ("ci.yml", "front-door"): [lock + "cmapi/requirements.txt", editable, "python -m pip check"],
    ("ci.yml", "manifests"): [lock + "cmapi/requirements.txt"],
    ("api-contract-report.yml", "report"): [lock + '"$CMAPI_SRC/cmapi/requirements.txt"',
                                            'python -m pip install --no-deps --no-build-isolation --no-index "$CMAPI_SRC/cmapi"', "python -m pip check"],
}
for (f, name), want in expected.items():
    got = pip_lines(((wf.get(f) or {}).get("jobs") or {}).get(name, {}).get("steps") or [])
    check(got == want, f"{f} {name}: the hashed lock(s), then cmapi with no dependencies and no index, then pip check, and no other pip (#958, #961): {got}")
# The reference code's lock (#961) is cmapi/lock.sh's, constrained by the image's lock, so each package both hold is at one
# version and the service job's second lock changes nothing the image ships. Its direct pins are in it (not stale), every
# entry has a hash, and cmapi[test]'s pins are its versions. One uv version writes every lock.
def text_of(rel):    # a missing file reads empty, so its checks fail by name
    return open(os.path.join(ROOT, rel)).read() if os.path.isfile(os.path.join(ROOT, rel)) else ""
def pins(rel):
    return {m[1].lower(): m[2] for m in re.finditer(r"^([A-Za-z0-9_.-]+)==([^\s\\;]+)", text_of(rel), re.M)}
image_pins, example_pins = pins("cmapi/requirements.txt"), pins("examples/local/requirements.txt")
drift = sorted(f"{k} {image_pins[k]} != {example_pins[k]}" for k in image_pins.keys() & example_pins.keys() if image_pins[k] != example_pins[k])
check(bool(example_pins) and not drift, f"examples/local/requirements.txt is at the image lock's version of every package they share: {drift}")
entries = re.split(r"\n(?=[A-Za-z0-9_.-]+==)", "\n" + text_of("examples/local/requirements.txt"))[1:]
unhashed = [e.split(None, 1)[0] for e in entries if not re.search(r"--hash=sha256:[0-9a-f]{64}", e)]
check(len(entries) == len(example_pins) and not unhashed, f"every entry of examples/local/requirements.txt has its SHA-256: {unhashed}")
direct = {m[1].lower(): m[2] for m in re.finditer(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?==(\S+)", text_of("examples/local/requirements.in"), re.M)}
stale = sorted(f"{k}=={v}" for k, v in direct.items() if example_pins.get(k) != v)
check(bool(direct) and not stale, f"examples/local/requirements.txt holds requirements.in's pins (run cmapi/lock.sh): {stale}")
test_extra = re.search(r"^test = \[(.*)\]$", text_of("cmapi/pyproject.toml"), re.M)
test_pins = dict(re.findall(r'"([A-Za-z0-9_.-]+)==([^"]+)"', test_extra.group(1))) if test_extra else {}
check(bool(test_pins) and all(example_pins.get(k.lower()) == v for k, v in test_pins.items()),
      f"cmapi[test]'s pins are the versions of the lock the service job takes its test tools from: {test_pins}")
lock_sh = code_of("cmapi/lock.sh")
check("(cd .. && compile examples/local/requirements.in -c cmapi/requirements.txt -o examples/local/requirements.txt \"$@\")" in lock_sh
      and 0 <= lock_sh.find("compile pyproject.toml") < lock_sh.find("compile examples/local/requirements.in")
      and re.search(r"^uv_version=\d+\.\d+\.\d+$", lock_sh, re.M) and '[[ $(uv --version | cut -d\' \' -f2) == "$uv_version" ]] ||' in lock_sh
      and 'export UV_EXCLUDE_NEWER="${UV_EXCLUDE_NEWER:-14 days}"' in lock_sh,
      "cmapi/lock.sh writes the reference code's lock after the image's and constrained by it, with its one uv and the 14-day cooldown")
# lock.sh's uv writes every hash the installs trust, so it is installed by hash itself: cmapi/lock-uv.txt pins lock.sh's
# version with PyPI's SHA-256 of each of its files, and lock.sh names that install, never `pip install uv==...`.
uv_lock, uv_pin = text_of("cmapi/lock-uv.txt"), re.search(r"^uv_version=(\S+)$", lock_sh, re.M)
check(bool(uv_pin) and pins("cmapi/lock-uv.txt") == {"uv": uv_pin[1]} and len(re.findall(r"--hash=sha256:[0-9a-f]{64}", uv_lock)) >= 2
      and lock_sh.count("pip install --require-hashes --no-deps --only-binary :all: -r cmapi/lock-uv.txt") == 1
      and not re.search(r"pip install (?!--require-hashes --no-deps --only-binary :all: -r cmapi/lock-uv\.txt)", lock_sh),
      "cmapi/lock.sh's uv is installed by hash: cmapi/lock-uv.txt pins lock.sh's uv version with its SHA-256s, and lock.sh names no other install")
# examples/local/run.sh (#961): its venv takes the lock by hash with nothing resolved, then pip check, and no other pip. Not
# wheels only: an Intel Mac has no wheel of cryptography (INSTALL.md 4.1).
run_pips = [line.strip() for line in code_of("examples/local/run.sh").splitlines() if re.search(PIP_RUN, line)]
check(run_pips == ['"$STACK/venv/bin/pip" install -q --require-hashes --no-deps -r "$HERE/requirements.txt"', '"$STACK/venv/bin/pip" check'],
      f"examples/local/run.sh installs the reference code's lock by hash with no dependencies resolved, then pip check, and no other pip: {run_pips}")
# The image: exactly two installs. The lock by hash, wheels only, nothing resolved; then cmapi itself with the lock's build
# backend and no index. Any other pip install line fails here. An index or a host needs no check: with --require-hashes pip
# installs only the files whose SHA-256 the lock holds, wherever they come from (pip, "Secure installs").
containerfile = code_of("cmapi/Containerfile")
pip_lines = [line.split() for line in re.findall(r"\bpip[0-9.]* +install\b[^\n]*", containerfile)]
check(len(pip_lines) == 2
      and {"--require-hashes", "--no-deps", "--only-binary", ":all:", "-r", "requirements.txt"} <= set(pip_lines[0])
      and {"--no-deps", "--no-build-isolation", "--no-index", "."} <= set(pip_lines[1]) and "-r" not in pip_lines[1],
      "the image installs the hashed lock from wheels, then cmapi with no index, and nothing else")
check(re.search(r"--no-index \.\s*&&\s*\\\n\s*pip check &&", containerfile) is not None,
      "the image's build fails when the lock does not satisfy pyproject.toml (pip check)")
# #663: BuildKit retries no 4xx when it pulls a FROM image, and a 401 from registry.redhat.io stopped images-pr. Every job that
# builds an image first fetches its FROM images with deploy/base-images.py (retries with a doubling wait, each blob checked by
# digest), and its build reads them from that layout. No job builds an image any other way.
builders = sorted(n for n, j in ci["jobs"].items() if build_step(j.get("steps", [])))
check(builders == ["front-door", "images", "images-pr"], f"the jobs that build an image: {builders}")
other_builds = [n for n, j in ci["jobs"].items() for s in j.get("steps", [])
                if re.search(r"\b(docker|podman|buildah)\s+(buildx\s+)?(build|bud)\b", s.get("run", ""))]
check(not other_builds, f"no job builds an image outside docker/build-push-action: {other_builds}")
for name in builders:
    bsteps = ci["jobs"][name]["steps"]
    for build in (s for s in bsteps if s.get("uses", "").startswith("docker/build-push-action@")):
        base = next((s for s in bsteps if "deploy/base-images.py" in s.get("run", "")
                     and s.get("env", {}).get("FILE") == build["with"]["file"]), {})
        bwith = build.get("with") or {}
        m = re.search(r'^contexts=\$\(python3 deploy/base-images\.py --containerfile "\$FILE" --layout "\$RUNNER_TEMP/base-images(?:/\$FILE)?" '
                      r'--platform (\S+) --attempts (\d+) --delay (\d+(?:\.\d+)?)\)\n'
                      r"printf 'contexts<<CONTEXTS\\n%s\\nCONTEXTS\\n' \"\$contexts\" >>\"\$GITHUB_OUTPUT\"\n?$", base.get("run", ""))
        check(bool(m) and int(m[2]) >= 3 and float(m[3]) > 0 and bsteps.index(base) < bsteps.index(build),
              f"{name}: the base images are fetched before the build, with at least 3 attempts and a growing wait")
        check(bool(m) and m[1] == bwith.get("platforms") and (base.get("env") or {}).get("FILE") == bwith.get("file"),
              f"{name}: they are fetched for the build's own Containerfile and platform")
        check(base.get("id") and bwith.get("build-contexts") == "${{ steps." + base["id"] + ".outputs.contexts }}", f"{name}: the build reads its base images from that layout")
        # BUILDKIT_SYNTAX, like a `# syntax=` line (which base-images.py refuses), makes BuildKit pull a frontend image itself.
        check("BUILDKIT_SYNTAX" not in str(bwith.get("build-args", "")), f"{name}: the build names no frontend image to pull")
# Its two skopeo commands, exactly: no flag that turns off TLS or a check, and the copy to oci: keeps the registry's bytes.
# And the one place that runs them adds nothing to them.
base_code = code_of("deploy/base-images.py")
check(re.findall(r"subprocess\.\w+\(([^\n]*)\)\.stdout", base_code) == ['["skopeo", *args], check=True, capture_output=True, timeout=SKOPEO_TIMEOUT']
      and len(re.findall(r"\b(?:subprocess\.(?:run|Popen|call|check_\w+)|os\.(?:system|popen|exec\w+|spawn\w+))\(", base_code)) == 1,
      "base-images.py runs one command, skopeo with the arguments of its two calls and no other")
skopeo_calls = re.findall(r"\bskopeo\((\"[^()\n]*)\)", base_code)
check(skopeo_calls == ['"inspect", "--raw", f"docker://{repo}@{pinned}"',
                       '"copy", "--quiet", "--preserve-digests", "--remove-signatures", f"docker://{repo}@{image}", f"oci:{layout}"'],
      f"base-images.py runs skopeo with its TLS and digest checks, and copies each image unchanged: {skopeo_calls}")
# #650: OpenShift runs each image as an arbitrary UID in group 0 with no capabilities. A file of the image that such a user
# cannot read fails only when it is served: under /static, Starlette sends 200 and then a cut body. So each image's build, as
# such a user and after the last change to its files, fails on a path it cannot read, a directory it cannot search or a program
# it cannot run. The check is a RUN of the Containerfile, so every job that builds the image runs it (images, images-pr,
# front-door). Every COPY of the final stage lands under a path that the check reads, so a new one cannot escape it.
def final_stage(path):
    """The final stage's instructions as (INSTRUCTION, rest), continuations joined, comments and blank lines dropped."""
    logical, buf = [], ""
    for raw in open(os.path.join(ROOT, path)).read().splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if s.endswith("\\"):
            buf += s[:-1] + " "
            continue
        word, _, rest = (buf + s).partition(" ")
        logical.append((word.upper(), rest.strip())); buf = ""
    start = max((i for i, (w, _) in enumerate(logical) if w == "FROM"), default=-1)
    return logical[start + 1:]
# The check's user: a UID that owns no file of either image, in group 0. A rootless build maps the container's UIDs 0 to 65536
# with shadow's default SUB_UID_COUNT of 65536, and a UID outside the map stops the RUN at "setup user: invalid argument"
# (Podman's troubleshooting guide, 10), so the UID stays below that; 65534 is the kernel's overflow UID, which an unmapped
# owner shows as.
MODES_USER = "54321:0"
def modes_run(paths, more="", wrote=""):
    """The RUN, whole. The guard compares all of it: a list of its clauses passes a check that also holds 'exit 0;' before
    them, 'bad="";' after them, an 'if false' around them or a find option in paths, and none of those reads a mode."""
    return " ".join(('''set -eu;
        canary=$(mktemp); chmod 000 "$canary";
        if [ -r "$canary" ]; then echo "the modes check cannot see modes: this user reads a file of mode 000" >&2; exit 1; fi;
        rm -f "$canary";
        paths="''' + paths + '''";
        bad=$( { [ "$(id -G)" = 0 ] || echo "the check runs in groups $(id -G), not in group 0 alone";
                 find $paths -user "$(id -u)" -exec echo "owned by the check UID, so the kernel read its owner bits:" {} +;
                 find $paths ! -type l -exec sh -c 'for p; do [ -r "$p" ] || echo "cannot read $p"; done' sh {} +;
                 find $paths -type l -exec sh -c 'for p; do [ -e "$p" ] || continue; [ -r "$p" ] || echo "cannot read $p (a link: its target)"; if [ -d "$p" ] || [ -n "$(find -H "$p" -maxdepth 0 -type f -perm -100)" ]; then [ -x "$p" ] || echo "cannot search or run $p (a link: its target)"; fi; done' sh {} +;
                 find $paths \\( -type d -o -type f -perm -100 \\) -exec sh -c 'for p; do [ -x "$p" ] || echo "cannot search or run $p"; done' sh {} +;
                 ''' + more + '''
               } 2>&1 ) || true;
        if [ -n "$bad" ]; then printf 'Not usable by an arbitrary UID in group 0 (#650):\\n%s\\n' "$bad" >&2; exit 1; fi;
        echo "image modes (#650): an arbitrary UID ($(id -u)) in group 0 reads every file and searches every directory under $paths''' + wrote + '"').split())
# After the check, only instructions that change no file of the image.
METADATA = {"USER", "EXPOSE", "ENTRYPOINT", "CMD", "STOPSIGNAL", "HEALTHCHECK", "LABEL", "ENV"}
uid, _, gid = MODES_USER.partition(":")
check(gid == "0" and 0 < int(uid) < 65534 and uid not in ("1001", "101"),
      f"the modes check's user ({MODES_USER}) is in group 0, is not an image's own user, and is a UID that a rootless build maps")
for path, runtime_user, paths, more, wrote in (
        ("cmapi/Containerfile", "1001", "/opt/app-root /etc/cmapi /usr/local/bin", "", ""),
        ("cmapi-portal-ui/Containerfile", "101", "/usr/share/nginx/html /etc/nginx /docker-entrypoint.sh /docker-entrypoint.d",
         'for p in /etc/nginx /etc/nginx/conf.d /etc/nginx/nginx.conf; do [ -w "$p" ] || echo "cannot write $p"; done;',
         ", and writes the entrypoint's files")):
    stage = final_stage(path)
    at = next((i for i, (w, r) in enumerate(stage) if w == "USER" and r == MODES_USER), None)
    run = stage[at + 1][1] if at is not None and at + 1 < len(stage) and stage[at + 1][0] == "RUN" else ""
    check(" ".join(run.split()) == modes_run(paths, more, wrote),
          f"{path}: as USER {MODES_USER}, the build runs the modes check and nothing else, canary first, over {paths}")
    # SHELL ["/bin/true"] would run the RUN above as an argument of true, and pass it without reading a mode.
    shells = [r for w, r in stage if w == "SHELL"]
    check(not shells, f"{path}: the final stage keeps the default shell, so the check runs as written: {shells}")
    after = stage[at + 2:] if run else []
    users = [r for w, r in after if w == "USER"]
    check(bool(run) and all(w in METADATA for w, _ in after) and users == [runtime_user],
          f"{path}: the check follows the last change to the image's files, and the image then runs as {runtime_user}: {after}")
    checked = paths.split()
    workdir, landed = "/", []
    for w, r in stage:
        if w == "WORKDIR":
            workdir = os.path.normpath(os.path.join(workdir, r))
        elif w in ("COPY", "ADD"):
            # A destination that this guard cannot place counts as outside: a variable, in it or in the WORKDIR it is
            # relative to, or the JSON form.
            dest = r.split()[-1]
            unplaced = "$" in dest or r.rstrip().endswith("]") or (not dest.startswith("/") and "$" in workdir)
            landed.append(dest if unplaced else os.path.normpath(os.path.join(workdir, dest)))
    escaped = [d for d in landed if not any(d == p or d.startswith(p + "/") for p in checked)]
    check(bool(landed) and not escaped,
          f"{path}: every COPY of the final stage lands, by a literal path, under a path the check reads ({checked}); outside it: {escaped}")
# The charts and sdk jobs (#28, the review of PR #902): a pipe fails when its first command fails, and every tool is verified.
for name in ("charts", "sdk"):
    shell = ((ci["jobs"][name].get("defaults") or {}).get("run") or {}).get("shell")
    check(shell == "bash", f"{name}: the shell is named, so each step runs with pipefail (with none named it is bash -e): {shell}")
# #926: the images and the charts under test are one commit only when each job checks out the commit of the run. A ref or a
# repository on any of the three checkouts pairs another commit's images or configuration with a commit check that still agrees.
# With neither, actions/checkout takes github.sha: the merge commit on a PR, the pushed commit on a push.
for job_name in ("images-pr", "images", "charts"):
    checkouts = [s.get("with") or {} for s in (ci["jobs"].get(job_name) or {}).get("steps", [])
                 if s.get("uses", "").startswith("actions/checkout@")]
    check(len(checkouts) == 1
          and checkouts[0].get("ref", "${{ github.sha }}") == "${{ github.sha }}"
          and checkouts[0].get("repository", "${{ github.repository }}") == "${{ github.repository }}",
          f"{job_name} checks out the workflow commit")
# #926: on each event one of the two image jobs is skipped. A PR requires its build to succeed; a push requires the published
# images, or their job skipped (a fork).
chart_job = ci["jobs"]["charts"]
chart_steps = chart_job["steps"]
check(chart_job.get("needs") == ["images-pr", "images"]
      and chart_job.get("if") == "!cancelled() && ((github.event_name == 'push' && (needs.images.result == 'success' || "
                                 "needs.images.result == 'skipped')) || needs.images-pr.result == 'success')",
      "charts waits for the PR build on pull requests and for the published images on pushes")
download = next(s for s in chart_steps if s.get("uses", "").startswith("actions/download-artifact@"))
select = next(s for s in chart_steps if "CMAPI_KIND_IMAGE_DIR=" in s.get("run", ""))
pr_event = "github.event_name == 'pull_request'"
# The whole of each step, not a part of it: download-artifact with a run-id, a repository or a github-token reads another run's
# artifact, and a line added to the selection can name another image or unset the archive directory.
check(download.get("if") == select.get("if") == pr_event
      and download["with"] == {"name": upload["with"]["name"], "path": "${{ runner.temp }}/pr-images"}
      and pr.get("outputs", {}).get("commit") == "${{ steps.meta.outputs.commit }}"
      and select.get("env") == {"COMMIT": "${{ needs.images-pr.outputs.commit }}"}
      and sorted(select["run"].splitlines()) == sorted(f'echo "{line}" >>"$GITHUB_ENV"' for line in
              ("CMAPI_KIND_IMAGE_DIR=$RUNNER_TEMP/pr-images", "COMMIT=$COMMIT", "IMAGE=ghcr.io/ephico2real2/cmapi:pr-$COMMIT",
               "PORTAL_IMAGE=ghcr.io/ephico2real2/cmapi-portal:pr-$COMMIT")),
      "charts selects the downloaded archives and their commit tags only on a PR, and nothing else")
lookup = [s for s in chart_steps if "ghcr-images.py" in s.get("run", "")]
lookup_run = [line.strip() for line in lookup[0]["run"].splitlines() if not line.strip().startswith("#")] if lookup else []
check(len(lookup) == 1 and lookup[0].get("if") == "github.event_name == 'push'"
      and lookup[0].get("env") == {"BUILT": "${{ needs.images.result }}"}
      and lookup_run == ['if [ "$BUILT" = success ]; then count=1; else count=40; fi',
                         'python helm/tests/ghcr-images.py $(git log --first-parent --format=%h --abbrev=10 -n "$count" HEAD) | tee -a "$GITHUB_ENV"'],
      "a push installs the images of its own commit once they are published, and of the history only where they are not built")
for script in ("helm/tests/kind-charts.sh", "deploy/tests/restore-test.sh"):
    run = next(s for s in chart_steps if s.get("run", "").startswith(script))
    check("if" not in run and run["run"] == f'{script} "$IMAGE" "$PORTAL_IMAGE" "$COMMIT"'
          and chart_steps.index(download) < chart_steps.index(select) < chart_steps.index(run)
          and lookup and chart_steps.index(lookup[0]) < chart_steps.index(run),
          f"both event paths run {script} with the selected images and commit")
cruns = "\n".join(s.get("run", "") for s in ci["jobs"]["charts"]["steps"])
cdownloads = [out for out, _ in re.findall(r"curl -fsSL --retry \d+ -o (\S+) (\S+)", cruns)]
unverified = [out for out in cdownloads if not re.search(r'echo "[0-9a-f]{64}  ' + re.escape(out) + r'" \| sha256sum -c -', cruns)]
check("helm.tar.gz" in cdownloads and not unverified, f"charts: helm and each other download is verified by SHA-256: {cdownloads}, not {unverified}")
unhashed = [line.strip() for line in cruns.splitlines() if "pip install" in line and "--require-hashes" not in line]
check(not unhashed, f"charts: pip installs by hash only: {unhashed}")
# #1074: the service tests in shards. Every shard runs the suite's one command, with only its own --shard of the matrix's
# total and its record added; fail-fast is off, so one shard's failure cancels no other. The required check `service` (branch
# protection names it) runs always(): a skipped job reports "Success" to branch protection. It fails unless the shards' result
# is success and their records, from this run alone, show each collected test kept and run by exactly one shard.
sjob, gate = ci["jobs"].get("service-shard") or {}, ci["jobs"].get("service") or {}
ssteps, gsteps = sjob.get("steps") or [], gate.get("steps") or []
strategy = sjob.get("strategy") or {}
shard_list = (strategy.get("matrix") or {}).get("shard") or []
check(strategy.get("fail-fast") is False and set(strategy.get("matrix") or {}) == {"shard"}
      and len(shard_list) >= 2 and shard_list == list(range(1, len(shard_list) + 1)),
      f"service-shard: the shards are 1 to N in one matrix variable, and fail-fast is off: {strategy}")
check(not {"if", "continue-on-error", "permissions", "needs"} & set(sjob) and all(not {"if", "continue-on-error"} & set(s) for s in ssteps),
      "service-shard: every shard runs on every event, and each step's failure is the shard's")
SHARD_RUN = ("python -m pytest tests/service -q -W ignore::DeprecationWarning -W ignore::pydantic.warnings.UnsupportedFieldAttributeWarning "
             '-p shard_plugin --shard "$SHARD" --shard-record "$RECORD"')
SHARD_ENV = {"PYTHONPATH": "src:tests/service", "CMAPI_TEST_DATABASE_URL": "postgresql://cmapi:cmapi@127.0.0.1:55432/cmapi",
             "CMAPI_TEST_REQUIRE_SSHD": "1", "CMAPI_REQUIRE_GO": "1", "CMAPI_REQUIRE_OASDIFF": "1", "CMAPI_REQUIRE_PROMTOOL": "1",
             "CMAPI_REQUIRE_SDK": "1",
             "CMAPI_SDK_PYTHON": "${{ runner.temp }}/sdk-generator/bin/python", "SHARD": "${{ matrix.shard }}/${{ strategy.job-total }}",
             "RECORD": "${{ runner.temp }}/service-shard-${{ matrix.shard }}.json"}
tests = [s for s in ssteps if re.search(r"\bpytest\b", s.get("run", ""))]
check(len(tests) == 1 and tests[0]["run"].strip() == SHARD_RUN and tests[0].get("env") == SHARD_ENV and tests[0].get("working-directory") == "cmapi",
      "service-shard: each shard runs the suite's one command with its own --shard of the matrix's total, and records what it ran")
supload = [s for s in ssteps if s.get("uses", "").startswith("actions/upload-artifact@")]
check(len(supload) == 1 and bool(tests) and ssteps.index(tests[0]) < ssteps.index(supload[0])
      and supload[0]["with"] == {"name": "service-shard-${{ matrix.shard }}", "path": "${{ runner.temp }}/service-shard-${{ matrix.shard }}.json",
                                 "if-no-files-found": "error", "retention-days": 14, "overwrite": True},
      "service-shard: each shard uploads its record after its tests, and the upload fails without it")
check(gate.get("needs") in ("service-shard", ["service-shard"]) and gate.get("if") == "always()" and gate.get("runs-on") == "ubuntu-24.04"
      and not {"continue-on-error", "permissions", "strategy", "services"} & set(gate),
      "service: the required check runs after the shards whatever their result, and its failure is the run's")
gdown = [s for s in gsteps if s.get("uses", "").startswith("actions/download-artifact@")]
gcheck = [s for s in gsteps if "shards.py check" in s.get("run", "")]
check(len(gdown) == 1 and gdown[0].get("with") == {"pattern": "service-shard-*", "merge-multiple": True, "path": "${{ runner.temp }}/service-shards"}
      and "if" not in gdown[0], "service: the records are this run's, downloaded by the shards' artifact name")
check(len(gcheck) == 1 and bool(gdown) and gsteps.index(gdown[0]) < gsteps.index(gcheck[0])
      and gcheck[0]["run"].strip() == 'python3 cmapi/tests/service/shards.py check "$RUNNER_TEMP/service-shards" --result "$RESULT" '
                                       '--durations "$RUNNER_TEMP/shard-durations.json" --summary "$GITHUB_STEP_SUMMARY"'
      and gcheck[0].get("env") == {"RESULT": "${{ needs.service-shard.result }}"} and gcheck[0].get("if") == "always()"
      and "continue-on-error" not in gcheck[0],
      "service: it fails unless the shards' result is success and their records show each test kept, run and passed once")
check(all(re.search(r"@[0-9a-f]{40}$", s["uses"]) for s in ssteps + gsteps if "uses" in s), "service-shard and service: actions by full SHA")
gco = next((s for s in gsteps if s.get("uses", "").startswith("actions/checkout@")), {})
check((gco.get("with") or {}).get("persist-credentials") is False, "service: persist-credentials: false")
print("ci cases failed:", len(fails)); sys.exit(1 if fails else 0)
