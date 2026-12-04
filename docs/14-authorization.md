# Authorization: the contract between cmapi and Keycloak

This document says how cmapi decides who can call what. It says only what the code does. Each statement has its source as `file:line`. A check holds each citation of this document, of `docs/15` and of `docs/16` to the code that it names: see "The citations" at the end. A part that is designed and not built has the word "not built".

The owner's rule, 2026-11-13: "cmapi must define the groups contract but keycloak has the user and group role that is mapped to cmapi roles". So the work has two owners:

| Owner | Owns |
|---|---|
| cmapi | The group names, the role names, the permissions of each role, and the decision for each request |
| Keycloak | The users, the membership of each group, and the mapping from a group to a role. LDAP gives the users and the groups to Keycloak |

[`docs/15-keycloak-integration.md`](15-keycloak-integration.md) describes the Keycloak side. [`docs/11`](11-existing-identity-services.md) describes what cmapi adds to the existing LDAP server.

## The contract in one table

One LDAP group exists for each role. Its name is `app-cmapi-rbac-<role>`. Keycloak puts each group under `/cmapi` and gives its members the client roles in the third column. cmapi reads only the roles and the group paths from the token.

| LDAP group | Group path in the token | Client roles on `cmapi-nonprod` | Name in approval rules |
|---|---|---|---|
| `app-cmapi-rbac-viewer` | `/cmapi/app-cmapi-rbac-viewer` | `cmapi-viewer` | |
| `app-cmapi-rbac-onboarding` | `/cmapi/app-cmapi-rbac-onboarding` | `cmapi-onboarding` | |
| `app-cmapi-rbac-requester` | `/cmapi/app-cmapi-rbac-requester` | `cmapi-requester` | |
| `app-cmapi-rbac-approver-platform` | `/cmapi/app-cmapi-rbac-approver-platform` | `cmapi-approver` | `approver-platform` |
| `app-cmapi-rbac-approver-prod` | `/cmapi/app-cmapi-rbac-approver-prod` | `cmapi-approver` | `approver-prod` |
| `app-cmapi-rbac-approver-qa` | `/cmapi/app-cmapi-rbac-approver-qa` | `cmapi-approver` | `approver-qa` |
| `app-cmapi-rbac-approver-uat` | `/cmapi/app-cmapi-rbac-approver-uat` | `cmapi-approver` | `approver-uat` |
| `app-cmapi-rbac-operator` | `/cmapi/app-cmapi-rbac-operator` | `cmapi-operator`, `cmapi-approver` | |
| `app-cmapi-rbac-admin` | `/cmapi/app-cmapi-rbac-admin` | `cmapi-admin` | |
| `app-cmapi-rbac-auditor` | `/cmapi/app-cmapi-rbac-auditor` | `cmapi-auditor` | |

Sources: the groups and their client roles are in `deploy/manifests/environments/crc/realm/10-realm-import.yaml:399-453`. The LDAP entries are in `examples/cmapi-sso/ldap/cmapi-groups.ldif`. The role `cmapi-approval-relay` has no group, because it goes on a client and not on a person (`docs/11`, "The groups"). Nor has the bot role `cmapi-automation`: only the service accounts of automation clients hold it, never a person (#841).

The path template is `identity.groupPath` in `instance.yaml`. Its default is `/cmapi/app-cmapi-rbac-{name}` (`cmapi/src/cmapi/core/authz.py:58`). The service stops at startup if the template cannot name a group (`authz.py:64-70`).

## The roles and their permissions

A role is a client role on the client of the instance: `cmapi-nonprod`, `cmapi-staging` or `cmapi-prod`. The built-in roles and their permissions are in `cmapi/src/cmapi/core/authz.py:21-52`. The table below comes from that code and from `cmapi/contract/openapi.json`. The last column counts the routes that need the permission today. A count of 0 means that the permission is defined and no built route uses it yet.

| Permission | viewer | onboarding | automation | requester | approver | operator | admin | auditor | approval-relay | Routes today |
|---|---|---|---|---|---|---|---|---|---|---|
| `clusters:read` | yes | yes | yes | yes | yes | yes | yes | yes | | 5 |
| `objects:read` | yes | yes | yes | yes | yes | yes | yes | yes | | 36 |
| `capacity:read` | yes | yes | yes | yes | yes | yes | yes | yes | | 11 |
| `requests:read` | yes | yes | yes | yes | yes | yes | yes | yes | yes | 6 |
| `namespaces:create` | | yes | yes | yes | | yes | yes | | | 1 |
| `requests:cancel` | | yes | yes | yes | | yes | yes | | | 1 |
| `namespaces:write` | | | | yes | | yes | yes | | | 10 |
| `quotas:write` | | | | yes | | yes | yes | | | 6 |
| `serviceaccounts:write` | | | | yes | | yes | yes | | | 4 |
| `serviceaccounts:token` | | | | yes | | yes | yes | | | 1 |
| `grants:write` | | | | yes | | yes | yes | | | 4 |
| `requests:approve` | | | | | yes | | | | | 1 |
| `requests:reject` | | | | | yes | | | | | 1 |
| `requests:retry` | | | | | | yes | yes | | | 2 |
| `adoption:write` | | | | | | yes | yes | | | 1 |
| `reports:read` | | | | | | yes | yes | | | 7 |
| `operations:run` | | | | | | yes | yes | | | 8 |
| `namespaces:protect` | | | | | | yes | yes | | | 0 |
| `config:write` | | | | | | | yes | | | 0 |
| `clusters:onboard` | | | | | | | yes | | | 0 |
| `admin:reload` | | | | | | | yes | | | 1 |
| `approvals:pause` | | | | | | | yes | | | 2 |
| `events:read` | | | | | | | | yes | | 0 |
| `audit:export` | | | | | | | | yes | | 0 |
| `approvals:relay` | | | | | | | | | yes | 0 |

`namespaces:protect` is what makes an operator (#366). No route declares it: the routes check it inside, in the environment of the object. It lets a caller set and remove the operator-only labels and annotations of `metadata-keys.yaml` (`cmapi.net/protected` and `do-not-delete`; a requester gets 403), cancel another person's request, and read employee IDs in the directory (`cmapi/src/cmapi/core/authz.py:168-174`, `cmapi/src/cmapi/core/pipeline.py:395`, `cmapi/src/cmapi/core/pipeline.py:409`). It is a permission, not a role name: a role of `authz-roles.yaml` that inherits `cmapi-operator` is an operator, and a role that grants it in some environments makes an operator there only. A file that lists `permissions:` for `cmapi-operator` itself must name `namespaces:protect`, or that role is no longer an operator.

Each column name has the prefix `cmapi-` in Keycloak. An operator or an admin cannot approve with those roles alone: `requests:approve` is only in `cmapi-approver`. On CRC the group `app-cmapi-rbac-operator` also gives `cmapi-approver`.

`cmapi-automation` is the bot role (#841). It grants what `cmapi-onboarding` grants, and it goes only on the service account of an automation client, never on a person. It is the default `identity.automationRoles`, so its holder is an automation account: it needs no employee ID, may send `onBehalfOf`, and decides no request (step 5). `cmapi-onboarding` is a person's role, given directly or through `/cmapi/app-cmapi-rbac-onboarding`, and makes no one an automation account. The role lists the permissions rather than inheriting `cmapi-onboarding`, so an entry for `cmapi-onboarding` in `authz-roles.yaml` does not reach the bots. A site that narrows its bots gives `cmapi-automation` its own entry: `inherits: [cmapi-onboarding]` copies that role's permissions and never its `environments`, which the entry repeats. A site that narrowed `cmapi-onboarding` before #841, when that entry was also its bots', gives `cmapi-automation` the same entry before the upgrade (docs/18, "Upgrading to the bot role"). In Keycloak it is not a composite of `cmapi-onboarding` either: a composite would put `cmapi-onboarding` in every bot token too. The client role and the client `cmapi-automation` share a name and do not clash: Keycloak gives each client its own namespace of roles. The decision and its sources are in `docs/reviews/2026-12-02-issue-841/README.md`.

**Roles only add up.** The owner's rule, 2026-12-02: "The greater permission should supersede." What a caller may do is the union of the permissions of every role it holds (`RolePolicy.permissions`). Holding a lesser role beside a greater one, such as `cmapi-onboarding` or `cmapi-viewer` beside `cmapi-approver`, `cmapi-requester` or `cmapi-operator`, never takes a permission away. Before #841 it could: `cmapi-onboarding` was the default automation role, so a person with onboarding and an approving group got 403 `person-required`. Being an automation account now comes only from the bot role, which only bots hold. One thing stays as #811 decided: a bot decides no request, whatever roles it holds, because docs/01 has a decision take the approver's own token. The tests are `test_the_greater_permission_supersedes` in `test_bot_role_841.py` and `tests/core/test_identity_metadata.py`.

### Change the roles for one instance

`authz-roles.yaml` in the configuration of the instance can change a role (`authz.py:87-146`):

| Key | Effect |
|---|---|
| `permissions` | Replaces the permissions of the role |
| `inherits` | Adds the permissions of another role |
| `environments` | Limits the role to some environments that the instance serves |

[`docs/18-configuration.md`](18-configuration.md) lists each key of the file with its default. A permission that is not in the table above stops startup (`authz.py:126-128`). An environment that the instance does not serve also stops startup (`authz.py:132-134`). A built-in role that the file does not name keeps its permissions in each environment (`authz.py:114-119`).

### Which route needs which permission

Each route declares one permission. The OpenAPI document shows it as `x-cmapi-permission`, and the description of the route ends with a "Requires" line (`cmapi/src/cmapi/core/docs.py:385-390`, `cmapi/src/cmapi/core/docs.py:388-393`, `cmapi/src/cmapi/core/docs.py:387-394`). A `HEAD` is answered by the route of its `GET`, so it needs the same permission and gets the same 401 or 403 (#605, `cmapi/src/cmapi/core/docs.py:391-396`, `cmapi/src/cmapi/core/docs.py:397-402`, `cmapi/src/cmapi/core/docs.py:396-403`).

| Permission | Routes |
|---|---|
| None, and no token | `GET /api/v1/version` |
| None, no token: the HMAC signature of the Git host | `POST /api/v1/webhooks/git` (#783). No person calls it. The delivery's `X-Hub-Signature-256` must be the HMAC-SHA256 of its body with the secret that the host and the instance share, or the answer is 403 `webhook-signature-invalid`; with no secret configured the receiver is off, 404 `webhook-not-configured`. A bearer token is not read. It takes no rate-limit bucket: it has no caller. A delivery never changes a request; it moves the request's waiting PR check or merge recheck to now (`routers/webhooks.py`, `core/webhooks.py`) |
| None, no token: the per-cluster bearer token of Argo CD Notifications | `POST /api/v1/webhooks/argocd` (#26). No person calls it. Each cluster's Argo CD sends `Authorization: Bearer` with its own token, a key of Secret `cmapi-argocd-webhook` named by the cluster ID; the token is checked before the body is read, and a body that names another cluster is refused. A missing or unknown token is 401 `webhook-token-invalid` with `WWW-Authenticate: Bearer error="invalid_token"` (RFC 6750, section 3.1); with no token mounted the receiver is off, 404 `webhook-not-configured`. A notification never changes a request; it moves the waiting read of each merged request that the Application delivers to now (`routers/webhooks.py`, `core/argocd_webhook.py`) |
| None, with a valid token | `GET /api/v1/me` |
| `clusters:read` | `GET /api/v1/clusters`<br>`GET /api/v1/admin/integrations`<br>`GET /api/v1/admin/plugins`<br>`GET /api/v1/clusters/{cluster_id}`<br>`GET /api/v1/clusters/{cluster_id}/health` |
| `objects:read` | `GET /api/v1/clusters/{cluster_id}/namespaces`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/quota`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/limitrange`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/metadata`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration`<br>`GET /api/v1/directory/users`<br>`GET /api/v1/directory/users/{username}`<br>`GET /api/v1/expirations`<br>`GET /api/v1/metadata-keys`<br>`GET /api/v1/policies/results`<br>`GET /api/v1/quotas`<br>`GET /api/v1/quotas:export`<br>`GET /api/v1/quotas:suggest`<br>`GET /api/v1/tiers`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/grants`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/scc`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/metadata`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/drift`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/roles`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/rolebindings`<br>`GET /api/v1/clusters/{cluster_id}/clusterroles`<br>`GET /api/v1/clusters/{cluster_id}/clusterrolebindings`<br>`GET /api/v1/clusters/{cluster_id}/sccs`<br>`GET /api/v1/clusters/{cluster_id}/users`<br>`GET /api/v1/clusters/{cluster_id}/users/{name}`<br>`GET /api/v1/clusters/{cluster_id}/users/{name}/bindings`<br>`GET /api/v1/clusters/{cluster_id}/groups`<br>`GET /api/v1/clusters/{cluster_id}/groups/{name}`<br>`GET /api/v1/clusters/{cluster_id}/groups/{name}/bindings`<br>`GET /api/v1/clusters/{cluster_id}/sync`<br>`GET /api/v1/policies`<br>`GET /api/v1/tiers/{tier}`<br>`GET /api/v1/tiers/{tier}/namespaces` |
| `capacity:read` | `GET /api/v1/capacity`<br>`GET /api/v1/clusters/{cluster_id}/capacity`<br>`POST /api/v1/capacity:place` (its hold also needs `namespaces:create` in the environment, #21)<br>`GET /api/v1/capacity/history`<br>`GET /api/v1/capacity/forecast`<br>`POST /api/v1/capacity:check`<br>`GET /api/v1/clusters/{cluster_id}/capacity/history`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/usage`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/analysis`<br>`GET /api/v1/clusters/{cluster_id}/analysis/namespaces`<br>`GET /api/v1/clusters/{cluster_id}/analysis/recommendations` (its hold also needs `namespaces:create` in the environment, #21) |
| `requests:read` | `GET /api/v1/policies/rejections`<br>`GET /api/v1/requests`<br>`GET /api/v1/requests/{request_id}`<br>`GET /api/v1/requests/{request_id}/events`<br>`GET /api/v1/requests/{request_id}/approval-status`<br>`GET /api/v1/admin/auto-approval` |
| `namespaces:create` | `POST /api/v1/clusters/{cluster_id}/namespaces` |
| `serviceaccounts:token` | `POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/tokens` (#24): the one direct write. A permission of its own, so `authz-roles.yaml` can give or take it apart from `serviceaccounts:write`; the bot role `cmapi-automation` does not hold it unless a site gives it |
| `namespaces:write` | `GET /api/v1/clusters/{cluster_id}/adoption/candidates`<br>`GET /api/v1/clusters/{cluster_id}/adoption/skipped`<br>`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}:adopt`<br>`PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}`<br>`DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}`<br>`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration:extend`<br>`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration:set`<br>`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration:makePermanent`<br>`PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}/metadata`<br>`PUT /api/v1/clusters/{cluster_id}/namespaces/{ns}/metadata` |
| `serviceaccounts:write` | `POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts`<br>`DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}`<br>`PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/metadata`<br>`PUT /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/metadata` (story #23; checked again in the cluster's environment by the plan, `core/access_plan.py`) |
| `grants:write` | `POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/grants`<br>`DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/grants/{grant}`<br>`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/scc`<br>`DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/scc/{scc}` (story #23; a grant's subject is always the ServiceAccount of the path, and no route writes a user or a group. The grant is a RoleBinding in that ServiceAccount's namespace, never cluster-wide, to a Role of it or an allowlisted ClusterRole: `view`, `edit`, `admin` by default, `cluster-admin` never; an `admin` grant and an `anyuid` SCC grant need one more approval, docs/16 "ServiceAccounts and their grants") |
| `quotas:write` | `PUT /api/v1/clusters/{cluster_id}/namespaces/{ns}/quota`<br>`PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}/quota`<br>`PUT /api/v1/clusters/{cluster_id}/namespaces/{ns}/limitrange`<br>`PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}/limitrange` (stories #22, #25: the limits are a part of the namespace's size, as its quota is, and both are the quotas plugin's)<br>`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/recommendations/{rid}:apply` (the change it opens also needs `namespaces:write`, as a PATCH does)<br>`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/recommendations/{rid}:dismiss` (#29) |
| `requests:approve` | `POST /api/v1/requests/{request_id}:approve` |
| `requests:reject` | `POST /api/v1/requests/{request_id}:reject` |
| `requests:cancel` | `POST /api/v1/requests/{request_id}:cancel` |
| `requests:retry` | `POST /api/v1/requests/{request_id}:retry`<br>`POST /api/v1/requests/{request_id}:revert` |
| `operations:run` | `POST /api/v1/admin/prune:confirm`<br>`POST /api/v1/clusters/{id}:probe`<br>`POST /api/v1/clusters/{cluster_id}/analysis/sweeps:run`<br>`POST /api/v1/clusters/{cluster_id}/capacity/snapshots:run`<br>`POST /api/v1/operations`<br>`GET /api/v1/operations`<br>`GET /api/v1/operations/{operation_id}`<br>`POST /api/v1/operations/{operation_id}:cancel` (each where the run acts; `reconcile` also needs `approvals:pause`, #26) |
| `reports:read` | `GET /api/v1/admin/git-log`<br>`GET /api/v1/admin/kpi`<br>`GET /api/v1/capacity/reports` (#29)<br>`GET /api/v1/reports/namespaces`<br>`GET /api/v1/reports/quota-efficiency`<br>`GET /api/v1/reports/unmanaged-namespaces`<br>`GET /api/v1/reports/kpis` (story #27: the first three reports list the rows of the environments where the caller holds `reports:read`; the KPI export, like `admin/kpi`, is the instance's) |
| `adoption:write` | `POST /api/v1/clusters/{cluster_id}/adoption:scan`, in the cluster's environment: the scan of a whole cluster, #252's admin operation (#26). One adoption stays self-service under `namespaces:write` |
| `admin:reload` | `POST /api/v1/admin/reload` (#26): the rules files reload in the process that answers, and the watch of each other process follows (`core/reload.py`) |
| `approvals:pause` | `POST /api/v1/admin/auto-approval:pause`<br>`POST /api/v1/admin/auto-approval:resume` |

The test `test_declared_permission_is_the_enforced_one_and_every_route_answers` compares the declared permission of each route with the permission that the route enforces (`cmapi/tests/service/test_review_c_authz.py:48`).

## How cmapi decides a request

The steps below are in the order of the code. The first step that refuses ends the request.

<!-- markdownlint-disable MD033 -->
<img src="diagrams/authorization-decision/authorization-decision.light.png" alt="cmapi decides a request in five ordered steps: the token, the claims, the permission (the union of every role the caller holds, so the greater permission supersedes), the environment limit and, for an approval or a rejection only, who can decide: a person with their own token, never a service, a holder of the bot role cmapi-automation, a token that names no person, the submitter, a client owner or the requester. Each step that refuses ends the request with one problem code.">
<!-- markdownlint-enable MD033 -->

*The order is the order of the code. Steps 1 to 4 run for each route that needs a permission. Step 5 runs for an approval or a rejection only. Highlighted in the figure: what was built on 2026-12-01 and 12-02 (#811, #841, #789, #807, #840).*

```text
request with a bearer token
  1 the token        -> no: 401 unauthenticated      (keys unreachable and key not cached: 503 idp-unavailable)
  2 the claims          roles of this client, groups, sub, employee_id
  3 the permission   -> no: 403 forbidden
  4 the environment  -> no: 403 environment-forbidden
  5 decisions only   -> no: 403 person-required, 409 self-approval, 409 already-approved, 403 not-eligible   (:approve and :reject)
  the route runs
```

### Step 1: the token

The core routers and the plugin routers have the token check as a dependency, and the rate limit after it (#689) (`cmapi/src/cmapi/main.py:232-236`). These routes answer without a token. `/healthz`, `/readyz` and `/api/v1/version` come from the health routers, which have no such dependency (`cmapi/src/cmapi/main.py:227-228`). `/problems` and `/problems/{code}` are always public (`cmapi/src/cmapi/main.py:454-468`). `POST /api/v1/webhooks/git` (#783) is mounted beside the version, outside the token check: the Git host has no token, and the delivery's HMAC signature is checked by the route instead (see the table above). `/docs/oauth2-redirect` has no guard, and exists unless `docs.enabled` is `false` (`cmapi/src/cmapi/main.py:531-533`). The seven other docs paths are public unless `docs.public` is `false`; then they need a token and take one from the caller's read bucket, as the API routes do (`cmapi/src/cmapi/main.py:480`). They are `/docs`, `/redoc`, `/openapi.json`, `/openapi.yaml`, `/docs/changelog`, `/docs/redoc-start.js` and `/docs/swagger.css`. They exist unless `docs.enabled` is `false` (`cmapi/src/cmapi/main.py:427-428`). `cmapi/tests/service/test_review_c_authz.py:15-26` lists these routes and the two webhooks as `PUBLIC`, with the `HEAD` of each GET (#605), and every other route must answer 401 with no token. `/metrics` is not an API route: it is served on its own port (`cmapi/src/cmapi/main.py:269-270`). The check is `Authenticator.authenticate` (`cmapi/src/cmapi/core/auth.py:175-208`). It verifies the token offline against the signing keys of the realm. Additional source citations: `cmapi/src/cmapi/main.py:230-234`, `cmapi/src/cmapi/main.py:225-226`, `cmapi/tests/service/test_review_c_authz.py:15-24`, `cmapi/src/cmapi/main.py:267-268`.

| Check | Source | Refusal |
|---|---|---|
| The `Authorization: Bearer` header is present | `auth.py:223-225` | 401 `unauthenticated`, "Bearer token required" |
| The token is a JWT, and its header parses. A header nested too deep to parse is refused too, never HTTP 500 (#655) | `auth.py:176-180` | 401 `unauthenticated`, "Invalid token" |
| The algorithm is RS256 and the header has a `kid` | `auth.py:181-183` | 401 `unauthenticated`, "Invalid token: unsupported algorithm" |
| The `kid` is a signing key of the realm | `auth.py:184-188` | 401 `unauthenticated`, "Invalid token: unknown signing key" |
| The signing keys cannot be read and this key is not cached | `auth.py:156-158` | 503 `idp-unavailable`, with `retryAfter` 30. Never 401 |
| The signature is valid, and `exp`, `iat`, `iss`, `aud` and `sub` are present | `auth.py:190-191`, `:201-203` | 401 `unauthenticated`, "Invalid token" |
| The header lists no critical extension (`crit`) that cmapi does not understand: RFC 7515, section 4.1.11, "If any of the listed extension Header Parameters are not understood and supported by the recipient, then the JWS is invalid". PyJWT checks it from 2.12.0 (#655) | `auth.py:190-191`, `:201-203` | 401 `unauthenticated`, "Invalid token" |
| The token is not expired, with a leeway of 30 seconds | `auth.py:192-194` | 401 `unauthenticated`, "Token expired" |
| `aud` contains the audience of the instance | `auth.py:195-197` | 401 `unauthenticated`, "Token is not for audience cmapi-nonprod" |
| `iss` is the issuer of the instance | `auth.py:198-200` | 401 `unauthenticated`, "Token issuer is not trusted" |
| The token is an access token: its JOSE header `typ` is `at+jwt` or `application/at+jwt` (RFC 9068, section 4), and its claim `typ` is `Bearer` or absent. With `auth.acceptLegacyTokenType: true` in `instance.yaml`, the header `JWT` with the claim `Bearer` passes also. The rule is `is_access_token` (`cmapi/src/cmapi/core/identity/claims.py:114-123`), which the local reference app takes too (#809) | `cmapi/src/cmapi/core/auth.py:201-203` | 401 `unauthenticated`, "Token is not an access token" |

Each 401 has the header `WWW-Authenticate: Bearer error="invalid_token"` (`auth.py:233-234`, `main.py:325-327`). The tests are in `cmapi/tests/service/test_auth.py`.

### Step 2: the claims

`Identity.from_claims` reads the verified token (`cmapi/src/cmapi/core/identity/claims.py:84-107`).

| Claim | Becomes | Note |
|---|---|---|
| `resource_access.<audience>.roles` | The roles of the caller | Only the client roles of this instance. A realm role is not read |
| `groups` | The groups of the caller | Full paths, for example `/cmapi/app-cmapi-rbac-approver-platform`. Only approvals use them |
| `preferred_username` | The username | A name that starts with `service-account-` makes the caller a service, and the prefix is removed |
| `sub` | The stable ID of the caller | Self-approval compares this value |
| `azp` | The client that got the token | |
| `employee_id`, `email`, `given_name`, `middle_name`, `family_name` | The record of the requester | Kept in the database with the request, and never written to Git |

### Step 3: the permission

Each route calls `require("<permission>")` (`cmapi/src/cmapi/routers/__init__.py:59-71`, where `dep` is the check). It asks the role policy of the instance (`authz.py:186-194`).

1. The policy collects the roles of the caller that it knows (`authz.py:149-150`). It ignores an unknown role.
2. If one of them has the permission, the request continues.
3. If none has it, the answer is 403 `forbidden`: "Missing permission namespaces:create: no role in your token grants it (roles: [...])".

Each refusal adds 1 to the metric `cmapi_authz_denied_total` for that permission (`routers/__init__.py:54-58`, `routers/__init__.py:65-69`).

### Step 4: the environment limit

A role can have a list of environments. The route checks the permission again when it knows the environment of the object: the environment of the cluster, or of the stored request.

| Route group | Where the environment comes from | Source |
|---|---|---|
| Create, change, delete or extend a namespace, or set or remove its expiry | The cluster's environment | `cmapi/src/cmapi/core/pipeline.py:359`, `:677`, `cmapi/src/cmapi/core/pipeline.py:1108`, `:702`, `cmapi/src/cmapi/core/pipeline.py:1155`, `:749`; a request that the reconcile operation rebuilds after a restore checks the person who started the run in the same way (`:1083`, `:1108`, `:1155`, `cmapi/src/cmapi/core/pipeline.py:1180`, `:774`, `:1180`, #762), `cmapi/src/cmapi/core/pipeline.py:1110`, `:703`, `:1110`, `cmapi/src/cmapi/core/pipeline.py:1156`, `:749`, `:1156`, `cmapi/src/cmapi/core/pipeline.py:1181`, `:774`, `:1181`; `cmapi/src/cmapi/core/pipeline.py:359`, `:677`; a request that the reconcile operation rebuilds after a restore checks the person who started the run in the same way (`:1085`, #762); `cmapi/src/cmapi/core/pipeline.py:1110`, `cmapi/src/cmapi/core/pipeline.py:1110`, `:703`, `:703`; a request that the reconcile operation rebuilds after a restore checks the person who started the run in the same way (`:1110`, `:1110`, #762, `cmapi/src/cmapi/core/pipeline.py:1156`, `:749`, `:1156`, `cmapi/src/cmapi/core/pipeline.py:1181`, `:774`, `:1181`) |
| Create or remove a ServiceAccount, a grant or an SCC grant, or change a ServiceAccount's metadata (story #23) | The cluster's environment | `cmapi/src/cmapi/core/access_plan.py`, `_plan_access` |
| Read a namespace's ServiceAccounts, their grants, SCC grants and metadata | The cluster's environment; and only a namespace that cmapi manages (its folder is in Git), any other 404 `object-not-found`, since the reader lists every namespace's ServiceAccounts and RoleBindings (the review of #901) | `cmapi/src/cmapi/plugins/serviceaccounts/router.py`, `_read`, `_service_accounts` |
| Read a cluster's RBAC, SCCs, users and groups, its Argo CD sync and a namespace's drift (story #15) | The cluster's environment. A cluster with no clusters.yaml entry has none, and only a role that no environment limits reads it | `cmapi/src/cmapi/core/live_read.py`, `scoped` |
| Read the namespaces of a cluster | The cluster's environment; The cluster's environment. A cluster that is imported with no `clusters.yaml` entry has none: only a role that is not limited to environments reads it, and a limited one gets 403 `environment-forbidden` | `cmapi/src/cmapi/plugins/namespaces/router.py:199`, `:240`, `cmapi/src/cmapi/plugins/namespaces/router.py:210`, `:250`, `cmapi/src/cmapi/plugins/namespaces/router.py:199`, `:240`, `cmapi/src/cmapi/plugins/namespaces/router.py:205`, `:250`; `cmapi/src/cmapi/plugins/namespaces/router.py:196`, `:241`; `cmapi/src/cmapi/plugins/namespaces/router.py:210`, `:250`, `cmapi/src/cmapi/plugins/namespaces/router.py:205`, `:246` |
| Read one namespace's quota, limits, metadata or expiry | The cluster's environment, by the same rule | `cmapi/src/cmapi/plugins/namespaces/reads.py:52-58` |
| Change one namespace's quota or limits (`quotas:write`), or its metadata (`namespaces:write`) | The cluster's environment, for the route's own permission: the plan checks it there (`Pipeline.plan_namespace`, `permission`), so a role that grants `quotas:write` only in rnd cannot size a dev namespace | `cmapi/src/cmapi/core/pipeline.py:367` |
| List the adoption candidates or the skipped namespaces, or adopt a namespace (#739: `namespaces:write`), or scan the cluster (`adoption:write`, `cmapi/src/cmapi/core/pipeline.py:866`, `cmapi/src/cmapi/core/pipeline.py:892`) | The cluster's environment | `cmapi/src/cmapi/plugins/adoption/router.py:61`, `cmapi/src/cmapi/core/pipeline.py:794`, `cmapi/src/cmapi/plugins/adoption/router.py:57`, `cmapi/src/cmapi/core/pipeline.py:819`, `cmapi/src/cmapi/core/pipeline.py:866`, `cmapi/src/cmapi/core/pipeline.py:891`, `cmapi/src/cmapi/core/pipeline.py:794`, `cmapi/src/cmapi/core/pipeline.py:819` |
| Read one request, its events or its approval status | The request's environment | `cmapi/src/cmapi/routers/requests.py:147`, `:160`, `:174`; `cmapi/src/cmapi/routers/requests.py:124`, `:137`, `:151` |
| Approve, reject, cancel, retry or revert a request | The request's environment | `requests.py:176`, `:216`, `:243`, `:276`, `:310`; `requests.py:199`, `:239`, `:266`, `:299`, `:333`; `requests.py:199`, `:239`, `:266`, `:276`, `:310` |
| Confirm a prune | The request's environment | `cmapi/src/cmapi/routers/admin.py:154`; `cmapi/src/cmapi/routers/admin.py:184`; `cmapi/src/cmapi/routers/admin.py:202` |
| List the adoption candidates or the skipped namespaces, or adopt a namespace (#739: `namespaces:write`), or scan the cluster (`adoption:write`, `cmapi/src/cmapi/core/pipeline.py:866`, `cmapi/src/cmapi/core/pipeline.py:892`) | The cluster's environment | `cmapi/src/cmapi/plugins/adoption/router.py:61`, `cmapi/src/cmapi/core/pipeline.py:794`, `cmapi/src/cmapi/plugins/adoption/router.py:57`, `cmapi/src/cmapi/core/pipeline.py:819` |
| Issue a ServiceAccount token (#24) | The cluster's environment | `cmapi/src/cmapi/plugins/sa_tokens/router.py`, `issue_token` |
| List requests | Only the environments where the caller has `requests:read` | `requests.py:32`; `requests.py:32` |
| List quotas | Only the environments where the caller has `objects:read` | `cmapi/src/cmapi/plugins/quotas/__init__.py:62`; `cmapi/src/cmapi/plugins/quotas/__init__.py:70`, `cmapi/src/cmapi/plugins/quotas/__init__.py:71` |
| List expirations | Only the environments where the caller has `objects:read`; where expiration is off, only a namespace that kept a date (#479) | `cmapi/src/cmapi/plugins/expiration/router.py:115`; `cmapi/src/cmapi/plugins/expiration/router.py:119`, `cmapi/src/cmapi/plugins/expiration/router.py:119` |
| List the adoption candidates or the skipped namespaces, or adopt a namespace (#739: `namespaces:write`) | The cluster's environment | `cmapi/src/cmapi/plugins/adoption/router.py:57`, `cmapi/src/cmapi/core/pipeline.py:794` |
| List policy results (#302) | Only the clusters of the environments where the caller has `objects:read`; of those, only the results on namespaces that cmapi manages, of the bundle's policies that are on the cluster. The rest is counted in `hidden`, with no name | `cmapi/src/cmapi/plugins/policies/router.py`, `results` |
| Capacity (#302) | Only the clusters of the environments where the caller has `capacity:read`; the groups are summed from those clusters only, and the others are counted in `hiddenClusters`, with no name. No namespace is named. `env` in another environment answers 403 `environment-forbidden`; `clusterId` outside the scope answers 404 `cluster-not-found`, as an unknown cluster does | `cmapi/src/cmapi/plugins/capacity/router.py`, `capacity` |
| A cluster's snapshot and placement (#21) | `GET /api/v1/clusters/{cluster_id}/capacity` and `.../capacity/snapshots:run` answer 404 `cluster-not-found` for a cluster outside the environments where the caller holds `capacity:read` (or `operations:run`), as for an unknown one. `POST /api/v1/capacity:place` ranks only the clusters of the environment asked, which needs `capacity:read` there (403 `environment-forbidden` otherwise); holding the first needs `namespaces:create` there too | `cmapi/src/cmapi/plugins/capacity/router.py`, `cluster_capacity`, `run_snapshot`, `place` |
| Capacity over time and usage analysis (#27, #29) | The history, the forecast, the check, a namespace's usage and analysis, a cluster's analysis list and recommendations answer 404 `cluster-not-found` for a cluster outside the environments where the caller holds `capacity:read`; the fleet history and forecast leave such clusters out and count them in `hiddenClusters`, as `GET /api/v1/capacity` does. During a cluster's shadow period (analysis.yaml `shadowDays`, 30 days from its first sweep) only the holders of `reports:read` in its environment see its verdicts and recommendations: anyone else gets `state: shadow`, `verdictShadowUntil` on the Quotas rows, and 404 `recommendation-not-found` on `:apply` and `:dismiss`. `GET /api/v1/capacity/reports` returns the rows of the environments where the caller holds `reports:read` | `cmapi/src/cmapi/plugins/capacity/router.py`, `_shadow`, `_fleet_scope`, `capacity_reports` |
| List refusals (#302) | Only the environments where the caller has `requests:read`, the audience of `GET /api/v1/requests`. A row names who asked by username only, never the email, the employee ID or the justification (the owner, 2026-11-17) | `cmapi/src/cmapi/plugins/policies/router.py`, `rejections` |

The delete that the worker's daily `expire_check` opens after an expiry's grace (#263) has no caller and no token, so no role
is checked for it. Its requester is `cmapi-expire-check`, a service identity that no person holds
(`cmapi/src/cmapi/core/pipeline.py`, `plan_expiry_delete`). It is the normal delete request: the approval rules decide it,
and an operator confirms the prune. Since no person is its requester, no approver is refused as the requester.

If a role gives the permission in another environment only, the answer is 403 `environment-forbidden`: "Your roles grant namespaces:create only in ['rnd'], not dev" (`authz.py:189-192`). A list does not refuse: it leaves out the rows of the other environments.

The tests `test_environment_role_cannot_*` cover each route group (`test_review_c_authz.py:128-191`). Before #141 (BUG-30), an approval in another environment answered `forbidden`. It now answers `environment-forbidden`, as a rejection does (`test_an_approval_in_another_environment_says_so_like_a_rejection`).

### Step 5: who can approve or reject

An approval and a rejection have more checks than the permission, the same for both (`approvals.py:481-507`, `approvals.py:483-509`, `approvals.py:489-515`, `ApprovalLedger._eligible`, which starts with `decider_refusal`, `approvals.py:336-356`, `approvals.py:491-517`, `approvals.py:344-364`, `approvals.py:334-354`, `approvals.py:342-362`; #779). Before #779 a rejection had only the permission in the environment, so an approver in no approving group of the request could veto it. The request is locked first. The checks are in this order; between the first and the second, a request that is not `pending_approval` gets 409 `not-pending`:

| Check | Refusal |
|---|---|
| The caller has `requests:approve`, or `requests:reject` for a rejection, in the environment of the request (`requests.py:199`, `:239`) | 403 `environment-forbidden` |
| The caller is a person: not a service client (a token whose `preferred_username` starts with `service-account-`), not an automation account (a role of `identity.automationRoles`, default `cmapi-automation`, the bot role: #841), and not a token that names no person (it has no `preferred_username` claim), whatever roles and groups it holds (#811) | 403 `person-required`, "A person decides a request with their own token: ... is a service client or an automation account, and cannot approve it" (or "reject"); for a token with no name, "... this token names no person (it has no preferred_username claim), and cannot approve it" |
| The caller has not approved this request before: a person decides a request once, and an approval is not turned into a rejection | 409 `already-approved` |
| The caller did not file the request for another person (a tool's `onBehalfOf`, an operation's step, or the `:revert` that opened it), and is not an owner of the service client that sent it (`identity.clientOwners`), unless the rule has `selfApproval: true` | 409 `self-approval`, "The submitter, the operation starter or a client owner cannot approve" (or "reject") |
| The caller is not the requester, unless the rule has `selfApproval: true` | 409 `self-approval`, "Requesters cannot approve their own request here"; a rejection's detail adds that `:cancel` withdraws it |
| For a request rebuilt from Git after a restore (#762): the caller is not the person that the Git commit names as requester. The rule of a rebuilt request never has `selfApproval: true`, so the person who started the reconcile run, its requester, is refused by the check above | 409 `self-approval`, "This request was rebuilt from Git, whose commit names ... as its requester" |
| The caller is in an approving group that the request still needs: with the caller, one more seat can be filled, and an earlier approver of two groups moves to another seat when that is needed | 403 `not-eligible`, with the groups that are still needed |

Who can reject is who can approve. The last check is the same matching for both, so it does not depend on the order of the rule's slots: when an approver of two groups holds the seat of the first, a person of that first group can still approve, and so can still reject (`test_who_may_reject_is_who_may_approve_and_the_group_is_one_still_open`, `tests/core/test_approvals.py`). A rejection that passes ends the request and moves no approval. Its approvals row records a group that is still needed when the caller is in one, and otherwise the group that the caller's approval would have counted for (`counted_for`, with `decision` reject; docs/16). The tests are in `test_reject_decision_779_780.py`.

`GET /api/v1/requests?approver=me` lists a pending request only when `:approve` would take the caller's approval of it now (#840; docs/01, "Approval of record": it "lists what a person can approve"). It asks the same checks in the same order, the permission in the request's environment and then the table above (`ApprovalLedger.can_approve`, `approvals.py:470-481`, `approvals.py:468-479`, `approvals.py:476-487`), and writes nothing. So the list does not show a request to its requester or to its submitter or a client owner (where the rule forbids self-approval), to a person who already approved it, or to a caller without `requests:approve` in its environment. Before #840 it checked only the approving group and the person check, so the portal's Approvals tab offered Approve on requests that `:approve` then refused. The checks that read only the caller (`decider_refusal`) decide whole environments before any read, and the query keeps only the pending requests of the environments left, so a caller who can decide nothing reads no ledger (`requests.py:67-75`). For any other caller the list reads the ledgers of all its candidates at once, one SELECT of their approvals and one of the names that rebuilt requests' commits give, and asks each `can_approve` (`requests.py:81-85`, `RequestRepo.ledgers`, `repo.py:293-316`, `approvals.py:478-489`); the page's views use the same ledgers. So its cost does not grow with the pending requests, beyond the page (#851, `test_approver_me_bulk_851.py`). The tests are in `test_approver_me_840.py` (service) and `tests/core/test_approver_me_840.py` (the ledger and the local app); the decision and its sources are in `docs/reviews/2026-12-02-issue-840/README.md`, and those of the bulk read in `docs/reviews/2026-12-02-issue-851/README.md`. Additional source citations: `approvals.py:470-481`, `requests.py:86-94`, `requests.py:100-104`, `repo.py:306-329`, `approvals.py:478-489`, `approvals.py:468-479`.

A decision is a person's (#811). docs/01, "Approval of record", has `:approve` and `:reject` "take the approver's own token", and its channel table has a channel integration call `:approve` "as a svc client with approvals:relay, naming the person, who must be eligible". So a service takes part in a decision only as the relay that names the person, and the one who decides is never a service. The check reads the instance's `identity.automationRoles`, as the requester check does (`is_automated`, `cmapi/src/cmapi/core/identity/claims.py`), and the ledger refuses a service client whatever the route passes. It refuses a token with no `preferred_username` claim too, since it names no person (`Identity.named`): Keycloak writes that claim from the `profile` client scope, so the client-credentials token of a client without that scope has only the `sub` of its service account and `azp`, and nothing in it says that it is a service. Such a token still signs in and reads as before, and it is not an automation account, so it may not send `onBehalfOf`. The check comes before the other checks of a decision, so a tool gets one answer for every pending request: before #811 a token of a service client that held `cmapi-approver` and an approving group approved and rejected requests. `GET /api/v1/requests?approver=me` lists nothing for such a caller, since it can decide nothing. The refusal is 403: RFC 9110, section 15.5.4, "the server understood the request but refuses to fulfill it", and the client "SHOULD NOT automatically repeat the request with the same credentials". It has its own code, and not `forbidden`, because the way out is not a role: a person must decide (RFC 9457, section 3.1.1: "Consumers MUST use the "type" URI ... as the problem type's primary identifier"). The tests are in `test_person_decides_811.py` and `tests/core/test_approvals.py`; the decision and its sources are in `docs/reviews/2026-12-01-issue-811/README.md`.

The owners of a service client come from the instance's `identity.clientOwners` (docs/18; the owner's decision on #789): a username, compared by the `sub` that the directory gives for it, or a Keycloak group, compared with the `groups` claim of the person who decides. They are resolved when the client sends a request, in its own name or for another person, and stored with the request beside `submittedBySub` (`clientOwners` in the row's `requester`, never in a response), so a later change of the setting does not move who may decide a request already filed (`cmapi/src/cmapi/core/pipeline.py`, `Pipeline.with_client_owners`; `RequestRepo.ledger`). A step of an operation is sent by `svc-cmapi-workflows` for whoever started the run. When a service client started it, the request stores that client's owners too (`starterClientOwners`), and the ledger refuses the owners of both clients: the client's own request would refuse them, and an operation lowers no check. A `:revert` is filed the same way (#807): its caller is the submitter of the request it opens (`submittedBy`, `submittedBySub`, and `submittedByClient` for a client), the original requester stays the requester, and a client's owners are resolved when it calls `:revert` and carried by the job `open_revert` to the new request. So under `selfApproval: false` the person who asks for a revert, or an owner of the client that asks, cannot approve it. A requester who reverts their own request is the requester only. The caller of `:revert` is checked there as on its own request (#816): a person's token needs `employee_id` where `identity.requireEmployeeId` is on (422 `identity-incomplete`, nothing queued), and `identity.requireOnBehalfOf` is met, since the request is for the original requester. The approval rules decide the new request twice (#815): as the worker sends it (`automated` true, no client), and as the caller's own revert (`starterApprovalFacts`: the caller's `automated` and client), and it must satisfy both (`ApprovalRules.decide`), so a rule that adds approvers for a person or for a named client seats them. A job queued before #807 holds the caller's name only and opens the request for the original requester alone, decided on the worker's facts, as before (`core/identity/checks.py`, `revert_payload` and `with_initiator`; docs/reviews/2026-12-01-issue-807 has the decision and its sources; the tests are in `test_revert_initiator_807.py`). A token that names no person (it has no `preferred_username` claim, as the client-credentials token of a client without the `profile` scope) is read as its client's too: `azp` is the client, and the owners of that client are resolved and refused in the same way (`core/identity/checks.py`, `sends_as_client`; the review of #809; the tests are in `test_review_832_unnamed_client.py`). A named person's token is never read this way, whatever client they sign in with. A username that the directory does not know refuses the client's request with 500 `internal-error` and the log line `client_owner_unknown`: an owner is never dropped. A client with no entry has no owners, as before #789; the start names each such client that it knows of, and any other is named the first time it sends `onBehalfOf` (`client_without_owners`). The tests are in `test_client_owners_789.py`.

An approval rule names a group by its short name, for example `approver-platform`. The path template makes the full path, and the check compares it with the `groups` claim. A request keeps the path that it was decided under, so a change of the template does not move the approvers of an open request (`cmapi/src/cmapi/core/db/repo.py:37-45`). The tests are `test_self_approval_refused_when_the_environment_forbids_it` and `test_submitter_cannot_approve_what_it_filed_on_behalf_of_someone` (`test_review_c_authz.py:206-216`).

### Step 6: the identity of a requester

A write that makes a request also checks who the requester is (`cmapi/src/cmapi/core/identity/checks.py`, called from `pipeline.py:206-213`). These refusals are 422, because the token is valid and the request cannot be recorded:

| Code | When |
|---|---|
| `identity-incomplete` | A person's token has no `employee_id`, and the instance requires it. A role in `identity.automationRoles` is exempt |
| `on-behalf-of-not-allowed` | A person names another person as the requester |
| `on-behalf-of-required` | A service client names no person, and the instance requires one |
| `unknown-user` | The named person is not an enabled user in the directory |

## Who a request is from

A request is from the caller of the token. A tool can also name the person that it asks for. This section says how a person gets the right to request, what cmapi records, how a tool acts for a person, and what is not in the design.

<!-- markdownlint-disable MD033 -->
<picture>
  <source srcset="diagrams/rbac-identity/rbac-identity.light.png">
  <img alt="A person gets the right to request through LDAP group membership. Keycloak's LDAP federation, with the users filter (uid=cmapi.*), maps the group to the client role cmapi-requester in the token, and the role grants namespaces:create. cmapi records the request under the token's sub, username, email and employee_id in PostgreSQL, and only the plan in Git. A tool signs in as the client cmapi-automation and sends onBehalfOf. cmapi looks the person up in the directory and records the person as requester and the tool as caller, automated. The directory does not prove that the person signed in: token exchange, RFC 8693, is proposed. A shared submitter is not in the design." src="diagrams/rbac-identity/rbac-identity.light.png">
</picture>
<!-- markdownlint-enable MD033 -->

*The solid path is built. The dashed box is proposed. The red box is not in the design. The example user `cmapi.requester` is a generic LDAP test user.*

```text
LDAP (ldap-testing)      Keycloak (realm cmapi)                     cmapi (api)                 The record
person                   
  account cmapi.requester
  member of group
  app-cmapi-rbac-requester
        --(uid=cmapi.*)-->  federation reads the user
                            group /cmapi/app-cmapi-rbac-requester
                            client role cmapi-requester
                            token: sub, preferred_username,
                                   email, employee_id, groups  -->  permission namespaces:create
                                                                    request ----------------------->  PostgreSQL: sub, username,
                                                                                                      email, employee_id
                                                                                                      Git: the plan only

tool (a script, an AI agent)
        client cmapi-automation, client credentials
        bot role cmapi-automation, sends onBehalfOf=<id>
                                                               -->  directory lookup: an enabled person, or 422
                                                                    request ----------------------->  PostgreSQL: requester = the person,
                                                                                                      caller = the tool, automated

proposed (not built):  OAuth 2.0 Token Exchange, RFC 8693: proof that the person signed in. With onBehalfOf, cmapi trusts the tool to name the person
not in the design:     one shared submitter account: loses attribution and the self-approval check
```

### How a person gets the right to request

1. The person has an LDAP account. An administrator of the directory puts the account in the group `app-cmapi-rbac-requester` (`docs/11`, "The groups").
2. The LDAP federation of realm `cmapi` reads the group. It places the group under `/cmapi`, so the token carries the path `/cmapi/app-cmapi-rbac-requester` (`docs/15`, "The LDAP federation"; `docs/14`, "The contract in one table").
3. Keycloak gives the members of that group the client role `cmapi-requester` on `cmapi-nonprod` (`10-realm-import.yaml:399-453`).
4. cmapi reads the role from the token (`claims.py:91`). It looks up the permissions of the role (`authz.py:21-52`).

The role `cmapi-requester` has these permissions (from the table "The roles and their permissions" above):

| Role | Permissions |
|---|---|
| `cmapi-requester` | `clusters:read`, `objects:read`, `capacity:read`, `requests:read`, `namespaces:create`, `requests:cancel`, `namespaces:write`, `quotas:write`, `serviceaccounts:write`, `serviceaccounts:token`, `grants:write` |

`namespaces:create` is the permission of `POST /api/v1/clusters/{cluster_id}/namespaces`. A person without the role gets 403 `forbidden` (step 3).

### Who the request is recorded under

When a person calls, cmapi records the request under the caller of the token. The identity of a person comes from the token and not from the payload (`claims.py:3-6`). A tool is the one exception: see "Tools that act for people".

| Value | Where it comes from | Where it is kept |
|---|---|---|
| `sub` | The claim `sub` (`claims.py:82`, `claims.py:93`) | The database. Self-approval compares it (`approvals.py:503-505`, `approvals.py:506-508`, `approvals.py:504-506`) |
| Username | The claim `preferred_username` (`claims.py:76`, `claims.py:97`) | The database, and as a label of the namespace (`claims.py:3-5`) |
| `email` | The claim `email` (`claims.py:86`, `claims.py:97`) | The database |
| `employee_id` | The claim `employee_id` (`claims.py:90`, `claims.py:101`) | The database |
| Given, middle and family name | The claims of the same names (`claims.py:87-89`, `claims.py:98-100`) | The database |

The record is `Identity.record` (`claims.py:77-82`). It is in the database only, and never in Git: the comment of the method says so, and so does step 2 above. Git holds the plan.

A person calls as themselves. If a person sends `onBehalfOf`, cmapi refuses with 422 `on-behalf-of-not-allowed` (`checks.py:98-102`). This is step 6.

### No shared submitter

A shared human account, for example `cmapi.requester`, that submits for many people is not in the design. A person cannot use `onBehalfOf` (`checks.py:98-102`), so a shared account would be recorded as the requester. It would have three effects:

- Attribution is lost. Each request would carry the `sub` and the username of the shared account, and not those of the person.
- The self-approval check fails. The check compares `sub` values (`approvals.py:503-505`, `approvals.py:506-508`, `approvals.py:504-506`). The requester would carry the `sub` of the shared account. A person who submits through it and then approves with their own account has another `sub`, so the check would not refuse.
- The employee ID record is lost. The token of the shared account has one `employee_id`, or none, and a person's write needs one when the instance requires it (`checks.py:103-105`).

A tool that must act for people has its own path: see the next section.

### The test user cmapi.requester

`cmapi.requester` is a generic LDAP test user. It is one of the 13 `cmapi.<role>` users in `ou=People` on the shared LDAP (`docs/11`, "Existing LDAP server"). It is a member of `app-cmapi-rbac-requester`, and so is `cmapi.selfapprove` (`docs/11`, "The groups"). Use it for proofs only. It is not a person.

### Real people

The users filter of realm `cmapi` is `(uid=cmapi.*)` (`docs/15`, "The LDAP federation"; `realm_sync.py:299-300`). So only the 13 test users can sign in today. To allow real people, the filter must change to the scope of the organisation's directory. That is a deployment decision for each environment. It is not made yet.

### Tools that act for people

A tool signs in with the client credentials grant. It is a service client, or an account that holds a role in `identity.automationRoles`. The default role is the bot role `cmapi-automation`, and the service account of the client `cmapi-automation` holds it (#841) (`checks.py:1-22`; `docs/15`, "The clients"). The tool is the caller. Three cases follow (`checks.py:96-121`, called from `pipeline.py:373`, `pipeline.py:395`):

| Case | What cmapi does | Source |
|---|---|---|
| The tool sends no `onBehalfOf` | The tool is the requester. The request is recorded as automated. If `identity.requireOnBehalfOf` is `true`, the tool must name a person, and without one the answer is 422 `on-behalf-of-required` | `checks.py:107-112`; `problem_docs.py:141`, `problem_docs.py:124`, `problem_docs.py:150` |
| The tool sends `onBehalfOf`: a username or an employee ID | cmapi looks the value up in the directory. The person must be enabled, or the answer is 422 `unknown-user`. The person is recorded as the requester and the tool as the caller. The request is recorded as automated | `checks.py:113-119` |
| A person sends `onBehalfOf` | 422 `on-behalf-of-not-allowed` | `checks.py:98-102`; `problem_docs.py:140`, `problem_docs.py:123`, `problem_docs.py:149` |

Self-approval uses the requester and the submitter. The ledger refuses the requester as approver: `requester_sub` is the `sub` of the named person (`checks.py:64-68`, `pipeline.py:958`, `pipeline.py:1030`, `approvals.py:506-508`, `pipeline.py:983`, `approvals.py:504-506`). It also refuses the submitter, which is the `sub` of the tool (or of the caller of the `:revert` that opened the request, #807), and the owners of a service client that sent the request (`identity.clientOwners`, #789), unless the approval rule has `selfApproval: true` (`ApprovalLedger.for_request`, `cmapi/src/cmapi/core/approvals.py:389-395`, `cmapi/src/cmapi/core/approvals.py:391-397`, `cmapi/src/cmapi/core/approvals.py:397-403`, `cmapi/src/cmapi/core/approvals.py:399-405`, which `RequestRepo.ledgers` and the local reference app both call, #809; `approvals.py:495-497`, `approvals.py:503-505`, `approvals.py:503-505`, `approvals.py:506-508`). The record keeps the submitter in `submittedBySub` and the owners in `clientOwners` (and in `starterClientOwners`, for a step of an operation that a service client started), and the response leaves them out (`checks.py:74-90`, `views.py:29-31`, `pipeline.py:1055`, `pipeline.py:959`, `approvals.py:501-503`, `pipeline.py:984`, `approvals.py:504-506`, `cmapi/src/cmapi/core/approvals.py:389-395`, `cmapi/src/cmapi/core/approvals.py:397-403`, `approvals.py:498-500`, `approvals.py:506-508`, `pipeline.py:1031`, `approvals.py:503-505`, `cmapi/src/cmapi/core/approvals.py:391-397`, `approvals.py:495-497`, `pipeline.py:1056`, `approvals.py:506-508`, `cmapi/src/cmapi/core/approvals.py:399-405`).

With `onBehalfOf`, cmapi trusts the tool to name the person. The directory proves that the person exists and is enabled. It does not prove that the person signed in.

A tool decides no request, its own or another's: `:approve` and `:reject` answer it 403 `person-required` before the checks above (step 5, #811). So the submitter check refuses a person who submitted: the caller of a `:revert`, or the person who started an operation.

| Part | State | Source |
|---|---|---|
| OAuth 2.0 Token Exchange, RFC 8693: a tool that holds a token of the person, so that cmapi has proof that the person signed in | Not built. Realm `cmapi` has token exchange off | `docs/15`, "The type of an access token" |

### The 13 test users

The one source of this table is `examples/cmapi-sso/ldap/test-identities.tsv:5-17`. The last column is from `docs/11`, "The test users", and from the roles and permissions above.

| `uid` | LDAP group | Client roles | What it proves |
|---|---|---|---|
| `cmapi.viewer` | `app-cmapi-rbac-viewer` | `cmapi-viewer` | Read permissions only |
| `cmapi.onboarding` | `app-cmapi-rbac-onboarding` | `cmapi-onboarding` | Read, `namespaces:create` and `requests:cancel`, as a person: an employee ID is needed, `onBehalfOf` is refused, and with an approving group the holder decides. The bot role `cmapi-automation` grants the same to bots (#841) |
| `cmapi.requester` | `app-cmapi-rbac-requester` | `cmapi-requester` | The permissions of the table above, with no right to approve |
| `cmapi.operator` | `app-cmapi-rbac-operator` | `cmapi-approver`, `cmapi-operator` | One group gives two roles, so the operator can also approve (`docs/14`, "The roles and their permissions") |
| `cmapi.admin` | `app-cmapi-rbac-admin` | `cmapi-admin` | The admin permissions, with no `requests:approve` |
| `cmapi.auditor` | `app-cmapi-rbac-auditor` | `cmapi-auditor` | Read, `events:read` and `audit:export` |
| `cmapi.approver-prod` | `app-cmapi-rbac-approver-prod` | `cmapi-approver` | The approval rule name `approver-prod` |
| `cmapi.approver-prod2` | `app-cmapi-rbac-approver-prod` | `cmapi-approver` | A second prod approver, because a prod delete needs two |
| `cmapi.approver-qa` | `app-cmapi-rbac-approver-qa` | `cmapi-approver` | The approval rule name `approver-qa` |
| `cmapi.approver-uat` | `app-cmapi-rbac-approver-uat` | `cmapi-approver` | The approval rule name `approver-uat` |
| `cmapi.approver-platform` | `app-cmapi-rbac-approver-platform` | `cmapi-approver` | The approval rule name `approver-platform` |
| `cmapi.selfapprove` | `app-cmapi-rbac-approver-prod`, `app-cmapi-rbac-requester` | `cmapi-approver`, `cmapi-requester` | The self-approval rule: it requests and approves prod |
| `cmapi.noaccess` | none | none | A token with no role. It must get 403 |

## Each 401 and 403 in one place

Each refusal is an RFC 9457 problem with the media type `application/problem+json`. The `type` is a base and the code: `https://cmapi.ephico2real.com/problems/<code>` by default, and `problems.typeBase` in `instance.yaml` sets another base. Each instance serves the page of a problem type at `/problems/<code>`, with no token (`docs/02`, "Problem type URIs").

| Status | Code | Meaning | What the caller does |
|---|---|---|---|
| 401 | `unauthenticated` | No token, or the token failed a check of step 1 | Get a new token for this instance |
| 403 | `forbidden` | No role in the token gives the permission, or one of the two cases below | Read `GET /api/v1/me`. Ask for membership of the group that gives the role |
| 403 | `environment-forbidden` | A role gives the permission, but not in this environment | Use the instance or the role for that environment |
| 403 | `webhook-signature-invalid` | `POST /api/v1/webhooks/git` only: the delivery's `X-Hub-Signature-256` is missing or is not the HMAC-SHA256 of its body with this instance's webhook secret (#783). 403, not 401: RFC 9110, section 15.5.2, makes a 401 carry a `WWW-Authenticate` challenge, and HTTP has none for a signed body | Set the same secret on the Git host and in Secret `cmapi-git-webhook`, then redeliver from the host |
| 403 | `person-required` | `:approve` or `:reject` from a service client, an automation account (a role of `identity.automationRoles`) or a token with no `preferred_username` claim, whatever roles and groups it holds (#811) | A person decides, with their own token. A channel integration takes part only as the relay that names the person (`approvals:relay`), which is not built yet. A person whose token has no `preferred_username` signs in through a client without the `profile` client scope: add the scope to the client (docs/15) |
| 403 | `not-eligible` | The caller is in no approving group that the request still needs, on `:approve` or `:reject` | Another approver must act |
| 409 | `self-approval` | The caller is the requester, the client that filed the request for the requester, or an owner of the service client that sent it (`identity.clientOwners`), and the rule does not have `selfApproval: true` | Another approver must act. A requester withdraws their own request with `:cancel` |
| 409 | `already-approved` | The caller approved this request before, and now approves or rejects it | No action. Another approver of a group still needed can reject it, and the requester or an operator can cancel it |
| 503 | `idp-unavailable` | The signing keys cannot be read and the key of this token is not cached | Try again after `retryAfter` seconds |

The code `forbidden` has two more causes. Each is a refusal of the code, not of step 3, so the detail names it:

| Cause | Detail | Source |
|---|---|---|
| A caller cancels a request that is not theirs and does not hold `namespaces:protect` in its environment | "Only the requester or an operator can cancel" | `cmapi/src/cmapi/core/lifecycle.py:125`, `cmapi/src/cmapi/routers/requests.py:277` |
| A write sets or removes an operator-only label or annotation (`cmapi.net/protected`, `do-not-delete`) and the caller does not hold `namespaces:protect` in the environment | "Needs namespaces:protect in <environment>. Keys: <keys>." (the cluster's environment, #532) | `cmapi/src/cmapi/core/metadata.py:1434` |

The ledger also refuses a relay client without `approvals:relay` with this code ("Relay client lacks approvals:relay", `cmapi/src/cmapi/core/approvals.py:448`, `cmapi/src/cmapi/core/approvals.py:450`, `cmapi/src/cmapi/core/approvals.py:456`, `cmapi/src/cmapi/core/approvals.py:458`), but no route can reach it: the approve route in `routers/requests.py` passes no relay to `ApprovalLedger.approve` (see "What is not built").

A sample 403, taken from a run of the service suite's app on 2026-11-13. A caller with the role `cmapi-viewer` sent `POST /api/v1/admin/auto-approval:pause`:

```json
{
  "type": "https://cmapi.ephico2real.com/problems/forbidden",
  "title": "forbidden",
  "status": 403,
  "detail": "Missing permission approvals:pause: no role in your token grants it (roles: ['cmapi-viewer'])",
  "code": "forbidden"
}
```

## See your own access

`GET /api/v1/me` returns the identity that cmapi recorded, the roles and groups of the token, and the permissions of each role with its environments (`cmapi/src/cmapi/routers/me.py:26-37`, `authz.py:196-201`). `operator` says whether the caller holds `namespaces:protect` somewhere, and `operatorEnvironments` where: `all`, or a list (`authz.py:176-184`). The portal shows the operator's controls from these two fields; the API checks each write in its environment. It needs a valid token and no permission. Read it first when a call returns 403.

## What is not built

| Part of the design | State |
|---|---|
| Routes for configuration, cluster onboarding, events and audit export | Not built. Their permissions exist in `authz.py`, and no route uses them. The ServiceAccount, grant and SCC grant routes are built (story #23), and the tokens (#24). The quota routes are built (`quotas:write`, stories #22 and #25) Admin reload is built (#26). `clusters:onboard` waits for `POST /api/v1/admin/clusters:propose` (#761) |
| `adoption:write`: the unmanaged-namespaces report and the bulk operations of #252 (#252's admin operations) | Not built. The scan of a cluster is built (#26) and needs `adoption:write` (`SCAN_PERMISSION`). The adoption of one namespace is self-service: its three routes need `namespaces:write` in the cluster's environment, and the approval rules gate it (#739, the owner's decision of 2026-11-26 on #26). The routes declare and enforce the same permission (`cmapi/src/cmapi/plugins/adoption/router.py`, `ADOPT_PERMISSION`) |
| The approval relay for email, ServiceNow and chat (`approvals:relay`) | The check exists in `approvals.py:445-448`, `approvals.py:447-450`, `approvals.py:453-456`, `approvals.py:455-458`. No route accepts a relayed approval, so a channel integration cannot take part in a decision yet: its own token gets 403 `person-required` (#811), `approvals.py:445-448`, `approvals.py:453-456`, `approvals.py:447-450`, `approvals.py:455-458` |
| A scope by team or by namespace name | Not designed. A role with `namespaces:create` can ask for each name that is not reserved (`authz.py:8-10`) |

## Proof

| What | Where it ran | Result |
|---|---|---|
| Token checks, the roles table and the environment limit | The service suite on macOS, PostgreSQL 16 on `127.0.0.1:55432`, 2026-11-13: `tests/service/test_auth.py` and `tests/service/test_review_c_authz.py` | 23 passed |
| The 13 test users through LDAP federation, each with the groups and roles of the table | CRC: `deploy/crc-proof.sh` on CRC, 2026-11-15, main 21a7f47 (run 11, step 23), and on main 08f7fe5 with the proof of PR #277 (run 9, step 23) | Passed. The proof lines: "13 LDAP test users signed in through the federation; each token holds the table's groups, roles and employee_id", and "cmapi.noaccess gets 403 on /api/v1/clusters, where cmapi.viewer gets 200" |
| `cmapi-automation` signs in with client credentials, and the password grant is refused | Same runs | Passed: "cmapi-automation signs in with client credentials, and the password grant is refused (unauthorized_client)" |
| A service client, an automation account or a token that names no person cannot approve or reject; a person still does; `approver=me` lists nothing for a tool (#811) | The service suite on macOS, PostgreSQL 16 on `127.0.0.1:55432`, 2026-12-01: `tests/service/test_person_decides_811.py`; the ledger and the local app in `tests/core/test_approvals.py` and `tests/core/test_local_person_decides_811.py` | 6 passed, 45 passed and 4 passed; each new test failed before its fix. Not run on CRC |
| `approver=me` lists a pending request only when `:approve` would take the caller's approval: not to its requester, submitter or a client owner, a person who already approved it, or a caller without `requests:approve` in its environment, and a caller who can decide nothing costs no ledger read (#840) | The service suite on macOS, PostgreSQL 16 on `127.0.0.1:55432`, 2026-12-02: `tests/service/test_approver_me_840.py`; the ledger and the local app in `tests/core/test_approver_me_840.py` | 8 passed and 20 passed; 6 and 20 failed before the fix. Not run on CRC |
| A tool files for a person with `onBehalfOf` | The service suite: `test_the_submitter_sub_is_stored_but_never_served` (`tests/service/test_pr40_convergence.py`) and `test_submitter_cannot_approve_what_it_filed_on_behalf_of_someone` (`tests/service/test_review_c_authz.py`) | Passed: 2 passed on main feb1dca (2026-11-15, the service suite's PostgreSQL). Not run on CRC |

## Diagram sources

There are two figures, drawn to diagram-kit's `/visual` standard. The first is `docs/diagrams/authorization-decision/source.html`. Render it again with `diagram-render docs/diagrams/authorization-decision/source.html docs/diagrams/authorization-decision authorization-decision`. The second is `docs/diagrams/rbac-identity/source.html`. Render it again with `diagram-render docs/diagrams/rbac-identity/source.html docs/diagrams/rbac-identity rbac-identity`. For each figure, the picture, its text twin and the page change together. `docs/diagrams/tools/draft-authz-and-data-model.py` wrote the first draft of the page.

## The citations

`docs/citations.lock.json` holds the text of the lines that each `file:line` citation of `docs/14`, `docs/15` and `docs/16` names. `scripts/doc-citations.py --check` compares that text with the files, and the service suite runs it (`cmapi/tests/service/test_doc_citations.py`). So a change to a cited file fails the suite until the citation is right again.

| When the check fails | Do this |
|---|---|
| "moved to line N: run --relocate" | `python scripts/doc-citations.py --relocate`. The cited text is the same at one other place, so the script writes the new line numbers into the document and the lock |
| "changed" | Read the code and the sentence. Correct the sentence or the citation. Then `python scripts/doc-citations.py --write` |
| "is not in docs/citations.lock.json" | A new citation. Read the cited lines, then `--write` |

A citation can name a file by the end of its path, such as `authz.py` for `cmapi/src/cmapi/core/authz.py`, or give only a colon and a line after a citation of the same file. A short name that fits two files is an error.
