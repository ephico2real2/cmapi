# #809: the local reference app's ledger and sign-in take the service's rules

Part of story #18. The implementer was Opus 5.5 at `high`, and wrote every commit of the pull request. This record holds what
was wrong, the decision and its sources, where the local app shares the service's code and where it cannot, and the proof.
docs/01 is not changed: it is the design, and this change makes the local reference app do what it says.

## What was wrong

Reviewer 2 (Fable) on PR #826 (`review-826/r2-report.md`, section 5, M1 and M2) raised #809 to Medium, security.

- **M1.** `examples/local/app.py` built each ledger as `ApprovalLedger(requirement, requester_sub=requester.sub)` (`submit`
  and `delete_namespace`). It never passed `operation_starter_sub` or the client owners, and its `requester_for` never
  resolved `identity.clientOwners`. So the submitter of an `onBehalfOf` request, and an owner of the service client that
  filed a request (#789), could approve or reject it.
- **M2.** The local `caller` verified the signature, `exp`, `iat`, `iss`, `aud` and `sub`, and nothing else. An ID token
  that carries the audience signed in.
- The issue's last point: the request view and the dry-run plan showed the requester record as stored, so a request filed with
  `onBehalfOf` showed `submittedBySub`. With M1 fixed the record also holds `clientOwners`.

Measured on main `1516cd01` with the new tests (`cmapi/tests/core/test_local_ledger_809.py`): 12 failed, 3 passed
(`build-809/runs/before-local-ledger-809.txt`). The submitter's and each owner's `:approve` and `:reject` answered 200, the
view held `submittedBySub`, and an ID token's `GET /api/v1/me` answered 200 as `amy`.

## The design, which is decided

| Source | What it says |
|---|---|
| docs/01, "Approval of record" (line 541) | cmapi checks "that the approver is not the requester, not the person who started the operation, and not an owner of the svc client that asked (self-approval only where the environment allows it)" |
| docs/14, step 1 | "The token is an access token: its JOSE header `typ` is `at+jwt` or `application/at+jwt` (RFC 9068, section 4), and its claim `typ` is `Bearer` or absent. With `auth.acceptLegacyTokenType: true` in `instance.yaml`, the header `JWT` with the claim `Bearer` passes also" |
| docs/15, "The type of an access token" | "For a Keycloak that cannot set it, `auth.acceptLegacyTokenType: true` in `instance.yaml` makes cmapi accept Keycloak's older form also: the header `JWT` together with the claim `typ: Bearer`. A token with no `typ` claim never passes that way." |

## Sources (fetched 2026-12-02)

| Source | What it says |
|---|---|
| RFC 9068, section 4, <https://www.rfc-editor.org/rfc/rfc9068.txt> | "The resource server MUST verify that the "typ" header value is "at+jwt" or "application/at+jwt" and reject tokens carrying any other value." |
| Keycloak 26.6.4, `DefaultTokenManager.type`, <https://raw.githubusercontent.com/keycloak/keycloak/26.6.4/services/src/main/java/org/keycloak/jose/jws/DefaultTokenManager.java> | For an access token: `return client != null && OIDCAdvancedConfigWrapper.fromClientModel(client).isUseRfc9068AccessTokenHeaderType() ? TokenUtil.TOKEN_TYPE_JWT_ACCESS_TOKEN : "JWT";`, and `default: return "JWT";` for the others but the logout token |
| Keycloak 26.6.4, `OIDCConfigAttributes`, <https://raw.githubusercontent.com/keycloak/keycloak/26.6.4/server-spi-private/src/main/java/org/keycloak/protocol/oidc/OIDCConfigAttributes.java> | `public static final String USE_RFC9068_ACCESS_TOKEN_HEADER_TYPE = "access.token.header.type.rfc9068";` |
| Keycloak 26.0.7, `DefaultTokenManager.type`, <https://raw.githubusercontent.com/keycloak/keycloak/26.0.7/services/src/main/java/org/keycloak/jose/jws/DefaultTokenManager.java> | `case LOGOUT: return TokenUtil.TOKEN_TYPE_JWT_LOGOUT_TOKEN; default: return "JWT";`: no access-token case. The same file of 26.0.7 and 26.1.0 has no `rfc9068` attribute, and 26.2.0's `OIDCConfigAttributes.java` is the first that names it (searched the tags 26.1.0 to 26.5.0) |
| Keycloak 26.6.4, `TokenManager.java`, <https://raw.githubusercontent.com/keycloak/keycloak/26.6.4/services/src/main/java/org/keycloak/protocol/oidc/TokenManager.java> | The ID token: `idToken.type(TokenUtil.TOKEN_TYPE_ID);`, and `TokenUtil.TOKEN_TYPE_ID = "ID"` (<https://raw.githubusercontent.com/keycloak/keycloak/26.6.4/core/src/main/java/org/keycloak/util/TokenUtil.java>). The access token's claim falls back to `TokenUtil.TOKEN_TYPE_BEARER`, `"Bearer"` |
| `examples/local/run.sh:23` | `KC_VER=26.0.7`: the local stack runs `quay.io/keycloak/keycloak:26.0.7` |

## Decision

1. **The local app runs the service's code, not a copy.** The rules now live once, in modules the local app can import:
   - `ApprovalLedger.for_request` (`core/approvals.py`) builds a request's ledger from its requirement, the requester's
     `sub` and its stored requester record: `submittedBySub` as the submitter, `clientOwners` and `starterClientOwners` as
     the owners, none of them under `selfApproval: true`. `RequestRepo.ledger` (`core/db/repo.py`) was this code; it now
     calls the function and adds the stored approvals. The local `submit` and `delete_namespace` call it with the record
     they store.
   - `add_client_owners` (`core/identity/checks.py`) adds the owners of the service client that sends a request
     (`ClientOwners.resolve`). `Pipeline.with_client_owners` calls it, and keeps its own log line for a client without an
     entry and its answers to a directory that is down (503 `idp-unavailable`) and an owner the directory does not know
     (500 `internal-error`, the cause in the log). The local `requester_for` calls it and answers the same two codes.
   - `is_access_token` (`core/identity/claims.py`) is the token-type rule of docs/14, step 1. `Authenticator.authenticate`
     (`core/auth.py`) calls it, as does the local `caller`, after the signature check, with 401 "Token is not an access
     token". `ACCESS_TOKEN_TYPES` moved with it.
   - The views use `public_record` (`core/identity/checks.py`), as the service's `request_view` does, so the record's
     `submittedBySub`, `clientOwners` and `starterClientOwners` stay out of the request view and the plan.
2. **Where the local app cannot share the code.** `RequestRepo` imports SQLAlchemy, and `core/auth.py` imports
   `prometheus_client` and `core/observability.py`, which imports structlog. None of the three is in
   `examples/local/requirements.txt`, and the local store is in memory. So the local app shares the pieces above, which
   need none of them, and keeps its own thin callers: the JWKS client of PyJWT, the in-memory `Req`, and the two problem
   answers of `requester_for`.
3. **The local token type.** `examples/local/config/instance.yaml` sets `auth.acceptLegacyTokenType: true`. The local stack's
   Keycloak 26.0.7 writes the header `JWT` on every token, and the client attribute that writes `at+jwt` arrived in 26.2.0;
   docs/15 names the setting for exactly such a Keycloak. An ID token is still refused: its claim `typ` is `ID`, and the
   legacy form needs the claim `Bearer`. The local app reads the setting as the service does (`core/context.py`), and
   without it takes only the RFC 9068 form.
4. **The submitter is reached by a decision.** Only an automation account or a service may send `onBehalfOf`, and since #811
   neither decides (403 `person-required`). The submitter check still decides when the same account no longer holds an
   automation role at decision time, as a role is taken away: `BOT_DECIDING` in the test. This is the case that the
   missing `operation_starter_sub` left open.
5. **A small alignment.** The local app now reads `requester.sub` for every request, as the service does when it stores
   `requester_sub` (`pipeline.py:923`); before, it read it only for a request that needs an approval. A requester without a
   `sub` is 422 `unknown-user` in both. Every local requester has one: a token's `sub` is required, and the local directory
   is Keycloak's admin API, whose users have IDs.

## Options not taken

| Option | Why not |
|---|---|
| Copy the service's ledger construction into the local app (reviewer 1's `approval_ledger` in `review-826/codex-fix.diff`) | Two copies of a rule of who may decide drift apart; the brief asks the local app to take the service's rules by reusing its code |
| Import `core/auth.py` in the local app | It needs `prometheus_client` and structlog, which the local stack and the reference-code tests do not install |
| Document the local app as not enforcing these checks (the issue's other option) | It is the reference app people try cmapi with; a rule it skips is a rule a reader believes cmapi skips |
| Bump the local Keycloak to 26.2.0 or later, and set `access.token.header.type.rfc9068` in `keycloak_setup.py` | It changes the local stack's image, which this change cannot run here (no local Keycloak was started). The legacy form already refuses ID and refresh tokens. Left as a suggestion for the coordinator |

## Proof

Each run: one file at a time, `vm.loadavg` under 16, on this Mac. No cluster and no Keycloak were used. Logs in
`workbench/cmapi/build-809/runs/`.

| Test | Before the fix (main `1516cd01` plus the test) | After |
|---|---|---|
| `cmapi/tests/core/test_local_ledger_809.py` | 12 failed, 3 passed: the submitter's `:approve` and `:reject` (2), each owner's, by username and by group (4), the view's `submittedBySub` (1), four tokens that are not access tokens signed in (4), and `LEGACY_TOKEN_TYPE` did not exist (1). The three access-token cases passed, as they should | 15 passed |

The other files that the change touches, after the fix, one at a time. Core (`venv-ref`): `test_local_person_decides_811.py`
4 passed, `test_local_dry_run_613.py` 16, `test_approvals.py` 45, `test_client_owners_789.py` 21, `test_identity_metadata.py`
21, `test_review_479_local_create.py` 1. Service (PostgreSQL 16 on `127.0.0.1:55432`, `cmapi_t264`): `test_auth.py` 22,
`test_review_r184_token_type.py` 29, `test_review_b_auth.py` 22, `test_client_owners_789.py` 18, `test_revert_initiator_807.py`
9, `test_person_decides_811.py` 6, `test_reject_decision_779_780.py` 8, `test_review_c_authz.py` 13,
`test_reconcile_rebuild_762.py` 24, `test_operations_review_774.py` 20, `test_flow.py` 20, `test_doc_citations.py` 12. No
failure. The full suite is CI's. `scripts/doc-citations.py --check`: 0 problems.

## Not tested

- On a running local stack (Keycloak 26.0.7, k3s or kind): not run. The tests replace the realm's signing key with a key of
  their own and sign the tokens with it, and replace Git and the cluster, as `test_local_dry_run_613.py` does.
- On CRC or on kind: not run; the service's code paths changed only by extraction, and the service suite's files that cover
  them were run.

## The coordinator's ruling (2026-12-02)

Reviewer 1: Codex, gpt-6.2-astra xhigh (no test run: its sandbox refused `sysctl`). Reviewer 2: Fable 5.2 (`r2-report.md`). The
coordinator read every production hunk of `final.diff` (`sends_as_client` in `core/identity/checks.py`, used by
`add_client_owners` and `Pipeline.with_client_owners`; `load_instance` takes `auth.acceptLegacyTokenType` as a YAML boolean only),
applied it with `patch -p1 -F0` and found the eight files byte-identical to reviewer 2's tree (`cmp`).

| Finding | Ruling |
|---|---|
| R1 High: a client's owners are lost when its token has no `preferred_username` | Accepted, narrowed to Medium, security. Measured on head: an owner's `:approve` and `:reject` of what such a client filed answered 200. It predates this PR in the service (the moved condition was `kind != "service"`); fixed here since the PR moves those lines. Needs a client without the `profile` scope, which docs/15 gives every cmapi client |
| R1 Medium: a quoted `"false"` turns the legacy token form on | Accepted: both readers take `bool()`. `load_instance` refuses anything but a YAML boolean; every shipped `instance.yaml` has `auth` as a mapping |
| R1: an explicit null `typ` claim passes | Rejected: the line is the same on main, RFC 9068 defines no payload `typ` claim; the docs wording is in #833 |
| R1 Low: local 503 has no `Retry-After` | Filed in #833 with four more Low items |

Reviewer 2's runs: service `test_review_832_unnamed_client.py` (new) head 5 failed, final 6 passed; core `test_local_ledger_809.py`
head 2 failed of 20, final 20 passed; `test_render_listquery_config.py` head 4 failed, final 36 passed; `test_auth.py` 22,
`test_review_r184_token_type.py` 29, `test_client_owners_789.py` 18 and core `test_approvals.py` 45 passed on head and final.
