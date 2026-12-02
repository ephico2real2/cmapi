# #28: the Helm charts, the SDK and CLI, and the restore test

The feature push of 2026-12-02, stream `helm`, on branch `feat/28-helm-sdk-restore`. Written by Opus 5.5. What the design left
open, the choice made, and the source each choice rests on. Every source below was fetched and read on 2026-12-02 at the URL
given; the CloudNativePG and plugin pages at their release tags.

## What was decided before, and is followed here

- One Helm chart per component under `helm/`, none for Keycloak or LDAP (the owner, 2026-11-06, the second comment on #28).
- Plain YAML first, charts later; CloudNativePG for the database, with `docs/12` for an existing PostgreSQL (the owner,
  2026-11-05; `docs/reviews/2026-11-05-deployment-design.md`).
- The SDK and CLI from openapi-python-client (docs/02, "Generated CLI and SDK": "openapi-python-client from /openapi.json,
  published with each release").
- Database recovery targets: "at most 15 minutes of data lost, service back within 1 hour" (docs/01, "Operational safety").

## D1. Which components get a chart

The plain YAML deploys three folders (`components/cmapi`, `components/database-cnpg`, `components/portal`) and an environment
folder per site. The brief names the API, the worker, the portal and cmapi-capacity "if deployed"; cmapi-capacity is not
deployed by the plain YAML (its work runs embedded in the worker, docs/08), so it has no chart.

**Decision: five charts.** `cmapi-database`, `cmapi-api`, `cmapi-worker`, `cmapi-portal`, and `cmapi-instance` for what the api
and the worker share. The api and the worker read the same three ConfigMaps (`cmapi-env`, `cmapi-config`, `cmapi-trust`), are
granted the same imports Role, and are selected by one NetworkPolicy (`cmapi-metrics`). Putting those in either chart would
make the other depend on its release; copying them into both would change the plain YAML's objects and names. A chart of its
own, installed first, keeps every object exactly as the plain YAML has it, and lets each running component be upgraded alone.
The front door's ConfigMap (`cmapi-portal-config`) and NetworkPolicy belong to it alone, so they are in `cmapi-portal`.

## D2. The charts follow the plain YAML, and a test holds them to it

`helm/tests/compare-plain.py` renders `deploy/render.sh <site>` and the five charts with `helm/values/<site>.yaml` and the same
image digests, and compares every object field by field, for kind and CRC. Three differences are the charts' by design, each
listed in the test and nothing else:

- Helm's recommended labels, `helm.sh/chart`, `app.kubernetes.io/managed-by`, `app.kubernetes.io/instance`, on each object's
  metadata and never in a selector. Helm's best practices: "`app.kubernetes.io/managed-by` | REC | This should always be set to
  `{{ .Release.Service }}`" and "`app.kubernetes.io/instance` | REC | This should be the `{{ .Release.Name }}`"
  ([Labels and Annotations](https://helm.sh/docs/chart_best_practices/labels/)). The selectors stay the plain YAML's, because a
  Deployment's selector cannot change: a site that moves from the plain YAML to the charts keeps its Deployments.
- `helm.sh/resource-policy: keep` on the database's `Cluster` and `ObjectStore`: "instructs Helm to skip deleting this resource
  when a helm operation (such as `helm uninstall`, `helm upgrade` or `helm rollback`) would result in its deletion"
  ([Chart Development Tips and Tricks](https://helm.sh/docs/howto/charts_tips_and_tricks/)). It is the Helm side of the
  plain YAML's `Prune=false,Delete=false` for Argo CD.
- `checksum/config`. Helm's own pattern for a process that reads its configuration once: "The `sha256sum` function can be used
  to ensure a deployment's annotation section is updated if another file changes" (the same page, "Automatically Roll
  Deployments"). The front door's hashes its own chart's ConfigMap. The api's and the worker's hash the `config` values, since
  their ConfigMaps are `cmapi-instance`'s: the three charts are given the same values file, and a chart given no configuration
  refuses to render rather than run with no restart on a change. The test proves each checksum moves with each part of the
  configuration and stays put for a value outside it.

The site values (`helm/values/kind.yaml`, `crc.yaml`) are generated from `deploy/manifests/environments/<site>/` by
`helm/tests/plain-values.py`, and CI fails when they differ, so a site's configuration is written once. A mutation of one
template field (a probe's period) fails the comparison for both sites (run on this branch).

## D3. Profiles for nonprod, staging and prod

The configuration of an instance (its allowed environments, audience, Git repository) is a site's, and stays in the site's file.
What differs by tier is size and safety, so each profile sets only that: replicas (2 or 3, docs/01's "2+ replicas"), a
PodDisruptionBudget of `maxUnavailable: 1` for each Deployment, the database's instances (1, 2, 3), its storage, connections and
memory, and backups to a bucket of the instance's own. Production gets more than the plain manifests' requests and limits
(the owner, 2026-11-26: "production gets more resources"); none of the numbers is measured under load, which is #92's.
`compare-plain.py` renders and `helm lint --strict`s each profile over the kind site; `kind-charts.sh` installs the staging
profile.

## D4. Backups: the Barman Cloud Plugin, to an S3 bucket

CloudNativePG offers two ways: object storage, and volume snapshots. Two of its statements decide it.

- The recovery target needs the WAL archive: "When you configure a WAL archive, CloudNativePG provides out-of-the-box an RPO ≤ 5
  minutes", and "WAL archiving must currently use an object store through a plugin (or the deprecated native one)"
  ([backup.md at v1.30.1](https://github.com/cloudnative-pg/cloudnative-pg/blob/v1.30.1/docs/src/backup.md)). Volume snapshots
  alone give a base backup, not docs/01's 15 minutes.
- The operator's own object-store support is going: "Starting with version 1.26, native backup and recovery capabilities are
  being progressively phased out of the core operator and moved to official CNPG-I plugins", and the in-tree object store is
  "deprecated from 1.26 in favor of the Barman Cloud Plugin" (the same page).

**Decision:** the Barman Cloud Plugin v0.16.0 (2026-11-09, 23 days old: the owner's two-week rule), whose installation page says
"The version must be 1.30 or newer" of CloudNativePG and "The plugin must be installed in the same namespace as the
CloudNativePG operator" ([installation.mdx at v0.16.0](https://github.com/cloudnative-pg/plugin-barman-cloud/blob/v0.16.0/web/docs/installation.mdx)).
It needs cert-manager (v1.21.3, 2026-10-23). A `ScheduledBackup` takes a daily base backup with `method: plugin`, in the
six-field cron that CloudNativePG reads ("a *six-field cron expression* that includes seconds", backup.md), with
`immediate: true` so the archive is restorable from the start, and a recovery-window retention on the `ObjectStore`
([retention.md at v0.16.0](https://github.com/cloudnative-pg/plugin-barman-cloud/blob/v0.16.0/web/docs/retention.md)).
Each instance writes its own bucket with its own credential.

## D5. Restore: the same chart, a new archive server name

The plugin's recovery is a new `Cluster` that bootstraps from the archive through an external cluster
([usage.md at v0.16.0](https://github.com/cloudnative-pg/plugin-barman-cloud/blob/v0.16.0/web/docs/usage.md), "Restoring a
Cluster"). The chart does it with `database.recovery.enabled`, keeping the name `cmapi-db`, so the Secrets the api and the
worker read (`cmapi-db-app`, `cmapi-db-ca`) keep their names. Two statements of recovery.md
([at v1.30.1](https://github.com/cloudnative-pg/cloudnative-pg/blob/v1.30.1/docs/src/recovery.md)) shape it:

- "If you must, ensure that each cluster uses a unique `serverName` to prevent accidental overwrites of backup or WAL archive
  data", and the safety check that stops a cluster archiving into a non-empty archive ("Expected empty archive"). The restored
  Cluster archives under a new server name (`database.backup.serverName`), and the chart refuses to render one that would reuse
  the server name it restores from (`compare-plain.py` proves the refusal). Bypassing the check with
  `cnpg.io/skipEmptyWalArchiveCheck` is "strongly discouraged" there, and the chart has no value for it.
- "The operator does not currently back up the underlying secrets". The restore bootstraps with `database: cmapi, owner: cmapi`,
  CloudNativePG writes a new `cmapi-db-app`, and the runbook restarts the api and the worker onto it.

The test's object store on kind is RustFS 1.0.4 (2026-10-25), the S3-compatible store the plugin's own usage page uses as its
example ("The rest of this page details each step, using RustFS as object store provider").

## D6. The SDK and CLI: generated, versioned with the contract, not committed

- **Generator.** openapi-python-client 0.30.0 (2026-11-07), as docs/02 names it. Its README: "Generate modern Python clients from
  OpenAPI 3.0 and 3.1 documents" ([README at v0.30.0](https://github.com/openapi-generators/openapi-python-client/blob/v0.30.0/README.md));
  cmapi's contract is OpenAPI 3.1.0. It runs on its own hashed lock (`cmapi-sdk/requirements.txt`, by `cmapi/lock.sh`), audited
  by `cmapi/audit.sh` as a fourth set. The alternative, openapi-generator's `python` generator, needs a JVM in CI and a second
  toolchain, for no capability cmapi uses; docs/02's choice stands.
- **Version.** The SDK's version is the contract's `info.version`, which is cmapi's (`cmapi/pyproject.toml`), set through the
  generator's `package_version_override` (README, "Configuration"); `generate.py` refuses a contract whose version is not cmapi's.
  The package carries its contract byte for byte.
- **The CLI.** openapi-python-client writes a library, not a command line. `cmapi-sdk/cli.py` builds one command per operation
  from a table that `generate.py` writes by reading the generated code: each command calls the generated `sync_detailed` of its
  operation, with the parameters as the generator names them in the function's signature, so the CLI and the SDK send the same
  request. An operation with no generated function, or a parameter its function does not take, stops the generation.
- **Not committed.** The generated tree is 34,000 lines; the same contract and lock give the same files
  (`test_sdk_cli_28.py` generates twice and compares), so CI's `sdk` job builds the wheel and keeps it, and a release attaches
  it (`cmapi/contract/README.md`). Committing it would make every API change of every stream regenerate it.
- **Not built.** `cmapi login`, the device grant with the keychain (#892).

## What is not in this stream

The load test (#92) and the final walk on CRC. The removal of `deploy/helm`, which the deployment design's ruling 3 ties to a
table of moved guards (#894). Nothing here ran on CRC.

## Measured

On this Mac, kind v0.33.0 on Podman, cluster `cmapi-fp-helm`, node `kindest/node:v1.35.8`, CloudNativePG 1.30.1, images from
GHCR by digest (`ghcr.io/ephico2real2/cmapi@sha256:01b6b009...` and `cmapi-portal@sha256:e024e89e...`, both of commit
`5c5b78318b`). The NetworkPolicies were deleted on Podman kind (`CMAPI_KIND_WITHOUT_NETPOL=true`), where they drop the selected
pods' DNS replies (the deployment design, D8): these runs prove nothing about them; CI's Docker runner keeps them.

`helm/tests/kind-charts.sh`: exit 0 in 1142 s. Two instances ready: `cmapi` with the kind site, and `cmapi-staging` with the
staging profile over it (2 api, 2 worker and 2 front door pods; 2 database instances). Each answered `/readyz` 200, and
`{"version":"0.2.0","commit":"5c5b78318b","component":"api"}` through the front door. Their databases are two
(`cmapi-db-rw.cmapi` and `cmapi-db-rw.cmapi-staging`, each at migration head 0015), and so are their `cmapi-keys`. A `helm upgrade`
of `CMAPI_LOG_LEVEL` and `config.json` replaced the api, the worker and the front door, and the new pods read the new values.
`helm uninstall cmapi-database` left Cluster `cmapi-db` in a healthy state.

`deploy/tests/restore-test.sh`: exit 0 in 1330 s.
- The first row was written before a base backup: `20261202T172214`, WAL `000000010000000000000006`.
- The second row was written after it. Its segment, `000000010000000000000008`, was archived (`pg_stat_archiver`) before the
  database was destroyed.
- Deleting the Cluster removed its volumes and `cmapi-db-app`; the ObjectStore was kept, and `/readyz` went to 503.
- The chart restored the database, healthy 112 s after the install, with both rows and migration head 0015. The restored Cluster
  archived again as `cmapi-db-r1`. After the api and the worker restarted, `/readyz` was 200 and the version was answered through
  the front door.
- The first run (`restore-1`) failed at a check, not at the restore. Two seconds after the API rolled out, the front door answered
  an HTML error page for `/api/v1/version`. The kind tests now try that check for up to 90 s (`helm/tests/kind-lib.sh`,
  `api_answers`). The cause I infer is that nginx re-resolves the headless Service only when its last answer expires. This is not
  measured.

## Review and the coordinator's ruling (2026-12-02)

Reviewer 1: Codex gpt-6.2-astra (`review/reviewer-1-codex.md`; its sandbox refused `sysctl`, so it ran nothing). Reviewer 2: Fable,
which checked each line of reviewer 1's code and wrote the final patch (`review/reviewer-2-final-fix.diff`). Two reviewers:
supply-chain, image and deployment code. The coordinator accepts reviewer 2's rulings:

| # | Finding | Ruling | Final severity |
|---|---|---|---|
| 1 | `generate.py` deleted any existing `--out` | Fixed: `--out` is replaced only when empty or an earlier generation, as `deploy/render.sh` does; build beside and rename | Medium |
| 2 | Charts accepted a digest from any repository | Fixed for the three app charts (render.sh's rule); a new database-image rule rejected as new policy | Medium |
| 3 | Restore could reuse its source server name through another ObjectStore | Fixed; `objectStore.serverName` refused (plugin v0.16.0 usage.md: it "must always be left empty") | Low |
| 4 | Runbook | Rewritten: verified plugin download, per-Deployment replica counts, `helm get values`, Argo CD paused, a point-of-no-return sentence | Medium |
| 5 | CLI token over http, echoed, in the client repr; 3xx exit 0 | Fixed: https required except loopback (RFC 6750 §5.3), token redacted, `repr=False`, non-2xx exits 1 (304 kept as success) | Medium, security |
| 6 | Parity test let drift pass | Fixed: duplicate objects, label values, `keep` placement, every environment folder | Medium |
| 7 | Drill did not pin WAL as the row's source | Narrowed: the restore names its base backup (`recoveryTarget.backupID`) | Low |
| 8 | Test credentials in process arguments | Fixed: `--from-file` from a 0700 temp dir; URI parsed without printing it | Low, security |
| 9 | `created=true` before `kind create` | Fixed | Low |
| 10 | Weak evidence checks in the kind scripts | Mostly rejected; five small checks kept | Low |
| 11 | `pin-prerequisites.py` | Rejected: it resolves tags at run time and pins nothing; filed for the Low batch | Low |
| 12 | Helm archive unverified, PyYAML unhashed in CI | Fixed: the release's sha256 checked; PyYAML from the hashed lock; guarded in `ci-guard.py` | Low, security |
| 13 | CI pipes mask failures | `defaults.run.shell: bash` (pipefail) accepted; the rest rejected | Low |

Reviewer 2 also found that reviewer 1's CLI fix broke the documented 304, that the restore's settings were never persisted, and
that the database-image and per-repository rules had no tests. All are fixed. New: `helm/tests/negative-controls.py` (14 cases;
12 fail on the PR's earlier head), run by CI's `charts` job. Left for the Low batch: https://github.com/ephico2real2/cmapi/issues/912.

Not run anywhere but CI: the kind and restore scripts after these changes; local helm is v4.3.1, CI pins v3.19.0.
