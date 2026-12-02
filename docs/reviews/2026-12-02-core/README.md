# Feature push 2026-12-02, stream `core`: policies, tiers, adoption scan, the Argo CD webhook and the reload (story #26)

Built by Opus 5.5 on branch `feat/26-core-remainder`. Each decision below is one the design left open; each rests on a source
fetched on 2026-12-02 and quoted. The design is docs/01 ("Policy reports (Kyverno)", "Optional integrations", "Upgrades") and
docs/02 (the endpoint catalog, "Tiers", "Adoption plugin", "Policy in one place", "Optional integrations").

| Endpoint | Permission | Code | Test |
|---|---|---|---|
| `GET /api/v1/policies` | `objects:read` | `plugins/policies/router.py`, `bundle` | `test_policies_bundle_26.py` |
| `GET /api/v1/tiers/{tier}`, `/tiers/{tier}/namespaces` | `objects:read` | `plugins/tiers/__init__.py` | `test_tiers_one_26.py` |
| `POST /api/v1/clusters/{id}/adoption:scan` | `adoption:write` | `plugins/adoption/router.py`, `scan` | `test_adoption_scan_26.py` |
| `POST /api/v1/webhooks/argocd` | none: a per-cluster bearer token | `routers/webhooks.py`, `core/argocd_webhook.py` | `test_argocd_webhook_26.py` |
| `POST /api/v1/admin/reload` | `admin:reload` | `routers/admin.py`, `core/reload.py`, `core/context.py` `replace_rules` | `test_reload_26.py` |

Not built: `POST /api/v1/admin/clusters:propose` (#761), section 6. The tiers re-render operation was built already (#26,
`ops/templates/tiers-rerender.yaml`), so nothing was added for it.

## 1. `GET /api/v1/policies`: what "bundle versions" means

Story #26, criterion 2: "Policies show bundle versions and failing resources". docs/01 says "Per cluster, the bundle tag running
against the tag pinned for the instance, and each policy's readiness. Per policy, pass, fail, warn and error counts and the
failing resources by namespace". The build has no tag: the bundle is rendered from the instance's configuration (#212), and its
identity is the hash of #244 (docs/02, "Bundle identity"). So the version is that hash, as `/policies/results` already reports it
(`hashes.rendered`, `hashes.live`, `hashState`), and each policy's version is its `cmapi.net/policy-digest`.

- Per policy, on each cluster: `live`, `current` (the digest on the cluster is the render's), `ready` (`status.conditionStatus.ready`)
  and the live `validationActions`.
- Failing resources: the report rows whose result is fail, warn or error. The PolicyReport API (wgpolicyk8s.io v1alpha2,
  kubernetes-sigs/wg-policy-prototypes `policy-report/apis/wgpolicyk8s.io/v1alpha2/policyreport_types.go` at ed0ca5a, read
  2026-12-02): "Fail provides the count of policies whose requirements were not met", "Warn provides the count of non-scored
  policies whose requirements were not met", "Error provides the count of policies that could not be evaluated". All three are
  listed; at most 20 per policy, `failingTotal` counts them all, so one policy failing on every namespace stays one bounded row.
- A value that is not known is null, never `false` or zero: the rule of #302's design B for the counts, kept for readiness.
- The same read of each cluster's cache as `/policies/results` (`_cluster` now also returns the live policies), so the two
  answers cannot disagree within one read (#402: each cache read once).

## 2. Tiers

docs/02, "Tiers", "API" gives the routes. Open: what an unknown tier answers. A GET of one tier names a resource; RFC 9110,
section 15.5.5: "The 404 (Not Found) status code indicates that the origin server did not find a current representation for the
target resource". So 404 `tier-not-found` (a new problem code), as an unknown cluster is 404 `cluster-not-found`; not the 422
`policy-violation` that a write gets for `tier-unknown`. `/tiers/{tier}/namespaces` reads the hash of each namespace's own
ResourceQuota (`own_quota`) from the watch cache, the same read as the tiers-rerender operation's `select-outdated`, so a
namespace the list calls `outdated` is one the operation renders again. Scoped as `GET /api/v1/quotas` is.

## 3. `POST .../adoption:scan`

docs/02, "Adoption plugin": "Plan every candidate on the cluster; dryRun=true by default, so a scan never opens PRs unless
asked", and "`adoption:write` stays for #252's admin operations". Open choices:

- **Status.** The dry run answers 200 with the plans, and `dryRun=false` 202 with the requests it opened: docs/02, "API contract":
  "writes return a ChangeRequest at once (202)", "?dryRun=true returns 200 with the Plan".
- **One call's size.** At most 25 candidates, the rest named in `notScanned`. Each plan reads the cluster and runs the policy check,
  whose slots every write shares (#708), so a cluster of hundreds of candidates in one call would hold the validator and run past a
  request's time. The fan-out of a whole cluster in the background is the adoption-sweep operation of docs/02 (not built).
- **Idempotency.** The scan's Idempotency-Key covers the scan: each namespace's request takes the SHA-256 of the key and the name.
  draft-ietf-httpapi-idempotency-key-header-07, section 2 (read 2026-12-02): "An idempotency key is a unique value generated by
  the client which the resource uses to recognize subsequent retries of the same request", and section 2.2: it "MUST NOT be
  reused with another request with a different request payload". One client key is one scan; the derived keys give each of its
  namespace requests its own, so a retry of the scan opens nothing twice, and no namespace's request shares another's key. A
  namespace held by an open request is refused `change-pending`, as `:adopt` refuses it.
- **Partial failure.** A refused plan is listed with its problem and the others go on: each adoption is its own request (docs/02:
  "One request for each namespace").

## 4. `POST /api/v1/webhooks/argocd`

docs/02's module catalog: "plugins/sync | POST /webhooks/argocd (per-cluster token)". The sources and each step are in the
module's docstring (`core/argocd_webhook.py`); in short:

- **Authentication.** Argo CD Notifications signs nothing: its webhook service has `url`, `headers`, `basicAuth`,
  `insecureSkipVerify` and the retry settings, and sets each configured header on the request (argoproj/notifications-engine,
  `pkg/services/webhook.go`, `WebhookOptions` and `intoRetryableHttpRequest`: "retryReq.Header.Set(header.Name, header.Value)",
  read 2026-12-02). So the token is a bearer token in `Authorization`, which RFC 6750 defines; a missing or wrong one is 401 with
  `WWW-Authenticate: Bearer error="invalid_token"` (section 3.1: "invalid_token ... The resource SHOULD respond with the HTTP 401
  (Unauthorized) status code"). Unlike the Git webhook's HMAC, a bearer token has a challenge, so 401 is right here (the Git
  webhook's 403 reasoning, `routers/webhooks.py`, does not apply).
- **One token per cluster**, checked before the body is read: every cluster's token is compared in constant time, the match names
  the cluster, and a body naming another cluster is refused. Two clusters given one token are both refused.
- **Where the tokens live.** Secret `cmapi-argocd-webhook`, one key per cluster ID, mounted as a folder and read at each delivery:
  "When a volume contains data from a Secret, and that Secret is updated, Kubernetes tracks this and updates the data in the volume,
  using an eventually-consistent approach" (kubernetes.io, "Secrets", read 2026-12-02), so a token rotates with no restart. An
  empty folder (the optional Secret absent) is off, 404 `webhook-not-configured`, as the Git receiver with no secret.
- **Idempotent deliveries.** Argo CD sends no delivery ID, and "The webhook service will automatically retry the request if it
  fails due to network errors or if the server returns a 5xx status code" (Argo CD docs, "Webhook", read 2026-12-02): a retry is the
  same body. The SHA-256 of the body is the delivery's key in `webhook_deliveries` (provider `argocd`), with the Git receiver's
  insert-first rule (#783). The template names `finishedAt`, so two syncs of one revision are two deliveries.
- **What it does.** It moves the waiting `watch_sync` (merged) or `prune` (awaiting_prune) job of each request that the notified
  Application delivers to now; the job reads the cluster as on every poll. The per-cluster `syncSignal: notify` and its 10-minute
  reconcile pass stay #767: building them changes the poll of every merged request, which is that issue's design.

## 5. `POST /api/v1/admin/reload` and the watch

docs/01, "Upgrades": "Configuration reloads when its ConfigMap changes, and every pod reports the config hash it runs";
docs/01: "Startup, /admin/reload and CI on the config repository refuse a file that breaks this, and the previous configuration
stays in force". The precedent: "Prometheus can reload its configuration at runtime. If the new configuration is not well-formed,
the changes will not be applied. A configuration reload is triggered by sending a SIGHUP to the Prometheus process or sending a
HTTP POST request to the /-/reload endpoint" (prometheus/prometheus, `docs/configuration/configuration.md`, read 2026-12-02).

- **Every pod, not only the one called.** An HTTP call reaches one API replica, and the worker serves no HTTP. A ConfigMap volume
  "When a ConfigMap currently consumed in a volume is updated, projected keys are eventually updated as well. The kubelet checks
  whether the mounted ConfigMap is fresh on every periodic sync" (kubernetes.io, "ConfigMaps", read 2026-12-02). So each process
  watches its own files every 30 seconds (the API in a thread, the worker between jobs) and reloads the same way; the call reloads
  the answering process at once. The instance converges without a call reaching each pod.
- **All or nothing.** Every file is loaded and checked as the start checks it (`load_instance`); the new rules replace the running
  ones only when all pass, and the new pipeline, bundle and validator are each put in place by one assignment.
- **What reloads.** approval-rules.yaml, tiers.yaml, expiration.yaml, authz-roles.yaml and adoption.yaml, which are read at each
  request through the context. The others feed objects made once at the start (the routes plugins.yaml mounts, the API document
  and request schemas of metadata-keys.yaml, the cluster registry of clusters.yaml, the Git host, the sign-in and the policy
  engine of instance.yaml, the engines of integrations.yaml, the capacity sources): a change to one refuses the reload, 409
  `reload-needs-restart`, rather than run half a new configuration. The chart restarts the pods on any ConfigMap change anyway
  (docs/18). `cmapi_config_reload_failed{file}` is the design's metric.

## 6. `POST /api/v1/admin/clusters:propose` (#761): not built, and why

#761 says it needs a decision first: where the clusters.yaml pull request goes. The design gives two pointers that do not agree
on the mechanism: docs/01, "Connection from the import, policy from Git", and "writes return 422 cluster-not-writable until the
cluster-onboard operation merges its entry", against the build, where clusters.yaml is a key of the ConfigMap `cmapi-config`
(docs/02, "On CRC and kind, clusters.yaml is in the ConfigMap `cmapi-config` ... not in the cluster-configs repository").

Building it needs, beyond the decision, a request whose plan changes a file outside a namespace folder. Every step of the delivery
pipeline today is a namespace's: `folder(cluster, namespace)` in `push_branch`, the kubeconform and Kyverno checks of `pr_checks`,
the read of the cluster's objects that ends a request in `watch_sync`, and the lock on `(cluster_id, namespace)`
(`uq_cr_open_namespace`). A clusters.yaml request needs its own plan, check and end (the instance runs the entry), and
clusters.yaml is a restart file of the reload above, since the registry and its watches are made at the start. That is a design
of its own, not a route; building a route that opens a pull request and leaves the rest would be the stub that RULES.md forbids.
#761 stays open with this analysis; cluster-onboard keeps refusing at propose-registry with its number.

## Review and ruling (2026-12-02, houston mayday)

Reviewer 1: Codex gpt-6.2-astra (`review/reviewer-1-codex.md`). Reviewer 2: a second, independent Codex gpt-6.2-astra session, in
place of Fable while Claude tokens are short (the owner's houston mayday), which checked each line of reviewer 1's patch and wrote
the final one (`review/reviewer-2-codex.md`, `review/reviewer-2-final-fix.diff`). The coordinator accepts reviewer 2's rulings:
two High on reload kept (one configuration generation per request, published by one reference swap; the restart check and the
loader read the same bytes), the docs/13 token kept out of process arguments, the webhook's token inventory complete or refused,
the adoption scan's retry replays its first selection, and reviewer 2's R2-01 (the OpenAPI document follows a reload) and R2-02.
A Fable review stays owed (label `review:fable`).
