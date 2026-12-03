# PR 907 · Reviewer 1 · 2026-12-02

**Request changes.** Two security findings affect what a caller can learn from a successful read or a cached read after a denial. The RBAC manifest delta itself is appropriately narrow. The proposed patch also corrects grant resolution, cache lifetime, sync inventory and drift.

**Verification is static.** `sysctl -n vm.loadavg` returned `Operation not permitted`. Every test below is **not run**. There was no mutation run, database connection, cluster access, Helm invocation, Git command or push. The review used the supplied decision record, diff, source snapshot and public upstream references. The snapshot has no TokenSave index. File and line references below are to `head/`. Source paths beginning with `core/`, `routers/` or `plugins/` are relative to `cmapi/src/cmapi/`. Test line numbers are relative to `cmapi/tests/service/`. The appendix contains the full proposed changes and regression tests, also available in [codex-fix.diff](codex-fix.diff).

## Findings

| Severity | Location in head | Scenario, fix and regression |
|---|---|---|
| High · disclosure | `core/clients/access.py:62`, `plugins/sync/__init__.py:60`, `routers/me.py:71` | Registry findings have credential redaction, but a successful cluster response takes a different path. An annotation containing an echoed reader credential reaches an object reader. An Argo condition or operation message can carry validation diagnostics for a Secret. Truncating these messages still publishes their contents. Health also exposes upstream watch diagnostics to the wider registry audience. The patch masks the reader's known credential forms in public object projections and drift fields, keeps upstream error bodies out of the new diagnostics, and directs readers to Argo for free-text messages. Synthetic regressions cover Group metadata, health detail and both Argo message fields. |
| High · revoked access | `core/clients/kube.py:544` and `:589`, `core/clients/access.py:283` | An in-stream forbidden Status is rewritten to 410. Also, after a 403, a failed relist with a transport error overwrites the denial. An old successful list can then be served as current. A 404 from an individual collection in a served group can similarly expose the previous rows or remain loading forever. The patch uses the actual Status code, preserves a denial or missing collection through unsuccessful retries, takes state and rows under the same lock, and restores availability after a successful list. A discovery denial lets each collection establish its own availability. Regression `test_gone_or_revoked_collection_stays_unavailable_until_relisted` exercises populated → unavailable → transport failure → successful relist. |
| Medium · watch lifecycle and load | `core/clients/access.py:195`, `:244`, `core/registry.py:647` and `:966`, `core/clients/kube.py:570` | Rotation during discovery can start watchers after teardown has taken its snapshot. Rotation also stops caches outside the lock that publishes the replacement client. An unanswered kind starts another eight-second wait on every request. A proxy closing a successful watch immediately causes rapid reconnects, while an indefinitely active stream can miss the relist deadline. The patch couples teardown with client replacement, checks the stop flag when installing watches, shares the startup deadline, starts RBAC independently of optional discovery, backs off short streams, and checks the relist interval inside the event loop. Regressions cover stopped discovery, the exhausted startup budget and a short EOF resuming at the bookmark RV. |
| Medium · missing grant paths | `core/live_read.py:130` | Looking up a ServiceAccount by its canonical username misses a binding to that ServiceAccount and its downstream SCC grants. The normalized subject namespace was used only for display. The patch matches the canonical principal, includes the cluster and namespace ServiceAccount groups for a valid account name, and emits each distinct binding path once. `test_account_subject_and_namespace_group_grant_scc` covers direct, group, namespace-local SCC and wrong-namespace cases. |
| Medium · user-list cost | `plugins/identity_read/__init__.py:65`, `core/live_read.py:178` | A page of 25 users scans every Group membership list for every User in the cluster before pagination. With U users and M total memberships this can cost O(U × M) per call. The fix pages the users first, then visits memberships once for the selected names, preserving byte-exact membership and unavailable-group semantics. `test_user_page_joins_members_once` checks the actual route, the join result and absence of the per-user full scan. |
| Medium · sync inventory | `plugins/sync/__init__.py:101` and `:155` | An uninitialized Namespace cache produces a successful empty application inventory. A stale cache misses a newly managed namespace. The paged Application list retains complete objects for unrelated applications across all pages. The patch pages a live managed Namespace list, reports a read failure, and retains projected status only for wanted applications. A collection 404 no longer proves each wanted Application is absent. `test_namespace_applications_use_live_inventory` covers a namespace created after cache initialization and a refused inventory. |
| Medium · drift completeness, scope and load | `plugins/sync/__init__.py:189`–`201`, `jobs/watch_sync.py:78`, `core/plan_read.py:219` | A managed binding left after its manifest is removed can produce “in-sync”. A live-only child annotation is missed. N planned bindings trigger N unpaged lists. The Namespace is fetched twice, and an unreadable Namespace with no Git folder becomes a false 404. Git can also name another Namespace or a cluster-scoped object in a namespace folder. The fix reads the requested Namespace once, pages each rendered child kind once, retains matching objects for comparison and reports only positively managed live-only children. It compares child keys in both directions with configured exclusions, constrains fallback GETs to namespaced identities, and reports failed inventories as 503. The shared worker comparison retains its existing defaults. Regressions cover continuation past 500, managed and unmanaged extra bindings, extra child metadata, foreign Namespace and a denied read with no folder. |
| Medium · security regression coverage | `test_live_reads_15.py:292`, `:301`, `:439`; `test_import_checks_15.py:124` | Removing the scope check from sync alone leaves the original negative tests green. Adding a separate Secret or wildcard rule also leaves the seven exact tuple lookups green. Import error responses from the refused object read and captured stderr are outside the original credential scan. The patch expands the route matrices, checks the complete locally declared ClusterRole resource set, rejects Secret and wildcard rules across both manifests, and includes those error responses and both output streams. The production manifests need no new grant. |

### Low findings · report only

- `core/live_read.py:70` substitutes the composite grant cursor key for the searchable name. A query matching only the provenance suffix can return a grant whose displayed name does not match. The cursor itself is signed and bound to route context.
- `plugins/sync/__init__.py:207` reads open holders for every namespace to display one holder. The result is correct. Database work scales with open requests across the cluster.
- `core/clients/access.py:62` retains all labels and annotations except last-applied. Rules, subjects and memberships also have variable size. Paging the initial list at 500 bounds raw page size in objects, not total heap. A relist temporarily holds old and new projections. Each API replica can hold seven collections and run seven watch threads plus discovery per accessed OpenShift cluster. No measured memory limit or fleet benchmark is established by this review.

## Decisions checked

**D6, authorization.** The cluster detail and health handlers at `routers/me.py:52` and `:90` intentionally require unscoped `clusters:read`. Someone holding that permission only through an environment-limited role can see registry details for other environments and unmapped imports. That matches D6 and the existing cluster list. Import Secret name, expiry, trust mode and redacted findings are visible. The serializer at `core/registry.py:171` does not return Secret data or the client. The registry redacts diagnostic forms at `core/registry.py:751`. The health serializer adds watch/node state. Its wider audience matters to the disclosure finding.

All five RBAC routes in `plugins/rbac_read/__init__.py:37`–`104`, all six identity routes in `plugins/identity_read/__init__.py:54`–`150`, and sync/drift at `plugins/sync/__init__.py:126` and `:170` require `objects:read` and call `scoped` before reading objects, Git or the database. At `core/live_read.py:42` the environment comes from policy. An unmapped import uses the empty-string test, which only an unrestricted grant covers under `core/authz.py:81`. Unknown IDs yield 404. No cross-environment object-read bypass was found in these handlers. No new handler selects Secret resources or constructs TokenRequests. Free-form metadata intentionally exposed by the contract can carry arbitrary operator-entered information. A field projection cannot certify that no one ever pasted an unrelated credential into an allowed field.

**D3, reader grants.** CRC `deploy/manifests/environments/crc/reader/00-cmapi-reader.yaml:44` and kind `deploy/kind-import/reader.yaml:36` add the same verbs, list and watch, for roles, rolebindings, clusterroles, clusterrolebindings, securitycontextconstraints, users and groups in their respective API groups. The access paths at `core/clients/kube.py:37` and `:57` agree. No added get, Secret, wildcard, impersonation or mutation. This statement concerns the delta. Existing grants include node reads and named token renewal, plus CRC-specific monitoring permissions. Neither changed reader manifest grants Application access. Apply mode needs none. An installation enabling Argo reads needs the corresponding grant, such as the separate baseline at `examples/baseline/cmapi-reader-rbac.yaml:48`; a refusal is a valid response.

Kubernetes says “Permissions are purely additive”, which is why checking rules one at a time without rejecting additional rules misses effective privileges. OpenShift 4.18 declares SCC with “+kubebuilder:resource:path=securitycontextconstraints,scope=Cluster”. The release-specific User and Group API references list `/apis/user.openshift.io/v1/users` and `/apis/user.openshift.io/v1/groups` and their respective watch endpoints. The decision record quotes “+genclient:nonNamespaced” from the release-4.18 User/Group source. Direct retrieval of that Go file was unavailable here, so its marker is attributed to the record and the operations to the vendor reference. References checked 2026-12-02. [Kubernetes RBAC](https://kubernetes.io/docs/reference/access-authn-authz/rbac/) · [SCC definition](https://raw.githubusercontent.com/openshift/api/release-4.18/security/v1/types.go) · [User and Group definitions](https://github.com/openshift/api/blob/release-4.18/user/v1/types.go) · [User API](https://docs.redhat.com/en/documentation/openshift_container_platform/4.18/html/user_and_group_apis/user-user-openshift-io-v1) · [Group API](https://docs.redhat.com/en/documentation/openshift_container_platform/4.18/html/user_and_group_apis/group-user-openshift-io-v1)

**D1/D2, cache.** `core/registry.py:945` creates one access cache under its lock on first use. Its production caller is the HTTP read helper at `core/live_read.py:55`. API-only startup follows from that call graph. The registry method itself has no component check. Existing core watches and health reads do not start the access cache. A list response can legitimately contain zero items for an unavailable kind, accompanied by explicit coverage. Individual unavailable Users/Groups return 503, and an unavailable Group collection yields null membership. Thus the claim “never empty” holds only if the consumer reads coverage. An available, genuinely empty collection reports `ok`. An optional group's discovery 404 and an individual collection's HTTP failure are separate observations.

At `core/clients/kube.py:482`, list pages use continue tokens. The cache commits a complete list and its RV together, then advances the RV on events/bookmarks. EOF reopens from that position. Failed lists do not publish partial pages. An expired RV requires relisting. Kubernetes calls for “starting the watch from the resourceVersion that was returned” after expiration. Clear-currentness, bounded reconnects and authorization recovery are covered by the findings above. Checked 2026-12-02. [Kubernetes API concepts](https://kubernetes.io/docs/reference/using-api/api-concepts/)

**D4, effective access.** `core/clients/access.py:82` defaults a ServiceAccount namespace only for a RoleBinding and deduplicates repeated subjects. `core/live_read.py:96` correctly handles wildcards in verb, API group and resource. An empty resourceNames list matches all names. A literal asterisk inside resourceNames has no wildcard meaning. SCC direct users/groups, group-derived grants, ClusterRole references from a RoleBinding and the namespace of a namespaced SCC-use grant are represented. Duplicate paths to the same SCC via one binding collapse. Returned binding rows describe references; a dangling role reference confers no resolved SCC use. D4 deliberately omits universal authenticated-group grants from user results. A group lookup still works by name. The endpoint therefore describes selected grant paths and cannot substitute for an authorization decision made with the caller's actual authenticated groups.

Kubernetes v1.31.0 uses “return serviceaccount.MatchesUsername(saNamespace, subject.Name, user.GetName())” and “return has(user.GetGroups(), subject.Name)”. Its name matcher uses “if len(rule.ResourceNames) == 0” and “if ruleName == requestedName”. ServiceAccount group construction returns “AllServiceAccountsGroup” and “MakeNamespaceGroupName(namespace)”. Checked 2026-12-02. [Subject matching](https://raw.githubusercontent.com/kubernetes/kubernetes/v1.31.0/pkg/registry/rbac/validation/rule.go) · [Rule matching](https://raw.githubusercontent.com/kubernetes/kubernetes/v1.31.0/pkg/apis/rbac/v1/evaluation_helpers.go) · [ServiceAccount identities](https://raw.githubusercontent.com/kubernetes/kubernetes/v1.31.0/staging/src/k8s.io/apiserver/pkg/authentication/serviceaccount/util.go)

**D5/D7, plugin and delivery contracts.** Router plugin names, built-in keys, example configurations and generated permission entries agree. Argo CD v3.1.0 uses status.sync.status/revision, health.status, operationState, conditions, resources and reconciledAt. Its definition says “RequiresPruning is true if the resource needs to be pruned (deleted) as part of synchronization.” The sync projection at `plugins/sync/__init__.py:53` uses the correct fields and limits returned out-of-sync resources to 100. Apply and gitops without the Argo signal return `not-applicable` before touching a reader at `:145`. The per-namespace failure mode is addressed above. Free-text suppression in the patch is a deliberate disclosure tradeoff. Checked 2026-12-02. [Argo CD Application types](https://raw.githubusercontent.com/argoproj/argo-cd/v3.1.0/pkg/apis/application/v1alpha1/types.go)

Drift uses the configured default branch through `core/pipeline.py:267`, `core/git/base.py:312`, `core/git/gitea.py:58` and `core/git/github.py:103`, and reports its SHA. Namespace drifted keys already use both maps. The original worker helper needs a previous folder to detect removals, which this endpoint does not have. The proposed live inventory covers the four namespaced kinds the renderer owns. An extra child without a positive management label has ambiguous ownership and is excluded. Separate collection reads are separate Kubernetes snapshots. No claim of a transaction across Git and the cluster is warranted.

## Original test sensitivity

These are predictions from tracing inputs to assertions, not observed mutation results. Lines are in `test_live_reads_15.py` unless stated otherwise.

| Original test line | Observable guard and surviving change |
|---|---|
| 142, 158 | Compare registry and health on two clusters, including dropped-cluster status and absence of a cluster call. Removing permission checks while keeping the positive responses passes these tests. |
| 175 | Checks cluster IDs and coverage, and asserts exact Role names. Several other list routes can drop every row and pass the vacuous per-item assertions. |
| 192 | Exact subjects detect loss of namespace defaulting, deduplication, findings and last-applied stripping. A missing effective ServiceAccount match survives because this checks serialization. |
| 210, 224 | Assert missing-group and first-list 403 states, including 503 on detail. They miss kind-level 404 in a served group, revocation after a warm list and in-stream Status. The no-list predicate at 222 matches User by substring but Group by equality. |
| 238 | Exact-case lookups, duplicate members and null memberships have discriminating assertions. It does not constrain list join complexity. |
| 253 | Exact grants exercise direct/group/SCC paths, resourceNames and broad wildcards, but positive matching alone does not independently exercise all rule predicates. A ServiceAccount principal is never queried. |
| 278 | Checks cluster-bound cursor, counts, second page and a search example. Some changes to prefix/substring behavior or grant-name searches survive. |
| 292, 301 | Demonstrate authorization on representative routes. Other handlers can lose their own scope guard independently. Expanded matrix covers configured, foreign and unmapped cluster cases. |
| 313, 322 | Exercise disconnected responses and cache replacement. Neither forces teardown during in-flight discovery. |
| 341, 355 | Assert apply result and root Argo fields/absence/403. An unnecessary cluster call in apply mode, a broken namespace template or an omitted gitops-no-signal branch can survive. |
| 403, 418 | Assert live quota and namespace differences, SHA, deleted folder and unmanaged absence. A default branch hardcoded to main, an unpaged list per binding, a live-only child, or an unreadable Namespace can escape. |
| 433 | Detects a removed required verb or an added get on an exact pair. Ignores extra resource pairs, including a wildcard rule. |
| `test_import_checks_15.py:109` | Exercises six stages, duplicate IDs, specific statuses/findings, rejection before client construction, positive control, and denial of object reads. Injected callbacks bypass real TLS and HTTP parsing. The data-dependent redaction checks apply only to the observed markers and sinks. The original test omitted the rejected object response and stderr. Disabling one of multiple overlapping redaction layers need not fail it. |

The working patch includes regression tests for the findings. Passing behavior remains unverified. The checked-in OpenAPI/portal field descriptions and 503 responses were aligned statically. Their generators and contract checks were not run.

## Full fix and test code

The unified diff below uses paths relative to the snapshot root. It excludes this report and its standalone copy.

~~~diff
--- a/cmapi-portal-ui/src/api/schema.generated.ts
+++ b/cmapi-portal-ui/src/api/schema.generated.ts
@@ -902,7 +902,7 @@
          *     `not-applicable` and says why.
          *
          *     The name comes from integrations.yaml `delivery.argocd.rootApplication`. A template with `{namespace}` names one
-         *     Application for each namespace, so the answer has the Application of each managed namespace in the watch cache. Each
+         *     Application for each namespace, so the answer has the Application of each managed namespace on the cluster. Each
          *     Application is `found`, `not-found`, `forbidden` (the reader may not read it) or `unreadable`. This is Argo CD's view, a
          *     signal for people; `GET .../namespaces/{ns}/drift` is cmapi's own read of the cluster.
          *
@@ -1932,7 +1932,7 @@
             namespace: string;
             /**
              * Operationmessage
-             * @description Its message, at most 300 characters
+             * @description Null; read the operation message in Argo CD
              * @example null
              */
             operationMessage: string | null;
@@ -2140,8 +2140,8 @@
         ArgoCondition: {
             /**
              * Message
-             * @description Its message, at most 300 characters
-             * @example one or more objects failed to apply
+             * @description Where to read the condition message; controller diagnostics may contain sensitive values
+             * @example See the Application condition in Argo CD
              */
             message: string;
             /**
@@ -6620,7 +6620,7 @@
             kind: string;
             /**
              * State
-             * @description ok: read from the cluster's watch, current. stale: no good read for over 30 minutes, the objects are the last ones read. loading: the first list has not ended. forbidden: the reader may not list the kind, so nothing of it is shown. not-served: the cluster does not serve the kind (an OpenShift kind on plain Kubernetes). In the last three the answer holds none of the kind, which never means that there are none
+             * @description ok: read from the cluster's watch, current. stale: a failed read or no good read for over 30 minutes, the objects are the last ones read. loading: the first list has not ended. forbidden: the reader may not list the kind, so nothing of it is shown. not-served: the cluster does not serve the kind (an OpenShift kind on plain Kubernetes). In the last three the answer holds none of the kind, which never means that there are none
              * @example ok
              * @enum {string}
              */
@@ -12988,12 +12988,12 @@
             /**
              * @description A service that cmapi depends on is not answering. Try again later; `retryAfter`, when present, says when.
              *
-             *     Codes: `cluster-unreachable`, `idp-unavailable`.
+             *     Codes: `cluster-unreachable`, `read-unavailable`, `idp-unavailable`.
              */
             503: {
                 headers: {
-                    /** @description The seconds to wait before the next call: the same number as `retryAfter`. */
-                    "Retry-After": number;
+                    /** @description The seconds to wait before the next call: the same number as `retryAfter`. Sent with `cluster-unreachable`, `idp-unavailable`. */
+                    "Retry-After"?: number;
                     [name: string]: unknown;
                 };
                 content: {
@@ -15365,12 +15365,12 @@
             /**
              * @description A service that cmapi depends on is not answering. Try again later; `retryAfter`, when present, says when.
              *
-             *     Codes: `cluster-unreachable`, `idp-unavailable`.
+             *     Codes: `cluster-unreachable`, `read-unavailable`, `idp-unavailable`.
              */
             503: {
                 headers: {
-                    /** @description The seconds to wait before the next call: the same number as `retryAfter`. */
-                    "Retry-After": number;
+                    /** @description The seconds to wait before the next call: the same number as `retryAfter`. Sent with `cluster-unreachable`, `idp-unavailable`. */
+                    "Retry-After"?: number;
                     [name: string]: unknown;
                 };
                 content: {
--- a/cmapi/contract/openapi.json
+++ b/cmapi/contract/openapi.json
@@ -615,7 +615,7 @@
                 "type": "null"
               }
             ],
-            "description": "Its message, at most 300 characters",
+            "description": "Null; read the operation message in Argo CD",
             "examples": [
               null
             ],
@@ -1051,9 +1051,9 @@
         "additionalProperties": false,
         "properties": {
           "message": {
-            "description": "Its message, at most 300 characters",
-            "examples": [
-              "one or more objects failed to apply"
+            "description": "Where to read the condition message; controller diagnostics may contain sensitive values",
+            "examples": [
+              "See the Application condition in Argo CD"
             ],
             "title": "Message",
             "type": "string"
@@ -10481,7 +10481,7 @@
             "type": "string"
           },
           "state": {
-            "description": "ok: read from the cluster's watch, current. stale: no good read for over 30 minutes, the objects are the last ones read. loading: the first list has not ended. forbidden: the reader may not list the kind, so nothing of it is shown. not-served: the cluster does not serve the kind (an OpenShift kind on plain Kubernetes). In the last three the answer holds none of the kind, which never means that there are none",
+            "description": "ok: read from the cluster's watch, current. stale: a failed read or no good read for over 30 minutes, the objects are the last ones read. loading: the first list has not ended. forbidden: the reader may not list the kind, so nothing of it is shown. not-served: the cluster does not serve the kind (an OpenShift kind on plain Kubernetes). In the last three the answer holds none of the kind, which never means that there are none",
             "enum": [
               "ok",
               "stale",
@@ -22169,18 +22169,29 @@
                       "title": "idp unavailable",
                       "type": "https://cmapi.ephico2real.com/problems/idp-unavailable"
                     }
-                  }
-                },
-                "schema": {
-                  "$ref": "#/components/schemas/ProblemDetail"
-                }
-              }
-            },
-            "description": "A service that cmapi depends on is not answering. Try again later; `retryAfter`, when present, says when.\n\nCodes: `cluster-unreachable`, `idp-unavailable`.",
+                  },
+                  "read-unavailable": {
+                    "value": {
+                      "code": "read-unavailable",
+                      "detail": "the cluster does not serve user.openshift.io/v1: it is not OpenShift",
+                      "kind": "User",
+                      "state": "not-served",
+                      "status": 503,
+                      "title": "read unavailable",
+                      "type": "https://cmapi.ephico2real.com/problems/read-unavailable"
+                    }
+                  }
+                },
+                "schema": {
+                  "$ref": "#/components/schemas/ProblemDetail"
+                }
+              }
+            },
+            "description": "A service that cmapi depends on is not answering. Try again later; `retryAfter`, when present, says when.\n\nCodes: `cluster-unreachable`, `read-unavailable`, `idp-unavailable`.",
             "headers": {
               "Retry-After": {
-                "description": "The seconds to wait before the next call: the same number as `retryAfter`.",
-                "required": true,
+                "description": "The seconds to wait before the next call: the same number as `retryAfter`. Sent with `cluster-unreachable`, `idp-unavailable`.",
+                "required": false,
                 "schema": {
                   "minimum": 1,
                   "type": "integer"
@@ -26529,7 +26540,7 @@
     },
     "/api/v1/clusters/{cluster_id}/sync": {
       "get": {
-        "description": "The Argo CD Application that cmapi reads for this cluster, read now through the cluster's reader: in `argocd` mode the\none that cmapi waits on, in `gitops` mode with delivery.signal `argocd` the one whose status joins a request's notes. In\n`apply` mode, or `gitops` without that signal, no Application of cmapi's delivers the cluster: `state` is\n`not-applicable` and says why.\n\nThe name comes from integrations.yaml `delivery.argocd.rootApplication`. A template with `{namespace}` names one\nApplication for each namespace, so the answer has the Application of each managed namespace in the watch cache. Each\nApplication is `found`, `not-found`, `forbidden` (the reader may not read it) or `unreadable`. This is Argo CD's view, a\nsignal for people; `GET .../namespaces/{ns}/drift` is cmapi's own read of the cluster.\n\n**Requires** `objects:read`.",
+        "description": "The Argo CD Application that cmapi reads for this cluster, read now through the cluster's reader: in `argocd` mode the\none that cmapi waits on, in `gitops` mode with delivery.signal `argocd` the one whose status joins a request's notes. In\n`apply` mode, or `gitops` without that signal, no Application of cmapi's delivers the cluster: `state` is\n`not-applicable` and says why.\n\nThe name comes from integrations.yaml `delivery.argocd.rootApplication`. A template with `{namespace}` names one\nApplication for each namespace, so the answer has the Application of each managed namespace on the cluster. Each\nApplication is `found`, `not-found`, `forbidden` (the reader may not read it) or `unreadable`. This is Argo CD's view, a\nsignal for people; `GET .../namespaces/{ns}/drift` is cmapi's own read of the cluster.\n\n**Requires** `objects:read`.",
         "operationId": "sync_cluster_sync",
         "parameters": [
           {
@@ -26714,18 +26725,29 @@
                       "title": "idp unavailable",
                       "type": "https://cmapi.ephico2real.com/problems/idp-unavailable"
                     }
-                  }
-                },
-                "schema": {
-                  "$ref": "#/components/schemas/ProblemDetail"
-                }
-              }
-            },
-            "description": "A service that cmapi depends on is not answering. Try again later; `retryAfter`, when present, says when.\n\nCodes: `cluster-unreachable`, `idp-unavailable`.",
+                  },
+                  "read-unavailable": {
+                    "value": {
+                      "code": "read-unavailable",
+                      "detail": "the cluster does not serve user.openshift.io/v1: it is not OpenShift",
+                      "kind": "User",
+                      "state": "not-served",
+                      "status": 503,
+                      "title": "read unavailable",
+                      "type": "https://cmapi.ephico2real.com/problems/read-unavailable"
+                    }
+                  }
+                },
+                "schema": {
+                  "$ref": "#/components/schemas/ProblemDetail"
+                }
+              }
+            },
+            "description": "A service that cmapi depends on is not answering. Try again later; `retryAfter`, when present, says when.\n\nCodes: `cluster-unreachable`, `read-unavailable`, `idp-unavailable`.",
             "headers": {
               "Retry-After": {
-                "description": "The seconds to wait before the next call: the same number as `retryAfter`.",
-                "required": true,
+                "description": "The seconds to wait before the next call: the same number as `retryAfter`. Sent with `cluster-unreachable`, `idp-unavailable`.",
+                "required": false,
                 "schema": {
                   "minimum": 1,
                   "type": "integer"
--- a/cmapi/src/cmapi/core/clients/access.py
+++ b/cmapi/src/cmapi/core/clients/access.py
@@ -174,9 +174,11 @@
         self.watches: dict[str, WatchCache] = {}                                     # "rbac" or a group version
         self._stop = threading.Event()
         self._thread: threading.Thread | None = None
+        self._started_at: float | None = None
 
     def _watch(self, kinds: tuple[str, ...]) -> WatchCache:
-        return WatchCache(self.client, kinds, self.clock, project=project, chunk=self.chunk)
+        return WatchCache(self.client, kinds, self.clock, project=lambda k, o: self.client.public_fields(project(k, o)),
+                          chunk=self.chunk)
 
     # ---- discovery, then the watches
     def probe(self) -> None:
@@ -186,6 +188,9 @@
             try:
                 found[gv] = self.client.served(gv)
             except (ClusterUnreachable, KubeError) as exc:
+                if isinstance(exc, KubeError) and exc.status in (401, 403):
+                    # Discovery itself is optional. Let each collection answer for its own grant.
+                    found[gv] = True
                 error = str(exc)[:200]
                 log.warning("access_cache_probe", cluster_id=self.client.cluster_id, group=gv, error=error)
         with self._lock:
@@ -195,6 +200,8 @@
     def _arrange(self, start: bool) -> None:
         """The watches that the last discovery calls for: RBAC always, each OpenShift group while it is served."""
         with self._lock:
+            if self._stop.is_set():
+                return
             wanted = {"rbac": RBAC_KINDS, **{gv: kinds for gv, kinds in OPENSHIFT_GROUPS.items() if self.served[gv]}}
             gone = [key for key in self.watches if key not in wanted]
             new = {key: self._watch(kinds) for key, kinds in wanted.items() if key not in self.watches}
@@ -217,11 +224,10 @@
                 try:
                     w._list(kind)
                 except (ClusterUnreachable, KubeError, ValueError) as exc:
-                    with w._lock:
-                        w.state[kind].error = str(exc)[:200]
-                        w.state[kind].error_status = exc.status if isinstance(exc, KubeError) else None
+                    w._record_error(kind, exc, str(exc)[:200])
 
     def _loop(self) -> None:
+        self._arrange(start=True)
         while not self._stop.is_set():
             self.probe()
             self._arrange(start=True)
@@ -231,6 +237,7 @@
         with self._lock:
             if self._thread is not None:
                 return
+            self._started_at = time.monotonic()
             self._thread = threading.Thread(target=self._loop, name=f"access-{self.client.cluster_id}", daemon=True)
         self._thread.start()
 
@@ -245,10 +252,10 @@
         """Until each kind has an answer to give: discovery says its group is not served, or its first list ended, well or
         not. A first read waits for it rather than answering `loading` for a cache that it has just started. A cache that was
         not started (a test's, which calls `sync`) has nothing to wait for."""
-        if self._thread is None:
+        if self._started_at is None:
             return
-        deadline = time.monotonic() + timeout
-        while time.monotonic() < deadline:
+        deadline = self._started_at + timeout
+        while time.monotonic() < deadline and not self._stop.is_set():
             if all(self._answered(kind) for kind in kinds):
                 return
             time.sleep(0.05)
@@ -278,19 +285,24 @@
         if served is False:
             return KindRead(kind, "not-served", f"the cluster does not serve {gv}: it is not OpenShift", None, None)
         if served is None or w is None:
-            detail = "API discovery has not answered yet" + (f": {probe_error}" if probe_error else "")
+            detail = "API discovery has not answered yet" + ("; the discovery request failed" if probe_error else "")
             return KindRead(kind, "loading", detail, None, None)
-        status, error = w.kind_error(kind)
-        stale, last = w.kind_stale(kind)
+        with w._lock:
+            status, error = w.kind_error(kind)
+            stale, last = w.kind_stale(kind)
+            items = tuple(w.state[kind].items.values()) if last is not None and status not in (401, 403, 404) else ()
+        if status == 404:
+            return KindRead(kind, "not-served", f"the {kind} collection is not served", None, None)
         as_of = datetime.fromtimestamp(last, tz=timezone.utc) if last is not None else None
         age = self.clock() - last if last is not None else None
         if status in (401, 403):
             return KindRead(kind, "forbidden", f"cmapi-reader may not list {kind} ({status}): its ClusterRole needs list "
                                                "and watch on it", as_of, age)
         if last is None:
-            return KindRead(kind, "loading", f"the {kind} objects are being listed" + (f": {error}" if error else ""),
+            return KindRead(kind, "loading", f"the {kind} objects are being listed" + ("; the list request failed" if error else ""),
                             None, None)
-        items = tuple(w.all(kind))
+        if error:
+            return KindRead(kind, "stale", f"the last {kind} list or watch failed", as_of, age, items)
         if stale:
             return KindRead(kind, "stale", f"no good read of {kind} for over {WatchCache.RELIST_SECONDS // 60} minutes: the "
                                            "objects are the last ones read", as_of, age, items)
--- a/cmapi/src/cmapi/core/clients/kube.py
+++ b/cmapi/src/cmapi/core/clients/kube.py
@@ -240,6 +240,16 @@
         """`text` without this client's token in any form; the whole text, before anything cuts it (#420)."""
         return redact(text, self._forms)
 
+    def public_fields(self, value: Any) -> Any:
+        """Remove the reader credential from projected response fields, including remote map keys."""
+        if isinstance(value, str):
+            return self.redact(value)
+        if isinstance(value, dict):
+            return {self.redact(k) if isinstance(k, str) else k: self.public_fields(v) for k, v in value.items()}
+        if isinstance(value, list):
+            return [self.public_fields(v) for v in value]
+        return value
+
     def _error(self, status: int, path: str, body: str) -> KubeError:
         return KubeError(status, path, self.redact(body))
 
@@ -370,9 +380,20 @@
         out["items"] = list_items(out, path, r.status_code)
         return out
 
+    def pages(self, kind: str, namespace: str | None = None, **filters: Any) -> Iterator[dict[str, Any]]:
+        """Yield list items page by page. A failed page invalidates the caller's partial result."""
+        token = None
+        while True:
+            page = self.list(kind, namespace=namespace, limit=500, continue_=token, **filters)
+            yield from page["items"]
+            token = WatchCache._continue(kind, page)
+            if token is None:
+                return
+            del page
+
     def get_object(self, kind: str, namespace: str | None, name: str) -> dict[str, Any] | None:
         collection = resource_path(kind, namespace)
-        path = f"{collection}/{name}"
+        path = f"{collection}/{quote(name, safe='')}"
         r = self._request("GET", path)
         if r.status_code == 404:
             # A proxy or a missing API route can also answer 404. Only a named
@@ -542,16 +563,13 @@
             raise BadResponse(kind, 200, "a watch event that is not an object with an object")
         t, obj = ev.get("type"), ev.get("object", {})
         if t == "ERROR":
-            # The client redacts before the cut (#420); a test's fake client, which holds no token, has no `redact`.
-            text = json.dumps(obj)
-            raise KubeError(410, kind, (getattr(self.client, "redact", None) or str)(text)[:200])
+            code = obj.get("code")
+            raise KubeError(code if isinstance(code, int) else 500, kind, "watch error")
         with self._lock:
             st = self.state[kind]
             meta = obj.get("metadata", {})
             if not isinstance(meta, Mapping):
                 raise BadResponse(kind, 200, "a watch event's object without metadata")
-            st.resource_version = meta.get("resourceVersion", st.resource_version)
-            st.last_good = self.clock()
             if t in ("ADDED", "MODIFIED"):
                 key = self._key(obj, kind)
                 st.items[key] = self._admitted(kind, key, self._value(kind, obj))
@@ -559,20 +577,31 @@
                 key = self._key(obj, kind)
                 if st.items.pop(key, None) is not None and self.dropped:
                     self.dropped(kind, key)
+            elif t != "BOOKMARK":
+                raise BadResponse(kind, 200, "unknown watch event type")
+            rv = meta.get("resourceVersion")
+            if isinstance(rv, str) and rv:
+                st.resource_version = rv
+            st.last_good = self.clock()
 
     def _loop(self, kind: str) -> None:
         backoff = 1.0
         while not self._stop.is_set():
             try:
                 self._list(kind)
-                backoff = 1.0
                 listed_at = self.clock()
                 while not self._stop.is_set() and self.clock() - listed_at < self.RELIST_SECONDS:
                     rv = self.state[kind].resource_version or "0"
+                    opened = time.monotonic()
                     for ev in self.client.watch(kind, rv, timeout_seconds=60):
                         self._event(kind, ev)
-                        if self._stop.is_set():
+                        if self._stop.is_set() or self.clock() - listed_at >= self.RELIST_SECONDS:
                             break
+                    if time.monotonic() - opened < 1:
+                        self._stop.wait(backoff)
+                        backoff = min(backoff * 2, 60.0)
+                    else:
+                        backoff = 1.0
             except Exception as exc:                    # noqa: BLE001 - the kind's thread never ends (#421)
                 if isinstance(exc, (ClusterUnreachable, KubeError, ValueError)):
                     text = str(exc)[:200]
@@ -584,11 +613,18 @@
                     text = (getattr(self.client, "redact", None) or str)(f"{type(exc).__name__}: {exc}")[:200]
                     log.exception("watch_cache_failed", cluster_id=self.client.cluster_id, kind=kind, error=text,
                                   retry_in=backoff)
-                with self._lock:
-                    self.state[kind].error = text
-                    self.state[kind].error_status = exc.status if isinstance(exc, KubeError) else None
+                self._record_error(kind, exc, text)
                 self._stop.wait(backoff)
                 backoff = min(backoff * 2, 60.0)
+
+    def _record_error(self, kind: str, exc: Exception, text: str) -> None:
+        with self._lock:
+            st = self.state[kind]
+            status = exc.status if isinstance(exc, KubeError) else None
+            # A transport failure cannot restore permission or bring back a removed API.
+            if st.error_status in (401, 403, 404) and status not in (401, 403, 404):
+                return
+            st.error, st.error_status = text, status
 
     def start(self) -> None:
         for kind in self.kinds:
--- a/cmapi/src/cmapi/core/live_read.py
+++ b/cmapi/src/cmapi/core/live_read.py
@@ -26,6 +26,7 @@
 from cmapi.core.errors import Problem
 from cmapi.core.identity.claims import Identity
 from cmapi.core.listquery import Lister, ListQuery
+from cmapi.core.naming import is_label
 from cmapi.core.registry import ClusterState
 
 SCC_GROUP, SCC_RESOURCE = "security.openshift.io", "securitycontextconstraints"
@@ -121,18 +122,29 @@
     For a user, `groups` are the Group objects that list the user; for a group, `user` is None and `groups` is the group. Only
     the kinds that the read could read add rows: their coverage says which could not."""
     group_set = set(groups)
+    if user and user.startswith("system:serviceaccount:"):
+        parts = user.split(":")
+        if len(parts) == 4 and is_label(parts[2]) and len(parts[3]) <= 253 and all(is_label(label) for label in parts[3].split(".")):
+            group_set.update(("system:serviceaccounts", f"system:serviceaccounts:{parts[2]}"))
     rows: list[dict[str, Any]] = []
     bound: list[tuple[str, Mapping[str, Any]]] = []               # (binding kind, binding) of each row above
     for kind in ("RoleBinding", "ClusterRoleBinding"):
         r = reads.get(kind)
         for b in r.items if r is not None and r.available else ():
+            paths = set()
             for s in b["subjects"]:
                 if user is not None and s["kind"] == "User" and s["name"] == user:
+                    path, via = "direct", None
+                elif (s["kind"] == "ServiceAccount" and s["namespace"]
+                      and user == f"system:serviceaccount:{s['namespace']}:{s['name']}"):
                     path, via = "direct", None
                 elif s["kind"] == "Group" and s["name"] in group_set:
                     path, via = ("group", s["name"]) if user is not None else ("direct", None)
                 else:
                     continue
+                if (path, via) in paths:
+                    continue
+                paths.add((path, via))
                 managed = "cmapi" if b["labels"].get(MANAGED_LABEL) == "true" else None
                 rows.append({"kind": kind, "name": b["name"], "namespace": b["namespace"], "path": path, "via": via,
                              "roleRef": b["roleRef"], "managedBy": managed})
--- a/cmapi/src/cmapi/core/models.py
+++ b/cmapi/src/cmapi/core/models.py
@@ -1417,7 +1417,7 @@
 class ReadCoverage(Api):
     kind: str = Field(description="The Kubernetes or OpenShift kind that the answer read", examples=["RoleBinding"])
     state: CacheState = Field(
-        description="ok: read from the cluster's watch, current. stale: no good read for over 30 minutes, the objects are the "
+        description="ok: read from the cluster's watch, current. stale: a failed read or no good read for over 30 minutes, the objects are the "
                     "last ones read. loading: the first list has not ended. forbidden: the reader may not list the kind, so "
                     "nothing of it is shown. not-served: the cluster does not serve the kind (an OpenShift kind on plain "
                     "Kubernetes). In the last three the answer holds none of the kind, which never means that there are none",
@@ -1619,7 +1619,7 @@
 
 class ArgoCondition(Api):
     type: str = Field(description="The condition's type", examples=["SyncError"])
-    message: str = Field(description="Its message, at most 300 characters", examples=["one or more objects failed to apply"])
+    message: str = Field(description="Where to read the condition message; controller diagnostics may contain sensitive values", examples=["See the Application condition in Argo CD"])
 
 
 class ApplicationSync(Api):
@@ -1634,7 +1634,7 @@
     revision: str | None = Field(description="status.sync.revision: the Git commit compared", examples=["9cd975b0"])
     health: str | None = Field(description="status.health.status", examples=["Healthy"])
     operation_phase: str | None = Field(description="status.operationState.phase of the last sync", examples=["Succeeded"])
-    operation_message: str | None = Field(description="Its message, at most 300 characters", examples=[None])
+    operation_message: str | None = Field(description="Null; read the operation message in Argo CD", examples=[None])
     reconciled_at: str | None = Field(description="status.reconciledAt", examples=["2026-12-02T10:00:00Z"])
     conditions: list[ArgoCondition] = Field(description="status.conditions", examples=[[]])
     resources: int | None = Field(description="The resources the Application tracks", examples=[12])
--- a/cmapi/src/cmapi/core/plan_read.py
+++ b/cmapi/src/cmapi/core/plan_read.py
@@ -231,7 +231,7 @@
 
 def read_plan(get: Getter, namespace: str, files: Mapping[str, str | None], previous: Mapping[str, str | None] | None = None,
               *, live_only: Iterable[str] = DEFAULT_LIVE_ONLY_KEYS, skip_prefixes: Iterable[str] = DEFAULT_SKIP_PREFIXES,
-              child_metadata: bool = False) -> PlanRead:
+              child_metadata: bool = False, extra_child_keys: bool = False) -> PlanRead:
     """The read that ends a request, in every mode (#751, D2): the live cluster against the full approved plan.
 
     - The Namespace: each label and annotation of the plan, and the absence of each one the plan drops from the previous
@@ -295,7 +295,8 @@
             out.append(Difference(obj, "metadata.deletionTimestamp", None, live["metadata"]["deletionTimestamp"]))
         else:
             if kind == "Namespace" or child_metadata:
-                out += _metadata_differences(obj, doc, before.get(ident), live, skipped)
+                prior = live if extra_child_keys and kind != "Namespace" else before.get(ident)
+                out += _metadata_differences(obj, doc, prior, live, skipped)
             if kind == "ResourceQuota":
                 out += _quota_differences(obj, doc, live)
             elif kind == "LimitRange":
--- a/cmapi/src/cmapi/core/registry.py
+++ b/cmapi/src/cmapi/core/registry.py
@@ -644,11 +644,11 @@
             # Anything the client verifies with is in the fingerprint (G6 of #434): a rotated caData, a new server name, a
             # change of mode or a bundle that changed gives the caches the new client, not only a new token or URL.
             if st.client is None or self._fingerprints.get(cluster_id) != fp:
-                self._stop_caches(st)
                 ledger = CapacityLedger()
                 cache = WatchCache(client, admit=ledger.admit, dropped=ledger.dropped)
                 with self._lock:
                     # Together, under the lock `quota_watch` reads them under: a read never pairs one cache with another's ledger.
+                    self._stop_caches(st)
                     st.client, st.ledger, st.cache = client, ledger, cache
                     # Readers can query this client while its watches start. Publish its own decision with it.
                     forms = _diagnostic_forms(secret)
--- a/cmapi/src/cmapi/plugins/identity_read/__init__.py
+++ b/cmapi/src/cmapi/plugins/identity_read/__init__.py
@@ -62,8 +62,17 @@
     read."""
     scoped(c, who, cluster_id, PERMISSION)
     reads = read_kinds(c, cluster_id, ("User", "Group"))
-    rows = [_user_row(dict(u), reads) for u in reads["User"].items]
-    return page(c, cluster_id, rows, q, limit, cursor, {"kind": "User"}, reads)
+    # Only join membership for the returned page. A name lookup is byte-exact.
+    rows = [dict(u) for u in reads["User"].items]
+    result = page(c, cluster_id, rows, q, limit, cursor, {"kind": "User"}, reads)
+    members = {u["name"]: [] for u in result["items"]}
+    for group in sorted(reads["Group"].items, key=lambda g: g["name"]):
+        for name in group["users"]:
+            if name in members:
+                members[name].append(group["name"])
+    for u in result["items"]:
+        u["groups"] = members[u["name"]] if reads["Group"].available else None
+    return result
 
 
 @router.read("/users/{name}", summary="Get one user of a cluster",
--- a/cmapi/src/cmapi/plugins/sync/__init__.py
+++ b/cmapi/src/cmapi/plugins/sync/__init__.py
@@ -17,6 +17,7 @@
 from __future__ import annotations
 
 from datetime import datetime, timezone
+from itertools import islice
 from typing import Any, Mapping
 
 from fastapi import Depends
@@ -31,8 +32,8 @@
 from cmapi.core.live_read import scoped
 from cmapi.core.models import ClusterSync, NamespaceDrift
 from cmapi.core.pipeline import metadata_of, namespace_doc
-from cmapi.core.plan_read import Difference, Unreadable, read_plan
-from cmapi.core.sync import application_name
+from cmapi.core.plan_read import Difference, Unreadable, _docs, _identity, read_plan
+from cmapi.core.sync import _outside, application_name
 from cmapi.routers import ClusterId, NamespaceName, ctx, require
 
 router = DocumentedRouter("sync", prefix="/api/v1/clusters/{cluster_id}", version=__version__,
@@ -56,17 +57,17 @@
     sync = st.get("sync") if isinstance(st.get("sync"), Mapping) else {}
     health = st.get("health") if isinstance(st.get("health"), Mapping) else {}
     op = st.get("operationState") if isinstance(st.get("operationState"), Mapping) else {}
-    resources = [r for r in st.get("resources") or [] if isinstance(r, Mapping)] if isinstance(st.get("resources"), list) else []
-    conditions = [{"type": str(c.get("type") or ""), "message": _text(c.get("message")) or ""}
+    resources = st["resources"] if isinstance(st.get("resources"), list) else []
+    conditions = [{"type": _text(c.get("type")) or "", "message": "See the Application condition in Argo CD" if c.get("message") else ""}
                   for c in st.get("conditions") or [] if isinstance(c, Mapping)] if isinstance(st.get("conditions"), list) else []
-    out_of_sync = [{"kind": str(r.get("kind") or ""), "namespace": r.get("namespace") or None, "name": str(r.get("name") or ""),
-                    "status": str(r.get("status") or "Unknown"), "requiresPruning": r.get("requiresPruning") is True}
-                   for r in resources if r.get("status") != "Synced" or r.get("requiresPruning") is True]
+    out_of_sync = ({"kind": _text(r.get("kind")) or "", "namespace": _text(r.get("namespace")), "name": _text(r.get("name")) or "",
+                    "status": _text(r.get("status")) or "Unknown", "requiresPruning": r.get("requiresPruning") is True}
+                   for r in resources if isinstance(r, Mapping) and (r.get("status") != "Synced" or r.get("requiresPruning") is True))
     return {"namespace": namespace, "name": name, "state": "found", "detail": None, "sync": _text(sync.get("status")),
             "revision": _text(sync.get("revision")), "health": _text(health.get("status")),
-            "operationPhase": _text(op.get("phase")), "operationMessage": _text(op.get("message")),
+            "operationPhase": _text(op.get("phase")), "operationMessage": None,
             "reconciledAt": _text(st.get("reconciledAt")), "conditions": conditions, "resources": len(resources),
-            "outOfSync": out_of_sync[:OUT_OF_SYNC_MAX]}
+            "outOfSync": list(islice(out_of_sync, OUT_OF_SYNC_MAX))}
 
 
 def _unread(namespace: str, name: str, state: str, detail: str) -> dict[str, Any]:
@@ -77,12 +78,12 @@
 
 def _refused(namespace: str, name: str, exc: Exception) -> dict[str, Any]:
     """What a read that failed for this Application says. A cluster that cannot be read at all is the caller's 503."""
-    if isinstance(exc, KubeError) and exc.status == 403:
+    if isinstance(exc, KubeError) and exc.status in (401, 403):
         return _unread(namespace, name, "forbidden", "the reader may not read argoproj.io applications: the baseline grants "
                                                      "get and list on them")
     if isinstance(exc, KubeError) and exc.status == 404:
         return _unread(namespace, name, "not-found", f"Application {namespace}/{name} does not exist")
-    return _unread(namespace, name, "unreadable", str(exc))
+    return _unread(namespace, name, "unreadable", "the Kubernetes API could not return this Application")
 
 
 def _root(client: KubeClient, namespace: str, name: str) -> dict[str, Any]:
@@ -93,36 +94,35 @@
         return _refused(namespace, name, exc)
     if app is None:
         return _unread(namespace, name, "not-found", f"Application {namespace}/{name} does not exist")
-    return _application(namespace, name, app)
+    return client.public_fields(_application(namespace, name, app))
 
 
 def _per_namespace(client: KubeClient, namespace: str, wanted: list[str]) -> list[dict[str, Any]]:
     """The Application of each managed namespace, from one paged list of the Argo CD namespace (a get for each would be one
     call per namespace)."""
-    found: dict[str, Mapping[str, Any]] = {}
-    token: str | None = None
-    try:
-        while True:
-            out = client.list("Application", namespace=namespace, limit=500, continue_=token)
-            for app in out["items"]:
-                meta = app.get("metadata") if isinstance(app.get("metadata"), Mapping) else {}
-                if isinstance(meta.get("name"), str):
-                    found[meta["name"]] = app
-            meta = out.get("metadata") if isinstance(out.get("metadata"), Mapping) else {}
-            token = meta.get("continue") if isinstance(meta.get("continue"), str) and meta.get("continue") else None
-            if token is None:
-                break
+    if not wanted:
+        return []
+    names = set(wanted)
+    found = {}
+    try:
+        for app in client.pages("Application", namespace):
+            meta = app.get("metadata")
+            name = meta.get("name") if isinstance(meta, Mapping) else None
+            if isinstance(name, str) and name in names:
+                found[name] = client.public_fields(_application(namespace, name, app))
     except (KubeError, BadResponse) as exc:
+        if isinstance(exc, KubeError) and exc.status == 404:
+            return [_unread(namespace, name, "unreadable", "the Application collection is unavailable") for name in wanted]
         return [_refused(namespace, name, exc) for name in wanted]
-    return [_application(namespace, name, found[name]) if name in found
-            else _unread(namespace, name, "not-found", f"Application {namespace}/{name} does not exist") for name in wanted]
+    return [found[name] if name in found else _unread(namespace, name, "not-found", f"Application {namespace}/{name} does not exist")
+            for name in wanted]
 
 
 @router.read("/sync", summary="Get how Argo CD delivers a cluster",
              returns="The cluster's delivery mode and the Argo CD Application or Applications that deliver it, each with its "
                      "sync status, health, last operation and the resources that are not in sync, read live.",
              permission=PERMISSION, response_model=ClusterSync,
-             problems=["cluster-not-found", "environment-forbidden", "cluster-unreachable"])
+             problems=["cluster-not-found", "environment-forbidden", "cluster-unreachable", "read-unavailable"])
 def cluster_sync(cluster_id: ClusterId, who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
     """The Argo CD Application that cmapi reads for this cluster, read now through the cluster's reader: in `argocd` mode the
     one that cmapi waits on, in `gitops` mode with delivery.signal `argocd` the one whose status joins a request's notes. In
@@ -130,7 +130,7 @@
     `not-applicable` and says why.
 
     The name comes from integrations.yaml `delivery.argocd.rootApplication`. A template with `{namespace}` names one
-    Application for each namespace, so the answer has the Application of each managed namespace in the watch cache. Each
+    Application for each namespace, so the answer has the Application of each managed namespace on the cluster. Each
     Application is `found`, `not-found`, `forbidden` (the reader may not read it) or `unreadable`. This is Argo CD's view, a
     signal for people; `GET .../namespaces/{ns}/drift` is cmapi's own read of the cluster."""
     from cmapi.jobs.delivery import mode_of            # the jobs package imports the plugins' context: as ops/ does
@@ -152,9 +152,13 @@
         if application_name(template, cluster_id, "a") == application_name(template, cluster_id, "b"):
             out["applications"] = [_root(cache.client, ns, application_name(template, cluster_id, ""))]
         else:
-            managed = sorted(o["metadata"]["name"] for o in cache.all("Namespace")
+            managed = sorted(o["metadata"]["name"] for o in cache.client.pages("Namespace", label_selector="cmapi.net/managed=true")
                              if (o["metadata"].get("labels") or {}).get("cmapi.net/managed") == "true")
             out["applications"] = _per_namespace(cache.client, ns, [application_name(template, cluster_id, m) for m in managed])
+    except (KubeError, BadResponse) as exc:
+        raise Problem(503, "read-unavailable", "cannot list the managed namespaces for Argo CD",
+                      extra={"kind": "Namespace", "state": "forbidden" if getattr(exc, "status", None) in (401, 403)
+                             else "loading"}) from exc
     except ClusterUnreachable as exc:
         raise Problem(503, "cluster-unreachable", f"Cannot read the Argo CD Applications of {cluster_id}: {str(exc)[:200]}",
                       extra={"retryAfter": 30}) from exc
@@ -166,7 +170,7 @@
                      "each Namespace key that differs, and the open request that holds the namespace.",
              permission=PERMISSION, response_model=NamespaceDrift,
              problems=["cluster-not-found", "environment-forbidden", "object-not-found", "git-unavailable",
-                       "folder-not-utf8", "folder-not-yaml", "cluster-unreachable"])
+                       "folder-not-utf8", "folder-not-yaml", "cluster-unreachable", "read-unavailable"])
 def namespace_drift(cluster_id: ClusterId, ns: NamespaceName, who: Identity = Depends(require(PERMISSION)),
                     c: AppContext = Depends(ctx)) -> dict:
     """The namespace's folder on Git's default branch against the cluster, read now, object by object, live from the API server
@@ -179,36 +183,76 @@
     (liveOnlyKeys of metadata-keys.yaml) are left out. `state` is `pending` while a request holds the namespace, since a
     difference may then be its change on the way; else `drift` or `in-sync`. 404 `object-not-found` when neither Git nor the
     cluster has the namespace as cmapi's."""
-    from cmapi.jobs.watch_sync import _live, _rules     # read_plan's Getter and rules: as core/rebuild.py and ops/ take them
+    from cmapi.jobs.watch_sync import _rules
 
     st = scoped(c, who, cluster_id, PERMISSION)
     files, sha = c.pipeline.read_folder(cluster_id, ns)
     client = c.registry.cache(cluster_id).client         # 503 cluster-unreachable when the cluster is not connected
-    get = _live(client)
-    try:
-        try:
-            live_ns = get("Namespace", None, ns)
-        except Unreadable:
-            live_ns = None                               # read_plan reads it again and names it as a difference
-        found = read_plan(get, ns, files, None, child_metadata=True, **_rules(c))
+    children = ("ResourceQuota", "LimitRange", "ServiceAccount", "RoleBinding")
+    planned = {_identity(doc, ns) for doc in _docs(files)}
+    retained = {}
+    extra = []
+    reading = "Namespace"
+    try:
+        live_ns = client.get_object("Namespace", None, ns)
+        if files and live_ns is not None:
+            for reading in children:
+                for obj in client.pages(reading, ns):
+                    meta = obj.get("metadata")
+                    if not isinstance(meta, Mapping) or not isinstance(meta.get("name"), str):
+                        raise BadResponse(reading, 200, "listed object without a name")
+                    name = meta["name"]
+                    ident = (reading, ns, name)
+                    if ident in planned:
+                        retained[ident] = {k: obj[k] for k in ("spec", "roleRef", "subjects") if k in obj}
+                        retained[ident]["metadata"] = {k: meta[k] for k in ("labels", "annotations", "deletionTimestamp")
+                                                       if k in meta}
+                    elif (meta.get("labels") or {}).get("cmapi.net/managed") == "true":
+                        extra.append(Difference(f"{reading}/{name}", "", None, "present", removal=True))
+
+        def get(kind, namespace, name):
+            if kind == "Namespace":
+                if name != ns:
+                    raise Unreadable("the folder names another Namespace")
+                return live_ns
+            why = _outside(ns, kind, namespace, name)
+            if why:
+                raise Unreadable(why)
+            if kind in children:
+                return retained.get((kind, namespace, name))
+            try:
+                return client.get_object(kind, namespace, name)
+            except (BadResponse, KubeError) as exc:
+                raise Unreadable("the Kubernetes API could not return the object") from exc
+
+        found = read_plan(get, ns, files, None, child_metadata=True, extra_child_keys=True, **_rules(c))
+    except (BadResponse, KubeError) as exc:
+        raise Problem(503, "read-unavailable", f"cannot compare {reading} for {ns}",
+                      extra={"kind": reading, "state": "forbidden" if getattr(exc, "status", None) in (401, 403)
+                             else "loading"}) from exc
     except ClusterUnreachable as exc:
         raise Problem(503, "cluster-unreachable", f"Cannot read {ns} on {cluster_id}: {str(exc)[:200]}",
                       extra={"retryAfter": 30}) from exc
     managed_live = live_ns is not None and ((live_ns.get("metadata") or {}).get("labels") or {}).get("cmapi.net/managed") == "true"
-    differences = [d.view() for d in found.differences]
+    differences = [d.view() for d in (*found.differences, *extra)]
     if not files:
         if not managed_live:
             raise Problem(404, "object-not-found", f"{ns} is not in Git and not a namespace that cmapi manages on {cluster_id}")
         differences = [Difference(f"Namespace/{ns}", "", None, "present", removal=True).view()]
     git_doc = namespace_doc(files)
     drifted: list[dict[str, Any]] = []
-    if git_doc is not None and live_ns is not None:
+    if git_doc is not None and (git_doc.get("metadata") or {}).get("name") == ns and live_ns is not None:
         drifted = c.cfg.metadata.drifted_keys(metadata_of(git_doc), metadata_of(live_ns))
     with c.db.session() as s:
         holder = RequestRepo(s).open_holders(cluster_id).get(ns)
     state = "pending" if holder else "drift" if differences or drifted else "in-sync"
-    return {"clusterId": st.cluster_id, "namespace": ns, "state": state, "openRequest": holder,
-            "compared": found.compared if files else f"{ns} has no folder in Git", "differences": [
+    compared = found.compared
+    if not files:
+        compared = f"{ns} has no folder in Git"
+    elif differences or drifted:
+        compared = f"Compared {len(planned)} planned objects"
+    return client.public_fields({"clusterId": st.cluster_id, "namespace": ns, "state": state, "openRequest": holder,
+            "compared": compared, "differences": [
                 {"object": d["object"], "field": d["field"], "git": d["plan"], "live": d["live"], "removal": d["removal"]}
                 for d in differences],
-            "driftedKeys": drifted, "gitCommit": sha, "readAt": datetime.now(timezone.utc)}
+            "driftedKeys": drifted, "gitCommit": sha, "readAt": datetime.now(timezone.utc)})
--- a/cmapi/src/cmapi/routers/me.py
+++ b/cmapi/src/cmapi/routers/me.py
@@ -68,7 +68,10 @@
         state = "failing"                   # listed before; the last list or watch failed, and its items are the last read
     else:
         state = "stale" if stale else "ok"
-    return {"kind": kind, "state": state, "detail": error,
+    detail = f"the {kind} list or watch failed" if error else None
+    if detail and status is not None:
+        detail += f" (HTTP {status})"
+    return {"kind": kind, "state": state, "detail": detail,
             "asOf": datetime.fromtimestamp(last, tz=timezone.utc) if last is not None else None,
             "cacheAgeSeconds": round(now - last, 1) if last is not None else None}
 
@@ -79,7 +82,8 @@
         return {"state": "not-watched", "detail": "this process keeps no node watch for the cluster", "asOf": None,
                 "total": None, "notReady": None, "cordoned": None, "tainted": None}
     snap = nodes.snapshot()
-    return {"state": snap.state, "detail": snap.detail, "asOf": snap.as_of, "total": snap.total, "notReady": snap.not_ready,
+    detail = "the nodes are being listed" if snap.state == "loading" else snap.detail
+    return {"state": snap.state, "detail": detail, "asOf": snap.as_of, "total": snap.total, "notReady": snap.not_ready,
             "cordoned": snap.cordoned, "tainted": snap.tainted}
 
 
--- a/cmapi/tests/service/conftest.py
+++ b/cmapi/tests/service/conftest.py
@@ -362,6 +362,7 @@
 
     def __init__(self, cluster_id="CRC", identity="system:serviceaccount:cmapi-system:cmapi-reader"):
         self.cluster_id, self.identity = cluster_id, identity
+        self._forms = ()
         self.objects: dict[tuple[str, str, str], dict[str, Any]] = {}
         self.rv = 1
         self.applied: list[str] = []
--- a/cmapi/tests/service/test_import_checks_15.py
+++ b/cmapi/tests/service/test_import_checks_15.py
@@ -124,11 +124,13 @@
         assert all(d["fix"] for d in views[cid]["findingDetails"]), check
         assert health.json()["healthy"] is False and health.json()["watches"] == [], check
         r = client.get(f"/api/v1/clusters/{cid}/clusterroles", headers=head)
+        texts.append(r.text)
         assert r.status_code == 503 and r.json()["code"] == "cluster-unreachable", "a refused cluster is never read"
     assert views["C_OK"]["status"] == "connected" and views["C_OK"]["findings"] == []
     # The parse and TLS refusals come before any client: their token is never sent anywhere.
     assert not {"C_DUP", "C_PARSE", "C_USERINFO", "C_TLS"} & set(built)
-    logs = capsys.readouterr().out
+    captured = capsys.readouterr()
+    logs = captured.out + captured.err
     for cid in [*REFUSED, "C_OK"]:
         for text in (*texts, logs, json.dumps(ctx.registry.status_map())):
             assert token(cid) not in text, f"{cid}'s token is exposed"
--- a/cmapi/tests/service/test_live_reads_15.py
+++ b/cmapi/tests/service/test_live_reads_15.py
@@ -305,9 +305,10 @@
     with two_clusters(d, keys, monkeypatch) as (client, ctx, git, kubes):
         assert ctx.registry.clusters["KIND_B"].policy is None
         assert call(client, keys, "/api/v1/clusters/KIND_B/clusterroles").status_code == 200
-        r = call(client, keys, "/api/v1/clusters/KIND_B/clusterroles", BOT_RND, "bot")
-        assert r.status_code == 403 and r.json()["code"] == "environment-forbidden"
-        assert "no clusters.yaml entry" in r.json()["detail"]
+        for path in (*RBAC_PATHS, "users/pdoe", "groups/payments-admins", "sync", "namespaces/pay-dev/drift"):
+            r = call(client, keys, f"/api/v1/clusters/KIND_B/{path}", BOT_RND, "bot")
+            assert r.status_code == 403 and r.json()["code"] == "environment-forbidden"
+            assert "no clusters.yaml entry" in r.json()["detail"]
 
 
 def test_a_cluster_that_is_not_connected_is_503_not_empty(two, keys):
@@ -370,7 +371,8 @@
                                                                                        "abc123", 2)
         assert a["outOfSync"] == [{"kind": "Namespace", "namespace": None, "name": "b-dev", "status": "OutOfSync",
                                    "requiresPruning": True}]
-        assert len(a["conditions"][0]["message"]) == 300
+        assert a["conditions"] == [{"type": "SyncError", "message": "See the Application condition in Argo CD"}]
+        assert a["operationMessage"] is None
         _argocd(kubes["KIND_B"], {})
         assert ok(client, keys, "/api/v1/clusters/KIND_B/sync")["applications"][0]["state"] == "not-found"
         _argocd(kubes["KIND_B"], {}, forbidden=True)
@@ -439,9 +441,245 @@
     from cmapi.core.clients.kube import LISTED_RESOURCES, RESOURCES
 
     root = Path(__file__).resolve().parents[3]
-    role = next(d for d in yaml.safe_load_all((root / path).read_text()) if d and d["kind"] == "ClusterRole")
+    roles = [d for d in yaml.safe_load_all((root / path).read_text()) if d and d["kind"] in ("Role", "ClusterRole")]
+    for manifest in roles:
+        for rule in manifest["rules"]:
+            assert not any("*" in value for field in ("apiGroups", "resources", "verbs") for value in rule.get(field, ()))
+            assert "secrets" not in rule.get("resources", ())
+    role, = [r for r in roles if r["kind"] == "ClusterRole"]
+    assert all("nonResourceURLs" not in rule for rule in role["rules"])
     granted = {(g, r, v) for rule in role["rules"] for g in rule["apiGroups"] for r in rule["resources"] for v in rule["verbs"]}
+    baseline = {
+        "": {"namespaces", "resourcequotas", "limitranges", "pods", "persistentvolumeclaims", "serviceaccounts", "nodes"},
+        "wgpolicyk8s.io": {"policyreports", "clusterpolicyreports"},
+        "policies.kyverno.io": {"validatingpolicies"},
+        "rbac.authorization.k8s.io": {"roles", "rolebindings", "clusterroles", "clusterrolebindings"},
+        "user.openshift.io": {"users", "groups"},
+        "security.openshift.io": {"securitycontextconstraints"},
+    }
+    assert {(g, r) for g, r, _ in granted} == {(g, r) for g, resources in baseline.items() for r in resources}
+    assert all(v in {"get", "list", "watch"} for _, _, v in granted)
     for kind in KINDS:
         url = (RESOURCES.get(kind) or LISTED_RESOURCES[kind])[0]
         group, plural = url.split("/")[2], url.rsplit("/", 1)[1]
         assert {v for g, r, v in granted if (g, r) == (group, plural)} == {"list", "watch"}, (kind, path)
+
+
+def test_scope_of_every_live_route(two, keys):
+    client, _, _, _ = two
+    base = "/api/v1/clusters/CRC"
+    nobody = dict(roles=[], groups=[])
+    for suffix in ("", "/health"):
+        assert call(client, keys, base + suffix, nobody).status_code == 403
+        assert call(client, keys, base + suffix, BOT_RND).status_code == 200
+    for path in (*RBAC_PATHS, "users/pdoe", "groups/payments-admins", "sync", "namespaces/pay-dev/drift"):
+        response = call(client, keys, f"{base}/{path}", BOT_RND)
+        assert (response.status_code, response.json()["code"]) == (403, "environment-forbidden"), path
+        assert call(client, keys, f"{base}/{path}", nobody).status_code == 403, path
+
+
+def test_account_subject_and_namespace_group_grant_scc(two, keys):
+    client, _, _, kubes = two
+    kube = kubes["CRC"]
+    seed(kube, "crc")
+    put(kube, "SecurityContextConstraints", "ns-only", groups=["system:serviceaccounts:payments-dev"])
+    result = ok(client, keys, "/api/v1/clusters/CRC/users/system:serviceaccount:payments-dev:deployer/bindings")
+    paths = {(r["name"], r["namespace"], r["path"]) for r in result["items"]}
+    assert ("pay-admins-crc", "payments-dev", "direct") in paths
+    assert ("anyuid", "payments-dev", "scc-rbac") in paths
+    assert ("ns-only", None, "scc-groups") in paths
+    assert ("anyuid-crc", None, "direct") not in paths
+    assert ok(client, keys, "/api/v1/clusters/CRC/users/system:serviceaccount:other:deployer/bindings")["items"] == []
+
+
+def test_reader_echo_removed_from_successful_projection(two, keys):
+    from cmapi.core.clients.redact import secret_forms
+
+    client, _, _, kubes = two
+    marker = "synthetic-review-marker"
+    kubes["CRC"]._forms = secret_forms(marker)
+    put(kubes["CRC"], "Group", "test", users=[], metadata={"annotations": {"note": marker}})
+    body = ok(client, keys, "/api/v1/clusters/CRC/groups/test")
+    assert body["group"]["annotations"]["note"] == "***"
+
+
+def test_gone_or_revoked_collection_stays_unavailable_until_relisted():
+    from cmapi.core.clients.access import AccessCache
+    from cmapi.core.clients.kube import ClusterUnreachable
+
+    kube = FakeKube()
+    kube.served_groups = set(OCP)
+    put(kube, "User", "known")
+    cache = AccessCache(kube)
+    cache.sync()
+    watch = cache.watches["user.openshift.io/v1"]
+    for code, expected in ((403, "forbidden"), (404, "not-served")):
+        with pytest.raises(KubeError) as failure:
+            watch._event("User", {"type": "ERROR", "object": {"kind": "Status", "code": code}})
+        assert failure.value.status == code
+        watch._record_error("User", failure.value, "watch failed")
+        watch._record_error("User", ClusterUnreachable("offline"), "offline")
+        read = cache.read("User")
+        assert read.state == expected and read.items == ()
+        watch._list("User")
+        assert cache.read("User").items[0]["name"] == "known"
+
+
+def test_discovery_after_stop_cannot_create_watches():
+    from cmapi.core.clients.access import AccessCache
+
+    cache = AccessCache(FakeKube())
+    cache.stop()
+    cache._arrange(start=False)
+    assert cache.watches == {}
+
+
+def test_short_clean_watch_end_waits_and_resumes_from_bookmark():
+    from cmapi.core.clients.kube import WatchCache
+
+    kube = FakeKube()
+    cache = WatchCache(kube, ("Role",))
+    starts, delays = [], []
+
+    def watch(kind, rv, timeout_seconds):
+        starts.append(rv)
+        if len(starts) == 2:
+            cache.stop()
+        return iter([{"type": "BOOKMARK", "object": {"metadata": {"resourceVersion": "next"}}}])
+
+    def wait(seconds):
+        delays.append(seconds)
+        return cache._stop.is_set()
+
+    kube.watch = watch
+    cache._stop.wait = wait
+    cache._loop("Role")
+    assert starts == ["1", "next"] and delays[0] >= 1
+
+
+def test_drift_inventory_is_paged_once_and_includes_managed_live_only_objects(two, keys, monkeypatch):
+    client, _, git, kubes = two
+    kube = kubes["CRC"]
+    _drift_world(git, kube, "4", "payments")
+    kube.objects["ResourceQuota", "pay-dev", "pay-dev-quota"]["metadata"]["annotations"] = {"example.org/owner": "finance"}
+    for n in range(501):
+        put(kube, "RoleBinding", f"binding-{n:03}", "pay-dev",
+            metadata={"labels": {"cmapi.net/managed": "true" if n == 500 else "false"}})
+    original = kube.list
+    pages = []
+
+    def record(kind, *args, **kwargs):
+        if kind == "RoleBinding":
+            pages.append((kwargs["namespace"], kwargs["limit"], kwargs["continue_"]))
+        return original(kind, *args, **kwargs)
+
+    monkeypatch.setattr(kube, "list", record)
+    body = ok(client, keys, "/api/v1/clusters/CRC/namespaces/pay-dev/drift")
+    assert pages == [("pay-dev", 500, None), ("pay-dev", 500, "500")]
+    assert {(d["object"], d["field"], d["live"]) for d in body["differences"]} == {
+        ("RoleBinding/binding-500", "", "present"),
+        ("ResourceQuota/pay-dev-quota", "annotation example.org/owner", "finance")}
+    assert body["state"] == "drift"
+
+
+def test_no_folder_and_refused_namespace_is_unavailable(two, keys, monkeypatch):
+    client, _, _, kubes = two
+
+    def refused(*args):
+        raise KubeError(403, "Namespace", "forbidden")
+
+    monkeypatch.setattr(kubes["CRC"], "get_object", refused)
+    r = call(client, keys, "/api/v1/clusters/CRC/namespaces/pay-dev/drift")
+    assert (r.status_code, r.json()["code"]) == (503, "read-unavailable")
+
+
+def test_namespace_applications_use_live_inventory(test_config, fresh_db, keys, monkeypatch, tmp_path):
+    d = _config(test_config, tmp_path, kind_b="    delivery: argocd\n")
+    with two_clusters(d, keys, monkeypatch) as (client, ctx, git, kubes):
+        from dataclasses import replace
+        ctx.delivery = replace(ctx.delivery, argocd_root_application="app-{namespace}")
+        kube = kubes["KIND_B"]
+        put(kube, "Namespace", "pay-dev", metadata={"labels": {"cmapi.net/managed": "true"}})
+        put(kube, "Application", "app-pay-dev", ctx.delivery.argocd_namespace, status={"sync": {"status": "Synced"}})
+        [app] = ok(client, keys, "/api/v1/clusters/KIND_B/sync")["applications"]
+        assert (app["name"], app["sync"]) == ("app-pay-dev", "Synced")
+        kube.forbidden_kinds.add("Namespace")
+        assert call(client, keys, "/api/v1/clusters/KIND_B/sync").status_code == 503
+
+
+def test_first_wait_budget_is_shared_by_later_reads(monkeypatch):
+    from cmapi.core.clients import access
+
+    cache = access.AccessCache(FakeKube())
+    cache._thread = object()  # model an already started cache without a background thread
+    cache._started_at = 10
+    monkeypatch.setattr(access.time, "monotonic", lambda: 19)
+    monkeypatch.setattr(cache, "_answered", lambda kind: pytest.fail("waited again after startup"))
+    cache.wait_answered(("User",), 8)
+
+
+def test_user_page_joins_members_once(two, keys, monkeypatch):
+    from cmapi.plugins import identity_read
+
+    client, _, _, kubes = two
+    seed(kubes["CRC"], "crc")
+    monkeypatch.setattr(identity_read, "groups_of", lambda *args: pytest.fail("rescanning every group per user"))
+    users = ok(client, keys, "/api/v1/clusters/CRC/users")["items"]
+    assert {u["name"]: u["groups"] for u in users} == {"pdoe": ["payments-admins"], "PDoe": []}
+
+
+def test_drift_does_not_fetch_a_foreign_namespace_from_folder(two, keys, monkeypatch):
+    client, _, git, kubes = two
+    _drift_world(git, kubes["CRC"], "4", "payments")
+    git.branches["main"]["clusters/CRC/namespaces/pay-dev/namespace.yaml"] = NS_YAML.replace("name: pay-dev", "name: other")
+    git._sha("main")
+    original = kubes["CRC"].get_object
+    reads = []
+
+    def record(kind, namespace, name):
+        reads.append((kind, name))
+        return original(kind, namespace, name)
+
+    monkeypatch.setattr(kubes["CRC"], "get_object", record)
+    result = ok(client, keys, "/api/v1/clusters/CRC/namespaces/pay-dev/drift")
+    assert result["state"] == "drift"
+    assert reads == [("Namespace", "pay-dev")]
+
+
+def test_health_omits_remote_error_bodies(two, keys):
+    client, ctx, _, _ = two
+    cache = ctx.registry.cache("CRC")
+    with cache._lock:
+        cache.state["Namespace"].error = "synthetic private upstream diagnostic"
+        cache.state["Namespace"].error_status = 500
+    health = ok(client, keys, "/api/v1/clusters/CRC/health")
+    ns = next(w for w in health["watches"] if w["kind"] == "Namespace")
+    assert ns["state"] == "failing" and "500" in ns["detail"]
+    assert "private upstream diagnostic" not in ns["detail"]
+
+
+def test_scc_rule_must_match_every_dimension():
+    from cmapi.core.live_read import scc_uses
+
+    base = {"apiGroups": ["security.openshift.io"], "resources": ["securitycontextconstraints"],
+            "verbs": ["use"], "resourceNames": []}
+    for key, invalid in (("apiGroups", "unrelated"), ("resources", "pods"), ("verbs", "get"), ("resourceNames", "*")):
+        assert scc_uses([{**base, key: [invalid]}], ["anyuid"]) == []
+    assert scc_uses([base], ["anyuid"]) == ["anyuid"]
+
+
+def test_denied_discovery_uses_each_collection_result(monkeypatch):
+    from cmapi.core.clients.access import AccessCache
+
+    kube = FakeKube()
+    put(kube, "Group", "known", users=[])
+    kube.forbidden_kinds.add("User")
+
+    def denied(gv):
+        raise KubeError(403, gv, "discovery forbidden")
+
+    monkeypatch.setattr(kube, "served", denied)
+    cache = AccessCache(kube)
+    cache.sync()
+    assert cache.read("User").state == "forbidden"
+    assert [g["name"] for g in cache.read("Group").items] == ["known"]
~~~
