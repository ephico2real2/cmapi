#!/usr/bin/env python3
"""ci-guard.py's install checks (#958, #961) and its image-pairing checks (#926) against mutants: each mutant puts back one way
an install can resolve, one way the two locks can drift apart, or one way charts can install images that are not the tested
commit's, and ci-guard.py must fail on it with the check that names it. Exit 1 when a mutant passes, is caught by another check,
or no longer applies to the file it mutates.

The mutants run on a copy of the repository made of symbolic links to the tracked files: ci-guard.py finds the repository from
its own path, so the copy's one real (mutated) file is the only difference. Needs PyYAML and git. usage: ci-guard-mutants.py"""
import os, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CI, REPORT = ".github/workflows/ci.yml", ".github/workflows/api-contract-report.yml"
LOCK = "python -m pip install --require-hashes --no-deps --only-binary :all: -r "
EDITABLE = "python -m pip install --no-deps --no-build-isolation --no-index -e cmapi"
EX_LOCK = "examples/local/requirements.txt"
SDK_WHEEL = '-m pip install --no-deps --no-index "$RUNNER_TEMP"/wheels/cmapi_sdk-*.whl'
MANIFESTS_END = LOCK + "cmapi/requirements.txt\n      - name: Shellcheck"    # the manifests job's Tools step ends here


def added(line):
    """A mutant that adds a line at the end of the manifests job's Tools step."""
    return MANIFESTS_END.replace("\n", "\n" + line + "\n", 1)


def otel_entry():
    """The reference code's lock entry of opentelemetry-api, which the image's lock holds too."""
    text = open(os.path.join(ROOT, EX_LOCK)).read()
    start = text.index("\nopentelemetry-api==") + 1
    return text[start:text.index("\n", start)]


# (name, file, old, new, the words of the ci-guard label that must fail). old must occur in the file exactly once.
MUTANTS = [
    ("reference-code resolves its direct pins (#958)", CI,
     LOCK + "examples/local/requirements.txt\n          python -m pip check\n      # tests/core/test_metadata_pattern",
     "python -m pip install -r examples/local/requirements.txt\n          python -m pip check\n      # tests/core/test_metadata_pattern",
     "ci.yml: every pip command"),
    ("service installs cmapi[test], which resolves the test tools (#961)", CI,
     LOCK + "examples/local/requirements.txt\n          " + EDITABLE + "\n          python -m pip check\n      # tests/service",
     'python -m pip install -e "cmapi[test]"\n      # tests/service',
     "ci.yml: every pip command"),
    ("service without the test tools' lock", CI,
     LOCK + "examples/local/requirements.txt\n          " + EDITABLE, EDITABLE, "ci.yml service-shard:"),
    ("service installs cmapi before the lock", CI,
     "          " + LOCK + "cmapi/requirements.txt\n          " + LOCK + "examples/local/requirements.txt\n          " + EDITABLE,
     "          " + EDITABLE + "\n          " + LOCK + "cmapi/requirements.txt\n          " + LOCK + "examples/local/requirements.txt",
     "ci.yml service-shard:"),
    ("service without pip check", CI,
     EDITABLE + "\n          python -m pip check\n      # tests/service", EDITABLE + "\n      # tests/service", "ci.yml service-shard:"),
    ("front-door's pip install -e cmapi, which resolves (#958)", CI,
     EDITABLE + "\n          python -m pip check\n          cd cmapi-portal-ui",
     "python -m pip install -e cmapi\n          python -m pip check\n          cd cmapi-portal-ui", "ci.yml: every pip command"),
    ("manifests installs three names, whose dependencies float (#912)", CI,
     "          " + LOCK + "cmapi/requirements.txt\n      - name: Shellcheck",
     "          python -m pip install pyyaml==6.0.2 httpx==0.28.1 google-re2==1.1.20251105\n      - name: Shellcheck",
     "ci.yml: every pip command"),
    ("a lock line with || true", CI,
     "          " + LOCK + "cmapi/requirements.txt\n      - name: Shellcheck",
     "          " + LOCK + "cmapi/requirements.txt || true\n      - name: Shellcheck", "ci.yml: every pip command"),
    ("a lock line with --no-require-hashes (pip 26.2)", CI,
     "-m pip install --require-hashes --no-deps --only-binary :all: -r cmapi-sdk/requirements.txt\n          \"$RUNNER_TEMP",
     "-m pip install --require-hashes --no-require-hashes --no-deps --only-binary :all: -r cmapi-sdk/requirements.txt\n"
     "          \"$RUNNER_TEMP", "ci.yml: every pip command"),
    ("one more install, split over a continuation line", CI,
     MANIFESTS_END, added("          python -m pip install \\\n            requests==2.32.3"),
     "ci.yml: every pip command"),
    ("an install with flags before the verb", CI,
     MANIFESTS_END, added("          python -m pip -q install requests==2.32.3"),
     "ci.yml: every pip command"),
    ("uv pip install, which resolves", CI,
     MANIFESTS_END, added("          uv pip install --system requests==2.32.3"),
     "ci.yml: every pip command"),
    ("no index but a find-links URL", CI,
     MANIFESTS_END, added("          python -m pip install --no-deps --no-index -f https://example.org/simple requests"),
     "ci.yml: every pip command"),
    ("an install with an option and its value before the verb", CI,
     MANIFESTS_END, added('          python -m pip --cache-dir "$RUNNER_TEMP/c" install requests==2.32.3'),
     "ci.yml: every pip command"),
    ("a second install behind && on a hashed line (charts)", CI,
     LOCK + '"$RUNNER_TEMP/pyyaml.txt"', LOCK + '"$RUNNER_TEMP/pyyaml.txt" && python -m pip install requests==2.32.3',
     "ci.yml: every pip command"),
    ("a second install behind ; on a line with no dependencies and no index (sdk)", CI,
     SDK_WHEEL, SDK_WHEEL + "; python -m pip install requests==2.32.3", "ci.yml: every pip command"),
    ("python -m venv --upgrade-deps, which takes the latest pip from PyPI", CI,
     MANIFESTS_END, added('          python -m venv --upgrade-deps "$RUNNER_TEMP/v"'), "ci.yml: every pip command"),
    ("uvx, which resolves", CI,
     MANIFESTS_END, added("          uvx ruff --version"), "ci.yml: every pip command"),
    ("the report installs cmapi unlocked (#961)", REPORT,
     LOCK + '"$CMAPI_SRC/cmapi/requirements.txt"\n          python -m pip install --no-deps --no-build-isolation --no-index "$CMAPI_SRC/cmapi"',
     'python -m pip install "$CMAPI_SRC/cmapi"', "api-contract-report.yml: every pip command"),
    ("the report installs cmapi with no dependencies and no lock", REPORT,
     "          " + LOCK + '"$CMAPI_SRC/cmapi/requirements.txt"\n', "", "api-contract-report.yml report:"),
    ("the report without pip check", REPORT,
     '--no-index "$CMAPI_SRC/cmapi"\n          python -m pip check\n', '--no-index "$CMAPI_SRC/cmapi"\n',
     "api-contract-report.yml report:"),
    ("the reference code's lock drifts from the image's", EX_LOCK,
     None, "opentelemetry-api==1.46.0 \\", "at the image lock's version"),
    ("a lock entry without its hashes", EX_LOCK,
     None, None, "has its SHA-256"),
    ("requirements.in changed and not relocked", "examples/local/requirements.in",
     "pytest==9.2.0", "pytest==9.1.0", "holds requirements.in's pins"),
    ("cmapi[test] pins a version the lock does not hold", "cmapi/pyproject.toml",
     '"jsonschema==4.26.0"', '"jsonschema==4.25.0"', "cmapi[test]'s pins"),
    ("lock.sh compiles the reference code without the image's constraint", "cmapi/lock.sh",
     "-c cmapi/requirements.txt -o examples/local/requirements.txt", "-o examples/local/requirements.txt", "cmapi/lock.sh writes"),
    ("lock.sh compiles the reference code before the image's lock, its constraint", "cmapi/lock.sh",
     'compile pyproject.toml requirements-image.in -o requirements.txt "$@"\n',
     '(cd .. && compile examples/local/requirements.in -c cmapi/requirements.txt -o examples/local/requirements.txt "$@")\n'
     'compile pyproject.toml requirements-image.in -o requirements.txt "$@"\n', "cmapi/lock.sh writes"),
    ("lock.sh takes any uv", "cmapi/lock.sh",
     '[[ $(uv --version | cut -d\' \' -f2) == "$uv_version" ]] ||', "true ||", "cmapi/lock.sh writes"),
    ("lock.sh without the 14-day cooldown", "cmapi/lock.sh",
     'export UV_EXCLUDE_NEWER="${UV_EXCLUDE_NEWER:-14 days}"', "export UV_EXCLUDE_NEWER=", "cmapi/lock.sh writes"),
    ("the audit installs the service tests' set by resolving cmapi[test]", "cmapi/audit.sh",
     'pip_install "$image" --require-hashes --no-deps --only-binary "$binary" -r "$root/examples/local/requirements.txt"',
     'pip_install "$image" "$work/cmapi[test]"', "audit.sh installs every set by hash"),
    ("the audit installs the reference code's set unhashed", "cmapi/audit.sh",
     'pip_install "$examples" --require-hashes --no-deps --only-binary "$binary" -r',
     'pip_install "$examples" -r', "audit.sh installs every set by hash"),
    ("the audit installs cmapi by resolving it, on its `if pip_install` line", "cmapi/audit.sh",
     'if pip_install "$image" --no-deps --no-build-isolation --no-index "$work/cmapi" &&',
     'if pip_install "$image" "$work/cmapi[test]" &&', "audit.sh installs every set by hash"),
    ("the audit runs one more install, with pip itself", "cmapi/audit.sh",
     '"$image" -m pip uninstall --quiet --yes cmapi',
     '"$image" -m pip install --quiet requests\n"$image" -m pip uninstall --quiet --yes cmapi', "audit.sh installs every set by hash"),
    ("run.sh installs the direct pins and a floating name", "examples/local/run.sh",
     'install -q --require-hashes --no-deps -r "$HERE/requirements.txt"', 'install -q -r "$HERE/requirements.in" requests',
     "examples/local/run.sh installs"),
    ("lock.sh names an unhashed install of uv", "cmapi/lock.sh",
     'uv_install="python -m pip install --require-hashes --no-deps --only-binary :all: -r cmapi/lock-uv.txt"',
     "uv_install=\"pip install 'uv==$uv_version'\"", "cmapi/lock.sh's uv is installed by hash"),
    ("uv's hashed entry pins another version than lock.sh's", "cmapi/lock-uv.txt",
     "uv==0.13.7 \\", "uv==0.13.13 \\", "cmapi/lock.sh's uv is installed by hash"),
    # #926: charts installs the tested commit's own images, the PR's archives or the pushed commit's GHCR digests, and
    # nothing in the workflow can check out another commit, widen the PR build or read another artifact.
    ("a push installs its first parent's images (#926, run 47113228951)", CI,
     '-n "$count" HEAD)', '-n "$count" HEAD^1)', "a push installs the images of its own commit"),
    ("a push falls back to the history although its images were built", CI,
     "then count=1; else count=40; fi", "then count=40; else count=40; fi", "a push installs the images of its own commit"),
    ("the GHCR lookup runs on a pull request too", CI,
     "      - name: The images, by digest, of this commit on GHCR\n        if: github.event_name == 'push'\n",
     "      - name: The images, by digest, of this commit on GHCR\n", "a push installs the images of its own commit"),
    ("charts starts before the images job has published", CI,
     "    needs: [images-pr, images]\n", "    needs: images-pr\n", "charts waits for the PR build"),
    ("charts runs after a failed images job", CI,
     "needs.images.result == 'skipped'", "needs.images.result == 'failure'", "charts waits for the PR build"),
    ("the PR archives are built from main", CI,
     "          persist-credentials: false\n      - &image_meta",
     "          persist-credentials: false\n          ref: main\n      - &image_meta",
     "images-pr checks out the workflow commit"),
    ("charts tests main's configuration on a PR", CI,
     "          fetch-depth: 50\n      - uses: actions/setup-python",
     "          fetch-depth: 50\n          ref: main\n      - uses: actions/setup-python",
     "charts checks out the workflow commit"),
    ("charts downloads a PR artifact by wildcard", CI,
     "          name: pr-images\n          path: ${{ runner.temp }}/pr-images",
     "          pattern: pr-*\n          path: ${{ runner.temp }}/pr-images",
     "charts selects the downloaded archives"),
    ("the download reads another run's artifact", CI,
     "          name: pr-images\n          path: ${{ runner.temp }}/pr-images\n",
     "          name: pr-images\n          path: ${{ runner.temp }}/pr-images\n          run-id: 1\n          github-token: ${{ github.token }}\n",
     "charts selects the downloaded archives"),
    ("the selection unsets the archive directory", CI,
     '          echo "CMAPI_KIND_IMAGE_DIR=$RUNNER_TEMP/pr-images" >>"$GITHUB_ENV"\n',
     '          echo "CMAPI_KIND_IMAGE_DIR=$RUNNER_TEMP/pr-images" >>"$GITHUB_ENV"\n          echo "CMAPI_KIND_IMAGE_DIR=" >>"$GITHUB_ENV"\n',
     "charts selects the downloaded archives"),
    ("the PR selection names main's published tag", CI,
     'IMAGE=ghcr.io/ephico2real2/cmapi:pr-$COMMIT"', 'IMAGE=ghcr.io/ephico2real2/cmapi:sha-$COMMIT"',
     "charts selects the downloaded archives"),
    ("the PR selection's commit is not the PR build's", CI,
     "COMMIT: ${{ needs.images-pr.outputs.commit }}", "COMMIT: ${{ github.sha }}", "charts selects the downloaded archives"),
    ("the restore drill skipped on pull requests", CI,
     "        env:\n          CMAPI_KIND_NAME: cmapi-restore\n",
     "        if: github.event_name == 'push'\n        env:\n          CMAPI_KIND_NAME: cmapi-restore\n",
     "both event paths run deploy/tests/restore-test.sh"),
    # #1074: the service tests in shards. Each mutant is a way a test of the suite can go unrun, or a shard's failure can leave
    # the required check `service` green.
    ("fail-fast left on, so one shard's failure cancels the others' tests", CI,
     "      fail-fast: false\n      matrix:\n        shard: [1, 2, 3, 4, 5, 6]", "      matrix:\n        shard: [1, 2, 3, 4, 5, 6]",
     "service-shard: the shards are 1 to N"),
    ("a shard number missing from the matrix", CI,
     "        shard: [1, 2, 3, 4, 5, 6]", "        shard: [1, 2, 3, 4, 6]", "service-shard: the shards are 1 to N"),
    ("six shards of seven: a seventh of the suite runs nowhere", CI,
     "SHARD: ${{ matrix.shard }}/${{ strategy.job-total }}", "SHARD: ${{ matrix.shard }}/7", "service-shard: each shard runs the suite's one command"),
    ("a shard deselects a file", CI,
     '--shard "$SHARD" --shard-record "$RECORD"', '--shard "$SHARD" --shard-record "$RECORD" --deselect tests/service/test_flow.py',
     "service-shard: each shard runs the suite's one command"),
    ("a shard that may fail", CI,
     "    runs-on: ubuntu-latest\n    strategy:\n      fail-fast: false\n",
     "    runs-on: ubuntu-latest\n    continue-on-error: true\n    strategy:\n      fail-fast: false\n",
     "service-shard: every shard runs on every event"),
    ("a shard's record is optional", CI,
     "          path: ${{ runner.temp }}/service-shard-${{ matrix.shard }}.json\n          if-no-files-found: error",
     "          path: ${{ runner.temp }}/service-shard-${{ matrix.shard }}.json\n          if-no-files-found: warn",
     "service-shard: each shard uploads its record"),
    ("the required check is skipped, so green, when a shard fails", CI,
     "    needs: service-shard\n    if: always()\n", "    needs: service-shard\n", "service: the required check runs after the shards"),
    ("the required check does not wait for the shards", CI,
     "    needs: service-shard\n    if: always()\n", "    if: always()\n", "service: the required check runs after the shards"),
    ("the required check ignores the shards' result", CI,
     "RESULT: ${{ needs.service-shard.result }}", "RESULT: success", "service: it fails unless the shards' result is success"),
    ("the required check reads another run's records", CI,
     "          pattern: service-shard-*\n", "          pattern: service-shard-*\n          run-id: 1\n          github-token: ${{ github.token }}\n",
     "service: the records are this run's"),
    ("the required check has no verifier step", CI,
     "      # Also when the download failed: the check then names each shard whose record is missing.\n"
     "      - name: Every shard passed, and between them they ran and passed each test once\n        if: always()\n"
     "        env:\n          RESULT: ${{ needs.service-shard.result }}\n"
     '        run: python3 cmapi/tests/service/shards.py check "$RUNNER_TEMP/service-shards" --result "$RESULT" '
     '--durations "$RUNNER_TEMP/shard-durations.json" --summary "$GITHUB_STEP_SUMMARY"\n', "",
     "service: it fails unless the shards' result is success"),
    ("the required check passes whatever it finds", CI,
     '--summary "$GITHUB_STEP_SUMMARY"\n', '--summary "$GITHUB_STEP_SUMMARY" || true\n',
     "service: it fails unless the shards' result is success"),
    ("images-pr pushes the portal", CI,
     "outputs: type=docker,dest=${{ runner.temp }}/cmapi-portal.tar\n          push: false",
     "outputs: type=docker,dest=${{ runner.temp }}/cmapi-portal.tar\n          push: true",
     "images-pr: cmapi-portal is exported locally"),
    ("images-pr may write packages", CI,
     "  images-pr:\n    if: github.event_name == 'pull_request'\n",
     "  images-pr:\n    if: github.event_name == 'pull_request'\n    permissions:\n      contents: read\n      packages: write\n",
     "PR builds inherit contents: read"),
    ("the upload passes with no archive", CI,
     "          retention-days: 1\n          if-no-files-found: error\n", "          retention-days: 1\n          if-no-files-found: warn\n",
     "images-pr uploads both Docker archives"),
]


# issuerpolicy's Go (#895): each job's setup-go, told apart by the step after it.
GO_MOD = "cmapi/tests/core/issuerpolicy/go.mod"
GO_STEP = "      - uses: actions/setup-go@b7ad1dad31e06c5925ef5d2fc7ad053ef454303e # v7.0.0\n        with:\n          go-version: 1.25.0\n"
for jid, after in (("reference-code", "      - name: The Kyverno CLI"), ("service-shard", "      # The tests run on what the image ships")):
    tail = "          cache-dependency-path: |\n            cmapi/tests/core/yamlread/go.sum\n            cmapi/tests/core/issuerpolicy/go.sum\n" + after
    MUTANTS += [
        (f"{jid}: setup-go by a moving tag", CI, GO_STEP + tail, GO_STEP.replace("b7ad1dad31e06c5925ef5d2fc7ad053ef454303e", "v7") + tail,
         f"{jid}: issuerpolicy's Go"),
        (f"{jid}: no setup-go", CI, "      # The exact Go of issuerpolicy/go.mod's go line, which ci-guard.py holds them to (#895).\n" + GO_STEP + tail, after,
         f"{jid}: issuerpolicy's Go"),
        (f"{jid}: a floating Go", CI, GO_STEP + tail, GO_STEP.replace("1.25.0", "'1.25'") + tail, f"{jid}: issuerpolicy's Go"),
    ]
MUTANTS += [
    ("reference-code: the core tests may skip without Go", CI, '          CMAPI_REQUIRE_NODE: "1"\n          CMAPI_REQUIRE_GO: "1"\n',
     '          CMAPI_REQUIRE_NODE: "1"\n', "reference-code: issuerpolicy's Go"),
    ("issuerpolicy's go line floats", GO_MOD, "\ngo 1.25.0\n", "\ngo 1.25\n", "issuerpolicy Go: an exact go line"),
    ("issuerpolicy's apiserver module unhashed", GO_MOD[:-3] + "sum", "k8s.io/apiserver v0.35.1 h1:potxdhhTL4i6AYAa2QCwtlhtB1eCdWQFvJV6fXgJzxs=\n", "",
     "issuerpolicy go.sum"),
]


def mutate(text, old, new, name):
    if name == "the reference code's lock drifts from the image's":
        old = otel_entry()
    if name == "a lock entry without its hashes":
        entry = otel_entry()
        start = text.index(entry)
        end = text.index("    # via", start)
        return text[:start] + entry.rstrip(" \\") + "\n" + text[end:]
    if text.count(old) != 1:
        raise SystemExit(f"mutant no longer applies ({text.count(old)} matches): {name}")
    return text.replace(old, new)


def guard(tree):
    out = subprocess.run([sys.executable, os.path.join(tree, "deploy/tests/ci-guard.py"), os.path.join(tree, CI)],
                         capture_output=True, text=True)
    return out.returncode, [line[7:] for line in out.stdout.splitlines() if line.startswith("  FAIL ")]


def main():
    files = subprocess.run(["git", "-C", ROOT, "ls-files", "-z"], capture_output=True, text=True, check=True).stdout.split("\0")
    with tempfile.TemporaryDirectory(prefix="ci-guard-mutants.") as tree:
        for rel in filter(None, files):
            dest = os.path.join(tree, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            os.symlink(os.path.join(ROOT, rel), dest)
        for rel in {m[1] for m in MUTANTS} | {"deploy/tests/ci-guard.py", "examples/local/requirements.in", "cmapi/lock-uv.txt"}:
            if not os.path.lexists(os.path.join(tree, rel)):    # a file not committed yet: the working tree's
                os.symlink(os.path.join(ROOT, rel), os.path.join(tree, rel))
        rc, fails = guard(tree)
        print(f"  {'ok  ' if rc == 0 and not fails else 'FAIL'} the unmutated tree passes ci-guard.py: {fails}")
        bad = [] if rc == 0 and not fails else ["unmutated"]
        for name, rel, old, new, label in MUTANTS:
            link = os.path.join(tree, rel)
            text = open(link).read()
            os.unlink(link)
            with open(link, "w") as f:
                f.write(mutate(text, old, new, name))
            rc, fails = guard(tree)
            os.unlink(link)
            os.symlink(os.path.join(ROOT, rel), link)
            caught = rc == 1 and any(label in fail for fail in fails)
            print(f"  {'ok  ' if caught else 'FAIL'} caught: {name} ({rel}): exit {rc}, {[f[:110] for f in fails]}")
            if not caught:
                bad.append(name)
    print(f"ci-guard mutants: {len(MUTANTS)}, not caught: {len(bad)}")
    sys.exit(1 if bad else 0)


main()
