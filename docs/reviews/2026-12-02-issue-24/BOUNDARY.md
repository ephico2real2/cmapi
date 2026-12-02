# #24: the boundary between token issuance now and the deferred token guardrails

Story #24, third acceptance criterion: "Yoda and Rex explicitly review the boundary between current token issuance and
deferred token guardrails before this story starts, shown by a review record under `docs/reviews/`". This record states the
boundary. It is written before the code of `POST /api/v1/clusters/{clusterId}/namespaces/{ns}/serviceaccounts/{sa}/tokens`,
and the coordinator has it reviewed by two reviewers before the code is reviewed. Written by Opus 5.5 (`high`) on 2026-12-02,
from `origin/main` `c295a31c`.

Each sentence below says either what the code of this stream does ("built"), or what the design defers ("deferred"). Nothing
here is built yet at the commit that adds this file.

## What the design says

The sentences of the design that this record works from, quoted from `origin/main` `c295a31c`:

| Source | It says |
|---|---|
| docs/01, "Requirements and constraints" | "SA token guardrails: Deferred. Requirement 11 is out of scope for now." and "Writes: Only through Git. The one direct call is ServiceAccount token issuance (sa-tokens)." |
| docs/01, "Operational safety" | "An audit\_events table records ... ServiceAccount token issuance (subject, ServiceAccount and expiry, never the token) ... sa-tokens responses are never kept in the idempotency cache." |
| docs/02, "Roadmap plugins" | "SA token guardrails (lifetime caps, active-token limits, issuance alerts) are deferred and not designed here." |
| docs/02, endpoint catalog | "sa-tokens: POST /namespaces/{ns}/serviceaccounts/{sa}/tokens: Direct (TokenRequest)" |
| docs/05, "Resource scope" | "ServiceAccount token: Read No, Write Issue, Direct, TokenRequest with bounded expiry" and "SA tokens are direct because the token must be returned to the caller." |
| docs/02, "Cluster connections and auto-import" (after #398's review, commit `14183d03`) | "The baseline keeps the reserved `cmapi-token-issuer` ClusterRole empty, including on reapply to older installations. Existing bindings in managed workload namespaces therefore grant the reader no token issuance there. A future sa-tokens implementation needs a separate issuer identity." |
| docs/02, "Plugin architecture" | `overrides: prod: prod: disabled: [sa-tokens]  # example: no self-service tokens in prod` |

So the design decides four things that this stream builds as written: issuance is direct (no change request, no Git), it
is a TokenRequest with a bounded expiry, it is audited without the token, and its response is never stored. It decides one
more that changes what the baseline lays down: the reader must not issue tokens, so the issuer is a separate identity. It
defers the guardrails by name: lifetime caps, active-token limits and issuance alerts.

## The primary sources

Read on 2026-12-02. Each file is kept in the builder's notes folder, `feature-push/tok/sources/`.

1. Kubernetes `authentication/v1` `TokenRequestSpec`, at `release-1.31` (Kubernetes 1.31 is OpenShift 4.18, the oldest
   release cmapi supports) and `master`
   (<https://github.com/kubernetes/api/blob/release-1.31/authentication/v1/types.go>):
   - `audiences`: "audiences are the intendend audiences of the token. A recipient of a token must identify themself with an
     identifier in the list of audiences of the token, and otherwise should reject the token. A token issued for multiple
     audiences may be used to authenticate against any of the audiences listed but implies a high degree of trust between
     the target audiences."
   - `expirationSeconds`: "expirationSeconds is the requested duration of validity of the request. The token issuer may
     return a token with a different validity duration so a client needs to check the 'expiration' field in a response."
   - `boundObjectRef`: "boundObjectRef is a reference to an object that the token will be bound to. The token will only be
     valid for as long as the bound object exists. NOTE: The API server's TokenReview endpoint will validate the
     BoundObjectRef, but other audiences may not. Keep ExpirationSeconds small if you want prompt revocation."
   - `TokenRequestStatus.expirationTimestamp`: "expirationTimestamp is the time of expiration of the returned token."
2. The API server's handling, at `release-1.31`:
   - The default, `pkg/apis/authentication/v1/defaults.go`: an unset `ExpirationSeconds` becomes `60 * 60`, one hour.
   - The bounds, `pkg/apis/authentication/validation/validation.go`: "may not specify a duration less than 10 minutes" and
     "may not specify a duration larger than 2^32 seconds".
   - `pkg/registry/core/serviceaccount/storage/token.go`, `Create`: "Default unset spec audiences to API server audiences
     based on server config", and with `--service-account-max-token-expiration` set, "requested expiration of %d seconds
     shortened to %d seconds". The answer's `expirationTimestamp` is the time of issue plus the granted seconds.
3. KEP-1205, "Bound Service Account Tokens"
   (<https://github.com/kubernetes/enhancements/blob/master/keps/sig-auth/1205-bound-service-account-tokens/README.md>):
   "Security: JWTs are not time bound. A JWT compromised via 1 or 2, is valid for as long as the service account exists",
   and "Tokens issued from this API will be audience bound ... A recipient of a token is responsible for verifying that it
   identifies as one of the values in the audience claim, and should otherwise reject the token."
4. Kubernetes, "Managing Service Accounts"
   (<https://github.com/kubernetes/website/blob/main/content/en/docs/reference/access-authn-authz/service-accounts-admin.md>):
   "Short lived ServiceAccount tokens automatically expire after the time-limit specified during their creation. There is no
   central record of tokens issued, so there is no way to revoke individual tokens. If you have to revoke a short-lived token
   before its expiration, you can delete and re-create the ServiceAccount it is associated to. This will change its UID and
   hence invalidate **all** ServiceAccount tokens that were created for it." And on bound objects: "Secret (can be used to
   allow revoking a token by deleting the Secret)".
5. Kubernetes, "Using RBAC Authorization"
   (<https://github.com/kubernetes/website/blob/main/content/en/docs/reference/access-authn-authz/rbac.md>): "You cannot
   restrict **deletecollection** or top-level **create** requests by resource name. ... However, the **create** limitation
   applies only to top-level resources, not subresources." So `create` on `serviceaccounts/token` can be limited to named
   ServiceAccounts.
6. OWASP Logging Cheat Sheet, "Data to exclude"
   (<https://github.com/OWASP/CheatSheetSeries/blob/master/cheatsheets/Logging_Cheat_Sheet.md>): "The following should usually
   not be recorded directly in the logs, but instead should be removed, masked, sanitized, hashed, or encrypted: ... Access
   tokens ... Authentication passwords".
7. OWASP Secrets Management Cheat Sheet
   (<https://github.com/OWASP/CheatSheetSeries/blob/master/cheatsheets/Secrets_Management_Cheat_Sheet.md>): secrets should
   "Exist only for as long as necessary", "Be revocable" and "Never be logged"; and "Audit logs must capture secrets-specific
   events: Secret access requests, approvals, and rejections, recording the requesting identity, target secret, and role."
8. RFC 6749, section 5.1 (<https://www.rfc-editor.org/rfc/rfc6749#section-5.1>): "The authorization server MUST include the
   HTTP "Cache-Control" response header field with a value of "no-store" in any response containing tokens, credentials, or
   other sensitive information". cmapi is not an OAuth authorization server, and the rule is the standard practice for any
   answer that carries a bearer token.

## What token issuance does now (built by this stream)

### Who may issue, and for what

| Check | Refusal | Why |
|---|---|---|
| A valid Keycloak token (the router's sign-in) | 401 `unauthenticated` | As every route (docs/14, step 1) |
| The caller's bucket of the `write` class (`core/ratelimit.py`, `rate_class`: a POST) | 429 `rate-limited` | As every write (#689) |
| The new permission `serviceaccounts:token`, in the cluster's environment | 403 `forbidden`, 403 `environment-forbidden` | A permission of its own, so an instance can give or take it apart from `serviceaccounts:write` in `authz-roles.yaml`. Built-in holders: `cmapi-requester`, `cmapi-operator` and `cmapi-admin`, who already request ServiceAccounts (`serviceaccounts:write`). The bot role `cmapi-automation` and `cmapi-onboarding` do not hold it; a site that wants a pipeline to issue tokens gives its bot role the permission in `authz-roles.yaml` |
| The cluster is known, served by this instance and writable (`ClusterRegistry.writable`: a clusters.yaml entry with `writes` not false) | 404 `cluster-not-found`, 422 `environment-not-served`, 422 `cluster-not-writable` | Issuance is a write, the one direct one (docs/01). A cluster that takes no writes takes none |
| plugins.yaml enables `sa-tokens`, and no override disables it in the cluster's environment | No route (disabled), 422 `plugin-disabled` (overridden) | docs/02's own example disables it in prod |
| The namespace is on the cluster and labelled `cmapi.net/managed=true` (the reader's watch cache) | 404 `object-not-found`, 422 `namespace-not-managed` | cmapi grants access only in namespaces it manages (docs/01, "ServiceAccount access") |
| The ServiceAccount is declared in the namespace's folder in Git (`serviceaccounts.yaml`, which the renderer writes for the ServiceAccounts cmapi manages) | 422 `serviceaccount-not-managed` | The cluster's grant covers every ServiceAccount of the namespace, including `default`, `builder`, `deployer` and those other operators make. cmapi issues tokens only for the ServiceAccounts it grants and audits, so the target is the one the caller requested *and* one cmapi manages |
| The ServiceAccount exists on the cluster | 404 `object-not-found` | The TokenRequest of a missing ServiceAccount is 404 on the cluster |
| The namespace holds the issuer's RoleBinding (below) | 422 `token-issuer-not-bound` | A namespace delivered before this change holds only the old, inert binding until its next change re-renders its folder |
| An issuer credential is imported for the cluster: exactly one issuer import names it, with a token | 422 `token-issuer-not-imported` | The reader cannot issue (docs/02); without the issuer import no token can be issued |
| The cluster takes the issuer's TokenRequest | 503 `token-issuer-unavailable` when it answers 401 or 403 (the issuer token expired, or the binding is not on the cluster yet) or an answer without a token and its expiry; 503 `cluster-unreachable` when it cannot be reached | A fault of the deployment, not of the call; the detail names the status only |

`Idempotency-Key` is not read: docs/01 keeps sa-tokens responses out of the idempotency cache, so a retry is a new issuance
and a new token. `?dryRun` is refused with 400 `dry-run-not-supported`, as on every write without a dry run (#606). There is
no `If-Match`: a token is not a resource with a version. There is no change request and no approval: the design makes the
call direct.

### What is issued

| Field of the TokenRequest | What cmapi sends | Source |
|---|---|---|
| `expirationSeconds` | The caller's `expirationSeconds`, from 600 to 86400; 3600 when it sends none | 600 is the API server's floor (source 2). 3600 is the API's own default (source 2). 86400, one day, is the one fixed upper bound of this stream: docs/05 requires a "bounded expiry", and its "Superseded designs to drop" lists "Long-lived cluster-admin SA tokens (2 to 10 years)", replaced by "Scoped SAs with scheduled rotation". A day covers a pipeline run or a working day; a longer need is the deferred lifetime-cap policy. The cluster may grant less (`--service-account-max-token-expiration`); cmapi returns and audits the granted `expirationTimestamp`, never the requested value, because the API says "a client needs to check the 'expiration' field" (source 1) |
| `audiences` | The caller's `audiences`, 1 to 10 distinct strings of 1 to 253 characters with no space or control character; none sent: the field is left out, so the API server's own audiences apply | Source 2: an unset list becomes the API server's audiences. A caller that sends a list gets a token for those audiences only (source 1, source 3). The answer returns the audiences the cluster issued for |
| `boundObjectRef` | Never sent | The caller is outside the cluster and has no Pod; binding to a Secret would make cmapi create Secrets on the cluster, a second direct write the design does not have (see "Deferred") |

The answer is 200 with `clusterId`, `namespace`, `serviceAccount`, `token`, `expiresAt` (the cluster's
`expirationTimestamp`, RFC 3339 in UTC) and `audiences`, and the header `Cache-Control: no-store` (source 8). The front door
also sets `no-store` on every API answer (`deploy/tests/front-door-test.py`); the API sets it itself so an answer read
directly from the API pod carries it too.

### The issuer identity (the change to the baseline)

docs/02 requires "a separate issuer identity", and keeps the reserved `cmapi-token-issuer` ClusterRole empty because the
RoleBindings already in Git name the reader as its subject. So the issuer gets new names, and the reserved name stays inert
for good:

| Object (on each cluster, laid down by the baseline) | What it holds |
|---|---|
| ServiceAccount `cmapi-system/cmapi-issuer` | The issuer identity. It reads nothing |
| ClusterRole `cmapi-issuer` | `create` on `serviceaccounts/token`, and nothing else. Never bound cluster-wide |
| Role and RoleBinding `cmapi-issuer-renew` in `cmapi-system` | `create` on `serviceaccounts/token` with `resourceNames: [cmapi-issuer]`: the issuer renews its own import, as the reader does with `cmapi-reader-renew` |
| ClusterRole `cmapi-token-issuer` | Unchanged: `rules: []`, reserved, so the old bindings to the reader grant nothing |

| Object (rendered by cmapi into each managed namespace's folder, `token-issuer-rolebinding.yaml`) | What it holds |
|---|---|
| RoleBinding `cmapi-issuer` | `roleRef` ClusterRole `cmapi-issuer`, subject ServiceAccount `cmapi-system/cmapi-issuer`. It replaces the RoleBinding `cmapi-token-issuer`, which the next change of each folder removes (its `roleRef` cannot change in place) |

The deliverer's `bind` on ClusterRoles (`deploy/helm/cmapi/templates/rbac.yaml`, the CRC copy under
`deploy/manifests/environments/crc/deliverer/`) adds `cmapi-issuer`, and its ValidatingAdmissionPolicy admits that one
binding to that one subject beside the old one, which a request planned before the upgrade may still carry.

| Hub object | What it holds |
|---|---|
| Secret `cmapi-issuer-<clusterId lower-cased, _ as ->` in `cmapi-imports`, labelled `cmapi.net/secret-type: token-issuer` and `cmapi.net/cluster-id`, annotated `cmapi.net/managed-by: cluster-baseline` and `cmapi.net/token-expires-at` | One key, `token`: a bounded TokenRequest token for `cmapi-system/cmapi-issuer`. No connection fields: the API URL and the TLS trust come from the cluster's reader import, which the six checks verified, so a token is never issued on a cluster other than the one cmapi reads |

The registry's discovery lists only `cmapi.net/secret-type=cluster`, so an issuer import is never a cluster. The API reads
the issuer import when it issues, and keeps no copy. The worker's `token_renew` renews issuer imports as it renews reader
imports, with the same policy (`clusterTokens`, docs/18), checking that the new token's subject is
`system:serviceaccount:cmapi-system:cmapi-issuer`.

What this separation buys, and what it does not: the reader token is used for every read by the API and the worker, and a
leak of it no longer lets anyone mint a ServiceAccount token. The hub identities that can read `cmapi-imports` (the API and
the worker, `get, list, watch`) can read both imports, as before; separating them on the hub needs a second namespace and is
not built (see "Deferred").

### Audit and logs

| Where | What is recorded | What is never recorded |
|---|---|---|
| `audit_events` (`AuditRepo.record`), action `serviceaccount.token`, target `<clusterId>/<namespace>/<serviceAccount>` | The caller (`actor_sub`, `actor_username`, `actor_client`), and in `detail`: `requestedSeconds`, `expiresAt` (granted), `audiences`, and `credentialId`, the token's `jti` when the cluster sets one (the value the API server writes in its own audit log as `authentication.kubernetes.io/credential-id`, source 4) | The token. Nothing derived from it but the `jti`, which identifies and does not authenticate |
| The log line `sa_token_issued` | The same fields | The token |
| Errors (RFC 9457 problems) and the log lines of a refusal | Fixed texts that name the status of the cluster's answer, never a text of it | The issuer token, the issued token, and any body or header of the cluster's answer, since a proxy can echo either (as `request_reader_token` already treats the reader's) |

The audit row is written in the transaction that ends before the answer is sent. If it cannot be written, the answer is 500
and the token is not returned: no token leaves cmapi without its audit row. A token minted and not returned is held by no one
and expires.

The tests use a fake cluster whose TokenRequest answer holds a fixed placeholder that is not a JWT, so no test log, fixture,
recorded sample or report carries anything shaped like a token. A test asserts that the placeholder is in no audit row and no
log line, and that a cluster answer echoing the issuer's credential reaches no response or log.

## What the design defers (not built)

Each item below is deferred by docs/01 ("SA token guardrails: Deferred") and docs/02 ("lifetime caps, active-token limits,
issuance alerts"), or is a guardrail that the sources above name and the design does not have. None is built by this stream.

| Guardrail | Deferred because | What holds until it is built |
|---|---|---|
| **Lifetime caps** per environment, team or ServiceAccount | docs/02 names it as deferred | One fixed bound for every caller: 600 to 86400 seconds, 3600 by default, and whatever lower maximum the cluster's API server sets |
| **Active-token limits**: at most N live tokens per ServiceAccount or caller | docs/02 names it as deferred. It needs a record of live tokens; Kubernetes keeps none ("There is no central record of tokens issued", source 4) | The `write` rate-limit bucket of each caller (#689), and the audit rows, from which the live tokens of a ServiceAccount can be counted |
| **Issuance alerts**: an alert on a rate or a pattern of issuance | docs/02 names it as deferred | The log line `sa_token_issued` and the audit rows; no metric or PrometheusRule is added |
| **Revocation** of one token | Kubernetes has none for an unbound token (source 4). A token bound to a Secret can be revoked by deleting it (source 4), but that makes cmapi create and delete Secrets on clusters, a second direct write | Short lifetimes, and deleting the ServiceAccount through cmapi's normal request (Git), which invalidates every token of it (source 4) |
| **Approval** of an issuance | The design makes the call direct; approval rules decide change requests only | The permission, in the environment; the plugin override per environment (docs/02's example: off in prod) |
| **Per-ServiceAccount cluster grant**: `create serviceaccounts/token` limited by `resourceNames` to the ServiceAccounts cmapi manages (source 5) | Not in the design; it would render one Role per namespace with the managed names, and change it with every ServiceAccount request | The cmapi-side check that the ServiceAccount is in the folder's `serviceaccounts.yaml`; the cluster grant covers the namespace |
| **Audience allowlist** | Not in the design | Any audiences the caller names, 1 to 10; with none, the API server's |
| **A hub namespace of its own for issuer imports**, readable by the API only | Not in the design; the import contract has one namespace | The worker and the API can read both imports, as they read the reader's today |
| **Reading the audit**: a route that lists issuances | docs/16: "No route reads it yet" for every audit row; `audit:export` has no route | The `audit_events` table |
| **Baseline writers for the issuer import on CRC and kind** (`deploy/crc-reader-import.sh`, `deploy/kind-import/`) | Deployment scripts; no cluster access in this stream | The baseline manifest `examples/baseline/cmapi-issuer-rbac.yaml`, which `deploy/baseline-crc.sh` applies, and the contract above. Filed as #895 |

## Residual risks the reviewers should rule on

1. **The issuer can mint for every ServiceAccount of every namespace that holds the binding.** cmapi checks the
   ServiceAccount against Git first, but a stolen issuer token skips cmapi. The bound is the namespaces cmapi manages; the
   per-ServiceAccount grant above is the deferred fix.
2. **The issuer renews itself.** As with the reader (#398's review, "A stolen reader token can keep minting successors,
   bounded by the API server's maximum token lifetime"), a stolen issuer token can mint its own successors. Deleting
   `cmapi-system/cmapi-issuer` revokes them all.
3. **A token for many audiences.** The caller chooses them; source 1 warns that it "implies a high degree of trust between
   the target audiences". The allowlist is deferred.
4. **The response carries a credential.** It is never stored by cmapi, logged or kept for replay, and is sent with
   `no-store`; what the caller does with it is outside cmapi.
