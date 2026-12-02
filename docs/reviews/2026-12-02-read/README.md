# Story #15: the live cluster reads

Part of story #15. The design is docs/02, "Endpoint catalog" (core, rbac-read, identity-read, sync) and "Module catalog"
(`plugins/rbac_read, identity_read`, `plugins/sync`), with docs/02 "Reading users, groups and RBAC" and its "Rules for every
read", and docs/01 "Lists page, search and export the same way". This record holds the decisions that the design left open,
each with the primary source it rests on, and what is not built.

Written by the implementer (Opus 5.5, high) on 2026-12-02. Every source below was fetched that day.

## What is built

| Endpoint | Permission | Read from |
| --- | --- | --- |
| `GET /api/v1/clusters/{clusterId}` | `clusters:read` | The registry (`routers/me.py`, `get_cluster`) |
| `GET /api/v1/clusters/{clusterId}/health` | `clusters:read` | The registry, the watch cache and the node watch; no call to the cluster (`cluster_health`) |
| `GET .../namespaces/{ns}/roles`, `/rolebindings`; `GET .../clusterroles`, `/clusterrolebindings`, `/sccs` | `objects:read` | The cluster's access cache (`plugins/rbac_read`) |
| `GET .../users`, `/users/{name}`, `/users/{name}/bindings`; `GET .../groups`, `/groups/{name}`, `/groups/{name}/bindings` | `objects:read` | The access cache (`plugins/identity_read`) |
| `GET .../sync` | `objects:read` | The Argo CD Application, read live through the reader (`plugins/sync`) |
| `GET .../namespaces/{ns}/drift` | `objects:read` | Git's default branch against the cluster, every object read live (`plugins/sync`) |

The pieces: `core/clients/access.py` (the access cache), `core/live_read.py` (scope, paging, effective access),
`core/clients/kube.py` (`LISTED_RESOURCES`, `list_path`), `core/registry.py` (`ClusterRegistry.access`), the problem
`read-unavailable` (503), the reader's grants in `deploy/manifests/environments/crc/reader/00-cmapi-reader.yaml` and
`deploy/kind-import/reader.yaml`, and the tests `test_live_reads_15.py` and `test_import_checks_15.py`.

## D1. The RBAC and identity reads come from a watch cache that the first read starts

docs/02: "Each cluster gets a watch-based cache with a full relist every 30 minutes; the first list is paged at 500 with continue
tokens. Reads are served from the cache with asOf and cacheAge". Built as written, on the existing `WatchCache`
(`chunk=500`, `RELIST_SECONDS = 1800`). The design does not say when the cache starts. Chosen: on the first read of the
cluster's access, in the API process, which then waits up to 8 seconds for the kinds it reads to have an answer
(`ClusterRegistry.access`, `ACCESS_FIRST_WAIT`). Reasons: the worker serves no read, so it opens no watch (as the node watch,
which only the API opens, `core/context.py`); a cluster whose access nobody reads is never listed for it; and every relist
already bounds the cost per cluster. The cache is dropped with the cluster's other caches when the cluster drops or its client
changes (`_stop_caches`), and made again when the client it was made with is no longer the cluster's.

## D2. OpenShift kinds come from discovery; a refused or missing kind is never an empty list

docs/02, "Rules for every read": "A 403 on an optional read is reported as unavailable, distinct from an empty list, and named in
the response's coverage block. It is never shown as \"no users\" or \"no groups\"", and "A missing CRD is detected only from a
404 on that CRD's own path". As the policy reports do (`core/clients/policyreports.py`), the cache asks discovery
(`GET /apis/security.openshift.io/v1`, `GET /apis/user.openshift.io/v1`) every 5 minutes: a group that is not served is
`not-served` and is never listed. A 401 or 403 on a list is `forbidden`. Every answer carries `coverage`, one entry per kind read,
with `state` (`ok`, `stale`, `loading`, `forbidden`, `not-served`), `asOf` and `cacheAgeSeconds`. A list answers 200 with the
coverage; a read of one user or group answers 503 `read-unavailable` (new problem type) with `kind` and `state`, never 404,
because cmapi cannot tell that the object is not there.

The kinds are listable and watchable. openshift/api `release-4.18`, `user/v1/types.go`, read 2026-12-02: User and Group carry
`// +genclient` and `// +genclient:nonNamespaced` and no `+genclient:onlyVerbs` (that marker is on UserIdentityMapping only), so
the generated client has list and watch; the same for SecurityContextConstraints in `security/v1/types.go`.

## D3. The reader gets list and watch on the new kinds, and no get

The reads are served from the cache, which lists and watches; nothing gets one object. So the CRC and kind readers get `list`
and `watch` on `roles`, `rolebindings`, `clusterroles`, `clusterrolebindings`, `securitycontextconstraints`, `users` and
`groups`, and no `get` (least privilege, as #748 gave `list` alone). `rolebindings` goes from `list` to `list, watch`; the test of
#748 that held it to `list` alone now holds the adoption kinds to the verbs the code uses. The baseline example
(`examples/baseline/cmapi-reader-rbac.yaml`) already grants get, list and watch on all of them. These manifests have not been
applied to CRC or kind by this change: the builder has no cluster access.

## D4. Subjects and effective access follow the authorizer

- A ServiceAccount subject without a namespace takes the RoleBinding's own. kubernetes v1.31.0,
  `pkg/registry/rbac/validation/rule.go`, `appliesToUser`: "default the namespace to namespace we're working in if its
  available." A ClusterRoleBinding has none to give, so such a subject keeps none, and the authorizer returns false for it.
- A subject named twice is one subject (docs/02: "A subject named twice (OLM does this) is one row").
- `use` on an SCC through RBAC is matched by Kubernetes' own rule helpers, kubernetes v1.31.0
  `pkg/apis/rbac/v1/evaluation_helpers.go`: `VerbMatches` (`rbacv1.VerbAll`), `APIGroupMatches` (`rbacv1.APIGroupAll`),
  `ResourceMatches` (`rbacv1.ResourceAll`) and `ResourceNameMatches` ("if len(rule.ResourceNames) == 0"). OpenShift: "You can
  specify SCCs as resources that are handled by RBAC" (openshift-docs `enterprise-4.18`,
  `modules/security-context-constraints-rbac.adoc`). A RoleBinding's `use` holds in its namespace, and the grant row says so.
- Group members are de-duplicated and sorted, and matched byte for byte (docs/02; openshift/api `OptionalNames`: "an array that
  may also be left nil").
- The groups OpenShift gives every user (system:authenticated, system:authenticated:oauth) are not Group objects and are the
  same for every user, so a user's grants through them are not listed; `GET .../groups/system:authenticated/bindings` lists them.

## D5. The plugin names are `rbac_read`, `identity_read` and `sync`

docs/02 writes `rbac-read` and `identity-read`. A plugin's name is its router's `plugin`, the key of `BUILT_IN`
(`core/plugins.py`, held by `test_plugins_switch.py`), and the start of each operationId, which the API lint wants "in lower case
with underscores" (`contract/spectral/.spectral.yaml`, `cmapi-operation-id-of-plugin`). So `plugins.yaml` names them
`rbac_read` and `identity_read`. The examples' `plugins.yaml` enable them.

## D6. Scope and paging

- RBAC, identity, sync and drift take `objects:read` in the cluster's environment, as `GET .../namespaces` does; a role limited
  to other environments gets 403 `environment-forbidden`. A cluster with no clusters.yaml entry has no environment: only a role
  that no environment limits reads it, as for `:probe` and the adoption list. `GET /clusters/{id}` and `/health` take
  `clusters:read`, unscoped, as the list does.
- Every list is on the one list contract (`core/listquery.py`): `limit`, a signed `cursor` bound to the cluster, the text `q`
  and the path, `letters`. A user's or group's grants are paged by a key that starts with the name, so the letters are the
  names'.
- Each item carries `clusterId`, a plain string as in `ClusterView`: an import Secret's label is not checked against
  `ClusterScoped`'s pattern at import, so the pattern would turn a read of such a cluster into a 500.

## D7. Sync is Argo CD's view, drift is cmapi's read

`GET /sync` reads the Application that cmapi already reads (`integrations.yaml delivery.argocd`), with Argo CD's status fields
(argo-cd `v3.1.0`, `pkg/apis/application/v1alpha1/types.go`: `ApplicationStatus` `sync`, `health`, `conditions`,
`reconciledAt`, `operationState`, `resources`; `SyncStatus` `status` and `revision`; `ResourceStatus` `status` and
`requiresPruning`; the codes `Synced`, `OutOfSync`, `Unknown`). In `apply` mode, and in `gitops` mode without
`delivery.signal: argocd`, no Application of cmapi's delivers the cluster, and the answer says `not-applicable`, as the
onboarding preflight does (`ops/__init__.py`, `_root_application`). A name template with `{namespace}` gives one Application per
managed namespace, read with one paged list.

`GET .../drift` is `read_plan` (core/plan_read.py), the read that ends a request, with `child_metadata=True`, against the folder
on Git's default branch, every object read live (the Getter of `jobs/watch_sync.py`), plus `MetadataKeys.drifted_keys` on the
Namespace in both directions, as the namespace read's `sync` does.

## The review and its rulings (2026-12-02)

Reviewer 1 (Codex gpt-6.2-astra) reviewed head `b35e5c63` statically: its report is `review/reviewer-1-codex-report.md`.
Reviewer 2 (Fable) checked each of its findings against the design and the code and wrote the patch that the coordinator ruled
and accepted, `review/reviewer-2-fix.diff`, applied by the implementer on the branch as it stood after the CI fixes. The rulings
add to the decisions above:

- **D4, a ServiceAccount.** `GET .../users/{name}/bindings` reads a ServiceAccount by its user name,
  `system:serviceaccount:<namespace>:<name>`. A binding that names it as a ServiceAccount subject is `direct`: kubernetes v1.31.0
  `rule.go`, `appliesToUser`, "serviceaccount.MatchesUsername(saNamespace, subject.Name, user.GetName())". Its two groups,
  `system:serviceaccounts` and `system:serviceaccounts:<namespace>` (kubernetes v1.31.0
  `staging/src/k8s.io/apiserver/pkg/authentication/serviceaccount/util.go`, `MakeGroupNames`), are its groups, so their
  bindings are `group` and the SCCs that name them count. A binding that names one account twice gives one row per path
  (`core/live_read.py`, `service_account_groups` and `grants`).
- **D1, the cache's start and its failures.**
  - The RBAC watches start before discovery answers: RBAC needs none, so a slow discovery does not hold its lists.
  - The first wait is once for each cache, from its start (`AccessCache.wait_answered`): a kind that never answers does not hold
    each later read for 8 seconds, and the reads share one thread pool.
  - A discovery that the cluster refuses (401, 403) cannot say whether a group is served, so each kind's list answers for
    itself, `forbidden` or its objects, instead of staying `loading`.
  - A refusal stays until a list succeeds (`WatchCache._record_error`): a retry that then fails another way (a timeout, a 5xx)
    does not give the grant back, so a refused kind's old items are never served as current. This holds for every WatchCache:
    the quotas (#393), the nodes and the access cache.
  - A refused watch backs off (reviewer 2's M-A): after a refusal, a list that succeeds does not reset the backoff, so a reader
    that may list a kind and not watch it (rolebindings with `list` alone, as before this change, #748) does not relist the
    whole collection every second. A watch that runs to its end resets it.
  - A discovery pass that was under way when the cache stopped starts no watch.
- **D7, sync and drift.**
  - `GET .../sync` with a per-namespace Application template is 503 `cluster-unreachable` (with `retryAfter` 5) while the
    cluster's Namespace cache has not listed: `applications: []` would say that cmapi manages no namespace there. The Argo CD
    namespace is read in pages, and only the wanted Applications are kept, as their few status fields.
  - One drift read makes each list and each get once (`_OnceReader`), and reads only the namespace asked and the objects in it:
    a document of the folder that names another Namespace, a cluster-scoped kind or a name that is no path segment is a
    difference, never a read (`_drift_getter`, with `core/sync.py` `_outside`).
  - A Namespace that cannot be read, for a namespace with no folder in Git, is 503 `cluster-unreachable`, never 404: nothing else
    says whether the cluster has it as cmapi's.
  - Argo CD's `conditions` and `operationState` messages stay in the answer for `objects:read` (the coordinator, by precedent,
    `decisions` item 18). **Argo CD must be at or above v2.13.4, v2.12.10 or v2.11.13 on its line**: earlier versions leaked
    secret values in those messages. GHSA-47g2-qmh2-749v, "Secret values are not scrubbed from patch errors": "A vulnerability
    was discovered in Argo CD that exposed secret values in error messages and the diff view"; affected "<=v2.13.3, <=v2.12.9,
    <=v2.11.12", patched "v2.13.4, v2.12.10, v2.11.13"
    (https://github.com/argoproj/argo-cd/security/advisories/GHSA-47g2-qmh2-749v, read 2026-12-02).
  - Reporting live objects that Git does not hold as drift is a possible feature, not a defect of this change, and is not built
    unless the owner asks.
- **D3, the rollout order.** Apply the reader manifest (`deploy/manifests/environments/crc/reader/00-cmapi-reader.yaml`, or the
  baseline's on other clusters) **before** the code that reads with it. In the other order the access cache's lists are refused:
  the reads answer `forbidden` in `coverage` until the grant is there, and since a refused watch now backs off (D1), the
  RoleBindings watch of a reader with `list` alone does not relist every second meanwhile.

The Low findings of the review are filed together as #914.

## Not built

- The `Identity` kind and the OAuth CR: docs/02 reads them to match an Identity with the providers the OAuth CR still
  configures. No endpoint of story #15 shows an Identity; a User's `identities` are shown as the User holds them.
- GroupSync, NamespaceConfig and GroupConfig, and the attribution of a group to its GroupSync.
- The namespace-configuration-operator's provenance. docs/02 names "the namespace-configuration-operator's labels". Its README
  (redhat-cop/namespace-configuration-operator, master, read 2026-12-02) names no label, annotation or ownerReference that it
  sets on what it creates, so no rule is invented here: `managedBy` is `cmapi` or null.
- `POST /webhooks/argocd` of the sync plugin, and `localresourceaccessreviews` for "who can do this here".
- The proof on CRC and on the kind cluster: the reader manifests above must be applied there first.
