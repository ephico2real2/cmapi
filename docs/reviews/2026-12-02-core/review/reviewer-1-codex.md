# PR #900 · Reviewer 1 · 2026-12-02

**Request changes.** The principal authorization defect is in reload. A single write can pass a permission check, build a plan and submit it under different generations of the rules. Two other release concerns are the exposure of the webhook credential in the installation instructions and the ability of a retried scan to open requests for namespaces outside its original selection.

The findings refer to the original files in `head/`. Source paths beginning with `core/`, `plugins/`, `routers/` or `jobs/` are relative to `head/cmapi/src/cmapi/`. Test references are relative to `head/cmapi/tests/service/`. Each fixed finding names its regression test in the working copy. All tests are **not run**. The required load probe returned `Operation not permitted`, so there was no before/after execution, mutation run or database access. The code graph reported a different project and 30 stale files. The supplied snapshots are the basis of this review.

## Findings and fixes

| Severity | Original location | Scenario and consequence | Fix and regression test in the appendix |
|---|---|---|---|
| **High** | `core/context.py:260`, `routers/__init__.py:37` and `:52`, `plugins/namespaces/router.py:106` | Three attribute stores publish the new rules. Even an instantaneous publication would leave handlers free to read the context again. A permission granted by the old rules can admit a request whose submission then uses the new approval policy, although neither complete configuration would have admitted that combination. | Publish one rules object. FastAPI caches a shallow context snapshot as the shared dependency of the permission check and the handler. The validator stays attached to its pipeline and retains the pod's validator slots. `test_a_reload_during_authorization_pins_the_request` puts the watch precisely between authorization and the handler's read. |
| **High** | `core/reload.py:106`, `:117`, `core/context.py:122`, `:253` | The restart check hashes one set of paths and the loader reopens them. A ConfigMap switch in between can install the new instance's policy configuration alongside adapters built for the old instance. Recording the earlier hashes misidentifies what is running. A later 409 cannot undo that publication. | Collect an immutable private copy of the named config files, pin the Kubernetes projection during collection, and compare the collected hashes to the source. Use those same bytes at startup and for restart checks, validation and loading. `test_files_switch_after_restart_check` changes the live instance file at loader entry. |
| **High** | `docs/13-crc-deployment.md:1008` and `:1011` | The documented command expands token-bearing JSON into the patch process's argument list. A predictable temporary filename also inherits the operator's umask and can survive command failure. Possession grants the cluster's webhook authority. Applying a new one-key Secret from the same field manager can also remove keys that manager previously owned for other clusters. | Use a private temporary directory with exit cleanup, stream the patch through stdin and use a separate field manager per cluster. `test_setup_keeps_secret_material_out_of_arguments_and_shared_temp_paths` checks the guide without executing any deployment command. |
| **High · security** | `core/argocd_webhook.py:82–95` | Authentication accepts a partial inventory. A failed read or a projection switch can hide the other installation of the same credential. Uniqueness across the complete Secret is the property that identifies a cluster. | Read the projected generation, bound the read itself, and fail closed if any candidate cannot be read or the generation changes. `test_a_partial_token_directory_never_authenticates` exercises an incomplete inventory with a harmless fixture. |
| **Medium** | `plugins/adoption/router.py:211–224`, `:238–242` | Child keys protect each namespace individually. The parent's payload and original selection are never recorded. A retry can pick up a newly opted-in namespace, omit a now-managed one, or use the same key with a disjoint explicit list. Individual requests can commit before the final scan audit. | Migration 0016 records the caller, key, fingerprint and frozen selection. The winner commits the selection and a start audit before submitting children. Replays authorize the caller again, reuse the selection and look up existing children before checking live eligibility. Unfinished children still go through ordinary planning. `test_retry_keeps_the_original_selection` checks selection drift, the audit, original request IDs and the 409 for a different payload. |
| **Medium** | `plugins/adoption/router.py:245`, `core/pipeline.py:795` | A custom role with only the documented `adoption:write` grant gets past the scan's environment check and then gets refusals for every plan because the single-namespace planner asks for `namespaces:write`. The supplied operator role masks this. | Pass the scan's permission to the planner's environment check. Single adoption keeps its existing permission. `test_scan_only_role_can_plan_in_its_environment`. |
| **Medium · security** | `main.py:229`, `routers/webhooks.py:203` and `:228`, `core/argocd_webhook.py:183–193` | Each authenticated, distinct delivery can insert a row and lock all waiting requests in the cluster. Body limits and byte-for-byte deduplication place no bound on the frequency of that work. Synchronous Secret I/O also occupies the event loop before authentication. | Apply the configured write rate to a separate bucket for each authenticated cluster on each replica, before reading the body. Move file I/O to the thread pool. A caller without a valid token cannot spend a cluster's bucket. `test_cluster_bucket_is_checked_before_parsing`. |
| **Medium** | `routers/webhooks.py:238`, `core/argocd_webhook.py:197`, `jobs/watch_sync.py:128` and `:348` | Name matching alone can wake a job for an apply-mode cluster. That handler can apply already-approved objects or perform an already-confirmed prune. A Flux delivery likewise does not belong to an Argo Application. This goes beyond the documented early read. | Match the cluster's effective delivery mode, including its local override. Record an ignored receipt for ineligible delivery modes. `test_apply_mode_is_outside_the_notification_scope`. |
| **Medium · security** | `core/argocd_webhook.py:129` and `:158` | The routing identifiers go through the truncation helper for display fields. A name longer than the limit can compare equal to a different, valid maximum-length name. | Require the full input identifiers to match the validated values. Keep bounds for diagnostic fields. `test_identifier_fields_are_matched_in_full`. |
| **Medium** | `routers/webhooks.py:180–191`, `test_api_standard.py:154` | The generated operation declares an optional Authorization parameter and no credential scheme. Conforming clients can omit the credential, as the committed curl example does. The S3 exception even passes when the webhook's 401 disappears. | Declare a distinct HTTP bearer scheme, retain the route's 404/401 behavior, and require the scheme and exact webhook 401 in S3. OIDC-specific errors still belong to the OIDC routes. `test_operation_declares_the_cluster_bearer`. |
| **Medium** | `core/context.py:154`, `core/clients/policyreports.py:145`, `plugins/policies/router.py:260` (row lookup) | Report caches copy the bundle on construction. A tier change that adds or removes a generated policy name leaves existing caches filtering with the old names. New failures lose detail and an already cached row can reference a removed key and raise a server error. | Check that the projection names match before consuming a report snapshot. The registry replaces and relists a mismatched report cache with its existing client. `test_registry_replaces_a_report_cache_for_another_policy_set`. |
| **Medium** | `plugins/policies/router.py:186`, `:242`, `core/clients/policyreports.py:255` | Report kinds can finish listing before ValidatingPolicies. The old code initializes counters for every policy and can serve zeros or stale results without establishing which policies are live. Independently, absent readiness on a live policy contributes zero to a numeric readiness total. | Withhold report counts until policy inventory is known. Expose a nullable ready total and show an em dash in the portal when any contributing readiness is unknown. `test_report_readiness_requires_the_policy_inventory` and `test_missing_policy_readiness_keeps_the_total_unknown`. |
| **Medium** | `core/reload.py:117–121`, `core/configfile.py:128`, `core/policygen.py:457` | Removing a required rules file or failing the bundle renderer can raise outside the route's ConfigError handler. The old objects survive, but the API returns 500 and the refusal audit and failed-file metric can be lost. Reverting exactly to the running files can leave the failure gauge set because the watch returns early. | Convert configuration read/build failures into audited reload refusals. Let the watch clear a previous refusal when the running files return. `test_missing_required_file_is_an_invalid_reload` and `test_watch_clears_failure_on_exact_rollback`. |
| **Medium** | `core/context.py:140` and `:262` | The pod identity metric truncates a concatenated label at 200 characters and excludes files outside `cfg.hashes`. Different running generations can appear identical during a staggered rollout. | Hash the complete sorted snapshot hash map, including absent files. `test_metric_identifies_the_entire_file_set`. |

## Endpoint conclusions

**Argo CD.** Both deployment forms mount the optional `cmapi-argocd-webhook` Secret as a directory. Head reads it per call, keeps cluster-ID filenames and compares every configured credential using `hmac.compare_digest`. Zero usable files gives 404. With a complete, stable inventory two matches give 401. Body access follows authentication. The documented raw body schema is OpenAPI metadata, not a FastAPI body dependency. A different in-range cluster in the body is refused before database access. See `deploy/helm/cmapi/templates/api.yaml:93`, `deploy/manifests/components/cmapi/20-api.yaml:165`, `core/argocd_webhook.py:111`, `core/docs.py:405`, `routers/webhooks.py:203–228`. Python describes the comparison as avoiding “content-based short circuiting behaviour” and documents a length caveat. This is a claim about each comparison, not uniform latency for an HTTP request. [Python hmac, accessed 2026-12-02](https://docs.python.org/3/library/hmac.html#hmac.compare_digest)

Head sends the Bearer challenge for missing, malformed and invalid tokens through `core/auth.py:233`. RFC 6750 §3.1 recommends 401 for an invalid token. For missing credentials or an unsupported method it says the server “SHOULD NOT include an error code or other error information.” The shipped always-invalid_token header is therefore a documented local choice, not a requirement of that RFC. OpenAPI 3.1 says of an Authorization header parameter that “the parameter definition SHALL be ignored.” [RFC 6750 §3.1, October 2012](https://datatracker.ietf.org/doc/html/rfc6750#section-3.1) · [OpenAPI 3.1 §4.8.12, accessed 2026-12-02](https://spec.openapis.org/oas/v3.1.0.html#parameter-object)

The sender constructs its own headers using `retryReq.Header.Set(header.Name, header.Value)`. Its supplied template and default transport provide no delivery identifier. The sender documentation says it “will automatically retry the request if it fails due to network errors”. In head the delivery key is the SHA-256 of the exact body. The PostgreSQL insert comes first, with a unique provider/key, in the scheduling transaction. A second identical body has no side effects during retention (seven days, then daily pruning). Different serialization or a later sync can produce a new key. A cluster credential authorizes a scheduling hint for any matching Application in that cluster. There is no revision-to-request binding. The configured cluster-wide root can legitimately match several namespaces. The handler writes an event and job time. The worker makes the lifecycle decision from Git and the cluster. A queued receipt stores only the first request ID for a later duplicate reply. See `core/argocd_webhook.py:163–165,183–214`, `core/db/repo.py:415–419`, `core/webhooks.py:55,217`, `jobs/watch_sync.py:103–206`. [Notifications engine implementation, accessed 2026-12-02](https://github.com/argoproj/notifications-engine/blob/master/pkg/services/webhook.go) · [Argo CD Webhook service, accessed 2026-12-02](https://argo-cd.readthedocs.io/en/stable/operator-manual/notifications/services/webhook/#retry-behavior)

**Body size.** The default is 1 MiB, configurable through `http.maxRequestBodyBytes`. The global ASGI middleware can reject a declared oversized body before the route runs and counts actual chunks before returning them to the parser. A length-only 413 can precede authentication without reading the body. There is no application rate bucket for this route in head. See `main.py:298–301`, `core/bodylimit.py:72–96`, `core/http_settings.py:24`. Re-reading a mounted Secret sees kubelet's current projection. The upstream model is an “eventually-consistent approach.” [Kubernetes Secrets, accessed 2026-12-02](https://kubernetes.io/docs/concepts/configuration/secret/#using-secrets-as-files-from-a-pod)

**Reload.** The route checks `admin:reload`, calls the process's reloader and audits reloads, no-ops and handled refusals. Both triggers serialize writers. In a stable directory the five rules files rebuild together, an ordinary validation error preserves the old runtime, and changing any tracked restart file yields 409. Settings and running adapters derived from those files stay fixed. A validator shares the previous slot pool. The worker watches between jobs. A request's approval requirement is stored on its row and subsequent decisions use the ledger, a row lock and the approver's current permission. See `routers/admin.py:161–196`, `core/reload.py:43–46,104–126`, `core/context.py:253–262`, `worker.py:225,235`, `core/pipeline.py:944–966`, `routers/requests.py:176–184`.

Across pods **different authorization answers are possible**, including acceptance by a pod still running a revoked grant. The shipped policy promises convergence. There is no distributed publication barrier or instantaneous revocation guarantee. The patch addresses a request mixing generations within one process. Kubernetes says “projected keys are eventually updated as well” and describes both kubelet sync and cache propagation delay. A worker running a long job can also exceed 30 seconds. Helm configuration checksums trigger rolling restarts on chart changes. [Kubernetes ConfigMaps, accessed 2026-12-02](https://kubernetes.io/docs/concepts/configuration/configmap/#mounted-configmaps-are-updated-automatically)

**Adoption.** Dry run defaults to true, returns 200, opens no request and still records a scan audit. An explicit write needs a key, returns 202, selects up to 25 sorted names, and reports individual refusals. The input filter accepts at most 200 names. Discovery and the unfiltered overflow list can exceed 25. The child uses a SHA-256 derived from the scan key and namespace, caller-scoped idempotency, a request fingerprint, an ordinary approval decision and an open-namespace unique index. Concurrent submissions cannot create two open requests for one namespace. The existing request key lasts 24 hours. A managed namespace fails eligibility on a new plan. Audit records for each submitted child share its transaction. See `plugins/adoption/router.py:171–185,193–255`, `core/models.py:407`, `plugins/namespaces/router.py:77–118`, `core/db/repo.py:147–162`, `core/db/models.py:269`, `core/pipeline.py:795–808,961–967`. The draft cited by the decision record says a key “MUST NOT be reused with another request with a different request payload.” The patch uses cmapi's existing conflict code. [Idempotency-Key draft 07 §2.2, 2025-10-15](https://datatracker.ietf.org/doc/html/draft-ietf-httpapi-idempotency-key-header-07#section-2.2)

**Human approval is the default, with an intentional exception.** The shipped policy permits automatic approval when a configured auto-approval policy explicitly matches the adoption plugin and its other conditions hold. A broad policy cannot accidentally match adoption. The scan's prose overstates the guarantee. The patch retains the ordinary policy engine. See `core/approvals.py:308` and the design's “unless the policy” qualification in [technical design, line 1824](../head/docs/02-technical-design-v2.md#L1824) and [configuration, lines 930–931](../head/docs/18-configuration.md#L930), reviewed 2026-12-02.

**Reads.** All three routes declare and enforce `objects:read`. Policy rows check each cluster's environment, restrict report results to managed namespaces and restrict policy names to the rendered bundle. The response's policy configuration gives instance-wide environment modes by design. Failing details are sorted and limited to 20 per policy. Counts include capped rows and sum observed contributors. Each cluster's state distinguishes absent observations. The cluster and policy arrays are bounded by inventory rather than by a fixed page size. See `plugins/policies/router.py:82–145,211–280`, `core/models.py:1035`, [technical design, line 2040](../head/docs/02-technical-design-v2.md#L2040), reviewed 2026-12-02.

The resolved tier catalog is intentionally instance-wide for a caller holding the read grant, including the one-tier detail. Live namespace rows check the grant in the cluster's environment before reading cached resources. The response uses a signed cursor, a default page of 50, a maximum of 200, and facets over visible rows. Unknown tier gives 404, unserved environment gives 422. Hash values may be null. The rerender operation treats a missing rendered hash as outdated. See `plugins/tiers/__init__.py:35–46,62–83,92–115,127–147` and the separate catalog and namespace policies in [technical design, lines 1399–1401](../head/docs/02-technical-design-v2.md#L1399), reviewed 2026-12-02. RFC 9110 describes 404 as “did not find a current representation for the target resource”. [RFC 9110 §15.5.5, June 2022](https://www.rfc-editor.org/rfc/rfc9110#section-15.5.5)

## Test review

The five new modules contain 31 test functions, or 34 cases after parameterization. The table gives the expected sensitivity of each assertion from inspection. It does not claim measured mutation scores. Several checks have overlapping guards, so removing one guard need not turn the suite red.

| Original test file and lines | What would be detected, and what can survive |
|---|---|
| `test_argocd_webhook_26.py:88` | Checks due time, a real worker cycle, duplicate event count and a later sync. Only the digest prefix was asserted. The patch checks the exact digest. |
| `:116` | Different-cluster dispatch is exercised. The same-cluster wrong-Application branch is skipped for the fixture's cluster-wide root. The patch selects a namespace-specific template and always executes it. |
| `:129` (four cases), `:140` | Missing, wrong, unsupported and empty credentials must return the challenge and leave the DB and job untouched. A token/body mismatch must leave the job untouched. Neither test distinguishes ordinary equality from constant-time comparison. |
| `:149,157` | Checking a hidden file with an ordinary filename mismatch can still give 401. Malformed JSON proves parser ordering, but reading bytes before authentication would survive. The patch observes body acquisition and each digest comparison independently. |
| `:166,172` | Duplicate credential rejects a CRC body and the absent/empty mounts disable the receiver. The tests do not force rotation during enumeration, partial reads, a positive rotation, or both possible duplicate-token cluster names. |
| `test_reload_26.py:52,69,86` | New tier and pipeline, unchanged reload, audit, invalid multi-file rollback, failure gauge and a stable restart-file refusal have observable assertions. A mixed request, a mount switch during loading or an invalid file outside the caught exception type can survive. |
| `:98,114` | Direct watch passes verify change detection and suppression of repeated warnings. Non-admin is refused. These do not exercise a timed thread, a second process, or live revocation. |
| `test_adoption_scan_26.py:49,61` | Default preview and zero requests/PRs are asserted. Writes, default approval state, IDs, distinct-key conflicts and completion audit are checked. Stable membership masks the missing parent-key record. The default-role fixture also has both write grants. |
| `:82,88` | Missing key and mixed eligibility produce distinct observable refusals. The mixed list is a dry run. |
| `:97,105,112` | The slice and overflow list are exercised with a patched limit of one. Changing the production constant could pass; the patch also asserts 25. A requester is refused, and repeated dryRun is rejected before a write. |
| `test_policies_bundle_26.py:24,39,48` | Checks exact failing rows/counts, version/hash, ready/current, changed digest and missing policy. The seeded readiness values are known and the policy inventory has been listed. |
| `:66,78,88,99` | Missing Kyverno, environment filters, the 20-row cap with 25 counted, and denied permission have concrete assertions. These do not cover a missing policy inventory with otherwise healthy reports, or a running cache following a changed bundle. |
| `test_tiers_one_26.py:20,32,40,59` | Tests instance-catalog detail, 404/422, current/outdated hashes, facets, state filtering, and a scoped reader with an empty namespace result. No multi-page traversal, missing quota watch, or permissionless tier-detail call in these four. |

**Invariant changes.** S1 admits two imperative verbs used by real endpoints (`test_api_standard.py:45–49`). The other S1 checks still apply. S3's narrow route/code exception is understandable for the custom authentication implementation but masks the missing OpenAPI scheme and permits a missing 401 (`:131–155`). The patch enforces both at that exact operation. The public-route list is a list of exemptions from *OIDC*, not authorization to submit unsigned or unauthenticated deliveries (`test_review_c_authz.py:15–26,64`). The dedicated webhook tests supply the runtime 401/404 checks. The sample recorder substitutes a placeholder for the outbound Authorization value before storing examples (`test_api_samples.py:46–56`).

## Low findings · report only

- `routers/admin.py:85` calls 30 seconds an upper bound for other processes. It is a local polling interval. Projection delay and worker job duration make the public field misleading.
- `plugins/adoption/router.py:201–203` promises a human for every request. The documented explicit adoption-policy exception also applies to scans.
- `core/argocd_webhook.py:191–199` selects and locks all waiting requests on the cluster before filtering by Application. Distinct Applications can unnecessarily serialize. The rate fix limits the frequency of this work.
- `plugins/policies/router.py:127–143` builds and sorts all retained failing details before taking 20. The response is bounded per policy, while peak aggregation memory scales with all selected clusters' retained rows.

## Verification and patch

The patch is relative to the original tree, with `a/` and `b/` path prefixes. The complete fix code and regression tests are reproduced below. The patch was reconstructed against head in memory and matched all 25 edited files byte for byte. The changed Python sources parsed successfully. The PostgreSQL migration, replica behavior, live Secret projection, emitted contract and tests have no runtime verification in this review. The contract and portal type changes were synchronized from the schema edits by inspection, and the repository's documentation generator produced the updated examples page. Pre-existing child idempotency rows still work after upgrade. A scan that started on an older binary has no recoverable original selection, so the stronger parent-level guarantee begins with scans started on a patched replica.

The Kubernetes patch-command reference and the pinned wg-policy-prototypes file URL were unavailable through the web reader. No claim of independent verification of those two pages is made. The deployment commands in the guide were reviewed as text. [Standalone patch](codex-fix.diff)

## Full patch


````diff
--- a/cmapi-portal-ui/src/api/schema.generated.ts
+++ b/cmapi-portal-ui/src/api/schema.generated.ts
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
@@ -9375,6 +9375,19 @@
              *     Codes: `cluster-not-found`.
              */
             404: {
+                headers: {
+                    [name: string]: unknown;
+                };
+                content: {
+                    "application/problem+json": components["schemas"]["ProblemDetail"];
+                };
+            };
+            /**
+             * @description It conflicts with the current state of the object, of an open request or of the Idempotency-Key.
+             *
+             *     Codes: `idempotency-replay`.
+             */
+            409: {
                 headers: {
                     [name: string]: unknown;
                 };
@@ -20056,10 +20069,7 @@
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
@@ -20161,6 +20171,21 @@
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
--- a/cmapi-portal-ui/src/portal/PoliciesTab.tsx
+++ b/cmapi-portal-ui/src/portal/PoliciesTab.tsx
@@ -166,7 +166,7 @@
               cells={(c) => {
                 const [bundle, bundleTone] = bundleOf(c), [word, tone] = STATE[c.state](c);
                 return [c.clusterId, c.env, modeOf(c), bundleTone ? <Pill tone={bundleTone}>{bundle}</Pill> : bundle,
-                  c.bundle ? `${c.bundle.ready} / ${c.bundle.expected}` : "—", count(c.counts?.pass), count(c.counts?.fail),
+                  c.bundle ? `${count(c.bundle.ready)} / ${c.bundle.expected}` : "—", count(c.counts?.pass), count(c.counts?.fail),
                   count(c.counts?.warn), count(c.counts?.error), <Pill tone={tone}>{word}</Pill>];
               }}
             />
--- a/cmapi/contract/openapi.json
+++ b/cmapi/contract/openapi.json
@@ -8322,12 +8322,19 @@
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
@@ -11385,6 +11392,11 @@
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
@@ -15348,6 +15360,27 @@
               }
             },
             "description": "What the path names is not known.\n\nCodes: `cluster-not-found`."
+          },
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
           },
           "413": {
             "content": {
@@ -33603,29 +33636,6 @@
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
@@ -33768,18 +33778,56 @@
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
+            "source": "curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/webhooks/argocd -H \"Authorization: Bearer $TOKEN\" -H 'Content-Type: application/json' -d '{\"application\": \"cluster-configs-crc\", \"clusterId\": \"CRC\", \"finishedAt\": \"2026-12-02T10:00:00Z\", \"healthStatus\": \"Healthy\", \"phase\": \"Succeeded\", \"revision\": \"0a1b2c3d4e5f60718293a4b5c6d7e8f901234567\", \"syncStatus\": \"Synced\"}'"
           }
         ],
         "x-plugin-version": "0.2.0"
--- a/cmapi/src/cmapi/core/argocd_webhook.py
+++ b/cmapi/src/cmapi/core/argocd_webhook.py
@@ -79,20 +79,24 @@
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
+    if generation != tokens_dir and projection.resolve() != generation:
+        return {}
     return out
 
 
@@ -160,6 +164,8 @@
                for f, v in (("clusterId", cluster_id), ("application", application)) if not v]
     if missing:
         raise Problem(422, "validation-failed", "The notification does not name its cluster and Application", missing)
+    if payload["clusterId"] != cluster_id or payload["application"] != application:
+        raise Problem.unprocessable("validation-failed", "Invalid cluster or Application identifier")
     return Notification("sha256:" + hashlib.sha256(body).hexdigest(), cluster_id, application,
                         _text(payload.get("revision"), 64), _text(payload.get("phase"), 20),
                         _text(payload.get("syncStatus"), 20), _text(payload.get("healthStatus"), 20))
@@ -173,7 +179,7 @@
     reason: str
 
 
-def receive(s: Session, n: Notification, *, template: str) -> Receipt:
+def receive(s: Session, n: Notification, *, template: str | None) -> Receipt:
     """Record the delivery once, then move the waiting read of each request that the notified Application delivers to now, in
     the caller's one transaction. The insert comes first and takes the delivery's key, as the Git webhook's does
     (core/webhooks.py, receive): a second delivery of the same body waits for the first transaction and finds the row.
@@ -187,6 +193,10 @@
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
--- a/cmapi/src/cmapi/core/context.py
+++ b/cmapi/src/cmapi/core/context.py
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
@@ -65,6 +71,18 @@
     # stops the start; an engine with no adapter in this build answers 503 operations-engine-unavailable at POST.
     operations: Operations = field(default_factory=lambda: Operations.from_integrations(None))
     reloader: Any = None                # core/reload.py Reloader: POST /admin/reload and the watch of the config files
+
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
 
     def auto_paused(self, session: Any = None) -> bool:
         """Whether an admin paused auto-approval. With `session`, read in the caller's transaction: pipeline.submit holds a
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
@@ -154,17 +179,17 @@
         current = running[0].bundle if running and running[0].bundle else policy_bundle
         return ReportCache(client, current.for_environment(env), max_rows=cfg.policy.max_results_per_cluster)
 
-    capacity_cfg = _yaml(settings.config_dir / "capacity.yaml")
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
@@ -210,21 +235,21 @@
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
 
 
@@ -240,7 +265,7 @@
                         policy=cfg.policy, environments=cfg.allowed_environments, bundle=bundle, slots=slots)
 
 
-def replace_rules(ctx: AppContext) -> None:
+def replace_rules(ctx: AppContext, config_dir: Path) -> None:
     """core/reload.py's swap: load every file and check it as the start does, then put the new rules in place of the running
     ones. Raises ConfigError and changes nothing when a file is not valid. Only the files that core/reload.py reloads may
     differ from the start's (it refuses the others first), so what instance.yaml configures (the Git host, the sign-in, the
@@ -250,13 +275,11 @@
     request that runs across the swap plans with one whole set, the old or the new. The validator's slots are the running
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
+    ctx.rules = Rules(cfg, pipeline, policy_bundle)
--- a/cmapi/src/cmapi/core/db/__init__.py
+++ b/cmapi/src/cmapi/core/db/__init__.py
@@ -84,7 +84,7 @@
             return str(exc)
 
 
-REQUIRED_REVISION = "0015"    # the Git webhook records its deliveries in 0015's webhook_deliveries (#783); 0014: decisions (#780)
+REQUIRED_REVISION = "0016"    # adoption scan selections
 
 
 FUTURE_REVISION = re.compile(r"([0-9]{4})(?:_[a-z0-9_]+)?")   # the repository's convention: four digits, counting up
--- /dev/null
+++ b/cmapi/src/cmapi/core/db/migrations/versions/0016_adoption_scans.py
@@ -0,0 +1,28 @@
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
--- a/cmapi/src/cmapi/core/db/models.py
+++ b/cmapi/src/cmapi/core/db/models.py
@@ -120,6 +120,15 @@
     created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
 
 
+class AdoptionScanRow(Base):
+    __tablename__ = "adoption_scans"
+    caller: Mapped[str] = mapped_column(String(100), primary_key=True)
+    key: Mapped[str] = mapped_column(String(100), primary_key=True)
+    fingerprint: Mapped[str] = mapped_column(String(64))
+    candidates: Mapped[list[str]] = mapped_column(JSONB)
+    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
+
+
 class AuditEventRow(Base):
     __tablename__ = "audit_events"
     id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
--- a/cmapi/src/cmapi/core/docs.py
+++ b/cmapi/src/cmapi/core/docs.py
@@ -1023,7 +1023,7 @@
     The check is a dependency of the whole router (main.py, api_app), so the document's `security` says which operations."""
     for ops in spec["paths"].values():
         for op in ops.values():
-            if isinstance(op, dict) and op.get("security"):
+            if isinstance(op, dict) and op.get("security") and op["security"] != [{"ArgoClusterBearer": []}]:
                 add_problem(op, "unauthenticated")
                 add_problem(op, "idp-unavailable")
 
--- a/cmapi/src/cmapi/core/models.py
+++ b/cmapi/src/cmapi/core/models.py
@@ -883,7 +883,7 @@
     expected: int = Field(description="The policies of the bundle for the cluster's environment", examples=[31])
     live: int = Field(description="Of those, the ones on the cluster", examples=[31])
     current: int = Field(description="Of those, the ones whose `cmapi.net/policy-digest` is the render's", examples=[31])
-    ready: int = Field(description="Of those, the ones whose `status.conditionStatus.ready` is true", examples=[31])
+    ready: int | None = Field(description="The number reporting ready, or null while any live policy lacks readiness", examples=[31])
     missing: list[str] = Field(description="Bundle policies that are not on the cluster (at most 20 names)", examples=[[]])
     differing: list[str] = Field(description="Bundle policies whose digest on the cluster is not the render's (at most 20)",
                                  examples=[[]])
--- a/cmapi/src/cmapi/core/pipeline.py
+++ b/cmapi/src/cmapi/core/pipeline.py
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
--- a/cmapi/src/cmapi/core/registry.py
+++ b/cmapi/src/cmapi/core/registry.py
@@ -661,6 +661,16 @@
                         st.nodes.start()
                 self._fingerprints[cluster_id] = fp
                 adopted = True
+            elif st.reports is not None and self.reports_factory is not None:
+                # A rules reload can add/remove generated policy names. Reduced reports
+                # discarded rows outside the old bundle, so relist with a fresh watch.
+                replacement = self.reports_factory(st, st.client)
+                if replacement is not None and replacement.bundle.keys() != st.reports.bundle.keys():
+                    if self.start_caches:
+                        replacement.start()
+                    previous = st.reports
+                    st.reports = replacement
+                    previous.stop()
             # Cache setup can still fail after the probe. Publish only the completed check.
             return self._set(st, "connected", usage, version, secret, trust, probed=True, usage=usage)
         except Exception as exc:                           # the remote check ran, even if cache setup then failed
--- a/cmapi/src/cmapi/core/reload.py
+++ b/cmapi/src/cmapi/core/reload.py
@@ -29,13 +29,16 @@
 from __future__ import annotations
 
 import hashlib
+import json
 import threading
+from contextlib import contextmanager
+from tempfile import TemporaryDirectory
 from dataclasses import dataclass, field
 from pathlib import Path
 from typing import TYPE_CHECKING, Any
 
 from cmapi.core.configfile import ConfigError
-from cmapi.core.observability import CONFIG_RELOAD_FAILED, log
+from cmapi.core.observability import CONFIG_INFO, CONFIG_RELOAD_FAILED, log
 
 if TYPE_CHECKING:
     from cmapi.core.context import AppContext
@@ -61,6 +64,36 @@
     return out
 
 
+def publish_config_hash(hashes: dict[str, str | None]) -> None:
+    digest = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
+    CONFIG_INFO.clear()
+    CONFIG_INFO.labels(digest).set(1)
+
+
+@contextmanager
+def config_snapshot(config_dir: Path, metadata_keys: Path):
+    """Hash and load the same private copy. Pin Kubernetes' projected directory during collection."""
+    projected = config_dir / "..data"
+    source = projected.resolve() if projected.is_symlink() else config_dir
+    with TemporaryDirectory(prefix="cmapi-config-") as tmp:
+        directory = Path(tmp)
+        for name in (*RELOADED, *RESTART):
+            path = metadata_keys if name == "metadata-keys.yaml" else config_dir / name
+            if path.parent == config_dir:
+                path = source / path.name
+            try:
+                data = path.read_bytes()
+            except FileNotFoundError:
+                continue
+            except OSError as exc:
+                raise ConfigError([f"{name}: cannot read configuration ({type(exc).__name__})"]) from None
+            (directory / name).write_bytes(data)
+        hashes = file_hashes(directory, directory / "metadata-keys.yaml")
+        if hashes != file_hashes(config_dir, metadata_keys) or (projected.is_symlink() and projected.resolve() != source):
+            raise ConfigError(["config: files changed while being collected, retry the reload"])
+        yield directory, hashes
+
+
 class ReloadRefused(Exception):
     """The files cannot be reloaded: `problems` (not valid) or `restart` (a file that needs a restart changed)."""
 
@@ -90,8 +123,7 @@
     last refused set of hashes, so a watch logs a refusal once and not every WATCH_SECONDS."""
 
     def __init__(self, ctx: "AppContext", running: dict[str, str | None]):
-        """`running`: the files' hashes read before the running configuration was loaded from them. Read before, so a file
-        that changes while it loads differs from them, and the next watch reloads it, never the reverse."""
+        """Content hashes of the same snapshot that supplied the running adapters and rules."""
         self.ctx = ctx
         self.lock = threading.Lock()
         self.running = running
@@ -108,19 +140,29 @@
             if not changed:
                 self._cleared()
                 return ReloadResult("unchanged", [], now)
-            restart = [n for n in changed if n in RESTART]
             try:
-                if restart:
-                    raise ReloadRefused(restart=restart)
-                from cmapi.core.context import replace_rules     # the context module imports this one
+                from cmapi.core.context import replace_rules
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
+                        replace_rules(self.ctx, directory)
                 except ConfigError as exc:
                     raise ReloadRefused(problems=list(exc.problems)) from None
+                except FileNotFoundError as exc:
+                    raise ReloadRefused(problems=[f"{Path(exc.filename).name}: required file missing"]) from None
+                except (ValueError, TypeError, KeyError, AttributeError) as exc:
+                    raise ReloadRefused(problems=[f"config: invalid configuration ({type(exc).__name__})"]) from None
             except ReloadRefused as exc:
                 self._refused_with(now, exc, trigger)
                 raise
             self.running = now
+            publish_config_hash(now)
             self._cleared()
             log.info("config_reloaded", trigger=trigger, changed=changed, hashes={n: now[n] for n in changed})
             return ReloadResult("reloaded", changed, now)
@@ -129,7 +171,7 @@
         """The watch's pass: reload when the files changed since the last load or refusal. A refusal is logged by reload."""
         s = self.ctx.settings
         now = file_hashes(s.config_dir, s.metadata_keys_path)
-        if now == self.running or now == self._refused:
+        if now == self._refused or (now == self.running and self._refused is None):
             return
         try:
             self.reload(trigger="watch")
@@ -145,7 +187,7 @@
         self._failed_files = files
         if hashes != self._refused:
             log.warning("config_reload_refused", trigger=trigger, restart=exc.restart, problems=exc.problems[:20])
-        self._refused = hashes
+        self._refused = None if any("changed while being collected" in p for p in exc.problems) else hashes
 
     def _cleared(self) -> None:
         for f in self._failed_files:
--- a/cmapi/src/cmapi/plugins/adoption/router.py
+++ b/cmapi/src/cmapi/plugins/adoption/router.py
@@ -19,18 +19,20 @@
 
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
+from cmapi.core.db.repo import IDEMPOTENCY_HOURS, AuditRepo, fingerprint
 from cmapi.core.docs import DocumentedRouter
 from cmapi.core.errors import Problem
 from cmapi.core.git.base import GitUnavailable, IncompleteList
 from cmapi.core.identity.claims import Identity
 from cmapi.core.models import AdoptBody, AdoptionList, AdoptionScanBody, AdoptionScanView, ChangeRequest, PlanView
-from cmapi.core.pipeline import not_adoptable
 from cmapi.core.rejections import refusals
 from cmapi.core.sync import application_name
 from cmapi.plugins.namespaces.router import WRITE_PROBLEMS, _idem, _replay, _submit
@@ -52,13 +54,18 @@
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
@@ -185,11 +192,31 @@
     return hashlib.sha256(f"adoption-scan\n{key}\n{ns}".encode()).hexdigest()
 
 
+def _scan_selection(c: AppContext, who: Identity, key: str, payload: dict, candidates: list[str] | None) -> list[str] | None:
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
+        return selection.candidates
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
@@ -208,16 +235,18 @@
     key = _idem(key, dry_run)
     names = body.namespaces if body and body.namespaces is not None else None
     justification = body.justification if body else None
-    standings = {s.name: s for s in _standings(c, who, cluster_id, SCAN_PERMISSION)}
-    candidates = sorted(n for n, s in standings.items() if s.state == "candidate") if names is None else sorted(set(names))
+    _authorized_environment(c, who, cluster_id, SCAN_PERMISSION)
+    payload = {"cluster": cluster_id, "namespaces": names, "justification": justification}
+    candidates = _scan_selection(c, who, key, payload, None) if key else None
+    if candidates is None:
+        standings = _standings(c, who, cluster_id, SCAN_PERMISSION)
+        candidates = sorted(s.name for s in standings if s.state == "candidate") if names is None else sorted(set(names))
+        if key:
+            candidates = _scan_selection(c, who, key, payload, candidates)
+            assert candidates is not None
     planned, rest = candidates[:SCAN_MAX], candidates[SCAN_MAX:]
     items = []
     for ns in planned:
-        where = standings.get(ns)
-        if where is None or where.state != "candidate":
-            items.append(_refused(ns, not_adoptable(ns, where) if where else
-                                  Problem(404, "object-not-found", f"{ns} is not a namespace of {cluster_id}")))
-            continue
         items.append(_scan_one(c, who, cluster_id, ns, dry_run, key, justification))
     with c.db.session() as s:
         AuditRepo(s).record(who, "adoption.scan", cluster_id, {"dryRun": dry_run, "candidates": len(candidates),
@@ -243,7 +272,7 @@
                     "planHash": None, "findings": None, "approval": None, "problem": None}
         with refusals(c, who, cluster_id, ns, "adopt", dry_run=dry_run, plugin="adoption"):
             plan = c.pipeline.plan_adoption(who, cluster_id, ns, own_application=_own_application(c, cluster_id, ns),
-                                            labels=None, annotations=None)
+                                            labels=None, annotations=None, permission=SCAN_PERMISSION)
         view = plan.view()
         summary = {"planHash": view["planHash"], "findings": len(view["findings"]), "approval": view["approval"]}
         if dry_run:
--- a/cmapi/src/cmapi/plugins/policies/router.py
+++ b/cmapi/src/cmapi/plugins/policies/router.py
@@ -184,8 +184,9 @@
     differing = [n for n in on if bundle[n].digest and live[n].digest != bundle[n].digest]
     want = ACTIONS.get(mode, [])
     actions_differ = [n for n in on if bundle[n].generated and list(live[n].actions) != want]
+    readiness = [live[n].ready for n in on]
     view = {"expected": len(bundle), "live": len(on), "current": len(on) - len(differing),
-            "ready": sum(1 for n in on if live[n].ready), "missing": missing[:NAMES_MAX], "differing": differing[:NAMES_MAX],
+            "ready": None if None in readiness else readiness.count(True), "missing": missing[:NAMES_MAX], "differing": differing[:NAMES_MAX],
             "actionsDiffer": actions_differ[:NAMES_MAX], "actionsDifferTotal": len(actions_differ)}
     actions = sorted({a for n in on for a in live[n].actions})
     return view, actions, bool(missing or differing or actions_differ)
@@ -217,6 +218,9 @@
     reports, cache = st.reports, st.cache
     if reports is None:
         return unknown("loading", "the report cache has not started")
+    bundle = c.bundle.for_environment(env) if c.bundle else {}
+    if reports.bundle.keys() != bundle.keys():
+        return unknown("loading", "the reports are being relisted for the changed bundle")
     snap = reports.snapshot()
     if snap.installed is None:
         return unknown("loading", snap.probe_error or "discovery has not answered yet")
@@ -231,7 +235,8 @@
         # Which namespaces cmapi manages is not known yet: every result would read as unmanaged.
         return unknown("loading", "the namespaces are being listed")
 
-    bundle = c.bundle.for_environment(env) if c.bundle else {}
+    if snap.policies is None:
+        return unknown("loading", "the cluster policies have not been observed")
     managed, live = _managed(cache), snap.policies
     counts, hidden = _empty(), {"unmanaged": 0, "otherPolicies": 0, "stale": 0}
     # A policy of the bundle that runs on this cluster has known counts here, zero until a result says otherwise; one that
--- a/cmapi/src/cmapi/routers/__init__.py
+++ b/cmapi/src/cmapi/routers/__init__.py
@@ -2,6 +2,7 @@
 from __future__ import annotations
 
 from contextlib import contextmanager
+from copy import copy
 from typing import Annotated, Any, Callable, Iterator
 
 from fastapi import Depends, Header, Path, Query, Request
@@ -34,7 +35,7 @@
 
 
 def ctx(request: Request) -> AppContext:
-    return request.app.state.ctx
+    return copy(request.app.state.ctx)
 
 
 def caller(request: Request) -> Identity:
@@ -48,8 +49,7 @@
 def require(permission: str, env_from: Callable[..., str | None] | None = None) -> Callable[..., Identity]:
     """A dependency that checks one permission (the route's x-cmapi-permission)."""
 
-    def dep(request: Request, who: Identity = Depends(caller)) -> Identity:
-        c: AppContext = request.app.state.ctx
+    def dep(who: Identity = Depends(caller), c: AppContext = Depends(ctx)) -> Identity:
         try:
             c.cfg.roles.require(who, permission)
         except Problem:
--- a/cmapi/src/cmapi/routers/webhooks.py
+++ b/cmapi/src/cmapi/routers/webhooks.py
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
 
@@ -177,10 +178,8 @@
                                       examples=["Healthy"])
 
 
-AUTHORIZATION = Header(default=None, alias="Authorization", examples=["Bearer 3q2+7w..."],
-                       description="`Bearer ` and the cluster's token from Secret cmapi-argocd-webhook, which the cluster's "
-                                   "argocd-notifications-secret holds. Required: without it, or with another value, the answer is "
-                                   "401 `webhook-token-invalid`.")
+CLUSTER_BEARER = HTTPBearer(scheme_name="ArgoClusterBearer", auto_error=False,
+                            description="The token of the sending cluster from cmapi-argocd-webhook")
 
 
 @router.read("/argocd", method="POST", permission=None, response_model=ArgoCdReceipt,
@@ -188,7 +187,7 @@
              returns="The notification is received: `outcome` says what it did. Each 2xx tells Argo CD that it arrived.",
              problems=["webhook-token-invalid", "webhook-not-configured", "validation-failed"], raw_body=ArgoCdNotification)
 async def argocd_webhook(request: Request, c: AppContext = Depends(ctx),
-                         authorization: str | None = AUTHORIZATION) -> ArgoCdReceipt:
+                         credential: HTTPAuthorizationCredentials | None = Depends(CLUSTER_BEARER)) -> ArgoCdReceipt:
     """A cluster's Argo CD Notifications calls this when an Application syncs; no person calls it. It needs no person's token:
     the cluster's own bearer token, from Secret `cmapi-argocd-webhook` (one key per cluster ID), says that the cluster's Argo CD
     sent it, and is checked before the body is read. A missing or unknown token is 401 `webhook-token-invalid`, and so is a
@@ -200,18 +199,22 @@
     polling stays the fallback. A notification is identified by the SHA-256 of its body: the same body again, as Argo CD's
     retry sends it, is answered 200 `duplicate` and does nothing. docs/13, "Argo CD Notifications", has the service, the
     trigger and the template."""
-    known = tokens(c.settings.argocd_webhook_tokens_dir)          # read once, at each notification: a rotation needs no restart
+    known = await run_in_threadpool(tokens, c.settings.argocd_webhook_tokens_dir)          # read once, at each notification: a rotation needs no restart
     if not known:
         ARGOCD_DELIVERIES.labels("off").inc()
         raise Problem(404, "webhook-not-configured", "This instance has no token in Secret cmapi-argocd-webhook, so its Argo CD "
                                                      "receiver is off; the worker polls each cluster instead")
     try:
-        cluster_id = authenticate(known, authorization)
+        cluster_id = authenticate(known, f"Bearer {credential.credentials}" if credential else None)
     except Unauthorized:
         ARGOCD_DELIVERIES.labels("refused").inc()
         log.warning("argocd_webhook_refused", code="webhook-token-invalid")
         raise Problem(401, "webhook-token-invalid", "Authorization is missing, or its bearer token is not one cluster's token in "
                                                     "Secret cmapi-argocd-webhook") from None
+    refusal = c.webhook_limiter.take("write", cluster_id)
+    if refusal is not None:
+        RATE_LIMITED.labels("write").inc()
+        raise refusal.problem()
     body = await request.body()
     try:
         n = parse(body)
@@ -234,5 +237,10 @@
 
 
 def _receive_argocd(c: AppContext, n: Notification) -> ArgoReceipt:
+    policy = c.registry.policies.get(n.cluster_id)
+    mode = (policy.delivery if policy else None) or c.delivery.mode
+    template = c.delivery.argocd_root_application
+    if policy is None or mode == "apply" or (mode == "gitops" and c.delivery.signal == "flux"):
+        template = None
     with c.db.session() as s:
-        return receive_argocd(s, n, template=c.delivery.argocd_root_application)
+        return receive_argocd(s, n, template=template)
--- a/cmapi/tests/service/conftest.py
+++ b/cmapi/tests/service/conftest.py
@@ -524,7 +524,7 @@
         # The usage tables of #310, the operations tables of #26 and the Git webhook's deliveries of #783 are truncated where the
         # migrations made them: a run of an older src (the before-run of a fix) migrates to its own head, without them.
         usage = [t for t in ("analysis_sweeps", "namespace_verdicts", "capacity_snapshots", "capacity_reservations",
-                             "operation_steps", "operations", "webhook_deliveries")
+                             "operation_steps", "operations", "webhook_deliveries", "adoption_scans")
                  if c.execute(text("SELECT to_regclass(:t)"), {"t": t}).scalar() is not None]
         c.execute(text("TRUNCATE change_requests, request_events, approvals, jobs, audit_events, admin_switches, "
                        "approval_notifications, expiration_notices, policy_rejections"
--- a/cmapi/tests/service/test_adoption_scan_26.py
+++ b/cmapi/tests/service/test_adoption_scan_26.py
@@ -97,6 +97,7 @@
 def test_one_call_plans_at_most_the_cap_and_names_the_rest(cluster, monkeypatch):
     from cmapi.plugins.adoption import router
     client, ctx, git, kube, validator, keys = cluster
+    assert router.SCAN_MAX == 25
     monkeypatch.setattr(router, "SCAN_MAX", 1)
     body = scan(client, keys).json()
     assert [i["namespace"] for i in body["items"]] == ["abc-rnd"] and body["notScanned"] == ["xyz-rnd"]
@@ -113,3 +114,32 @@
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
--- a/cmapi/tests/service/test_api_standard.py
+++ b/cmapi/tests/service/test_api_standard.py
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
 
@@ -553,7 +560,7 @@
     with pytest.raises(Problem) as refusal:
         Jwks("issuer", "https://keycloak.test/certs", fetch=unreachable).key("a-key-it-never-saw")
     for _, path, op in operations(spec):
-        if op.get("security"):
+        if op.get("security") and op["security"] != [{"ArgoClusterBearer": []}]:
             assert op["responses"]["503"]["content"]["application/problem+json"]["examples"]["idp-unavailable"]["value"] == \
                 refusal.value.body(), path
 
--- a/cmapi/tests/service/test_argocd_webhook_26.py
+++ b/cmapi/tests/service/test_argocd_webhook_26.py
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
-    client, ctx, git, kube, validator, keys = hooked
-    rid = merged(client, ctx, keys)
-    if app_of(ctx) != app_of(ctx, "other-dev"):
-        r = post(client, note(ctx, app_of(ctx, "other-dev")))
-        assert r.json()["outcome"] == "ignored" and r.json()["requestIds"] == []
+def test_another_application_or_cluster_moves_nothing(hooked, monkeypatch):
+    client, ctx, git, kube, validator, keys = hooked
+    rid = merged(client, ctx, keys)
+    monkeypatch.setattr(ctx, "delivery", dataclasses.replace(ctx.delivery, argocd_root_application="ns-{namespace}"))
+    r = post(client, note(ctx, app_of(ctx, "other-dev")))
+    assert r.json()["outcome"] == "ignored" and r.json()["requestIds"] == []
     r = post(client, note(ctx, "cluster-configs-kind-cmapi-test", cluster="KIND_CMAPI_TEST"), token=KIND_TOKEN)
     assert r.status_code == 200 and r.json()["outcome"] == "ignored"
     [job] = watch_jobs(ctx, rid)
@@ -177,3 +178,88 @@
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
+    assert "--patch-file=/dev/stdin" in setup and "--type merge -p " not in setup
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
--- a/cmapi/tests/service/test_policies_bundle_26.py
+++ b/cmapi/tests/service/test_policies_bundle_26.py
@@ -100,3 +100,32 @@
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
--- a/cmapi/tests/service/test_reload_26.py
+++ b/cmapi/tests/service/test_reload_26.py
@@ -115,3 +115,75 @@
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
--- a/docs/04-api-examples.md
+++ b/docs/04-api-examples.md
@@ -4305,10 +4305,10 @@
 
 `POST /api/v1/webhooks/argocd`
 
-Permission: none, and no token.
+Permission: none. A valid token is necessary.
 
 ```bash
-curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/webhooks/argocd -H 'Content-Type: application/json' -d '{"application": "cluster-configs-crc", "clusterId": "CRC", "finishedAt": "2026-12-02T10:00:00Z", "healthStatus": "Healthy", "phase": "Succeeded", "revision": "0a1b2c3d4e5f60718293a4b5c6d7e8f901234567", "syncStatus": "Synced"}'
+curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/webhooks/argocd -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"application": "cluster-configs-crc", "clusterId": "CRC", "finishedAt": "2026-12-02T10:00:00Z", "healthStatus": "Healthy", "phase": "Succeeded", "revision": "0a1b2c3d4e5f60718293a4b5c6d7e8f901234567", "syncStatus": "Synced"}'
 ```
 
 The run sent `POST /api/v1/webhooks/argocd` with this body:
--- a/docs/13-crc-deployment.md
+++ b/docs/13-crc-deployment.md
@@ -1004,14 +1004,15 @@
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
+    < "$token_dir/token" | oc patch secret argocd-notifications-secret -n openshift-gitops --type merge --patch-file=/dev/stdin
   # 2. The service, the template and the trigger, in the same Argo CD's argocd-notifications-cm.
   oc apply -n openshift-gitops -f - <<YAML
 apiVersion: v1
````
