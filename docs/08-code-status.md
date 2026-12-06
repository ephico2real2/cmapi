# Code status: what is built, and what is not

Updated 2026-11-05 with PR #40 (branch `app-on-crc`). The short answer: **the production service exists
as code and tests, and nothing of it runs on a cluster yet.** What exists:

- the complete design;
- the core business logic, tested (section 1);
- the production service built on it: PostgreSQL store, the write pipeline, Git host adapters, the
  validator, the cluster registry, the worker, an image and Helm charts (section 2);
- the local application `examples/local` with its stand-ins (section 3).

Not built: eight of the portal's nine tabs on the API (sign-in and the Requests tab are built, #204), `cmapi login`
(#892), cmapi-capacity, and every plugin after the namespaces one. No cluster has run the service:
`CRC-BUILD-STATUS.md` records what has been measured and what has not.

The Module catalog in [02-technical-design-v2.md](02-technical-design-v2.md#module-catalog) is the
authoritative list of modules, phases and the three statuses (Reference code, Protocol, Specified).
This page summarises what the code tree holds today.

## 1. Core logic (`cmapi/src/cmapi/core`, reference modules; 120 tests in `cmapi/tests/core`)

`examples/src/cmapi` and `examples/tests` are symlinks to these, so the documented paths still work.

| Module | What it does |
| --- | --- |
| `core/tiers.py` | Tier catalog: resolve, custom bounds, normalise, match, compare, render, tier hash |
| `core/approvals.py` | Approval rules, auto-approval guards (the kill switch now reports `paused` as its fallback), the ledger |
| `core/expression.py` | The `when:` language of approval-rules.yaml |
| `core/lifecycle.py` | Request state machine, lock and reservation ownership |
| `core/metadata.py` | Label and annotation classes, validation, merge patch, change facts, render order |
| `core/identity/claims.py`, `checks.py`, `directory.py`, `keycloak_admin.py` | Identity from the token, onBehalfOf, automation accounts, the DirectoryProvider with its cache, the Keycloak admin client |
| `core/authz.py` | Keycloak roles to permissions (`authz-roles.yaml`) |
| `core/naming.py` | Namespace names: DNS-1123, reserved, never an unmanaged namespace |
| `core/render/manifests.py` | The plain-manifest renderer, plan hash, file diff |
| `core/listquery.py` | Paging, search, cursor (now bound to the caller's scope through `context`), facets, CSV |
| `core/ratelimit.py` | Token buckets per caller (read, write, place, suggest, export) and per team, from instance.yaml `http.rateLimits`; every route that takes a token answers 429 `rate-limited` with `Retry-After` (#689) |
| `core/config.py` | Instance config loading and cross-file checks (no hot reload) |
| `core/errors.py`, `core/ports.py` | RFC 9457 problems; the Protocols of every extension point |
| `plugins/expiration/rules.py` | Expiration limits, grace and notices |

## 2. The service (`cmapi/`, tested in `cmapi/tests/service` against PostgreSQL with in-memory fakes for the Git host and the cluster)

| Piece | Where | Status |
| --- | --- | --- |
| App factory, documented routers, `/docs`, `/redoc`, `/openapi.json` and `.yaml` with an ETag, `/docs/changelog`; an undocumented route, model field or parameter stops startup | `main.py`, `core/docs.py`, `core/changelog.py`, `tools/docs_assets.py`, `cmapi/contract/` | Built. Tests in `tests/service/test_api_contract.py` and `tests/service/test_api_docs.py`, and the CI job `api-contract`. See "The API documentation" below |
| Token verification: RS256, iss and aud pinned, JWKS cached with single-flight refresh, stale-on-error with a persisted key set, the JOSE header `typ` must be `at+jwt` (RFC 9068), so an ID token or a refresh token is refused | `core/auth.py` | Built and tested |
| PostgreSQL store: change requests (one open request per namespace by a partial unique index), events, approvals (one per person per request), a `SKIP LOCKED` jobs queue with leases and a fencing generation, audit, JWKS cache, admin switches | `core/db/`, migrations `0001` to `0004` | Built; migrations run as an initContainer on every pod, serialised by an advisory lock |
| The write pipeline: authorize, idempotency (key plus body fingerprint), lock, plan, decide; If-Match on changes | `core/pipeline.py`, `plugins/namespaces/router.py` | Built and tested |
| Requests: list (paged), get, events, approval-status, `:approve`, `:reject`, `:cancel`, `:retry`, `:revert`; decisions serialised by a row lock | `routers/requests.py` | Built and tested |
| Admin: `prune:confirm`, the auto-approval kill switch, integrations, the plugins, Git log, KPIs | `routers/admin.py`, `core/kpi.py`, `core/kpi_catalog.py`, `core/component_samples.py` | Built; every KPI of docs/17 over 30 days with its result against the target, 11 of them computed from the database and the watch caches, and each api and worker process's cgroup with a CPU rate between two samples (#147, #311) |
| Reports: `GET /api/v1/reports/namespaces`, `/reports/quota-efficiency`, `/reports/unmanaged-namespaces`, `/reports/kpis`, and the worker job `kpi_export` | `plugins/reports/router.py`, `core/reports.py`, `core/kpi_export.py`, `jobs/kpi_export.py` | Built (story #27); the decisions are docs/reviews/2026-12-02-rep/README.md |
| Caller and clusters: `GET /me`, `GET /clusters`, `GET /clusters/{id}` and `GET /clusters/{id}/health` (story #15: the import status, each watched kind's state and age, and the nodes, with no call to the cluster; each cluster's delivery mode from configuration, `delivery.mode`, #968), `GET /metadata-keys`, and `POST /clusters/{id}:probe` (permission `operations:run`), which runs the relist checks again on one cluster's last import and returns its diagnostics. It changes no Secret and no cluster resource (#396, #397) | `routers/me.py` | Built and tested (`test_live_reads_15.py`, `test_import_checks_15.py`, `test_cluster_delivery_968.py`). `docs/04` has a recorded sample of `:probe` from CRC |
| Live reads (story #15): a cluster's Roles and RoleBindings by namespace, ClusterRoles, ClusterRoleBindings and SCCs; its OpenShift users and groups, each with its grants (direct, through a group, and the SCCs it may use); its Argo CD sync; and a namespace's drift from Git, which covers only the objects of its folder, what cmapi creates, and lists no Role or RoleBinding cmapi did not create (the owner's decision 28; #973). The RBAC and identity reads come from a watch cache that the first read starts, with a `coverage` block that names a kind not served or not readable. They list who has what and pass no judgement on an object that cmapi did not create: no finding, and `cmapi.net/unmanaged-exception` has no role (the owner's decision 29, #986) | `plugins/rbac_read`, `plugins/identity_read`, `plugins/sync`, `core/clients/access.py`, `core/live_read.py` | Built and tested with two stand-in clusters (`test_live_reads_15.py`, `test_drift_owned_only_973.py`); not run on CRC or kind: the reader's new grants must be applied there first (`docs/reviews/2026-12-02-read/README.md`) |
| Tiers, directory, quotas (list, suggest, CSV export) | `plugins/tiers`, `plugins/directory`, `plugins/quotas` | Built |
| One namespace's sub-resources (stories #22, #25): `GET`, `PUT`, `PATCH .../quota` and `.../limitrange` (`quotas:write`), `GET`, `PATCH`, `PUT .../metadata` (`namespaces:write`), `GET .../expiration`. Each read gives the namespace's ETag; each write is a namespace change request with If-Match, Idempotency-Key and `dryRun`, by the route's plugin and permission | `plugins/quotas`, `plugins/metadata`, `plugins/expiration/router.py`, `plugins/namespaces/reads.py`, `plugins/namespaces/router.py` (`change_write`), `core/pipeline.py` (`plan_namespace`, `_sized_tier`) | Built and tested with fakes (`tests/service/test_namespace_subresources.py`). Decisions: `docs/reviews/2026-12-02-nsres/README.md`. A ServiceAccount's metadata is in the row of story #23 below. Not built: #251's derived quota numbers |
| ServiceAccount tokens (#24): `POST .../serviceaccounts/{sa}/tokens`, the one direct write, by the token issuer `cmapi-system/cmapi-issuer` from its own hub import, for a ServiceAccount that the namespace's folder in Git declares; audited without the token (`serviceaccount.token`); the worker renews the issuer import as it renews the reader's; the baseline policy `cmapi-issuer-declared-only` holds the issuer to the names of the Namespace annotation `cmapi.net/token-serviceaccounts` | `plugins/sa_tokens`, `core/registry.py` (`issuer_imports`, `connection`), `jobs/token_renew.py` | Built and tested with fakes (`tests/service/test_sa_tokens_24.py`); not run on CRC or kind: no writer of the issuer import exists for them yet (#895). The boundary with the deferred guardrails: `docs/reviews/2026-12-02-issue-24/BOUNDARY.md`. The portal's Service accounts card issues it (Issue token), proven on the stand-in API only |
| ServiceAccount access (story #23): `serviceaccounts` (list, get, create, delete), `sa-grants` (list, grant a Role or an allowlisted ClusterRole, remove), `scc-grants` (list, grant an allowlisted SCC through `system:openshift:scc:<name>`, remove) and the ServiceAccount part of `metadata` (get, PATCH, PUT); each write a change request on the namespace's folder with a dry run, Idempotency-Key and If-Match on removals and changes; `access.yaml` allowlists; each bound role read live and refused when it reaches past the namespace | `core/access.py`, `core/access_plan.py`, `plugins/serviceaccounts/router.py` | Built and tested with fakes (`tests/service/test_serviceaccounts_23.py`; a replay's permission check and the read rule of a cluster with no `clusters.yaml` entry, as the namespace routes have them: `tests/service/test_serviceaccounts_authz_923.py`, #923). Not run on CRC: in apply mode the CRC deliverer may bind only `cmapi-token-issuer` (filed). Decisions: `docs/reviews/2026-12-02-sa/README.md`. The portal's Quotas detail has the Service accounts card on these routes, proven on the stand-in API only (`cmapi-portal-ui/MOCKUP-CONTRACT.md`) |
| Expiration: `GET /expirations` (paged, filtered by state, env, cluster, team and text), and `:set` and `:makePermanent` beside `:extend`, each with a dry run (#318) | `plugins/expiration/router.py`, `plugins/namespaces/router.py` | Built and tested with fakes (`tests/service/test_expirations.py`). `noticesSent` counts the notices that the worker's `expire_check` records (#263). Every day is the UTC day: the list, the planner and the check share `utc_today()` (`plugins/expiration/rules.py`, #321) |
| Policies: `GET /policies/results` (each cluster's state, the bundle's policies with their counts, and a page of fail, warn and error results on managed namespaces) and `GET /policies/rejections` (cmapi's refusals before Git, Kyverno's warnings on accepted plans, CI refusals), with the table `policy_rejections` (migration 0006) and the daily `rejections_prune` (#302) | `plugins/policies/router.py`, `core/clients/policyreports.py`, `core/rejections.py` | Built and tested with fakes (`tests/service/test_policies_302.py`) and on kind with Kyverno v1.20.0 in audit (`docs/reviews/2026-11-17-issue-302-policies/evidence/kind/`). Kyverno's breaker drops and `openreports.io` reports are not read (deferred by the arbitration) |
| Cluster registry: the six import checks, a list-then-watch cache per cluster | `core/registry.py`, `core/clients/kube.py` | Built; the watch proven against a real kube-apiserver in the review, not on CRC |
| Git host: Gitea (the stand-in on CRC, **being replaced by GitHub, GitHub Actions and GHCR**, #85) and GitHub | `core/git/` | Gitea proven against a real Gitea in the reviews; the provider contract (`contains()`, `changed_paths`, statuses, merge) holds on both adapters by mock, and so do GitHub's check runs (conclusions, pagination, re-runs: `tests/service/test_github_check_runs.py`, #87); **GitHub never exercised against GitHub** (#61) |
| Validator: Kyverno CLI and kubeconform, schemas baked into the image | `core/validate/` | Built |
| Delivery: `argocd` (the design, the default, and what CRC's values select, #63) or `apply` (a deviation a site must acknowledge) | `core/sync.py`, `jobs/watch_sync.py` | Both built and tested with fakes; **nothing has run on a real Argo CD**, and its objects (install, Application, AppProject, repository credential) do not exist on CRC. `apply` is implemented and fake-tested; it writes and prunes only the kinds that cmapi writes to a folder (`WRITTEN_KINDS`: Namespace, ResourceQuota, LimitRange, ServiceAccount, RoleBinding), each in the request's namespace, and checks the whole plan before the first write (#756, #924; `tests/service/test_apply_kind_scope_924.py`); argocd status parsing exists (`revision`, `revisions`, per-object `resources`, `contains()` on the Git adapter), its convergence and prune observation are tested with fakes only. In `apply` mode the worker's containment (ClusterRole `cmapi-deliverer`, policy `cmapi-deliverer-managed-only`) admits the token issuer's binding and the ServiceAccount grants of `access.yaml`'s allowlist, in managed namespaces only (#898); each case is measured as the worker on kind by `deploy/tests/deliverer-policy-test.sh` (CI), not yet on CRC |
| Worker: `open_pr`, `pr_checks` (the cmapi check as a commit status; on GitHub it reads `ci/*` from Actions' check runs, on the Gitea stand-in it posts them), `watch_sync`, `prune` (bounded: a cluster that cannot be read, unreachable or its reader never connecting, waits for `delivery.syncTimeout` on one clock then ends in `sync_failed`; a refusal, a removed cluster or a bug ends there after five attempts; a namespace seen present waits for the operator and `CmapiPruneStuck` alerts), `approval_timeout`, `channel_notify`, `open_revert`, `expire_check` (daily, #263: notices at 14, 7 and 1 days to the team DL, by email when SMTP is set and otherwise recorded for the Expiration tab; a grace row on the date; after grace, the normal delete request through the pipeline with `cmapi-expire-check` as requester, decided by the approval rules and held by Argo CD for an operator's prune confirmation; each action in its own transaction, fenced and locked per namespace; `tests/service/test_expire_check_263.py`); lease heartbeat and `JobRepo.fence()` before every external write (Git, cluster, commit statuses, notifications) | `worker.py`, `jobs/` | Built and tested with fakes; the fence's row lock and the blocked heartbeat measured by Codex with three workers against a real Gitea, not under kubelet |
| Approval channels: portal, email (a link that opens the request and grants nothing: approving happens in the portal with the person's own sign-in, owner decision 33); the Notifier (`EmailNotifier`) that sends expiry notices to a team DL | `core/channels.py` | Built; no email sent to a real SMTP server in a test (the expiry tests use a fake Notifier). Story #27, criterion 3 (#997), from the message `channel_notify` really sends: `tests/service/test_email_links_grant_nothing_997.py` proves that the link's request ID and link ID ride in the fragment only, that no route takes the link as a credential (every route answers it as it answers no credential: 401 where a token is needed), that opening the request changes nothing and a GET or HEAD of a decision is 405, that a person without the approver role for the request gets 403 (no role, another group, another environment, the relay role), that a decided request answers `:approve` and `:reject` with 409 `not-pending` and its `state` (#998), that two approvals at once make one decision and one PR, and that a notification sent again records no approval; `test_third_pass_converged.py::test_stale_channel_notify_sends_no_message` proves that a stale worker sends none. The shipped portal opens each link on its request (#236): the Approvals card of the request takes the focus, and the decision link opens its Workflow (`cmapi-portal-ui/tests/api/portal.test.mjs`, check 236). Record: `docs/reviews/2026-12-05-issue-997/` |
| Capacity | `core/capacity_backend.py`, `core/capacity.py`, `core/capacity_ledger.py`, `core/clients/nodes.py`, `plugins/capacity/router.py` | The plan's check measures the committed quota from the watch (the ledger) against a **simulated** size from `clusters.yaml`, and counts the capacity that open requests hold (`capacity_reservations`, migration 0011, #62): taken at submit under the cluster's advisory lock, checked again at the last approval and at a `:retry`, released by the lifecycle, not counted once the ledger shows the quota, reclaimed when expired. `GET /api/v1/capacity` (#302) shows each cluster's committed quota against that size, with the nodes' allocatable beside it, live from the watch; it does not show the holds yet, and usage and history are null in `notMeasured`. Since #21 the worker's `capacity_snapshot` job (`capacity/snapshots.py`, `jobs/capacity_snapshot.py`, migration 0012) stores each cluster's snapshot every capacity.yaml `snapshotInterval`: the cluster, its zones and its roles, from the API's nodes and, with `usage.source: thanos`, the per-node queries of docs/02. Placement (`core/placement.py`, `plugins/capacity/placement.py`; `POST /api/v1/capacity:place`) ranks the environment's clusters from those snapshots, the watch and the holds, with no Thanos call, and holds the first for 15 minutes; a create's `placementId` turns that hold into its own. `GET /api/v1/clusters/{clusterId}/capacity` serves one cluster's snapshot. The separate cmapi-capacity service is not built: the job runs in the worker (embedded mode) |
| Usage analysis (#310) | `capacity/usage.py`, `capacity/thanos.py`, `capacity/verdicts.py`, `capacity/sweep.py`, `jobs/usage_sweep.py`, migration 0010 | Embedded mode (docs/01). A quota change's dry run and plan carry the namespace's live 14-day usage (now, 7-day average, p95, peak) from Thanos, cached 10 minutes, with the facts `usage` and `requestToPeakRatio`; Thanos not answering adds approver-platform. The worker's daily `usage_sweep` stores docs/03's verdicts quota-tight, idle, quota-oversized, requests-oversized, right-sized and insufficient-data, and `GET /api/v1/quotas` joins the latest. `capacity.yaml` `usage.source` is `none` by default, and then every plan and row says insufficient data. Since #27 and #29 (`docs/reviews/2026-12-02-cap/`): the sweep runs off-peak in each cluster's region (analysis.yaml `offPeak`), its verdicts and recommendations reach teams after a 30-day shadow period (`shadowDays`; platform leads with `reports:read` see them at once), and each complete sweep makes docs/03's recommendations (`capacity/recommend.py`, `capacity/advice.py`, migration 0016), applied through the namespace's normal change (`:apply`) or dismissed (`:dismiss`). The weekly `capacity_weekly` job stores the rebalance report and runs the rightsizing loop, whose automatic decreases stay off until the owner's decision (`rightsizing.autoApplyDecreases: false`); the daily `placement_backtest` stores the 30-day placement backtest. Routes: a namespace's `usage` and `analysis`, a cluster's `analysis/namespaces`, `analysis/recommendations` and `analysis/sweeps:run`, the capacity history of a cluster and of the fleet, the forecast, `capacity:check` and `capacity/reports`. Not built: the workload hints, five of docs/03's verdicts (#703), the reconciliation drift and the recommendation backtest, `analysis/summary`, `analysis/apps`, partitions (#705) |
| Image | `cmapi/Containerfile` | Built locally; not pushed to a cluster |
| Plain manifests | `deploy/manifests/` (`components/database-cnpg`, `components/cmapi`, `components/portal` for the front door (#226: nginx with the portal, the mockup and the proxy to the API, not yet run on a cluster), `environments/kind`, `environments/crc`), `deploy/render.sh`, `deploy/secrets.sh`, `deploy/kind-test.sh`, `deploy/tests/`, `docs/12-existing-postgresql.md` | The deployment path (#88): `deploy/kind-test.sh` exits 0 on a `cmapi-test` kind cluster against CNPG 1.30.1: api and worker Ready, the migrate environment over TLS, `/readyz` 200, `/api/v1/version` naming the built commit, a changed `cmapi-env` restarting both, the secrets cases green. On podman kind the NetworkPolicy is deleted first by the DNS failure, and the job's `np-reach-test.sh` measures it (`docs/reviews/2026-11-05-plain-manifests-test.md`). Not on CRC yet; `environments/crc/`, the bootstrap set and Argo CD are later pull requests |
| Helm charts | `helm/cmapi-database`, `helm/cmapi-instance`, `helm/cmapi-api`, `helm/cmapi-worker`, `helm/cmapi-portal` (#28; `helm/README.md`) | One chart per component, none for Keycloak or LDAP, following the plain YAML: `helm/tests/compare-plain.py` holds `helm template` equal to `deploy/render.sh` for kind and CRC, object by object; site values generated from `deploy/manifests/environments/<site>/`, profiles for nonprod, staging and prod. Installed on kind as two instances with their own databases and Secrets (`helm/tests/kind-charts.sh`), images from GHCR by digest; not on CRC |
| Database backup and restore | `helm/cmapi-database` (`database.backup`, `database.recovery`), `deploy/tests/restore-test.sh`, `docs/22-backup-and-restore.md` | WAL archive and daily base backup through the Barman Cloud Plugin v0.16.0; a restore from it under a new archive server name. Backed up, destroyed and restored on kind with the instance answering after (#28); not on CRC or a real S3 |
| SDK and CLI | `cmapi-sdk/` (#28) | Generated from `cmapi/contract/openapi.json` by openapi-python-client 0.30.0 on a hashed lock, versioned with the contract (`tests/service/test_sdk_cli_28.py`); one CLI command per operation; the wheel is CI's `sdk` artifact. Not built: `cmapi login` (#892) |
| Earlier charts | `deploy/helm/cmapi`, `deploy/helm/cmapi-git` | Lint and render; never installed; not the deployment path. Replaced by `helm/`; their removal, with the table of the guards each test moves to (the deployment design's ruling 3), is #894 |
| Release script (`--atomic --cleanup-on-fail` unless `RELEASE_ATOMIC=false`), setup tools (`cmapi-tools git-bootstrap`, `realm-sync`) | `deploy/release-crc.sh`, `cmapi/src/cmapi/tools` | Setup tools run by the reviews against real Gitea and Keycloak in containers; the release script only with stubs; neither on a cluster |

### The architecture, as the portal mockup sees it

[`docs/diagrams/portal-architecture/README.md`](diagrams/portal-architecture/README.md) maps each tab and each action of the mockup to the API call that it needs, and says which calls are built. Its five figures show the whole system and each group of tabs, with solid boxes for built parts and dashed boxes for parts that are not built. They were drawn on 2026-11-13, before any deployment on CRC, and say so.

<!-- markdownlint-disable MD033 -->
<picture>
  <source srcset="diagrams/portal-architecture/1-system-overview.light.png">
  <img alt="cmapi today is built code that runs on no cluster. The API, the worker and the PostgreSQL database are built. Keycloak and LDAP exist as shared services. The portal runs on sample data and makes no call. Argo CD, a registered cluster and a connected Git host are not there yet." src="diagrams/portal-architecture/1-system-overview.light.png">
</picture>
<!-- markdownlint-enable MD033 -->

*The whole system on 2026-11-13. The other four figures and the table of the 64 actions are in the README of the folder.*

### The API documentation

The design is `docs/01`, section "API documentation: Swagger UI and ReDoc". This is what the code does. Each result below is from the service suite on macOS, with PostgreSQL 16 on `127.0.0.1:55432` and no cluster, on 2026-11-13.

| Part | What the code does | Proof |
|---|---|---|
| The pages | `/docs` is Swagger UI and `/redoc` is ReDoc. Both load only the bundles in the image, from `/static`. No page loads a file from another server. `/docs` links cmapi's stylesheet `/docs/swagger.css`, which imports Swagger UI's and keeps the page within a 390 px phone with every operation open (#556, #558) | `test_the_pages_load_only_from_this_server`, `test_swagger_ui_loads_the_bundles_stylesheet_through_cmapis`, and the 390 and 1440 px checks of `cmapi-portal-ui/tests/front-door.test.mjs` |
| A source checkout | The bundles are not in a checkout. Then the two pages answer 503 `docs-assets-missing` and name the command. `cmapi-tools docs-assets --static-dir <dir>` fetches the two npm packages at the versions and SHA-256 values of the `ARG` lines in `cmapi/Containerfile`. A wrong hash writes no file | `test_without_the_bundles_the_pages_say_so_and_name_the_command`, `test_docs_assets_fetches_what_the_containerfile_pins_and_refuses_another_hash` |
| Tags and groups | Each plugin has one tag with a description and `x-plugin-version`. `x-tagGroups` has the six groups of `docs/01`. A router that the app does not include is not in the document | `test_each_tag_has_a_description_and_is_in_exactly_one_of_the_six_groups`, `test_a_plugin_that_is_not_included_is_not_in_the_spec` |
| curl samples | Each of the 112 operations has one `x-codeSamples` entry. It uses the instance's `publicUrl`, the documented example of each parameter, and `Authorization: Bearer $TOKEN`. A write sends `Idempotency-Key` and `If-Match` where it takes them. A conditional read sends neither optional precondition, `If-Match` or `If-None-Match` (#590). The body of a write is its recorded request, the one "Try it out" sends, so it holds together across fields (#349). The test sends each sample to the app, and a `policy-violation` fails it | `test_each_operation_has_one_curl_sample_that_the_app_accepts` |
| ETag | `/openapi.json` and `/openapi.yaml` each have a strong ETag: the first 32 hexadecimal characters of the SHA-256 of the bytes served. `If-None-Match` with that value returns 304. `If-Match` is evaluated first (RFC 9110, section 13.2.2): one that does not list the ETag, by the strong comparison, returns 412 `precondition-failed`, and `*` holds. The same on `GET /api/v1/metadata-keys` and `GET /api/v1/capacity` (#590), and on the files under `/static/swagger` and `/static/redoc`, which also read `If-Unmodified-Since` (412) and `If-Modified-Since` (304) against their `Last-Modified` (#604, #619, #620) | `test_each_document_has_a_strong_etag_and_answers_304_to_the_same_one`, `test_a_conditional_read_evaluates_if_match_first`, `test_static_preconditions_604.py` |
| `Range` on `/static` | Each file under `/static/swagger` and `/static/redoc` answers 200 with the whole file, or 304, whatever `Range` and `If-Range` say, and both say `Accept-Ranges: none` (RFC 9110, sections 14.2 and 14.3; #649). Starlette's range code is never reached from `/static` | `test_static_range_649.py` |
| Parameters | Each path, query and header parameter has a description and an example. `check_documented` stops startup without one | `test_each_parameter_in_the_spec_has_a_description_and_an_example`, `test_a_parameter_without_a_description_or_an_example_stops_startup` |
| `docs.public` | With `docs.public: false` in `instance.yaml`, the seven docs paths (`/docs`, `/redoc`, `/openapi.json`, `/openapi.yaml`, `/docs/changelog`, `/docs/redoc-start.js`, `/docs/swagger.css`) need a valid bearer token. Without one they answer 401 with `WWW-Authenticate`. `docs.enabled: false` removes all seven | `test_docs_public_false_puts_the_docs_paths_behind_a_token`, `test_docs_enabled_false_serves_none_of_them` |
| `/docs/changelog` | The page lists the contract changes of each released version, from `cmapi/src/cmapi/contract/changelog.json`. No version is released yet, and the page says so | `test_the_changelog_page_is_served_and_says_what_is_released` |
| The contract gate | `cmapi/contract/openapi.json` is the document that the code serves. The CI job `api-contract` compares it with the file on the base branch and with the newest released document. oasdiff 1.37.0 fails the job on a breaking change | `test_the_committed_contract_is_the_document_this_code_serves`; `cmapi/contract/gate-test.sh` in CI |
| The Spectral lint | The CI job `api-contract` lints `cmapi/contract/openapi.json` with Spectral 6.17.1 and cmapi's ruleset, `cmapi/contract/spectral/.spectral.yaml`. The ruleset has the six groups of `docs/01`: operationId, tags, examples, problem responses, no inline schemas, and `cmapi.net/` keys only in the examples of labels and annotations. An error of the ruleset fails the job, and so does a warning of Spectral's own OpenAPI rules | `cmapi/contract/lint-test.py` in CI: the committed document passes, and 34 documents that each break one rule fail with that rule |

Three decisions differ from the text of `docs/01`, or add to it:

1. **The pages have no sign-in redirect.** With `docs.public: false`, a browser gets 401, because a browser sends no bearer token when it loads a page. cmapi is a resource server and holds no browser session. To show the pages to signed-in people only, put a proxy that signs in with Keycloak before the Route. A client with a token reads all five paths. Source: RFC 6750, section 3, which gives the `WWW-Authenticate: Bearer` answer for a request without a valid token.
2. **The gate compares with the base branch.** `docs/01` names the last release tag. No release exists yet, so the gate compares each pull request with its base branch, and also with the newest file in `cmapi/contract/released/` when one exists. `cmapi/contract/README.md` gives the steps to change the API, to accept a breaking change and to release a version.
3. **No CDN fallback.** The earlier code loaded Swagger UI 5.x and ReDoc 2 from a CDN when the bundles were absent. `docs/01` says that a network-limited zone cannot reach a CDN, so the fallback is removed and the Containerfile is the one source of both versions.
4. **The lint reads rule 6 as a rule for keys.** `docs/01` says "cmapi.net/ keys only in label examples". The ruleset permits a `cmapi.net/` key in an example only inside a `labels` map or an `annotations` map, because `cmapi.net/team-dl` is an annotation. A value that names a key, as in `{"key": "cmapi.net/tier"}`, is permitted.
5. **"No inline schemas" permits three forms that are not objects.** A body's schema is a reference to a named schema. A scalar (the CSV export is a string), a list of references, and "a reference or null" (the optional body of `:approve`) also pass. An empty schema and an inline object fail.
6. **Spectral comes from npm with a lockfile, not from a release binary.** `cmapi/contract/spectral/package-lock.json` pins Spectral and its 241 dependencies, each with a SHA-512, and CI installs with `npm ci --ignore-scripts`. The same command works on a developer's machine, where the other pinned tools of CI are Linux binaries. Source: <https://github.com/stoplightio/spectral/releases/tag/v6.17.1>, published on 2026-11-06, read on 2026-11-13.

The first run of the ruleset found #179 (BUG-48) in the document: each problem response other than 422 had two media types, the 200 of a dry run had no schema, the export had `application/json` beside `text/csv`, and `:revert` and the dry run of a change had no recorded sample. On the document of `b83391c` the lint reports 334 errors. The fix is in `core/docs.py`, and `cmapi/contract/accepted-breaking.txt` records the 113 removed media types.

Not built: the `Sunset` header for a deprecated field. The SDK and the CLI are generated from the document (`cmapi-sdk/`, #28).

### The plugin switch: `plugins.yaml`

`config/plugins.yaml` says which plugins an instance offers (`docs/02`, "Plugin architecture"). `cmapi/src/cmapi/core/plugins.py` reads it, and `core/config.py` checks it with the other files at startup. The tests are in `cmapi/tests/service/test_plugins_switch.py`. They ran on the service suite's test instance on macOS, against PostgreSQL 16, and not on a cluster.

```yaml
# config/plugins.yaml
enabled: [namespaces, tiers, directory, quotas, expiration, policies]
overrides:                # keyed by instance, then environment
  nonprod:
    dev:
      disabled: [namespaces]
```

| Part | What the code does | Test |
|---|---|---|
| The file is optional | Without the file, each built-in plugin is enabled. This is what cmapi did before it read the file, so a deployment without the file does not change. The startup log line has `plugins` and `plugins_file` | `test_without_the_file_each_built_in_plugin_is_mounted` |
| `enabled` | The app mounts the router of each plugin in the list. A plugin that is not in the list has no route (404), no tag, no entry in `x-tagGroups` and no operation in the OpenAPI document. The core parts (`core`, `requests`, `admin`) are always there | `test_a_plugin_that_is_not_enabled_has_no_route_no_tag_and_no_line_in_the_spec`, `test_an_empty_list_leaves_the_core_only` |
| `overrides` | An override stops the writes of an enabled plugin in one served environment of this instance. The write pipeline answers 422 `plugin-disabled` with `plugin` and `environment` in the body, for a dry run also. The reads stay. The permission check comes first, so a caller without the permission gets the same 403 as before | `test_an_override_refuses_each_write_in_that_environment_and_keeps_the_reads`, `test_the_permission_is_checked_before_the_override`, `test_an_override_of_capacity_refuses_placement_and_the_snapshot_run_and_keeps_the_reads` (#21) |
| Other instances | The file can be the same on each instance. cmapi checks and applies only the block of its own instance, because an instance does not know the environments of another | `test_an_override_of_another_environment_or_another_instance_changes_nothing_here` |
| A mistake stops startup | Each of these is a `ConfigError` that names `plugins.yaml`, and one start reports all of them: a name that is not a plugin of this build, a core part, a name given two times, an unknown key, an environment that is not in `allowedEnvironments`, an override that changes nothing (the plugin is not enabled, or it has no write), and a value of another YAML type | `test_a_mistake_in_the_file_stops_startup_and_names_the_file` (23 cases), `test_the_app_does_not_start_on_an_unknown_plugin` |
| `GET /api/v1/admin/plugins` | Each core part and each built-in plugin with its version, whether it is enabled, and the environments where an override stops its writes. It needs `clusters:read`. `docs/04` has a recorded sample | `test_without_the_file_each_built_in_plugin_is_mounted`, `test_api_samples.py` |
| The metric | `cmapi_plugin_disabled_total{plugin, environment}` counts each refused write | `test_an_override_refuses_each_write_in_that_environment_and_keeps_the_reads` |

The plugins of this build are `namespaces`, `tiers`, `directory`, `quotas`, `expiration`, `policies`, `capacity`, `adoption`, `serviceaccounts`, `sa-grants`, `scc-grants` and `metadata`, and the live reads of story #15, `rbac_read`, `identity_read` and `sync` (reads only). Seven have writes (`WRITERS`): `namespaces`, whose routes include the expiry writes (`:extend`, `:set`, `:makePermanent`) while `expiration` has the list; `adoption` (#26); `capacity`, with `POST /api/v1/capacity:place` and `POST .../capacity/snapshots:run` (#21); and the four of ServiceAccount access (story #23). `policies` has two reads. A test holds both lists to the routers (`test_the_plugins_that_the_switch_knows_are_the_routers_and_their_writes`). The sample for each instance is `examples/instances/<instance>/plugins.yaml`. The deployed ConfigMaps of kind and CRC do not have the file yet, so those instances enable each plugin.

Three decisions add to the text of `docs/02`, and `docs/02` now says the first two:

1. **The file is optional, and its default is each plugin of the build.** A deployment from before the switch must keep its routes.
2. **An override stops writes only.** `docs/02` gives one example, `sa-tokens` in prod, which is a write. The fleet lists (`GET /api/v1/quotas`) read each cluster in one call, and `docs/02` does not say what a list does with a cluster whose environment has an override. So the reads stay, and cmapi refuses an override for a plugin with no write, because it would change nothing.
3. **A wrong name stops startup.** The sample of `docs/02` named `limitranges`, which the same document says is gone ("The limitranges plugin is gone"). The name is removed from the sample in `docs/02` and in `examples/config/plugins.yaml`. That reference file lists the plugins of the full design, so this build refuses it; deploy the file of the instance.

Not built: plugins from other packages, which `docs/02` finds through the entry-point group `cmapi.plugins`. `core/plugins.py` holds the built-in plugins in the same `module:attribute` form.

## 3. Built for the local run only (`examples/local`, about 1,300 lines)

Unchanged: one process, state in memory, stand-ins for Git, CI, Argo CD and capacity. It still runs
against the symlinked reference modules; section 2 is what replaces each stand-in.

## 4. Not built yet

**Service:** a hot reload of instance.yaml, metadata-keys.yaml, plugins.yaml, clusters.yaml and the other files that need a
restart (the rules files reload: `POST /admin/reload` and the watch of `core/reload.py`, #26); the ten KPIs of docs/17 that
cmapi does not compute (each has a row with a null value and its reason, `core/kpi_catalog.py` `NOT_COMPUTED`); showback
(Backlog); the `syncSignal: notify` of #767 (the Argo CD webhook's receiver is built, #26, and the Git webhook's, #783);
`POST /admin/clusters:propose` (#761); OpenTelemetry (none in the code); the overcommit override's backtest and the placement
metrics' dashboards (#21). The metadata plugin is built (stories #22, #23 and #25), and so are the weekly rebalance report and
the placement backtest (#29).

**Adapters:** OpenShift reader beyond the kinds the namespaces plugin and the live reads of story #15 need (Identity, the OAuth CR, GroupSync, NamespaceConfig and GroupConfig are not read: `docs/reviews/2026-12-02-read/README.md`); LDAP
directory provider; Argo CD mode proven against a real Argo CD (none has run).

**Endpoints not yet wired:** the operations that `docs/01` and `docs/02` name and `cmapi/contract/openapi.json` does not
have. They are `POST /api/v1/admin/clusters:propose` (#761); `GET /api/v1/analysis/summary`, the fleet aggregate that `docs/02`
forwards to cmapi-capacity; and three of the Backlog, `GET /api/v1/reports/showback`, `POST /api/v1/changesets` and
`POST /clusters/{id}/namespaces/{ns}:promote`. `docs/03` names one more, `GET /api/v1/analysis/apps/{app}`, one app across its
environments; and its "From recommendation to change" writes `POST /api/v1/analysis/recommendations/{id}:apply` for the route
that is built under the namespace, `.../namespaces/{ns}/recommendations/{rid}:apply` (the row "Usage analysis" above). Every other operation of the endpoint catalog of `docs/02` is in the contract:
among them the namespace expiration read, the quota and limit writes and a namespace's metadata (stories #22 and #25); service
accounts, their grants, SCC grants and metadata (story #23); SA tokens (#24); tiers, operations, admin reload and the adoption
scan (#26); and the capacity history, the forecast and the reports (#27). `/problems` and `/problems/{code}` are served outside
the contract (`include_in_schema=False`, `cmapi/src/cmapi/main.py`). `test_doc_citations.py` holds this paragraph to the contract.

**Worker jobs:** `reservation_expiry` (an expired hold stops counting at once, and the next hold on its cluster marks it released, #62),
`policy_report_sweep`, `import_clusters` (the registry relists instead) and `outbox_publish` (Backlog). The `reconcile` and
`operations` jobs of `docs/02` are built as the operations engine's job `operation_step` (#26, #762).

**cmapi-capacity:** the separate service, its remote mode and its gateway forwarding. Its snapshot job runs in the worker
(embedded mode, #21), and so do the usage sweep (#310), the weekly rebalance report and rightsizing loop, and the placement
backtest (#29).

**Portal:** `cmapi-portal-ui/` has two builds (`MOCKUP-CONTRACT.md`). The portal build signs a person in
through Keycloak with Authorization Code and PKCE, and its page frame and its Requests tab call the API
(`GET /api/v1/me`, `GET /api/v1/requests`), with typed TanStack Query hooks from the OpenAPI document (#204).
It is proven in a browser against a stand-in issuer and a stand-in API only (`tests/api`). Every tab of the
mockup is on the API (`MOCKUP-CONTRACT.md`, "On the API today"), and so are the actions of #150 (Cancel, Retry, Revert and
Confirm prune on a request, Delete namespace in the Quotas detail) and the event labels and rebuilt-request card of #840
(`docs/reviews/2026-12-02-portal/`); why `approver=me` leaves a request out is not, because the API does not say (#915). The demo build still runs the mockup's sample logic and must not be deployed as the
portal. The portal's image is the front door of the instance (`cmapi-portal-ui/Containerfile`, nginx 1.30.6): the
portal at `/` and the API's paths proxied to the API pods, on one origin, so CORS stays off (#226, #206). The chart
deploys it; the plain manifests do not yet. Measured on this Mac with a native nginx and Chromium only, not on a cluster.

**CLI and SDK:** generated from the contract (`cmapi-sdk/README.md`, #28); `cmapi login` is not built (#892).

**Delivery:** CI runs the reference, service and portal suites (`.github/workflows/ci.yml`); no image
build or chart lint in CI yet; the Kyverno bundle release.

## 5. Order to finish it

Unchanged from the delivery plan: the thin slice on CRC first (phases 1 and 2 verified end to end), then
phase 3 (cmapi-capacity, quotas), 4 (service accounts), 5 (lifecycle, policies, operations, launch), 6.
The portal follows the API: New namespace, Requests and Approvals first.
