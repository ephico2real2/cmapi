# Independent review of cmapi PR #900 and reviewer 1’s patch

**Request changes before merging the original PR.** The two High findings are local reload races. One can combine authorization under one generation with submission under another. The other can install rules built from instance bytes different from those used to construct the running adapters. The revised patch addresses both. It also preserves the outcome of each completed adoption-scan item and fixes the expiration contract served after reload.

The complete patch against `head/` is [r2-fix.diff](r2-fix.diff). Paths below are relative to `cmapi/src/cmapi/` unless qualified. R1 locations refer to `head/`, R2 symbols to the revised tree. Each numbered row is a separate filing or disposition for the coordinator.

## Rulings on reviewer 1

| ID | Ruling | Final severity | Evidence and disposition |
|---|---|---|---|
| R1-01 | Keep | High | `core/context.py:260` publishes config, pipeline and bundle separately. `routers/__init__.py:37,52` also lets the permission dependency and handler read the live context separately. Even locking the three stores together would leave a request free to cross generations. Keep the frozen `Rules` container, shared validator slots and cached request context. Authorization, planning and submission all use that request’s reference. |
| R1-02 | Change | High | `core/reload.py:106,117` compares file hashes before the path-based loader reopens them. A projected ConfigMap can switch between those operations. Startup has the same split. Keep a private capture because existing startup consumers, including registry policy and integration loaders, take paths and read optional files independently. Hash the captured bytes directly. Build the complete candidate before leaving its private directory and publish after successful cleanup. Compare restart files against the startup capture. |
| R1-03 | Change | Medium, credential exposure | `docs/13-crc-deployment.md:1008–1014` expands secret-bearing JSON into process arguments, uses a predictable token path and can leave it behind. The credential grants cluster-scoped scheduling authority. It cannot approve a request. In R2, a new private directory, exit trap and `umask 077` give both regular files mode 0600 at creation. Both oc commands receive filenames or a stream. The sender uses a regular JSON patch file. Separate field managers retain unrelated keys. |
| R1-04 | Change | Medium, authentication | `core/argocd_webhook.py:82–95` continues after a read error. During rotation, public aliases can lag the target generation. Either can make an ambiguous shared credential look unique. Read valid cluster filenames from the actual generation, bound the read, and discard a partial or superseded inventory. The extra end check covers a projection appearing during enumeration. Impact requires duplicate provisioning and an incomplete read and is confined to notification authority. Empty or oversized values remain unusable. |
| R1-05 | Change | Medium | `plugins/adoption/router.py:209–242` recomputes discovery on retry. Individual request uniqueness protects a namespace, but cannot reconstruct a scan’s selection or prior refusals. Keep migration 0016, caller/key uniqueness, fingerprint, retention and start audit. Also commit each completed item and its child together, serialize competing decisions for that parent, and return a successful child’s current state by ID. Historical child keys from head can still be recognized. |
| R1-06 | Keep | Medium | Scan authorizes `adoption:write`; `core/pipeline.py:795` then requires `namespaces:write`. A custom role having only the former gets an item refusal in every authorized environment. Carry the operation’s permission into the planner. The single-namespace call retains its existing default and every new plan still checks the target environment. |
| R1-07 | Keep | Medium, availability | `routers/webhooks.py:203–228` reads the Secret on the event loop and allows unbounded authenticated database transactions across distinct deliveries. Apply a configured per-cluster write bucket after authentication, before parsing. The thread pool handles filesystem I/O. 429 is local to the receiving process. Polling supplies recovery when a notification is dropped. |
| R1-08 | Keep | Medium | `core/argocd_webhook.py:197` matches names before considering delivery mode. `jobs/watch_sync.py` uses the cluster override and can perform an approved apply or confirmed prune. An Argo receipt must not advance that work in apply mode. Record an ignored receipt for apply, a Flux signal in gitops mode, or absent cluster policy. Generic gitops with no status integration can still use Argo as the actual deliverer. No new approval bypass was demonstrated. |
| R1-09 | Keep | Low | `core/argocd_webhook.py:129,158` truncates routing names for comparison. An overlength identifier can match a valid maximum-length one. Check identity in full and bound only diagnostic fields. Existing authentication still limits a sender to its cluster. |
| R1-10 | Change | Medium | `routers/webhooks.py:180–191` declares Authorization as a header and S3 can pass without the route’s 401. Keep the independent HTTP bearer scheme, exact 401 example, 429 and separation from OIDC errors. Fix the generated example too. The ordinary docs token is a user credential, while the notification requires the cluster credential. Use curl’s header-file option. |
| R1-11 | Change | Medium | `core/clients/policyreports.py:145` copies names at cache creation and reduction discards detail outside that set. `plugins/policies/router.py` indexes the current bundle. Check key-set compatibility and relist when it changes. R1 constructed a replacement even on every unchanged probe and assumed all injected report factories expose a bundle. R2 makes invalidation opt-in for the production factory and checks before construction. |
| R1-12 | Change | Medium | `core/clients/policyreports.py:253` considers report lists complete independently of the validating-policy inventory. `plugins/policies/router.py:186,242` can expose invented zeros for unknown counts/readiness. Keep nullable readiness through API and portal. Also distinguish a discovery-confirmed absent API from a pending first list, and handle unknown version totals. |
| R1-13 | Change | Medium | A missing required rules file can raise outside `ConfigError`. Rendering can raise `PolicyGenError`. The endpoint then misses its documented refusal and audit. Normalize expected file, shape and render failures before publication, preserve the renderer’s diagnostic, and clear failed gauges after exact rollback. A transient collection refusal must be retried even when the next sample matches the running files. |
| R1-14 | Keep | Low, observability | `core/context.py:140,262` truncates a joined label at 200 characters and omits startup-only inputs. Identical pod labels can describe different file sets. Hash the sorted complete tracked map, including absence. This is a deployment diagnostic, not an authentication digest. |
| R1-15 | Change | Low | `routers/admin.py:85` promises a 30-second convergence bound. The worker checks between jobs, rollout is per pod, and projection takes time. Preserve the wire field and document the local polling interval in the API and generated types. |
| R1-16 | Change | Low | The scan and single-adoption descriptions promise a human for every request. `core/approvals.py:_matches` allows an explicit adoption policy. Correct the public descriptions and keep the approval engine. Cluster onboarding remains a manual request. |
| R1-17 | Keep, report only | Low | `core/argocd_webhook.py:191–199` locks every waiting request in the cluster before applying the configured Application template in Python. Unrelated Applications can contend. Impact depends on simultaneous backlog and template configuration. The per-cluster rate bound helps but does not eliminate contention. |
| R1-18 | Keep, report only | Low | `plugins/policies/router.py:127–143` collects and sorts retained failure rows across clusters and then slices to 20 per policy. Cache retention bounds inputs per cluster. The endpoint’s output cap does not bound intermediate aggregation to 20. |

## Additional filings

| ID | Where | Severity | Defect and fix |
|---|---|---|---|
| R2-01 | `main.py:api_app.openapi` and `_add_docs.document` | Medium | A successful expiration.yaml reload changes the write policy. The schema closure still references startup config, and JSON and YAML have separate permanent byte/ETag caches. The portal can continue advertising a superseded lifetime and conditional clients can get 304. Key schema generation to the live expiration content hash and cache each serialization against the actual schema object. The locks cover generation, serialization and publication of the corresponding ETag. Offline rendering still uses its supplied configuration. |
| R2-02 | `plugins/adoption/router.py:_scan_one` | Medium | R1 freezes names but retries a completed refusal. If an explicitly selected namespace later opts in, replay can open its first request after the scan already returned a refusal. R2 stores the first completed item, including refusals. The final decision takes the parent row lock after planning. The child, submission audit and winning item commit together. A crash before commit leaves an unfinished item. A concurrent loser reads the winning result before spending a team token for another submission. |
| R2-03 | `_scan_selection`, `_scan_key` | Medium | A parent expires 24 hours after selection. Children created later still have live keys at that instant. R1 can silently return a child from an expired scan for a genuinely new one. Bind new child keys to the parent creation timestamp and key. Check the parent generation again when recording work. A still-open old request produces the ordinary namespace conflict. |
| R2-04 | `core/pipeline.py:_plan_adoption`, `plugins/adoption/router.py:_scan_one` | Medium | A valid environment can offer no custom tier. The planner raises `TierError`. The global handler then returns 422 for the entire scan because its per-item handler catches only `Problem`. Translate at the per-item boundary with the same detail and policy code used for a single adoption. |
| R2-05 | `plugins/adoption/router.py:scan` | Low | Explicit namespace lists pay for a full live namespace list and a full Git listing used only for automatic discovery. A listing failure can abort requests that could be planned by name. Keep the environment check and go directly to normal per-name eligibility and planning for explicit selections. |
| R2-06 | `core/docs.py:sample_request, curl_sample`, `scripts/api-examples-doc.py` | Medium, credential exposure | R1’s generated example expands the cluster token into curl argv, and presents it as the same token used for OIDC operations. Emit a cluster-specific mode-0600 header-file reference, document its contents and exercise the scheme with a synthetic cluster identity in the existing sample test. |
| R2-07 | `docs/13-crc-deployment.md`, step 2 | Low | The setup block applies a partial shared notification ConfigMap using the default client-side manager. The following paragraph already warns the reader about losing other entries. Use server-side apply with a separate manager in the executable block itself. |
| R2-08 | `core/registry.py:ClusterRegistry._check` | Low | R1 invokes the cache factory and accesses both caches’ bundle keys on unchanged credentials, including for existing injected cache doubles without a bundle. Cache construction was an installation-time contract before this change. Add a separate optional invalidation predicate. Existing factories retain their lifecycle. |
| R2-09 | `core/clients/policyreports.py:ReportCache._loop, stop` | Medium | Retirement while the discovery probe is in flight can precede creation of its child watch. The retired parent then exits and leaves the newly started watch running. Bundle changes introduce recurrent retirement on the same client. Coordinate the stop flag with the decision to start a watch and stop the captured watch. |
| R2-10 | `core/clients/policyreports.py:ReportCache.snapshot` | Medium | A cluster can serve reports and lack the ValidatingPolicy API. R1 reports perpetual loading even after successful negative discovery, since the missing kind will never have a first list. Return a known empty inventory in that case. Keep null for pending discovery/listing. |
| R2-11 | `plugins/policies/router.py:_bundle_view` | Medium | A hand-written policy can lack a render digest. The individual row says current is unknown, while the aggregate counts it as a version match. Make the aggregate nullable when a live member lacks a reference digest and report the actual number of known mismatches in the drift text. |
| R2-12 | `plugins/tiers/__init__.py:tier_rows`, `ops/__init__.py:select_outdated` | Medium | A managed namespace with no applicable quota is classified outdated by the read, but the operation explicitly skips it. An unlisted quota watch is also indistinguishable from an empty list, and the operation can finish with an empty selection before its first namespace/quotas list. Preserve the namespace row with null comparison for an unavailable operand. A present applicable quota lacking a hash still compares outdated against an offered tier. Wait for initial inventory in the operation, use the existing retryable 503 for an unlisted scoped namespace inventory on the read, and apply cluster scope before readiness checks. |
| R2-13 | `core/reload.py:watch_once` | Low | In R1, a collection-race refusal sets failed gauges but deliberately clears the refused-hash cache for retry. If the files revert to the running generation, the early return then keeps those gauges set. Use the actual outstanding failed files in the fast path and classify collection changes by exception type. |
| R2-14 | Rate-limit dispatch and contract tests | Medium, regression in R1 | Two suite-wide checks assume every secured operation charges an OIDC caller through the ordinary rate-limit dependency. R1 adds a different identity and bucket without updating either check. Make authenticated cluster charging an explicit dependency and check both the declared class and the actual cluster key on dispatch. |

## Guarantees and primary sources

All sources below were consulted on **2026-12-02**. Severity reflects the deployed authority and preconditions. The code locations above establish the cmapi-specific findings.

- **One rules generation per request.** The Go standard library’s read-mostly example says “atomically replace the current object with the new one” and “all new readers start working with the new version.” For this CPython implementation the Python FAQ includes `x.field = y` among atomic operations. FastAPI documents that it calls a shared dependency “only once per request.” R2 builds fresh config, pipeline, validator and bundle, swaps the frozen holder once, and captures it in the shallow request context. Published configuration is treated as read-only by service code. Python’s frozen dataclass does not recursively freeze the pipeline, adapters or nested dictionaries. [Go standard library example](https://go.dev/src/sync/atomic/example_test.go) · [Python library FAQ](https://docs.python.org/3/faq/library.html#what-kinds-of-global-value-mutation-are-thread-safe) · [FastAPI dependencies](https://fastapi.tiangolo.com/tutorial/dependencies/sub-dependencies/)
- **File collection and pod convergence.** Kubernetes documents that “the `..data` symlink is updated atomically” and that “projected keys are eventually updated as well.” Its AtomicWriter publishes the data link, creates newly needed public links, then removes obsolete entries. Resolving each public filename independently is insufficient for a multi-file read. Private captured bytes keep restart checks, validation, startup adapters and recorded hashes together. Ordinary directories support validated byte capture, but the filesystem cannot infer an editor’s intended transaction between separate writes. Each process has its own publication time. A pod still on the old rules can continue to authorize under those rules. [Kubernetes volume layout](https://v1-32.docs.kubernetes.io/docs/tasks/inject-data-application/downward-api-volume-expose-pod-information/) · [AtomicWriter source](https://github.com/kubernetes/kubernetes/blob/master/pkg/volume/util/atomic_writer.go) · [ConfigMap propagation](https://kubernetes.io/docs/concepts/configuration/configmap/#mounted-configmaps-are-updated-automatically)
- **Invalid reloads.** The precedent cited by the design says “If the new configuration is not well-formed, the changes will not be applied.” The eight startup-only inputs include clusters.yaml. The 409 lists changed restart files, and authorization and auditing remain in the admin route. [Prometheus configuration](https://prometheus.io/docs/prometheus/latest/configuration/configuration/)
- **Webhook token and examples.** RFC 6750 says bearer tokens “need to be protected from disclosure in storage and in transport.” OAS 3.1 says of Authorization as a header parameter that “the parameter definition SHALL be ignored.” Kubernetes documents `--patch-file FILE`. The server-side apply reference explains that an omitted item owned by that applier alone “is removed.” The guide uses quoted paths, a newly created private directory and cleanup. The patch carries no operational credential. [RFC 6750](https://www.rfc-editor.org/rfc/rfc6750) · [OpenAPI parameter object](https://spec.openapis.org/oas/v3.1.0.html#parameter-object) · [kubectl patch](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_patch/) · [Server-side apply](https://kubernetes.io/docs/reference/using-api/server-side-apply/) · [curl header files](https://curl.se/docs/manpage.html#-H)
- **Delivery behavior.** Argo CD documents that it will “automatically retry the request if it fails due to network errors or if the server returns a 5xx status code.” Head already hashes exact body bytes, checks cluster binding before database work, and inserts the delivery receipt in the scheduling transaction. The global body limit covers raw requests. RFC 6585 permits a 429 to “include a Retry-After header.” There is no distributed rate bucket, revision-to-request authorization, or guarantee that two differently serialized notifications deduplicate. These are scheduling hints. [Argo CD webhook service](https://argo-cd.readthedocs.io/en/stable/operator-manual/notifications/services/webhook/) · [RFC 6585 §4](https://www.rfc-editor.org/rfc/rfc6585#section-4)
- **Scan replay.** The current HTTPAPI working-group draft, revision 09 of 2026-11-21, says a key “MUST NOT be reused with another request with a different request payload.” It is an Internet-Draft. Cmapi’s 24-hour caller scope and 409 conflict are local contract choices. PostgreSQL says row locks “block only writers and lockers to the same row.” The scan locks the parent when recording the selection or deciding an item. Cluster planning runs outside that lock. Ordinary child submission retains its pre-existing database transaction and namespace uniqueness semantics. Before migration, a head-only scan stored no parent selection or refusals. Those historical facts cannot be reconstructed. [IETF draft §§2.2–2.6](https://datatracker.ietf.org/doc/html/draft-ietf-httpapi-idempotency-key-header-09) · [PostgreSQL row locking](https://www.postgresql.org/docs/current/explicit-locking.html#LOCKING-ROWS)
- **Policy reporting and tiers.** The primary report API describes an error as a policy that “could not be evaluated.” Counts come from observed reports, scoped to managed namespaces, visible environments and live policies. Per-policy totals sum observed contributors. Cluster rows retain their independent observation states. Tier catalog detail is instance-wide by design. Namespace rows require the read grant in the cluster environment. The rerender selector explicitly skips an absent applicable quota. [PolicyReport API](https://raw.githubusercontent.com/kubernetes-sigs/wg-policy-prototypes/master/policy-report/apis/wgpolicyk8s.io/v1alpha2/policyreport_types.go) · [cmapi tier contract](head/docs/02-technical-design-v2.md#L1399) · [cmapi rerender selector](head/cmapi/src/cmapi/ops/__init__.py#L72)

## Coordinator test expectations

**None of these tests were run in this review.** “Before” means the assertion’s expected behavior against head, or against R1 when explicitly identified. An assertion that passes on head can still protect a correct existing behavior. Test names below omit the common `test_` prefix. All service test modules are under `cmapi/tests/service/`.

| Module and test | Before | Revised behavior to verify |
|---|---|---|
| reload_26 · a_reload_during_authorization_pins_the_request | The handler can see the newly published description on the first call. | The first response uses the old description, the next uses the new one. |
| reload_26 · files_switch_after_restart_check | The loader can install the switched instance name after its restart check. | Initial reload uses captured bytes, the next detects the restart change and returns 409. |
| reload_26 · missing_required_file_is_an_invalid_reload | An unhandled missing file can produce 500. | 422 config-invalid and the identical running config reference. |
| reload_26 · metric_identifies_the_entire_file_set | The old truncated metric disagrees with the expected digest. | One series identifies the complete sorted tracked map and changes with the running bytes. |
| reload_26 · watch_clears_failure_on_exact_rollback | The file’s failure gauge stays at one. | Exact rollback returns the gauge to zero on the next watch. |
| reload_26 · expiration_reload_updates_the_served_contract (json, yaml) | A cached representation can return 304 with the old expiry limit. | Both formats return 200 with a different ETag and 45-day limit. |
| adoption_scan_26 · one_call_plans_at_most_the_cap_and_names_the_rest | Head already slices correctly but the existing monkeypatch conceals drift of the production constant. | Check the actual limit of 25, then independently exercise overflow at one. |
| adoption_scan_26 · retry_keeps_the_original_selection | Head lacks a start audit and a changed discovery result changes the child set. | The initial selected names are audited, the same IDs return, and changing the payload returns 409. |
| adoption_scan_26 · scan_only_role_can_plan_in_its_environment | Authorized caller receives per-item environment refusals. | Both candidates plan with only adoption:write in dev. |
| adoption_scan_26 · retry_preserves_a_completed_refusal | Head and R1 can newly submit plain-rnd on the second call. | The completed refusal and the successful sibling return. Exactly one child exists. |
| adoption_scan_26 · tier_refusal_is_local_to_one_scan_item | A tier error aborts the request with 422. | The preview returns 200, with one policy refusal and one successful plan. |
| adoption_scan_26 · expired_parent_key_starts_a_new_scan | Head lacks the table. R1 returns the still-live earlier child. | After parent expiry a new scan sees the ordinary change-pending refusal from the open child. |
| adoption_scan_26 · concurrent_scans_agree_on_one_item_decision | Two simultaneous planners with differing eligibility can report conflicting results on head and R1. | Both callers return the same winning result. The ledger has one request for success and zero for refusal. |
| argocd_webhook_26 · a_notification_moves_the_waiting_read_once_and_a_retry_does_nothing | Head should pass with its existing digest. A prefix-only assertion previously missed the wrong digest. | Exact raw-body hash, one event, due job, duplicate without another effect. |
| argocd_webhook_26 · another_application_or_cluster_moves_nothing | The old fixture skips one comparison for a cluster-wide root. Correct head behavior should pass with a namespace-specific root. | Wrong same-cluster Application and other cluster move no job. |
| argocd_webhook_26 · a_partial_token_directory_never_authenticates | The readable subset survives a failed second read. | An incomplete candidate inventory gives no usable credentials. |
| argocd_webhook_26 · cluster_bucket_is_checked_before_parsing | Both malformed authenticated requests reach the parser. | First gives 422, second 429 with a 60-second delay, another cluster retains its own allowance. |
| argocd_webhook_26 · identifier_fields_are_matched_in_full | Parser accepts truncated routing identifiers. | Both overlength names are rejected with 422. |
| argocd_webhook_26 · apply_mode_is_outside_the_notification_scope | Head can queue the waiting job. | Ignored receipt, no request event. |
| argocd_webhook_26 · operation_declares_the_cluster_bearer | No webhook security scheme. | Operation requires the precise HTTP bearer scheme and declares 401 and 429. |
| argocd_webhook_26 · refused_credential_does_not_acquire_the_body | Expected to pass on head. | Invalid token yields 401 with zero route body acquisitions, valid token reaches validation. |
| argocd_webhook_26 · setup_keeps_secret_material_out_of_arguments_and_shared_temp_paths | Guide uses inline patch text and a shared temporary path. | Text check requires a private file patch, restrictive creation mask, cleanup and per-cluster manager. |
| argocd_webhook_26 · authentication_compares_every_cluster_with_compare_digest | Expected to pass on head. | Both synthetic entries are compared even when the first matches. |
| argocd_webhook_26 · projected_secret_reads_new_keys_before_public_aliases | Only A is visible through the public links, concealing duplicate B. | The newly published generation exposes A and B together for authentication. |
| policies_bundle_26 · report_readiness_requires_the_policy_inventory | Report counters are returned before the first policy list. | Unknown cluster and policy counts remain null. |
| policies_bundle_26 · registry_replaces_a_report_cache_for_another_policy_set | An incompatible projection keeps serving. | Read returns loading, then registry refresh installs a cache with the correct names. |
| policies_bundle_26 · missing_policy_readiness_keeps_the_total_unknown | Missing readiness reduces the apparent count of ready policies. | Individual and aggregate readiness are null. |
| policies_bundle_26 · absent_policy_api_is_a_known_empty_inventory | Head cannot distinguish absent API from unknown inventory. R1 stays loading. | A successful negative probe gives drift, zero live policies, and no per-policy counts. |
| policies_bundle_26 · policy_without_a_render_digest_has_unknown_current_total | A live but incomparable version counts as current. | Both row and total report null. |
| policies_bundle_26 · retired_report_cache_cannot_start_a_watch_after_probe | The completed probe attempts to start a new watch despite retirement. | Child-watch creation is skipped. |
| tiers_one_26 · no_applicable_quota_has_no_rerender_state | An absent quota contributes to outdated, and an unread namespace inventory can be served. | The row stays visible with null state, the outdated filter omits it, and unread inventory yields 503. |
| tiers_one_26 · rerender_waits_for_the_first_quota_list | A connected cluster with an unlisted quota cache can complete selection with no work. | Selection raises the operation’s retryable read error identifying CRC. |
| api_standard · every_operation_meets_the_standard (S3 and S10), token_checks_503_example_is_the_answer_of_the_token_check | Head’s S3 exception admits the missing credential and even the missing 401. R1’s sample uses the ordinary user token. | Require the webhook scheme and exact 401, preserve OIDC-specific 503 checks, and select the cluster header-file sample only for this operation. Existing mutation cases on ordinary routes still fail their respective checks. |
| api_docs · each_operation_has_one_curl_sample_that_the_app_accepts | Head can accept the disabled receiver’s 404 as a successful sample check. R1’s user token fails against an enabled receiver. | Mount a synthetic CRC credential, parse the header-file example and exercise authenticated delivery. |
| rate_limits_689 · 429_is_declared_on_exactly_the_limited_operations | R1 declares an extra 429 relative to the dependencies recognized by the check. | Contract and served schema match actual limited routes including authenticated_cluster. |
| rate_limits_review_695 · each_operation_that_takes_a_token_charges_its_caller_once_from_its_class | R1 expects the webhook to charge sub-viewer, which never happens. | Send a synthetic cluster credential and verify a single write charge to CRC. Keep ordinary caller and public-route expectations. |
| conftest · fresh_db | No scan-selection table exists on head. | Truncate the new table only when present, supporting both before and after schemas. |

The original public-route exemption covers OIDC only. Runtime tests still require per-cluster authentication. S1’s two added summary verbs correspond to operations in the PR. Existing negative and exact-digest tests should not be represented as failures on a correct head implementation.

## Verification and filing notes

I applied the R1 patch with zero fuzz. The code graph served another project and reported 30 stale files, so the file snapshots are the basis of all code rulings. I regenerated the OpenAPI contract with cmapi’s offline reference renderer, the portal schema with the locked openapi-typescript 7.13.0 generator, and docs/04 from the regenerated contract. No database, cluster, deployment command, test suite, sysctl, git command or network write was used.

An optional offline npm clean install was refused by npm’s package/lock consistency check. I stopped that installation line. Type generation used an already installed copy with the identical lockfile. Some exploratory path lookups returned “No such file” or an unmatched shell pattern. Those paths were not inputs to verification.

The appendix contains the full implementation and regression code, including the migration, public contract, portal type changes and examples. The directory diff includes every changed physical file. The bundled symlink `examples/src/cmapi` points back to `cmapi/src/cmapi` in both trees. Its duplicate traversal would apply the same hunks twice, so the patch contains each target once. The final patch applied with zero fuzz to a fresh head copy, and the resulting directory compared equal to r2 across all 36 changed files. All changed Python sources parsed. These checks are independent of runtime behavior. The coordinator still needs the PostgreSQL migration and concurrency run, service suite, and deployment checks for Secret rotation, field ownership and pod convergence. A historical R1 test log is not an R2 test result.

## Full code against head


````diff
diff -ruN head/cmapi/contract/openapi.json r2/cmapi/contract/openapi.json
--- head/cmapi/contract/openapi.json	2026-12-02 14:57:40
+++ r2/cmapi/contract/openapi.json	2026-12-02 16:07:01
@@ -8276,12 +8276,19 @@
             "type": "integer"
           },
           "current": {
-            "description": "Of those, the ones whose `cmapi.net/policy-digest` is the render's",
+            "anyOf": [
+              {
+                "type": "integer"
+              },
+              {
+                "type": "null"
+              }
+            ],
+            "description": "Live policies matching the rendered digest, or null when a render lacks a digest",
             "examples": [
               31
             ],
-            "title": "Current",
-            "type": "integer"
+            "title": "Current"
           },
           "differing": {
             "description": "Bundle policies whose digest on the cluster is not the render's (at most 20)",
@@ -8322,12 +8329,19 @@
             "type": "array"
           },
           "ready": {
-            "description": "Of those, the ones whose `status.conditionStatus.ready` is true",
+            "anyOf": [
+              {
+                "type": "integer"
+              },
+              {
+                "type": "null"
+              }
+            ],
+            "description": "The number reporting ready, or null while any live policy lacks readiness",
             "examples": [
               31
             ],
-            "title": "Ready",
-            "type": "integer"
+            "title": "Ready"
           }
         },
         "required": [
@@ -10067,7 +10081,7 @@
             "type": "object"
           },
           "othersWithinSeconds": {
-            "description": "This call reloads the process that answered it. Every other API and worker process reads the same files and reloads within this many seconds",
+            "description": "The local watch interval. Projection delay and running jobs can delay convergence.",
             "examples": [
               30
             ],
@@ -11003,16 +11017,23 @@
             "title": "Renderedhash"
           },
           "state": {
-            "description": "`current` when the two hashes are equal; `outdated` otherwise, which the tiers-rerender operation renders again",
-            "enum": [
-              "current",
-              "outdated"
+            "anyOf": [
+              {
+                "enum": [
+                  "current",
+                  "outdated"
+                ],
+                "type": "string"
+              },
+              {
+                "type": "null"
+              }
             ],
+            "description": "The observed quota compared with the offered tier. Null until the quota is listed or when there is no applicable quota or offered tier to compare.",
             "examples": [
               "current"
             ],
-            "title": "State",
-            "type": "string"
+            "title": "State"
           },
           "team": {
             "anyOf": [
@@ -11385,6 +11406,11 @@
       }
     },
     "securitySchemes": {
+      "ArgoClusterBearer": {
+        "description": "The token of the sending cluster from cmapi-argocd-webhook",
+        "scheme": "bearer",
+        "type": "http"
+      },
       "keycloak": {
         "flows": {
           "authorizationCode": {
@@ -13240,7 +13266,7 @@
     },
     "/api/v1/admin/reload": {
       "post": {
-        "description": "Reads the instance's config files again and puts the new rules in place in this process, with no restart. Every file\nis checked together, as the start checks them, and the running configuration is replaced only when all pass: otherwise\n422 `config-invalid` names each problem, and nothing changes.\n\nA reload replaces approval-rules.yaml, tiers.yaml, expiration.yaml, authz-roles.yaml and adoption.yaml, and renders the\nKyverno bundle again from them. A change to any other file (instance.yaml, metadata-keys.yaml, plugins.yaml,\nclusters.yaml, integrations.yaml, capacity.yaml, analysis.yaml, placement.yaml) needs a restart: 409\n`reload-needs-restart` names it, and nothing changes.\n\nThe API process that answers reloads now; each other API and worker process reads the same mounted files every 30\nseconds and reloads them the same way, so the instance converges without a call reaching each pod. A request that is\nbeing planned keeps the rules it started with.\n\n**Requires** `admin:reload`.",
+        "description": "Reads the instance's config files again and puts the new rules in place in this process, with no restart. Every file\nis checked together, as the start checks them, and the running configuration is replaced only when all pass: otherwise\n422 `config-invalid` names each problem, and nothing changes.\n\nA reload replaces approval-rules.yaml, tiers.yaml, expiration.yaml, authz-roles.yaml and adoption.yaml, and renders the\nKyverno bundle again from them. A change to any other file (instance.yaml, metadata-keys.yaml, plugins.yaml,\nclusters.yaml, integrations.yaml, capacity.yaml, analysis.yaml, placement.yaml) needs a restart: 409\n`reload-needs-restart` names it, and nothing changes.\n\nThe API process that answers reloads now. Other processes poll their mounted files at 30-second intervals,\nand workers check between jobs. A request that is\nbeing planned keeps the rules it started with.\n\n**Requires** `admin:reload`.",
         "operationId": "admin_reload",
         "responses": {
           "200": {
@@ -15072,7 +15098,7 @@
     },
     "/api/v1/clusters/{cluster_id}/adoption:scan": {
       "post": {
-        "description": "Plans the adoption of each candidate of the cluster (`GET .../adoption/candidates`), or of the names in `namespaces`,\nas `POST .../namespaces/{ns}:adopt` plans one: the live objects as they are, under tier `custom`, with each difference\nfrom the rules as a finding. At most 25 in one call, by name; `notScanned` names the rest.\n\n`dryRun=true` is the default, so a scan opens nothing unless asked (docs/02, \"Adoption plugin\"): 200 with each plan's\nhash, findings and approval. `dryRun=false` opens one ordinary adoption request for each candidate whose plan passes,\neach approved by a person as any adoption is (no auto-approval covers one), and answers 202. A plan that is refused is\nlisted with its problem, and the others go on. Each request records the caller, and the scan is audited.\n\nIt needs adoption:write in the cluster's environment, an admin operation (#252); one adoption alone is `:adopt`, which\nneeds namespaces:write. The Idempotency-Key of `dryRun=false` covers the whole scan: the same key again returns each\nrequest it opened, and opens none twice.\n\n**Requires** `adoption:write`.",
+        "description": "Plans the adoption of each candidate of the cluster (`GET .../adoption/candidates`), or of the names in `namespaces`,\nas `POST .../namespaces/{ns}:adopt` plans one: the live objects as they are, under tier `custom`, with each difference\nfrom the rules as a finding. At most 25 in one call, by name; `notScanned` names the rest.\n\n`dryRun=true` is the default, so a scan opens nothing unless asked (docs/02, \"Adoption plugin\"): 200 with each plan's\nhash, findings and approval. `dryRun=false` opens one ordinary adoption request for each candidate whose plan passes,\nunder the ordinary adoption approval rules, and answers 202. A plan that is refused is\nlisted with its problem, and the others go on. Each request records the caller, and the scan is audited.\n\nIt needs adoption:write in the cluster's environment, an admin operation (#252); one adoption alone is `:adopt`, which\nneeds namespaces:write. For 24 hours the caller can retry the same cluster, namespace list and justification with\nthe same key. The original selection and completed items are retained, including refusals.\n\n**Requires** `adoption:write`.",
         "operationId": "adoption_scan",
         "parameters": [
           {
@@ -15349,6 +15375,27 @@
             },
             "description": "What the path names is not known.\n\nCodes: `cluster-not-found`."
           },
+          "409": {
+            "content": {
+              "application/problem+json": {
+                "examples": {
+                  "idempotency-replay": {
+                    "value": {
+                      "code": "idempotency-replay",
+                      "detail": "Idempotency-Key was used for a different request",
+                      "status": 409,
+                      "title": "idempotency replay",
+                      "type": "https://cmapi.ephico2real.com/problems/idempotency-replay"
+                    }
+                  }
+                },
+                "schema": {
+                  "$ref": "#/components/schemas/ProblemDetail"
+                }
+              }
+            },
+            "description": "It conflicts with the current state of the object, of an open request or of the Idempotency-Key.\n\nCodes: `idempotency-replay`."
+          },
           "413": {
             "content": {
               "application/problem+json": {
@@ -21307,7 +21354,7 @@
     },
     "/api/v1/clusters/{cluster_id}/namespaces/{ns}:adopt": {
       "post": {
-        "description": "Plans the adoption of a namespace that exists on the cluster and that cmapi does not manage, and submits it as a change\nrequest (plugin `adoption`, action `adopt`). The namespace must carry `cmapi.net/adopt: \"true\"`; any other is 409\n`namespace-not-adoptable`, whose `rule` says why.\n\ncmapi reads the live Namespace and each of its ResourceQuotas and LimitRanges, and writes them to the namespace's folder\nas they are: only what the API server sets is dropped, and each key under a skip prefix of adoption.yaml only when that\nchanges nothing on the cluster. It adds its own system keys and the tier `custom`; each ResourceQuota and LimitRange keeps\nits name, in its own file. Each difference from the instance's rules is a finding of the plan, never a change: a wrong or\nmissing key, a value beyond the custom bounds, a policy failure that the namespace already holds (`policy-ratcheted`).\n\n`labels` and `annotations` add keys that the namespace lacks (#739), so a team can supply the required metadata with the\nadoption: the candidates list and the plan's `adoption.missingKeys` name them. Each is checked as a change request checks\na key it adds: by its rule, and a key that cmapi fills in or that starts the name only with its one `value`. A key the\nnamespace already has is 422 `adoption-key-held`. Each key added is written to `namespace.yaml`, listed in `metadataDiff`\nand `adoption.supplied`, and a required one drops its `missing-required-key` finding. Leave both out to add nothing.\n\nThe request needs one approver of approver-platform, and one more when the plan has findings; no automatic approval covers\nit. After approval the bot opens the pull request. cmapi reads the objects again before it pushes the branch and in the pull\nrequest's check: a change since the plan fails the request (`adoption-plan-stale`), and the label removed cancels it.\n\n`dryRun=true` answers 200 with the plan, its files, findings and approval, and opens no request.\n\n**Requires** `namespaces:write`.",
+        "description": "Plans the adoption of a namespace that exists on the cluster and that cmapi does not manage, and submits it as a change\nrequest (plugin `adoption`, action `adopt`). The namespace must carry `cmapi.net/adopt: \"true\"`; any other is 409\n`namespace-not-adoptable`, whose `rule` says why.\n\ncmapi reads the live Namespace and each of its ResourceQuotas and LimitRanges, and writes them to the namespace's folder\nas they are: only what the API server sets is dropped, and each key under a skip prefix of adoption.yaml only when that\nchanges nothing on the cluster. It adds its own system keys and the tier `custom`; each ResourceQuota and LimitRange keeps\nits name, in its own file. Each difference from the instance's rules is a finding of the plan, never a change: a wrong or\nmissing key, a value beyond the custom bounds, a policy failure that the namespace already holds (`policy-ratcheted`).\n\n`labels` and `annotations` add keys that the namespace lacks (#739), so a team can supply the required metadata with the\nadoption: the candidates list and the plan's `adoption.missingKeys` name them. Each is checked as a change request checks\na key it adds: by its rule, and a key that cmapi fills in or that starts the name only with its one `value`. A key the\nnamespace already has is 422 `adoption-key-held`. Each key added is written to `namespace.yaml`, listed in `metadataDiff`\nand `adoption.supplied`, and a required one drops its `missing-required-key` finding. Leave both out to add nothing.\n\nThe request normally needs one approver of approver-platform, and one more when the plan has findings. Only an\nautomatic approval policy that explicitly matches adoption can approve it. After approval the bot opens the pull request. cmapi reads the objects again before it pushes the branch and in the pull\nrequest's check: a change since the plan fails the request (`adoption-plan-stale`), and the label removed cancels it.\n\n`dryRun=true` answers 200 with the plan, its files, findings and approval, and opens no request.\n\n**Requires** `namespaces:write`.",
         "operationId": "adoption_adopt",
         "parameters": [
           {
@@ -33512,6 +33559,16 @@
             "content": {
               "application/problem+json": {
                 "examples": {
+                  "cluster-unreachable": {
+                    "value": {
+                      "code": "cluster-unreachable",
+                      "detail": "CRC did not answer",
+                      "retryAfter": 30,
+                      "status": 503,
+                      "title": "cluster unreachable",
+                      "type": "https://cmapi.ephico2real.com/problems/cluster-unreachable"
+                    }
+                  },
                   "idp-unavailable": {
                     "value": {
                       "code": "idp-unavailable",
@@ -33528,7 +33585,7 @@
                 }
               }
             },
-            "description": "A service that cmapi depends on is not answering. Try again later; `retryAfter`, when present, says when.\n\nCodes: `idp-unavailable`.",
+            "description": "A service that cmapi depends on is not answering. Try again later; `retryAfter`, when present, says when.\n\nCodes: `cluster-unreachable`, `idp-unavailable`.",
             "headers": {
               "Retry-After": {
                 "description": "The seconds to wait before the next call: the same number as `retryAfter`.",
@@ -33603,29 +33660,6 @@
       "post": {
         "description": "A cluster's Argo CD Notifications calls this when an Application syncs; no person calls it. It needs no person's token:\nthe cluster's own bearer token, from Secret `cmapi-argocd-webhook` (one key per cluster ID), says that the cluster's Argo CD\nsent it, and is checked before the body is read. A missing or unknown token is 401 `webhook-token-invalid`, and so is a\nbody whose `clusterId` is not the token's cluster. With no token in the Secret, or none mounted, the receiver is off: 404\n`webhook-not-configured`.\n\nA notification never changes a request. It moves the waiting read of each merged request (and each one awaiting its\nprune) that the notified Application delivers to now, and the worker reads the cluster as it does on every poll, so\npolling stays the fallback. A notification is identified by the SHA-256 of its body: the same body again, as Argo CD's\nretry sends it, is answered 200 `duplicate` and does nothing. docs/13, \"Argo CD Notifications\", has the service, the\ntrigger and the template.",
         "operationId": "core_argocd_webhook",
-        "parameters": [
-          {
-            "description": "`Bearer ` and the cluster's token from Secret cmapi-argocd-webhook, which the cluster's argocd-notifications-secret holds. Required: without it, or with another value, the answer is 401 `webhook-token-invalid`.",
-            "in": "header",
-            "name": "Authorization",
-            "required": false,
-            "schema": {
-              "anyOf": [
-                {
-                  "type": "string"
-                },
-                {
-                  "type": "null"
-                }
-              ],
-              "description": "`Bearer ` and the cluster's token from Secret cmapi-argocd-webhook, which the cluster's argocd-notifications-secret holds. Required: without it, or with another value, the answer is 401 `webhook-token-invalid`.",
-              "examples": [
-                "Bearer 3q2+7w..."
-              ],
-              "title": "Authorization"
-            }
-          }
-        ],
         "requestBody": {
           "content": {
             "application/json": {
@@ -33768,18 +33802,56 @@
               }
             },
             "description": "The request breaks a rule. `code` says which; a policy refusal lists each item in `errors`.\n\nCodes: `validation-failed`."
+          },
+          "429": {
+            "content": {
+              "application/problem+json": {
+                "examples": {
+                  "rate-limited": {
+                    "value": {
+                      "code": "rate-limited",
+                      "detail": "Too many write calls by this caller; try again in 2 s",
+                      "retryAfter": 2,
+                      "status": 429,
+                      "title": "rate limited",
+                      "type": "https://cmapi.ephico2real.com/problems/rate-limited"
+                    }
+                  }
+                },
+                "schema": {
+                  "$ref": "#/components/schemas/ProblemDetail"
+                }
+              }
+            },
+            "description": "Too many calls by this caller in the bucket that `x-cmapi-rate-limit` names, or too many new requests for the team. Wait for the seconds in `Retry-After`, which `retryAfter` repeats. Nothing was done.\n\nCodes: `rate-limited`.",
+            "headers": {
+              "Retry-After": {
+                "description": "The seconds to wait before the next call: the same number as `retryAfter`.",
+                "required": true,
+                "schema": {
+                  "minimum": 1,
+                  "type": "integer"
+                }
+              }
+            }
           }
         },
+        "security": [
+          {
+            "ArgoClusterBearer": []
+          }
+        ],
         "summary": "Receive a notification of a cluster's Argo CD",
         "tags": [
           "core"
         ],
         "x-cmapi-plugin": "core",
+        "x-cmapi-rate-limit": "write",
         "x-codeSamples": [
           {
             "label": "curl",
             "lang": "Shell",
-            "source": "curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/webhooks/argocd -H 'Content-Type: application/json' -d '{\"application\": \"cluster-configs-crc\", \"clusterId\": \"CRC\", \"finishedAt\": \"2026-12-02T10:00:00Z\", \"healthStatus\": \"Healthy\", \"phase\": \"Succeeded\", \"revision\": \"0a1b2c3d4e5f60718293a4b5c6d7e8f901234567\", \"syncStatus\": \"Synced\"}'"
+            "source": "curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/webhooks/argocd -H @\"$CMAPI_ARGOCD_HEADER_FILE\" -H 'Content-Type: application/json' -d '{\"application\": \"cluster-configs-crc\", \"clusterId\": \"CRC\", \"finishedAt\": \"2026-12-02T10:00:00Z\", \"healthStatus\": \"Healthy\", \"phase\": \"Succeeded\", \"revision\": \"0a1b2c3d4e5f60718293a4b5c6d7e8f901234567\", \"syncStatus\": \"Synced\"}'"
           }
         ],
         "x-plugin-version": "0.2.0"
diff -ruN head/cmapi/src/cmapi/core/argocd_webhook.py r2/cmapi/src/cmapi/core/argocd_webhook.py
--- head/cmapi/src/cmapi/core/argocd_webhook.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/core/argocd_webhook.py	2026-12-02 15:59:39
@@ -79,20 +79,25 @@
     if tokens_dir is None:
         return out
     try:
-        entries = sorted(tokens_dir.iterdir())
+        projection = tokens_dir / "..data"
+        generation = projection.resolve(strict=True) if projection.is_symlink() else tokens_dir
+        entries = sorted(generation.iterdir())
     except OSError:
         return out
     for path in entries:
         if not valid_cluster_id(path.name):
             continue
         try:
-            if not path.is_file() or path.stat().st_size > TOKEN_MAX_BYTES:
-                continue
-            token = path.read_bytes().strip()
+            with path.open("rb") as stream:
+                data = stream.read(TOKEN_MAX_BYTES + 1)
+            token = data.strip() if len(data) <= TOKEN_MAX_BYTES else b""
         except OSError:
-            continue
+            return {}   # an incomplete set cannot establish uniqueness
         if token:
             out[path.name] = token
+    current = projection.resolve() if projection.is_symlink() else tokens_dir
+    if generation != current:
+        return {}
     return out
 
 
@@ -160,6 +165,8 @@
                for f, v in (("clusterId", cluster_id), ("application", application)) if not v]
     if missing:
         raise Problem(422, "validation-failed", "The notification does not name its cluster and Application", missing)
+    if payload["clusterId"] != cluster_id or payload["application"] != application:
+        raise Problem.unprocessable("validation-failed", "Invalid cluster or Application identifier")
     return Notification("sha256:" + hashlib.sha256(body).hexdigest(), cluster_id, application,
                         _text(payload.get("revision"), 64), _text(payload.get("phase"), 20),
                         _text(payload.get("syncStatus"), 20), _text(payload.get("healthStatus"), 20))
@@ -173,7 +180,7 @@
     reason: str
 
 
-def receive(s: Session, n: Notification, *, template: str) -> Receipt:
+def receive(s: Session, n: Notification, *, template: str | None) -> Receipt:
     """Record the delivery once, then move the waiting read of each request that the notified Application delivers to now, in
     the caller's one transaction. The insert comes first and takes the delivery's key, as the Git webhook's does
     (core/webhooks.py, receive): a second delivery of the same body waits for the first transaction and finds the row.
@@ -187,6 +194,10 @@
         first = s.get(WebhookDeliveryRow, (PROVIDER, n.delivery_id))
         return Receipt(n.delivery_id, "duplicate", (first.request_id,) if first and first.request_id else (),
                        "this notification was received before: nothing is done again")
+    if template is None:
+        reason = "this cluster does not use an Argo CD Application for delivery"
+        s.get(WebhookDeliveryRow, (PROVIDER, n.delivery_id)).reason = reason
+        return Receipt(n.delivery_id, "ignored", (), reason)
     # The row lock that :cancel and RequestRepo.move take, before the job's, as the Git webhook takes it (#783).
     rows = s.scalars(select(ChangeRequestRow).where(
         ChangeRequestRow.cluster_id == n.cluster_id, ChangeRequestRow.status.in_(list(WAITING)))
diff -ruN head/cmapi/src/cmapi/core/clients/policyreports.py r2/cmapi/src/cmapi/core/clients/policyreports.py
--- head/cmapi/src/cmapi/core/clients/policyreports.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/core/clients/policyreports.py	2026-12-02 16:03:28
@@ -226,8 +226,11 @@
         while not self._stop.is_set():
             self.probe()
             if self.installed:
-                if self.watch is None or self.watch.kinds != self._kinds():
-                    self._ensure_watch().start()
+                with self._lock:
+                    if self._stop.is_set():
+                        return
+                    if self.watch is None or self.watch.kinds != self._kinds():
+                        self._ensure_watch().start()
             elif self.installed is False:
                 self._drop_watch()
             self._stop.wait(self.PROBE_SECONDS)
@@ -237,14 +240,17 @@
         self._thread.start()
 
     def stop(self) -> None:
-        self._stop.set()
-        if self.watch is not None:
-            self.watch.stop()
+        with self._lock:
+            self._stop.set()
+            watch = self.watch
+        if watch is not None:
+            watch.stop()
 
     # ---- reads
     def snapshot(self) -> Snapshot:
         with self._lock:
             installed, probe_error, watch = self.installed, self.probe_error, self.watch
+            policies_served = self.policies_served
         if not installed or watch is None:
             return Snapshot(installed, probe_error, False, [], False, None, [], None, 0)
         with watch._lock:
@@ -252,7 +258,7 @@
             forbidden = [k for k, st in states.items() if st.error_status == 403]
             listed = all(states[k].last_good is not None for k in REPORT_KINDS)
             reports = [v for k in REPORT_KINDS for v in states[k].items.values()]
-            policies = None
+            policies = {} if policies_served is False else None
             if "ValidatingPolicy" in states and states["ValidatingPolicy"].last_good is not None:
                 policies = {p.name: p for p in states["ValidatingPolicy"].items.values()}
         stale, as_of = watch.stale()
diff -ruN head/cmapi/src/cmapi/core/context.py r2/cmapi/src/cmapi/core/context.py
--- head/cmapi/src/cmapi/core/context.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/core/context.py	2026-12-02 16:01:39
@@ -25,7 +25,7 @@
 from cmapi.core.identity.directory import CachedDirectory, DirectoryUnavailable
 from cmapi.core.identity.keycloak_admin import KeycloakAdminDirectory, split_issuer
 from cmapi.core.listquery import Lister, Sorts, severity
-from cmapi.core.observability import AUTO_PAUSED, CONFIG_INFO, POLICY_MODE, VALIDATOR_WAIT
+from cmapi.core.observability import AUTO_PAUSED, POLICY_MODE, VALIDATOR_WAIT
 from cmapi.core.operations import Operations
 from cmapi.core.pipeline import Pipeline
 from cmapi.core.placement import PlacementSettings
@@ -38,15 +38,21 @@
 from cmapi.settings import Settings
 
 
+@dataclass(frozen=True)
+class Rules:
+    cfg: InstanceConfig
+    pipeline: Pipeline
+    bundle: PolicyBundle
+
+
 @dataclass
 class AppContext:
     settings: Settings
-    cfg: InstanceConfig
+    rules: Rules
     db: Database
     auth: Authenticator
     registry: ClusterRegistry
     git: HostGitProvider
-    pipeline: Pipeline
     directory: CachedDirectory | None
     lister: Lister
     delivery: DeliveryConfig
@@ -55,9 +61,9 @@
     capacity: CapacitySettings
     issuer: str
     audience: str
-    bundle: PolicyBundle | None = None                      # the policies of the bundle, by environment (#302)
     deliverer_factory: Callable[[str], Any] | None = None   # tests inject a fake cluster write client
     limiter: RateLimiter = field(default_factory=RateLimiter)   # instance.yaml http.rateLimits, this process's buckets (#689)
+    webhook_limiter: RateLimiter = field(default_factory=RateLimiter)
     usage: UsageSource = field(default_factory=NoUsage)         # capacity.yaml usage.source: live 14-day usage (#310)
     analysis: AnalysisSettings = field(default_factory=lambda: AnalysisSettings(None, set()))   # analysis.yaml thresholds
     placement: PlacementSettings = field(default_factory=lambda: PlacementSettings(None))   # placement.yaml (#21)
@@ -66,6 +72,18 @@
     operations: Operations = field(default_factory=lambda: Operations.from_integrations(None))
     reloader: Any = None                # core/reload.py Reloader: POST /admin/reload and the watch of the config files
 
+    @property
+    def cfg(self) -> InstanceConfig:
+        return self.rules.cfg
+
+    @property
+    def pipeline(self) -> Pipeline:
+        return self.rules.pipeline
+
+    @property
+    def bundle(self) -> PolicyBundle:
+        return self.rules.bundle
+
     def auto_paused(self, session: Any = None) -> bool:
         """Whether an admin paused auto-approval. With `session`, read in the caller's transaction: pipeline.submit holds a
         pooled connection and the day's advisory lock, and the submits queued behind that lock each hold one, so a second
@@ -118,9 +136,17 @@
 
 
 def build_context(settings: Settings, *, start_registry: bool = True, import_source: ImportSource | None = None) -> AppContext:
-    from cmapi.core.reload import Reloader, file_hashes
-    loaded = file_hashes(settings.config_dir, settings.metadata_keys_path)      # before the load: core/reload.py, Reloader
-    cfg = load_instance(settings.config_dir, settings.metadata_keys_path)
+    from cmapi.core.reload import Reloader, config_snapshot, publish_config_hash
+
+    with config_snapshot(settings.config_dir, settings.metadata_keys_path) as (directory, hashes):
+        ctx = _build_context(settings, directory, start_registry, import_source)
+    ctx.reloader = Reloader(ctx, hashes)
+    publish_config_hash(hashes)
+    return ctx
+
+
+def _build_context(settings: Settings, config_dir: Path, start_registry: bool, import_source: ImportSource | None) -> AppContext:
+    cfg = load_instance(config_dir, config_dir / "metadata-keys.yaml")
     inst = cfg.raw_instance["instance"]
     ident = inst.get("identity") or {}
     has_directory = ident.get("directory", "keycloak") == "keycloak" and bool(settings.directory_client_secret)
@@ -137,7 +163,6 @@
     auth = Authenticator(issuer, audience, Jwks(issuer, jwks_url, verify=settings.verify, store=DbKeyStore(db)),
                          leeway=settings.oidc_leeway_seconds,
                          legacy_token_type=bool(inst["auth"].get("acceptLegacyTokenType", False)))
-    CONFIG_INFO.labels("|".join(f"{k}={v}" for k, v in sorted(cfg.hashes.items()))[:200]).set(1)
 
     # The Kyverno bundle from this instance's own configuration (#212), so plan time always checks what it configures, and
     # the Policies tab reads each cluster's reports against the same policies (#302).
@@ -151,20 +176,24 @@
         env = st.environment
         if env is None or cfg.policy.mode_for(env) == "off":
             return None
-        current = running[0].bundle if running and running[0].bundle else policy_bundle
+        current = running[0].bundle if running else policy_bundle
         return ReportCache(client, current.for_environment(env), max_rows=cfg.policy.max_results_per_cluster)
 
-    capacity_cfg = _yaml(settings.config_dir / "capacity.yaml")
+    def reports_changed(st: ClusterState) -> bool:
+        current = running[0].bundle if running else policy_bundle
+        return st.reports is not None and st.reports.bundle.keys() != current.for_environment(st.environment).keys()
+
+    capacity_cfg = _yaml(config_dir / "capacity.yaml")
     capacity_settings = CapacitySettings(capacity_cfg)
-    analysis = AnalysisSettings(_yaml(settings.config_dir / "analysis.yaml"), cfg.allowed_environments)
-    placement = PlacementSettings(_yaml(settings.config_dir / "placement.yaml"))
+    analysis = AnalysisSettings(_yaml(config_dir / "analysis.yaml"), cfg.allowed_environments)
+    placement = PlacementSettings(_yaml(config_dir / "placement.yaml"))
 
     def nodes_for(st: ClusterState, client: KubeClient) -> NodeCache:
         """The nodes of every connected cluster, for its allocatable (#302): a cluster without the grant answers 403, which
         is the node part's `forbidden` state, and the commitment against a simulated size is still known."""
         return NodeCache(client, capacity_settings.count_taints)
 
-    policies = load_policies(settings.config_dir / "clusters.yaml", cfg.allowed_environments, cfg.cluster_tokens)
+    policies = load_policies(config_dir / "clusters.yaml", cfg.allowed_environments, cfg.cluster_tokens)
     if import_source is None:
         if settings.imports_dir:
             import_source = DirImportSource(settings.imports_dir)
@@ -175,7 +204,7 @@
     # CMAPI_CA_BUNDLE is Keycloak's trust (and Git's default) and no longer a cluster's.
     registry = ClusterRegistry(policies, import_source, trusted_ca_file=settings.trusted_ca_file,
                                insecure_environments=cfg.cluster_tls.insecure_environments,
-                               start_caches=start_registry, reports_factory=reports_for,
+                               start_caches=start_registry, reports_factory=reports_for, reports_changed=reports_changed,
                                # Only the API reads allocatable (GET /api/v1/capacity): the worker opens no Node watch.
                                nodes_factory=nodes_for if settings.component == "api" else None,
                                # With live usage, each import check names a missing grant of the reader's for it (#724).
@@ -210,21 +239,21 @@
                                                            settings.directory_client_secret,
                                                            _http_for_directory(settings.verify)),
                                     ttl_seconds=int(ident.get("cacheSeconds", 900)))
-    integrations = _yaml(settings.config_dir / "integrations.yaml")
-    ctx = AppContext(settings=settings, cfg=cfg, db=db, auth=auth, registry=registry, git=git,
-                     pipeline=None, directory=directory,  # type: ignore[arg-type]
+    integrations = _yaml(config_dir / "integrations.yaml")
+    reserved = (inst.get("namespaces") or {}).get("reservedPatterns") or []
+    pipeline = Pipeline(cfg, registry, git, validator, capacity, directory, reserved,
+                        auto_paused=lambda session=None: ctx.auto_paused(session), usage=usage)
+    ctx = AppContext(settings=settings, rules=Rules(cfg, pipeline, policy_bundle), db=db, auth=auth, registry=registry, git=git,
+                     directory=directory,
                      lister=Lister(settings.cursor_key.encode() or b"unset-cursor-key",
                                    Sorts({"used": lambda r: r["used"], "severity": lambda r: severity(r["used"], r.get("verdict")),
                                           "newest": lambda r: r.get("_created", 0.0)})),
                      delivery=DeliveryConfig.from_integrations(integrations), integrations=integrations,
-                     capacity_cfg=capacity_cfg, capacity=capacity_settings, issuer=issuer, audience=audience, bundle=policy_bundle,
-                     limiter=RateLimiter(limits=dict(cfg.rate_limits)), usage=usage, analysis=analysis,
+                     capacity_cfg=capacity_cfg, capacity=capacity_settings, issuer=issuer, audience=audience,
+                     limiter=RateLimiter(limits=dict(cfg.rate_limits)),
+                     webhook_limiter=RateLimiter(limits=dict(cfg.rate_limits)), usage=usage, analysis=analysis,
                      placement=placement, operations=Operations.from_integrations(integrations))
-    reserved = (inst.get("namespaces") or {}).get("reservedPatterns") or []
-    ctx.pipeline = Pipeline(cfg, registry, git, validator, capacity, directory, reserved, auto_paused=ctx.auto_paused,
-                            usage=usage)
     running.append(ctx)
-    ctx.reloader = Reloader(ctx, loaded)
     return ctx
 
 
@@ -240,23 +269,21 @@
                         policy=cfg.policy, environments=cfg.allowed_environments, bundle=bundle, slots=slots)
 
 
-def replace_rules(ctx: AppContext) -> None:
+def build_rules(ctx: AppContext, config_dir: Path) -> Rules:
     """core/reload.py's swap: load every file and check it as the start does, then put the new rules in place of the running
     ones. Raises ConfigError and changes nothing when a file is not valid. Only the files that core/reload.py reloads may
     differ from the start's (it refuses the others first), so what instance.yaml configures (the Git host, the sign-in, the
     policy engine, the clusters) is the start's and is kept.
 
-    The new pipeline carries its own config, the validator its own bundle, and each is put in place by one assignment: a
-    request that runs across the swap plans with one whole set, the old or the new. The validator's slots are the running
+    The pipeline, validator and bundle are built before publishing one Rules reference. The cached request dependency
+    keeps that generation through authorization and submission. The validator's slots are the running
     ones, so its bound per pod holds across a reload (#708)."""
     settings = ctx.settings
-    cfg = load_instance(settings.config_dir, settings.metadata_keys_path)          # ConfigError: nothing replaced
+    cfg = load_instance(config_dir, config_dir / "metadata-keys.yaml")          # ConfigError: nothing replaced
     bundle = _render(cfg)
     old = ctx.pipeline
     validator = _validator(settings, cfg, bundle, getattr(old.validator, "slots", None))
     pipeline = Pipeline(cfg, old.registry, old.git, validator, old.capacity, old.directory, old.reserved,
                         auto_paused=ctx.auto_paused, usage=old.usage)
     policy_bundle = PolicyBundle(bundle, policies_dir=settings.policies_dir)
-    ctx.pipeline, ctx.bundle, ctx.cfg = pipeline, policy_bundle, cfg
-    CONFIG_INFO.clear()
-    CONFIG_INFO.labels("|".join(f"{k}={v}" for k, v in sorted(cfg.hashes.items()))[:200]).set(1)
+    return Rules(cfg, pipeline, policy_bundle)
diff -ruN head/cmapi/src/cmapi/core/db/__init__.py r2/cmapi/src/cmapi/core/db/__init__.py
--- head/cmapi/src/cmapi/core/db/__init__.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/core/db/__init__.py	2026-12-02 15:55:12
@@ -84,7 +84,7 @@
             return str(exc)
 
 
-REQUIRED_REVISION = "0015"    # the Git webhook records its deliveries in 0015's webhook_deliveries (#783); 0014: decisions (#780)
+REQUIRED_REVISION = "0016"    # adoption scan selections
 
 
 FUTURE_REVISION = re.compile(r"([0-9]{4})(?:_[a-z0-9_]+)?")   # the repository's convention: four digits, counting up
diff -ruN head/cmapi/src/cmapi/core/db/migrations/versions/0016_adoption_scans.py r2/cmapi/src/cmapi/core/db/migrations/versions/0016_adoption_scans.py
--- head/cmapi/src/cmapi/core/db/migrations/versions/0016_adoption_scans.py	1969-12-31 18:00:00
+++ r2/cmapi/src/cmapi/core/db/migrations/versions/0016_adoption_scans.py	2026-12-02 15:59:13
@@ -0,0 +1,29 @@
+"""Freeze the selection of a keyed adoption scan before its first child commits."""
+import sqlalchemy as sa
+from alembic import op
+from sqlalchemy.dialects.postgresql import JSONB
+
+revision = "0016"
+down_revision = "0015"
+branch_labels = None
+depends_on = None
+
+
+def upgrade() -> None:
+    op.create_table(
+        "adoption_scans",
+        sa.Column("caller", sa.String(100), primary_key=True),
+        sa.Column("key", sa.String(100), primary_key=True),
+        sa.Column("fingerprint", sa.String(64), nullable=False),
+        sa.Column("candidates", JSONB, nullable=False),
+        sa.Column("items", JSONB, nullable=False, server_default="{}"),
+        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
+    )
+    op.create_index("ix_adoption_scans_created_at", "adoption_scans", ["created_at"])
+
+
+def downgrade() -> None:
+    op.execute("LOCK TABLE adoption_scans IN ACCESS EXCLUSIVE MODE")
+    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM adoption_scans WHERE created_at >= now() - interval '24 hours')")):
+        raise RuntimeError("Wait until active adoption scan keys expire before downgrading")
+    op.drop_table("adoption_scans")
diff -ruN head/cmapi/src/cmapi/core/db/models.py r2/cmapi/src/cmapi/core/db/models.py
--- head/cmapi/src/cmapi/core/db/models.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/core/db/models.py	2026-12-02 15:59:13
@@ -120,6 +120,16 @@
     created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
 
 
+class AdoptionScanRow(Base):
+    __tablename__ = "adoption_scans"
+    caller: Mapped[str] = mapped_column(String(100), primary_key=True)
+    key: Mapped[str] = mapped_column(String(100), primary_key=True)
+    fingerprint: Mapped[str] = mapped_column(String(64))
+    candidates: Mapped[list[str]] = mapped_column(JSONB)
+    items: Mapped[dict] = mapped_column(JSONB, server_default="{}")
+    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
+
+
 class AuditEventRow(Base):
     __tablename__ = "audit_events"
     id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
diff -ruN head/cmapi/src/cmapi/core/docs.py r2/cmapi/src/cmapi/core/docs.py
--- head/cmapi/src/cmapi/core/docs.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/core/docs.py	2026-12-02 16:01:39
@@ -578,7 +578,9 @@
 def sample_request(method: str, path: str, op: dict[str, Any], components: dict[str, Any], base_url: str) -> dict[str, Any]:
     """The request a curl sample makes: method, url, headers and body, with each parameter at its documented example."""
     url, query, headers = path, [], []
-    if op.get("security"):
+    if op.get("security") == [{"ArgoClusterBearer": []}]:
+        headers.append(("Authorization", "Bearer $CMAPI_ARGOCD_TOKEN"))
+    elif op.get("security"):
         headers.append(("Authorization", "Bearer $TOKEN"))
     for p in op.get("parameters") or ():
         example = p["example"] if "example" in p else _example_of(p.get("schema") or {}, components)
@@ -623,6 +625,9 @@
         target = shlex.quote(url)
     parts = ["curl", "-X", request["method"], target]
     for name, value in request["headers"]:
+        if (name, value) == ("Authorization", "Bearer $CMAPI_ARGOCD_TOKEN"):
+            parts += ["-H", '@"$CMAPI_ARGOCD_HEADER_FILE"']
+            continue
         header = f"{name}: {value}"
         parts += ["-H", f'"{header}"' if "$TOKEN" in value else shlex.quote(header)]
     if request["body"] is not None:
@@ -1023,7 +1028,7 @@
     The check is a dependency of the whole router (main.py, api_app), so the document's `security` says which operations."""
     for ops in spec["paths"].values():
         for op in ops.values():
-            if isinstance(op, dict) and op.get("security"):
+            if isinstance(op, dict) and op.get("security") and op["security"] != [{"ArgoClusterBearer": []}]:
                 add_problem(op, "unauthenticated")
                 add_problem(op, "idp-unavailable")
 
diff -ruN head/cmapi/src/cmapi/core/models.py r2/cmapi/src/cmapi/core/models.py
--- head/cmapi/src/cmapi/core/models.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/core/models.py	2026-12-02 16:06:57
@@ -882,8 +882,8 @@
 class PolicyBundleView(Api):
     expected: int = Field(description="The policies of the bundle for the cluster's environment", examples=[31])
     live: int = Field(description="Of those, the ones on the cluster", examples=[31])
-    current: int = Field(description="Of those, the ones whose `cmapi.net/policy-digest` is the render's", examples=[31])
-    ready: int = Field(description="Of those, the ones whose `status.conditionStatus.ready` is true", examples=[31])
+    current: int | None = Field(description="Live policies matching the rendered digest, or null when a render lacks a digest", examples=[31])
+    ready: int | None = Field(description="The number reporting ready, or null while any live policy lacks readiness", examples=[31])
     missing: list[str] = Field(description="Bundle policies that are not on the cluster (at most 20 names)", examples=[[]])
     differing: list[str] = Field(description="Bundle policies whose digest on the cluster is not the render's (at most 20)",
                                  examples=[[]])
@@ -1548,8 +1548,9 @@
                                       examples=["5e1f2a9c0b3d"])
     current_hash: str | None = Field(description="The hash of the tier in its environment now. Null when the environment no "
                                                  "longer offers the tier", examples=["5e1f2a9c0b3d"])
-    state: Literal["current", "outdated"] = Field(description="`current` when the two hashes are equal; `outdated` otherwise, "
-                                                              "which the tiers-rerender operation renders again", examples=["current"])
+    state: Literal["current", "outdated"] | None = Field(
+        description="The observed quota compared with the offered tier. Null until the quota is listed or when there "
+                    "is no applicable quota or offered tier to compare.", examples=["current"])
     open_request: str | None = Field(description="The open request that holds the namespace", examples=[None])
 
 
diff -ruN head/cmapi/src/cmapi/core/pipeline.py r2/cmapi/src/cmapi/core/pipeline.py
--- head/cmapi/src/cmapi/core/pipeline.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/core/pipeline.py	2026-12-02 15:55:12
@@ -768,15 +768,16 @@
         return out
 
     def plan_adoption(self, who: Identity, cluster_id: str, ns: str, *, own_application: str | None,
+                      permission: str = ADOPT_PERMISSION,
                       labels: Mapping[str, str] | None = None, annotations: Mapping[str, str] | None = None) -> Plan:
         try:
             return self._plan_adoption(who, cluster_id, ns, own_application=own_application, labels=labels,
-                                       annotations=annotations)
+                                       annotations=annotations, permission=permission)
         except Problem as exc:
             count_refusal(exc)
             raise
 
-    def _plan_adoption(self, who: Identity, cluster_id: str, ns: str, *, own_application: str | None,
+    def _plan_adoption(self, who: Identity, cluster_id: str, ns: str, *, permission: str, own_application: str | None,
                        labels: Mapping[str, str] | None = None, annotations: Mapping[str, str] | None = None) -> Plan:
         """The plan of one adoption: the live objects as they are (D3), cmapi's system keys (D4), tier custom (D5), one file
         for each object (D8), and each difference from the rules as a finding, never a change (D6, D17). The rendered
@@ -792,7 +793,7 @@
         st = self.registry.writable(cluster_id)
         env = st.policy.environment
         self.check_env_served(env)
-        self.cfg.roles.require(who, ADOPT_PERMISSION, env)
+        self.cfg.roles.require(who, permission, env)
         self.check_plugin_offered(ADOPTION_PLUGIN, env)
         if not is_label(ns):
             raise Problem(404, "object-not-found", f"{ns!r} is not a namespace name")
diff -ruN head/cmapi/src/cmapi/core/registry.py r2/cmapi/src/cmapi/core/registry.py
--- head/cmapi/src/cmapi/core/registry.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/core/registry.py	2026-12-02 16:01:07
@@ -538,7 +538,7 @@
                  client_factory: Callable[..., KubeClient] = KubeClient, start_caches: bool = True,
                  reports_factory: Callable[[ClusterState, KubeClient], ReportCache | None] | None = None,
                  nodes_factory: Callable[[ClusterState, KubeClient], NodeCache | None] | None = None,
-                 usage_grants: bool = False):
+                 usage_grants: bool = False, reports_changed: Callable[[ClusterState], bool] | None = None):
         self.policies = dict(policies)
         self.source, self.relist_seconds = source, relist_seconds
         # CMAPI_TRUSTED_CA_FILE's value for the trusted mode (None reads the variable at each check), and the environments
@@ -547,6 +547,7 @@
         self.client_factory, self.start_caches = client_factory, start_caches
         # None, or None from the factory: no report cache for that cluster (engine none, or its environment's mode off).
         self.reports_factory = reports_factory
+        self.reports_changed = reports_changed
         # None, or None from the factory: no node cache for that cluster, so its allocatable is not known.
         self.nodes_factory = nodes_factory
         # True when the instance reads usage from each cluster's Thanos Querier (capacity.yaml usage.source thanos, #724):
@@ -661,6 +662,16 @@
                         st.nodes.start()
                 self._fingerprints[cluster_id] = fp
                 adopted = True
+            elif self.reports_changed and self.reports_factory and self.reports_changed(st):
+                # A rules reload can add/remove generated policy names. Reduced reports
+                # discarded rows outside the old bundle, so relist with a fresh watch.
+                replacement = self.reports_factory(st, st.client)
+                if replacement is not None and st.reports is not None:
+                    if self.start_caches:
+                        replacement.start()
+                    previous = st.reports
+                    st.reports = replacement
+                    previous.stop()
             # Cache setup can still fail after the probe. Publish only the completed check.
             return self._set(st, "connected", usage, version, secret, trust, probed=True, usage=usage)
         except Exception as exc:                           # the remote check ran, even if cache setup then failed
diff -ruN head/cmapi/src/cmapi/core/reload.py r2/cmapi/src/cmapi/core/reload.py
--- head/cmapi/src/cmapi/core/reload.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/core/reload.py	2026-12-02 16:04:34
@@ -29,13 +29,19 @@
 from __future__ import annotations
 
 import hashlib
+import json
 import threading
+from contextlib import contextmanager
+from tempfile import TemporaryDirectory
 from dataclasses import dataclass, field
 from pathlib import Path
-from typing import TYPE_CHECKING, Any
+from typing import TYPE_CHECKING, Iterator
 
+import yaml
+
 from cmapi.core.configfile import ConfigError
-from cmapi.core.observability import CONFIG_RELOAD_FAILED, log
+from cmapi.core.policygen import PolicyGenError
+from cmapi.core.observability import CONFIG_INFO, CONFIG_RELOAD_FAILED, log
 
 if TYPE_CHECKING:
     from cmapi.core.context import AppContext
@@ -61,10 +67,48 @@
     return out
 
 
+def publish_config_hash(hashes: dict[str, str | None]) -> None:
+    digest = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
+    CONFIG_INFO.clear()
+    CONFIG_INFO.labels(digest).set(1)
+
+
+class CollectionChanged(ConfigError):
+    """The reader crossed a filesystem update and should try again on its next pass."""
+
+
+@contextmanager
+def config_snapshot(config_dir: Path, metadata_keys: Path) -> Iterator[tuple[Path, dict[str, str | None]]]:
+    """Hash and load the same private copy. Pin Kubernetes' projected directory during collection."""
+    projected = config_dir / "..data"
+    source = projected.resolve() if projected.is_symlink() else config_dir
+    with TemporaryDirectory(prefix="cmapi-config-") as tmp:
+        directory = Path(tmp)
+        hashes: dict[str, str | None] = {}
+        for name in (*RELOADED, *RESTART):
+            path = metadata_keys if name == "metadata-keys.yaml" else config_dir / name
+            if path.parent == config_dir:
+                path = source / path.name
+            try:
+                data = path.read_bytes()
+            except FileNotFoundError:
+                hashes[name] = None
+                continue
+            except OSError as exc:
+                raise ConfigError([f"{name}: cannot read configuration ({type(exc).__name__})"]) from None
+            hashes[name] = hashlib.sha256(data).hexdigest()[:16]
+            (directory / name).write_bytes(data)
+        current = projected.resolve() if projected.is_symlink() else config_dir
+        if current != source or hashes != file_hashes(config_dir, metadata_keys):
+            raise CollectionChanged(["config: files changed while being collected, retry the reload"])
+        yield directory, hashes
+
+
 class ReloadRefused(Exception):
     """The files cannot be reloaded: `problems` (not valid) or `restart` (a file that needs a restart changed)."""
 
-    def __init__(self, *, problems: list[str] | None = None, restart: list[str] | None = None):
+    def __init__(self, *, problems: list[str] | None = None, restart: list[str] | None = None, retry: bool = False):
+        self.retry = retry
         self.problems, self.restart = problems or [], restart or []
         super().__init__("; ".join(self.problems) or f"restart needed for {', '.join(self.restart)}")
 
@@ -90,8 +134,7 @@
     last refused set of hashes, so a watch logs a refusal once and not every WATCH_SECONDS."""
 
     def __init__(self, ctx: "AppContext", running: dict[str, str | None]):
-        """`running`: the files' hashes read before the running configuration was loaded from them. Read before, so a file
-        that changes while it loads differs from them, and the next watch reloads it, never the reverse."""
+        """Content hashes of the same snapshot that supplied the running adapters and rules."""
         self.ctx = ctx
         self.lock = threading.Lock()
         self.running = running
@@ -108,19 +151,32 @@
             if not changed:
                 self._cleared()
                 return ReloadResult("unchanged", [], now)
-            restart = [n for n in changed if n in RESTART]
             try:
-                if restart:
-                    raise ReloadRefused(restart=restart)
-                from cmapi.core.context import replace_rules     # the context module imports this one
+                from cmapi.core.context import build_rules
                 try:
-                    replace_rules(self.ctx)
+                    with config_snapshot(s.config_dir, s.metadata_keys_path) as (directory, now):
+                        changed = sorted(n for n in now if now[n] != self.running.get(n))
+                        restart = [n for n in changed if n in RESTART]
+                        if restart:
+                            raise ReloadRefused(restart=restart)
+                        if not changed:
+                            self._cleared()
+                            return ReloadResult("unchanged", [], now)
+                        rules = build_rules(self.ctx, directory)
                 except ConfigError as exc:
-                    raise ReloadRefused(problems=list(exc.problems)) from None
+                    raise ReloadRefused(problems=list(exc.problems), retry=isinstance(exc, CollectionChanged)) from None
+                except FileNotFoundError as exc:
+                    raise ReloadRefused(problems=[f"{Path(exc.filename).name}: required file missing"]) from None
+                except PolicyGenError as exc:
+                    raise ReloadRefused(problems=[f"config: {exc}"]) from None
+                except (ValueError, TypeError, KeyError, AttributeError, yaml.YAMLError) as exc:
+                    raise ReloadRefused(problems=[f"config: invalid configuration ({type(exc).__name__})"]) from None
             except ReloadRefused as exc:
                 self._refused_with(now, exc, trigger)
                 raise
+            self.ctx.rules = rules
             self.running = now
+            publish_config_hash(now)
             self._cleared()
             log.info("config_reloaded", trigger=trigger, changed=changed, hashes={n: now[n] for n in changed})
             return ReloadResult("reloaded", changed, now)
@@ -129,7 +185,7 @@
         """The watch's pass: reload when the files changed since the last load or refusal. A refusal is logged by reload."""
         s = self.ctx.settings
         now = file_hashes(s.config_dir, s.metadata_keys_path)
-        if now == self.running or now == self._refused:
+        if now == self._refused or (now == self.running and not self._failed_files):
             return
         try:
             self.reload(trigger="watch")
@@ -145,7 +201,7 @@
         self._failed_files = files
         if hashes != self._refused:
             log.warning("config_reload_refused", trigger=trigger, restart=exc.restart, problems=exc.problems[:20])
-        self._refused = hashes
+        self._refused = None if exc.retry else hashes
 
     def _cleared(self) -> None:
         for f in self._failed_files:
diff -ruN head/cmapi/src/cmapi/main.py r2/cmapi/src/cmapi/main.py
--- head/cmapi/src/cmapi/main.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/main.py	2026-12-02 16:01:07
@@ -240,11 +240,20 @@
     public_url = cfg.raw_instance["instance"].get("publicUrl") or URL_VARIABLE
     problem_base = type_base(cfg.raw_instance["instance"])
 
+    schema_lock = threading.Lock()
+    expiration_hash = None
+
     def openapi() -> dict[str, Any]:
-        if app.openapi_schema is None:
-            app.openapi_schema = build_openapi(app, plugins, public_url, problem_base, cfg.metadata,
-                                               instance_facts(cfg, cluster_environments))
-        return app.openapi_schema
+        nonlocal expiration_hash
+        with schema_lock:
+            context = getattr(app.state, "ctx", None)
+            current = context.cfg if context else cfg
+            version = current.hashes.get("expiration.yaml")
+            if app.openapi_schema is None or version != expiration_hash:
+                app.openapi_schema = build_openapi(app, plugins, public_url, problem_base, current.metadata,
+                                                   instance_facts(current, cluster_environments))
+                expiration_hash = version
+            return app.openapi_schema
 
     app.openapi = openapi  # type: ignore[method-assign]
     return app, authed
@@ -476,15 +485,19 @@
         app.mount("/static/swagger", ConditionalStaticFiles(directory=str(swagger_dir)), name="swagger")
     if redoc_dir.exists():
         app.mount("/static/redoc", ConditionalStaticFiles(directory=str(redoc_dir)), name="redoc")
-    documents: dict[str, tuple[bytes, str]] = {}
+    documents: dict[str, tuple[dict, bytes, str]] = {}
+    document_lock = threading.Lock()
 
     def document(kind: str) -> tuple[bytes, str]:
         """The document's bytes and its strong ETag (RFC 9110, 8.8.3): a hash of exactly the bytes served."""
-        if kind not in documents:
+        with document_lock:
             spec = app.openapi()
-            body = (json.dumps(spec, separators=(",", ":")) if kind == "json" else yaml.safe_dump(spec, sort_keys=False)).encode()
-            documents[kind] = (body, etag_of(body))
-        return documents[kind]
+            previous = documents.get(kind)
+            if previous is None or previous[0] is not spec:
+                body = (json.dumps(spec, separators=(",", ":")) if kind == "json" else yaml.safe_dump(spec, sort_keys=False)).encode()
+                documents[kind] = (spec, body, etag_of(body))
+            _, body, etag = documents[kind]
+            return body, etag
 
     def serve(kind: str, media_type: str, request: Request) -> Response:
         body, etag = document(kind)
diff -ruN head/cmapi/src/cmapi/ops/__init__.py r2/cmapi/src/cmapi/ops/__init__.py
--- head/cmapi/src/cmapi/ops/__init__.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/ops/__init__.py	2026-12-02 16:06:57
@@ -87,6 +87,9 @@
         if st.status != "connected" or cache is None:
             unread.append(f"{cid} is {st.status}")
             continue
+        if any(cache.state[kind].last_good is None for kind in ("Namespace", "ResourceQuota")):
+            unread.append(f"{cid} has not listed its namespaces and quotas")
+            continue
         clusters.append(cid)
         quotas: dict[str, list[dict[str, Any]]] = {}
         for q in cache.all("ResourceQuota"):
diff -ruN head/cmapi/src/cmapi/plugins/adoption/router.py r2/cmapi/src/cmapi/plugins/adoption/router.py
--- head/cmapi/src/cmapi/plugins/adoption/router.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/plugins/adoption/router.py	2026-12-02 16:01:07
@@ -14,27 +14,31 @@
 from __future__ import annotations
 
 import hashlib
+from contextlib import ExitStack
 from dataclasses import replace
 from typing import Annotated, Any
 
 from fastapi import Depends, Query
 from fastapi.responses import JSONResponse
+from sqlalchemy import delete, func, text
+from sqlalchemy.dialects.postgresql import insert
 
 from cmapi import __version__
 from cmapi.core.adoption import ADOPT_PERMISSION, Standing, standing
 from cmapi.core.clients.kube import BadResponse, ClusterUnreachable, KubeError
 from cmapi.core.context import AppContext
-from cmapi.core.db.repo import AuditRepo
+from cmapi.core.db.models import AdoptionScanRow
+from cmapi.core.db.repo import IDEMPOTENCY_HOURS, AuditRepo, RequestRepo, fingerprint
 from cmapi.core.docs import DocumentedRouter
 from cmapi.core.errors import Problem
 from cmapi.core.git.base import GitUnavailable, IncompleteList
 from cmapi.core.identity.claims import Identity
 from cmapi.core.models import AdoptBody, AdoptionList, AdoptionScanBody, AdoptionScanView, ChangeRequest, PlanView
-from cmapi.core.pipeline import not_adoptable
 from cmapi.core.rejections import refusals
 from cmapi.core.sync import application_name
-from cmapi.plugins.namespaces.router import WRITE_PROBLEMS, _idem, _replay, _submit
-from cmapi.routers import ClusterId, DryRun, NamespaceName, ctx, idempotency_key, require
+from cmapi.core.tiers import TierError
+from cmapi.plugins.namespaces.router import WRITE_PROBLEMS, _idem, _record_submission, _replay, _submit
+from cmapi.routers import ClusterId, DryRun, NamespaceName, ctx, idempotency_key, require, team_request
 
 router = DocumentedRouter("adoption", prefix="/api/v1/clusters/{cluster_id}", version=__version__,
                           group="Namespaces and metadata",
@@ -52,13 +56,18 @@
     return application_name(c.delivery.argocd_root_application, cluster_id, ns)
 
 
-def _standings(c: AppContext, who: Identity, cluster_id: str, permission: str = ADOPT_PERMISSION) -> list[Standing]:
-    """Where each namespace of the cluster stands (D1), read now from the cluster, with the folders of Git."""
+def _authorized_environment(c: AppContext, who: Identity, cluster_id: str, permission: str) -> str:
     env = c.registry.get(cluster_id).environment
     if env is None:
         # No clusters.yaml entry, so no environment: RoleGrant.covers(None) would admit a grant limited to any environment.
         raise Problem.forbidden(f"{cluster_id} has no clusters.yaml entry, so no environment", code="environment-forbidden")
     c.cfg.roles.require(who, permission, env)
+    return env
+
+
+def _standings(c: AppContext, who: Identity, cluster_id: str, permission: str = ADOPT_PERMISSION) -> list[Standing]:
+    """Where each namespace of the cluster stands (D1), read now from the cluster, with the folders of Git."""
+    env = _authorized_environment(c, who, cluster_id, permission)
     client = c.registry.cache(cluster_id).client
     try:
         namespaces = client.list("Namespace")["items"]
@@ -141,8 +150,8 @@
     namespace already has is 422 `adoption-key-held`. Each key added is written to `namespace.yaml`, listed in `metadataDiff`
     and `adoption.supplied`, and a required one drops its `missing-required-key` finding. Leave both out to add nothing.
 
-    The request needs one approver of approver-platform, and one more when the plan has findings; no automatic approval covers
-    it. After approval the bot opens the pull request. cmapi reads the objects again before it pushes the branch and in the pull
+    The request normally needs one approver of approver-platform, and one more when the plan has findings. Only an
+    automatic approval policy that explicitly matches adoption can approve it. After approval the bot opens the pull request. cmapi reads the objects again before it pushes the branch and in the pull
     request's check: a change since the plan fails the request (`adoption-plan-stale`), and the label removed cancels it.
 
     `dryRun=true` answers 200 with the plan, its files, findings and approval, and opens no request."""
@@ -185,11 +194,31 @@
     return hashlib.sha256(f"adoption-scan\n{key}\n{ns}".encode()).hexdigest()
 
 
+def _scan_selection(c: AppContext, who: Identity, key: str, payload: dict, candidates: list[str] | None) -> AdoptionScanRow | None:
+    digest = fingerprint(payload)
+    with c.db.session() as session:
+        session.execute(delete(AdoptionScanRow).where(
+            AdoptionScanRow.created_at < func.now() - text(f"interval '{IDEMPOTENCY_HOURS} hours'")))
+        if candidates is not None:
+            inserted = session.scalar(insert(AdoptionScanRow).values(
+                caller=who.sub, key=key, fingerprint=digest, candidates=candidates
+            ).on_conflict_do_nothing().returning(AdoptionScanRow.key))
+            if inserted is not None:
+                AuditRepo(session).record(who, "adoption.scan.started", payload["cluster"],
+                                          {"candidates": len(candidates), "selected": candidates[:SCAN_MAX]})
+        selection = session.get(AdoptionScanRow, (who.sub, key))
+        if selection is None:
+            return None
+        if selection.fingerprint != digest:
+            raise Problem.conflict("idempotency-replay", "This key already identifies a different adoption scan")
+        return selection
+
+
 @router.write("/adoption:scan", summary="Scan a cluster's adoption candidates", permission=SCAN_PERMISSION,
               response_model=AdoptionScanView, dry_run_model=AdoptionScanView,
               returns="The adoption requests that the scan opened, one for each candidate whose plan passed, with each refusal.",
               problems=["cluster-not-found", "cluster-unreachable", "environment-forbidden", "git-unavailable",
-                        "idempotency-key-required", "validation-failed"])
+                        "idempotency-key-required", "idempotency-replay", "validation-failed"])
 def scan(cluster_id: ClusterId, body: AdoptionScanBody | None = None, dry_run: ScanDryRun = True,
          key: str | None = Depends(idempotency_key), who: Identity = Depends(require(SCAN_PERMISSION)),
          c: AppContext = Depends(ctx)):
@@ -199,26 +228,31 @@
 
     `dryRun=true` is the default, so a scan opens nothing unless asked (docs/02, "Adoption plugin"): 200 with each plan's
     hash, findings and approval. `dryRun=false` opens one ordinary adoption request for each candidate whose plan passes,
-    each approved by a person as any adoption is (no auto-approval covers one), and answers 202. A plan that is refused is
+    under the ordinary adoption approval rules, and answers 202. A plan that is refused is
     listed with its problem, and the others go on. Each request records the caller, and the scan is audited.
 
     It needs adoption:write in the cluster's environment, an admin operation (#252); one adoption alone is `:adopt`, which
-    needs namespaces:write. The Idempotency-Key of `dryRun=false` covers the whole scan: the same key again returns each
-    request it opened, and opens none twice."""
+    needs namespaces:write. For 24 hours the caller can retry the same cluster, namespace list and justification with
+    the same key. The original selection and completed items are retained, including refusals."""
     key = _idem(key, dry_run)
     names = body.namespaces if body and body.namespaces is not None else None
     justification = body.justification if body else None
-    standings = {s.name: s for s in _standings(c, who, cluster_id, SCAN_PERMISSION)}
-    candidates = sorted(n for n, s in standings.items() if s.state == "candidate") if names is None else sorted(set(names))
+    _authorized_environment(c, who, cluster_id, SCAN_PERMISSION)
+    payload = {"cluster": cluster_id, "namespaces": names, "justification": justification}
+    selection = _scan_selection(c, who, key, payload, None) if key else None
+    if selection is None:
+        if names is None:
+            standings = _standings(c, who, cluster_id, SCAN_PERMISSION)
+            candidates = sorted(s.name for s in standings if s.state == "candidate")
+        else:
+            candidates = sorted(set(names))
+        if key:
+            selection = _scan_selection(c, who, key, payload, candidates)
+            assert selection is not None
+    if selection is not None:
+        candidates = selection.candidates
     planned, rest = candidates[:SCAN_MAX], candidates[SCAN_MAX:]
-    items = []
-    for ns in planned:
-        where = standings.get(ns)
-        if where is None or where.state != "candidate":
-            items.append(_refused(ns, not_adoptable(ns, where) if where else
-                                  Problem(404, "object-not-found", f"{ns} is not a namespace of {cluster_id}")))
-            continue
-        items.append(_scan_one(c, who, cluster_id, ns, dry_run, key, justification))
+    items = [_scan_one(c, who, cluster_id, ns, selection, justification) for ns in planned]
     with c.db.session() as s:
         AuditRepo(s).record(who, "adoption.scan", cluster_id, {"dryRun": dry_run, "candidates": len(candidates),
                                                                "requested": [i["requestId"] for i in items if i["requestId"]]})
@@ -232,24 +266,67 @@
             "approval": None, "problem": {"code": p.code, "detail": p.detail}}
 
 
-def _scan_one(c: AppContext, who: Identity, cluster_id: str, ns: str, dry_run: bool, key: str | None,
+def _saved_item(session, row: AdoptionScanRow, ns: str) -> dict | None:
+    item = row.items.get(ns)
+    if item and item["requestId"]:
+        return {**item, "status": RequestRepo(session).get(item["requestId"]).status}
+    return item
+
+
+def _locked_scan(session, selection: AdoptionScanRow) -> AdoptionScanRow:
+    row = session.get(AdoptionScanRow, (selection.caller, selection.key), with_for_update=True)
+    if row is None or row.created_at != selection.created_at:
+        raise Problem.conflict("idempotency-replay", "The adoption scan key expired during this request")
+    return row
+
+
+def _scan_one(c: AppContext, who: Identity, cluster_id: str, ns: str, selection: AdoptionScanRow | None,
               justification: str | None) -> dict[str, Any]:
-    raw: dict[str, Any] = {"namespace": ns, "clusterId": cluster_id, "action": "adopt", "justification": justification}
-    ns_key = _scan_key(key, ns) if key else None
+    raw = {"namespace": ns, "clusterId": cluster_id, "action": "adopt", "justification": justification}
+    item = None
+    if selection is not None:
+        with c.db.session() as session:
+            saved = _saved_item(session, selection, ns)
+        if saved:
+            return saved
     try:
-        replay = _replay(c, who, ns_key, raw)
+        # A request submitted before migration 0016 only has its original derived key.
+        replay = _replay(c, who, _scan_key(selection.key, ns), raw) if selection else None
         if replay:
-            return {"namespace": ns, "outcome": "requested", "requestId": replay["requestId"], "status": replay["status"],
+            item = {"namespace": ns, "outcome": "requested", "requestId": replay["requestId"], "status": replay["status"],
                     "planHash": None, "findings": None, "approval": None, "problem": None}
-        with refusals(c, who, cluster_id, ns, "adopt", dry_run=dry_run, plugin="adoption"):
-            plan = c.pipeline.plan_adoption(who, cluster_id, ns, own_application=_own_application(c, cluster_id, ns),
-                                            labels=None, annotations=None)
-        view = plan.view()
-        summary = {"planHash": view["planHash"], "findings": len(view["findings"]), "approval": view["approval"]}
-        if dry_run:
-            return {"namespace": ns, "outcome": "planned", "requestId": None, "status": None, "problem": None, **summary}
-        request = _submit(c, who, plan, ns_key, raw, justification)
-        return {"namespace": ns, "outcome": "requested", "requestId": request["requestId"], "status": request["status"],
-                "problem": None, **summary}
+        else:
+            with refusals(c, who, cluster_id, ns, "adopt", dry_run=selection is None, plugin="adoption"):
+                try:
+                    plan = c.pipeline.plan_adoption(who, cluster_id, ns, own_application=_own_application(c, cluster_id, ns),
+                                                    labels=None, annotations=None, permission=SCAN_PERMISSION)
+                except TierError as exc:
+                    raise Problem.policy_violation(exc.detail, [{"code": exc.code, **exc.data}]) from exc
+            view = plan.view()
+            item = {"namespace": ns, "outcome": "planned", "requestId": None, "status": None, "problem": None,
+                    "planHash": view["planHash"], "findings": len(view["findings"]), "approval": view["approval"]}
+            if selection is None:
+                return item
+            # Planning takes no parent lock. Commit a child and its recorded answer together.
+            # Include the parent generation so a fresh scan after key expiry cannot replay its predecessor.
+            child_key = _scan_key(f"{selection.created_at.isoformat()}:{selection.key}", ns)
+            with ExitStack() as accounting, c.db.session() as session:
+                row = _locked_scan(session, selection)
+                saved = _saved_item(session, row, ns)
+                if saved:
+                    return saved
+                accounting.enter_context(team_request(c, who, plan.facts.get("team")))
+                request = _record_submission(session, c, who, plan, child_key, raw, justification)
+                item.update(outcome="requested", requestId=request["requestId"], status=request["status"])
+                row.items = {**row.items, ns: item}
+            return item
     except Problem as exc:
-        return _refused(ns, exc)
+        item = _refused(ns, exc)
+    if selection is not None:
+        with c.db.session() as session:
+            row = _locked_scan(session, selection)
+            saved = _saved_item(session, row, ns)
+            if saved:
+                return saved
+            row.items = {**row.items, ns: item}
+    return item
diff -ruN head/cmapi/src/cmapi/plugins/namespaces/router.py r2/cmapi/src/cmapi/plugins/namespaces/router.py
--- head/cmapi/src/cmapi/plugins/namespaces/router.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/plugins/namespaces/router.py	2026-12-02 15:59:13
@@ -98,18 +98,23 @@
         return request_view(repo, row)
 
 
+def _record_submission(s, c: AppContext, who: Identity, plan: Any, key: str | None, body: dict[str, Any],
+                       justification: str | None) -> dict:
+    repo, jobs = RequestRepo(s), JobRepo(s)
+    row = c.pipeline.submit(who, plan, repo, jobs, idempotency_key=key, body_fingerprint=fingerprint(body),
+                            justification=justification)
+    # Kyverno's warnings on this plan, beside cmapi's refusals on the Policies tab (#302).
+    record_warned(s, c, plan, row.request_id)
+    AuditRepo(s).record(who, f"namespace.{plan.action}", f"{plan.cluster_id}/{plan.namespace}",
+                        {"requestId": row.request_id, "status": row.status})
+    return request_view(repo, row)
+
+
 def _submit(c: AppContext, who: Identity, plan: Any, key: str | None, body: dict[str, Any], justification: str | None) -> dict:
     try:
         # 429 rate-limited for the team before the request is recorded, and its token back if none is recorded (#689)
         with team_request(c, who, plan.facts.get("team")), c.db.session() as s:
-            repo, jobs = RequestRepo(s), JobRepo(s)
-            row = c.pipeline.submit(who, plan, repo, jobs, idempotency_key=key, body_fingerprint=fingerprint(body),
-                                    justification=justification)
-            # Kyverno's warnings on this plan, beside cmapi's refusals on the Policies tab (#302).
-            record_warned(s, c, plan, row.request_id)
-            AuditRepo(s).record(who, f"namespace.{plan.action}", f"{plan.cluster_id}/{plan.namespace}",
-                                {"requestId": row.request_id, "status": row.status})
-            return request_view(repo, row)
+            return _record_submission(s, c, who, plan, key, body, justification)
     except Problem as exc:
         # Lost a race to the same key: the winner's commit is visible now, and its request is this caller's answer. So
         # for the team's 429: a retry that missed the winner at its first lookup gets the winner, not a wait (#695 review).
diff -ruN head/cmapi/src/cmapi/plugins/policies/router.py r2/cmapi/src/cmapi/plugins/policies/router.py
--- head/cmapi/src/cmapi/plugins/policies/router.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/plugins/policies/router.py	2026-12-02 16:03:28
@@ -184,8 +184,10 @@
     differing = [n for n in on if bundle[n].digest and live[n].digest != bundle[n].digest]
     want = ACTIONS.get(mode, [])
     actions_differ = [n for n in on if bundle[n].generated and list(live[n].actions) != want]
-    view = {"expected": len(bundle), "live": len(on), "current": len(on) - len(differing),
-            "ready": sum(1 for n in on if live[n].ready), "missing": missing[:NAMES_MAX], "differing": differing[:NAMES_MAX],
+    current = None if any(not bundle[n].digest for n in on) else len(on) - len(differing)
+    readiness = [live[n].ready for n in on]
+    view = {"expected": len(bundle), "live": len(on), "current": current,
+            "ready": None if None in readiness else readiness.count(True), "missing": missing[:NAMES_MAX], "differing": differing[:NAMES_MAX],
             "actionsDiffer": actions_differ[:NAMES_MAX], "actionsDifferTotal": len(actions_differ)}
     actions = sorted({a for n in on for a in live[n].actions})
     return view, actions, bool(missing or differing or actions_differ)
@@ -217,6 +219,9 @@
     reports, cache = st.reports, st.cache
     if reports is None:
         return unknown("loading", "the report cache has not started")
+    bundle = c.bundle.for_environment(env) if c.bundle else {}
+    if reports.bundle.keys() != bundle.keys():
+        return unknown("loading", "the reports are being relisted for the changed bundle")
     snap = reports.snapshot()
     if snap.installed is None:
         return unknown("loading", snap.probe_error or "discovery has not answered yet")
@@ -231,12 +236,13 @@
         # Which namespaces cmapi manages is not known yet: every result would read as unmanaged.
         return unknown("loading", "the namespaces are being listed")
 
-    bundle = c.bundle.for_environment(env) if c.bundle else {}
+    if snap.policies is None:
+        return unknown("loading", "the cluster policies have not been observed")
     managed, live = _managed(cache), snap.policies
     counts, hidden = _empty(), {"unmanaged": 0, "otherPolicies": 0, "stale": 0}
     # A policy of the bundle that runs on this cluster has known counts here, zero until a result says otherwise; one that
     # is not on the cluster has none, so the caller never reads a zero for it from this cluster.
-    per_policy: dict[str, dict[str, int]] = {n: _empty() for n in bundle if live is None or n in live}
+    per_policy: dict[str, dict[str, int]] = {n: _empty() for n in bundle if n in live}
     rows: list[dict[str, Any]] = []
     for rep in snap.reports:
         in_scope = rep.namespace is not None and rep.namespace in managed
@@ -245,7 +251,7 @@
                 hidden["unmanaged"] += n
             elif policy not in bundle:
                 hidden["otherPolicies"] += n
-            elif live is not None and policy not in live:
+            elif policy not in live:
                 hidden["stale"] += n
             else:
                 counts[verdict] += n
@@ -255,7 +261,7 @@
             continue
         api_version, kind, name = rep.resource
         for row in rep.rows:
-            if live is not None and row.policy not in live:
+            if row.policy not in live:
                 continue
             check = bundle[row.policy].check
             rows.append({"clusterId": st.cluster_id, "env": env, "mode": mode, "namespace": rep.namespace,
@@ -273,7 +279,8 @@
     elif drift:
         # The totals, not the lengths of the name lists, which stop at NAMES_MAX.
         b = bundle_view or {}
-        view.update(state="drift", stateDetail=f"{b['expected'] - b['live']} missing, {b['live'] - b['current']} differ "
+        differing = sum(1 for n in bundle if n in live and bundle[n].digest and live[n].digest != bundle[n].digest)
+        view.update(state="drift", stateDetail=f"{b['expected'] - b['live']} missing, {differing} differ "
                                                f"from the render, {b['actionsDifferTotal']} without the actions "
                                                f"{', '.join(ACTIONS.get(mode, []))} of mode {mode}")
     if live is not None and c.bundle is not None:
diff -ruN head/cmapi/src/cmapi/plugins/tiers/__init__.py r2/cmapi/src/cmapi/plugins/tiers/__init__.py
--- head/cmapi/src/cmapi/plugins/tiers/__init__.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/plugins/tiers/__init__.py	2026-12-02 16:06:57
@@ -82,26 +82,29 @@
     return {"name": tier, "catalogHash": c.cfg.tiers.catalog_hash, "environments": resolved}
 
 
-def tier_rows(c: AppContext, who: Identity, tier: str, envs: list[str]) -> list[dict[str, Any]]:
+def tier_rows(c: AppContext, who: Identity, tier: str, envs: list[str], cluster_id: str | None = None) -> list[dict[str, Any]]:
     """The managed namespaces on `tier` in the caller's environments, from each connected cluster's watch cache, with the
     hash of their ResourceQuota against the catalog's: what tiers-rerender's select-outdated reads (ops/__init__.py)."""
     with c.db.session() as s:
         open_map = RequestRepo(s).open_namespaces()
     rows: list[dict[str, Any]] = []
     for st in c.registry.connected():
+        if cluster_id and st.cluster_id != cluster_id:
+            continue
         env = st.policy.environment if st.policy else None
         if env is None or env not in envs or not c.cfg.roles.allowed(who, "objects:read", env):
             continue
         cache = st.cache                    # once: the registry clears it when the cluster drops (#402)
-        if cache is None:
-            continue
+        if cache is None or cache.state["Namespace"].last_good is None:
+            raise Problem(503, "cluster-unreachable", f"The namespace inventory of {st.cluster_id} is loading",
+                          extra={"retryAfter": 30})
         quotas: dict[str, list[dict[str, Any]]] = {}
         for q in cache.all("ResourceQuota"):
             quotas.setdefault(q["metadata"].get("namespace", ""), []).append(q)
         try:
             current = c.cfg.tiers.resolve(env, tier).hash
         except TierError:
-            current = None                  # the environment no longer offers the tier: each namespace on it is outdated
+            current = None                  # no rerender target in this environment
         for ns in cache.all("Namespace"):
             m = ns["metadata"]
             labels = m.get("labels") or {}
@@ -109,9 +112,12 @@
                 continue
             rq = own_quota(quotas.get(m["name"], []), m["name"])
             rendered = ((rq or {}).get("metadata", {}).get("annotations") or {}).get("cmapi.net/tier-hash")
+            state = None
+            if rq is not None and current is not None and cache.state["ResourceQuota"].last_good is not None:
+                state = "current" if rendered == current else "outdated"
             rows.append({"name": m["name"], "clusterId": st.cluster_id, "env": env, "team": c.cfg.metadata.team_of(labels),
                          "renderedHash": rendered, "currentHash": current,
-                         "state": "current" if current is not None and rendered == current else "outdated",
+                         "state": state,
                          "openRequest": open_map.get((st.cluster_id, m["name"]))})
     return rows
 
@@ -119,7 +125,7 @@
 @router.read("/tiers/{tier}/namespaces", summary="List the namespaces on one tier",
              returns="One page of managed namespaces on the tier, each with the hash it was rendered from and the catalog's.",
              permission="objects:read", response_model=TierNamespacePage,
-             problems=["tier-not-found", "environment-not-served", "invalid-cursor", "invalid-limit", "validation-failed"])
+             problems=["tier-not-found", "environment-not-served", "cluster-unreachable", "invalid-cursor", "invalid-limit", "validation-failed"])
 def tier_namespaces(tier: TierName, environment: Environment = None,
                     state: str | None = Query(default=None, examples=["outdated"],
                                               description="Only `current` or only `outdated` namespaces. Another value returns "
@@ -138,7 +144,7 @@
     _known(c, tier)
     if state is not None and state not in STATES:
         raise Problem.unprocessable("validation-failed", f"state is one of {list(STATES)}, not {state!r}")
-    rows = tier_rows(c, who, tier, envs)
+    rows = tier_rows(c, who, tier, envs, cluster_id)
     query = ListQuery(q=q, filters={"clusterId": cluster_id or "", "state": state or ""}, sort="name", limit=limit,
                       cursor=cursor, context={"tier": tier, "environment": environment or ""})
     page = c.lister.page(rows, query)
diff -ruN head/cmapi/src/cmapi/routers/__init__.py r2/cmapi/src/cmapi/routers/__init__.py
--- head/cmapi/src/cmapi/routers/__init__.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/routers/__init__.py	2026-12-02 15:59:39
@@ -2,6 +2,7 @@
 from __future__ import annotations
 
 from contextlib import contextmanager
+from copy import copy
 from typing import Annotated, Any, Callable, Iterator
 
 from fastapi import Depends, Header, Path, Query, Request
@@ -34,7 +35,8 @@
 
 
 def ctx(request: Request) -> AppContext:
-    return request.app.state.ctx
+    """Pin the published Rules reference for this request. Adapters and process-wide buckets stay shared."""
+    return copy(request.app.state.ctx)
 
 
 def caller(request: Request) -> Identity:
@@ -48,8 +50,7 @@
 def require(permission: str, env_from: Callable[..., str | None] | None = None) -> Callable[..., Identity]:
     """A dependency that checks one permission (the route's x-cmapi-permission)."""
 
-    def dep(request: Request, who: Identity = Depends(caller)) -> Identity:
-        c: AppContext = request.app.state.ctx
+    def dep(who: Identity = Depends(caller), c: AppContext = Depends(ctx)) -> Identity:
         try:
             c.cfg.roles.require(who, permission)
         except Problem:
diff -ruN head/cmapi/src/cmapi/routers/admin.py r2/cmapi/src/cmapi/routers/admin.py
--- head/cmapi/src/cmapi/routers/admin.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/routers/admin.py	2026-12-02 16:01:07
@@ -82,8 +82,8 @@
     reloaded_files: list[str] = Field(description="The files a reload replaces; a change to any other needs a restart",
                                       examples=[["approval-rules.yaml", "tiers.yaml", "expiration.yaml", "authz-roles.yaml",
                                                  "adoption.yaml"]])
-    others_within_seconds: int = Field(description="This call reloads the process that answered it. Every other API and worker "
-                                                   "process reads the same files and reloads within this many seconds",
+    others_within_seconds: int = Field(description="The local watch interval. Projection delay and running jobs "
+                                                   "can delay convergence.",
                                        examples=[30])
 
 
@@ -171,8 +171,8 @@
     clusters.yaml, integrations.yaml, capacity.yaml, analysis.yaml, placement.yaml) needs a restart: 409
     `reload-needs-restart` names it, and nothing changes.
 
-    The API process that answers reloads now; each other API and worker process reads the same mounted files every 30
-    seconds and reloads them the same way, so the instance converges without a call reaching each pod. A request that is
+    The API process that answers reloads now. Other processes poll their mounted files at 30-second intervals,
+    and workers check between jobs. A request that is
     being planned keeps the rules it started with."""
     from cmapi.core.reload import RELOADED, WATCH_SECONDS, ReloadRefused
     try:
diff -ruN head/cmapi/src/cmapi/routers/webhooks.py r2/cmapi/src/cmapi/routers/webhooks.py
--- head/cmapi/src/cmapi/routers/webhooks.py	2026-12-02 14:57:40
+++ r2/cmapi/src/cmapi/routers/webhooks.py	2026-12-02 16:11:42
@@ -19,6 +19,7 @@
 from typing import Any
 
 from fastapi import Depends, Header, Request
+from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
 from pydantic import BaseModel, ConfigDict, Field
 from starlette.concurrency import run_in_threadpool
 
@@ -28,7 +29,7 @@
 from cmapi.core.models import Api
 from cmapi.core.argocd_webhook import Notification, Receipt as ArgoReceipt, Unauthorized, authenticate, parse, tokens
 from cmapi.core.argocd_webhook import receive as receive_argocd
-from cmapi.core.observability import ARGOCD_DELIVERIES, WEBHOOK_DELIVERIES, log
+from cmapi.core.observability import ARGOCD_DELIVERIES, RATE_LIMITED, WEBHOOK_DELIVERIES, log
 from cmapi.core.webhooks import RECEIVERS, Receipt, receive
 from cmapi.routers import ctx
 
@@ -177,18 +178,38 @@
                                       examples=["Healthy"])
 
 
-AUTHORIZATION = Header(default=None, alias="Authorization", examples=["Bearer 3q2+7w..."],
-                       description="`Bearer ` and the cluster's token from Secret cmapi-argocd-webhook, which the cluster's "
-                                   "argocd-notifications-secret holds. Required: without it, or with another value, the answer is "
-                                   "401 `webhook-token-invalid`.")
+CLUSTER_BEARER = HTTPBearer(scheme_name="ArgoClusterBearer", auto_error=False,
+                            description="The token of the sending cluster from cmapi-argocd-webhook")
 
 
+async def authenticated_cluster(c: AppContext = Depends(ctx),
+                                credential: HTTPAuthorizationCredentials | None = Depends(CLUSTER_BEARER)) -> str:
+    """Identify the sender and charge its cluster bucket before acquiring a notification body."""
+    known = await run_in_threadpool(tokens, c.settings.argocd_webhook_tokens_dir)
+    if not known:
+        ARGOCD_DELIVERIES.labels("off").inc()
+        raise Problem(404, "webhook-not-configured", "This instance has no token in Secret cmapi-argocd-webhook, so its Argo CD "
+                                                     "receiver is off; the worker polls each cluster instead")
+    try:
+        cluster_id = authenticate(known, f"Bearer {credential.credentials}" if credential else None)
+    except Unauthorized:
+        ARGOCD_DELIVERIES.labels("refused").inc()
+        log.warning("argocd_webhook_refused", code="webhook-token-invalid")
+        raise Problem(401, "webhook-token-invalid", "Authorization is missing, or its bearer token is not one cluster's token in "
+                                                    "Secret cmapi-argocd-webhook") from None
+    refusal = c.webhook_limiter.take("write", cluster_id)
+    if refusal is not None:
+        RATE_LIMITED.labels("write").inc()
+        raise refusal.problem()
+    return cluster_id
+
+
 @router.read("/argocd", method="POST", permission=None, response_model=ArgoCdReceipt,
              summary="Receive a notification of a cluster's Argo CD",
              returns="The notification is received: `outcome` says what it did. Each 2xx tells Argo CD that it arrived.",
              problems=["webhook-token-invalid", "webhook-not-configured", "validation-failed"], raw_body=ArgoCdNotification)
 async def argocd_webhook(request: Request, c: AppContext = Depends(ctx),
-                         authorization: str | None = AUTHORIZATION) -> ArgoCdReceipt:
+                         cluster_id: str = Depends(authenticated_cluster)) -> ArgoCdReceipt:
     """A cluster's Argo CD Notifications calls this when an Application syncs; no person calls it. It needs no person's token:
     the cluster's own bearer token, from Secret `cmapi-argocd-webhook` (one key per cluster ID), says that the cluster's Argo CD
     sent it, and is checked before the body is read. A missing or unknown token is 401 `webhook-token-invalid`, and so is a
@@ -200,18 +221,6 @@
     polling stays the fallback. A notification is identified by the SHA-256 of its body: the same body again, as Argo CD's
     retry sends it, is answered 200 `duplicate` and does nothing. docs/13, "Argo CD Notifications", has the service, the
     trigger and the template."""
-    known = tokens(c.settings.argocd_webhook_tokens_dir)          # read once, at each notification: a rotation needs no restart
-    if not known:
-        ARGOCD_DELIVERIES.labels("off").inc()
-        raise Problem(404, "webhook-not-configured", "This instance has no token in Secret cmapi-argocd-webhook, so its Argo CD "
-                                                     "receiver is off; the worker polls each cluster instead")
-    try:
-        cluster_id = authenticate(known, authorization)
-    except Unauthorized:
-        ARGOCD_DELIVERIES.labels("refused").inc()
-        log.warning("argocd_webhook_refused", code="webhook-token-invalid")
-        raise Problem(401, "webhook-token-invalid", "Authorization is missing, or its bearer token is not one cluster's token in "
-                                                    "Secret cmapi-argocd-webhook") from None
     body = await request.body()
     try:
         n = parse(body)
@@ -234,5 +243,10 @@
 
 
 def _receive_argocd(c: AppContext, n: Notification) -> ArgoReceipt:
+    policy = c.registry.policies.get(n.cluster_id)
+    mode = (policy.delivery if policy else None) or c.delivery.mode
+    template = c.delivery.argocd_root_application
+    if policy is None or mode == "apply" or (mode == "gitops" and c.delivery.signal == "flux"):
+        template = None
     with c.db.session() as s:
-        return receive_argocd(s, n, template=c.delivery.argocd_root_application)
+        return receive_argocd(s, n, template=template)
diff -ruN head/cmapi/tests/service/conftest.py r2/cmapi/tests/service/conftest.py
--- head/cmapi/tests/service/conftest.py	2026-12-02 14:57:40
+++ r2/cmapi/tests/service/conftest.py	2026-12-02 15:55:12
@@ -524,7 +524,7 @@
         # The usage tables of #310, the operations tables of #26 and the Git webhook's deliveries of #783 are truncated where the
         # migrations made them: a run of an older src (the before-run of a fix) migrates to its own head, without them.
         usage = [t for t in ("analysis_sweeps", "namespace_verdicts", "capacity_snapshots", "capacity_reservations",
-                             "operation_steps", "operations", "webhook_deliveries")
+                             "operation_steps", "operations", "webhook_deliveries", "adoption_scans")
                  if c.execute(text("SELECT to_regclass(:t)"), {"t": t}).scalar() is not None]
         c.execute(text("TRUNCATE change_requests, request_events, approvals, jobs, audit_events, admin_switches, "
                        "approval_notifications, expiration_notices, policy_rejections"
diff -ruN head/cmapi/tests/service/test_adoption_scan_26.py r2/cmapi/tests/service/test_adoption_scan_26.py
--- head/cmapi/tests/service/test_adoption_scan_26.py	2026-12-02 14:57:40
+++ r2/cmapi/tests/service/test_adoption_scan_26.py	2026-12-02 16:10:31
@@ -97,6 +97,7 @@
 def test_one_call_plans_at_most_the_cap_and_names_the_rest(cluster, monkeypatch):
     from cmapi.plugins.adoption import router
     client, ctx, git, kube, validator, keys = cluster
+    assert router.SCAN_MAX == 25
     monkeypatch.setattr(router, "SCAN_MAX", 1)
     body = scan(client, keys).json()
     assert [i["namespace"] for i in body["items"]] == ["abc-rnd"] and body["notScanned"] == ["xyz-rnd"]
@@ -113,3 +114,106 @@
     client, ctx, git, kube, validator, keys = cluster
     r = scan(client, keys, query="?dryRun=true&dryRun=false")
     assert r.status_code == 422 and r.json()["code"] == "validation-failed" and requests(ctx) == []
+
+
+def test_retry_keeps_the_original_selection(cluster):
+    client, ctx, git, kube, validator, keys = cluster
+    key = str(uuid.uuid4())
+    first = scan(client, keys, query="?dryRun=false", key=key)
+    assert first.status_code == 202
+    with ctx.db.session() as session:
+        started = session.execute(text("SELECT detail FROM audit_events WHERE action = 'adoption.scan.started'")).scalar_one()
+        assert started["selected"] == ["abc-rnd", "xyz-rnd"]
+    kube.objects[("Namespace", "", "plain-rnd")]["metadata"]["labels"]["cmapi.net/adopt"] = "true"
+    kube.objects[("Namespace", "", "abc-rnd")]["metadata"]["labels"].pop("cmapi.net/adopt")
+    again = scan(client, keys, query="?dryRun=false", key=key)
+    assert [i["requestId"] for i in again.json()["items"]] == [i["requestId"] for i in first.json()["items"]]
+    assert len(requests(ctx)) == 2
+    conflict = scan(client, keys, query="?dryRun=false", body={"namespaces": ["plain-rnd"]}, key=key)
+    assert conflict.status_code == 409 and conflict.json()["code"] == "idempotency-replay"
+
+
+def test_scan_only_role_can_plan_in_its_environment(cluster, monkeypatch):
+    from cmapi.core.authz import RoleGrant
+    client, ctx, git, kube, validator, keys = cluster
+    role = "cmapi-scan-only"
+    grant = RoleGrant(role, frozenset({"adoption:write"}), frozenset({"dev"}))
+    monkeypatch.setitem(ctx.cfg.roles.grants, role, grant)
+    who = ("scanner", dict(roles=[role], groups=[]))
+    response = scan(client, keys, who=who)
+    assert response.status_code == 200
+    assert [i["outcome"] for i in response.json()["items"]] == ["planned", "planned"]
+
+
+def test_retry_preserves_a_completed_refusal(cluster):
+    client, ctx, git, kube, validator, keys = cluster
+    key = str(uuid.uuid4())
+    names = {"namespaces": ["plain-rnd", "xyz-rnd"]}
+    first = scan(client, keys, body=names, key=key, query="?dryRun=false")
+    assert first.status_code == 202
+    items = first.json()["items"]
+    assert [item["outcome"] for item in items] == ["refused", "requested"]
+    kube.objects[("Namespace", "", "plain-rnd")]["metadata"]["labels"]["cmapi.net/adopt"] = "true"
+    again = scan(client, keys, body=names, key=key, query="?dryRun=false")
+    assert again.status_code == 202 and again.json()["items"] == items
+    assert len(requests(ctx)) == 1
+
+
+def test_tier_refusal_is_local_to_one_scan_item(cluster, monkeypatch):
+    from cmapi.core.tiers import TierError
+    client, ctx, git, kube, validator, keys = cluster
+    original = ctx.pipeline.plan_adoption
+
+    def plan(who, cluster_id, ns, **options):
+        if ns == "abc-rnd":
+            raise TierError("tier-not-offered", "No custom tier for this plan")
+        return original(who, cluster_id, ns, **options)
+
+    monkeypatch.setattr(ctx.pipeline, "plan_adoption", plan)
+    response = scan(client, keys)
+    assert response.status_code == 200
+    refused, planned = response.json()["items"]
+    assert refused["problem"]["code"] == "policy-violation" and planned["outcome"] == "planned"
+
+
+def test_expired_parent_key_starts_a_new_scan(cluster):
+    client, ctx, git, kube, validator, keys = cluster
+    key = str(uuid.uuid4())
+    args = dict(body={"namespaces": ["abc-rnd"]}, key=key, query="?dryRun=false")
+    first = scan(client, keys, **args).json()["items"][0]
+    assert first["outcome"] == "requested"
+    with ctx.db.session() as session:
+        session.execute(text("UPDATE adoption_scans SET created_at = now() - interval '25 hours' WHERE key = :key"),
+                        {"key": key})
+    new = scan(client, keys, **args).json()["items"][0]
+    assert new["outcome"] == "refused" and new["problem"]["code"] == "change-pending"
+
+
+def test_concurrent_scans_agree_on_one_item_decision(cluster, monkeypatch):
+    from concurrent.futures import ThreadPoolExecutor
+    from threading import Barrier
+    from cmapi.core.errors import Problem
+
+    client, ctx, git, kube, validator, keys = cluster
+    original = ctx.pipeline.plan_adoption
+    both_planned = Barrier(2)
+
+    def plan(*args, **kwargs):
+        result = original(*args, **kwargs)
+        if both_planned.wait(timeout=15) == 0:
+            raise Problem.conflict("namespace-not-adoptable", "Eligibility changed during planning")
+        return result
+
+    monkeypatch.setattr(ctx.pipeline, "plan_adoption", plan)
+    key = str(uuid.uuid4())
+
+    def submit():
+        response = scan(client, keys, key=key, query="?dryRun=false", body={"namespaces": ["xyz-rnd"]})
+        assert response.status_code == 202
+        return response.json()["items"][0]
+
+    with ThreadPoolExecutor(max_workers=2) as pool:
+        first, second = [pool.submit(submit) for _ in range(2)]
+        result = first.result()
+        assert second.result() == result
+    assert len(requests(ctx)) == (1 if result["outcome"] == "requested" else 0)
diff -ruN head/cmapi/tests/service/test_api_docs.py r2/cmapi/tests/service/test_api_docs.py
--- head/cmapi/tests/service/test_api_docs.py	2026-12-02 14:57:40
+++ r2/cmapi/tests/service/test_api_docs.py	2026-12-02 16:01:39
@@ -193,8 +193,11 @@
     method, url, headers, body, i = words[2], words[3], {}, None, 4
     while i < len(words):
         if words[i] == "-H":
-            name, _, value = words[i + 1].partition(": ")
-            headers[name] = value
+            if words[i + 1] == "@$CMAPI_ARGOCD_HEADER_FILE":
+                headers["Authorization"] = "Bearer sample-cluster"
+            else:
+                name, _, value = words[i + 1].partition(": ")
+                headers[name] = value
         elif words[i] == "-d":
             body = words[i + 1]
         else:
@@ -203,11 +206,13 @@
     return method, url, headers, body
 
 
-def test_each_operation_has_one_curl_sample_that_the_app_accepts(world):
+def test_each_operation_has_one_curl_sample_that_the_app_accepts(world, tmp_path, monkeypatch):
     client, ctx, _, _, _, keys = world
     spec = client.get("/openapi.json").json()
     server = spec["servers"][0]["url"]
     token = keys.token("ada", roles=["cmapi-admin"], groups=["/cmapi/app-cmapi-rbac-platform"])
+    (tmp_path / "CRC").write_text("sample-cluster")
+    monkeypatch.setattr(ctx.settings, "argocd_webhook_tokens_dir", tmp_path)
     count = 0
     for method, path, op in operations(spec):
         samples = op.get("x-codeSamples")
@@ -219,7 +224,9 @@
         for header in ("Idempotency-Key", "If-Match"):
             # A write is refused without them; a read's If-Match is an optional condition (#590), not in its sample.
             assert (header in headers) == (header in names and method != "get"), f"{method} {path}: {header}"
-        if "Authorization" in headers:
+        if op.get("security") == [{"ArgoClusterBearer": []}]:
+            assert headers["Authorization"] == "Bearer sample-cluster"
+        elif "Authorization" in headers:
             assert headers["Authorization"] == "Bearer $TOKEN"
             headers["Authorization"] = f"Bearer {token}"
         if "Idempotency-Key" in headers:
diff -ruN head/cmapi/tests/service/test_api_standard.py r2/cmapi/tests/service/test_api_standard.py
--- head/cmapi/tests/service/test_api_standard.py	2026-12-02 14:57:40
+++ r2/cmapi/tests/service/test_api_standard.py	2026-12-02 16:01:39
@@ -136,7 +136,11 @@
     for requirement in op.get("security") or ():
         out.extend(f"names the security scheme {name}, which the document does not define"
                    for name in requirement if name not in schemes)
-    if secured and permission is None and (method, path) not in TOKEN_ONLY:
+    own_bearer = (method, path) in OWN_BEARER
+    if own_bearer:
+        if op.get("security") != [{"ArgoClusterBearer": []}] or schemes.get("ArgoClusterBearer", {}).get("scheme") != "bearer":
+            out.append("the cluster webhook needs its own HTTP bearer credential")
+    if secured and permission is None and (method, path) not in TOKEN_ONLY and not own_bearer:
         out.append("takes a token and names no x-cmapi-permission")
     codes = {s: set(((r.get("content") or {}).get("application/problem+json") or {}).get("examples") or ())
              for s, r in op["responses"].items()}
@@ -147,11 +151,14 @@
             out.append(f"description does not end with **Requires** `{permission}`.")
         if "forbidden" not in codes.get("403", set()):
             out.append("needs a permission and has no 403 forbidden")
-    if secured:
+    if own_bearer:
+        if codes.get("401") != OWN_BEARER[(method, path)]:
+            out.append("missing the cluster credential's 401 webhook-token-invalid")
+    elif secured:
         for status, code in (("401", "unauthenticated"), ("503", "idp-unavailable")):
             if code not in codes.get(status, set()):
                 out.append(f"takes a token and has no {status} {code}, which the token check answers")
-    elif "401" in op["responses"] and codes.get("401") != OWN_BEARER.get((method, path)):
+    elif "401" in op["responses"]:
         out.append("takes no token and declares 401")
     return out
 
@@ -315,7 +322,8 @@
     url = words[3] if len(words) > 3 else ""
     if words[:3] != ["curl", "-X", method.upper()] or not url.split("?")[0].endswith(expected):
         out.append(f"curl sample is not a {method.upper()} of {expected}: {source[:120]}")
-    if ('"Authorization: Bearer $TOKEN"' in source) != bool(op.get("security")):
+    token = '@"$CMAPI_ARGOCD_HEADER_FILE"' if (method, path) in OWN_BEARER else '"Authorization: Bearer $TOKEN"'
+    if (token in source) != bool(op.get("security")):
         out.append("curl sample's token does not match the security scheme")
     headers = {header.partition(":")[0] for header in _after(words, "-H")}
     for p in op.get("parameters") or ():
@@ -553,7 +561,7 @@
     with pytest.raises(Problem) as refusal:
         Jwks("issuer", "https://keycloak.test/certs", fetch=unreachable).key("a-key-it-never-saw")
     for _, path, op in operations(spec):
-        if op.get("security"):
+        if op.get("security") and op["security"] != [{"ArgoClusterBearer": []}]:
             assert op["responses"]["503"]["content"]["application/problem+json"]["examples"]["idp-unavailable"]["value"] == \
                 refusal.value.body(), path
 
diff -ruN head/cmapi/tests/service/test_argocd_webhook_26.py r2/cmapi/tests/service/test_argocd_webhook_26.py
--- head/cmapi/tests/service/test_argocd_webhook_26.py	2026-12-02 14:57:40
+++ r2/cmapi/tests/service/test_argocd_webhook_26.py	2026-12-02 16:03:28
@@ -11,6 +11,7 @@
 from __future__ import annotations
 
 import dataclasses
+import hashlib
 import json
 from datetime import timedelta
 
@@ -92,7 +93,7 @@
     first = post(client, body)
     assert first.status_code == 200, first.text
     assert first.json()["outcome"] == "queued" and first.json()["requestIds"] == [rid]
-    assert first.json()["deliveryId"].startswith("sha256:")
+    assert first.json()["deliveryId"] == "sha256:" + hashlib.sha256(body).hexdigest()
     [job] = watch_jobs(ctx, rid)
     assert job.run_after <= utcnow(), "the waiting read is due now"
     assert run_due(ctx) == ["watch_sync"], "the read ran, found nothing applied, and waits again"
@@ -113,12 +114,12 @@
     assert events(ctx, rid)[0].startswith(f"Argo CD notified {app_of(ctx)} Succeeded Synced Healthy at 0a1b2c3d")
 
 
-def test_another_application_or_cluster_moves_nothing(hooked):
+def test_another_application_or_cluster_moves_nothing(hooked, monkeypatch):
     client, ctx, git, kube, validator, keys = hooked
     rid = merged(client, ctx, keys)
-    if app_of(ctx) != app_of(ctx, "other-dev"):
-        r = post(client, note(ctx, app_of(ctx, "other-dev")))
-        assert r.json()["outcome"] == "ignored" and r.json()["requestIds"] == []
+    monkeypatch.setattr(ctx, "delivery", dataclasses.replace(ctx.delivery, argocd_root_application="ns-{namespace}"))
+    r = post(client, note(ctx, app_of(ctx, "other-dev")))
+    assert r.json()["outcome"] == "ignored" and r.json()["requestIds"] == []
     r = post(client, note(ctx, "cluster-configs-kind-cmapi-test", cluster="KIND_CMAPI_TEST"), token=KIND_TOKEN)
     assert r.status_code == 200 and r.json()["outcome"] == "ignored"
     [job] = watch_jobs(ctx, rid)
@@ -177,3 +178,105 @@
     assert r.status_code == 404 and r.json()["code"] == "webhook-not-configured"
     monkeypatch.setattr(ctx.settings, "argocd_webhook_tokens_dir", tmp_path)
     assert post(client, b"{}").json()["code"] == "webhook-not-configured"
+
+
+def test_a_partial_token_directory_never_authenticates(tmp_path):
+    from cmapi.core.argocd_webhook import tokens
+    (tmp_path / "A").write_text("sample")
+    (tmp_path / "B").symlink_to(tmp_path / "missing")
+    assert tokens(tmp_path) == {}
+
+
+def test_cluster_bucket_is_checked_before_parsing(hooked):
+    from cmapi.core.ratelimit import Limit, RateLimiter
+    client, ctx, git, kube, validator, keys = hooked
+    ctx.webhook_limiter = RateLimiter(limits={"write": Limit(1, 1)}, clock=lambda: 0.0)
+    assert post(client, b"{}").status_code == 422
+    limited = post(client, b"{}")
+    assert limited.status_code == 429 and limited.headers["Retry-After"] == "60"
+    assert post(client, b"{}", token=KIND_TOKEN).status_code == 422
+
+
+def test_identifier_fields_are_matched_in_full():
+    from cmapi.core.argocd_webhook import parse
+    from cmapi.core.errors import Problem
+    for field, length in (("clusterId", 63), ("application", 253)):
+        payload = {"clusterId": "CRC", "application": "example", field: "a" * (length + 1)}
+        with pytest.raises(Problem) as invalid:
+            parse(json.dumps(payload).encode())
+        assert invalid.value.status == 422
+
+
+def test_apply_mode_is_outside_the_notification_scope(hooked, monkeypatch):
+    client, ctx, git, kube, validator, keys = hooked
+    rid = merged(client, ctx, keys)
+    monkeypatch.setattr(ctx, "delivery", dataclasses.replace(ctx.delivery, mode="apply"))
+    assert post(client, note(ctx, app_of(ctx))).json()["outcome"] == "ignored"
+    assert events(ctx, rid) == []
+
+
+def test_operation_declares_the_cluster_bearer(hooked):
+    client, *_ = hooked
+    spec = client.get("/openapi.json").json()
+    op = spec["paths"][URL]["post"]
+    assert op["security"] == [{"ArgoClusterBearer": []}]
+    scheme = spec["components"]["securitySchemes"]["ArgoClusterBearer"]
+    assert (scheme["type"], scheme["scheme"]) == ("http", "bearer")
+    assert "401" in op["responses"] and "429" in op["responses"]
+
+
+def test_refused_credential_does_not_acquire_the_body(hooked, monkeypatch):
+    from starlette.requests import Request
+    client, *_ = hooked
+    reads = []
+    original = Request.body
+
+    async def observe(request):
+        reads.append(request.url.path)
+        return await original(request)
+
+    monkeypatch.setattr(Request, "body", observe)
+    assert post(client, b"{}", token="unknown").status_code == 401
+    assert URL not in reads
+    assert post(client, b"{}").status_code == 422 and URL in reads
+
+
+def test_setup_keeps_secret_material_out_of_arguments_and_shared_temp_paths():
+    from pathlib import Path
+    guide = (Path(__file__).resolve().parents[3] / "docs/13-crc-deployment.md").read_text()
+    start = guide.index("CLUSTER=CRC", guide.index("CMAPI_ARGOCD_WEBHOOK_TOKENS_DIR"))
+    setup = guide[start:guide.index("# 2.", start)]
+    assert '--patch-file="$token_dir/patch.json"' in setup and "--type merge -p " not in setup
+    assert "umask 077" in setup and "mktemp -d" in setup and "trap " in setup
+    assert '--field-manager="cmapi-webhook-$CLUSTER"' in setup
+
+
+def test_authentication_compares_every_cluster_with_compare_digest(monkeypatch):
+    from cmapi.core import argocd_webhook
+    compared = []
+    compare = argocd_webhook.hmac.compare_digest
+
+    def observe(sent, known):
+        compared.append(known)
+        return compare(sent, known)
+
+    monkeypatch.setattr(argocd_webhook.hmac, "compare_digest", observe)
+    assert argocd_webhook.authenticate({"A": b"sample-a", "B": b"sample-b"}, "Bearer sample-a") == "A"
+    assert compared == [b"sample-a", b"sample-b"]
+
+
+def test_projected_secret_reads_new_keys_before_public_aliases(tmp_path):
+    from cmapi.core.argocd_webhook import tokens
+    for name in ("old", "new"):
+        directory = tmp_path / (".." + name)
+        directory.mkdir()
+        (directory / "A").write_bytes(name.encode())
+    (tmp_path / "..new" / "B").write_bytes(b"new")
+    data = tmp_path / "..data"
+    data.symlink_to("..old")
+    (tmp_path / "A").symlink_to("..data/A")
+    assert tokens(tmp_path) == {"A": b"old"}
+    pending = tmp_path / "..next"
+    pending.symlink_to("..new")
+    pending.replace(data)
+    assert tokens(tmp_path) == {"A": b"new", "B": b"new"}
diff -ruN head/cmapi/tests/service/test_policies_bundle_26.py r2/cmapi/tests/service/test_policies_bundle_26.py
--- head/cmapi/tests/service/test_policies_bundle_26.py	2026-12-02 14:57:40
+++ r2/cmapi/tests/service/test_policies_bundle_26.py	2026-12-02 16:05:35
@@ -11,6 +11,8 @@
 """
 from __future__ import annotations
 
+import pytest
+
 from test_flow import auth
 from test_policies_302 import BOT_RND, get, kyverno, ns_report, pick, put_ns, result, sync  # noqa: F401  (kyverno is a fixture)
 
@@ -100,3 +102,68 @@
     client, ctx, git, kube, validator, keys = kyverno
     r = client.get(BUNDLE, headers=auth(keys, "nobody", roles=[], groups=[]))
     assert r.status_code == 403 and r.json()["code"] == "forbidden"
+
+
+def test_report_readiness_requires_the_policy_inventory(kyverno):
+    client, ctx, git, kube, validator, keys = kyverno
+    reports = ctx.registry.clusters["CRC"].reports
+    reports.watch.state["ValidatingPolicy"].last_good = None
+    body = get(client, keys, BUNDLE)
+    assert body["clusters"][0]["counts"] is None
+    assert all(p["counts"] is None and p["failingTotal"] is None for p in body["policies"])
+
+
+def test_registry_replaces_a_report_cache_for_another_policy_set(kyverno):
+    client, ctx, git, kube, validator, keys = kyverno
+    reports = ctx.registry.clusters["CRC"].reports
+    reports.bundle.pop(pick(ctx, "max"))
+    assert get(client, keys, BUNDLE)["clusters"][0]["state"] == "loading"
+    ctx.registry.refresh()
+    new = ctx.registry.clusters["CRC"].reports
+    assert new is not reports and new.bundle.keys() == ctx.bundle.for_environment("dev").keys()
+
+
+def test_missing_policy_readiness_keeps_the_total_unknown(kyverno):
+    client, ctx, git, kube, validator, keys = kyverno
+    name = pick(ctx, "prefix")
+    kube.objects[("ValidatingPolicy", "", name)].pop("status")
+    sync(ctx)
+    view = get(client, keys, BUNDLE)
+    assert _policy(view, name)["clusters"][0]["ready"] is None
+    assert view["clusters"][0]["bundle"]["ready"] is None
+
+
+def test_absent_policy_api_is_a_known_empty_inventory(kyverno):
+    from cmapi.core.clients.policyreports import POLICIES_GROUP
+    client, ctx, git, kube, validator, keys = kyverno
+    kube.served_groups.remove(POLICIES_GROUP)
+    sync(ctx)
+    view = get(client, keys, BUNDLE)
+    assert view["clusters"][0]["state"] == "drift"
+    assert view["clusters"][0]["bundle"]["live"] == 0
+    assert all(p["clusters"][0]["live"] is False and p["counts"] is None for p in view["policies"])
+
+
+def test_policy_without_a_render_digest_has_unknown_current_total(kyverno, monkeypatch):
+    from dataclasses import replace
+    client, ctx, git, kube, validator, keys = kyverno
+    name = pick(ctx, "prefix")
+    monkeypatch.setattr(ctx.bundle, "policies", [replace(p, digest=None) if p.name == name else p for p in ctx.bundle.policies])
+    view = get(client, keys, BUNDLE)
+    assert _policy(view, name)["clusters"][0]["current"] is None
+    assert view["clusters"][0]["bundle"]["current"] is None
+
+
+def test_retired_report_cache_cannot_start_a_watch_after_probe(kyverno, monkeypatch):
+    client, ctx, git, kube, validator, keys = kyverno
+    from cmapi.core.clients.policyreports import ReportCache
+    cache = ReportCache(kube, ctx.bundle.for_environment("dev"))
+
+    def retire_while_probing():
+        cache.installed = cache.policies_served = True
+        cache.stop()
+
+    monkeypatch.setattr(cache, "probe", retire_while_probing)
+    monkeypatch.setattr(cache, "_ensure_watch", lambda: pytest.fail("retired cache started a watch"))
+    cache._loop()
+    assert cache.watch is None
diff -ruN head/cmapi/tests/service/test_rate_limits_689.py r2/cmapi/tests/service/test_rate_limits_689.py
--- head/cmapi/tests/service/test_rate_limits_689.py	2026-12-02 14:57:40
+++ r2/cmapi/tests/service/test_rate_limits_689.py	2026-12-02 16:11:42
@@ -260,7 +260,7 @@
             dep = stack.pop()
             calls.add(getattr(dep.call, "__qualname__", ""))
             stack.extend(dep.dependencies)
-        if "rate_limit.<locals>.limited" in calls:
+        if {"rate_limit.<locals>.limited", "authenticated_cluster"} & calls:
             path = route.original_route.path_format
             for method in route.methods - {"HEAD"}:
                 out[(method.lower(), path)] = rate_class(method, path)
diff -ruN head/cmapi/tests/service/test_rate_limits_review_695.py r2/cmapi/tests/service/test_rate_limits_review_695.py
--- head/cmapi/tests/service/test_rate_limits_review_695.py	2026-12-02 14:57:40
+++ r2/cmapi/tests/service/test_rate_limits_review_695.py	2026-12-02 16:11:42
@@ -33,11 +33,14 @@
         return s.scalar(select(func.count()).select_from(ChangeRequestRow))
 
 
-def test_each_operation_that_takes_a_token_charges_its_caller_once_from_its_class(world, monkeypatch):
+def test_each_operation_that_takes_a_token_charges_its_caller_once_from_its_class(world, monkeypatch, tmp_path):
     """Reviewer 1's dispatch check, kept as a guard: every operation of the contract, and the HEAD of each GET, takes one
     token of the class that `x-cmapi-rate-limit` names from the token's subject; the routes without a token take none."""
     client, ctx, *_, keys = world
     calls = []
+    (tmp_path / "CRC").write_text("sample-cluster")
+    monkeypatch.setattr(ctx.settings, "argocd_webhook_tokens_dir", tmp_path)
+    monkeypatch.setattr(ctx.webhook_limiter, "take", lambda kind, cluster: calls.append((kind, cluster)))
     monkeypatch.setattr(ctx.limiter, "take", lambda kind, sub: calls.append((kind, sub)))
     headers = auth(keys, "viewer", roles=[], groups=[])
     for template, operations in json.loads(CONTRACT.read_text())["paths"].items():
@@ -48,8 +51,10 @@
                 template, "read" if op == "get" else "write")
             for method in (op, "head") if op == "get" else (op,):
                 calls.clear()
-                client.request(method, path, headers=headers, json={} if "requestBody" in details else None)
-                expected = [(kind, "sub-viewer")] if details.get("security") else []
+                cluster_auth = details.get("security") == [{"ArgoClusterBearer": []}]
+                sent = {"Authorization": "Bearer sample-cluster"} if cluster_auth else headers
+                client.request(method, path, headers=sent, json={} if "requestBody" in details else None)
+                expected = [(kind, "CRC" if cluster_auth else "sub-viewer")] if details.get("security") else []
                 assert calls == expected, (method, template, calls)
                 assert details.get("x-cmapi-rate-limit") == (kind if expected else None), template
     for path in ["/healthz", "/readyz", "/problems", "/problems/rate-limited", *DOCS_PATHS, "/docs/oauth2-redirect"]:
diff -ruN head/cmapi/tests/service/test_reload_26.py r2/cmapi/tests/service/test_reload_26.py
--- head/cmapi/tests/service/test_reload_26.py	2026-12-02 14:57:40
+++ r2/cmapi/tests/service/test_reload_26.py	2026-12-02 16:03:28
@@ -115,3 +115,88 @@
     client, ctx, git, kube, validator, keys, d = own
     r = reload(client, keys, who=("ola", OLA))
     assert r.status_code == 403 and "admin:reload" in r.json()["detail"]
+
+
+def test_a_reload_during_authorization_pins_the_request(own, monkeypatch):
+    client, ctx, git, kube, validator, keys, d = own
+    old = small_description(client, keys)
+    edit(d / "tiers.yaml", lambda t: t["tiers"]["small"].update(description="New generation"))
+    require = ctx.cfg.roles.require
+
+    def check_then_reload(*args, **kwargs):
+        require(*args, **kwargs)
+        ctx.reloader.watch_once()
+
+    monkeypatch.setattr(ctx.cfg.roles, "require", check_then_reload)
+    assert small_description(client, keys) == old
+    assert small_description(client, keys) == "New generation"
+
+
+def test_files_switch_after_restart_check(own, monkeypatch):
+    from cmapi.core import context
+    client, ctx, git, kube, validator, keys, d = own
+    edit(d / "tiers.yaml", lambda t: t["tiers"]["small"].update(description="New tier"))
+    load = context.load_instance
+    name = ctx.cfg.name
+
+    def switch(directory, metadata_keys):
+        edit(d / "instance.yaml", lambda x: x["instance"].update(name="next-generation"))
+        return load(directory, metadata_keys)
+
+    monkeypatch.setattr(context, "load_instance", switch)
+    assert reload(client, keys).status_code == 200
+    assert ctx.cfg.name == name
+    assert reload(client, keys).status_code == 409
+
+
+def test_missing_required_file_is_an_invalid_reload(own):
+    client, ctx, git, kube, validator, keys, d = own
+    running = ctx.cfg
+    (d / "authz-roles.yaml").unlink()
+    response = reload(client, keys)
+    assert response.status_code == 422 and response.json()["code"] == "config-invalid"
+    assert ctx.cfg is running
+
+
+def test_metric_identifies_the_entire_file_set(own):
+    client, ctx, git, kube, validator, keys, d = own
+
+    def label():
+        from cmapi.core.observability import CONFIG_INFO
+        [sample] = CONFIG_INFO.collect()[0].samples
+        return sample.labels["hash"]
+
+    (d / "adoption.yaml").write_text("{}\n")
+    ctx.reloader.watch_once()
+    original = label()
+    edit(d / "tiers.yaml", lambda t: t["tiers"]["small"].update(description="New generation"))
+    ctx.reloader.watch_once()
+    import hashlib
+    import json
+    assert label() == hashlib.sha256(json.dumps(ctx.reloader.running, sort_keys=True).encode()).hexdigest()
+    assert label() != original
+
+
+def test_watch_clears_failure_on_exact_rollback(own):
+    client, ctx, git, kube, validator, keys, d = own
+    path = d / "approval-rules.yaml"
+    previous = path.read_bytes()
+    path.write_text("invalid: [")
+    ctx.reloader.watch_once()
+    assert failed("approval-rules.yaml") == 1
+    path.write_bytes(previous)
+    ctx.reloader.watch_once()
+    assert failed("approval-rules.yaml") == 0
+
+
+@pytest.mark.parametrize("kind", ["json", "yaml"])
+def test_expiration_reload_updates_the_served_contract(own, kind):
+    client, ctx, git, kube, validator, keys, d = own
+    url = f"/openapi.{kind}"
+    previous = client.get(url)
+    edit(d / "expiration.yaml", lambda doc: doc["environments"]["dev"].update(maxLifetimeDays=45))
+    assert reload(client, keys).status_code == 200
+    fresh = client.get(url, headers={"If-None-Match": previous.headers["etag"]})
+    assert fresh.status_code == 200 and fresh.headers["etag"] != previous.headers["etag"]
+    schema = yaml.safe_load(fresh.content)["components"]["schemas"]["NamespaceCreate"]
+    assert schema["properties"]["expiresAt"]["x-cmapi-expiration"]["environments"]["dev"]["maxLifetimeDays"] == 45
diff -ruN head/cmapi/tests/service/test_tiers_one_26.py r2/cmapi/tests/service/test_tiers_one_26.py
--- head/cmapi/tests/service/test_tiers_one_26.py	2026-12-02 14:57:40
+++ r2/cmapi/tests/service/test_tiers_one_26.py	2026-12-02 16:12:00
@@ -60,3 +60,30 @@
     created(world, "orders-dev")
     r = get(world, "/api/v1/tiers/small/namespaces", who=("bot", BOT_RND))
     assert r.status_code == 200 and r.json()["items"] == []
+
+
+def test_no_applicable_quota_has_no_rerender_state(world):
+    client, ctx, git, kube, validator, keys = world
+    created(world, "orders-dev")
+    kube.objects.pop(("ResourceQuota", "orders-dev", "orders-dev-quota"))
+    cache = ctx.registry.cache("CRC")
+    cache._list("Namespace")
+    cache._list("ResourceQuota")
+    url = "/api/v1/tiers/small/namespaces"
+    [row] = get(world, url).json()["items"]
+    assert row["renderedHash"] is None and row["state"] is None
+    assert get(world, url + "?state=outdated").json()["items"] == []
+    cache.state["Namespace"].last_good = None
+    assert get(world, url).status_code == 503
+
+
+def test_rerender_waits_for_the_first_quota_list(world):
+    from types import SimpleNamespace
+    import pytest
+    from cmapi.ops import select_outdated
+
+    _, ctx, *_ = world
+    ctx.registry.cache("CRC").state["ResourceQuota"].last_good = None
+    step = SimpleNamespace(ctx=ctx, parameters={"tier": "small", "environments": ["dev"]})
+    with pytest.raises(RuntimeError, match="CRC has not listed"):
+        select_outdated(step)
diff -ruN head/cmapi-portal-ui/src/api/schema.generated.ts r2/cmapi-portal-ui/src/api/schema.generated.ts
--- head/cmapi-portal-ui/src/api/schema.generated.ts	2026-12-02 14:57:40
+++ r2/cmapi-portal-ui/src/api/schema.generated.ts	2026-12-02 16:07:04
@@ -208,8 +208,8 @@
          *     clusters.yaml, integrations.yaml, capacity.yaml, analysis.yaml, placement.yaml) needs a restart: 409
          *     `reload-needs-restart` names it, and nothing changes.
          *
-         *     The API process that answers reloads now; each other API and worker process reads the same mounted files every 30
-         *     seconds and reloads them the same way, so the instance converges without a call reaching each pod. A request that is
+         *     The API process that answers reloads now. Other processes poll their mounted files at 30-second intervals,
+         *     and workers check between jobs. A request that is
          *     being planned keeps the rules it started with.
          *
          *     **Requires** `admin:reload`.
@@ -374,12 +374,12 @@
          *
          *     `dryRun=true` is the default, so a scan opens nothing unless asked (docs/02, "Adoption plugin"): 200 with each plan's
          *     hash, findings and approval. `dryRun=false` opens one ordinary adoption request for each candidate whose plan passes,
-         *     each approved by a person as any adoption is (no auto-approval covers one), and answers 202. A plan that is refused is
+         *     under the ordinary adoption approval rules, and answers 202. A plan that is refused is
          *     listed with its problem, and the others go on. Each request records the caller, and the scan is audited.
          *
          *     It needs adoption:write in the cluster's environment, an admin operation (#252); one adoption alone is `:adopt`, which
-         *     needs namespaces:write. The Idempotency-Key of `dryRun=false` covers the whole scan: the same key again returns each
-         *     request it opened, and opens none twice.
+         *     needs namespaces:write. For 24 hours the caller can retry the same cluster, namespace list and justification with
+         *     the same key. The original selection and completed items are retained, including refusals.
          *
          *     **Requires** `adoption:write`.
          */
@@ -667,8 +667,8 @@
          *     namespace already has is 422 `adoption-key-held`. Each key added is written to `namespace.yaml`, listed in `metadataDiff`
          *     and `adoption.supplied`, and a required one drops its `missing-required-key` finding. Leave both out to add nothing.
          *
-         *     The request needs one approver of approver-platform, and one more when the plan has findings; no automatic approval covers
-         *     it. After approval the bot opens the pull request. cmapi reads the objects again before it pushes the branch and in the pull
+         *     The request normally needs one approver of approver-platform, and one more when the plan has findings. Only an
+         *     automatic approval policy that explicitly matches adoption can approve it. After approval the bot opens the pull request. cmapi reads the objects again before it pushes the branch and in the pull
          *     request's check: a change since the plan fails the request (`adoption-plan-stale`), and the label removed cancels it.
          *
          *     `dryRun=true` answers 200 with the plan, its files, findings and approval, and opens no request.
@@ -5336,10 +5336,10 @@
             actionsDifferTotal: number;
             /**
              * Current
-             * @description Of those, the ones whose `cmapi.net/policy-digest` is the render's
+             * @description Live policies matching the rendered digest, or null when a render lacks a digest
              * @example 31
              */
-            current: number;
+            current: number | null;
             /**
              * Differing
              * @description Bundle policies whose digest on the cluster is not the render's (at most 20)
@@ -5366,10 +5366,10 @@
             missing: string[];
             /**
              * Ready
-             * @description Of those, the ones whose `status.conditionStatus.ready` is true
+             * @description The number reporting ready, or null while any live policy lacks readiness
              * @example 31
              */
-            ready: number;
+            ready: number | null;
         };
         /** PolicyCheck */
         PolicyCheck: {
@@ -6241,7 +6241,7 @@
             };
             /**
              * Otherswithinseconds
-             * @description This call reloads the process that answered it. Every other API and worker process reads the same files and reloads within this many seconds
+             * @description The local watch interval. Projection delay and running jobs can delay convergence.
              * @example 30
              */
             othersWithinSeconds: number;
@@ -6714,11 +6714,10 @@
             renderedHash: string | null;
             /**
              * State
-             * @description `current` when the two hashes are equal; `outdated` otherwise, which the tiers-rerender operation renders again
+             * @description The observed quota compared with the offered tier. Null until the quota is listed or when there is no applicable quota or offered tier to compare.
              * @example current
-             * @enum {string}
              */
-            state: "current" | "outdated";
+            state: ("current" | "outdated") | null;
             /**
              * Team
              * @description Team, from the label that metadata-keys.yaml names in `teamKey`
@@ -9383,6 +9382,19 @@
                 };
             };
             /**
+             * @description It conflicts with the current state of the object, of an open request or of the Idempotency-Key.
+             *
+             *     Codes: `idempotency-replay`.
+             */
+            409: {
+                headers: {
+                    [name: string]: unknown;
+                };
+                content: {
+                    "application/problem+json": components["schemas"]["ProblemDetail"];
+                };
+            };
+            /**
              * @description The request content is larger than this instance reads; `maxBytes` says how many bytes it reads. Nothing was done.
              *
              *     Codes: `content-too-large`.
@@ -20012,7 +20024,7 @@
             /**
              * @description A service that cmapi depends on is not answering. Try again later; `retryAfter`, when present, says when.
              *
-             *     Codes: `idp-unavailable`.
+             *     Codes: `cluster-unreachable`, `idp-unavailable`.
              */
             503: {
                 headers: {
@@ -20056,10 +20068,7 @@
     core_argocd_webhook: {
         parameters: {
             query?: never;
-            header?: {
-                /** @description `Bearer ` and the cluster's token from Secret cmapi-argocd-webhook, which the cluster's argocd-notifications-secret holds. Required: without it, or with another value, the answer is 401 `webhook-token-invalid`. */
-                Authorization?: string | null;
-            };
+            header?: never;
             path?: never;
             cookie?: never;
         };
@@ -20161,6 +20170,21 @@
              */
             422: {
                 headers: {
+                    [name: string]: unknown;
+                };
+                content: {
+                    "application/problem+json": components["schemas"]["ProblemDetail"];
+                };
+            };
+            /**
+             * @description Too many calls by this caller in the bucket that `x-cmapi-rate-limit` names, or too many new requests for the team. Wait for the seconds in `Retry-After`, which `retryAfter` repeats. Nothing was done.
+             *
+             *     Codes: `rate-limited`.
+             */
+            429: {
+                headers: {
+                    /** @description The seconds to wait before the next call: the same number as `retryAfter`. */
+                    "Retry-After": number;
                     [name: string]: unknown;
                 };
                 content: {
diff -ruN head/cmapi-portal-ui/src/portal/PoliciesTab.tsx r2/cmapi-portal-ui/src/portal/PoliciesTab.tsx
--- head/cmapi-portal-ui/src/portal/PoliciesTab.tsx	2026-12-02 14:57:40
+++ r2/cmapi-portal-ui/src/portal/PoliciesTab.tsx	2026-12-02 15:55:12
@@ -166,7 +166,7 @@
               cells={(c) => {
                 const [bundle, bundleTone] = bundleOf(c), [word, tone] = STATE[c.state](c);
                 return [c.clusterId, c.env, modeOf(c), bundleTone ? <Pill tone={bundleTone}>{bundle}</Pill> : bundle,
-                  c.bundle ? `${c.bundle.ready} / ${c.bundle.expected}` : "—", count(c.counts?.pass), count(c.counts?.fail),
+                  c.bundle ? `${count(c.bundle.ready)} / ${c.bundle.expected}` : "—", count(c.counts?.pass), count(c.counts?.fail),
                   count(c.counts?.warn), count(c.counts?.error), <Pill tone={tone}>{word}</Pill>];
               }}
             />
diff -ruN head/docs/04-api-examples.md r2/docs/04-api-examples.md
--- head/docs/04-api-examples.md	2026-12-02 14:57:40
+++ r2/docs/04-api-examples.md	2026-12-02 16:07:02
@@ -4305,10 +4305,12 @@
 
 `POST /api/v1/webhooks/argocd`
 
-Permission: none, and no token.
+Permission: none. A valid token is necessary.
 
+Set `CMAPI_ARGOCD_HEADER_FILE` to a mode-0600 file containing the sending cluster’s `Authorization: Bearer <token>` header.
+
 ```bash
-curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/webhooks/argocd -H 'Content-Type: application/json' -d '{"application": "cluster-configs-crc", "clusterId": "CRC", "finishedAt": "2026-12-02T10:00:00Z", "healthStatus": "Healthy", "phase": "Succeeded", "revision": "0a1b2c3d4e5f60718293a4b5c6d7e8f901234567", "syncStatus": "Synced"}'
+curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/webhooks/argocd -H @"$CMAPI_ARGOCD_HEADER_FILE" -H 'Content-Type: application/json' -d '{"application": "cluster-configs-crc", "clusterId": "CRC", "finishedAt": "2026-12-02T10:00:00Z", "healthStatus": "Healthy", "phase": "Succeeded", "revision": "0a1b2c3d4e5f60718293a4b5c6d7e8f901234567", "syncStatus": "Synced"}'
 ```
 
 The run sent `POST /api/v1/webhooks/argocd` with this body:
diff -ruN head/docs/13-crc-deployment.md r2/docs/13-crc-deployment.md
--- head/docs/13-crc-deployment.md	2026-12-02 14:57:40
+++ r2/docs/13-crc-deployment.md	2026-12-02 16:05:34
@@ -1004,16 +1004,18 @@
 ```bash
 ( set -euo pipefail
   CLUSTER=CRC                     # the cluster ID, as GET /api/v1/clusters gives it
-  # 1. A random token, written into both Secrets from stdin: never printed, never an argument.
-  python3 -c 'import secrets; print(secrets.token_urlsafe(32), end="")' > "$TMPDIR/cmapi-argocd-token"
-  oc create secret generic cmapi-argocd-webhook -n cmapi --from-file="$CLUSTER=$TMPDIR/cmapi-argocd-token" \
-    --dry-run=client -o yaml | oc apply -f -
-  oc patch secret argocd-notifications-secret -n openshift-gitops --type merge -p \
-    "$(python3 -c 'import json,sys; print(json.dumps({"stringData": {"cmapi-token": open(sys.argv[1]).read()}}))' \
-       "$TMPDIR/cmapi-argocd-token")"
-  rm -f "$TMPDIR/cmapi-argocd-token"
+  # 1. Run in the CRC example context. Keep both token values out of process arguments.
+  umask 077
+  token_dir=$(mktemp -d)
+  trap 'rm -rf -- "$token_dir"' EXIT
+  python3 -c 'import secrets; print(secrets.token_urlsafe(32), end="")' > "$token_dir/token"
+  oc create secret generic cmapi-argocd-webhook -n cmapi --from-file="$CLUSTER=$token_dir/token" \
+    --dry-run=client -o json | oc apply --server-side --field-manager="cmapi-webhook-$CLUSTER" -f -
+  python3 -c 'import json,sys; json.dump({"stringData": {"cmapi-token": sys.stdin.read()}}, sys.stdout)' \
+    < "$token_dir/token" > "$token_dir/patch.json"
+  oc patch secret argocd-notifications-secret -n openshift-gitops --type merge --patch-file="$token_dir/patch.json"
   # 2. The service, the template and the trigger, in the same Argo CD's argocd-notifications-cm.
-  oc apply -n openshift-gitops -f - <<YAML
+  oc apply --server-side --field-manager=cmapi-notifications -n openshift-gitops -f - <<YAML
 apiVersion: v1
 kind: ConfigMap
 metadata: {name: argocd-notifications-cm}
@@ -1043,8 +1045,7 @@
 )
 ```
 
-`oc apply` of the ConfigMap above replaces what the namespace's `argocd-notifications-cm` holds; on an Argo CD with other
-notifications, add the three keys with `oc patch` instead. The body must name the cluster whose token it sends: a token of one
+The `cmapi-notifications` field manager owns the three notification entries it applies. The body must name the cluster whose token it sends: a token of one
 cluster for another is 401 `webhook-token-invalid`. Argo CD retries a 5xx with the same body ("The webhook service will
 automatically retry the request if it fails due to network errors or if the server returns a 5xx status code", the same page),
 and cmapi acts on one body once: the answer to a retry is 200 `duplicate`.
diff -ruN head/scripts/api-examples-doc.py r2/scripts/api-examples-doc.py
--- head/scripts/api-examples-doc.py	2026-12-02 14:57:40
+++ r2/scripts/api-examples-doc.py	2026-12-02 16:01:39
@@ -64,6 +64,9 @@
                 permission = op.get("x-cmapi-permission")
                 out += [f"Permission: `{permission}`." if permission else
                         ("Permission: none. A valid token is necessary." if op.get("security") else "Permission: none, and no token."), ""]
+                if op.get("security") == [{"ArgoClusterBearer": []}]:
+                    out += ["Set `CMAPI_ARGOCD_HEADER_FILE` to a mode-0600 file containing the sending cluster’s "
+                            "`Authorization: Bearer <token>` header.", ""]
                 out += block("bash", op["x-codeSamples"][0]["source"])
                 media = op.get("requestBody", {}).get("content", {}).get("application/json", {})
                 for name in ("withExpiry", "mergePatch"):         # named bodies that the recorded request below does not show
````
