# #24: ServiceAccount token issuance (sa-tokens): the decisions and their sources

Part of story #24. Built by Opus 5.5 (`high`), which wrote every commit of PR #890. `BOUNDARY.md` in this folder is the
boundary record of #24's third criterion, written and committed before the code: what issuance does and which guardrails the
design defers, with the primary sources quoted (the TokenRequest API at `release-1.31`, KEP-1205, the Kubernetes service
account and RBAC references, OWASP's logging and secrets cheat sheets, RFC 6749 section 5.1). This file records the choices
the design left open and why.

## What the design decided (built as written)

docs/01 and docs/02: issuance is direct (no change request, no Git), a TokenRequest with a bounded expiry, audited without the
token, and its answer is never kept in the idempotency cache. docs/02, after #398's review: the reader must not issue, "A
future sa-tokens implementation needs a separate issuer identity". docs/02 defers the guardrails by name: "lifetime caps,
active-token limits, issuance alerts".

## The choices left open

| # | Choice | Decision | Why, with its source |
|---|---|---|---|
| D1 | The issuer identity | A ServiceAccount of its own, `cmapi-system/cmapi-issuer`, with a ClusterRole `cmapi-issuer` that holds `create` on `serviceaccounts/token` only, bound only by the rendered RoleBinding `cmapi-issuer` of each managed namespace | The reserved `cmapi-token-issuer` ClusterRole must stay empty for good: the RoleBindings already in Git bind it to the reader (docs/02, #398's F2). A new name is the only way to grant the issuer without granting the reader. A RoleBinding's `roleRef` cannot change in place, so the folder's next change removes the old binding and adds the new one (`TOKEN_ISSUER`, `core/render/manifests.py`; the prune of #754) |
| D2 | How the issuer's credential reaches the hub | A second Secret per cluster in `cmapi-imports`, labelled `cmapi.net/secret-type: token-issuer`, with one key, `token`; the connection comes from the reader's import as the last check connected with it (`ClusterRegistry.connection`) | One connection per cluster: a separate `apiUrl` in the issuer's import could send a token request to another cluster than the one cmapi reads. Discovery already selects `cmapi.net/secret-type=cluster`, so the new Secret type is never a cluster. The token's subject is checked before it is sent (`ReaderGrant.parse(token, ISSUER_IDENTITY)`), so a reader's or a person's token put there by mistake is never used |
| D3 | Renewal of the issuer's import | The worker's `token_renew` renews it with the same policy as the reader's, over the cluster's one reader import; the issuer renews itself through `cmapi-issuer-renew` (`resourceNames: [cmapi-issuer]`) | The same rule as the reader's (docs/20); a bounded issuer token that nothing renews would stop issuance within seven days |
| D4 | Which ServiceAccounts get tokens | Only one that the folder's `serviceaccounts.yaml` in Git declares (review M3: the file the renderer reads); else 422 `serviceaccount-not-managed`, before the issuer is asked. The cluster enforces the same names through the admission policy of D13 | The cluster's grant covers every ServiceAccount of the namespace (`default`, `builder`, `deployer`, those of operators), and docs/01 says the only access cmapi grants is to its own ServiceAccounts. The per-ServiceAccount cluster grant (RBAC `resourceNames` on the `serviceaccounts/token` subresource, which the RBAC reference allows) is deferred (BOUNDARY.md) |
| D5 | The permission | `serviceaccounts:token`, new, granted by `cmapi-requester` (so `cmapi-operator` and `cmapi-admin`) | A permission of its own lets an instance give or take token issuance apart from requesting ServiceAccounts in `authz-roles.yaml` (docs/14). The bot role does not hold it by default, as it holds no `serviceaccounts:write` |
| D6 | The lifetime | 600 to 86400 seconds, 3600 by default; the granted `expirationTimestamp` is what is returned and audited | 600: the API server's floor; 3600: its default (`release-1.31` validation and defaults). 86400 is the one fixed bound; a policy per environment is the deferred lifetime cap. "The token issuer may return a token with a different validity duration so a client needs to check the 'expiration' field" (TokenRequestSpec) |
| D7 | Audiences | 1 to 10 distinct identifiers of up to 253 visible ASCII characters, or none (the field is left out, so the API server issues for its own audiences) | TokenRequestSpec's `audiences`; the API server's `Create` defaults an empty list to its own audiences. The answer returns `spec.audiences` as issued |
| D8 | Status and caching | 200, `Cache-Control: no-store`; no Idempotency-Key read; `?dryRun` refused (400 `dry-run-not-supported`, as every write without a dry run, #606) | RFC 6749 section 5.1's rule for any answer that holds a token; docs/01 keeps sa-tokens answers out of the idempotency cache, so a retry is a new token. A token is no addressable resource, so 201 with a `Location` would name nothing |
| D9 | The order of audit and answer | The audit row is committed before the answer; a failed commit is 500 without the token | OWASP Secrets Management, "Auditing": "Audit logs must capture ... Secret access requests". No token leaves cmapi unaudited; a token minted and not returned is held by no one and expires |
| D10 | What the cluster's refusals become | 403: 422 `token-issuer-not-bound` (the namespace has no issuer RoleBinding yet); the API server's NotFound of the ServiceAccount: 404 `object-not-found`; 401, any other status, or an answer without a token and expiry: 503 `token-issuer-unavailable`; no answer: 503 `cluster-unreachable`. Each names the status only | The request and the answer both carry a credential, and a proxy can echo either: the client's sensitive path names no text of the server's, as the reader's renewal already did. OWASP Logging, "Data to exclude": "Access tokens" |
| D11 | A plugin name with "-" | `sa-tokens` as docs/02 names it; its operationId is `sa_tokens_issue_token` (`core/docs.py` maps "-" to "_", and the Spectral rule compares the same way) | docs/01: operationIds are lower case with underscores, the form a generated client's functions take; docs/02's plugins.yaml names the plugin `sa-tokens` |
| D12 | The audit's reference to a token | The token's `jti`, as `credentialId`, when the cluster sets one | The API server writes the same value in its own audit log as `authentication.kubernetes.io/credential-id` ("Managing Service Accounts"): it names the token without being it |

## The review's rulings (2026-12-02), applied in this PR

Reviewer 1 (Codex, `review/codex-report.md`) and reviewer 2 (Fable, `review/r2-report.md`) reviewed BOUNDARY.md and the head
`0974e60d`. The coordinator accepted reviewer 2's rulings and its patch, which this PR applies with the follow-on work:

| # | Finding | What changed |
|---|---|---|
| D13 (A) | The issuer can mint for any ServiceAccount of a bound namespace | The baseline's ValidatingAdmissionPolicy `cmapi-issuer-declared-only` (before the grant in `examples/baseline/cmapi-issuer-rbac.yaml`) matches the issuer's username alone and refuses, 403, a name the Namespace's annotation `cmapi.net/token-serviceaccounts` does not list and a workload token over 86400 s; the renderer writes that annotation from `serviceaccounts.yaml` on every namespace; the route refuses an unlisted name from the live Namespace before reading the issuer (422 `token-issuer-not-bound`). Not a rendered Role with `resourceNames`: the deliverer would need every permission of it or `escalate` (Kubernetes RBAC, "Restrictions on role creation or update"). The key joins each `metadata-keys*.yaml` `system:` list; the example bundle and the CRC pin are re-rendered (`cmapi-tools policies render`) |
| A (self-renewal) | The issuer renews itself | Accepted as #398 accepted it for the reader (BOUNDARY.md, residual risk 2) |
| B | Prod not refused by default | `examples/instances/prod/plugins.yaml` ships `overrides: prod: prod: disabled: [sa-tokens]`; the switch keeps no rule of its own |
| C | The granted expiry is not bounded | A grant not after now, or past the seconds asked for plus `CLOCK_SKEW` (60 s), or with no audience, is withheld as 503 |
| D | Any audience | Deferred: the allowlist stays deferred (a named integration such as Vault needs one) |
| E | Insecure TLS | The route and the worker's renewal of the issuer import refuse a cluster read with `insecure: "true"` |
| Low | The 403 wording | The cluster's 403 names what to check (the RoleBinding and the baseline policy) and guesses no cause |
| M1 | Any requester issues directly | The owner's decision, 2026-12-02 (#24, comment 7353314569): `serviceaccounts:token` stays in the requester default; recorded in BOUNDARY.md |
| M3 | The Git lookup read any file | `serviceaccounts.yaml` only |
| M4 | The deliverer policy's old clause lacked `roleRef.kind` | Both clauses check `roleRef.kind: ClusterRole`, in the chart and the CRC copy |

The kind proof of the policy is in `deploy/kind-test.sh` ("the token issuer's policy") and its stubbed cases in
`deploy/tests/kind-test-stubbed.sh`; see the PR for whether it ran.

## Retracted while writing

- In the first draft of BOUNDARY.md: that docs/05 lists `oc create token --duration=87600h` among the patterns it replaces.
  docs/05's table lists it as a bug of its own credential ("Bound tokens may be capped by the API server and expire early").
  The bound rests instead on docs/05's "Superseded designs to drop": "Long-lived cluster-admin SA tokens (2 to 10 years)".
  Corrected before the first commit.

## Tests

See the PR for the before and after runs. The new file is `cmapi/tests/service/test_sa_tokens_24.py`; the changed files are
listed in the PR.
