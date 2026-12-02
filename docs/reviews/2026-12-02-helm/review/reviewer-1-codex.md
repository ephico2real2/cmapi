# Reviewer 1 · cmapi PR #902 · 2026-12-02

**Request changes.** A wrong generator output path can erase source files. The charts accept images the plain deployment rejects. A restore can reuse its source archive name, and the drill can report WAL recovery without selecting the base backup that makes the result conclusive.

I reviewed the PR body, decisions D1–D6, the supplied diff and the 62 changed files it identifies in `head/`. All finding coordinates refer to that original tree. I made changes only in `export/`. The patch and its regression tests appear in full below. The standalone copy is [codex-fix.diff](codex-fix.diff).

**Every test below is not run.** The load check returned `sysctl: sysctl fmt -1 1024 1: Operation not permitted`. I followed the final Clarification and did a static review. I did not run Helm, render, lint, build, audit, or start a cluster. Before/after statements below describe expected outcomes from source inspection. The measurements in the PR belong to its author. Primary-source quotations and links below were checked on 2026-12-02.

## Findings requiring changes

| Severity | Original file and line | Scenario, correction and regression |
|---|---|---|
| High | `cmapi-sdk/generate.py:189` | On a valid contract, generation recursively deletes any existing output directory before even invoking the generator. A typo such as choosing the project's source directory loses unrelated files, including when generation subsequently fails. Build in a temporary sibling and publish by rename to a new or empty destination. The change intentionally requires a fresh output path for an existing nonempty build. `test_generator_preserves_existing_output` checks both the exit status and a sentinel file. |
| High · security | `helm/cmapi-api/templates/_helpers.tpl:12`, `helm/cmapi-worker/templates/_helpers.tpl:12`, `helm/cmapi-portal/templates/_helpers.tpl:12`, `helm/cmapi-database/values.schema.json:17` | A digest from an unrelated repository passes. The API and worker would mount database and Git credentials into that image. Match the application paths accepted by `deploy/render.sh`, including its internal OpenShift mirror, and the database's upstream PostgreSQL repository. The new `behaviour()` cases distinguish a bare tag, a digest in the wrong repository and the approved application mirror. |
| High | `helm/cmapi-database/templates/cluster.yaml:6`, `templates/backup.yaml:25` in the same chart | Two differently named ObjectStores can point to the same bucket and prefix. The check allows the same server name in this case. CNPG can then stall at its empty-archive check during recovery. Enforce different source and destination server names whenever the recovered cluster will archive. Refuse the obsolete ObjectStore-level server name as well. New render cases exercise an alias, a valid new name and a disallowed configuration field. |
| High | `docs/22-backup-and-restore.md:62`, `:65`, `:69`, `:81` | An old completed Backup CR, even one belonging to another database, is sufficient evidence under the original deletion instructions. The restore then reapplies stock values and can repoint the retained store away from a site's endpoint or private CA. Save the release overrides, verify the source catalog and recovery chain, preserve surviving data, suspend reconciliation and recreate the release with the saved overrides. Restore the two deployments' counts individually (prod specifies 3 API, 2 worker). The runbook contract test checks the saved values, counts and verified manifest handoff. Destructive operator steps were reviewed only as text. |
| High · security | `cmapi-sdk/cli.py:100`, `:132`, `:143`; `cmapi-sdk/generate.py:192` | An HTTP base URL sends the bearer token in cleartext. An echoed token or a response cookie reaches output, and formatting the generated authenticated client can include both the token field and the cached Authorization header. Require HTTPS for authenticated CLI requests, redact sensitive output, suppress transport exception text, handle misplaced global options without echoing them, and suppress generated client field representations. A redirect with no completed operation must exit nonzero. The TLS socket and client-repr regressions check a fresh synthetic token, including after opening the client. They also check the first UUID and the caller-supplied retry key at the receiver. |
| Medium | `helm/tests/compare-plain.py:56`, `:68`, `:79`, `:83`, `:94` | Dictionary construction overwrites duplicate resource identities. YAML loading discards repeated keys. Normalization removes arbitrary resource policies on either side and silently accepts missing or incorrect recommended labels. A template can therefore drift and pass. Detect duplicate keys and objects on input, check chart metadata values, require the keep policy on retained resources, validate the three deployment checksums and traverse site files outside the three named bootstrap directories. `ParityTests` includes a valid pair and four negative controls. The profile check also requires keep on the ObjectStore. |
| Medium | `deploy/tests/restore-test.sh:106`, `:113`, `:131`, `:139` | The second insert follows completion of the manual backup, but latest-backup recovery can choose a later scheduled backup containing that insert. A lexicographically larger last-archived filename does not prove the desired segment was archived. Pin the completed backup ID, create a named WAL restore point after commit, confirm its segment, restore to that point and assert both rows. Require archiving plus a completed backup owned by the **new** schedule. The drill and its source contract regression cover these conditions. |
| Medium · security | `deploy/tests/restore-test.sh:37`, `:39`, `:73`; `helm/tests/kind-charts.sh:33` | The test generates random credentials, but passes their values in kubectl's process arguments. The URI error path can print the unparsed value if its format differs. Use owner-only temporary files with `--from-file`, remove them after use, parse the URI without logging it, and require nonempty distinct cursor keys. The drill guard rejects literal credential arguments. |
| High | `helm/tests/kind-lib.sh:42`, `:45` | Two invocations can both observe an unused name. If the second creation fails, its EXIT trap can delete the first invocation's cluster. Mark the cluster as owned after successful creation. An ambiguous creation failure can leave resources for inspection. The stubbed collision test checks that a failed creator never calls delete. Also pass the secrets helper its kubeconfig through the environment to preserve paths with spaces. |
| Medium | `helm/tests/kind-charts.sh:29`, `:36`, `:63`; `helm/tests/kind-lib.sh:105`, `:120`; `deploy/tests/restore-test.sh:122`, `:126` | A failed SQL query inside a log message succeeds as an echo. A replica count of 20 matches the prefix 2. A non-200 version response can contain the expected commit, a transport failure can look like an unavailable database, and a failed PVC inventory command can be masked by a successful Secret read. Check the exact image migration head, quantities, statuses, JSON commit and independent inventory command exits. Wait for database health after uninstall. The mock HTTP and migration tests and the inventory/readiness source assertions cover the failed evidence paths. |
| Medium · security | `helm/tests/kind-lib.sh:49`, `deploy/tests/restore-test.sh:27`, `:30`; `docs/22-backup-and-restore.md:39` | Hashing an operator manifest authenticates its YAML bytes. The YAML can still start a tag-only image, including in an injected sidecar. The original runbook also applies the remote plugin URL without checking the printed checksum. Verify the local download, resolve prerequisite workload and injected image references before apply, and use digest references for the pulls. The new helper uses skopeo and PyYAML. Its regression covers both the operator reference and the encoded sidecar setting with a stubbed registry response. This is resolution at test/install time. A release tag changing **before** resolution can still select different bytes on a later run. |
| Medium · security | `.github/workflows/ci.yml:547`, `:564` | Pinning the Helm setup action's commit does not authenticate the downloaded Helm archive. PyYAML is version-pinned but installed without hashes. Verify the Helm release's published Linux amd64 checksum before extracting it and install PyYAML from the existing hashed application lock. `test_ci_checks_tool_bytes_and_propagates_failed_pipelines` checks the new job. |
| Medium | `.github/workflows/ci.yml:526`, `:581` | With the implicit Linux shell, a failed installed CLI can be masked by `wc` and the SDK artifact can still upload. Likewise, `tee` masks a failed GHCR lookup until a later step. Starting at `HEAD^1` also excludes a push's own already-published images. Use the explicit Bash shell for both jobs, write resolver output directly, and select the parent only for PR merge commits. The CI regression checks both job shells and the push starting revision. |

## Disposition of the seven claims

1. **Parity is partial in head.** Both set differences at `helm/tests/compare-plain.py:96` and `:97` catch missing and extra distinct identities. Lines 99–102 compare the whole normalized mapping and preserve list order. Selector fields participate in equality. The exceptions and multiplicity defects above limit that guarantee. Namespaces and CRC's reader, realm and deliverer resources are deliberately outside the five releases. Helm says its instance label “should be the `{{ .Release.Name }}`”. [Helm labels](https://helm.sh/docs/chart_best_practices/labels/)

2. **Application RBAC and pod defaults match the plain deployment on inspection.** The imports reader grants get/list/watch in the imports namespace to API and worker. Only the worker gets patch there (`helm/cmapi-instance/templates/rbac.yaml:22`, `helm/cmapi-worker/templates/worker.yaml:21`). The policies select the same workloads, peers and ports as `deploy/manifests/components/cmapi/40-networkpolicy.yaml`. The front door disables service-account token mounting. Pod contexts require non-root and RuntimeDefault seccomp, and containers including migrations disable privilege escalation and drop ALL capabilities. I found Secret references and a public CA bundle in the chart inputs, with no embedded credential values. The drill's argv exposure is a separate issue. On tag refusal, the anchored regex followed by Helm `fail` excludes a bare tag. The PostgreSQL schema requires the digest suffix too. This is a static proof of the condition; the negative render tests were not run. Kubernetes says “Only the digest will be used for pulling” when both tag and digest are present. [Kubernetes images](https://kubernetes.io/docs/concepts/containers/images/)

3. **The default backup objects use the documented API.** `helm/cmapi-database/templates/backup.yaml:21` and `:44` configure keep, retention on the ObjectStore and the plugin method on the schedule. `templates/cluster.yaml:25`, `:63` and `:69` keep the Cluster, select the WAL archiver and configure the external recovery source. The three profiles enable immediate and daily backups, with 14/30/30-day windows. CNPG specifies a “six-field cron expression” and recovery must “bootstrap a new cluster”. The plugin says the ObjectStore's serverName “must always be left empty”. Its retention field is “the `.spec.retentionPolicy` field of the `ObjectStore` resource”. The installation requirement is “1.30 or newer”, in the operator namespace. Helm documents that keep instructs it to “skip deleting this resource”. This protects against Helm deletion, and leaves manual cluster/namespace deletion and loss of S3 credentials as distinct failure modes. [CNPG 1.30.1 backup](https://github.com/cloudnative-pg/cloudnative-pg/blob/v1.30.1/docs/src/backup.md) · [CNPG 1.30.1 recovery](https://github.com/cloudnative-pg/cloudnative-pg/blob/v1.30.1/docs/src/recovery.md) · [Plugin v0.16.0 usage](https://github.com/cloudnative-pg/plugin-barman-cloud/blob/v0.16.0/web/docs/usage.md) · [Retention](https://github.com/cloudnative-pg/plugin-barman-cloud/blob/v0.16.0/web/docs/retention.md) · [Installation](https://github.com/cloudnative-pg/plugin-barman-cloud/blob/v0.16.0/web/docs/installation.mdx) · [Helm resource retention](https://helm.sh/docs/howto/charts_tips_and_tricks/)

4. **The drill checks row contents but the original test does not isolate WAL as their source.** The second write at `deploy/tests/restore-test.sh:109` occurs after a completed base backup, and `:136` checks its restored content. The schedule can keep running. PostgreSQL says “it is not safe to assume that all files older than `last_archived_wal` have also been successfully archived.” CNPG documents “mandatory to specify `backupID`” for named restore targets. The kind test independently checks namespace-local DB URIs, differing keys and changed config inside replacement pods. Both scripts use `set -euo pipefail`; that does not propagate failures hidden inside a successful logging command. Running with policies installed and reaching the API through port-forward does not exercise a denied peer. The author's Podman runs removed both policies. [PostgreSQL 17 archiver statistics](https://www.postgresql.org/docs/17/monitoring-stats.html#MONITORING-PG-STAT-ARCHIVER-VIEW) · [CNPG recovery targets](https://github.com/cloudnative-pg/cloudnative-pg/blob/v1.30.1/docs/src/recovery.md)

5. **Generator locking, audit wiring and contract versioning are present.** `cmapi-sdk/requirements.txt:212` pins openapi-python-client 0.30.0 with artifact hashes. `cmapi/lock.sh:29` regenerates that set and `cmapi/audit.sh:86` installs and audits it as set four. `cmapi-sdk/generate.py:184` compares versions, copies the contract and creates the package. `cmapi-sdk/cli.py:122` supplies a UUID only to an operation declaring Idempotency-Key, and preserves an explicit key. Some POSTs, such as admin resume, have no such contract parameter. The broad “all writes” claim should be read with that qualification. The original service tests compare two generated trees, inspect version/command coverage and exercise a real app. The dry-run assertion at `test_sdk_cli_28.py:155` observes stderr, while the service ignores the key on a dry run. The new receiver test observes the actual header. The release attachment is an operator step in `cmapi/contract/README.md`. The generator supports “OpenAPI 3.0 and 3.1 documents”. Its authenticated client declares the token and places it in cached headers; attrs documents that repr can “Include this attribute in the generated `__repr__` method.” [Generator v0.30.0](https://github.com/openapi-generators/openapi-python-client/blob/v0.30.0/README.md) · [Generated client template](https://github.com/openapi-generators/openapi-python-client/blob/v0.30.0/openapi_python_client/templates/client.py.jinja) · [attrs API](https://www.attrs.org/en/stable/api.html) · [Bearer token transport](https://www.rfc-editor.org/rfc/rfc6750#section-5.3)

6. **Manual workflow syntax review found valid job/step structure.** The triggers are `pull_request` and push to main. The new jobs inherit `contents: read` at `.github/workflows/ci.yml:10`, disable persisted checkout credentials, and reference actions by full 40-hex commits. Neither job reads repository secrets or requests package write, attestations or OIDC. The existing publishing job has its own main-push guard. The SDK artifact path uses the step context `runner.temp`. The app resolver asks public GHCR for both manifests for the same commit, then passes repository@digest references into Helm. Kind node and RustFS have digest suffixes. By contrast the CNPG installation manifest contains “image: ghcr.io/cloudnative-pg/cloudnative-pg:1.30.1”. GitHub documents “all of those that are not specified are set to `none`” and the implicit shell command “`bash -e {0}`”. The pinned setup action calls `downloadTool` then `extractTar`; Helm publishes the reviewed archive checksum. Pip's instructions say “Enable Hash-checking Mode” and “Disallow source distributions”. No GitHub workflow acceptance, actual registry lookup or artifact upload was observed here. [Workflow syntax](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax) · [CNPG release manifest](https://raw.githubusercontent.com/cloudnative-pg/cloudnative-pg/release-1.30/releases/cnpg-1.30.1.yaml) · [Setup action at its commit](https://github.com/Azure/setup-helm/blob/1a275c3b69536ee54be43f2070a358922e12c8d4/src/run.ts) · [Helm 3.19.0 release checksums](https://github.com/helm/helm/releases/tag/v3.19.0) · [pip secure installs](https://pip.pypa.io/en/stable/topics/secure-installs/)

7. **Failure and rollback are covered, with the operational gaps listed above.** `docs/22-backup-and-restore.md:98` covers WAL lag, missing media, archive conflicts and bootstrap credentials. Line 109 distinguishes release rollback, image rollback and PITR. A Helm rollback cannot undo bad database writes. CNPG says “The operator does not currently back up the underlying secrets”. The separate instance Secrets, storage credentials and site configuration need independent recovery. The measured 112 seconds is the author's small kind database from install to database health. It does not establish end-to-end production RTO or RPO. The drill does not exercise reconcile/admin resume or production rollback. [CNPG 1.30.1 recovery](https://github.com/cloudnative-pg/cloudnative-pg/blob/v1.30.1/docs/src/recovery.md)

## Low · report only

- `helm/tests/kind-lib.sh:111` describes a 90-second limit, but 30 iterations include two port-forwards, curl timeouts and sleeps. An unavailable endpoint can take substantially longer than the comment suggests.
- `helm/cmapi-database/values.yaml:21` and nearby chart comments refer to the older `docs/22-restore.md` filename. The shipped runbook is `docs/22-backup-and-restore.md`.

## Complete fix and regression code

The patch paths are relative to the repository root represented by `head/`. The expected failing controls above and the patched positive checks are all **not run**.

````diff
diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml
--- a/.github/workflows/ci.yml
+++ b/.github/workflows/ci.yml
@@ -506,6 +506,9 @@
     # version is the contract's (#28; cmapi-sdk/README.md). tests/service/test_sdk_cli_28.py proves what it does; this job keeps
     # the wheel of each run, which a release attaches (cmapi/contract/README.md, "Release a version").
     runs-on: ubuntu-24.04
+    defaults:
+      run:
+        shell: bash
     steps:
       - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
         with:
@@ -536,6 +539,9 @@
     # instances, then a database backed up, destroyed and restored (deploy/tests/restore-test.sh). The images are from GHCR by
     # digest, the newest main commit that has both: a pull request builds none.
     runs-on: ubuntu-24.04
+    defaults:
+      run:
+        shell: bash
     steps:
       - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
         with:
@@ -544,11 +550,11 @@
       - uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7.1.0
         with:
           python-version: '3.12'
-      - uses: azure/setup-helm@1a275c3b69536ee54be43f2070a358922e12c8d4 # v4.3.1
-        with:
-          version: v3.19.0
       - name: Tools
         run: |
+          curl -fsSL --retry 5 -o helm.tar.gz https://get.helm.sh/helm-v3.19.0-linux-amd64.tar.gz
+          echo "a7f81ce08007091b86d8bd696eb4d86b8d0f2e1b9f6c714be62f82f96a594496  helm.tar.gz" | sha256sum -c -
+          tar xzf helm.tar.gz linux-amd64/helm && sudo install -m 0755 linux-amd64/helm /usr/local/bin/helm
           curl -fsSL --retry 5 -o kubeconform.tar.gz https://github.com/yannh/kubeconform/releases/download/v0.6.7/kubeconform-linux-amd64.tar.gz
           echo "95f14e87aa28c09d5941f11bd024c1d02fdc0303ccaa23f61cef67bc92619d73  kubeconform.tar.gz" | sha256sum -c -
           tar xzf kubeconform.tar.gz kubeconform && sudo mv kubeconform /usr/local/bin/
@@ -561,14 +567,18 @@
           curl -fsSL --retry 5 -o kind https://github.com/kubernetes-sigs/kind/releases/download/v0.33.0/kind-linux-amd64
           echo "aee6151561422756b764a4ae28e7f44cda5af5a9eead3cc9985112b1de8d8e0d  kind" | sha256sum -c -
           chmod +x kind && sudo mv kind /usr/local/bin/
-          python -m pip install pyyaml==6.0.2
+          awk '/^pyyaml==/ { on=1 } on { print; if ($0 !~ /\\$/) exit }' cmapi/requirements.txt >"$RUNNER_TEMP/pyyaml.txt"
+          grep -q '^pyyaml==' "$RUNNER_TEMP/pyyaml.txt"
+          python -m pip install --require-hashes --no-deps --only-binary :all: -r "$RUNNER_TEMP/pyyaml.txt"
           helm version --short
       - name: Shellcheck
         run: shellcheck -x helm/tests/*.sh deploy/tests/restore-test.sh
       - name: helm/values/kind.yaml and crc.yaml are the plain manifests' values
         run: python helm/tests/plain-values.py --check
       - name: The charts render the plain manifests, and their own cases
-        run: python helm/tests/compare-plain.py
+        run: |
+          python helm/tests/test_review_guards.py
+          python helm/tests/compare-plain.py
       - name: kubeconform on every site and profile
         env:
           SCHEMAS: https://raw.githubusercontent.com/yannh/kubernetes-json-schema/102361970337d65537d40141dc29b991b8e95786/{{.NormalizedKubernetesVersion}}-standalone-strict/{{.ResourceKind}}{{.KindSuffix}}.json
@@ -578,8 +588,11 @@
           kubeconform -strict -summary -skip Route -kubernetes-version 1.35.0 -schema-location "$SCHEMAS" -schema-location "$CRDS" "$RUNNER_TEMP/charts"
       - name: The images, by digest, of the newest main commit that has both
         run: |
-          # HEAD^1 is the base branch on a pull request's merge commit, and the commit before this one on a push to main.
-          python helm/tests/ghcr-images.py $(git log --first-parent --format=%h --abbrev=10 -n 40 HEAD^1) | tee -a "$GITHUB_ENV"
+          start=HEAD
+          if [[ "$GITHUB_EVENT_NAME" = pull_request ]]; then start=HEAD^1; fi
+          git log --first-parent --format=%h --abbrev=10 -n 40 "$start" >"$RUNNER_TEMP/image-commits"
+          mapfile -t commits <"$RUNNER_TEMP/image-commits"
+          python helm/tests/ghcr-images.py "${commits[@]}" >>"$GITHUB_ENV"
       - name: The charts on kind, two instances
         env:
           CMAPI_KIND_NAME: cmapi-charts
diff --git a/cmapi-sdk/README.md b/cmapi-sdk/README.md
--- a/cmapi-sdk/README.md
+++ b/cmapi-sdk/README.md
@@ -23,6 +23,8 @@
 
 ## Generate and install
 
+Use a new or empty `--out` directory for each generation.
+
 ```sh
 python3.12 -m venv .venv-sdk
 cmapi/locked-pip.sh .venv-sdk/bin/python
diff --git a/cmapi-sdk/cli.py b/cmapi-sdk/cli.py
--- a/cmapi-sdk/cli.py
+++ b/cmapi-sdk/cli.py
@@ -21,7 +21,10 @@
 import typing
 import uuid
 from importlib import resources
+from urllib.parse import urlsplit
 
+import httpx2
+
 from .client import AuthenticatedClient, Client
 
 EXIT_PROBLEM = 1
@@ -97,6 +100,9 @@
 def _client(args: argparse.Namespace) -> Client | AuthenticatedClient:
     if not args.url:
         raise SystemExit("cmapi: --url or CMAPI_URL is required")
+    address = urlsplit(args.url)
+    if args.token and address.scheme != "https":
+        raise SystemExit("cmapi: a bearer token requires HTTPS")
     verify: bool | ssl.SSLContext = True
     if args.ca_file:
         verify = ssl.create_default_context()
@@ -109,8 +115,6 @@
 
 
 def _timeout(seconds: float) -> typing.Any:
-    import httpx2
-
     return httpx2.Timeout(seconds)
 
 
@@ -127,26 +131,39 @@
             kwargs[param["python"]] = value
     if entry["body"] is not None and args.body is not None:
         kwargs["body"] = _body_model(function).from_dict(_read_body(args.body))
-    with _client(args) as client:
-        response = function(client=client, **kwargs)
+    try:
+        with _client(args) as client:
+            response = function(client=client, **kwargs)
+    except httpx2.HTTPError as exc:
+        print(f"cmapi: request failed ({type(exc).__name__})", file=sys.stderr)
+        return EXIT_PROBLEM
+
+    def redact(value: str) -> str:
+        return value.replace(args.token, "[redacted]") if args.token else value
+
     if args.include:
         print(f"HTTP {int(response.status_code)}", file=sys.stderr)
         for name, value in response.headers.items():
-            print(f"{name}: {value}", file=sys.stderr)
+            if name.lower() in {"authorization", "proxy-authorization", "set-cookie", "cookie"}:
+                value = "[redacted]"
+            print(redact(f"{name}: {value}"), file=sys.stderr)
     text = response.content.decode("utf-8", errors="replace")
     try:
         text = json.dumps(json.loads(text), indent=2, ensure_ascii=False)
     except ValueError:
         pass
-    ok = 200 <= int(response.status_code) < 400
+    ok = 200 <= int(response.status_code) < 300
     if text:
-        print(text, file=sys.stdout if ok else sys.stderr)
+        print(redact(text), file=sys.stdout if ok else sys.stderr)
     return 0 if ok else EXIT_PROBLEM
 
 
 def main(argv: list[str] | None = None) -> int:
     table = _load("commands.json")
-    args = parser(table).parse_args(argv)
+    top = parser(table)
+    args, unknown = top.parse_known_args(argv)
+    if unknown:
+        top.error("unexpected arguments (put global options before the command)")
     if args.command == "commands":
         width = max(len(e["command"]) for e in table)
         for entry in table:
diff --git a/cmapi-sdk/generate.py b/cmapi-sdk/generate.py
--- a/cmapi-sdk/generate.py
+++ b/cmapi-sdk/generate.py
@@ -186,10 +186,17 @@
     version = spec["info"]["version"]
     if version != cmapi_version():
         fail(f"the contract is version {version}, cmapi is {cmapi_version()}: write the contract again (cmapi/contract/README.md)")
-    if out.exists():
-        shutil.rmtree(out)
     out.mkdir(parents=True)
     run_generator(contract, version, out / PACKAGE)
+    # attrs includes constructor fields and cached headers in the generated repr.
+    client_module = out / PACKAGE / "client.py"
+    source = client_module.read_text()
+    for name in ("Client", "AuthenticatedClient"):
+        declaration = f"@define\nclass {name}:"
+        if source.count(declaration) != 1:
+            fail(f"unexpected generated declaration for {name}")
+        source = source.replace(declaration, f"@define(repr=False)\nclass {name}:")
+    client_module.write_text(source)
     shutil.copyfile(contract, out / PACKAGE / "openapi.json")
     shutil.copyfile(HERE / "cli.py", out / PACKAGE / "cli.py")
     table = commands(spec, out)
@@ -209,7 +216,14 @@
     parser.add_argument("--wheel", type=pathlib.Path, help="also build the wheel into this folder")
     args = parser.parse_args()
     out = args.out.resolve()
-    version = generate(args.contract.resolve(), out)
+    # Build beside the destination. A failed generator leaves no partial package.
+    out.parent.mkdir(parents=True, exist_ok=True)
+    if out.exists() and (not out.is_dir() or any(out.iterdir())):
+        fail("output directory must be empty: choose a fresh --out directory")
+    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
+        staged = pathlib.Path(tmp) / "sdk"
+        version = generate(args.contract.resolve(), staged)
+        staged.rename(out)
     print(f"generated cmapi-sdk {version} in {args.out}")
     if args.wheel:
         # From a copy: setuptools writes build/ and an .egg-info beside the sources, and the generated tree stays as generated.
diff --git a/cmapi/tests/service/test_sdk_cli_28.py b/cmapi/tests/service/test_sdk_cli_28.py
--- a/cmapi/tests/service/test_sdk_cli_28.py
+++ b/cmapi/tests/service/test_sdk_cli_28.py
@@ -15,6 +15,7 @@
 import pathlib
 import re
 import socket
+import ssl
 import subprocess
 import threading
 import time
@@ -115,13 +116,24 @@
 
 
 @pytest.fixture
-def served(world):
+def local_tls(tmp_path, monkeypatch):
+    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
+    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
+                    "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
+                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
+    monkeypatch.setenv("SSL_CERT_FILE", str(cert))
+    return cert, key
+
+
+@pytest.fixture
+def served(world, local_tls):
     """The app of `world` on a real socket, so the CLI in its own interpreter reaches it. TestClient already ran the lifespan."""
     client, *_ , keys = world
     with socket.socket() as s:
         s.bind(("127.0.0.1", 0))
         port = s.getsockname()[1]
-    server = uvicorn.Server(uvicorn.Config(client.app, host="127.0.0.1", port=port, lifespan="off", log_level="warning"))
+    server = uvicorn.Server(uvicorn.Config(client.app, host="127.0.0.1", port=port, lifespan="off", log_level="warning",
+                                               ssl_certfile=str(local_tls[0]), ssl_keyfile=str(local_tls[1])))
     thread = threading.Thread(target=server.run, daemon=True)
     thread.start()
     deadline = time.monotonic() + 10
@@ -129,7 +141,7 @@
         assert time.monotonic() < deadline, "uvicorn did not start"
         time.sleep(0.05)
     try:
-        yield f"http://127.0.0.1:{port}", keys
+        yield f"https://127.0.0.1:{port}", keys
     finally:
         server.should_exit = True
         thread.join(10)
@@ -164,3 +176,71 @@
     stdin = cli(sdk, "namespaces-create-namespace", "--cluster-id", "CRC", "--dry-run", "true", "--body", "-",
                 "--idempotency-key", "cli-test-key", url=url, token=token, stdin=json.dumps(NS))
     assert stdin.returncode == 0 and "Idempotency-Key: " not in stdin.stderr, stdin.stderr
+
+
+def test_generator_preserves_existing_output(sdk, tmp_path):
+    python, _ = sdk
+    sentinel = tmp_path / "user-input"
+    sentinel.write_text("keep")
+    done = generate(python, tmp_path)
+    assert done.returncode != 0 and "empty" in done.stderr
+    assert sentinel.read_text() == "keep"
+
+
+def test_cli_protects_credentials_and_transmits_retry_keys(sdk, local_tls):
+    from http.server import BaseHTTPRequestHandler, HTTPServer
+    from uuid import UUID, uuid4
+
+    token = uuid4().hex
+    observed = []
+
+    class Handler(BaseHTTPRequestHandler):
+        def log_message(self, *args):
+            pass
+
+        def do_POST(self):
+            observed.append(self.headers.get("Idempotency-Key"))
+            self.send_response(307)
+            self.send_header("X-Diagnostic", self.headers["Authorization"])
+            self.send_header("Set-Cookie", "session=" + token)
+            self.end_headers()
+            self.wfile.write(token.encode())
+
+    with HTTPServer(("127.0.0.1", 0), Handler) as server:
+        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
+        tls.load_cert_chain(*local_tls)
+        server.socket = tls.wrap_socket(server.socket, server_side=True)
+        thread = threading.Thread(target=server.serve_forever, daemon=True)
+        thread.start()
+        try:
+            options = ("--include", "operations-start", "--body", "-")
+            url = f"https://127.0.0.1:{server.server_port}"
+            for retry in (False, True):
+                flags = ("--idempotency-key", observed[0]) if retry else ()
+                done = cli(sdk, *options, *flags, url=url, token=token, stdin='{"template":"reconcile"}')
+                assert done.returncode == 1
+                assert token not in done.stdout + done.stderr
+                assert "[redacted]" in done.stderr
+            assert UUID(observed[0]).version == 4 and observed[1] == observed[0]
+        finally:
+            server.shutdown()
+            thread.join()
+
+    misplaced = cli(sdk, "core-me", "--token", token)
+    assert misplaced.returncode == 2 and token not in misplaced.stderr
+    denied = cli(sdk, "core-me", url="http://example.invalid", token=token)
+    assert denied.returncode != 0 and "requires HTTPS" in denied.stderr
+
+
+def test_generated_client_repr_excludes_credentials_even_after_open(sdk):
+    python, out = sdk
+    program = """
+from uuid import uuid4
+from cmapi_sdk import AuthenticatedClient
+token = uuid4().hex
+client = AuthenticatedClient(base_url="https://example.invalid", token=token)
+assert token not in repr(client)
+with client:
+    assert token not in repr(client)
+"""
+    subprocess.run([python, "-c", program], cwd=out, check=True)
diff --git a/deploy/tests/restore-test.sh b/deploy/tests/restore-test.sh
--- a/deploy/tests/restore-test.sh
+++ b/deploy/tests/restore-test.sh
@@ -25,18 +25,22 @@
 
 say "cert-manager v1.21.3, then the Barman Cloud Plugin v0.16.0 in the operator's namespace (its installation.mdx)"
 fetch "$CERT_MANAGER_URL" "$CERT_MANAGER_SHA" "$T/cert-manager.yaml"
+python3 "$ROOT/helm/tests/pin-prerequisites.py" "$T/cert-manager.yaml"
 k apply --server-side -f "$T/cert-manager.yaml" >/dev/null
 for d in cert-manager cert-manager-cainjector cert-manager-webhook; do k -n cert-manager rollout status "deploy/$d" --timeout=300s >/dev/null; done
 fetch "$BARMAN_URL" "$BARMAN_SHA" "$T/barman.yaml"
+python3 "$ROOT/helm/tests/pin-prerequisites.py" "$T/barman.yaml"
 # The plugin's Certificate needs the webhook to answer, which it may not the moment its Deployment is ready: try a few times.
 for i in 1 2 3 4 5 6; do k apply --server-side -f "$T/barman.yaml" >/dev/null 2>"$T/barman.err" && break; [ "$i" = 6 ] && { cat "$T/barman.err" >&2; exit 1; }; sleep 10; done
 k -n cnpg-system rollout status deploy/barman-cloud --timeout=300s >/dev/null
 say "plugin ready: $(k -n cnpg-system get deploy barman-cloud -o jsonpath='{.spec.template.spec.containers[0].image}')"
 
 # The keys are made here and go only into the two Secrets; nothing prints them.
-ACCESS=$(openssl rand -hex 12); SECRET=$(openssl rand -hex 24)
+umask 077
+openssl rand -hex 12 | tr -d '\n' >"$T/access"
+openssl rand -hex 24 | tr -d '\n' >"$T/secret"
 k create namespace "$STORE_NS" >/dev/null
-k -n "$STORE_NS" create secret generic rustfs --from-literal=RUSTFS_ACCESS_KEY="$ACCESS" --from-literal=RUSTFS_SECRET_KEY="$SECRET" >/dev/null
+k -n "$STORE_NS" create secret generic rustfs --from-file=RUSTFS_ACCESS_KEY="$T/access" --from-file=RUSTFS_SECRET_KEY="$T/secret" >/dev/null
 k apply -f - >/dev/null <<YAML
 apiVersion: apps/v1
 kind: Deployment
@@ -70,7 +74,8 @@
 
 # The backup's credentials, in the instance's namespace, where the plugin reads them (helm/values/<instance>.yaml names the Secret).
 k create namespace cmapi >/dev/null
-k -n cmapi create secret generic cmapi-backup-s3 --from-literal=ACCESS_KEY_ID="$ACCESS" --from-literal=ACCESS_SECRET_KEY="$SECRET" >/dev/null
+k -n cmapi create secret generic cmapi-backup-s3 --from-file=ACCESS_KEY_ID="$T/access" --from-file=ACCESS_SECRET_KEY="$T/secret" >/dev/null
+rm -f "$T/access" "$T/secret"
 cat >"$T/backup.yaml" <<YAML
 database:
   backup:
@@ -89,7 +94,7 @@
 archiving() { k -n cmapi get cluster cmapi-db -o jsonpath='{.status.conditions[?(@.type=="ContinuousArchiving")].status}'; }
 for _ in $(seq 1 60); do [ "$(archiving)" = True ] && break; sleep 5; done
 [ "$(archiving)" = True ] || { k -n cmapi get cluster cmapi-db -o jsonpath='{.status.conditions}' >&2; echo "ERROR: cmapi-db does not archive its WAL" >&2; exit 1; }
-HEAD=$(psql_db cmapi 'select version_num from alembic_version')
+HEAD=$(verify_migration_head cmapi)
 say "cmapi-db archives its WAL (ContinuousArchiving True); migration head $HEAD"
 
 say "a row, a base backup, a row only the WAL holds"
@@ -105,31 +110,40 @@
 YAML
 for _ in $(seq 1 120); do phase=$(k -n cmapi get backup cmapi-db-restore-test -o jsonpath='{.status.phase}' 2>/dev/null || true); case "$phase" in completed|failed) break;; esac; sleep 5; done
 [ "$phase" = completed ] || { k -n cmapi get backup cmapi-db-restore-test -o yaml | tail -30 >&2; echo "ERROR: the base backup is '$phase'" >&2; exit 1; }
-say "base backup completed: $(k -n cmapi get backup cmapi-db-restore-test -o jsonpath='{.status.backupId} from {.status.beginWal} to {.status.endWal}')"
+backup_id=$(k -n cmapi get backup cmapi-db-restore-test -o jsonpath='{.status.backupId}')
+[[ "$backup_id" =~ ^[0-9]{8}T[0-9]{6}$ ]] || { echo "ERROR: missing Barman backup ID" >&2; exit 1; }
+say "base backup completed: $backup_id"
 psql_db cmapi "insert into restore_probe (label) values ('after the base backup, in the WAL alone')" >/dev/null
-SEGMENT=$(psql_db cmapi 'select pg_walfile_name(pg_switch_wal())')
+# Mark a WAL position strictly after the second transaction committed.
+SEGMENT=$(psql_db cmapi "select pg_walfile_name(pg_create_restore_point('cmapi_after_probe'))")
+[[ "$SEGMENT" =~ ^[0-9A-F]{24}$ ]] || { echo "ERROR: invalid WAL segment" >&2; exit 1; }
+psql_db cmapi 'select pg_switch_wal()' >/dev/null
 for _ in $(seq 1 60); do
-  archived=$(psql_db cmapi 'select coalesce(last_archived_wal, $$$$) from pg_stat_archiver')
-  [[ "$archived" > "$SEGMENT" || "$archived" == "$SEGMENT" ]] && break; sleep 5
+  archived=$(psql_db cmapi "select last_archived_wal = '$SEGMENT' or exists
+    (select 1 from pg_ls_archive_statusdir() where name = '$SEGMENT.done') from pg_stat_archiver")
+  [ "$archived" = t ] && break
+  sleep 5
 done
-[[ "$archived" > "$SEGMENT" || "$archived" == "$SEGMENT" ]] || { echo "ERROR: WAL segment $SEGMENT is not archived (last: $archived)" >&2; exit 1; }
-say "WAL segment $SEGMENT, which holds the second row, is archived (pg_stat_archiver: $archived)"
+[ "$archived" = t ] || { echo "ERROR: no archival confirmation for $SEGMENT" >&2; exit 1; }
+say "WAL segment $SEGMENT containing the restore point was archived"
 
 say "destroy: the database, its volumes and its app Secret"
 h uninstall cmapi-database --namespace cmapi >/dev/null
 k -n cmapi delete cluster cmapi-db --wait=true --timeout=300s >/dev/null
 k -n cmapi wait --for=delete pvc -l cnpg.io/cluster=cmapi-db --timeout=300s >/dev/null 2>&1 || true
-left="$(k -n cmapi get pvc -l cnpg.io/cluster=cmapi-db -o name) $(k -n cmapi get secret cmapi-db-app --ignore-not-found -o name)"
-[ -z "${left// /}" ] || { echo "ERROR: the database left $left" >&2; exit 1; }
+pvcs=$(k -n cmapi get pvc -l cnpg.io/cluster=cmapi-db -o name)
+app_secret=$(k -n cmapi get secret cmapi-db-app --ignore-not-found -o name)
+[ -z "$pvcs$app_secret" ] || { echo "ERROR: the database left $pvcs $app_secret" >&2; exit 1; }
 k -n cmapi get objectstore cmapi-db-backup -o name >/dev/null || { echo "ERROR: the ObjectStore went with the release; it is the way back" >&2; exit 1; }
 gone=$(http_get cmapi cmapi-api 8080 /readyz | tail -1)
-[ "$gone" != 200 ] || { echo "ERROR: /readyz is still 200 with no database" >&2; exit 1; }
+[ "$gone" = 503 ] || { echo "ERROR: expected /readyz 503 with no database, received $gone" >&2; exit 1; }
 say "Cluster, volumes and cmapi-db-app gone, ObjectStore kept; /readyz is now $gone"
 
 say "restore: the database chart with recovery on, archiving under a new server name (docs/22-backup-and-restore.md)"
 t_restore=$(date +%s)
 h install cmapi-database "$ROOT/helm/cmapi-database" --namespace cmapi -f "$ROOT/helm/values/kind.yaml" -f "$T/backup.yaml" \
   --set database.recovery.enabled=true --set database.recovery.objectStore=cmapi-db-backup --set database.recovery.sourceServerName=cmapi-db \
+  --set-string "database.recovery.recoveryTarget.backupID=$backup_id" --set-string database.recovery.recoveryTarget.targetName=cmapi_after_probe \
   --set database.backup.serverName=cmapi-db-r1 --set database.backup.immediate=true >/dev/null
 db_ready cmapi 900
 rows=$(psql_db cmapi "select string_agg(label, ' | ' order by at) from restore_probe")
@@ -138,7 +152,25 @@
 say "restored in $(( $(date +%s) - t_restore ))s: rows [$rows], migration head $HEAD"
 for _ in $(seq 1 60); do [ "$(archiving)" = True ] && break; sleep 5; done
 [ "$(archiving)" = True ] || { echo "ERROR: the restored cmapi-db does not archive" >&2; exit 1; }
-say "the restored cmapi-db archives again, as server cmapi-db-r1"
+server_name=$(k -n cmapi get cluster cmapi-db -o jsonpath='{.spec.plugins[?(@.name=="barman-cloud.cloudnative-pg.io")].parameters.serverName}')
+[ "$server_name" = cmapi-db-r1 ] || { echo "ERROR: restored cluster has the wrong archive server" >&2; exit 1; }
+schedule_uid=$(k -n cmapi get scheduledbackup cmapi-db-daily -o jsonpath='{.metadata.uid}')
+[ -n "$schedule_uid" ] || exit 1
+new_backup=false
+for _ in $(seq 1 120); do
+  backups=$(k -n cmapi get backups -o json)
+  if python3 -c 'import json, sys
+sys.exit(not any(b.get("status", {}).get("phase") == "completed"
+                 and any(o["uid"] == sys.argv[1] for o in b["metadata"].get("ownerReferences", []))
+                 for b in json.load(sys.stdin)["items"]))' "$schedule_uid" <<<"$backups"; then
+    new_backup=true
+    break
+  fi
+  sleep 5
+done
+# The last poll must have found a completed backup belonging to the new schedule.
+[ "$new_backup" = true ] || { echo "ERROR: restored cluster has no completed scheduled backup" >&2; exit 1; }
+say "the restored cmapi-db archives again as $server_name and has a completed scheduled backup"
 
 say "the api and the worker onto the new app Secret"
 k -n cmapi rollout restart deploy/cmapi-api deploy/cmapi-worker >/dev/null
diff --git a/docs/22-backup-and-restore.md b/docs/22-backup-and-restore.md
--- a/docs/22-backup-and-restore.md
+++ b/docs/22-backup-and-restore.md
@@ -36,10 +36,16 @@
    OpenShift from OperatorHub instead.
 2. The plugin, in the operator's namespace: "The plugin must be installed in the same namespace as the CloudNativePG operator"
    and "The version must be 1.30 or newer" ([installation.mdx at v0.16.0](https://github.com/cloudnative-pg/plugin-barman-cloud/blob/v0.16.0/web/docs/installation.mdx)).
-   `kubectl apply --server-side -f https://github.com/cloudnative-pg/plugin-barman-cloud/releases/download/v0.16.0/manifest.yaml`
-   (SHA-256 `aee614683892dd4b44ff9f7afaca55254f1c28de17abbaa0552bf2e1228f7155`), then
-   `kubectl -n cnpg-system rollout status deploy/barman-cloud`.
+   From the repository, download and verify the local file before applying it. The image resolution step uses Python 3, PyYAML and skopeo, as in the restore drill.
 
+   ```sh
+   curl -fsSLo barman.yaml https://github.com/cloudnative-pg/plugin-barman-cloud/releases/download/v0.16.0/manifest.yaml &&
+     echo "aee614683892dd4b44ff9f7afaca55254f1c28de17abbaa0552bf2e1228f7155  barman.yaml" | sha256sum -c - &&
+     python3 helm/tests/pin-prerequisites.py barman.yaml &&
+     kubectl apply --server-side -f barman.yaml &&
+     kubectl -n cnpg-system rollout status deploy/barman-cloud
+   ```
+
 For each instance:
 
 3. Secret `cmapi-backup-s3` in the instance's namespace, keys `ACCESS_KEY_ID` and `ACCESS_SECRET_KEY`, for a credential that can
@@ -55,31 +61,33 @@
 When the database is lost or wrong: its volumes are gone, the Cluster cannot start, or a bad change has to be undone to a point
 in time. Time it from the first step; the measured run is below.
 
-1. **Stop writes.** `kubectl -n <ns> scale deploy/cmapi-api deploy/cmapi-worker --replicas=0`. The front door stays; the API's paths
+1. **Stop writes.** Record the current API and worker replica counts. `kubectl -n <ns> scale deploy/cmapi-api deploy/cmapi-worker --replicas=0`. The front door stays; the API's paths
    fail through it until step 6. Note the time, for a point-in-time target.
 2. **Note the source.** The ObjectStore the backups are in (`cmapi-db-backup`) and the server name they were archived under: the
    Cluster's name, `cmapi-db`, unless `database.backup.serverName` said otherwise.
    `kubectl -n <ns> get backups -o custom-columns=NAME:.metadata.name,PHASE:.status.phase,ID:.status.backupId,STOPPED:.status.stoppedAt`
-   must list one `completed`.
-3. **Remove the old Cluster**, if it still exists. `helm uninstall cmapi-database` does not do it: the chart keeps the Cluster and
+   lists Kubernetes backup records. Verify the source server and a suitable base backup in the bucket itself. A completed record may outlive the backup, and records can disappear with their namespace. Before deleting a surviving database, verify the selected backup and WAL by restoring in an isolated namespace with read-only source credentials, and preserve the old volumes or a snapshot until cutover succeeds.
+   Save the effective release overrides, including the endpoint, CA, storage and credential references, to a private file (`umask 077` then `helm get values cmapi-database -n <ns> -o yaml > instance-db.yaml`). If the release is lost, recover the values and Secrets from site configuration and the secret store.
+3. **Remove the old Cluster**, if it still exists. Suspend automation that could recreate it with initdb. If the release exists, run `helm uninstall cmapi-database -n <ns>`: the chart keeps the Cluster and
    the ObjectStore on an uninstall (`helm.sh/resource-policy: keep`). `kubectl -n <ns> delete cluster cmapi-db` removes the
    Cluster, its volumes and its app Secret. The ObjectStore stays: it is the way back.
 4. **Install the database chart with recovery on**, with the instance's values and a new archive server name:
    ```sh
-   helm upgrade --install cmapi-database helm/cmapi-database --namespace <ns> -f helm/values/<site>.yaml -f helm/values/<instance>.yaml \
+   helm install cmapi-database helm/cmapi-database --namespace <ns> -f instance-db.yaml \
+     --set database.backup.enabled=true --set database.backup.immediate=true \
      --set database.recovery.enabled=true --set database.recovery.objectStore=cmapi-db-backup \
      --set database.recovery.sourceServerName=cmapi-db --set database.backup.serverName=cmapi-db-r1
    ```
-   The new server name is required: "CloudNativePG includes a safety check to prevent a cluster from overwriting existing data in
+   Remove any previous `database.recovery.recoveryTarget` from `instance-db.yaml` before installing. Substitute the verified source name and an unused destination name. The new server name is required: "CloudNativePG includes a safety check to prevent a cluster from overwriting existing data in
    a shared storage bucket. If a conflict is detected, the cluster remains in the `Setting up primary` state" (recovery.md). The
    chart refuses to render a restore that would archive under the server name it restores from. Each later restore takes the next
    name (`cmapi-db-r2`, ...) and restores from the last one.
    For a point in time, add `--set database.recovery.recoveryTarget.targetTime=<RFC 3339 time>`, before the bad change; without
    it the restore replays every archived WAL segment.
+   When following a previous PITR or testing a named restore point, specify the intended base backup ID and target explicitly. The kind drill uses the ID of its manual backup and a restore point created after the second commit.
 5. **Wait for it**: `kubectl -n <ns> get cluster cmapi-db -w` until `Cluster in healthy state`, then the `ContinuousArchiving`
    condition `True` again (now under the new server name), and a new base backup `completed`.
-6. **Start the api and the worker** on the new app Secret: `kubectl -n <ns> scale deploy/cmapi-api deploy/cmapi-worker --replicas=<the profile's>`,
-   or `kubectl -n <ns> rollout restart` if they were not stopped. Their migrate containers run first and find the schema at
+6. **Start the api and the worker** on the new app Secret: `kubectl -n <ns> scale deploy/cmapi-api --replicas=<saved-api-count>` and `kubectl -n <ns> scale deploy/cmapi-worker --replicas=<saved-worker-count>`, or `kubectl -n <ns> rollout restart deploy/cmapi-api deploy/cmapi-worker` if they were running. Persist the recovery values before resuming deployment automation. Their migrate containers run first and find the schema at
    head. Check `/readyz` and `/api/v1/version` through the front door.
 7. **Rebuild what Git holds and the database lost.** Run the `reconcile` operation (docs/02, "reconcile"): it pauses
    auto-approval and rebuilds each request whose bot branch is in Git, in `pending_approval`, for people to approve again.
@@ -88,7 +96,7 @@
 8. **Resume auto-approval** once the rebuilt requests are reviewed: `cmapi admin-resume --body <file>` (the body names the reason).
 
 Measured on kind (`deploy/tests/restore-test.sh`, CloudNativePG 1.30.1, plugin v0.16.0, RustFS 1.0.4, 2026-12-02):
-- A row written after the last base backup came back from the WAL archive.
+- Both rows came back, including the row written after the manual base backup. The original drill allowed automatic base-backup selection.
 - The database was healthy 112 s after the install of step 4.
 - The instance answered again after step 6.
 
@@ -101,7 +109,7 @@
 |---|---|---|
 | WAL archiving stops (credential, bucket, network) | `ContinuousArchiving` is `False`; the plugin's sidecar container in the instance pod logs the error; WAL piles up on the volume | Fix the cause; archiving resumes by itself and sends the waiting segments. Until it does, the data loss of a restore grows with each segment |
 | A base backup fails | `kubectl get backups` shows `failed`, with `.status.error` | Fix the cause and take one at once: `kubectl apply` a `Backup` with `method: plugin` and `pluginConfiguration.name: barman-cloud.cloudnative-pg.io` (the test does exactly this) |
-| No backup is `completed` | Step 2 of the restore lists none | There is nothing to restore from: do not delete the old Cluster. Recover the volumes, or open a support case with the storage team |
+| No backup is `completed` | Step 2 of the restore lists none | Check the source server’s object-store catalog directly. Keep surviving volumes until a usable backup and WAL chain are verified. If neither exists, involve the storage team |
 | The restored Cluster stays in `Setting up primary` with `Expected empty archive` | The pod log | The archive server name is one that already holds data: install again with an unused `database.backup.serverName` |
 | The restored Cluster does not reach the WAL you expected | The rows of the last minutes are missing | The segment was not archived before the loss: the data loss is bounded by the archive's lag; take the requests again from their callers |
 | The api's migrate container fails after the restore | `kubectl logs deploy/cmapi-api -c migrate` | It reads `cmapi-db-app`, written by CloudNativePG once the restored Cluster is primary: wait for step 5 before step 6 |
diff --git a/helm/README.md b/helm/README.md
--- a/helm/README.md
+++ b/helm/README.md
@@ -59,4 +59,6 @@
 | `tests/kind-charts.sh` | On kind, two instances side by side (the kind site in `cmapi`, the staging profile in `cmapi-staging`), each with its own database and Secrets: ready, `/readyz` 200, the version through the front door; a `helm upgrade` of a value restarts the pods that read it; `helm uninstall` keeps the database | CI job `charts`; on this Mac with `KIND_EXPERIMENTAL_PROVIDER=podman CMAPI_KIND_WITHOUT_NETPOL=true` |
 | `../deploy/tests/restore-test.sh` | A database backed up, destroyed and restored, with the instance answering on it after | CI job `charts`; on this Mac as above |
 
+The kind scripts require Python 3 with PyYAML and `skopeo` to resolve the images in verified operator manifests before installation.
+
 The images of the kind runs come from GHCR by digest (`tests/ghcr-images.py`): no image is built for them.
diff --git a/helm/cmapi-api/templates/_helpers.tpl b/helm/cmapi-api/templates/_helpers.tpl
--- a/helm/cmapi-api/templates/_helpers.tpl
+++ b/helm/cmapi-api/templates/_helpers.tpl
@@ -9,7 +9,7 @@
 {{/* The cmapi image, by digest only: a deployment is by digest (deploy/render.sh), so a tag fails the render. */}}
 {{- define "cmapi.image" -}}
 {{- $image := required "images.cmapi is required: ghcr.io/ephico2real2/cmapi@sha256:<64 hex>" .Values.images.cmapi -}}
-{{- if not (regexMatch "^[^@\\s]+@sha256:[0-9a-f]{64}$" $image) -}}
+{{- if not (regexMatch "^(ghcr\\.io/ephico2real2|image-registry\\.openshift-image-registry\\.svc:5000/cmapi)/cmapi@sha256:[0-9a-f]{64}$" $image) -}}
 {{- fail (printf "images.cmapi %q is not <repository>@sha256:<64 hex>: a deployment is by digest only" $image) -}}
 {{- end -}}
 {{- $image -}}
diff --git a/helm/cmapi-database/templates/backup.yaml b/helm/cmapi-database/templates/backup.yaml
--- a/helm/cmapi-database/templates/backup.yaml
+++ b/helm/cmapi-database/templates/backup.yaml
@@ -1,6 +1,9 @@
 {{- $db := .Values.database }}
 {{- if $db.backup.enabled }}
 {{- $store := $db.backup.objectStore }}
+{{- if $store.serverName }}
+{{- fail "database.backup.objectStore.serverName must be empty: set database.backup.serverName on the plugin instead" }}
+{{- end }}
 {{- if not $store.destinationPath }}
 {{- fail "database.backup.objectStore.destinationPath is required: the ObjectStore's spec.configuration (destinationPath, endpointURL, s3Credentials ...)" }}
 {{- end }}
diff --git a/helm/cmapi-database/templates/cluster.yaml b/helm/cmapi-database/templates/cluster.yaml
--- a/helm/cmapi-database/templates/cluster.yaml
+++ b/helm/cmapi-database/templates/cluster.yaml
@@ -3,7 +3,7 @@
 {{- if $db.recovery.enabled }}
 {{- $_ := required "database.recovery.sourceServerName is required: the server name the backup was archived under" $db.recovery.sourceServerName }}
 {{- $_ := required "database.recovery.objectStore is required: the name of the ObjectStore that holds the backup" $db.recovery.objectStore }}
-{{- if and $db.backup.enabled (eq $archive $db.recovery.sourceServerName) (eq (printf "%s-backup" $db.name) $db.recovery.objectStore) }}
+{{- if and $db.backup.enabled (eq $archive $db.recovery.sourceServerName) }}
 {{- fail (printf "database.backup.serverName must differ from database.recovery.sourceServerName (%s): a restored Cluster archives under a new server name, or CloudNativePG stops it with \"Expected empty archive\"" $archive) }}
 {{- end }}
 {{- end }}
diff --git a/helm/cmapi-database/values.schema.json b/helm/cmapi-database/values.schema.json
--- a/helm/cmapi-database/values.schema.json
+++ b/helm/cmapi-database/values.schema.json
@@ -14,7 +14,7 @@
       "properties": {
         "name": {"$ref": "#/definitions/name"},
         "instances": {"type": "integer", "minimum": 1},
-        "imageName": {"type": "string", "pattern": "^[^@\\s]+@sha256:[0-9a-f]{64}$"},
+        "imageName": {"type": "string", "pattern": "^ghcr\\.io/cloudnative-pg/postgresql(:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?@sha256:[0-9a-f]{64}$"},
         "storage": {
           "type": "object",
           "additionalProperties": false,
diff --git a/helm/cmapi-portal/templates/_helpers.tpl b/helm/cmapi-portal/templates/_helpers.tpl
--- a/helm/cmapi-portal/templates/_helpers.tpl
+++ b/helm/cmapi-portal/templates/_helpers.tpl
@@ -9,7 +9,7 @@
 {{/* The cmapi-portal image, by digest only: a deployment is by digest (deploy/render.sh), so a tag fails the render. */}}
 {{- define "cmapi.portalImage" -}}
 {{- $image := required "images.portal is required: ghcr.io/ephico2real2/cmapi-portal@sha256:<64 hex>" .Values.images.portal -}}
-{{- if not (regexMatch "^[^@\\s]+@sha256:[0-9a-f]{64}$" $image) -}}
+{{- if not (regexMatch "^(ghcr\\.io/ephico2real2|image-registry\\.openshift-image-registry\\.svc:5000/cmapi)/cmapi-portal@sha256:[0-9a-f]{64}$" $image) -}}
 {{- fail (printf "images.portal %q is not <repository>@sha256:<64 hex>: a deployment is by digest only" $image) -}}
 {{- end -}}
 {{- $image -}}
diff --git a/helm/cmapi-worker/templates/_helpers.tpl b/helm/cmapi-worker/templates/_helpers.tpl
--- a/helm/cmapi-worker/templates/_helpers.tpl
+++ b/helm/cmapi-worker/templates/_helpers.tpl
@@ -9,7 +9,7 @@
 {{/* The cmapi image, by digest only: a deployment is by digest (deploy/render.sh), so a tag fails the render. */}}
 {{- define "cmapi.image" -}}
 {{- $image := required "images.cmapi is required: ghcr.io/ephico2real2/cmapi@sha256:<64 hex>" .Values.images.cmapi -}}
-{{- if not (regexMatch "^[^@\\s]+@sha256:[0-9a-f]{64}$" $image) -}}
+{{- if not (regexMatch "^(ghcr\\.io/ephico2real2|image-registry\\.openshift-image-registry\\.svc:5000/cmapi)/cmapi@sha256:[0-9a-f]{64}$" $image) -}}
 {{- fail (printf "images.cmapi %q is not <repository>@sha256:<64 hex>: a deployment is by digest only" $image) -}}
 {{- end -}}
 {{- $image -}}
diff --git a/helm/tests/compare-plain.py b/helm/tests/compare-plain.py
--- a/helm/tests/compare-plain.py
+++ b/helm/tests/compare-plain.py
@@ -47,14 +47,27 @@
 def run(*cmd: str) -> str:
     done = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
     if done.returncode != 0:
-        raise RuntimeError(f"{' '.join(cmd)}: {done.stderr.strip()}")
+        raise RuntimeError(done.stderr.strip())
     return done.stdout
 
 
+class ManifestLoader(yaml.SafeLoader):
+    """Reject repeated mapping keys before construction discards an earlier field."""
+
+    def construct_mapping(self, node, deep=False):
+        keys = set()
+        for key_node, _ in node.value:
+            key = self.construct_object(key_node)
+            if key in keys:
+                raise ValueError(f"duplicate YAML key {key!r} at {key_node.start_mark}")
+            keys.add(key)
+        return super().construct_mapping(node, deep)
+
+
 def template(chart: str, *args: str, namespace: str = "cmapi") -> list[dict]:
     out = run("helm", "template", chart, f"helm/{chart}", "--namespace", namespace,
               "--set", f"images.cmapi={IMAGE}", "--set", f"images.portal={PORTAL_IMAGE}", *args)
-    return [d for d in yaml.safe_load_all(out) if d]
+    return [d for d in yaml.load_all(out, Loader=ManifestLoader) if d]
 
 
 def charts(site_args: list[str]) -> list[dict]:
@@ -65,34 +78,54 @@
     with tempfile.TemporaryDirectory() as tmp:
         out = pathlib.Path(tmp) / "rendered"
         run("deploy/render.sh", site, IMAGE, "--portal-image", PORTAL_IMAGE, str(out))
-        files = sorted((out / "components").rglob("*.yaml")) + sorted((out / "environment").glob("*.yaml"))
-        return [d for f in files for d in yaml.safe_load_all(f.read_text()) if d and d["kind"] != "Namespace"]
+        env = out / "environment"
+        files = sorted((out / "components").rglob("*.yaml"))
+        files.extend(f for f in sorted(env.rglob("*.yaml"))
+                     if f.relative_to(env).parts[0] not in {"reader", "realm", "deliverer"})
+        return [d for f in files for d in yaml.load_all(f.read_text(), Loader=ManifestLoader) if d and d["kind"] != "Namespace"]
 
 
 def key(o: dict) -> str:
     return f"{o['kind']} {o['metadata'].get('namespace', '')}/{o['metadata']['name']}"
 
 
-def normalise(o: dict, side: str) -> dict:
+def normalise(o: dict, side: str, chart: str = "", version: str = "") -> dict:
     o = copy.deepcopy(o)
     meta = o["metadata"]
-    for label in HELM_LABELS:
-        (meta.get("labels") or {}).pop(label, None)
-    if meta.get("labels") == {}:
-        del meta["labels"]
-    (meta.get("annotations") or {}).pop("helm.sh/resource-policy", None)
+    if side == "chart":
+        labels = meta.get("labels", {})
+        for label, expected in zip(HELM_LABELS, (f"{chart}-{version}", "Helm", chart)):
+            check(labels.pop(label, None) == expected, f"{key(o)}: {label} must identify {chart}")
+        if not labels:
+            meta.pop("labels", None)
+        if chart == "cmapi-database" and o["kind"] in ("Cluster", "ObjectStore"):
+            check(meta.get("annotations", {}).pop("helm.sh/resource-policy", None) == "keep",
+                  f"{key(o)} must be retained")
     pod = (o.get("spec") or {}).get("template", {}).get("metadata", {})
     checksum = (pod.get("annotations") or {}).get("checksum/config")
-    if checksum is not None:
-        check(bool(SHA256.match(str(checksum))), f"{side}: {key(o)} carries a SHA-256 in checksum/config ({checksum})")
-        pod["annotations"]["checksum/config"] = "<sha256>"
+    if o["kind"] == "Deployment" and meta["name"] in ("cmapi-api", "cmapi-worker", "cmapi-portal"):
+        check(isinstance(checksum, str) and bool(SHA256.fullmatch(checksum)), f"{side}: {key(o)} carries a SHA-256 in checksum/config ({checksum})")
+        pod.setdefault("annotations", {})["checksum/config"] = "<sha256>"
     return o
 
 
+def index_objects(objects, side):
+    indexed = {}
+    for obj, chart, version in objects:
+        identity = key(obj)
+        check(identity not in indexed, f"{side} declares {identity} only once")
+        indexed[identity] = normalise(obj, side, chart, version)
+    return indexed
+
+
 def compare(site: str) -> None:
     print(f"site {site}: helm template with helm/values/{site}.yaml against deploy/render.sh {site}")
-    want = {key(o): normalise(o, "plain") for o in plain(site)}
-    got = {key(o): normalise(o, "chart") for o in charts(["-f", f"helm/values/{site}.yaml"])}
+    want = index_objects(((o, "", "") for o in plain(site)), "plain")
+    rendered = []
+    for chart in CHARTS:
+        version = yaml.safe_load((ROOT / "helm" / chart / "Chart.yaml").read_text())["version"].replace("+", "_")
+        rendered.extend((o, chart, version) for o in template(chart, "-f", f"helm/values/{site}.yaml"))
+    got = index_objects(rendered, "chart")
     check(not sorted(set(want) - set(got)), f"{site}: no plain object is missing from the charts {sorted(set(want) - set(got))}")
     check(not sorted(set(got) - set(want)), f"{site}: the charts add no object {sorted(set(got) - set(want))}")
     for k in sorted(set(want) & set(got)):
@@ -139,10 +172,26 @@
     check(refused("cmapi-portal", "-f", "helm/values/kind.yaml", "--set", "images.portal=ghcr.io/ephico2real2/cmapi-portal:dev",
                   says="a deployment is by digest only"), "cmapi-portal: a tag in place of a digest is refused")
     check(refused("cmapi-instance", says="config.files.instance.yaml is required"), "cmapi-instance: no configuration, no render")
+    for chart, field, repo in (("cmapi-api", "cmapi", "cmapi"), ("cmapi-worker", "cmapi", "cmapi"),
+                               ("cmapi-portal", "portal", "cmapi-portal")):
+        args = ["-f", "helm/values/kind.yaml", "--set-string"]
+        digest = "@sha256:" + "a" * 64
+        check(refused(chart, *args, f"images.{field}=example.invalid/{repo}{digest}", says="a deployment is by digest only"),
+              f"{chart}: an unapproved repository is refused even with a digest")
+        template(chart, *args, f"images.{field}=image-registry.openshift-image-registry.svc:5000/cmapi/{repo}{digest}")
     store = ["--set", "database.backup.enabled=true", "--set", "database.backup.objectStore.destinationPath=s3://b/"]
     check(refused("cmapi-database", *store, "--set", "database.recovery.enabled=true", "--set", "database.recovery.objectStore=cmapi-db-backup",
                   "--set", "database.recovery.sourceServerName=cmapi-db", says="must differ from database.recovery.sourceServerName"),
           "cmapi-database: a restored Cluster may not archive under the server name it restores from")
+    check(refused("cmapi-database", *store, "--set", "database.recovery.enabled=true",
+                  "--set", "database.recovery.objectStore=source-alias", "--set", "database.recovery.sourceServerName=cmapi-db",
+                  says="must differ from database.recovery.sourceServerName"), "two store names may refer to the same bucket")
+    check(refused("cmapi-database", *store, "--set", "database.backup.objectStore.serverName=legacy",
+                  says="objectStore.serverName must be empty"), "only the plugin parameter may set the archive name")
+    check(refused("cmapi-database", "--set", "database.imageName=postgres:17", says="imageName"),
+          "the database image must include a digest")
+    check(refused("cmapi-database", "--set-string", "database.imageName=example.invalid/postgresql@sha256:" + "a" * 64,
+                  says="imageName"), "the database uses the approved PostgreSQL repository")
     restored = template("cmapi-database", *store, "--set", "database.backup.serverName=cmapi-db-r1", "--set", "database.recovery.enabled=true",
                         "--set", "database.recovery.objectStore=cmapi-db-backup", "--set", "database.recovery.sourceServerName=cmapi-db")
     cluster = next(o for o in restored if o["kind"] == "Cluster")["spec"]
@@ -164,6 +213,8 @@
         check(all(n >= 2 for n in replicas.values()), f"{profile}: two or more replicas of each Deployment {replicas}")
         check(all(f"PodDisruptionBudget cmapi/{name}" in by for name in replicas), f"{profile}: a PodDisruptionBudget for each Deployment")
         check("ScheduledBackup cmapi/cmapi-db-daily" in by and "ObjectStore cmapi/cmapi-db-backup" in by, f"{profile}: backups are on")
+        check(by["ObjectStore cmapi/cmapi-db-backup"]["metadata"].get("annotations", {}).get("helm.sh/resource-policy") == "keep",
+              f"{profile}: uninstall retains the archive configuration")
         for chart in CHARTS:
             lint = subprocess.run(["helm", "lint", "--strict", f"helm/{chart}", *args, "--set", f"images.cmapi={IMAGE}",
                                    "--set", f"images.portal={PORTAL_IMAGE}"], cwd=ROOT, capture_output=True, text=True)
diff --git a/helm/tests/kind-charts.sh b/helm/tests/kind-charts.sh
--- a/helm/tests/kind-charts.sh
+++ b/helm/tests/kind-charts.sh
@@ -26,17 +26,21 @@
 for ns in cmapi cmapi-staging; do db_ready "$ns"; apps_ready "$ns"; api_answers "$ns" "$COMMIT"; done
 
 say "two instances, two databases"
-replicas=$(k -n cmapi-staging get deploy -o jsonpath='{range .items[*]}{.metadata.name}={.status.readyReplicas} {end}')
-case "$replicas" in *"cmapi-api=2"*"cmapi-portal=2"*"cmapi-worker=2"*) ;; *) echo "ERROR: the staging profile's replicas are not ready: $replicas" >&2; exit 1;; esac
+for component in api portal worker; do
+  replicas=$(k -n cmapi-staging get "deploy/cmapi-$component" -o jsonpath='{.status.readyReplicas}')
+  [ "$replicas" = 2 ] || { echo "ERROR: cmapi-$component has $replicas ready replicas" >&2; exit 1; }
+done
 [ "$(k -n cmapi-staging get cluster cmapi-db -o jsonpath='{.status.readyInstances}')" = 2 ] || { echo "ERROR: staging's database does not run two instances" >&2; exit 1; }
 for ns in cmapi cmapi-staging; do
-  uri_host=$(k -n "$ns" get secret cmapi-db-app -o jsonpath='{.data.uri}' | base64 -d | sed -E 's|^[a-z]+://[^@]*@([^:/]+).*|\1|')
+  uri_host=$(k -n "$ns" get secret cmapi-db-app -o jsonpath='{.data.uri}' | base64 -d |
+    python3 -c 'import sys; from urllib.parse import urlsplit; print(urlsplit(sys.stdin.read()).hostname or "")')
   # A bare cmapi-db-rw resolves in the pod's own namespace, which is the instance's too.
-  case "$uri_host" in cmapi-db-rw|cmapi-db-rw."$ns"|cmapi-db-rw."$ns".*) ;; *) echo "ERROR: $ns's api reaches $uri_host, not its own namespace's server" >&2; exit 1;; esac
-  say "$ns: the api's database is $uri_host, at migration head $(psql_db "$ns" 'select version_num from alembic_version')"
+  case "$uri_host" in cmapi-db-rw|cmapi-db-rw."$ns"|cmapi-db-rw."$ns".*) ;; *) echo "ERROR: $ns has an unexpected database host" >&2; exit 1;; esac
+  revision=$(verify_migration_head "$ns")
+  say "$ns: the database is $uri_host, at migration head $revision"
 done
 a=$(k -n cmapi get secret cmapi-keys -o jsonpath='{.data.cursorKey}'); b=$(k -n cmapi-staging get secret cmapi-keys -o jsonpath='{.data.cursorKey}')
-[ "$a" != "$b" ] || { echo "ERROR: the two instances share a cursor key" >&2; exit 1; }
+[[ -n "$a" && -n "$b" && "$a" != "$b" ]] || { echo "ERROR: the two instances share a cursor key" >&2; exit 1; }
 say "each instance has its own keys (cmapi-keys differ)"
 
 say "a changed value restarts what reads it, through helm upgrade alone"
@@ -60,5 +64,6 @@
 say "helm uninstall of the database chart leaves the database"
 h uninstall cmapi-database --namespace cmapi-staging >/dev/null
 k -n cmapi-staging get cluster cmapi-db -o name >/dev/null || { echo "ERROR: helm uninstall deleted the database" >&2; exit 1; }
+db_ready cmapi-staging
 say "cmapi-staging: release cmapi-database uninstalled; Cluster cmapi-db kept ($(k -n cmapi-staging get cluster cmapi-db -o jsonpath='{.status.phase}'))"
 if [ "${CMAPI_KIND_WITHOUT_NETPOL:-false}" = true ]; then say "done; NetworkPolicy NOT PROVED (deleted for podman kind's DNS failure)"; else say "done, with the NetworkPolicies installed"; fi
diff --git a/helm/tests/kind-lib.sh b/helm/tests/kind-lib.sh
--- a/helm/tests/kind-lib.sh
+++ b/helm/tests/kind-lib.sh
@@ -42,11 +42,12 @@
   clusters=$(kind get clusters)
   case $'\n'"$clusters"$'\n' in *$'\n'"$NAME"$'\n'*) echo "ERROR: kind cluster $NAME already exists; this run neither uses nor deletes a cluster it did not create" >&2; exit 1;; esac
   say "kind create cluster $NAME ($NODE_IMAGE)"
-  created=true
   kind create cluster --name "$NAME" --image "$NODE_IMAGE" --kubeconfig "$KC" --wait 120s >/dev/null
+  created=true
   [ "$(k config current-context)" = "kind-$NAME" ] || { echo "ERROR: the kubeconfig's context is not kind-$NAME" >&2; exit 1; }
   say "CloudNativePG operator 1.30.1"
   fetch "$CNPG_URL" "$CNPG_SHA" "$T/cnpg.yaml"
+  python3 "$ROOT/helm/tests/pin-prerequisites.py" "$T/cnpg.yaml"
   k apply --server-side -f "$T/cnpg.yaml" >/dev/null
   k -n cnpg-system rollout status deploy/cnpg-controller-manager --timeout=300s >/dev/null
 }
@@ -57,7 +58,7 @@
   local ns=$1 imports=$2 image=$3 portal=$4 chart n; shift 4
   local values=(); for f in "$@"; do values+=(-f "$f"); done
   for n in "$ns" "$imports"; do k get namespace "$n" >/dev/null 2>&1 || k create namespace "$n" >/dev/null; done
-  "$ROOT/deploy/secrets.sh" --namespace "$ns" --realm-namespace "$imports" --kubectl "kubectl --kubeconfig=$KC" --no-ldap-bind --no-issuer-check >/dev/null
+  KUBECONFIG="$KC" "$ROOT/deploy/secrets.sh" --namespace "$ns" --realm-namespace "$imports" --kubectl kubectl --no-ldap-bind --no-issuer-check >/dev/null
   for chart in $CHARTS; do
     h install "$chart" "$ROOT/helm/$chart" --namespace "$ns" "${values[@]}" --set "importsNamespace=$imports" \
       --set "images.cmapi=$image" --set "images.portal=$portal" >/dev/null
@@ -96,14 +97,25 @@
   k -n "$1" exec "$primary" -c postgres -- psql -d cmapi -v ON_ERROR_STOP=1 -Atc "$2"
 }
 
+# Compare against the revision shipped in the tested image, which CI takes from main.
+verify_migration_head() {
+  local expected actual
+  expected=$(k -n "$1" exec deploy/cmapi-api -c api -- python -c \
+    'from cmapi.core.db import script_directory; print(script_directory().get_current_head() or "")') || return 1
+  actual=$(psql_db "$1" 'select version_num from alembic_version') || return 1
+  [[ -n "$expected" && "$actual" = "$expected" ]] || { echo "ERROR: $1: expected revision $expected, found $actual" >&2; return 1; }
+  printf '%s\n' "$actual"
+}
+
 # http_get <namespace> <service> <port> <path> [<Host>]: the status and body of one GET through a port-forward.
 http_get() {
-  local port=$(( 20000 + RANDOM % 20000 )) out
+  local port=$(( 20000 + RANDOM % 20000 )) out rc=0
   kubectl --kubeconfig="$KC" -n "$1" port-forward "svc/$2" "$port:$3" >/dev/null 2>&1 & PF=$!
   for _ in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$PF" 2>/dev/null || break; curl -s -m 2 -o /dev/null "http://127.0.0.1:$port/" && break; sleep 1; done
   kill -0 "$PF" 2>/dev/null || { echo "ERROR: the port-forward to $1/$2 died" >&2; exit 1; }
-  out=$(curl -s -m 10 -w '\n%{http_code}' ${5:+-H "Host: $5"} "http://127.0.0.1:$port$4")
+  out=$(curl -s -m 10 -w '\n%{http_code}' ${5:+-H "Host: $5"} "http://127.0.0.1:$port$4") || rc=$?
   kill "$PF" 2>/dev/null || true; wait "$PF" 2>/dev/null || true; PF=
+  (( rc == 0 )) || return "$rc"
   printf '%s\n' "$out"
 }
 
@@ -114,10 +126,14 @@
 api_answers() {
   local ready='' answer='' version='' _
   for _ in $(seq 1 30); do
-    ready=$(http_get "$1" cmapi-api 8080 /readyz | tail -1)
-    answer=$(http_get "$1" cmapi-portal 8080 /api/v1/version)
-    version=$(printf '%s\n' "$answer" | head -1)
-    case "$ready $version" in "200 "*"\"commit\":\"$2\""*) say "$1: /readyz 200; through the front door: $version"; return 0;; esac
+    ready=$(http_get "$1" cmapi-api 8080 /readyz | tail -1) || ready=""
+    answer=$(http_get "$1" cmapi-portal 8080 /api/v1/version) || answer=""
+    version=${answer%$'\n'*}
+    if [[ "$ready" = 200 && "${answer##*$'\n'}" = 200 ]] &&
+       python3 -c 'import json, sys; sys.exit(json.load(sys.stdin).get("commit") != sys.argv[1])' "$2" <<<"$version"; then
+      say "$1: /readyz 200; through the front door: $version"
+      return 0
+    fi
     sleep 3
   done
   echo "ERROR: $1: /readyz $ready; /api/v1/version through the front door answered $(printf '%s\n' "$answer" | tail -1), not the commit $2: $(printf '%s' "$answer" | head -c 300)" >&2
diff --git a/helm/tests/pin-prerequisites.py b/helm/tests/pin-prerequisites.py
new file mode 100644
--- /dev/null
+++ b/helm/tests/pin-prerequisites.py
@@ -0,0 +1,53 @@
+"""Resolve images in verified prerequisite manifests before applying them to kind."""
+import base64
+import functools
+import hashlib
+import pathlib
+import re
+import subprocess
+import sys
+
+import yaml
+
+
+REFERENCE = re.compile(
+    r"(?:ghcr\.io/cloudnative-pg|quay\.io/jetstack)/[a-z0-9._/-]+:[A-Za-z0-9_.-]+"
+    r"(?:@sha256:[0-9a-f]{64})?"
+)
+
+
+@functools.cache
+def pinned(ref):
+    if "@sha256:" in ref:
+        return ref
+    manifest = subprocess.check_output(["skopeo", "inspect", "--retry-times", "3", "--raw", "docker://" + ref])
+    return ref + "@sha256:" + hashlib.sha256(manifest).hexdigest()
+
+
+def resolve(text):
+    # Preserve upstream CRDs byte for byte. Operators also pass image references
+    # to operand init containers and sidecars through environment and arguments.
+    documents = re.split(r"(?m)^(---[ \t]*\n)", text)
+    for i in range(0, len(documents), 2):
+        doc = yaml.safe_load(documents[i])
+        if doc and doc.get("kind") == "Secret" and "SIDECAR_IMAGE" in doc.get("data", {}):
+            data = doc["data"]
+            image = base64.b64decode(data["SIDECAR_IMAGE"]).decode().strip()
+            if not REFERENCE.fullmatch(image):
+                raise ValueError("unrecognized plugin sidecar image")
+            data["SIDECAR_IMAGE"] = base64.b64encode(pinned(image).encode()).decode()
+            documents[i] = yaml.safe_dump(doc, sort_keys=False)
+            continue
+        if not doc or doc.get("kind") not in {"Deployment", "DaemonSet", "StatefulSet", "Job"}:
+            continue
+        pod = doc["spec"]["template"]["spec"]
+        for container in pod.get("initContainers", []) + pod["containers"]:
+            if not REFERENCE.fullmatch(container["image"]):
+                raise ValueError(f"unrecognized prerequisite image in {doc['metadata']['name']}")
+        documents[i] = REFERENCE.sub(lambda m: pinned(m[0]), documents[i])
+    return "".join(documents)
+
+
+if __name__ == "__main__":
+    path = pathlib.Path(sys.argv[1])
+    path.write_text(resolve(path.read_text()))
diff --git a/helm/tests/test_review_guards.py b/helm/tests/test_review_guards.py
new file mode 100644
--- /dev/null
+++ b/helm/tests/test_review_guards.py
@@ -0,0 +1,131 @@
+"""Negative controls for the chart review. No cluster or generated SDK required."""
+import base64
+import copy
+import importlib.util
+import pathlib
+import subprocess
+import tempfile
+import unittest
+from unittest.mock import patch
+
+import yaml
+
+HERE = pathlib.Path(__file__).resolve().parent
+ROOT = HERE.parents[1]
+spec = importlib.util.spec_from_file_location("compare_plain", HERE / "compare-plain.py")
+parity = importlib.util.module_from_spec(spec)
+spec.loader.exec_module(parity)
+
+
+class ParityTests(unittest.TestCase):
+    def compare(self, mutate):
+        plain = {"apiVersion": "v1", "kind": "ConfigMap",
+                 "metadata": {"name": "sample", "namespace": "cmapi", "annotations": {"example": "v"}}}
+        obj = copy.deepcopy(plain)
+        chart = "cmapi-instance"
+        version = yaml.safe_load((ROOT / "helm" / chart / "Chart.yaml").read_text())["version"]
+        obj["metadata"]["labels"] = dict(zip(parity.HELM_LABELS, (f"{chart}-{version}", "Helm", chart)))
+        objects = mutate(obj)
+        parity.failures.clear()
+        with patch.object(parity, "plain", return_value=[plain]), patch.object(parity, "CHARTS", (chart,)), \
+             patch.object(parity, "template", return_value=objects):
+            parity.compare("kind")
+        return list(parity.failures)
+
+    def test_reference(self):
+        self.assertFalse(self.compare(lambda obj: [obj]))
+
+    def test_duplicate_identity(self):
+        self.assertTrue(self.compare(lambda obj: [obj, obj]))
+
+    def test_keep_on_unrelated_object(self):
+        def add_keep(obj):
+            obj["metadata"]["annotations"]["helm.sh/resource-policy"] = "keep"
+            return [obj]
+        self.assertTrue(self.compare(add_keep))
+
+    def test_missing_recommended_label(self):
+        def drop_label(obj):
+            del obj["metadata"]["labels"]["helm.sh/chart"]
+            return [obj]
+        self.assertTrue(self.compare(drop_label))
+
+    def test_duplicate_field_rejected_on_manifest_input(self):
+        with patch.object(parity, "run", return_value="kind: ConfigMap\nkind: ConfigMap\n"):
+            with self.assertRaises(ValueError):
+                parity.template("cmapi-instance")
+
+
+class DrillTests(unittest.TestCase):
+    def shell(self, body, *args):
+        return subprocess.run(["bash", "-c", '. "$1"\n' + body, "check", str(HERE / "kind-lib.sh"), *args],
+                              capture_output=True, text=True, timeout=15)
+
+    def test_failed_create_never_deletes_named_cluster(self):
+        with tempfile.TemporaryDirectory() as tmp:
+            marker = pathlib.Path(tmp) / "delete-called"
+            done = self.shell('marker=$2\nkind() { case "$1" in get) return 0;; create) return 1;; delete) touch "$marker";; esac; }\nkind_up',
+                              str(marker))
+            self.assertNotEqual(done.returncode, 0)
+            self.assertFalse(marker.exists())
+
+    def test_front_door_error_status_with_expected_body_fails(self):
+        done = self.shell("""sleep() { :; }
+http_get() {
+  if [[ "$2" = cmapi-api ]]; then echo 200; else printf '%s\\n' '{"commit":"abc"}' 503; fi
+}
+api_answers cmapi abc""")
+        self.assertNotEqual(done.returncode, 0)
+
+    def test_drill_requires_specific_backup_wal_and_fresh_schedule(self):
+        script = (ROOT / "deploy/tests/restore-test.sh").read_text()
+        self.assertIn('database.recovery.recoveryTarget.backupID=$backup_id', script)
+        self.assertIn("pg_create_restore_point('cmapi_after_probe')", script)
+        self.assertIn('database.recovery.recoveryTarget.targetName=cmapi_after_probe', script)
+        self.assertNotIn('"$archived" > "$SEGMENT"', script)
+        self.assertIn('o["uid"] == sys.argv[1]', script)
+        self.assertIn('[ "$gone" = 503 ]', script)
+        self.assertNotIn('left="$(k', script)
+        self.assertNotIn("--from-literal", script)
+
+    def test_migration_query_errors_and_wrong_revision_fail(self):
+        for query in ("return 1", "echo 0014", "echo 0015"):
+            done = self.shell('k() { echo 0015; }\npsql_db() { ' + query + '; }\nverify_migration_head cmapi')
+            self.assertEqual(done.returncode == 0, query == "echo 0015")
+
+    def test_operator_and_operand_use_same_resolved_digest(self):
+        spec = importlib.util.spec_from_file_location("pins", HERE / "pin-prerequisites.py")
+        pins = importlib.util.module_from_spec(spec)
+        spec.loader.exec_module(pins)
+        image = "ghcr.io/cloudnative-pg/cloudnative-pg:1.30.1"
+        doc = {"kind": "Deployment", "spec": {"template": {"spec": {"containers": [
+            {"image": image, "env": [{"name": "OPERATOR_IMAGE_NAME", "value": image}]}]}}}}
+        with patch.object(subprocess, "check_output", return_value=b"manifest") as inspect:
+            sidecar = {"kind": "Secret", "data": {"SIDECAR_IMAGE": base64.b64encode(image.encode()).decode()}}
+            result, secret = yaml.safe_load_all(pins.resolve(yaml.safe_dump_all([doc, sidecar])))
+        container = result["spec"]["template"]["spec"]["containers"][0]
+        self.assertRegex(container["image"], r"@sha256:[0-9a-f]{64}$")
+        self.assertEqual(container["image"], container["env"][0]["value"])
+        self.assertEqual(base64.b64decode(secret["data"]["SIDECAR_IMAGE"]).decode(), container["image"])
+        inspect.assert_called_once()
+        self.assertIn("pin-prerequisites.py", (HERE / "kind-lib.sh").read_text())
+
+    def test_runbook_preserves_instance_configuration(self):
+        book = (ROOT / "docs/22-backup-and-restore.md").read_text()
+        self.assertIn("helm get values cmapi-database", book)
+        self.assertIn("-f instance-db.yaml", book)
+        self.assertIn("--replicas=<saved-worker-count>", book)
+        self.assertLess(book.index("sha256sum -c -"), book.index("kubectl apply --server-side -f barman.yaml"))
+
+    def test_ci_checks_tool_bytes_and_propagates_failed_pipelines(self):
+        jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
+        for name in ("charts", "sdk"):
+            self.assertEqual(jobs[name].get("defaults", {}).get("run", {}).get("shell"), "bash")
+        charts = "\n".join(step.get("run", "") for step in jobs["charts"]["steps"])
+        self.assertRegex(charts, r'[a-f0-9]{64}  helm\.tar\.gz" \| sha256sum -c -')
+        self.assertIn('--require-hashes --no-deps --only-binary :all: -r "$RUNNER_TEMP/pyyaml.txt"', charts)
+        self.assertIn('start=HEAD\n', charts)
+
+
+if __name__ == "__main__":
+    unittest.main()
````
