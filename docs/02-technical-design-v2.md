# Cluster Management API — Technical Design v2 (FastAPI)

Nov 3, 2026 · @Ola

**Rendered page:** built from this file and its figures by diagram-kit's `doc-page`, light only, and published privately. This file stays the source.

The API is rebuilt in Python with FastAPI as a small core plus plugins; the consolidated design (Doc) is the business requirements baseline, and this doc is how we build it.

**Read this first.** The overview, system architecture, deployment instances (nonprod, staging, prod), modularity and reuse, API documentation, request lifecycle and delivery plan now live in [cmapi — Design and Architecture](01-design-and-architecture.md). This doc stays the detailed reference for fields, schemas, queries and settings. Where the two differ, Design and Architecture wins.

## Requirements baseline

Every decision in the requirements doc still stands except the stack; v2 adds the plugin model, the contract rules, observability and the pieces the earlier designs left open.

| Requirement | Source | Status in v2 |
| --- | --- | --- |
| Cluster ID on every object, format `^[A-Z][A-Z0-9_]{0,61}[A-Z0-9]$` | Requirements doc | Kept; enforced by the ClusterScoped base model, checked (#891) where an ID enters: clusters.yaml, the import Secret's label `cmapi.net/cluster-id` and the lookup of a path's cluster, and held on every stored request by the check `ck_cr_cluster_id` (migrations 0019 and 0020). It ends with a letter or digit, as a Kubernetes label value must (#1030). `GET /api/v1/clusters` lists a refused import under its label, so its `clusterId` is plain text |
| Git (cluster-configs) is desired state; each cluster's ArgoCD applies its own folder | Requirements doc | Kept |
| Reads go live to the target cluster | Requirements doc | Kept; one read-only ServiceAccount per cluster |
| Database records history, never replays | Requirements doc, n8n design | Kept; tables extended (Schemas) |
| Read all RBAC, SCCs, users, groups; write only namespace SAs and their Role, ClusterRole and SCC grants | Requirements doc | Kept; one plugin per area |
| N-of-M approvals by environment, namespace pattern, size and age | n8n design | Kept; becomes a rules engine fed by YAML |
| Quota analysis against Thanos usage | n8n design | Kept; moves into the cmapi-capacity service. namespace peaks are 14-day windows read live from Thanos when a quota change is planned; cluster capacity is stored every 30 to 60 minutes for placement |
| Expiration optional and never in prod; after a 7-day grace the worker opens a delete request (Kyverno only reports) | Flask design | Kept |
| Label and annotation validation to Kubernetes rules | n8n design, Namespace Configurator | Kept; moves into the Kyverno policy bundle |
| Self-service forms, notifications, dry-run | n8n design | Kept as portal + dry-run plans + notifier |
| Spring Boot + Fabric8 | Resource Management App | Replaced by FastAPI, Pydantic v2 and the kubernetes Python client |
| Git file format (project-meta or raw manifests) | Open | Resolved by making the renderer a plugin point; raw manifest renderer first (project-meta as an alternative) |
| Server-side dry-run vs offline validation | Open | Offline validation; see Missing pieces |
| Idempotency, concurrency, status tracking, metrics, KPIs, plugin model | Not designed | New in v2 |

## Architecture

Plugins only plan; core authenticates, locks, applies approval rules, commits to Git and tracks status, so every offering behaves the same way.

The current architecture diagram, with Keycloak, cmapi-capacity, cluster imports and the optional integrations, is in [Design and Architecture](01-design-and-architecture.md) under System architecture.

Reads skip steps 3 to 6: core authorizes the cluster scope, and the plugin reads the live cluster through core's per-cluster clients, and capacity reads are forwarded to cmapi-capacity. Each cluster's ArgoCD then applies merged changes, and the status worker records the sync.

## Plugin architecture

A new offering is one Python package that implements the Plugin contract; core discovers it at startup, mounts its routes under /api/v1/clusters/{clusterId}, and runs its writes through the shared pipeline.

**What core owns.** Authentication, cluster-scope authorization, the cluster registry, per-cluster Kubernetes clients, idempotency, per-object locks, the approval rules engine, the Git writer, the request database, the status worker, metrics and logging. Plugins never talk to Git, the database or the auth layer directly.

**What a plugin provides.** Its routes and Pydantic models, how to read its objects live, how to plan a write (validate, render the desired YAML, diff it against live), which approval facts it contributes, and the RBAC it needs on each cluster.

```python
# cmapi/core/plugin.py
from typing import Protocol
from fastapi import APIRouter

class Plugin(Protocol):
    name: str                    # "namespaces", "capacity", ...
    version: str                 # plugin semver, shown in /admin/plugins
    kinds: tuple[str, ...]       # object kinds it owns, e.g. ("Namespace",)

    def router(self) -> APIRouter: ...
    def required_rbac(self) -> list[PolicyRule]: ...      # merged into each cluster's read ClusterRole

    # Writes only; read-only plugins (rbac, identity, capacity) return None
    def planner(self) -> "Planner | None": ...

class Planner(Protocol):
    async def plan(self, req: WriteRequest, ctx: ClusterContext) -> Plan:
        """Validate, render desired YAML, diff with live, add approval facts.
        Pure: no Git, no DB, no cluster writes. Core does the rest."""
```

```python
# what core hands every plugin call
@dataclass(frozen=True)
class ClusterContext:
    cluster: ClusterConfig       # id, environment, api_url, gitops_path
    k8s: KubeClients             # read-only clients for this cluster only
    capacity: CapacityFacade     # read-only capacity and usage; only cmapi-capacity talks to Thanos
    git: GitReader               # read-only view of the cluster's folder
    caller: Caller               # identity, permissions, cluster scope
```

**Discovery.** Plugins register a Python entry point in the cmapi.plugins group, so an offering can live in its own repo and be installed with pip. Config enables them per cluster or per environment:

```toml
# pyproject.toml of a plugin package
[project.entry-points."cmapi.plugins"]
netpol = "cmapi_netpol:plugin"
```

```yaml
# config/plugins.yaml
enabled: [namespaces, quotas, metadata, expiration,
          serviceaccounts, sa-grants, scc-grants, sa-tokens,
          rbac-read, identity-read, capacity, adoption, sync, reports]
overrides:                       # keyed by instance, then environment; checked against allowedEnvironments
  prod:
    prod:
      disabled: [sa-tokens]      # example: no self-service tokens in prod
```

The file is optional: without it, each plugin of the build is enabled. The list `enabled` names the plugins whose routes the instance mounts. A plugin that is not in the list has no route, no tag and no line in the OpenAPI document. An override stops the writes of an enabled plugin in one environment of one instance: the write returns 422 plugin-disabled, and the reads stay. A name that is not a plugin of the build stops startup. An override for an environment that the instance does not serve also stops startup. GET /api/v1/admin/plugins shows each plugin, its version and its overrides.

**Extension points beyond plugins.** Swappable pieces inside core, each an interface with a default adapter. The full set of eleven, the shared components and how a new offering plugs in are under Modularity and reuse in Design and Architecture; the original three:

| Extension point | Default | Alternatives |
| --- | --- | --- |
| Renderer (desired state to files) | Raw manifest renderer (one folder per namespace) | project-meta.yml renderer, Kustomize overlay renderer |
| Git provider | A Git layer (the git CLI: mirror, worktree per request, pushes with a lease) and GitHub's REST API for the PR (#286) | Gitea REST; GitLab Merge Requests and Bitbucket Cloud and Data Center adapters on the same Git layer (#286, PR-B and PR-C) |
| Notifier | Email | Slack, Teams |

The first plugins are core-maintained; each later offering (capacity, NetworkPolicy baselines, PVC classes) is a new package with its own version, tests and RBAC declaration.

## API contract

Reads return the live object now; writes return a ChangeRequest at once (202) and finish asynchronously through Git, and every body carries clusterId.

**Documentation.** Each instance serves /docs (Swagger UI), /redoc and /openapi.json, generated from the running code by the documentation layer (core/docs.py). Routes register through DocumentedRouter, and an undocumented route or model stops startup and fails CI. Details: API documentation in [Design and Architecture](01-design-and-architecture.md).

**Conventions.**

- **Base path.** /api/v1/clusters/{clusterId}/…; the version moves to v2 only for breaking changes, with v1 kept for 6 months.
- **Docs.** Swagger UI at /docs, ReDoc at /redoc, the spec at /openapi.json. A snapshot test fails the build when the spec changes without a version note.
- **Field names.** camelCase in JSON (Pydantic aliases), snake\_case in Python.
- **Lists.** limit 25, 50 (default) or 100, at most 200, and an opaque cursor; labelSelector where the cluster supports it. Envelope: {items, page: {limit, total, from, to, nextCursor, prevCursor}}, as defined under Lists in Design and Architecture.
- **Time.** RFC 3339 in UTC.
- **HEAD.** Every GET also answers HEAD: RFC 9110, section 9.1 requires a server to support GET and HEAD, and section 9.3.2 defines HEAD as GET without content. The same route answers both, so the same sign-in, permission, preconditions, status and headers (ETag, Cache-Control, Content-Length), and no content. A HEAD of the quota export sends no rows, so it is no export: no audit event (`plugins/quotas`, `export`). The OpenAPI document lists the GETs only, and CORS allows HEAD (`_serve_head_with_get`, `cmapi/src/cmapi/main.py`; #605).

**Write semantics.**

| Rule | Behaviour |
| --- | --- |
| Async | A write that opens a change request returns 202 with the ChangeRequest: the namespace create, change (PATCH) and delete, and the three expiry writes (`expiration:extend`, `:set`, `:makePermanent`). Its `status` and its `links.self`, `/api/v1/requests/{requestId}`, are the request to follow (`request_view`, `cmapi/src/cmapi/core/views.py:17-18`), as RFC 9110, section 15.3.3 asks of a 202, so these successful writes send no `Location` header. With `?dryRun=true` each of these six writes returns 200 with the PlanView instead, the delete too (#602); a repeated `dryRun` is 422 `validation-failed` (#607). The other writes return 200: the request actions (`:approve`, `:reject`, `:cancel`, `:retry`, `:revert`) and `admin/prune:confirm` with the ChangeRequest, `admin/auto-approval:pause` and `:resume` with the switch, and `clusters/{id}:probe` with the cluster's current diagnostics, changing no Secret or cluster resource, and `.../serviceaccounts/{sa}/tokens` with the issued token, the one direct write (#24). These have no dry run: a signed-in caller that sends any `dryRun` gets 400 `dry-run-not-supported`, before the write's permission check, and nothing is done (#606) |
| Dry run | ?dryRun=true returns 200 with the Plan (validations, rendered YAML, diff, approval requirement, capacity check); no change request, lock, reservation, job or PR. It makes the planning checks of the write it previews (permission, If-Match, protection), so they refuse it where they refuse that write. It skips the idempotency and lock steps, so a namespace that another request holds still gets its plan, and the write itself is 409 change-pending. The delete's plan lists every file of the namespace's folder, at any depth and whatever made it, as removed, and renders none (#602, #616); a folder that holds a submodule is 409 folder-holds-submodule, and one that holds a name or a manifest that is not UTF-8 is 409 folder-not-utf8 (#626). dryRun is sent at most once: a repeated one is 422 validation-failed (#607) |
| Idempotency | Idempotency-Key header required on writes; for 24 hours the same key and caller, with the same request, return the original ChangeRequest in its current state. The caller is the token's subject, and the key is stored under it (`change_requests.idempotency_sub`, unique with the key, migration 0008; a 0007 pod in release 1's window leaves it empty, docs/12): a service that sends `onBehalfOf` holds its own key, and the person it names cannot replay that request with the key (#592). Until release 2 (0009, #603) the requester's index stays beside the caller's for 0007 pods, so the person also gets 409 for that key on a request of their own while it is held. The same key with another request is 409 `idempotency-replay`; the expiry writes do not compare `justification`. `.../serviceaccounts/{sa}/tokens` reads no key: its answers are never kept (docs/01, "Operational safety"), so each call issues a new token (#24) |
| Optimistic concurrency | GET of a namespace returns an ETag: 16 hexadecimal characters of a SHA-256 over the `.yaml` files directly in the namespace's Git folder, or `0` for a folder with no such file (`folder_etag`, `cmapi/src/cmapi/core/pipeline.py:100-113`). It hashes the folder's `plan_hash` (each path and its content, an empty file written as `<deleted>`). A folder where a file holds exactly `<deleted>` or a NUL is hashed from its files as JSON instead, so every change of those files changes the tag (#584). The caller treats it as opaque (RFC 9110, section 8.8.3). It is in the `ETag` header and the `etag` field of the body. Namespace PATCH and DELETE, and the POSTs `expiration:extend`, `expiration:set` and `expiration:makePermanent`, need If-Match, and the OpenAPI document marks it required on these five (#586). For a new plan, a namespace missing from Git is 404 first. Then a missing If-Match is 428, and `If-Match: *` is 428 too: cmapi refuses it on purpose, where RFC 9110, section 13.1.1 lets it match any resource that exists, because it proves no read (RFC 6585, section 3; #571). A namespace create takes no If-Match. A list of tags passes when one of them is the current ETag; otherwise 412 with the current `etag`. Send the list in one comma-separated If-Match field: the front door's nginx answers 400 to a second If-Match line (#582). One strong tag sent without its quotes is still read as that tag. A weak tag (`W/"..."`) never matches, as RFC 9110, section 13.1.1 requires: If-Match uses the strong comparison (`check_if_match`, `cmapi/src/cmapi/core/pipeline.py:136-146`; the list is read by `if_match_tags`, `cmapi/src/cmapi/core/etag.py:88-100`). An Idempotency-Key replay of one of these five writes still needs If-Match and refuses `*`, and returns the original request in its current state without comparing the tag |
| One open change per object | A second write to an object with an open request returns 409 with a link to it |
| Patch format | application/merge-patch+json; null removes a key |

**Errors.** RFC 9457 problem details (application/problem+json): `type`, `title`, `status`, `detail` and `code`, with `errors` and the fields of the problem type where it has them (`cmapi/src/cmapi/core/errors.py`, `Problem.body`). The ID of the request is the `X-Request-Id` header of the answer. A refusal of the router comes before cmapi knows a cluster or a change request; an unknown path on an instance with the default type base answers:

```json
{
  "type": "https://cmapi.ephico2real.com/problems/not-found",
  "title": "not found",
  "status": 404,
  "detail": "No resource of this API has this path",
  "code": "not-found"
}
```

| Problem type | Status | When |
| --- | --- | --- |
| validation-failed | 422 | Schema, name or label rules fail. `errors` names at most 20 (#683). A body that the JSON decoder cannot read is this problem with `json_invalid`, with or without a token: one that does not parse, bytes that are not Unicode text, nesting deeper than the decoder goes, or an integer longer than 4300 digits (#646). The decoder reads UTF-16 and UTF-32 too, which RFC 8259 allows a parser (section 9); a client sends UTF-8 (section 8.1). Also a request with U+0000 in its path, query or body, which PostgreSQL cannot store (#653); a body with a surrogate code point (U+D800 to U+DFFF) in any string or key, escaped as `\ud800` or sent as the bytes ED A0 80, which is not a Unicode character (RFC 7493, section 2.1): one error with the code `string_surrogate` for each place, the first 20 in document order, its `field` the place in the body, a key's place ending in `[key]`, at any depth that the decoder reads (#353). A path or a query cannot carry one: the server decodes each with U+FFFD for bytes that are not UTF-8; a quantity of 1e1000000 or more (#648); and an expiry later than 9999-12-31 less the grace period (#653) |
| content-too-large | 413 | The request content is larger than instance.yaml `http.maxRequestBodyBytes` (default 1 MiB): refused before it is read when `Content-Length` says so, else at the limit as it arrives (chunked). `maxBytes` gives the limit. Any request can get it; the document declares it on each operation that takes a body (#683) |
| rate-limited | 429 | The caller's bucket of the call's class (read, write, place, suggest, export) is empty, or the team's bucket when a write opens a request for it (docs/01, "Operational safety"; instance.yaml `http.rateLimits`, docs/18). `Retry-After` and `retryAfter` give the whole seconds until a token. Checked after the token and before the permission, the parameters and the body. Declared on each operation that takes a token, whose `x-cmapi-rate-limit` names the class (#689) |
| bad-request | 400 | FastAPI or Starlette refused the request itself before a route read it, for example a form with too many fields; `detail` is the framework's (#646) |
| policy-violation | 422 | Allowlist, subject rule, reserved prefix, limits below requests |
| capacity-exceeded | 422 | The change raises CPU or memory, and the cluster's commitment of that resource would exceed its limit |
| unauthenticated | 401 | No or invalid token |
| environment-forbidden | 403 | A role grants the permission, but only in other environments (environments in authz-roles.yaml) |
| forbidden | 403 | No Keycloak role the caller holds grants the route's permission |
| idp-unavailable | 503 | Keycloak signing keys unreachable and no cached key matches; Retry-After set |
| operations-engine-unavailable | 503 | The configured operations engine (Argo Workflows or Tekton) is unreachable; the request path is unaffected. Built (#26): this build has no Argo Workflows or Tekton adapter, so an instance whose integrations.yaml names one answers it to every `POST /api/v1/operations`, and the reads still answer |
| cluster-not-writable | 422 | The cluster is imported but has no clusters.yaml policy entry yet; reads work |
| plugin-disabled | 422 | plugins.yaml disables the plugin in the cluster's environment on this instance; the body carries plugin and environment, and reads work |
| environment-not-served | 422 | The environment is not in this instance's allowedEnvironments; the body carries instanceUrl and portalUrl of the instance that serves it |
| capacity-service-unavailable | 503 | cmapi-capacity cannot be reached or its circuit is open; Retry-After set. Placement and creates are unaffected |
| cluster-not-found | 404 | clusterId not in the registry |
| object-not-found | 404 | Live object missing |
| not-found | 404 | No route and no file of the instance has the path, under `/static` too: the router's own 404, before any route runs (#644) |
| method-not-allowed | 405 | The path does not take the method. `Allow` lists every method of the path, also on a HEAD, which has no content (#634, #644) |
| change-pending | 409 | An open request already targets this object |
| folder-not-yaml | 409 | A manifest of the namespace's folder does not parse as YAML (#680), or holds a value that Kubernetes tooling cannot read as cmapi does (#1048: `!!binary`, `!!set`, `!!omap`, `!!pairs`, also merged; `.nan`, `.inf`; a null or float key, an integer key past 64 bits, two keys with one JSON name; an explicit tag go-yaml refuses; a recursive alias; an escape that names no character); `paths` names each one and `detail` says where the parser stopped, never the file's text. Nothing is planned |
| folder-quota-unreadable | 409 | The current Git folder holds a ResourceQuota that cmapi cannot size (#1211). `detail` names the file, quota and key, or `spec.hard` if it is not a mapping. `paths` lists the file. Correct it in Git and read the namespace again for its new ETag |
| namespace-not-adoptable | 409 | `POST .../namespaces/{ns}:adopt`: the namespace is not a candidate for adoption (story #26, the adoption design's D1); `rule` says why: `not-labelled`, `managed`, `tracked-elsewhere` (with `application`), `excluded` or `terminating`. Nothing is planned |
| several-resource-quotas | 409 | The namespace's folder holds several ResourceQuotas, and the change sends `quota` or moves the tier (or, when none of them is cmapi's `<ns>-quota`, sends `limitRange`) without naming the object it changes (the adoption design's D9, #250); `resourceQuotas` names them. A change of labels, annotations or the expiry keeps them |
| precondition-required / failed | 428 / 412 | Missing If-Match, or `If-Match: *` (428); no strong tag it lists is the current ETag (412). A conditional read answers 412 too, in the order of RFC 9110, section 13.2.2: an If-Match that is not `*` and lists no strong tag equal to the answer's ETag, and, on a file under `/static/swagger` or `/static/redoc`, an If-Unmodified-Since earlier than its Last-Modified (`not_modified`, `cmapi/src/cmapi/core/etag.py`; #590, #604, #619) |
| cluster-unreachable | 503 | Cluster API down; Retry-After set |
| overloaded | 503 | The API pod is answering as many requests under `/api/` as it takes at once (`CMAPI_MAX_CONCURRENT_REQUESTS`, docs/18, "The API's capacity"), so this one is refused at once instead of waiting in line (#1126). `Retry-After` and `retryAfter` are 1. Nothing was done. Checked before the token, so any request can get it, and the document declares it on every operation under `/api/` (docs/01, "One format for every operation", S7: every status an operation can return). The front door sends an idempotent request that got it to another pod once (`proxy_next_upstream`) |
| namespace-not-managed | 422 | `POST .../serviceaccounts/{sa}/tokens` (#24): the namespace is on the cluster and not labelled `cmapi.net/managed=true` |
| serviceaccount-not-managed | 422 | `POST .../serviceaccounts/{sa}/tokens` (#24): the namespace's folder in Git does not declare the ServiceAccount, so cmapi does not manage it, though it may be on the cluster |
| token-issuer-not-imported | 422 | `POST .../serviceaccounts/{sa}/tokens` (#24): the hub holds no single token-issuer import for the cluster with a token of `cmapi-system/cmapi-issuer` (see "The token issuer") |
| token-issuer-not-bound | 422 | `POST .../serviceaccounts/{sa}/tokens` (#24): the live Namespace's annotation `cmapi.net/token-serviceaccounts` does not list the ServiceAccount (a namespace delivered before #24, or a ServiceAccount whose delivery has not arrived; the namespace's next change delivers the list), or the cluster answered the issuer's TokenRequest 403 (check the namespace's RoleBinding `cmapi-issuer` and the baseline's policy) |
| token-issuer-unavailable | 503 | `POST .../serviceaccounts/{sa}/tokens` (#24): the cluster refused the issuer's credential (401, or a status other than 403 and 404), its answer held no token, expiry or audience, it granted an expiry outside the request (after now, at most the seconds asked for plus 60 s of clock skew), the cluster is read with `insecure: "true"` (issuance needs verified TLS), or the hub's issuer import could not be read; Retry-After set. The detail names the status only |
| git-unavailable | 502 | Git host error; the request row is marked failed |
| internal-error | 500 | An exception that no handler takes, a ValueError too: a refusal of the request is a Problem where it is decided, and a ValueError that escapes a route is the service's fault (#648). The answer has no text of the exception; the log line `unhandled` has it, with the X-Request-Id of the answer, the route and the exception's class (`error_type`). The answer has the CORS headers, so the portal shows the problem and not a network error. A refusal of FastAPI or Starlette that is the service's fault is this problem too, with the log line `framework_refusal`, which names the status and the cause: a file under `/static` that the process cannot read (Starlette's 401), a body that could not be read for a reason other than its JSON, or any status other than 400, 404 and 405. A client that goes away while it sends the body gets no answer (#646) |

**Problem type URIs.** The type of a problem is a base and the code of the problem. The base is problems.typeBase in instance.yaml, and its default is https://cmapi.ephico2real.com/problems/. An organisation uses one base for all its instances, because the type is the identifier that a client compares (RFC 9457, section 3.1.1). Each instance serves GET /problems and GET /problems/{code} as HTML, with no token: the type, the title, the status, an example and what the caller does. So the type resolves when the host of the base points at an instance. On CRC the base is the Route of the API.

**Browser origins (CORS).** The portal and the API have one origin, through the front door of the instance (nginx, #226), so the portal's calls need no CORS header, and CORS is off. An origin of another host can be listed on purpose in cors.allowedOrigins of instance.yaml, for example a developer's portal on localhost. Then the API sends CORS headers for that exact list only, with no wildcard and no credentials: the API reads no cookie. A value that is not an exact origin stops the start of cmapi. core/cors.py holds the policy, and the decision, with its sources, is in docs/15, "The portal's origin and the API".

**Endpoint catalog.** Paths are relative to /api/v1/clusters/{clusterId} unless they start with /api/v1.

| Plugin | Endpoints | Mode |
| --- | --- | --- |
| core | GET /api/v1/clusters, GET /, GET /health | Read |
| core | POST /api/v1/clusters/{id}:probe | Read one cluster with its held credential (`operations:run`) |
| core | GET /api/v1/requests/{id}, /events, GET /api/v1/requests?clusterId&status&requestedBy, POST /api/v1/requests/{id}:cancel, :approve, :reject, :retry, :revert; GET /api/v1/requests?status=pending\_approval&approver=me | Database |
| core | GET /api/v1/me; GET /api/v1/admin/plugins; POST /api/v1/admin/reload; POST /api/v1/admin/clusters:propose; POST /api/v1/webhooks/git; POST /api/v1/webhooks/argocd; POST, GET /api/v1/operations, GET /api/v1/operations/{id}, POST /api/v1/operations/{id}:cancel; GET /api/v1/admin/integrations. Built: webhooks/git (#783), the operations routes, admin/reload and webhooks/argocd (#26; `routers/admin.py`, `core/reload.py`, `core/argocd_webhook.py`). Not built: admin/clusters:propose (#761) | API |
| namespaces | GET /namespaces, GET, POST, PATCH, DELETE /namespaces/{ns} | Read live; write Git |
| metadata | GET, PATCH, PUT /namespaces/{ns}/metadata; GET, PATCH, PUT /namespaces/{ns}/serviceaccounts/{sa}/metadata | Write Git |
| quotas | GET, PUT, PATCH /namespaces/{ns}/quota; GET /api/v1/quotas?q=&env=&clusterId=&team=&tier=&verdict=&state=&sort=name\|used\|severity&limit=50&cursor=&startsWith= (one page of namespaces in scope: hard and used for requests.cpu, requests.memory and pods, tier, verdict; with total, cursors, attention counts and letter counts. A namespace that cmapi cannot fully read never fails the list: its row says what in `problems`, `quantity-unreadable` for a quantity that does not parse or is above 2⁶³−1, which `used` leaves out, or the tier's refusal, such as `tier-unknown` for a retired tier, which is then not tier-outdated; the other rows are unchanged, #1159, #1167); GET /api/v1/quotas:suggest?q= (up to 10 type-ahead matches; a retired tier is no refusal, as in the list); GET /api/v1/quotas:export?format=csv (every matching row) | Read live; write Git |
| limitranges | GET, PUT, PATCH /namespaces/{ns}/limitrange | Read live; write Git |
| expiration | GET /namespaces/{ns}/expiration, POST .../expiration:extend, POST .../expiration:makePermanent, POST .../expiration:set, GET /api/v1/expirations?state=expiring\|grace\|pending\_delete\|permanent&within=14d (paged); refused in prod | Read live; write Git |
| serviceaccounts | GET, POST /namespaces/{ns}/serviceaccounts, GET, DELETE .../{sa}; each listed ServiceAccount carries its grants and SCC grants; built, story #23 | Read live; write Git |
| sa-grants | GET, POST /namespaces/{ns}/serviceaccounts/{sa}/grants, DELETE .../grants/{grant}: a RoleBinding in the ServiceAccount's namespace to a Role of it or to an allowlisted ClusterRole (`view`, `edit`, `admin` by default; `admin` one more approval), never a ClusterRoleBinding (the owner, 2026-12-02); built, story #23 | Read live; write Git |
| scc-grants | GET, POST /namespaces/{ns}/serviceaccounts/{sa}/scc, DELETE .../scc/{scc}: a RoleBinding in the ServiceAccount's namespace to `system:openshift:scc:<scc>` for an allowlisted SCC (`nonroot-v2`, `anyuid` by default; `anyuid` one more approval); built, story #23 | Read live; write Git |
| sa-tokens | POST /namespaces/{ns}/serviceaccounts/{sa}/tokens. Built (#24) | Direct (TokenRequest), by the token issuer |
| directory | GET /directory/users?q=, GET /directory/users/{username} | Read (DirectoryProvider: Keycloak admin API, cached 15 min); employee ID returned to cmapi-operator and above only |
| tiers | GET /tiers, GET /tiers/{tier}, GET /tiers/{tier}/namespaces | Read (config/tiers.yaml through core/tiers.py); re-rendering is the tiers-rerender operation. Built (#26): `cmapi/src/cmapi/plugins/tiers/__init__.py` |
| rbac-read | GET /namespaces/{ns}/roles, /rolebindings; GET /clusterroles, /clusterrolebindings; GET /sccs | Read live |
| identity-read | GET /users, /users/{name}, /users/{name}/bindings; GET /groups, /groups/{name}, /groups/{name}/bindings | Read live |
| capacity | GET /capacity, /capacity/history, /namespaces/{ns}/usage, /namespaces/{ns}/analysis, /analysis/namespaces; POST /capacity/snapshots:run, /analysis/sweeps:run (gateway to cmapi-capacity); POST /capacity:check and /api/v1/capacity:place stay in the API | Read Thanos |
| sync | GET /sync (ArgoCD Application), GET /namespaces/{ns}/drift (Git vs live); the policies plugin adds GET /api/v1/policies, /policies/results and /policies/rejections from Kyverno policy reports | Read live + Git |
| reports | GET /api/v1/reports/namespaces?createdSince=30d, /api/v1/reports/quota-efficiency, /api/v1/reports/unmanaged-namespaces, /api/v1/reports/kpis?month= (the monthly KPI export). Built (story #27, `reports:read`): docs/reviews/2026-12-02-rep/README.md | Database + capacity schema + watch caches |

The adoption plugin adds GET /adoption/candidates, GET /adoption/skipped, POST /namespaces/{ns}:adopt and POST /adoption:scan under the cluster path, and GET /api/v1/reports/unmanaged-namespaces; details are in Adoption plugin.

## Authentication and authorization

Keycloak is the only identity provider cmapi trusts. LDAP users and groups federate into one Keycloak realm, every caller (portal, CLI, Swagger UI, pipelines) presents a Keycloak-signed JWT, and cmapi verifies it locally against the realm's published keys.

Authorization has two halves. Keycloak client roles decide what a caller may do; a scope file in Git decides where (clusters, environments, namespaces). cmapi stores no passwords and mints no tokens: the hashed automation tokens and the /admin/tokens endpoints from the earlier design are replaced by Keycloak service-account clients.

![cmapi authentication · LDAP, Keycloak, callers, four checks](diagrams/v2-authentication.png)

*cmapi authentication: LDAP, Keycloak, callers, four checks.*

Every caller gets its token from Keycloak and sends it on each call; cmapi verifies it offline, checks the role and, for a role limited to some environments, the target's environment before the write pipeline runs.

**How it works at runtime.** A person signs in once per session; after that every call carries a short-lived token that cmapi checks without contacting Keycloak.

1. **Sign-in.** The portal redirects to Keycloak (Authorization Code + PKCE). Keycloak checks the password by binding to LDAP as that user, imports the user on first login, and reads their app-cmapi-rbac-\* group memberships from LDAP.
2. **Token.** Keycloak returns a 5-minute access token and a refresh token. The access token carries the user's ID, username, email, cmapi groups and effective cmapi roles, composite roles already expanded.
3. **Call.** The portal sends the token as Authorization: Bearer. cmapi verifies the signature with its cached copy of the realm keys, builds the Principal, checks the route's permission, and checks the role's environments in pipeline step 2.
4. **Refresh.** About every 5 minutes the portal swaps the refresh token for a new access token. Keycloak rebuilds it from current memberships, so a person removed from an LDAP group loses the role at the next refresh, and a disabled account cannot refresh at all.
5. **Pipelines and the CLI.** Pipelines run the client-credentials flow on each job, with no LDAP involved. cmapi login runs the device flow: it prints a code, the person approves it in a browser, and the CLI keeps an offline refresh token in the OS keychain, good for 30 days idle and 90 days total. Not built: `cmapi login` (#892; `cmapi-sdk/README.md`).

How fast a removal takes effect depends on Keycloak's user cache as well as the token lifetime. Set the LDAP provider's cache policy to MAX\_LIFESPAN with 15 minutes, so a removed membership reaches tokens within 15 minutes plus one refresh.

A decoded access token for a person who requests for payments and approves prod:

```json
{
  "iss": "https://sso.ephico2real.com/realms/ephico2real",
  "aud": "cmapi-prod",
  "azp": "cmapi-portal",
  "sub": "6f1c2a9e-4b7d-4e21-9c3a-0d8e5b7f2a14",
  "preferred_username": "ola",
  "email": "ola@ephico2real.com",
  "groups": ["/cmapi/app-cmapi-rbac-requester", "/cmapi/app-cmapi-rbac-approver-prod"],
  "resource_access": {"cmapi-prod": {"roles": ["cmapi-requester", "cmapi-approver", "cmapi-viewer"]}},
  "iat": 1793725500,
  "exp": 1793725800
}
```

With these roles, Ola can ask for any namespace name on any cluster the prod instance serves (cmapi-requester) and approve prod requests where app-cmapi-rbac-approver-prod is an approving group (cmapi-approver). Nothing ties her to a team or a name prefix; the approval rules decide what needs approval.

![Keycloak at runtime · sign-in, call, refresh](diagrams/v2-keycloak-runtime.png)

*Keycloak at runtime: sign-in, call, refresh.*

Keycloak and LDAP are involved only at sign-in and refresh; the call itself (steps 5 to 7) never leaves cmapi.

**Sessions and token lifetimes.** cmapi keeps no session: every call stands alone on its token. What people feel as a session is how long a client can keep getting fresh 5-minute tokens without signing in again, and Keycloak controls that. Sessions are long; access tokens stay short. Every refresh rebuilds the roles from current LDAP groups, so long sessions do not slow down revocation.

| Caller | Signs in again after | Mechanism |
| --- | --- | --- |
| Portal | 8 hours idle or 12 hours total (one working day) | SSO session; silent refresh every \~5 minutes |
| Portal with Remember me ticked | 7 days idle or 30 days total | Remember-me SSO session, opt-in on the login page |
| CLI (cmapi login) | 30 days idle or 90 days total | Offline token (scope offline\_access) kept in the OS keychain; every use resets the idle clock |
| Swagger UI | 1 hour idle or 8 hours total | Client session override on cmapi-docs |
| Pipelines | No session | New client-credentials token per job |

Access tokens stay at 5 minutes for every caller. That bounds how long a removed or disabled user keeps access, because cmapi verifies tokens offline and cannot revoke one mid-flight.

**Persistence.** Keycloak 26 stores user sessions in its database by default, so sessions survive Keycloak restarts and upgrades; offline sessions were always stored there ([Keycloak blog](https://www.keycloak.org/2024/12/storing-sessions-in-kc26)). A Keycloak or cmapi rollout does not sign anyone out.

**Refresh-token rotation.** Revoke Refresh Token is on with zero reuse: each refresh returns a new refresh token and invalidates the old one, so a stolen refresh token stops working after one use by either party. The portal refreshes from one place shared by all its tabs, and the CLI saves the new refresh token after every refresh.

**What ends a session early.** Signing out of the portal; cmapi logout, which revokes the offline token; an admin signing the user out in Keycloak; or the LDAP account being disabled or removed, which makes the next refresh fail.

```yaml
# cmapi-sso/realm/ephico2real.yaml (keycloak-config-cli), session settings
realm: ephico2real
accessTokenLifespan: 300                     # 5 minutes, every client
ssoSessionIdleTimeout: 28800                 # 8 hours
ssoSessionMaxLifespan: 43200                 # 12 hours
rememberMe: true
ssoSessionIdleTimeoutRememberMe: 604800      # 7 days
ssoSessionMaxLifespanRememberMe: 2592000     # 30 days
offlineSessionIdleTimeout: 2592000           # 30 days
offlineSessionMaxLifespanEnabled: true
offlineSessionMaxLifespan: 7776000           # 90 days
revokeRefreshToken: true
refreshTokenMaxReuse: 0
clients:
  - clientId: cmapi-docs
    attributes:
      client.session.idle.timeout: "3600"    # 1 hour
      client.session.max.lifespan: "28800"   # 8 hours
  - clientId: cmapi-cli
    optionalClientScopes: [offline_access]
    attributes:
      oauth2.device.authorization.grant.enabled: "true"
```

To lengthen sessions later, change these numbers; nothing in cmapi changes. Do not lengthen the access token instead: that would delay revocation by the same amount.

**Keycloak deployment.** Red Hat build of Keycloak, installed by the Keycloak Operator on the hub cluster in namespace cmapi-sso: 2 instances, an external PostgreSQL, Route sso.ephico2real.com. Realm ephico2real; issuer https://sso.ephico2real.com/realms/ephico2real. If a corporate Keycloak or RH SSO already runs, use a dedicated realm there instead of a new instance.

**LDAP user federation.** One LDAP provider in read-only mode. Keycloak never writes to the directory and stores no password hashes; logins bind against LDAP.

| Setting | OpenLDAP / IdM value | Active Directory value | Why |
| --- | --- | --- | --- |
| Connection URL | ldaps://ldap.ephico2real.com:636 | ldaps://ad.ephico2real.com:636 | LDAPS only; the directory CA goes in the Keycloak truststore |
| Bind DN | cn=svc-keycloak,ou=service-accounts,dc=ephico2real,dc=com | CN=svc-keycloak,OU=Service Accounts,DC=ephico2real,DC=com | Read-only directory account; password in a Secret |
| Users DN | ou=people,dc=ephico2real,dc=com | OU=People,DC=ephico2real,DC=com |  |
| Edit mode | READ\_ONLY | READ\_ONLY | The directory stays the source of truth |
| Username and RDN attribute | uid | sAMAccountName (username), cn (RDN) | Becomes preferred\_username in the token |
| UUID attribute | entryUUID | objectGUID | Keeps the Keycloak user linked to the same entry across renames |
| User object classes | inetOrgPerson, organizationalPerson | person, organizationalPerson, user |  |
| Import users | On | On | Needed for group and role mappings |
| Sync periods | changed users 900 s, full 86400 s | changed users 900 s, full 86400 s | With cache policy MAX\_LIFESPAN at 15 minutes, a removed membership reaches tokens within 15 minutes plus one refresh |
| Connection pooling | On | On |  |

**Group import.** A group-ldap-mapper imports only groups whose name starts with app-cmapi-rbac- (LDAP filter (cn=app-cmapi-rbac-\*)), read-only, membership attribute member (DN), under the Keycloak group path /cmapi. Importing only these keeps tokens small and keeps unrelated directory groups out of authorization. Each Keycloak group carries a client-role mapping, so adding a person to an LDAP group is the whole onboarding step.

**Clients.** One client per kind of caller, so each has only the flow it needs and its own redirect URIs.

| Client | Type | Flow | Used by |
| --- | --- | --- | --- |
| cmapi | Confidential, all login flows off | None (resource server) | Owns the client roles; the audience every token must carry |
| cmapi-portal | Public | Authorization Code + PKCE | Namespace portal; redirect https://portal.ephico2real.com/\* |
| cmapi-docs | Public | Authorization Code + PKCE | Swagger UI; redirect https://cmapi.ephico2real.com/docs/oauth2-redirect |
| cmapi-cli | Public | Device Authorization Grant | Generated CLI: cmapi login |
| svc-{team}-{purpose} | Confidential, service account on, standard flow off | Client Credentials | One per pipeline or automation |

A client scope cmapi-audience holds an Audience mapper (aud: cmapi-\<instance>; each instance, nonprod, staging and prod, has its own resource, portal and docs clients, so a token for one is refused by the others), a Group Membership mapper (claim groups, full path) and the default client-roles mapper (resource\_access.cmapi.roles). It is a default scope only on the clients above, so a token minted for another app in the realm is refused by cmapi. Access tokens live 5 minutes; session lengths per caller are under Sessions and token lifetimes below. Service accounts get no refresh token and simply request a new access token.

**Roles and permissions.** Keycloak holds six client roles on cmapi. cmapi maps each role to fine-grained permissions in core/authz.py, and every route declares the one permission it needs.

| Role | Adds these permissions | Includes | Typical LDAP group |
| --- | --- | --- | --- |
| cmapi-viewer | clusters:read, objects:read, capacity:read, requests:read | — | app-cmapi-rbac-viewer |
| cmapi-requester | namespaces:write, quotas:write, serviceaccounts:write, serviceaccounts:token, grants:write, requests:cancel (own requests) | viewer | app-cmapi-rbac-requester |
| cmapi-approver | requests:approve | viewer | app-cmapi-rbac-approver-prod, app-cmapi-rbac-approver-platform |
| cmapi-operator | requests:retry, requests:cancel (any request), adoption:write, reports:read | requester | app-cmapi-rbac-operator |
| cmapi-admin | config:write, clusters:onboard, admin:reload | operator | app-cmapi-rbac-admin |
| cmapi-auditor | events:read, audit:export | viewer | app-cmapi-rbac-auditor |

Approver deliberately does not include requester. One person can hold both through two groups, and the self-approval rule still excludes them on their own requests.

**Role policy.** What a caller may do comes only from the Keycloak client roles in its token, on the instance's own client (cmapi-nonprod, cmapi-staging, cmapi-prod). Keycloak decides who holds a role: a person directly or through a group the role is assigned to, or a service-account client such as cmapi-automation. cmapi maps each role to permissions and, optionally, to some of the environments the instance serves. There is no team or namespace-name scope: anyone holding namespaces:create may ask for any valid name that is not reserved. Retired with this model: scope bindings and config/authz-scopes.yaml (a cluster list, namespace patterns and a team per caller), cluster-scope-forbidden, team\_not\_bound, mustMatchBinding and teams\_for().

The mapping lives in config/authz-roles.yaml, one per instance, versioned in Git and mounted from a ConfigMap, so a change is a reviewed PR. A built-in role not listed keeps its built-in permissions in every served environment. An entry may replace a role's permissions (permissions), add another role's (inherits) or limit the role to some environments (environments); an unknown permission, an inheritance cycle or an environment the instance does not serve fails the config load. The environment checked is the one the planner resolves for the target (the namespace's env, else the cluster's registry environment).

```yaml
# config/authz-roles.yaml (nonprod)
roles:
  cmapi-viewer: {}          # clusters:read, objects:read, capacity:read, requests:read
  cmapi-onboarding: {}      # viewer + namespaces:create, requests:cancel; create only (people)
  cmapi-automation: {}      # the bot role: the same permissions as onboarding, for automation clients only
  cmapi-requester: {}       # onboarding + namespaces:write, quotas:write, serviceaccounts:write, serviceaccounts:token, grants:write
  cmapi-approver: {}        # viewer + requests:approve, requests:reject
  cmapi-operator: {}        # requester + requests:retry, adoption:write, reports:read, operations:run
  cmapi-admin: {}           # operator + config:write, clusters:onboard, admin:reload, approvals:pause
  cmapi-auditor: {}         # viewer + events:read, audit:export
  cmapi-approval-relay: {}  # requests:read, approvals:relay (email, ServiceNow and chat channels)
  cmapi-bot-rnd:            # a role you add in Keycloak: a pipeline limited to rnd
    inherits: [cmapi-requester]
    environments: [rnd]
  cmapi-quota-editor:       # may change quotas but not create namespaces
    permissions: [clusters:read, objects:read, capacity:read, requests:read, quotas:write, requests:cancel]
```

Cluster-scoped reads (ClusterRoles, ClusterRoleBindings, SCCs, users, groups) need objects:read. List endpoints return only the items in environments where the caller's roles grant the read, rather than failing.

**Token verification.** core/auth.py checks every bearer token locally, with no call to Keycloak per request. It checks the RS256 signature against the realm JWKS (cached 10 minutes, refetched once on an unknown kid, so key rotation needs no restart), plus iss, aud = cmapi, and exp/nbf with 30 s leeway. The algorithm list is pinned, so none and HS256 tokens are refused. The 5-minute token lifetime bounds how long a disabled user keeps access.

```python
# cmapi/core/auth.py  (PyJWT >= 2.8, pydantic-settings)
from functools import lru_cache
from typing import Literal

import jwt
from fastapi import Depends
from fastapi.security import OAuth2AuthorizationCodeBearer
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict

from cmapi.core.errors import Problem


class OIDCSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CMAPI_OIDC_")
    issuer: str = "https://sso.ephico2real.com/realms/ephico2real"
    audience: str = "cmapi-nonprod"   # per instance, from config/instance.yaml
    leeway_seconds: int = 30


@lru_cache
def settings() -> OIDCSettings:
    return OIDCSettings()


@lru_cache
def jwks() -> jwt.PyJWKClient:
    return jwt.PyJWKClient(f"{settings().issuer}/protocol/openid-connect/certs",
                           cache_keys=True, lifespan=600, timeout=5)   # wrapped: if a refresh fails, the last good JWKS (persisted) keeps verifying


# Reads the Authorization: Bearer header for every caller; also drives Swagger's Authorize button
oauth2 = OAuth2AuthorizationCodeBearer(
    authorizationUrl=f"{settings().issuer}/protocol/openid-connect/auth",
    tokenUrl=f"{settings().issuer}/protocol/openid-connect/token",
    auto_error=False,
)


class Principal(BaseModel):
    sub: str                      # Keycloak user ID, stable across LDAP renames
    username: str                 # preferred_username, or the client ID for a service account
    email: str | None
    kind: Literal["user", "service"]
    client_id: str                # azp: cmapi-portal, cmapi-cli, svc-...
    roles: frozenset[str]
    groups: frozenset[str]


def authenticate(token: str | None = Depends(oauth2)) -> Principal:
    if not token:
        raise Problem.unauthenticated("Bearer token required")
    s = settings()
    try:
        key = jwks().get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=["RS256"],
                            audience=s.audience, issuer=s.issuer, leeway=s.leeway_seconds,
                            options={"require": ["exp", "iat", "iss", "aud", "sub"]})
    except jwt.PyJWKClientConnectionError as exc:
        raise Problem.idp_unavailable("Cannot fetch Keycloak signing keys") from exc
    except jwt.PyJWTError as exc:
        raise Problem.unauthenticated("Invalid or expired token") from exc

    username = claims.get("preferred_username", claims["sub"])
    service = username.startswith("service-account-")
    return Principal(
        sub=claims["sub"],
        username=username.removeprefix("service-account-"),
        email=claims.get("email"),
        kind="service" if service else "user",
        client_id=claims.get("azp", ""),
        roles=frozenset(claims.get("resource_access", {}).get(s.audience, {}).get("roles", [])),
        groups=frozenset(claims.get("groups", [])),
    )
```

**Authorization.** RolePolicy.require() guards the route by permission; for a role limited to some environments it runs again as pipeline step 2, once the planner has resolved the target's environment. At create, core/naming.py then checks the name (DNS-1123, not reserved, not an unmanaged namespace on the cluster).

```python
# cmapi/core/authz.py (reference code: examples/src/cmapi/core/authz.py)
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity

_VIEW = {"clusters:read", "objects:read", "capacity:read", "requests:read"}
# namespaces:create asks for a new namespace; namespaces:write changes or deletes one
_ONBOARD = _VIEW | {"namespaces:create", "requests:cancel"}
_REQUEST = _ONBOARD | {"namespaces:write", "quotas:write", "serviceaccounts:write", "grants:write", "serviceaccounts:token"}
_OPERATE = _REQUEST | {"requests:retry", "adoption:write", "reports:read", "operations:run"}

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "cmapi-viewer": frozenset(_VIEW),
    "cmapi-onboarding": frozenset(_ONBOARD),        # create only: people
    "cmapi-automation": frozenset(_ONBOARD),        # the bot role: automation clients only
    "cmapi-requester": frozenset(_REQUEST),
    "cmapi-approver": frozenset(_VIEW | {"requests:approve", "requests:reject"}),
    "cmapi-operator": frozenset(_OPERATE),
    "cmapi-admin": frozenset(_OPERATE | {"config:write", "clusters:onboard", "admin:reload",
                                         "approvals:pause"}),
    "cmapi-auditor": frozenset(_VIEW | {"events:read", "audit:export"}),
    "cmapi-approval-relay": frozenset({"requests:read", "approvals:relay"}),   # ServiceNow and similar
}


class RolePolicy:
    """authz-roles.yaml: role -> permissions (replace), inherits (add), environments (limit)."""

    def __init__(self, raw: dict | None, served: set[str]): ...   # unknown permission, cycle or
                                                                   # unserved environment: load fails
    def permissions(self, who: Identity, env: str | None = None) -> frozenset[str]:
        return frozenset().union(*(g.permissions for g in self.held(who) if g.covers(env)))

    def require(self, who: Identity, permission: str, env: str | None = None) -> None:
        if self.allowed(who, permission, env):
            return
        if env is not None and self.allowed(who, permission):
            raise Problem.forbidden(f"Your roles grant {permission} only in "
                                    f"{sorted(self.environments(who, permission))}",
                                    code="environment-forbidden")
        raise Problem.forbidden(f"Missing permission {permission}")
```

A route then reads: `caller: Principal = Depends(require("namespaces:write"))`. Swagger UI logs in through Keycloak with `FastAPI(swagger_ui_init_oauth={"clientId": "cmapi-docs", "usePkceWithAuthorizationCodeGrant": True, "scopes": "openid"})`.

**GET /api/v1/me.** Returns the caller's username, kind, client, roles, and access: each role with its permissions and environments, and the expanded permissions. The portal uses it to show only the actions a person can take, and it is the first thing to check when someone reports a 403.

**Errors.** 401 unauthenticated now carries `WWW-Authenticate: Bearer error="invalid_token"`. Two problem types are new: forbidden (403, no held role grants the permission) and idp-unavailable (503, JWKS unreachable and no cached key matches). environment-forbidden (403) means a role grants the permission, but only in other environments; cluster-scope-forbidden is retired with the scope bindings.

**What gets recorded.** Requests and approvals are keyed to the Keycloak sub, not to a username or email that can change. The subjects are stored as `varchar(100)`: `change_requests.requester_sub` (the person), `change_requests.idempotency_sub` (the caller that sent the Idempotency-Key, #592), and `approvals.approver_sub`. `requester_kind` is `user` or `service` (`varchar(8)`, check `ck_cr_requester_kind`), and `requester_client` is the token's `azp` (`varchar(100)`). Migration 0008 moves the existing keys to their callers before it adds the caller's unique index `uq_cr_idempotency_caller`. Until 0009 (#603) it keeps the requester's `uq_cr_idempotency`. The schema comes only from the migrations: `cmapi-migrate` applies them, and docs/16 lists the tables. To read the installed definition of an index:

```sql
SELECT pg_get_indexdef('uq_cr_idempotency_caller'::regclass), pg_get_indexdef('uq_cr_idempotency'::regclass);
```

The cmapi.net/requested-by annotation keeps the email (the client ID for a service account), and the cmapi.net/requested-by-user label keeps preferred\_username or the client ID. Tokens are never logged; structlog records sub, username, client and kind.

**Approvals and Git identity.** The approving groups in approval-rules.yaml become Keycloak group paths (/cmapi/app-cmapi-rbac-approver-prod, /cmapi/app-cmapi-rbac-approver-platform). Superseded: approvers act through POST /requests/{id}:approve with their own Keycloak token, so no Git username is mapped. The CI cmapi check calls GET /api/v1/requests/{id}/approval-status as svc-cmapi-ci only to confirm the request is approved and the PR head matches the plan hash. The text that follows described the earlier model: cmapi maps each PR reviewer's Git username to a Keycloak user, then checks group, approver role, binding scope and self-approval by sub. That mapping only works if the Git host signs in through the same realm (or the same LDAP), so Git usernames equal preferred\_username. A reviewer with no Keycloak match does not count.

**Automation clients.** Each pipeline gets its own confidential client svc-{team}-{purpose} with the service account on and every browser flow off. Its role is assigned to the service account directly; a role limited by environments in authz-roles.yaml (such as cmapi-bot-rnd) narrows where it may act. It may request in its own name, or name a person with onBehalfOf. `identity.clientOwners` in instance.yaml names the people who own each client, by username or by Keycloak group path. An owner of the client that filed a request cannot approve or reject it where the environment forbids self-approval. A client that sends onBehalfOf with no entry is allowed, and the start names it in a warning. Client authentication is a signed JWT where the CI system can sign one, otherwise a client secret rotated every 90 days from the CI secret store. New clients are added through the realm repository below, not self-service.

**Onboarding and automation accounts.** cmapi-onboarding is viewer plus namespaces:create and requests:cancel: it creates namespaces and follows its requests, and cannot change or delete a namespace. cmapi-requester is onboarding plus namespaces:write, quotas:write, serviceaccounts:write and grants:write. Onboarding goes to people (directly or through the group /cmapi/app-cmapi-rbac-onboarding) and is an ordinary role. cmapi-automation, the bot role, has the same permissions and goes only to the service account of an automation client such as cmapi-automation, which an AI agent or a script signs in as with the client credentials grant. No client takes the resource owner password grant (RFC 9700, section 2.4). instance.yaml sets two identity rules: automationRoles (default \[cmapi-automation\], the bot role), whose holders need no employee ID, may send onBehalfOf, and decide no request, and requireOnBehalfOf (default false), which, when true, makes service clients and automation accounts name a person again. Every request records automated, and approval rules get the facts automated and requesterClient, so agent requests can be routed differently; otherwise they follow the same rules, auto-approval included. Anyone holding namespaces:write may change or delete any managed namespace; approval rules still apply, and a delete still needs its approvals and an operator's prune confirmation.

**Namespace names.** With no name prefixes per team, the name itself is checked by core/naming.py: a DNS-1123 label of 2 to 63 characters (422 invalid-namespace-name); not reserved, either built in (default, openshift, openshift-\*, kube-\*, cmapi-system, cmapi-imports) or listed in instance.yaml namespaces.reservedPatterns, such as ocp-\* and kubernetes-\* (422 reserved-namespace); and at create, not a namespace already on the cluster without cmapi.net/managed (409 namespace-exists-unmanaged; adoption is the way in). A smoke name, `cmapi-smoke-*` or `*-cmapi-smoke-*`, is taken by cluster-onboard's smoke test alone (422 reserved-namespace for any other request, #765).

```bash
TOKEN=$(curl -s https://sso.ephico2real.com/realms/ephico2real/protocol/openid-connect/token \
  -d grant_type=client_credentials -d client_id=svc-payments-ci \
  -d client_secret="$CMAPI_CLIENT_SECRET" | jq -r .access_token)
```

People use `cmapi login`, which runs the device flow and caches the refresh token for the SSO session.

**Realm as code.** The realm, clients, client scopes, roles, group-to-role mappings and the LDAP provider live in cmapi-sso/realm/ephico2real.yaml. keycloak-config-cli applies them as an ArgoCD PostSync Job, so a rebuilt Keycloak converges from Git the same way the clusters do. The operator's KeycloakRealmImport is not used for this: it only creates a realm that does not exist yet and ignores later changes. The LDAP bind password and client secrets stay in Secrets, never in the realm file.

**Identity claims.** The requester's username and email come from standard claims; employee ID and middle name need three additions to the realm file. Keycloak 24 and later ignores user attributes that the User Profile does not declare, so the declaration is not optional. The admin client the directory module uses is read-only: realm-management roles view-users and query-users, nothing else.

```yaml
# cmapi-sso/realm/ephico2real.yaml (keycloak-config-cli), identity additions
components:
  org.keycloak.storage.ldap.mappers.LDAPStorageMapper:   # under the LDAP provider
    - name: employee-id
      providerId: user-attribute-ldap-mapper
      config:
        ldap.attribute: [employeeNumber]       # employeeID in Active Directory
        user.model.attribute: [employeeId]
        read.only: ["true"]
        always.read.value.from.ldap: ["true"]
    - name: middle-name
      providerId: user-attribute-ldap-mapper
      config:
        ldap.attribute: [middleName]
        user.model.attribute: [middleName]
        read.only: ["true"]
userProfile:                                    # declared, or Keycloak drops them
  attributes:
    - name: employeeId
      permissions: {view: [admin], edit: []}
    - name: middleName
      permissions: {view: [admin, user], edit: []}
clientScopes:
  - name: cmapi-identity
    protocol: openid-connect
    protocolMappers:
      - name: employee_id
        protocolMapper: oidc-usermodel-attribute-mapper
        config: {user.attribute: employeeId, claim.name: employee_id, access.token.claim: "true", id.token.claim: "false", jsonType.label: String}
      - name: middle_name
        protocolMapper: oidc-usermodel-attribute-mapper
        config: {user.attribute: middleName, claim.name: middle_name, access.token.claim: "true", id.token.claim: "true", jsonType.label: String}
# each instance client (cmapi-nonprod, cmapi-staging, cmapi-prod) lists cmapi-identity in defaultClientScopes
```

**The identity module.** cmapi talks to Keycloak through two pieces of cmapi-core and no separate service. core/auth.py verifies every token offline against the cached JWKS, as above. core/identity/ does the rest: claims.py turns the verified token into an Identity (username, email, first, middle and last name, employee ID); keycloak\_admin.py is the only code that calls the admin API, with client credentials as cmapi-directory; directory.py is the DirectoryProvider protocol with its 15-minute cache, kept when Keycloak is unreachable; checks.py resolves onBehalfOf and runs the email-domain and team-DL checks. A separate microservice would add a network hop and a second credential holder for a few cached lookups an hour, and token verification has to stay in-process anyway; if the admin credential should not sit in the API pods, the directory calls can move to the worker behind the same protocol.

**Email domains are configuration.** ephico2real.com in these documents is a placeholder. The allowed domains are one list, emailDomains in cluster-configs/policies/metadata-keys.yaml, which both cmapi and the Kyverno bundle read, so plan time, CI and admission agree. Every email-valued governed key (cmapi.net/team-dl, and any later one) uses format: email-in-domains instead of a regex with a domain in it. Emails taken from the token (cmapi.net/requested-by) are not checked against the list; they are whatever the directory holds.

**Metrics and alerts.**

| Metric | Labels | Alert |
| --- | --- | --- |
| cmapi\_auth\_failures\_total | reason: missing, expired, signature, audience, issuer | Over 20 a minute for 10 minutes: a misconfigured client or token abuse |
| cmapi\_authz\_denied\_total | permission, kind: role, scope | None; the Access dashboard shows top denied permissions to catch wrong group mappings |
| cmapi\_jwks\_refresh\_total | result: ok, error | Errors for 5 minutes: warning, cached keys still verify until Keycloak rotates |
| cmapi\_idp\_unavailable\_total | — | Any increase for 5 minutes: critical, callers are getting 503 |

Keycloak's own metrics (metrics-enabled) and LDAP sync errors go to the same Prometheus through a ServiceMonitor in cmapi-sso.

**Open decisions.**

- Directory type: Active Directory or OpenLDAP/IdM. It picks a column in the LDAP table above.
- Reuse an existing Keycloak or RH SSO, or run a new instance on the hub.
- Whether the Git host already signs in through this Keycloak or LDAP. PR approvals only count if it does.
- Whether OpenShift OAuth on each cluster should use the same realm, so console users and cmapi users share one identity.

## Cluster connections and auto-import

cmapi never logs in to a cluster and never creates its own access there. A separate cluster-baseline process, the one that lays down every cluster's day-one configuration, creates cmapi's ServiceAccount and bindings on each cluster and hands the connection to the hub as one labelled Secret. cmapi discovers those Secrets, checks each one, and starts reading the cluster with no manual step. Keycloak covers people and pipelines calling cmapi; this section covers cmapi calling clusters.

**What the baseline creates on every cluster.** The baseline owns these objects; cmapi only uses them.

```yaml
# Applied to every cluster by the cluster-baseline process, not by cmapi
apiVersion: v1
kind: ServiceAccount
metadata: {name: cmapi-reader, namespace: cmapi-system}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata: {name: cmapi-reader}
# What the built code reads, and nothing more (#1140)
rules:
  - apiGroups: [""]
    resources: [namespaces, resourcequotas, limitranges]
    verbs: [get, list, watch]
  - apiGroups: [""]
    resources: [nodes]
    verbs: [get, list, watch]
  - apiGroups: [""]                      # counted for the delete thresholds (pods > 20, pvcs > 10)
    resources: [pods, persistentvolumeclaims]
    verbs: [list]
  - apiGroups: [""]                      # counted for the adoption plan's "not adopted"
    resources: [serviceaccounts]
    verbs: [list]
  - apiGroups: [rbac.authorization.k8s.io] # the role a ServiceAccount grant binds: get only, by name
    resources: [roles, clusterroles]
    verbs: [get]
  - apiGroups: [rbac.authorization.k8s.io] # the RoleBinding count of the adoption plan, and the access cache
    resources: [roles, rolebindings, clusterroles, clusterrolebindings]
    verbs: [list, watch]
  - apiGroups: [security.openshift.io]   # OpenShift only
    resources: [securitycontextconstraints]
    verbs: [list, watch]
  - apiGroups: [user.openshift.io]       # OpenShift only
    resources: [users, groups]
    verbs: [list, watch]
  - apiGroups: [wgpolicyk8s.io]          # Kyverno's policy reports, for the Policies tab
    resources: [policyreports, clusterpolicyreports]
    verbs: [get, list, watch]
  - apiGroups: [policies.kyverno.io]     # the bundle on the cluster
    resources: [validatingpolicies]
    verbs: [get, list, watch]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata: {name: cmapi-reader}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: cmapi-reader}
subjects: [{kind: ServiceAccount, name: cmapi-reader, namespace: cmapi-system}]
---
# Thanos Querier for the capacity plugin, in openshift-monitoring alone: the Route, the query, and the import check of both
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: cmapi-reader-thanos-route, namespace: openshift-monitoring}
rules:
  - apiGroups: [route.openshift.io]
    resources: [routes]
    resourceNames: [thanos-querier]
    verbs: [get]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {name: cmapi-reader-thanos-route, namespace: openshift-monitoring}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: Role, name: cmapi-reader-thanos-route}
subjects:
  - {kind: ServiceAccount, name: cmapi-reader, namespace: cmapi-system}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {name: cmapi-reader-metrics-api, namespace: openshift-monitoring}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: Role, name: cluster-monitoring-metrics-api}   # the platform's Role
subjects:
  - {kind: ServiceAccount, name: cmapi-reader, namespace: cmapi-system}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: cmapi-reader-grant-check, namespace: openshift-monitoring}
rules:
  - apiGroups: [authorization.k8s.io]
    resources: [localsubjectaccessreviews]
    verbs: [create]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {name: cmapi-reader-grant-check, namespace: openshift-monitoring}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: Role, name: cmapi-reader-grant-check}
subjects:
  - {kind: ServiceAccount, name: cmapi-reader, namespace: cmapi-system}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: cmapi-reader-renew, namespace: cmapi-system}
rules:
  - apiGroups: [""]
    resources: [serviceaccounts/token]
    resourceNames: [cmapi-reader]
    verbs: [create]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {name: cmapi-reader-renew, namespace: cmapi-system}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: Role, name: cmapi-reader-renew}
subjects:
  - {kind: ServiceAccount, name: cmapi-reader, namespace: cmapi-system}
```

The reader holds no cluster-wide rule on Argo CD Applications (#1140). Where Argo CD delivers, a Role and RoleBinding in the Argo CD namespace grant it get, list and watch on `applications.argoproj.io` (shipped as `deploy/manifests/bootstrap/30-containment/30-reader-applications.yaml`, in `cmapi-argocd`); the sync read gets the configured Application by name, and the per-namespace view lists them. The reader can request its own token through a Role in cmapi-system scoped to `resourceNames: [cmapi-reader]`. The baseline keeps the reserved `cmapi-token-issuer` ClusterRole empty, including on reapply to older installations. Existing bindings in managed workload namespaces therefore grant the reader no token issuance there. The sa-tokens plugin issues with a separate issuer identity (below).

**The token issuer.** *Built (#24).* `POST .../namespaces/{ns}/serviceaccounts/{sa}/tokens` issues a TokenRequest token for a ServiceAccount that cmapi manages, with an identity of its own, so the reader's token, which every read uses, never mints a workload's token. The baseline lays down `examples/baseline/cmapi-issuer-rbac.yaml` beside the reader's file: the ServiceAccount `cmapi-system/cmapi-issuer`, the ClusterRole `cmapi-issuer` with `create` on `serviceaccounts/token` alone, never bound cluster-wide, and the Role and RoleBinding `cmapi-issuer-renew`, which let the issuer renew its own import (`resourceNames: [cmapi-issuer]`). cmapi renders the RoleBinding `cmapi-issuer` (ClusterRole `cmapi-issuer`, subject `cmapi-system/cmapi-issuer`) into each managed namespace's `token-issuer-rolebinding.yaml` (`TOKEN_ISSUER`, `core/render/manifests.py`), so the issuer can mint only where cmapi manages the namespace. Any change of the folder replaces the RoleBinding `cmapi-token-issuer` of a folder written before #24, or adds the binding a folder lacks: a change of the namespace, a ServiceAccount request, a role or SCC grant, and a change of a ServiceAccount's metadata all render it through `token_issuer_file` (`core/render/manifests.py`, #1103). Until such a change, the cluster answers the issuer 403, which cmapi reports as 422 `token-issuer-not-bound`. The deliverer may bind `cmapi-issuer` to that subject alone (its ValidatingAdmissionPolicy, which checks `roleRef.kind` too, and `bind` on the role's name).

RBAC can only grant the issuer every ServiceAccount of a bound namespace, so the same baseline file holds it to the ones Git declares (the review of #24, finding A): the ValidatingAdmissionPolicy `cmapi-issuer-declared-only`, before the grant in the file, matches the issuer's username alone and refuses (403 Forbidden) its TokenRequest for a ServiceAccount that the Namespace's annotation `cmapi.net/token-serviceaccounts` does not list, any workload token bound to an object, and any over 86400 seconds; its own renewal in `cmapi-system` is exempt. So what the issuer can hold for a workload is an unbound token valid for at most 86400 seconds: the API server never extends an unbound token past the seconds asked for (it may shorten one to `--service-account-max-token-expiration`), but it extends a Pod-bound one asked for 3607 seconds up to a year when `--service-account-extend-token-expiration` is on, its default, while the answer's `expirationTimestamp` still says the seconds asked for (`pkg/registry/core/serviceaccount/storage/token.go`, release-1.35: "Only perform the extension when token is pod-bound"; #895's review). cmapi asks for unbound tokens alone (`core/clients/kube.py`, `request_token`). An unset `boundObjectRef` reaches the policy's CEL as a key whose value is null, since the field carries no `omitempty` and the converter writes a nil pointer so, and in CEL "has(e.f) indicates whether the string f is a key in the map" while "null does not connote absence" ([cel-spec](https://github.com/google/cel-spec/blob/master/doc/langdef.md)): so the rule tests for null as well as absence. `cmapi/tests/core/issuerpolicy` runs the policy in the API server's own admission CEL code (`k8s.io/apiserver` v0.35.1) on the bodies cmapi's client sends. The baselines apply the file one document at a time and stop at the first refusal (`deploy/kind-import/apply-in-order.sh`), so the ClusterRole is never created after a refused policy or binding. The renderer writes that annotation on every managed Namespace: the sorted names of the folder's `serviceaccounts.yaml`, empty when it declares none, after the request's own keys, so no request sets it (`TOKEN_ACCOUNTS_ANNOTATION`, `core/cluster_tokens.py`). It is a `system` key of `metadata-keys.yaml`, so the Kyverno bundle admits it; a cluster must hold the bundle that knows it before cmapi writes it (docs/13). Rendering a Role with `resourceNames` instead would need the deliverer to hold every permission of it or `escalate` (Kubernetes RBAC, "Restrictions on role creation or update").

The issuer's credential reaches the hub as a second Secret per cluster in `cmapi-imports`, `cmapi-issuer-<clusterId lower-cased, _ as ->`, labelled `cmapi.net/secret-type: token-issuer` and `cmapi.net/cluster-id`, annotated like the reader's import (`cmapi.net/managed-by: cluster-baseline`, `cmapi.net/token-expires-at`), with one key, `token`: a bounded TokenRequest token for `cmapi-system/cmapi-issuer`. It carries no connection: the issuer's calls go to the `apiUrl` and the TLS trust of the cluster's reader import, as the last check connected with them (`ClusterRegistry.connection`), so a token is issued only on the cluster that cmapi reads. Discovery lists `cmapi.net/secret-type=cluster` only, so an issuer import is never a cluster. The API reads the issuer import when it issues (`ImportSource.issuer_imports`) and keeps no copy, and sends its token only when the token's subject is `system:serviceaccount:cmapi-system:cmapi-issuer`. The worker's `token_renew` renews issuer imports with the same policy as the reader's, over the cluster's one reader import, and logs `identity` on `cluster_token_renewed` and `cluster_token_renew_failed`. The baseline writes the first one beside the reader's, from a TokenRequest token piped into `deploy/kind-import/import-secret.py --issuer`, which refuses a token of another subject (#895): `deploy/crc-issuer-import.sh` on CRC (docs/13, step 7, and `deploy/baseline-crc.sh`) and `deploy/kind-import/up.sh` on kind.

What the call checks, in order: `serviceaccounts:token` in the cluster's environment; a writable cluster that the instance serves; plugins.yaml offers `sa-tokens` there (the shipped prod profile turns it off in prod); the namespace is on the cluster and managed; its folder's `serviceaccounts.yaml` in Git declares the ServiceAccount (else 422 `serviceaccount-not-managed`: cmapi issues only for its own); the live Namespace lists it for the issuer (else 422 `token-issuer-not-bound`); one issuer import; a cluster read with verified TLS (else 503 `token-issuer-unavailable`; the worker's renewal of the issuer import refuses the same). Then the TokenRequest: `expirationSeconds` 600 to 86400, 3600 by default, and the caller's `audiences` or none, so that the API server issues for its own. A granted expiry outside the request (not after now, or past the seconds asked for plus `CLOCK_SKEW`, 60 s) or an answer with no audience is withheld as 503. When the caller sent `audiences`, an answer whose audiences are not the same set is withheld as 503 too (#1133). The answer is 200 with the token, the granted `expiresAt` and the issued `audiences`, with `Cache-Control: no-store`. Nothing keeps the token: no Idempotency-Key is read, there is no dry run, and the audit row `serviceaccount.token` (the caller, the ServiceAccount, the requested seconds, the granted expiry, the audiences and the token's `jti` as `credentialId`) is committed before the answer is sent, or the answer is 500 without the token. No error or log line names a text of the cluster's answer. The boundary with the deferred guardrails (lifetime caps, active-token limits, issuance alerts, revocation) and its sources: `docs/reviews/2026-12-02-issue-24/BOUNDARY.md`.

**The reader's grants for Thanos (#724).** The baseline gives the reader its own least grant on every OpenShift cluster, 4.18 and later, in `openshift-monitoring` alone: `get` on the Route `thanos-querier` (Role and RoleBinding `cmapi-reader-thanos-route`), whose host cmapi reads when clusters.yaml has no `thanosUrl`, and a RoleBinding `cmapi-reader-metrics-api` of the platform's Role `cluster-monitoring-metrics-api`. That Role grants `get`, `create` and `update` on `prometheuses/api` named `k8s`, which is exactly what the Thanos Querier's kube-rbac-proxy checks, and OpenShift names it for this: "Users with this role have the ability to access Thanos Querier API endpoints" (openshift-docs `enterprise-4.18` and `enterprise-4.22`, `modules/monitoring-granting-users-permissions-for-core-platform-monitoring.adoc`). The baseline does not bind the ClusterRole `cluster-monitoring-view` cluster-wide, and cmapi never depends on a grant to every user that another project made. The third Role, `cmapi-reader-grant-check`, lets the import check ask the API server whether the reader holds the first two (see "Discovery"). The sources and measurements: `docs/reviews/2026-11-26-reader-thanos-baseline/README.md`.

**Prerequisite: a network path from the hub to each cluster.** The site's network team opens HTTPS from the hub's cmapi pods (API and worker) to each cluster's API server, usually port 6443, before the cluster is imported. cmapi uses that path. It creates and manages no firewall rule, proxy or route. Without the path, the cluster shows `unreachable` in `GET /api/v1/clusters` and the import goes no further (`ClusterRegistry._check`, `cmapi/src/cmapi/core/registry.py`). On the lab Mac, the path from CRC to the kind cluster stands in for it (docs/13, "A second cluster: kind").

**How the connection reaches the hub.** The contract is the Secret below; how it arrives is the baseline's choice:

- RHACM's ManagedServiceAccount add-on, if RHACM runs the fleet. It creates the ServiceAccount on each managed cluster and keeps a rotating token in a hub Secret named after it ([Open Cluster Management docs](https://main--open-cluster-management.netlify.app/docs/getting-started/integration/managed-serviceaccount)). A small hub-side mapping copies it into the contract shape.
- A Job on each cluster that writes the Secret through a hub ServiceAccount allowed only to create and update Secrets in cmapi-imports.
- An ExternalSecret on the hub that pulls each cluster's entry from Vault, where the cluster wrote it.

```yaml
# The import contract: one Secret per cluster, in the hub namespace cmapi-imports
apiVersion: v1
kind: Secret
metadata:
  name: cmapi-cluster-ocp-gf3              # cmapi-cluster-<clusterId lower-cased, _ as ->
  namespace: cmapi-imports
  labels:
    cmapi.net/secret-type: cluster
    cmapi.net/cluster-id: OCP_GF3
  annotations:
    cmapi.net/managed-by: cluster-baseline  # bootstrap owner; the worker renews this token
    cmapi.net/token-expires-at: "2026-11-10T20:05:00Z"
type: Opaque
stringData:
  apiUrl: https://api.ocp-gf3.ephico2real.com:6443
  token: <TokenRequest token for cmapi-system/cmapi-reader>
  caData: |                                # optional: this CA alone. Omit it for the trusted mode (the system store and
    -----BEGIN CERTIFICATE-----            # the injected and operator bundles of CMAPI_TRUSTED_CA_FILE)
    ...
  tlsServerName: api.ocp-gf3.example.com   # optional: the name checked in the certificate (kubeconfig tls-server-name)
  insecure: "false"                        # "true" or "false". "true" is refused unless instance.clusterTLS allows the
                                           # cluster's environment, and together with caData
```

| Field | Kubernetes' name for the same | Meaning |
| --- | --- | --- |
| `apiUrl` | kubeconfig `server` | `https://host:port`, no userinfo |
| `token` | kubeconfig `token` | The reader's TokenRequest token |
| `caData` | kubeconfig `certificate-authority-data`, client-go `CAData`, Argo CD `caData` | PEM certificates that alone are trusted for this cluster |
| `tlsServerName` | kubeconfig `tls-server-name`, client-go `ServerName`, Argo CD `serverName` | The name sent in SNI and checked against the certificate, when the host of `apiUrl` is not a name the certificate holds (a cluster reached by an address or through a tunnel). A DNS name or an IP address. It never changes what is trusted (#434) |
| `insecure` | client-go `Insecure`, Argo CD `insecure`, kubeconfig `insecure-skip-tls-verify` | `"true"`: no verification. Allowed per environment by configuration (see "TLS: one mode per cluster") |

**Automatic token renewal.** The baseline writes the first import. Every minute the worker's `token_renew` job lists the hub imports and checks bounded tokens marked `cmapi.net/managed-by: cluster-baseline`. By default it requests seven days. The wanted renewal window is `renewBefore` when set, otherwise `renewBeforePercentage` (default 20) percent of the **actual** JWT lifetime (`exp - iat`). If the server grants less than the requested duration, an absolute `renewBefore` is replaced by 20% of the actual lifetime. Renewal is due at `exp - window`, clamped to no earlier than halfway through the lifetime and no later than ten minutes before expiry. This leaves at least ten minutes before expiry for credential propagation. The ten-minute minimum exceeds the five-minute registry relist plus the scan delay, so every API pod can read the replacement before the old token expires. A full seven-day grant at 20% renews at 5.6 days; a one-hour grant at 48 minutes; a twenty-minute grant at 10 minutes. The worker acts on the first scan that finds it due. The renewal point comes from the current JWT's `iat` and `exp` and the effective `clusterTokens` policy (docs/18, “Cluster import token lifetime”). Connection failures never trigger issuance. A valid current reader token authorizes a TokenRequest for `cmapi-system/cmapi-reader` over the cluster's configured TLS connection.

The worker checks the returned reader subject and expiry, then patches only the token and the UTC expiry annotation. The patch carries the resourceVersion read with that token. After a conflict the worker discards the grant, reads the latest Secret and reevaluates the deadline. Failed attempts retry with backoff. Both components pick up changed credentials and trust at their next registry relist (every five minutes). Imports without an expiry annotation produce a skip event and keep their existing credentials.

**Manual recovery.** Run `deploy/crc-reader-import.sh` for CRC's reader import, `deploy/crc-issuer-import.sh` for its token-issuer import (#895), or `deploy/kind-import/up.sh <checkout>` for both of kind's on first setup. Run the same command as a fallback if `cluster_token_renew_failed`, an increasing `cmapi_cluster_token_renewals_total{outcome="failure"}`, or the `CmapiClusterTokenExpiring` alert shows automation needs attention. Use the configured duration and renewal window. It is safe to run the script while the worker is active. If the old token has expired, the operator's bootstrap credential can still issue its replacement.

Both hub identities retain the import-reader grant. Its `get` permits reading one Secret, `list` supplies each discovery or renewal scan, and `watch` permits following changes. Discovery currently uses periodic lists. The only additional verb is `patch`, bound to the worker in the imports namespace so it can change an existing import. The expiry gauge `cmapi_cluster_token_expiry_seconds{cluster_id}` counts down from the annotated expiry. The alert compares it with 10% of the issued JWT lifetime. A successful patch emits `cluster_token_renewed` and increments the renewal counter with outcome `success`.

Each instance imports only its own clusters. The baseline writes a cluster's Secret to the hub of the instance whose allowedEnvironments include that cluster's environment. Built: a clusters.yaml entry whose environment the instance does not serve stops the start (`load_policies`, `core/registry.py`). Import Secrets do not declare an environment; the environment comes from clusters.yaml. There is no cluster status `environment-not-served`: configuration outside the served environments is rejected before imports are checked. An imported cluster with no clusters.yaml entry can connect and is read-only. **Connection comes from the import; policy comes from the configuration.** The import Secret carries only connection fields: apiUrl, token, caData, tlsServerName and insecure. The cluster's entry in clusters.yaml carries only policy fields: clusterTokens, environment, gitopsPath, writes, delivery, labels, simulatedCapacity, syncSignal, thanosUrl, metadata and placement (docs/18, "`clusters.yaml` and `capacity.yaml`"). Built (#264): `gitopsPath` takes only `clusters/<clusterId>` (another folder is #766), `syncSignal` only `poll` (`notify` is #767), and `metadata` only empty (#768); another value, an unknown key and a file of another shape stop the start with a ConfigError that names each problem. On CRC and kind, clusters.yaml is in the ConfigMap `cmapi-config` (`deploy/manifests/environments/crc/20-config.yaml`), not in the cluster-configs repository. Because the two sources hold different fields, neither can override the other.

An imported cluster with no clusters.yaml entry is read-only: reads work, and writes return 422 cluster-not-writable (`ClusterRegistry.writable`). The same refusal comes from `writes: false`. Not built: the step of the cluster-onboard operation that adds the entry through a PR (propose-registry, #761; the operation itself is built, #26, and stops there for a cluster that clusters.yaml does not name), and the read of the Thanos URL from the thanos-querier Route. Capacity comes from the watch of each cluster and from `simulatedCapacity` (docs/18, `capacity.yaml`). Today an operator adds the entry to clusters.yaml and the pods start again (docs/13, "A second cluster: kind").

**Cluster metadata.** *Built on main: only `labels`. cmapi reads `labels` from the entry (`ClusterPolicy.labels`), shows them in `GET /api/v1/clusters`, and matches `match.clusterSelector.matchLabels` of an auto-approval policy against them (`core/approvals.py`). `placement` is read by placement (#21). A non-empty `metadata` stops the start, since nothing reads it (#264, #768). Not built: the validation below, the zone check against the nodes, `matchExpressions`, the `labelSelector` query of `GET /api/v1/clusters`, and the region and zone in metrics and in capacity snapshots.* Each clusters.yaml entry can classify its cluster with a region, its availability zones, a few standard fields and free-form labels. cmapi turns these into a label set per cluster. Selectors over that set let approval rules, auto-approval, placement, integrations and operations pick clusters by what they are instead of listing IDs.

```yaml
# config/clusters.yaml: policy and classification per cluster; connections come from imports
# (the design's shape. Built, #264: the entries sit under the one key clusters, and syncSignal notify (#767) and a
# non-empty metadata (#768) stop the start. examples/config/clusters.yaml is this cluster in the shape that loads)
- clusterId: OCP_GF1
  environment: prod
  gitopsPath: clusters/OCP_GF1
  writes: true
  syncSignal: notify
  metadata:
    region: us-central
    zones: [us-central-1a, us-central-1b, us-central-1c]
    datacenter: dfw-dc2
    provider: vsphere
    labels:                          # free-form, same key and value rules as namespace labels
      business-unit: commercial
      data-classification: internal
      gpu: "false"
  placement:
    enabled: true                    # false: never chosen (draining, maintenance, full)
    maxNamespaces: 400
    overcommit: {cpu: 1.0, memory: 1.0}   # overrides the environment default
    weight: 1.0                      # 0 to 2; biases the placement score
```

**Validation.** region, datacenter and provider are DNS labels. zones is a non-empty list of unique DNS labels. labels keys and values follow the Kubernetes rules in core/metadata.py. The keys region, zone, environment, provider and datacenter are refused inside labels, so the standard fields cannot be shadowed. A bad entry fails /admin/reload and CI on the config repository, and the previous configuration stays in force. (Built: no reload exists, docs/18, "How cmapi reads its configuration". A bad `environment` or `simulatedCapacity` stops the start.)

**Checked against the cluster.** On every import check cmapi lists the cluster's nodes and reads topology.kubernetes.io/region and topology.kubernetes.io/zone. A declared zone with no schedulable worker, or a worker in an undeclared zone, raises the finding zone-mismatch on that cluster. The declared value stays in force, so a typo cannot silently move placement.

**Selectors.** A clusterSelector is a Kubernetes label selector over the cluster's label set: region, zone, environment, provider, datacenter, clusterId and every key in labels. zone holds several values, so zone In \[us-central-1a\] matches any cluster that has that zone.

```yaml
clusterSelector:
  matchLabels: {region: us-central, business-unit: commercial}
  matchExpressions:
    - {key: zone, operator: In, values: [us-central-1a, us-central-1b]}
    - {key: gpu, operator: NotIn, values: ["true"]}
```

| Used by | How |
| --- | --- |
| Approval rules and auto-approval | match.clusterSelector |
| Placement | Hard constraints from the request (region, zones, labels) and from the environments the caller's roles cover |
| Integrations | Per-selector overrides, for example syncSignal: notify for a whole region |
| Operations | Fan out by selector, for example bulk-migrate over region us-central |
| Reads and reports | GET /api/v1/clusters?labelSelector=region=us-central; region on per-cluster metrics |

The region and zones also go into capacity\_snapshots, so capacity can be reported per region and per zone.

**Discovery.** Built: cmapi lists the Secrets of cmapi-imports labelled cmapi.net/secret-type=cluster at start and every 5 minutes (`HubImportSource.list`, `ClusterRegistry._loop`), so a new or rotated Secret is picked up within 5 minutes. There is no watch of the namespace yet, and the shorter delay of a watch is not built. Each Secret goes through the checks in the diagram below, one cluster after another in one thread (`ClusterRegistry.refresh`). A Secret that fails a check becomes a finding on that cluster, and the clusters after it are still checked. Built (#419): every failure of one cluster's check is a status and a finding on that cluster, and none stops the others, the start of the API and the worker (`registry.start()` in `build_context`, `core/context.py`) or the relist. That covers an answer the client cannot read (`bad-response`, see "Client rules"), an apiUrl that `urlparse` refuses (`apiUrl is not a URL`), a Secret value that is not base64 of UTF-8 text (`field <key> is not base64 of UTF-8 text`; before, it failed the list of every Secret), and, as a last net in `ClusterRegistry.refresh`, any other error (`unreachable`, `the check failed: <error>`, with the trace in the log `cluster_check_failed`). A relist pass that raises is logged as `imports_relist_failed`, and the relist goes on (`ClusterRegistry._loop`). A failed check closes its client.

- A failed LIST keeps the previous set of clusters. Nothing is retired on a read error. Built (#421): an answer that is not a list of Secrets (not JSON, not an object, no `items` field, `items` not an array, or an item that is not an object) is a failed LIST, logged as `imports_list_failed` with the exception's type only, never its text, because a parser's message can quote a Secret's source line (#1132) (`HubImportSource.list`, `list_items` in `core/clients/kube.py`). Only a list that says it is empty, `items: []` or `items: null`, retires the clusters it no longer holds.
- A cluster ID is 2 to 63 upper-case letters, digits or underscores, starting with a letter and ending with a letter or digit (`^[A-Z][A-Z0-9_]{0,61}[A-Z0-9]$`, `CLUSTER_ID_PATTERN` and `is_cluster_id`, `core/models.py`), such as `OCP_GF1`. It is stamped as the label `cmapi.net/cluster-id` on every object, and a label value, "unless empty, must begin and end with an alphanumeric character" ([Labels and Selectors](https://kubernetes.io/docs/concepts/overview/working-with-objects/labels/), fetched 2026-12-08), so an ID cannot end in `_` (#1030; #891's pattern took `OCP_`). Built (#891): an ID of another form is refused, never rewritten. (1) A clusters.yaml ID of another form stops the start with a ConfigError that identifies the offending key or list entry (`load_policies`): a text ID by its value, a list entry whose `clusterId` is not text by its index. (2) An import Secret with no label `cmapi.net/cluster-id`, or an empty one, is no import, as before #891. One whose label is text of another form is refused as `invalid-secret` before any client is made (`ClusterRegistry._check_import`), and token renewal skips it (`jobs/token_renew.py`), so its token is never sent, nor that of a token-issuer import with the same label; `GET /api/v1/clusters` lists it with its finding and its fix. (3) The lookup of a path's cluster finds none for such an ID: 404 `cluster-not-found` (`ClusterRegistry.get`), on each route that reaches the lookup; a refusal that comes first stands, such as 401, or 400 `idempotency-key-required` for a write sent without its key. (4) `cluster-onboard` refuses such an ID at its start, 422 `validation-failed`, where it would otherwise wait 24 hours for an import that is always refused, from either import source, and only a key of `cmapi-argocd-webhook` that is a cluster ID authenticates the Argo CD webhook: a token that a cluster ID's key shares with a key named with such an ID is refused as ambiguous, as before #891, and so is one it shares with a key that ends in `_`, which #891 read as a cluster ID. (5) Migration 0019 adds the check `ck_cr_cluster_id`, so every stored request has the form and the `clusterId` of a ChangeRequest response made from it satisfies its pattern; it refuses, changing nothing, while a request recorded before #891 holds another form, and docs/12, "0019", has the repair. Migration 0020 gives the check #1030's pattern and refuses in the same way while a stored request's ID ends in `_` (docs/12, "0020").
- Two Secrets claiming one clusterId are both refused: the status is `invalid-secret` and the finding is `duplicate cluster ID in [<the two Secret names>]`. (There is no code `duplicate-cluster-id`.)
- A Secret that disappears retires the cluster: the status is `not-imported` with the finding `no import Secret`, reads stop and its watch caches stop. Its history and requests stay in the database. The relist retires the cluster through `_set`, so the change is logged and `cmapi_cluster_status` takes the new status (#1137). A cluster with no Secret is retired on the first relist after a start too. `checkedAt` keeps its last value.

**TLS: one mode per cluster.** Built (#434; the analysis, its primary sources and the owner's decisions: `docs/reviews/2026-11-18-issue-434/`). Each import Secret gives its cluster exactly one mode, in this order (`Trust` in `core/clients/trust.py`, chosen in `ClusterRegistry._check`):

| Mode (`trust.source`) | When | Trusted | On a verification failure |
| --- | --- | --- | --- |
| `insecure` | `insecure: "true"`, and `instance.clusterTLS.environments.<env>.insecureSkipTLSVerify` is true for the cluster's environment | Nothing: no chain, no name, no expiry. `trust.downgrade` is true | Not applicable |
| `caData` | The Secret carries caData | That CA alone. Never widened to the system store: client-go's rule (caData "will be the ONLY information used in the CertPool"), as Argo CD's. Each certificate in it is an anchor, as in a CertPool: an intermediate CA without its root verifies (`VERIFY_X509_PARTIAL_CHAIN`, in every mode that verifies) | Replace caData in that cluster's import Secret |
| `trusted` | Neither | The image's system store (OpenSSL's build-time cafile and capath, not `SSL_CERT_FILE`, which the pods point at Keycloak's CA), then each bundle of `CMAPI_TRUSTED_CA_FILE` in turn: the hub's injected bundle (an empty ConfigMap labelled `config.openshift.io/inject-trusted-cabundle`, filled by OpenShift with the RHCOS trust bundle merged with `proxy/cluster.spec.trustedCA`) and an operator's ConfigMap | Add the CA to the operator's ConfigMap, or to `proxy/cluster.spec.trustedCA` fleet-wide, or give the cluster caData |

`tlsServerName`, in any mode, is the name sent in SNI and checked against the certificate instead of the host of `apiUrl` (RFC 9525: the reference identity comes from the client's configuration, never from the server). It never changes what is trusted. It is set on each request (httpcore's `sni_hostname`) and, in a mode that verifies, in the SSL context itself, so it also holds through an HTTP proxy (`HTTPS_PROXY`), whose tunnel ignores the request's name. One root dot (`api.example.com.`) is dropped before use. `CMAPI_CA_BUNDLE` is Keycloak's trust and is not a cluster's (the owner's decision D4, #434). The flag that trusts a cluster's certificate is `insecure`, skip verification, as in Kubernetes (D1): pinning on first contact and an operator-given root fingerprint were weighed and not chosen (analysis section 3). Any environment may allow it, prod included, by configuration; none does by default (D2).

Refused, as `invalid-secret` before any client is built, so the token is never sent: caData together with insecure: "true" (finding `insecure with caData`; client-go refuses the same); `insecure` in an environment whose setting does not allow it (finding `insecure is not allowed for environment <env>: instance.clusterTLS.environments.<env>.insecureSkipTLSVerify is false`); an `insecure` other than `"true"` or `"false"` (finding `insecure is "true" or "false"`); a `tlsServerName` that is not a DNS name or an IP address (finding `tlsServerName is not a DNS name or an IP address`); a caData with an unmatched boundary line of `CERTIFICATE` or of `X509 CERTIFICATE`, the older label that OpenSSL's loader also reads (#591), or whose certificate blocks are not valid base64, a character that is not ASCII in one included (finding `invalid caData`; `_valid_ca_data` reads the boundaries as whole lines, as RFC 7468 and OpenSSL do, so text outside the blocks that quotes one is ignored, and so is explanatory text that is not ASCII, such as an issuer's name above a block, which the client hands OpenSSL as `?`, #591; it runs in linear time, decodes each block and does not parse the certificate, #585) or whose blocks are valid base64 and no certificate (finding `invalid caData: <the TLS error>`, when the client loads it, #419); an apiUrl that is not https; and a Secret with no apiUrl or no token (finding `missing field <name>`). The finding is a sentence, not a code. A certificate failure has the status `cert-verify-failed`, and the finding names the trust store: `; trust store: caData` or `; trust store: trusted (the system store and CMAPI_TRUSTED_CA_FILE)`. A bundle of `CMAPI_TRUSTED_CA_FILE` that is there and does not load is the same status, with a finding that names the file. One that is not there is skipped and read again at the next check, because OpenShift fills the injected ConfigMap after the pods start. caData is loaded in memory, never written to a file. Each change of a cluster's mode logs `cluster_tls_mode` once (a warning when insecure takes effect, and once when it is cleared), and `cmapi_cluster_tls_insecure{cluster_id}` is 1 while a cluster is read insecure. **Not built (#396):** the expiry of the server's certificate and of caData (the owner's decision D6), and the fix for each mode in the message.

**Client rules.** Every per-cluster call follows these:

- An apiUrl that carries userinfo is refused, because httpx would send it as Basic auth.
- The findings of the parse step are fixed sentences and hold no token. The findings of the connect, identity and capability steps are the error text of the call: for a `KubeError`, the status, the path and the first 300 characters of the response body. `GET /api/v1/clusters` shows them to every holder of `clusters:read`. Built (#420): the token, and its JSON-escaped forms, are redacted from every error message before it is truncated. Each `KubeClient` replaces every form of its own token with `***` in the body of an HTTP error and in the text of a transport error, before `KubeError` cuts the body to 300 characters (`core/clients/redact.py`, `KubeClient._error`, `core/clients/kube.py`). The forms are the token as sent, its JSON escapes as Python and Go write them (Go also escapes <, > and &), once and twice, and the repr of its bytes that an "illegal header value" error shows. A text that ends in the first 8 characters or more of a form, as a body the server cut, loses them too. `ClusterRegistry._set` redacts the import Secret's token from each finding again, before it is stored, served and logged as `cluster_import`, and `HubImportSource` redacts the hub's own token from its list error. This holds for the reader client of each cluster and for the deliverer client of the delivery jobs. A token shorter than 8 characters is not redacted. Built (#424): the same rule holds for the Git host. The PR adapters put the host's answer into errors, which become request events (the Requests tab), the job's error, log lines and the `git-unavailable` answer of the API. Each one takes that text through `HostGitProvider.host_text`, which removes every form of the bot's credential and only then cuts it to 200 or 300 characters (`core/git/base.py`, `github.py`, `gitea.py`). The credential is the token, or with Basic auth the password and the header's value, base64 of user:password. Each value's forms include its form-encoded spelling (quote_plus), which a proxy that echoes a request can show; one function gives them to every client that sends a credential (`sent_forms`, `core/clients/redact.py`), and a value shorter than 8 characters has none in any spelling. A transport error's text is redacted too. The commit subjects of `GET /api/v1/admin/git-log` are text the host returns, and are redacted the same way (`HostGitProvider.commit_lines`). Every value of a Git log event passes through `oplog.redact` with the same forms and the trailing-start rule, the git process's stderr included (`core/git/oplog.py`). The git processes hold no token in a URL or an argument (`core/git/transport.py`). The realm sync Job prints Keycloak's answer when a call fails, and removes from it the client secret (also form-encoded, as it is sent), its access token, the LDAP bind password and the test users' passwords (`answer` and `sends`, `tools/realm_sync.py`). A transport error of the sync (h11 names a header value it refuses, the access token included) ends the Job with that text redacted and without the raw error's traceback (`Realm._request`). The Keycloak directory client puts only the HTTP status in its errors (`core/identity/keycloak_admin.py`).
- Built: outcomes are classified by who produced the error. A transport problem this process raised is `unreachable` or `cert-verify-failed`. A 401 or 403 on `GET /version`, and a failure of the identity check, are `auth_failed`. A 403 on the list of namespaces is `forbidden`, with the finding `missing grant: list namespaces`. Built (#419): an answer to `GET /version`, the identity check or the list of namespaces that is not JSON, is JSON but not an object, or lacks the field the call reads (`metadata.name` of users/\~, `status.userInfo.username` of a SelfSubjectReview) is `bad-response`, with a finding that names the path, the HTTP status and what was wrong, never the body (`BadResponse`, `core/clients/kube.py`). **Not built:** an HTTP error other than 401 and 403 is still `unreachable` on `GET /version`, `auth_failed` on the identity check and `forbidden` (`missing grant: <the error>`) on the list of namespaces, not `bad-response`.
- Built (#421): a 200 response without an items field is never read as an empty list. `KubeClient.list` and the hub's list of import Secrets take `items` through `list_items` (`core/clients/kube.py`): no `items` field, an `items` that is not an array, or an item that is not an object is `bad-response`, with a finding that names the path, the status and what was wrong, never the body. Every Kubernetes list type has `items`, and the API server tests that an empty list carries it (kubernetes/kubernetes#124568, #126286). `items: null` is an empty list, because Go writes a nil slice as null and the API treats null and [] alike in a list field (kubernetes/kubernetes#43422). So the list of namespaces in the capability check is `bad-response`, a watch cache's relist keeps its last good list and records the error without a new good read (`WatchCache._loop`; it goes stale after the relist window, as after any failed list), the hub's list keeps the previous set of clusters (see "Discovery"), and the live count of Pods and PVCs before a delete is 503 `cluster-unreachable`, never 0 (`Pipeline.workload_counts`). A list with no `metadata.resourceVersion` is `bad-response` in the watch cache too, which retries it: before, its KeyError ended the kind's watch thread. So is a page whose `metadata` is not an object or whose `continue` is not a string, a listed or watched object without a string `metadata.name`, and a watch event that is not an object (`WatchCache._continue`, `_key`, `_event`). Anything else a list or an event raises, such as a projection of a malformed Node, is caught by a last net that logs `watch_cache_failed` with the trace and retries after the backoff: the kind's thread never ends, and its cache keeps the last good list (`WatchCache._loop`).
- Built for the node and policy-report caches only: they list in pages and follow continue tokens (`chunk` in `NodeCache` and `ReportCache`; `WatchCache._fetch`, `limit` and `continue_`). A page that repeats a continue token already followed is `bad-response` (#1135), and the cache keeps its last good list. The cache of namespaces, ResourceQuotas and LimitRanges that the registry builds has no `chunk`, so it lists each kind in one call (`ClusterRegistry._check`).
- **Not built:** a task for each cluster. One thread checks the clusters in turn, each call with a 10-second timeout (`KubeClient`, `timeout=10.0`). After the connection, each cluster has its own watch threads.

**Diagnostics.** Built: GET /api/v1/clusters (permission `clusters:read`) shows, for each cluster: `clusterId`, `environment`, `gitopsPath`, `writes`, `status`, `findings`, `serverVersion`, `labels`, `checkedAt`, `statusSince`, `trust` (`ClusterState.view`, `core/registry.py`) and `delivery`. `delivery` (#968) is `{mode}`, the cluster's delivery mode: its clusters.yaml `delivery`, else integrations.yaml `delivery.mode`, by the rule the worker delivers by (`DeliveryConfig.mode_for`, `core/sync.py`; added in `routers/me.py`). It is configuration, so the list makes no call to a cluster or to Argo CD for it, and a cluster that is not connected shows its mode too; `GET .../sync` stays the live read of Argo CD's state. `GET /api/v1/clusters/{clusterId}` and `:probe` answer the same view. `trust` (#434) is the mode of the last check that got past the parse: `source` (`caData`, `trusted` or `insecure`), `downgrade` (true for insecure, a deliberate downgrade) and `serverName` (the Secret's `tlsServerName`, or null); it is null for a Secret refused before a mode was chosen and for a cluster with no Secret. `status` is one of `connected`, `not-imported`, `invalid-secret`, `unreachable`, `cert-verify-failed`, `auth_failed`, `wrong-identity`, `forbidden` or `bad-response` (`STATUSES`). `not-imported` is a cluster with a clusters.yaml entry and no import Secret, or one whose Secret disappeared, and `wrong-identity` is a token that is not `system:serviceaccount:cmapi-system:cmapi-reader`. Each status that a check sets is also the metric `cmapi_cluster_status{cluster_id, status}` (`ClusterRegistry._set`). A cluster never imported has no series, and a retired one keeps its last status (see "Discovery"). `secretName` names the import Secret. It is null when the cluster has no Secret or several claim its ID. `tokenExpiresAt` is the expiry from that Secret, or null when unknown. `findings` keeps the existing strings. The corresponding `findingDetails` entries give the same redacted `finding` and a short `fix`, in order. Certificate expiry remains unavailable. There is no status `credential-expired` or `refused`.

`checkedAt` records the last import check. `lastProbeAt` dates the most recent remote credential probe, including a failed connection or a subsequent cache setup failure. It starts null and keeps its previous value across local parse failures and Secret removal. `statusSince` records when this registry first observed the current import status (#403). Repeated checks and changes to findings alone preserve `statusSince`. Both times are null for a cluster that has never been imported. When an import Secret disappears, `statusSince` records the relist that detected its removal and `checkedAt` retains the last check. Capacity and Policies use `statusSince` as the disconnected cluster's `asOf` for their "unreachable since" text. Capacity rounds it down to the minute.

`POST /api/v1/clusters/{id}:probe` requires `operations:run` in the cluster's environment. An import without a configured environment requires an unrestricted grant. The probe tests only this cluster's credential from the last successful discovery. It reads `GET /version`, then `GET /apis/user.openshift.io/v1/users/~` (with the relist's non-persistent SelfSubjectReview fallback), then lists namespaces to check the reader's grant, and, when the instance reads usage, reviews the reader's grants for Thanos as the relist does. It writes no hub or cluster resources. It shares the relist lock and publishes the same diagnostics, transition events and cache decisions. A healthy cache with the same fingerprint stays in use. Failure drops the cache, and recovery or a changed fingerprint installs a fresh one. The response is the cluster view, including for a known cluster without an import. An unknown ID or one outside the caller’s grant returns 404 `cluster-not-found`. Built (#456): a check of an import Secret logs `cluster_import` once when its status or redacted findings change (`ClusterRegistry._set`, `cmapi/src/cmapi/core/registry.py`). A new or different problem is a warning; recovery to `connected` is info, with empty findings. The first healthy import emits no recovery event. Each event has `cluster_id`, `status`, `previous` (the previous status) and `findings`. Relists with the same status and redacted findings emit no further event. Findings are redacted before comparison, storage and logging (#420); the status metric is still updated on every check. A cluster that loses its Secret becomes `not-imported` and logs one warning with the previous status and the finding `no import Secret`; repeated relists without the Secret stay silent (`ClusterRegistry._refresh`). Concurrent refresh passes are serialized, including their events and retirement. The fields phase, outcome and action are not built.

**Onboarding becomes shorter.** The bootstrap and store-credential steps leave cluster-onboard; the baseline does that work. What remains, as designed. *Built (#26) on the built-in engine (`cmapi/src/cmapi/ops/templates/cluster-onboard.yaml`): step 1, and step 2 (#763): the import's check (connected, no finding, with the reader's Thanos grants, #724); then the platform Prometheus's time retention, its gauge `prometheus_tsdb_retention_limit_seconds` of job `prometheus-k8s` in openshift-monitoring read through the Thanos Querier as usage is, at least 15 days, 0 being no time limit; and the root Application of `delivery.argocd` with `status.sync.status` Synced. A check that cannot be read is a finding. The retention check applies when `capacity.yaml` `usage.source` is `thanos`, the root Application in `argocd` mode and in `gitops` mode with `delivery.signal: argocd`; otherwise the step's `notApplicable` output says why (`cmapi/src/cmapi/ops/__init__.py`, `preflight`; docs/reviews/2026-12-01-issue-763). Both checks run, and one Failed step names every finding. A root Application template with {namespace} is not applicable: the cluster has none before its first namespace. The fix text of a short retention names the setting: prometheusK8s.retention in openshift-monitoring/cluster-monitoring-config. Not built: step 3 (`POST /api/v1/admin/clusters:propose`, #761; a cluster that clusters.yaml names skips it and step 4). Today step 3 is manual. Step 5 is built (#765; docs/reviews/2026-12-08-issue-765): `smoke-test` creates `cmapi-smoke-<the operation ID's 8 hex>`, within the instance's name rules (`abc-cmapi-smoke-<hex>-dev` on CRC), in the cluster's own environment, through an ordinary create and then an ordinary delete, each opened for the person who started the run and sent by svc-cmapi-workflows, decided by the approval rules, and waited on until synced. Its labels, annotations and tier are integrations.yaml `operations.smokeTest`, checked as any create's are. The delete's prune is an operator's, as every delete's. A smoke request that ends unsynced fails the step; `sync_failed`, `merge_failed` and `awaiting_prune` wait, with what a person does in the step's note. The smoke test is off unless `integrations.yaml operations.smokeTest.enabled` is true (owner decision 37): off, the step is Skipped with its reason and the run can succeed. The smoke name (`cmapi-smoke-*`, within the instance's name ends) is the smoke test's alone: every other request is refused it (422 `reserved-namespace`), and a smoke request is never reverted. The step runs only in apply mode. It deletes only what its own create made, identified by that create, never by the name alone: the create's plan needs an empty folder at the commit it reads; its first write is a create-only POST of the Namespace, which the API server refuses for a name it holds, and the UID of the answer is recorded at once; the delete is opened only when the live Namespace has that UID and the folder is exactly the files the create wrote; and the prune refuses to delete if it finds a pod or PVC in the namespace. The smoke prune sends the UID recorded at creation and the `resourceVersion` from the deliverer's read of `cmapi.net/managed=true` as delete preconditions (#1202). Otherwise the namespace is left as it is and the report names it. The template's exit step `cleanup` (`onExit`) runs whatever the run's end, a cancel included, and removes the smoke namespace when the smoke test left it. The run's report names both requests.*

1. wait-import: the import Secret appears and the cluster connects.
2. preflight: the Thanos Route answers, retention is at least 15 days, and the root Application exists and is Synced.
3. propose-registry: the clusters.yaml PR with the cluster's policy entry.
4. wait-request: the PR is approved and merged.
5. smoke-test: an rnd namespace is created, synced and deleted.

![Cluster import path · six checks, each with its refusal](diagrams/v2-cluster-import.png)

*Cluster import path: six checks, each with its refusal.*

Each refusal is a finding on that cluster only; the other clusters keep being read.

**The usage grants in the capability check.** Built (#724): when the instance reads usage (`capacity.yaml` `usage.source: thanos`), the capability check also asks whether the reader holds its own grants for the cluster's Thanos Querier (`ClusterRegistry._usage_grants`, `core/registry.py`). First, discovery of `monitoring.coreos.com/v1`: a cluster that does not serve it has no OpenShift monitoring, and one finding says so. Then one LocalSubjectAccessReview in `openshift-monitoring` per grant, for `system:serviceaccount:cmapi-system:cmapi-reader` with the groups `system:serviceaccounts` and `system:serviceaccounts:cmapi-system` and without `system:authenticated`: `get` on Route `thanos-querier` (skipped when clusters.yaml has a `thanosUrl`), and `get` on `prometheuses/api` `k8s`. The API server judges a review's user and groups as written (kubernetes `pkg/registry/authorization/util/helpers.go`, `AuthorizationAttributesFrom`), so a grant to every authenticated user does not count; a live query could not tell, because the Querier's kube-rbac-proxy reviews the token's own user with all its groups. Each grant missing is a finding `usage: missing grant in openshift-monitoring: <the grant and the baseline's objects that give it>`. A review the reader may not create is the finding `usage: the reader's grants could not be checked: missing grant in openshift-monitoring: create localsubjectaccessreviews (Role and RoleBinding cmapi-reader-grant-check)`: a grant that cannot be checked is not taken as held. These findings do not refuse the import. The cluster stays `connected` and read, its `findingDetails` give the fix "Apply the reader's openshift-monitoring grants of examples/baseline/cmapi-reader-rbac.yaml on the cluster". Two findings have another fix, because no grant fixes them: a cluster with no OpenShift monitoring, and a review that came back with an `evaluationError` and no allow, which is inconclusive and asked again at the next check or `:probe`. While any of them stands, the cluster's usage is `unavailable` with the findings as the reason, without a query (`ThanosQuerier.query`, `capacity/thanos.py`). A warm usage cache is not served while a finding stands (`ThanosQuerier.check_grants`). The registry publishes a cluster's new client and the findings of its own check together, so no query uses a client whose grants were not yet checked. The `cluster_import` event of a connected cluster with such a finding is a warning, also at its first import; its clearing is info.

**Lessons from group-sync-dashboard.** Reviewed at commit d6827c5 ([repository](https://github.com/ephico2real2/group-sync-dashboard)): its cluster-connection design docs, its credential and session docs, and gsd/kube.py, config.py, fleetlogin.py, fleetlookup.py, leader.py and api.py. The dashboard proved most of the rules above on a live lab. Its biggest cost came from logging in to remote clusters with a shared LDAP account, which cmapi avoids entirely.

| What the dashboard found | What cmapi does |
| --- | --- |
| Joining a cluster by logging in to it as one shared LDAP fleet account meant a wrong retry could lock that account, and every cluster with it. It needed a process-wide credential gate, a Lease per account, a terminal stop once the password was on the wire (a locked directory answers 500, not 401), and a daily ping. | No password logins to clusters at all. The baseline creates cmapi's ServiceAccount; the worker authenticates with the current bounded reader token. |
| Polling tokens had no expiry, chosen so nothing ever had to re-authenticate with the shared account; rotation was a manual Rejoin. | Bounded baseline TokenRequest tokens renewed by the worker (seven days requested by default, with a 20% renewal window, halfway through the lifetime at the earliest and ten minutes before expiry at the latest), with the expiry visible as a metric and an alert. |
| Every login left an OAuthAccessToken object on the remote, which needed careful revocation, and a list-and-delete sweep once removed people's own oc sessions. | Nothing to clean up: ServiceAccount tokens create no OAuthAccessToken objects. |
| Connections came from both chart values and Secrets, so precedence rules and a secret-shadows-values finding were needed. | Disjoint fields: the import Secret holds the connection, clusters.yaml holds policy. |
| Generated Secrets were only safe to delete with an exact managed-by value plus UID and resourceVersion preconditions, the way ArgoCD prunes only what it tracks. | The baseline bootstraps the import. The worker patches the token and expiry on its observed Secret version. The operator can refresh it manually with the same version check. |
| Three TLS modes; naming two at once is refused; a failure names the trust store in use and the fix for that mode. | Adopted as-is (the TLS table above). |
| A remote API or proxy echoed the request, putting the bearer token into error messages that were stored and served. Truncating before redacting left half a token behind. | Redact the token and its JSON-escaped forms first, then truncate. |
| One HTTP 200 without an items field was read as "no groups", deleting 60 groups and writing 120 false removal events. | Require items on every list; otherwise the outcome is bad-response. |
| An apiUrl with userinfo made httpx replace the bearer token with Basic auth. | Refuse userinfo in apiUrl. |
| Outcomes are classified by who wrote the error, and a 403 never triggers rotation: the token is valid, the RBAC is not. | Same classification; forbidden names the missing grant. |
| The proxy's skip-auth list drifted from the app's list for six days, so a forged X-Forwarded-User on a static path was recorded as a real person. | cmapi verifies the Keycloak JWT itself and never trusts an identity header. Only /healthz, /readyz and /metrics are unauthenticated, and /metrics is on a separate port; /livez, on that same port, answers 200 with an empty body while the event loop has ticked within 60 seconds. |
| `oc auth can-i` said yes to deleting the user's own OAuth token, but the live call returned 403, because a SubjectAccessReview never sees a token's scope. Unit tests passed because they mocked the API. | Integration tests run against a real cluster and a mock OpenShift API, never only mocks. |
| Asking each remote cluster to authorize every reader (remote-sar) added a failure mode for every call it made, all failing closed to a narrowed view. | One authorization source: Keycloak roles, with the permissions authz-roles.yaml gives them. cmapi never asks a cluster about a person. |
| Patching labels onto RBAC objects was refused by Kubernetes' privilege-escalation check (175 extra rule sets demanded to label one view binding). | cmapi never writes RBAC directly; ArgoCD applies it from Git. |
| A Secret written with oc took up to one discovery interval (300 seconds) to be noticed; one written through the app took seconds. | cmapi lists the import namespace at start and every 300 seconds by default; a watch is not built. |
| Each finding is logged once when it appears and once when it clears, with phase, outcome, action and detail fields shared by the log, API and UI. | Adopted. |
| A leader Lease was required because the store was SQLite on a ReadWriteOnce volume. | PostgreSQL with SKIP LOCKED jobs and an advisory lock for discovery, so cmapi can run several replicas. |
| The TLS modes were proven with a three-certificate mock rig, re-runnable whenever the trust logic changes. | The same rig shape in CI: trusted, private-CA and self-signed mock API servers. |

**Reading users, groups and RBAC.** The identity-read and rbac-read plugins read OpenShift's own objects. Each cluster gets a watch-based cache with a full relist every 30 minutes; the first list is paged at 500 with continue tokens. Reads are served from the cache with asOf and cacheAge, instead of listing every binding in every namespace per call; group-sync-dashboard measured that at about 154 paged requests and had to drop to an hourly cadence. The field rules below are what group-sync-dashboard learned on a live cluster.

| Object | API | Fields read | What to get right |
| --- | --- | --- | --- |
| User | user.openshift.io/v1 users | name, fullName, identities\[\], creationTimestamp | Created at first login. An empty identities\[\] means the User was made by hand and nobody has logged in as it. Names are case-sensitive, so two Users differing only in case are two people. |
| Identity | user.openshift.io/v1 identities | providerName, providerUserName, user.name, creationTimestamp | The earliest Identity is the first login, except for mappingMethod: lookup providers, where an admin created it beforehand. An LDAP providerUserName is a base64url-encoded DN. Identities outlive removed providers, so match them against the providers the OAuth CR still configures. |
| Group | user.openshift.io/v1 groups | users (top level, not spec), the sync-provider label, the sync-time and openshift.io/ldap.uid annotations | users is null when the group is empty and can repeat a name, so de-duplicate and sort it. Match members byte-exact. Attribute a group to its GroupSync by the exact label value \<groupsync>\_\<provider>, never by prefix, which is ambiguous. |
| GroupSync | redhatcop.redhat.io/v1alpha1 groupsyncs | spec.providers\[\].name, schedule, status.lastSyncSuccessTime, conditions | The CRD may be absent, which is a normal state reported as unavailable, not as zero. ReconcileError and ReconcileSuccess both stay True forever; the current state is the newer lastTransitionTime at the current observedGeneration. |
| NamespaceConfig, GroupConfig | redhatcop.redhat.io/v1alpha1 | conditions | The same sticky conditions and the same absent-CRD rule |
| OAuth | config.openshift.io/v1 oauths/cluster | identityProviders\[\].name, ldap.url | The login-gate group sits in the LDAP URL's filter as memberOf or isMemberOf, depending on the directory; match both, case-insensitively |
| RoleBinding, ClusterRoleBinding | rbac.authorization.k8s.io/v1 | roleRef, subjects\[\], labels, annotations | Flatten to one row per subject. A ServiceAccount subject without a namespace takes the RoleBinding's own, as the authorizer does. A subject named twice (OLM does this) is one row. A binding is listed as it is, with whether cmapi made it: the read passes no judgement on one that cmapi did not create. |
| SecurityContextConstraints | security.openshift.io/v1 | users, groups, priority | Access to an SCC comes through its own users and groups fields or through RBAC use on it; report both paths |
| ClusterResourceQuota | quota.openshift.io/v1 | selector, status.total | Team-level quota across namespaces; feeds usage analysis |

**Rules for every read.**

- A 403 on an optional read is reported as unavailable, distinct from an empty list, and named in the response's coverage block. It is never shown as "no users" or "no groups".
- A missing CRD is detected only from a 404 on that CRD's own path, checked at the start of the message. A 500 whose body happens to mention 404 must not read as "operator absent".
- Provenance: a binding carrying cmapi.net/managed was made through cmapi; one carrying the namespace-configuration-operator's labels was made by its templates. The reads show who has what and pass no judgement on an object that cmapi did not create: no finding on it, and no annotation that acknowledges or silences one (the owner's decisions 28 and 29, 2026-12-04 and 2026-12-05; #986).
- Effective access: GET /users/{name}/bindings returns direct grants, grants through each of the user's groups, and SCC access, each marked with its path. For "who can do this here" questions, cmapi can ask OpenShift's own localresourceaccessreviews rather than re-implementing RBAC. That is a query that stores nothing, and it needs an extra create grant on the review resource only. A SubjectAccessReview, if one is ever used, must carry spec.groups: it does not resolve group membership on its own.

## Schemas

Three schemas must agree: the Pydantic models that define the contract, the database that records history, and the Git layout that holds desired state; all three key on clusterId.

**Pydantic models (contract).** Every model inherits ClusterScoped, so a model without a cluster ID cannot be declared.

```python
# cmapi/core/models.py
from datetime import date, datetime
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic.alias_generators import to_camel

ClusterId = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{0,61}[A-Z0-9]$")]
DnsLabel  = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")]

class Api(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

class ClusterScoped(Api):
    cluster_id: ClusterId

ChangeStatus = Literal["pending_approval", "approved", "pr_open", "merged", "awaiting_prune", "rejected",
                       "synced", "failed", "sync_failed", "superseded", "cancelled", "timeout", "reverted", "applied", "merge_failed"]

class ApprovalSlot(Api):
    group: str                    # approving group, e.g. "approver-prod" (token path /cmapi/app-cmapi-rbac-approver-prod)
    count: int
    reason: str

class ApprovalRequirement(Api):
    rule: str                     # e.g. "prod-delete"
    slots: list[ApprovalSlot]     # one per group: 2 approver-prod + 1 approver-platform is two slots
    self_approval: bool
    timeout_hours: int
    reasons: list[str]
    auto: str | None = None       # "auto:<policy>" or "none-required" when approved at plan time
    auto_fallback: str | None = None   # the guard that stopped a matching policy

class Plan(ClusterScoped):
    plugin: str
    kind: str
    action: Literal["create", "update", "patch", "delete"]
    namespace: DnsLabel | None
    name: str
    desired: dict | None          # rendered object; None for delete
    live: dict | None
    diff: str                     # unified diff of the Git file
    approval: ApprovalRequirement | None
    capacity: "CapacityCheck | None" = None
    warnings: list[str] = []

class ChangeRequest(ClusterScoped):
    request_id: str
    plugin: str
    kind: str
    action: str
    namespace: DnsLabel | None
    name: str
    status: ChangeStatus
    requested_by: str             # username from the token; names, email and employee ID stay in the database
    submitted_by_client: str | None   # the service client, when a service submitted on someone's behalf
    pr_url: str | None
    approval: ApprovalRequirement | None
    created_at: datetime
    links: dict[str, str]         # self, events, pr

class NamespaceCreate(ClusterScoped):
    namespace: DnsLabel
    env: DnsLabel
    tier: Literal["small", "medium", "large", "custom"] = "small"
    quota: "QuotaSpec | None" = None
    labels: dict[str, str] = {}
    annotations: dict[str, str] = {}
    expires_at: date | None = None        # optional; 422 expiration-not-allowed when env is prod
    placement_id: str | None = None      # from POST /capacity:place; must match the path cluster, team and env
    on_behalf_of: str | None = None      # username or employee ID; required when a service client submits
    justification: Annotated[str, StringConstraints(min_length=10)]
```

**Database (record).** The seven tables in the requirements doc stay; v2 adds these columns and one table:

```sql
ALTER TABLE change_requests
  ADD COLUMN plugin           VARCHAR(40)  NOT NULL,
  ADD COLUMN idempotency_key  VARCHAR(100) NOT NULL,
  ADD COLUMN base_sha         VARCHAR(64),        -- Git commit the plan read; no ETag is stored
  ADD COLUMN plan             JSONB        NOT NULL;  -- the Plan returned at submit time

CREATE UNIQUE INDEX uq_cr_idempotency ON change_requests (requested_by, idempotency_key);

-- At most one open request per namespace (all of its files): the lock
CREATE UNIQUE INDEX uq_cr_open_namespace ON change_requests (cluster_id, (coalesce(namespace, name)))
  WHERE status IN ('pending_approval', 'approved', 'pr_open', 'merged', 'awaiting_prune', 'sync_failed');

-- Work queue for the status worker (Postgres SKIP LOCKED, no extra broker)
CREATE TABLE jobs (
  job_id      BIGSERIAL   PRIMARY KEY,
  kind        VARCHAR(40) NOT NULL,   -- push_branch, open_pr, open_revert, pr_checks, apply, token_renew, merge, merge_recheck, watch_sync, prune, git_cleanup, git_reconcile, approval_timeout, channel_notify, rejections_prune, usage_sweep, expire_check, capacity_snapshot, webhook_prune, kpi_export, capacity_weekly, placement_backtest, operation_step (one step of an operation on the built-in engine, #26; its state is in the operation_steps table, migration 0013) (capacity jobs here only in embedded mode)
  request_id  VARCHAR(40) REFERENCES change_requests (request_id),
  cluster_id  VARCHAR(63) NOT NULL,
  run_after   TIMESTAMPTZ NOT NULL DEFAULT now(),
  attempts    INT         NOT NULL DEFAULT 0,
  last_error  TEXT,
  done_at     TIMESTAMPTZ
);
CREATE INDEX idx_jobs_due ON jobs (run_after) WHERE done_at IS NULL;
```

**Stored capacity.** cmapi-capacity stores cluster capacity only. Its snapshot job runs every capacity.snapshotInterval per cluster (30 minutes by default, 15 to 60 allowed). Each run writes one row for the whole cluster, one per zone and one per node role. Namespace usage is never stored per interval. When a quota change on an existing namespace is planned, that namespace's last 14 days are read live from Thanos; the daily fleet sweep is in the Usage analysis tab.

```yaml
# config/capacity.yaml
snapshotInterval: 30m        # 15m to 60m: the stored grain of cluster capacity
stepWithinInterval: 5m       # the interval's average and peak are taken over these steps
retentionMonths: 13
perZone: true                # one row per zone; zones come from the API
perRole: true                # worker, infra and master rows
storage: true                # PVC requested and used, where the CSI driver reports it
staleAfterIntervals: 2       # placement refuses a cluster whose newest complete snapshot is older
```

```sql
CREATE TABLE capacity_snapshots (
  cluster_id        VARCHAR(63) NOT NULL,
  taken_at          TIMESTAMPTZ NOT NULL,      -- end of the interval
  interval_seconds  INT         NOT NULL,      -- from capacity.yaml, e.g. 1800 or 3600
  scope             VARCHAR(80) NOT NULL,      -- cluster | zone:<name> | role:worker | role:infra | role:master
  cpu      JSONB NOT NULL,   -- capacity, allocatable, requested, limits, used_avg, used_peak,
                             -- node_used_avg, quota_committed (cores)
  memory   JSONB NOT NULL,   -- the same, in bytes
  pods     JSONB NOT NULL,   -- allocatable, running
  storage  JSONB,            -- requested, used (bytes), where reported
  nodes    JSONB NOT NULL,   -- total, schedulable, not_ready, memory_pressure, disk_pressure
  complete BOOLEAN     NOT NULL,               -- false when any query failed or warned
  PRIMARY KEY (cluster_id, taken_at, scope)
) PARTITION BY RANGE (taken_at);               -- monthly partitions, kept 13 months
```

**Git layout (desired state).** One folder per cluster; each cluster's ArgoCD root Application watches only its own folder. The raw manifest renderer writes plain Kubernetes manifests, one folder per namespace and one file per kind; nothing on the cluster expands them:

```
cluster-configs/
└── clusters/
    └── OCP_GF15/                                  # = gitopsPath in the registry
        ├── argocd/root-application.yaml           # bootstrap: syncs namespaces/ with directory recurse
        └── namespaces/
            └── payments-dev/
                ├── namespace.yaml                 # labels, annotations, optional expiry, Prune=confirm
                ├── resourcequota-payments-dev-quota.yaml        # tier values from config/tiers.yaml, or custom values
                ├── limitrange-payments-dev-limits-cpu.yaml      # the tier's container limits of cpu
                ├── limitrange-payments-dev-limits-memory.yaml   # the same of memory; -limits-storage only if storageLimitRange is on
                ├── serviceaccounts.yaml           # namespace ServiceAccounts
                ├── rolebindings.yaml              # SA grants and SCC grants
                └── token-issuer-rolebinding.yaml  # cmapi-issuer, for sa-tokens (#24)
```

**A delete removes the whole folder (#616).** The plan lists every file of the namespace's folder at any depth, whatever made it: cmapi's manifests, a README, a `.yml` or `.json` manifest, a subfolder (`GitProvider.list_folder`: `git ls-tree -r` in the Git layer, the Git Trees API on GitHub, each subtree on Gitea). Each path is shown as removed in the plan and the dry run, so the approvers see it before anything reaches Git, and the branch removes each one. The root Application syncs the namespaces folder with `directory.recurse: true` and reads `.yaml`, `.yml` and `.json` files, so a manifest left in a subfolder would stay in its desired state after the Namespace is pruned. A path that the folder gains or loses after the plan, or a file that becomes a submodule, supersedes the delete at push_branch, and again at the merge check before the merge: main's full listing must be the plan's removals, and the merged result must hold nothing of the folder. The check after the merge, an empty folder at the merge sha, is for a path that lands during the host's own merge; it leaves the delete sync_failed, and its :retry reads the folder on main before the cluster, so it confirms only an empty folder. The revert of a delete restores cmapi's manifests and names each other path it does not restore, with the commit that holds it (`revert_partial`). A submodule is refused with 409 folder-holds-submodule: its removal also changes `.gitmodules`, outside the folder. The other reads of a folder (the ETag, the plan's base, the renderer's previous files) stay the `.yaml` files directly in it (#578). The decision record is docs/reviews/2026-11-23-issue-616/README.md.

**A delete is planned for one Namespace object (#1051).** The plan reads the Namespace live from the cluster, never from the watch cache, before and after it counts the pods and PVCs, with one client (`Pipeline.delete_facts`), and records its age, its pods, its PVCs and its UID as the fact `namespaceUid`. A read that fails, or an answer that holds no UID, is 503 `cluster-unreachable`; a UID that changed between the two reads is 412 `precondition-failed`: the namespace was deleted and made again while the delete was planned. The delete that a :revert opens and the delete of a rebuilt request read the same way. The expiry check's delete also compares that UID with the one the check read, and a namespace made again since refuses it (412) until the next check. In `apply` mode the prune sends the planned UID and the `resourceVersion` from the deliverer's read of `cmapi.net/managed=true` as delete preconditions (#1202). If the plan holds no UID, cmapi skips the delete and explains why in the request note. If the deliverer finds no namespace under the name, cmapi sends no delete; while the reader still reads one, the two do not read the same cluster (#983), and the request waits with a note that says so. After a 409 the deliverer reads the namespace again. A different UID or a missing managed label stops the prune. If the same UID still has the label, the next poll repeats every check, the smoke workload count too, and uses the fresh version. If the namespace is gone and the 409 named no other UID, the next poll confirms that it is gone, whatever the clock says. Conflicts that go on end in sync\_failed at `syncTimeout`. [Kubernetes checks both preconditions on the Namespace](https://github.com/kubernetes/kubernetes/blob/v1.31.4/pkg/registry/core/namespace/storage/storage.go#L154-L180) (v1.31.4, cited in #1202 on 2026-12-19).

**A name or a manifest that is not UTF-8 (#626).** Git keeps a file name as bytes, and a plan, the API's JSON and the database hold text, so cmapi carries a folder's names and manifests only as UTF-8. A REST host loses such a byte: GitHub's git/trees and Contents answered `caf\xe9.yaml` as `caf\ufffd.yaml`, U+FFFD in its place (measured 2026-11-24), and Gitea's JSON encoder writes the same, so a name that holds U+FFFD is treated as one that is not UTF-8 on every provider. A write or a read of the namespace whose folder holds such a manifest, a delete whose folder holds such a path at any depth, or a manifest whose text is not UTF-8, is 409 folder-not-utf8 with each path in `paths`, each byte that is not UTF-8 shown as `\xNN`, and nothing is planned. A name a change never reads (a subfolder's, a README's) does not refuse it. Such a path that reaches the folder after the plan supersedes the request at push_branch or at pr_checks, the merge check reads such a folder as not the plan's, and a merge whose folder holds one is merged and then sync_failed. In `paths` each backslash is doubled, so each shown path stands for one name only. The decision record is docs/reviews/2026-11-24-issue-626/README.md.

**Several documents in a file, several ResourceQuotas (#250).** A folder file is a YAML stream that may hold several documents. One reader parses every folder file, `kube_yaml.load_all` (each document that is a mapping), and each reader finds the objects it needs by kind, `namespace.yaml`'s Namespace too: before, a `namespace.yaml` with a trailing `---` answered 500. cmapi changes only its own ResourceQuota (`<ns>-quota`; a lone quota of another name is the one that a change of the quota, the tier or the limits acts on) and LimitRanges (`<ns>-limits-<resource>`, and the `<ns>-limits` of before #253, each carrying the `cmapi.net/tier-hash` of a tier's rendering; a team's `<ns>-limits-gpu` without it is kept). A change keeps every other ResourceQuota and LimitRange as Git holds it, in its own named file (D8's move of `resourcequota.yaml` and `limitrange.yaml`, the object unchanged). With several ResourceQuotas and none of them cmapi's, or with one that is not cmapi's and a change of labels, annotations or the expiry, it renders nothing of the tier beside them, and the plan sizes nothing (D9: "Any other request, a change of a label for example, leaves every object unchanged"). With several, a change of the quota or the tier is 409 several-resource-quotas, which names them. A folder file that does not parse, or holds a value that its tag cannot construct (a plain `2026-02-30`), or is nested deeper than the reader can read, is 409 folder-not-yaml on a read, a change and a delete of the namespace, where it was 500 (#680). The decision record is docs/reviews/2026-11-25-issue-250/README.md.

If your cluster-configs repo keeps the existing segment/mnemonic/clusterEnv layout, the renderer maps clusterId to that path instead; the registry's gitopsPath is the only place the mapping lives. *Not built (#766): the folder is always `clusters/<clusterId>`, and a gitopsPath other than that stops the start (#264).*

**Label and annotation conventions.** Every key the API writes or reads lives under cmapi.net/; expiry is cmapi.net/expires-at and cmapi.net/expiry, written only for non-prod namespaces (Kyverno's cleanup TTL is not used).

| Key | Kind | Value | Set by | Used for |
| --- | --- | --- | --- | --- |
| cmapi.net/cluster-id | Label | Cluster ID, e.g. OCP\_GF1 | Renderer, on every object | Joins capacity, usage and audit data; the cluster-ID rule |
| cmapi.net/managed | Label | "true" | Renderer | Marks objects owned through Git; adoption skips them |
| cmapi.net/adopt | Label | "true" | Namespace owner or platform | Opt-in for adoption. It stays on the namespace afterwards and is ignored: `cmapi.net/managed` means adopted |
| cmapi.net/protected | Label | "true" | Platform | Blocks delete through the API |
| cmapi.net/tier | Label | small, medium, large, custom | Renderer | Picks the tier's ResourceQuota and LimitRange values from config/tiers.yaml; target of the tiers-rerender operation |
| cmapi.net/requested-by | Annotation | Requester's email | Renderer | Reports; an email cannot be a label value |
| cmapi.net/requested-by-user | Label | Username part only, e.g. ola | Renderer | Label-selector queries by requester |
| cmapi.net/request-id | Annotation | Last change request ID | Renderer | Links a live object to its history |
| cmapi.net/expires-at (annotation, non-prod only) | Label | Date, e.g. 2026-12-15 | Renderer, from expiresAt; never in prod | expire\_check notices, grace and the expired-namespace delete request |
| cmapi.net/team | Label | Team slug, e.g. payments | Caller (governed, required); ownership and cost, any valid value, not checked against the caller | Ownership, showback, label-selector queries by team |
| cmapi.net/cost-center | Label | e.g. cc-4410 | Caller (governed, optional) | Showback |
| cmapi.net/team-dl | Annotation | Team distribution list, e.g. payments-team@ephico2real.com | Caller (governed, required; format checked, not looked up) | Who to contact: expiry notices, approval requests, rightsizing, attestation. Replaces cmapi.net/owner |
| cmapi.net/env | Label | rnd, dev, qa, uat, prod | Renderer | Environment of the namespace; Kyverno's deny-expiry-in-prod and the approval rules read it |
| cmapi.net/instance | Annotation | nonprod, staging, prod | Renderer, on every object | Provenance: which instance wrote the object |
| cmapi.net/tier-hash | Annotation | 12 hex digits, e.g. dec3e603bf8d | Renderer, on the ResourceQuota and each LimitRange | Which catalog version rendered the tier; differs from the current hash means tier-outdated |
| cmapi.net/beyond-tier | Annotation | Keys with a comma between them, e.g. limitRange.container.max.cpu,limitRange.container.max.memory | Renderer, on the ResourceQuota and LimitRange of a custom-tier namespace, only when the object has such a value | The values of this object that an approved request set beyond the tier. A later change keeps them |

Label values must be 63 characters or fewer and use only letters, digits, dots, dashes and underscores, which is why the email goes in an annotation.

## Labels and annotations

Callers can set any number of labels and annotations on namespaces and service accounts, within limits, as long as they don't touch keys that cmapi, Kubernetes, OpenShift or platform controllers own. Every key belongs to exactly one ownership class, and the class decides who may set it.

| Class | Keys | Set by | Through the API |
| --- | --- | --- | --- |
| System | cmapi.net/cluster-id, managed, request-id, requested-by, requested-by-user, tier, expiry; cmapi.net/expires-at | The renderer | Refused (422 reserved\_key). Tier and TTL change through their own fields. |
| Operator only | cmapi.net/protected | cmapi-operator and above | Refused for requesters (403 forbidden) |
| Platform reserved | kubernetes.io/, \*.kubernetes.io/, k8s.io/, openshift.io/, \*.openshift.io/, argocd.argoproj.io/, \*.kyverno.io/, redhatcop.redhat.io/ | Kubernetes, OpenShift and platform controllers | Refused (422 reserved\_key) |
| Governed | The keys of `requiredLabels`, `requiredAnnotations` and the `keys` of `extraLabels` and `extraAnnotations`: cmapi.net/team (label, required), cmapi.net/team-dl (annotation, required), cmapi.net/cost-center, cmapi.net/app, cmapi.net/rightsizing (labels) | The caller, or cmapi for a key with `value.from` | Allowed; the value is checked against the key's rule |
| Team | Any other key under a prefix of `allowOther`, for each kind | The caller | Allowed within the limits of `allowOther` |

**Key classes live in one file.** cluster-configs/policies/metadata-keys.yaml feeds the Kyverno bundle: cmapi renders a policy for each required or declared key from it (#212, "Policy in one place"), so the same rules run at plan time, in CI and at admission. cmapi reads the same file to label each key's class in GET responses, and the API document (`/openapi.json`) describes the `labels` and `annotations` of a namespace from it.

```yaml
# cluster-configs/policies/metadata-keys.yaml
system: [cmapi.net/cluster-id, cmapi.net/managed, cmapi.net/request-id, cmapi.net/requested-by,
         cmapi.net/requested-by-user, cmapi.net/tier, cmapi.net/instance, cmapi.net/env, cmapi.net/tier-hash, cmapi.net/beyond-tier, cmapi.net/expiry, cmapi.net/expires-at, cmapi.net/token-serviceaccounts]
operatorOnly: [cmapi.net/protected]
reservedPrefixes: [kubernetes.io/, "*.kubernetes.io/", k8s.io/, openshift.io/, "*.openshift.io/",
                   argocd.argoproj.io/, "*.kyverno.io/", redhatcop.redhat.io/,
                   olm.operatorgroup.uid/, openshift-pipelines.tekton.dev/]
# Required and extra keys (#215; docs/02, "Labels and annotations"). Each key takes one of value.from (cmapi sets
# it: namespace, environment, cluster, instance), pattern, enum or format (email-in-domains; url for annotations
# only), and optional namespacePrefix, description and example. A requester never sends a value.from key with
# another value. allowOther admits any other key under a prefix ("" allows unprefixed keys), within the limits.
requiredLabels:
  cmapi.net/team:        {pattern: "^[a-z0-9-]{2,40}$", description: "Ownership and cost; any team, not checked against the caller", example: payments}
requiredAnnotations:
  cmapi.net/team-dl:     {format: email-in-domains, description: "The team's mail list, an address in one of emailDomains", example: payments-team@ephico2real.com}
extraLabels:
  keys:
    cmapi.net/cost-center: {pattern: "^cc-[0-9]{4}$", example: cc-4410}
    cmapi.net/app:         {pattern: "^[a-z0-9-]{2,40}$", description: "Links an app's environments"}
    cmapi.net/rightsizing: {pattern: "^(auto|manual)$", description: "Opt-in to automatic rnd and qa decreases"}
  allowOther: {prefixes: ["", "*.ephico2real.com/"], max: 50}
extraAnnotations:
  keys: {}
  allowOther: {prefixes: ["", "*.ephico2real.com/"], max: 50, maxValueBytes: 4096, maxBytesTotal: 65536}
# Read only when an existing namespace is adopted (story #26): a label and the values that mark a namespace that
# another tool made. A requester cannot set these keys. The owner's decision (#228): the organisation's own
# cluster-configs repository wrote company.net/provisioner: cluster-configs on the namespaces it made.
adoptionLabels:
  company.net/provisioner: {recognise: [cluster-configs]}
sensitiveKeys: [cmapi.net/team, network.ephico2real.com/zone]   # a change adds one approver-platform approval
# The organisation's mail domains, one or more. ephico2real.com is a placeholder. Read by cmapi (plan time)
# and by the Kyverno bundle (CI and admission), so every email-valued governed key is checked the same way.
emailDomains: [ephico2real.com]
# The label that names a namespace's team (#258): a declared label. Left out, it is cmapi.net/team.
teamKey: cmapi.net/team
```

**The four stanzas (#215).** `requiredLabels` and `requiredAnnotations` name the keys that each namespace carries. `extraLabels` and `extraAnnotations` name optional keys in `keys`, and `allowOther` admits any other key under one of its prefixes, within its limits (`max` for each kind; `maxValueBytes` and `maxBytesTotal` for annotations). A key can be a label and an annotation at once, with a rule for each. Each key's rule takes at most one of these, and optional `namespacePrefix`, `namespaceSuffix`, `default`, `title`, `description` and `example`:

| Rule | Meaning |
| --- | --- |
| `value: {from: namespace \| environment \| cluster \| instance}` | cmapi sets the value from the request's target. The key is required and shown in the API document; a create may leave it out (cmapi fills it in) or send the same value, never another and never a removal (`derived_key`) (#479) |
| `pattern` | A regular expression that the whole value matches |
| `enum` | A list of the allowed values |
| `format` | `email-in-domains` (an address in one of `emailDomains`) or `url` (an http or https URL), for annotations only: a label value cannot hold an address or a URL |
| `namespacePrefix: true` | The namespace name starts with the value and a `-` (the owner's mnemonic: `abc-rnd` starts with `abc-`). One key at most |
| `namespaceSuffix: true` | The namespace name ends with a `-` and the value (#479): on the environment key, `abc-payments-dev` on a `dev` cluster, and `abc-payments-rnd` is refused there (`invalid_value` on that key). One key at most |
| `default: {from: <key>}` | A create that leaves the key out gets the value of `<key>`, a sent key of the same kind; a sent value is kept (#479: `cmapi.net/team` defaults to the mnemonic) |

A required key that is missing or empty, or a value that breaks its rule, refuses the plan with one `policy-violation` problem that lists each key and its rule. The loader refuses a file that declares a system, operator-only or reserved key, gives a key two kinds of rule, puts a `format` on a label, gives a limit that is not a whole number, or still has the stanzas `governed` and `team` of the old format: an old file stops the start, so a required key never silently stops being required. `adoptionLabels` names the keys and values that mark a namespace made by another tool (story #26, adoption); a requester cannot set them, whatever `allowOther` admits. The API document carries the keys as schema (#328, `MetadataKeys.json_schema`): `labels` and `annotations` have a property for each key with its rule, the required keys in `required`, and `propertyNames` for the keys that `allowOther` admits; each instance serves its own, and the committed contract is the reference file's. Its examples are the `example` of each key that has one, the filled-in values for the example's target, and the optional `allowOther.example` extra keys (#334, #479). `examples/cluster-configs/policies/metadata-keys.company.yaml` is the owner's sample company configuration (namespace `abc-rnd`: `name` and `company.net/app-environment` derived, `company.net/mnemonic`, `lob` and `cl` required, `company.net/provisioner: cluster-configs` for adoption).

The company example's two optional keys are annotations (the owner's decision on #234): `company.net/mnemonic-group-contact`, an address in `emailDomains`, and `company.net/mnemonic-confluence`, an http or https URL. A request that sends either as a label is refused (`invalid_key`, "... is an annotation"). An existing namespace that carries them as labels keeps those labels when it is adopted, and each is a finding (story #26).

cmapi's own `cmapi.net/env` stays beside a company key such as `company.net/app-environment`: the first is cmapi's system key, which the approval rules, Kyverno and the instance boundary read; the second is the company's label, derived from the same environment (the owner's decision on #215).

The Kyverno policies come from the same stanzas (#212). Not built yet: the portal's form (Wave 6), and a finding for an existing namespace that misses a new required key (the Policies tab, story #26).

cmapi.net/team is required ownership and cost metadata. Any value matching the pattern is accepted from any caller; it is not checked against the caller's roles or groups (mustMatchBinding is retired).

**The team label (#258).** `teamKey` names the label that is a namespace's team: placement's team, the approval fact `team`, the daily auto-approval allowance per team (`maxPerTeamPerDay`), the team's rate-limit bucket and `change_requests.team` all read it, as do the `team` columns of the namespace, quota and expiration lists. It is `cmapi.net/team` when the file has none, so a file written before the stanza keeps its behaviour. A file that names one must declare it as a label in `requiredLabels` or `extraLabels.keys`, or the loader refuses it: a key that no namespace carries would leave the allowance applying to none, silently. The company example has no `cmapi.net/team` and names `teamKey: company.net/mnemonic`, so a namespace's team there is its mnemonic.

**Syntax.** Pydantic checks Kubernetes syntax before policy runs. A key is an optional DNS subdomain prefix of up to 253 characters, a slash, and a name of up to 63 characters that starts and ends with a letter or digit. Label values follow the same name rule or are empty. Annotation values can be any string. cmapi's byte caps sit well under Kubernetes' 256 KiB total because every value lands in Git and in PR diffs. A secret scanner runs in CI on every PR, since annotations are readable by anyone with Git access.

```python
# cmapi/core/metadata.py
import re
from typing import Annotated, Literal

from pydantic import AfterValidator

from cmapi.core.models import Api, ClusterScoped, DnsLabel

_NAME = r"[A-Za-z0-9](?:[-A-Za-z0-9_.]{0,61}[A-Za-z0-9])?"
_PREFIX = r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?(?:\.[a-z0-9](?:[-a-z0-9]*[a-z0-9])?)*"
_KEY = re.compile(rf"^(?:(?P<prefix>{_PREFIX})/)?{_NAME}$")
_LABEL_VALUE = re.compile(rf"^(?:{_NAME})?$")


def _key(k: str) -> str:
    m = _KEY.match(k)
    if not m or len(m.group("prefix") or "") > 253:
        raise ValueError(f"invalid key {k!r}")
    return k


def _label_value(v: str) -> str:
    if not _LABEL_VALUE.match(v):
        raise ValueError(f"invalid label value {v!r}")
    return v


MetaKey = Annotated[str, AfterValidator(_key)]
LabelValue = Annotated[str, AfterValidator(_label_value)]


class MetadataPatch(ClusterScoped):
    """JSON merge patch (RFC 7386): a string sets a key, null removes it, absent keys stay."""
    labels: dict[MetaKey, LabelValue | None] = {}
    annotations: dict[MetaKey, str | None] = {}


class MetadataPut(ClusterScoped):
    """Replaces every governed and team key; system keys are untouched."""
    labels: dict[MetaKey, LabelValue]
    annotations: dict[MetaKey, str]


class KeyState(Api):
    value: str
    owner: Literal["system", "operator", "governed", "team", "unmanaged"]


class MetadataView(ClusterScoped):
    namespace: DnsLabel
    etag: str
    labels: dict[str, KeyState]
    annotations: dict[str, KeyState]
```

NamespaceCreate and the service account create body type their labels and annotations fields with the same MetaKey and LabelValue.

**Endpoints.** The same four verbs exist for namespaces (/namespaces/{ns}/metadata) and service accounts (/namespaces/{ns}/serviceaccounts/{sa}/metadata).

| Call | Effect | Notes |
| --- | --- | --- |
| POST create (namespace or service account) | Sets the initial labels and annotations | Governed required keys must be present |
| GET .../metadata | Every live key with its value and class; keys on the cluster but not in Git show as unmanaged | Returns the ETag of the namespace's Git folder |
| PATCH .../metadata | Merge patch: set, change or remove (null) individual keys | application/merge-patch+json; If-Match required |
| PUT .../metadata | Replaces the whole governed and team set; keys left out are removed | If-Match required |

One request changes one object. The same change across many namespaces is a bulk-migrate operation or a change set, so each object still gets its own plan, PR and audit record.

```bash
curl -s -X PATCH "$CMAPI/clusters/OCP_GF1/namespaces/payments-dev/metadata" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/merge-patch+json" \
  -H "Idempotency-Key: $(uuidgen)" \
  -H 'If-Match: "3f9a1c0b7e2d4a68"' \
  -d '{
        "clusterId": "OCP_GF1",
        "labels": {
          "cmapi.net/cost-center": "cc-4410",
          "app.ephico2real.com/component": "api",
          "app.ephico2real.com/legacy": null
        },
        "annotations": {
          "ops.ephico2real.com/runbook": "https://wiki.ephico2real.com/payments/runbook",
          "ops.ephico2real.com/pager": "payments-oncall"
        }
      }'
```

**Plan and PR.** The Plan lists added, changed and removed keys per class. The PR body shows that table, and the approval engine receives it as facts. A change to a sensitive key adds one approver-platform approval on top of the environment rule.

**Rendering.** The renderer writes labels and annotations as sorted maps on each manifest, system keys first, so diffs stay stable and reviewers see only the keys that changed.

```yaml
# clusters/OCP_GF15/namespaces/payments-dev/namespace.yaml
apiVersion: v1
kind: Namespace
metadata:
  name: payments-dev
  labels:
    cmapi.net/cluster-id: OCP_GF15       # system
    cmapi.net/env: dev
    cmapi.net/expiry: managed            # system; never rendered in prod
    cmapi.net/managed: "true"
    cmapi.net/requested-by-user: ola     # preferred_username from the token
    cmapi.net/tier: medium
    cmapi.net/cost-center: cc-4410       # governed
    cmapi.net/team: payments
    app.ephico2real.com/component: api   # team
  annotations:
    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true   # system
    cmapi.net/expires-at: "2026-12-15"   # optional; extend through POST .../expiration:extend
    cmapi.net/instance: nonprod
    cmapi.net/request-id: req-20261104-2b17
    cmapi.net/requested-by: ola@ephico2real.com   # email from the token
    cmapi.net/team-dl: payments-team@ephico2real.com   # governed, required
    ops.ephico2real.com/pager: payments-oncall
---
# clusters/OCP_GF15/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml
apiVersion: v1
kind: ResourceQuota
metadata:
  name: payments-dev-quota
  namespace: payments-dev
  labels: {cmapi.net/cluster-id: OCP_GF15, cmapi.net/managed: "true", cmapi.net/tier: medium}
  annotations: {cmapi.net/instance: nonprod, cmapi.net/request-id: req-20261104-2b17}
spec:
  hard:                                  # config/tiers.yaml: medium
    requests.cpu: "16"
    requests.memory: 32Gi
    pods: "100"
```

**On the cluster.** ArgoCD compares only the keys in Git. Keys that controllers add later, such as OpenShift's openshift.io/sa.scc.\* annotations or the pod-security sync labels, never show as drift. Removing a key from Git removes it from the cluster when Argo CD is the key's only field manager; the plan says which case holds (Adoption plugin). Namespace Applications use the ServerSideApply=true sync option, so field ownership is explicit when ArgoCD and a controller write to the same object. A key someone changes by hand with oc label is reverted by self-heal if it is in Git. A new key added by hand stays, and shows as unmanaged in GET and in the drift report until a request adopts it into Git.

**Adoption.** Adopting a namespace copies each of its labels and annotations into Git as it is, minus the skip prefixes of adoption.yaml. A key that breaks a rule, and a missing required key, are findings of the adoption's plan, never a block and never a change; a later request is refused only for a key that it changes (Adoption plugin).

**New error codes,** all returned as policy-violation (422) with errors\[\].code set: reserved\_key, invalid\_key, invalid\_value, missing\_required\_key, too\_many\_keys, annotations\_too\_large. operator\_only\_key returns 403 forbidden. Identity and DL checks add three more 422 codes: identity-incomplete (a person's token has no employee\_id claim; automation accounts are exempt), unknown-user (onBehalfOf names nobody, or a disabled user) and invalid-team-dl (not an address in one of the emailDomains listed in metadata-keys.yaml). The DL is format-checked only; cmapi does not look it up or check membership. Namespace names add invalid-namespace-name and reserved-namespace (422) and namespace-exists-unmanaged (409, at create).

## Tiers

A tier is a named size for a namespace: the ResourceQuota and LimitRange cmapi writes into its folder. The catalog is config/tiers.yaml, and one module, core/tiers.py, is the only code that reads it. The planner, the renderer, the capacity check, the approval engine, the quota view, rightsizing and adoption all ask that module; none of them hold tier values of their own.

**The objects.** One file for each object, named after it (#253): resourcequota-\<ns>-quota.yaml, and one LimitRange for each resource, limitrange-\<ns>-limits-cpu.yaml and limitrange-\<ns>-limits-memory.yaml (a container resource of another name gets its own, for example \<ns>-limits-nvidia.com-gpu). Kubernetes enforces every LimitRange of a namespace, but "if two or more LimitRange objects exist in the namespace, it is not deterministic which default value will be applied" ([Limit Ranges](https://kubernetes.io/docs/concepts/policy/limit-range/)), so no two objects set a default for the same resource. Each reader finds the objects by kind, not by file name, and a folder of the old layout (resourcequota.yaml, limitrange.yaml) moves to the named files at its next change, in one commit. The decision record is docs/reviews/2026-11-14-issue-253/README.md.

**Storage LimitRanges: off by default, in code.** The PersistentVolumeClaim item (limitRange.pvc.\*) is rendered as a third object, \<ns>-limits-storage, only when the switch storageLimitRange.enabled is true (the owner: "turn it off by default in code and then provide an override if we want to enforce storage LimitRanges"). No shipped file carries the key. An instance sets storageLimitRange: {enabled: true} at the top of its tiers.yaml, or one environment sets it in environments.\<env>, and inherit passes it on. The value is a strict boolean. With the switch off, the tiers' pvc values are checked at load but not rendered, a custom limitRange.pvc.\* value is refused with 422 policy-violation and the item code storage-limits-off, a pvc value that Git holds from before is dropped at the next change (the plan removes \<ns>-limits-storage), the generated policies have no storage rule, and storage is governed by requests.storage and persistentvolumeclaims only. GET /api/v1/tiers gives storageLimitRange.enabled for each environment. The tier hash covers what is rendered, so turning the switch on or off makes each tier namespace tier-outdated.

**The file.** Six parts. sizable names the quota keys a request may size: requests.cpu, requests.memory and pods, the three the Quotas view tracks. overridable names more keys that a custom-tier request can change (see "Beyond the tier" below). storageLimitRange is the switch above, absent in the shipped files. defaults holds the quota keys and LimitRange every tier gets (PVC count and storage, no LoadBalancer or NodePort Services, container defaults). tiers holds small, medium, large and custom, each with an order, a description and its own values; custom takes its sizable values from the approved request. environments lists, per environment the instance serves, which tiers are offered, any per-tier overrides, the custom bounds, or inherit: another environment (dev inherits rnd). Each instance's file holds only its own environments.

```yaml
# config/tiers.yaml (combined reference; each instance keeps only its environments)
apiVersion: cmapi.net/v1
kind: TierCatalog
sizable: [requests.cpu, requests.memory, pods]
overridable:                                 # a custom-tier request can change these; a value that differs from the tier needs more approval
  [persistentvolumeclaims, requests.storage, services.loadbalancers, services.nodeports,
   limitRange.container.defaultRequest.cpu, limitRange.container.defaultRequest.memory,
   limitRange.container.default.cpu, limitRange.container.default.memory,
   limitRange.container.max.cpu, limitRange.container.max.memory, limitRange.pvc.max.storage]
# storageLimitRange: {enabled: true}       # absent, so off: the pvc values below are checked but not rendered (#253)
defaults:
  quota: {persistentvolumeclaims: "20", requests.storage: 200Gi, services.loadbalancers: "0", services.nodeports: "0"}
  limitRange:
    container:
      defaultRequest: {cpu: 100m, memory: 256Mi}
      default:        {cpu: 500m, memory: 512Mi}
      max:            {cpu: "2",  memory: 4Gi}
    pvc: {max: {storage: 50Gi}}
tiers:
  small:  {order: 1, quota: {requests.cpu: "8",  requests.memory: 16Gi, pods: "50"}}
  medium: {order: 2, quota: {requests.cpu: "16", requests.memory: 32Gi, pods: "100", persistentvolumeclaims: "30", requests.storage: 500Gi},
           limitRange: {container: {max: {cpu: "4", memory: 8Gi}}}}
  large:  {order: 3, quota: {requests.cpu: "32", requests.memory: 64Gi, pods: "200", persistentvolumeclaims: "50", requests.storage: 1Ti},
           limitRange: {container: {defaultRequest: {cpu: 250m, memory: 512Mi}, default: {cpu: "1", memory: 1Gi}, max: {cpu: "8", memory: 16Gi}},
                        pvc: {max: {storage: 200Gi}}}}
  custom: {order: 4, custom: true}           # sizable values come from the approved request
custom:                                      # bounds for custom values
  min:  {requests.cpu: "2",  requests.memory: 4Gi,   pods: "10"}
  max:  {requests.cpu: "64", requests.memory: 256Gi, pods: "500",
         persistentvolumeclaims: "100", requests.storage: 2Ti, services.loadbalancers: "2", services.nodeports: "10",
         limitRange.container.defaultRequest.cpu: "16", limitRange.container.defaultRequest.memory: 32Gi,
         limitRange.container.default.cpu: "16", limitRange.container.default.memory: 32Gi,
         limitRange.container.max.cpu: "16", limitRange.container.max.memory: 32Gi, limitRange.pvc.max.storage: 500Gi}
  step: {requests.cpu: "1",  requests.memory: 1Gi,   pods: "10"}
environments:
  rnd:  {offered: [small, medium, large, custom], custom: {max: {requests.cpu: "32", requests.memory: 64Gi, pods: "300"}}}
  dev:  {inherit: rnd}
  qa:   {offered: [small, medium, large, custom], custom: {max: {requests.cpu: "48", requests.memory: 128Gi, pods: "400"}}}
  uat:  {offered: [small, medium, large, custom],
         tiers: {medium: {limitRange: {container: {max: {cpu: "8", memory: 16Gi}}}}, large: {limitRange: {container: {max: {cpu: "16", memory: 32Gi}}}}}}
  prod: {offered: [small, medium, large, custom],
         tiers: {medium: {limitRange: {container: {max: {cpu: "8", memory: 16Gi}}}}, large: {limitRange: {container: {max: {cpu: "16", memory: 32Gi}}}}},
         custom: {max: {requests.cpu: "128", requests.memory: 512Gi, pods: "1000"}}}
```

**Resolution.** For an environment and a tier, the values are defaults, then the tier, then the environment's override for that tier, merged key by key; custom bounds are the top-level custom block, then the environment's. Each resolved tier gets a hash, the first 12 hex digits of SHA-256 over its resolved quota and the LimitRange values that it renders (no pvc item while the storage switch is off), written as the annotation cmapi.net/tier-hash on the ResourceQuota and on each LimitRange. For the custom tier the hash covers only the catalog's part (non-sizable keys and LimitRange); the sizable values belong to the namespace's approved request.

**Validation.** The whole catalog is resolved and checked when it loads, so no request ever meets a bad tier:

- Environments are exactly the instance's allowedEnvironments; inherit names a real environment and never loops; offered and override names are real tiers; at most one custom tier; orders are unique.
- Every value is a Kubernetes quantity. Every named tier has all sizable keys; the custom tier fixes none of them.
- Sizes grow with order: for each sizable key, small < medium < large in every environment.
- Container limits are ordered min ≤ defaultRequest ≤ default ≤ max, and a container at its max fits the namespace: max ≤ the tier's requests.cpu and requests.memory (for custom, ≤ custom.min).
- Custom bounds use sizable and overridable keys only, min ≤ max, and min and max sit on step.
- An overridable key is not a sizable key, is listed one time, and has a custom.max in each environment. A limit key has the form limitRange.\<container or pvc>.\<min, defaultRequest, default or max>.\<resource>. The custom tier's own value of an overridable key is inside the bounds.
- Across files, every tier named in approval-rules.yaml (for example baseline-rnd-namespace's tiers: \[small, medium\]) exists in the catalog.

At startup an invalid catalog stops cmapi with every problem listed. On reload cmapi keeps the running catalog, logs the problems and sets cmapi\_tier\_catalog\_reload\_failed to 1, shown on the System status panel.

**Loading.** The Helm chart renders the instance's tiers.yaml into the ConfigMap cmapi-tiers, mounted by the API, the worker and cmapi-capacity. core/config watches it and swaps in a new catalog only when the new one validates; the catalog hash is exported as cmapi\_tier\_catalog\_info{hash} and is the ETag of GET /api/v1/tiers. A plan stores the resolved tier (values and hash), not just its name, so a catalog change between approval and commit cannot change what was approved: the commit renders from the plan, and the plan-hash check still holds.

**Where it is used.**

| Step | Call in core/tiers.py | Result |
| --- | --- | --- |
| Plan a create or tier change | resolve(env, tier), quota\_for(env, tier, quota, approved), limits\_for(env, tier, limitRange, hard, approved) | The full spec.hard and the full LimitRange values; each custom value is checked against the bounds and step. A value that Git already holds (approved) is not checked against the bounds again |
| Beyond the tier | beyond(env, tier, hard, limit range), rendered\_overrides(quota object, the LimitRange objects) | Each overridable value that differs from the tier, for the facts beyondTier and beyondTierKeys; and the approved overrides of a namespace, read from the annotation cmapi.net/beyond-tier |
| Capacity and placement | the resolved requests.cpu and requests.memory | The size reserved; an increase reserves only the delta |
| Approval rules | compare(env, old tier, old hard, new tier, new hard, used) | Facts tier, tierChange (up, down, same, to-custom, from-custom, custom), quotaIncreasePct and quotaBelowRequested. `used` is the live ResourceQuota's status.used from the watch cache (Pipeline.quota_used, #256); a lowered sizable bound counts as below when its namespace-wide use exceeds the target or is unknown (fail closed). The rules answer the fact: the threshold `quotaBelowRequested` of approval-rules.yaml, or, in a file where no true threshold reads it, one approver of `defaults.group` |
| Render | render(namespace, cluster, instance, env, tier, request, quota, limits, approved) | The ResourceQuota and one LimitRange for each resource, called by core/render/manifests.py, which writes each to its own file. Each object names its own beyond-tier keys in cmapi.net/beyond-tier |
| PATCH or PUT .../quota | normalise(env, hard) | The named tier when the values equal one exactly, otherwise custom |
| Quota view | is\_outdated(env, tier, rendered hash) | State tier-outdated, a filter on GET /api/v1/quotas |
| Rightsizing | match(env, hard, tolerance 0.10) | Snaps a recommendation to a tier within 10% |
| Adoption | not called | Tier custom with the live ResourceQuota and LimitRange as they are (the owner's decision on #26); the custom tier's bounds only report the values beyond them |

The Kyverno bundle is rendered from the same catalog (#212, "Policy in one place"): a policy for each key's maximum of each environment, and the order defaultRequest ≤ default ≤ max of the LimitRange. The minimum and the step of custom values, and the fit of a LimitRange in its quota, stay in Python.

**Beyond the tier.** The owner's rule of 2026-11-13: approval is the gate of a capability, so cmapi refuses only a value that is not valid, and the approval rules decide the rest. A request on the custom tier can change each key of overridable: the four quota keys that the catalog sets (in quota, with the three sizable keys), and the container limits and, where the storage switch is on, the PVC limit (in limitRange). A key that is left out keeps the tier's value. The decision record, with the research on the storage and network keys, is docs/reviews/2026-11-14-issue-211/README.md.

```json
{"namespace": "payments-dev", "tier": "custom",
 "quota": {"requests.cpu": "4", "requests.memory": "8Gi", "pods": "20", "requests.storage": "500Gi"},
 "limitRange": {"container": {"default": {"cpu": "1", "memory": "1Gi"}, "max": {"cpu": "4", "memory": "8Gi"}}}}
```

- **Not valid, refused.** A pvc value where the storage switch is off (storage-limits-off); a limit key that is not overridable; a value outside the environment's bounds or off its step; values of one resource that are not in the order min ≤ defaultRequest ≤ default ≤ max; a default that differs from its defaultRequest for a resource that cannot overcommit (an extended resource or huge pages); a container max above requests.cpu or requests.memory of the same request; limitRange with a named tier.
- **Beyond the tier.** A value that differs from the tier's value, compared as Kubernetes reads a quantity ("1" equals "1000m"; core/tiers.py qty keeps each digit and rounds up to the nano-unit, as the API server does). The planner sets the facts beyondTier, beyondTierKeys and networkExposure (the new quota has more services.loadbalancers or services.nodeports than Git holds; for a new namespace, more than the tier gives). The reference rules add one approver-platform approval for beyondTier and one more for networkExposure, on top of the environment's rule. Auto-approval covers such a request only when a policy's match says beyondTier: true. When no rule that reads one of the three facts is true for such a request, the engine adds one approver of defaults.group, so a file with no beyond-tier rule does not open the gate. A rule that means no extra approval says add: 0.
- **Shown.** The plan, the dry run and the request (PlanView.beyondTier, ChangeRequest.beyondTier) list each key with the tier's value and the requested value, and the approvals that those rules add.
- **Recorded.** The rendered ResourceQuota and each LimitRange name their own beyond-tier keys in the annotation cmapi.net/beyond-tier, a system key. cmapi.net/request-id on the same object is the request that last changed it.
- **A later change.** PATCH merges quota and limitRange over the values that Git holds, key by key. Only a value that differs from the tier and from Git is beyond the tier again, so a label change on a namespace with approved overrides needs no extra approval. The tier's value removes an override. A change to a named tier drops each override.
- **Network exposure.** The tier's value of services.loadbalancers and services.nodeports stays 0. The reference catalog bounds a custom request at 2 load balancers and 10 NodePorts. services.nodeports also counts the node ports of each LoadBalancer Service. An instance that does not allow the exception removes the two keys from overridable.

**API.**

| Endpoint | Returns | Permission |
| --- | --- | --- |
| GET /api/v1/tiers?environment= | Every offered tier per environment the instance serves (or one), resolved, with hash, plus the custom bounds and the sizable keys. ETag: the catalog hash | Any authenticated caller (namespaces:read) |
| GET /api/v1/tiers/{tier}?environment= | One resolved tier | Same |
| GET /api/v1/tiers/{tier}/namespaces?environment=&state=current\|outdated&limit=&cursor= | Namespaces on that tier with their rendered and current hash, on the shared paging contract | Scoped like GET /api/v1/quotas |
| POST /api/v1/operations with template tiers-rerender | An operation that re-renders outdated namespaces. Built (#26) | operations:run (cmapi-operator) |

Writes keep their shape: POST .../namespaces takes tier and, for custom only, quota and limitRange; PATCH .../namespaces/{ns} with {"tier": "large"} changes tier, and on a custom namespace it merges quota and limitRange over the values in Git; PATCH or PUT .../quota takes the sizable keys only. Refusals are 422 policy-violation with errors\[\].code: tier-unknown, tier-not-offered, quota-with-named-tier (quota sent with small, medium or large), quota-key-not-sizable (a quota key that is not sizable and not overridable), custom-quota-required (a sizable key missing), custom-out-of-bounds (each offending key with its min, max and step), limits-with-named-tier, limit-key-not-overridable, limit-order-invalid and limit-exceeds-quota.

```json
{"catalogHash": "618ae03a131d6626", "sizable": ["requests.cpu", "requests.memory", "pods"],
 "overridable": ["persistentvolumeclaims", "requests.storage", "…", "limitRange.container.max.cpu", "…"],
 "environments": {"prod": {
   "tiers": [{"name": "medium", "order": 2, "custom": false, "hash": "…",
              "quota": {"requests.cpu": "16", "requests.memory": "32Gi", "pods": "100", "persistentvolumeclaims": "30",
                        "requests.storage": "500Gi", "services.loadbalancers": "0", "services.nodeports": "0"},
              "limitRange": {"container": {"defaultRequest": {"cpu": "100m", "memory": "256Mi"},
                                           "default": {"cpu": "500m", "memory": "512Mi"}, "max": {"cpu": "8", "memory": "16Gi"}},
                             "pvc": {"max": {"storage": "50Gi"}}}}, "…"],
   "custom": {"min": {"requests.cpu": "2", "requests.memory": "4Gi", "pods": "10"},
              "max": {"requests.cpu": "128", "requests.memory": "512Gi", "pods": "1000"},
              "step": {"requests.cpu": "1", "requests.memory": "1Gi", "pods": "10"}}}}}
```

**Changing a tier.** A PR to tiers.yaml (approver-platform in CODEOWNERS) changes no namespace by itself; after the rollout, namespaces whose cmapi.net/tier-hash differs show as tier-outdated. An operator then runs the tiers-rerender operation with tier, environments, an optional clusterSelector, batchSize (default 20) and maxOpenPerCluster (default 5). It opens one ordinary update request per outdated namespace: the plan diff shows old and new values, increases go through the capacity check and reserve the delta, a decrease below current use is skipped and listed in the operation report, and the approval rules apply as for any quota change. Namespaces on custom keep their sizable values and their approved beyond-tier values; only the rest of their catalog part re-renders. Any other change of a tier-outdated namespace, a change of a label for example, renders its tier again too, and is sized the same way: every plan takes the old values from the quota that Git holds, never from the catalog, so the capacity delta, quotaIncreasePct and networkExposure count what the catalog added since (#710; the record is docs/reviews/2026-11-26-issue-710/README.md). *Built (#26): the tiers-rerender template (`cmapi/src/cmapi/ops/templates/tiers-rerender.yaml`) selects the outdated namespaces from the watch cache that `GET /api/v1/quotas` reads, and opens each request as a PATCH that sends no change; batchSize caps the run's requests open at once and maxOpenPerCluster those on one cluster. A namespace already current in Git is skipped, and one whose new quota is below what its pods request now (the live quota's `status.used`) is skipped and listed. The record: docs/reviews/2026-12-01-issue-26-operations/design.md.*

**Reference implementation.** cmapi/src/cmapi/core/tiers.py, with tests in cmapi/tests/core/test_tiers.py and cmapi/tests/core/test_limitrange_split.py that load every instance's file, cover refusals and catalog checks, and render the example namespace's resourcequota-payments-dev-quota.yaml, limitrange-payments-dev-limits-cpu.yaml and limitrange-payments-dev-limits-memory.yaml byte for byte.

## Capacity plugin (API side)

The capacity plugin is the API-side gateway to cmapi-capacity and makes no Thanos call itself. It forwards scoped capacity and usage reads to the service, runs the capacity check inside every plan from stored snapshots plus the live watch cache and reservations, and owns placement. Its endpoints are listed under Capacity service and Cluster and fleet capacity below. cmapi-capacity reaches each cluster's Thanos Querier at the thanos-querier Route in openshift-monitoring, or at the optional thanosUrl override in clusters.yaml, with the cmapi-reader token and the reader's own grants in openshift-monitoring from the cluster baseline (the platform's Role cluster-monitoring-metrics-api and get on the Route, #724). The whole path, with its figure, is in docs/21-usage-from-thanos.md.

**Retention limit.** Platform Prometheus keeps 15 days by default, and the in-cluster Thanos Querier has no long-term store behind it, so any window over 14 days silently returns less data. The design therefore uses 7- and 14-day windows from Thanos, and builds anything longer from the stored cluster capacity snapshots. Namespace history is not stored: a quota change reads that namespace's last 14 days live from Thanos. Two alternatives, if needed later:

- **Raise retention** in cluster-monitoring-config (prometheusK8s.retention: 30d) with enough PV size on every cluster.
- **ACM Observability**, if adopted: one hub Thanos endpoint with long retention and a cluster label mapped to clusterId; the ThanosClient switches endpoint and adds the label filter, and no plugin changes.

**Snapshot job.** Each run evaluates every query at the end of the interval, with partial\_response=false and deduplication on. It queries per node, so a single set of queries gives the cluster, zone and role rows: cmapi joins each node to its zone, role and schedulable flag from the API. Average and peak are taken over the interval in 5-minute steps, so a spike between runs is kept. Committed quota comes from the API watch cache, not Thanos, because ResourceQuota status is exact. A failed or warned query marks the row incomplete; it is never written as zero.

| Measure (per node) | Query (\[iv\] is capacity.snapshotInterval) |
| --- | --- |
| Capacity and allocatable | kube\_node\_status\_capacity and kube\_node\_status\_allocatable{resource=\~"cpu\|memory\|pods"} |
| Requests and limits of live pods | sum by (node, resource) (kube\_pod\_container\_resource\_requests (or …\_limits){resource=~~"cpu\|memory"} \* on (namespace, pod) group\_left() max by (namespace, pod) (kube\_pod\_status\_phase{phase=~~"Pending\|Running"} == 1)); pending pods with no node count toward the cluster row only |
| Workload CPU, average and peak | avg\_over\_time / max\_over\_time of (sum by (node) (rate(container\_cpu\_usage\_seconds\_total{container!="", image!=""}\[5m\])))\[iv:5m\] |
| Workload memory, average and peak | avg\_over\_time / max\_over\_time of (sum by (node) (container\_memory\_working\_set\_bytes{container!="", image!=""}))\[iv:5m\] |
| Whole-node usage, including system | node-exporter: rate(node\_cpu\_seconds\_total{mode!="idle"}\[5m\]) and node\_memory\_MemTotal\_bytes − node\_memory\_MemAvailable\_bytes, averaged over \[iv:5m\] |
| Running pods | count by (node) (kube\_pod\_info \* on (namespace, pod) group\_left() (kube\_pod\_status\_phase{phase="Running"} == 1)) |
| Storage | sum(kube\_persistentvolumeclaim\_resource\_requests\_storage\_bytes) and sum(kubelet\_volume\_stats\_used\_bytes) |

Node conditions (Ready, MemoryPressure, DiskPressure) come from the API. The queries use raw metrics, not OpenShift's recording rules (cluster:capacity\_cpu\_cores:sum and the like). Recording-rule names change between releases, and cluster:capacity\_cpu\_cores:sum counts every node's raw capacity rather than schedulable worker allocatable.

**Which data answers which question.**

| Question | Data | Read when |
| --- | --- | --- |
| Can this cluster take a new namespace, or a bigger quota? | Latest complete capacity snapshot, committed quota from the API watch cache, active reservations | Every create and quota change; no Thanos call |
| Is this quota change on an existing namespace justified? | That namespace's usage now, its 7-day average, and its 14-day peak and p95 from Thanos | Once per quota-change plan, cached 10 minutes |
| How has cluster capacity trended, per zone and role? | capacity\_snapshots, 13 months | Reports, forecasting, placement backtest |
| Which namespaces waste quota across the fleet? | Daily fleet sweep, which stores verdicts only | Usage analysis tab |

**Headroom rules.**

- **Request headroom** = allocatable − requested; it shows what pods can still schedule.
- **Quota headroom** = allocatable × overcommit limit − quota committed; it decides whether a new or larger quota fits.
- **Overcommit limit** is set per environment and per resource in config. Proposed for CPU: rnd 2.0, qa 1.5, uat 1.25, prod 1.0. Memory cannot be throttled, and running out of it kills pods, so its limits are tighter: rnd 1.25, qa 1.1, uat 1.0, prod 1.0. The capacity check also returns warn when a cluster's committed memory limits exceed 1.5 × allocatable (1.2 in prod), because limits beyond what the nodes have are what turn memory pressure into OOM kills.
- **Check result.** The check reports `fits` below the warning threshold, `warn` from that threshold through the limit, `exceeded` above the limit, or `unknown` when it cannot measure capacity. The plan keeps that result for approval. cmapi returns 422 `capacity-exceeded` only for a resource that the change raises and that the cluster would commit over its limit; `detail` names that resource. Each resource is judged on its own: on a cluster over its CPU limit, a change that raises memory alone, within memory's limit, is planned, and a label change or a quota reduction that raises neither always is (#1223). Submit and approval apply the same rule. When no matching threshold reads `capacity` and the result is `exceeded`, the engine adds one approver of `defaults.group`. This matches the shipped `warn` threshold. A matching site threshold that reads `capacity` determines the additional count instead, including `add: 0`. Auto-approval policies still require `fits`.
- **Measuring the increase.** A plan compares the rendered quota with Git. For a revert or rebuild, each check at planning, submit and approval counts `max(target − live, 0)` per resource from that check's snapshot (#1221). A restore can add nothing at submit and still need capacity at approval.

Kubernetes [Resource Quotas](https://kubernetes.io/docs/concepts/policy/resource-quotas/#how-kubernetes-resourcequotas-work) says “If creating or updating a resource violates a quota constraint, the control plane rejects that request”. Its [admission evaluator](https://github.com/kubernetes/kubernetes/blob/v1.35.0/staging/src/k8s.io/apiserver/pkg/admission/plugin/resourcequota/controller.go#L554-L617) drops zero deltas “as they will not impact the quota”, then compares the new usage, masked to the resources that the request increases (`quota.Mask(newUsage, quota.ResourceNames(requestedUsage))`), with each one's own hard limit. cmapi keeps its cluster-wide result for the approval rules and refuses a change only for a resource that it raises and that does not fit (sources read 2026-12-21).

**Behaviour under failure.** Namespace creation and placement never call Thanos, so a Thanos outage does not stop them. Placement only refuses a cluster whose newest complete snapshot is older than two intervals (stale-data). A quota change on an existing namespace makes one live query, with a 10-second timeout. If Thanos cannot answer, the plan carries usage: unavailable and the change needs a platform approval rather than failing.

The quota and namespace planners call capacity.check() through core, so capacity can be turned off per environment without touching them; their plans then carry capacity: null and a warning.

## Capacity service (cmapi-capacity)

All Thanos work runs in one long-lived service, cmapi-capacity, deployed as its own pods and writing its own database schema. The cmapi API and worker never call Thanos. A Thanos problem, a heavy sweep or a capacity bug stays in that pod and cannot slow requests.

**What it owns.**

| Work | When | Writes |
| --- | --- | --- |
| Cluster snapshot job | Every capacity.snapshotInterval, per cluster | capacity.capacity\_snapshots |
| Daily fleet sweep | Once a day per cluster, off-peak | capacity.analysis\_sweeps, capacity.namespace\_verdicts, capacity.recommendations |
| Live namespace usage for quota-change plans | On request from the cmapi API, cached 10 minutes | Nothing |
| Retention | Daily | Drops expired monthly partitions |

**Deployment.** Its own Deployment (2 replicas), ServiceAccount, PodDisruptionBudget, resource limits and ServiceMonitor, from the same image as cmapi with a different entrypoint (cmapi-capacity). Both replicas serve the internal read API. Scheduled jobs run on whichever replica holds a PostgreSQL advisory lock per job, so a job never runs twice. The service needs no extra cluster access: it reads the same cmapi-imports Secrets (get, list and watch) and the clusters.yaml ConfigMap, and uses each cluster's read-only cmapi-reader token for Thanos and the API.

**Database: one PostgreSQL, two schemas.** cmapi-capacity owns the capacity schema and is its only writer. The cmapi API's database role can only read it. Requests, approvals and reservations stay in the cmapi schema. Placement runs in the API, reading capacity snapshots and taking its reservation in one transaction under the cluster's advisory lock, so there is no transaction spanning two services. If the schemas ever move to separate databases, placement switches to the read API below and the one cross-schema foreign key (recommendations.request\_id) is dropped.

**Reached only through cmapi.** cmapi-capacity is an internal microservice. It has no Route, no public hostname and no authentication of its own to manage. Callers use cmapi's cluster-first paths. The cmapi API acts as the gateway: it verifies the Keycloak token, checks the role and its environments, then forwards the call to the service. cmapi-capacity trusts nothing but the gateway, and makes no authorization decisions of its own.

| Public path (cmapi API) | Permission and scope check | Forwarded to cmapi-capacity |
| --- | --- | --- |
| GET /api/v1/clusters/{clusterId}/capacity | capacity:read on that cluster | GET /v1/clusters/{clusterId}/capacity: latest snapshot rows for the cluster, its zones and roles |
| GET /api/v1/clusters/{clusterId}/capacity/history?from=&to=&scope= | capacity:read on that cluster | GET /v1/clusters/{clusterId}/capacity/history |
| GET /api/v1/clusters/{clusterId}/namespaces/{ns}/usage?window=14d | capacity:read on that cluster and namespace | GET /v1/clusters/{clusterId}/namespaces/{ns}/usage: live from Thanos, cached 10 minutes |
| GET /api/v1/clusters/{clusterId}/namespaces/{ns}/analysis | capacity:read on that cluster and namespace | GET /v1/clusters/{clusterId}/namespaces/{ns}/analysis: latest verdicts and recommendation |
| GET /api/v1/clusters/{clusterId}/analysis/namespaces?verdict=&kind=&team= | capacity:read on that cluster; results filtered to the caller's namespace patterns | GET /v1/clusters/{clusterId}/analysis/namespaces with the allowed patterns as parameters |
| POST /api/v1/clusters/{clusterId}/capacity/snapshots:run and /analysis/sweeps:run | operations:run on that cluster | POST /v1/clusters/{clusterId}/snapshots:run and /sweeps:run |
| GET /api/v1/capacity and /api/v1/analysis/summary?groupBy=&clusterSelector= | capacity:read; the gateway resolves the caller's scope to explicit cluster IDs and namespace patterns | GET /v1/capacity and /v1/analysis/summary with those IDs and patterns as parameters. `GET /api/v1/capacity` is built; `/api/v1/analysis/summary` is not, and neither is the gateway (`docs/08-code-status.md`, section 4) |

What stays in the cmapi API, because it writes requests or reservations: POST /api/v1/capacity:place, the capacity check inside every plan, and recommendation apply and dismiss.

The quotas planner calls the same namespace usage operation directly, through the backend described below, with the request ID attached.

**Trust between the two, with nothing to manage.**

- **Network:** a ClusterIP Service only. A NetworkPolicy admits the cmapi API and worker pods and the monitoring namespace, and nothing else.
- **Encryption:** TLS from OpenShift's service CA. The service.beta.openshift.io/serving-cert-secret-name annotation issues and rotates the certificate, and the API trusts the injected service CA bundle.
- **Caller identity, with no secret:** the API presents its own projected ServiceAccount token, with audience cmapi-capacity and a 10-minute lifetime, rotated by the kubelet. cmapi-capacity accepts only that ServiceAccount, checked with a cached TokenReview, so a pod that slipped past the NetworkPolicy still gets 401.
- **Context, never authority:** the gateway forwards X-Request-Id and the caller's username and client for logs and audit. cmapi-capacity logs them but never authorizes from them; scope is already applied in the parameters it receives.

**One backend interface, two modes.** The API's capacity plugin calls a CapacityBackend. In remote mode the backend is an HTTP client with timeouts (10 seconds for live usage, 3 for stored reads), one retry on GET, and a circuit breaker. In embedded mode the same interface calls the package in-process. Route handlers never know which mode is running.

```python
# cmapi/plugins/capacity/router.py: the gateway route for live namespace usage
@router.get("/clusters/{cluster_id}/namespaces/{namespace}/usage")
async def namespace_usage(
    cluster_id: ClusterId,
    namespace: DnsLabel,
    window: Literal["1d", "7d", "14d"] = "14d",
    caller: Principal = Depends(require("capacity:read")),
    capacity: CapacityBackend = Depends(capacity_backend),     # remote HTTP or in-process
) -> NamespaceUsage:
    env = await resolve_environment(cluster_id, namespace)     # namespace env, else the cluster's
    roles().require(caller, "capacity:read", env)
    return await capacity.namespace_usage(cluster_id, namespace, window)
```

Errors from the service pass through unchanged as problem+json. If the service cannot be reached, or the circuit is open, the gateway returns 503 capacity-service-unavailable with Retry-After.

**Embedded or remote.** capacity.mode: remote is the production layout above. capacity.mode: embedded runs the same jobs inside the cmapi worker and the usage query in-process, for development and small installs, like the other optional integrations. The code is the same package, cmapi.capacity, in both modes.

**When it is down.**

- Placement keeps working from stored snapshots until a cluster's newest one is two intervals old; then that cluster is excluded (stale-data).
- A quota-change plan gets usage: unavailable and needs a platform approval.
- A missed daily sweep leaves the previous day's verdicts in place, marked with their date.
- CmapiCapacityServiceDown fires when no replica is ready for 5 minutes, and CmapiCapacitySnapshotStale when snapshots age past two intervals.

## Cluster and fleet capacity

Cluster capacity is a first-class resource alongside namespace usage. A cluster's view comes from its latest complete snapshot. A fleet view aggregates those views by any clusters.yaml field (environment, region, zone, datacenter, provider or label), with rules that keep the totals honest: ratios are recomputed, never averaged, and headroom never crosses cluster boundaries.

**The cluster capacity resource.** One view per cluster with three breakdowns: the whole cluster, each zone, and each node role. The cmapi gateway overlays two live figures from its own state: quota committed from the watch cache and capacity reserved by pending requests. The view is therefore current even between snapshots.

```python
# cmapi/capacity/models.py
class ResourceCapacity(Api):                 # one per resource: cpu (cores), memory (bytes), pods
    capacity: float
    allocatable: float                       # schedulable workers only, in the worker role and cluster rows
    requested: float                         # live pods' requests
    limits: float
    used_avg: float                          # over the snapshot interval
    used_peak: float
    node_used_avg: float                     # whole-node usage, including system
    quota_committed: float                   # live, from the watch cache
    reserved: float                          # live, pending requests
    overcommit: float                        # cluster override, else the environment default
    quota_headroom: float                    # allocatable × overcommit − committed − reserved
    request_headroom: float                  # allocatable − requested
    usage_headroom: float                    # allocatable − used_peak
    utilisation: float                       # used_avg ÷ allocatable
    commitment: float                        # (committed + reserved) ÷ (allocatable × overcommit)

class CapacityBlock(Api):
    cpu: ResourceCapacity
    memory: ResourceCapacity
    pods: ResourceCapacity
    storage: dict[str, float] | None = None  # requested, used, where reported
    nodes: dict[str, int]                    # total, schedulable, not_ready, memory_pressure, disk_pressure

class ClusterCapacity(ClusterScoped):
    environment: str
    region: str | None
    zones: list[str]
    labels: dict[str, str]                   # from clusters.yaml metadata
    as_of: datetime                          # end of the snapshot interval
    interval_seconds: int
    complete: bool
    stale: bool                              # older than staleAfterIntervals
    placement_enabled: bool
    cluster: CapacityBlock
    zones_capacity: dict[str, CapacityBlock] # keyed by zone
    roles: dict[str, CapacityBlock]          # worker, infra, master
    zone_failure_headroom: dict[str, float]  # cpu, memory quota headroom with the largest zone removed
    status: Literal["ok", "warn", "critical"]  # against capacity.targets for its environment
```

**Endpoints.** All are on the cmapi API, scoped like everything else, and served by cmapi-capacity behind the gateway.

| Path | Returns |
| --- | --- |
| GET /api/v1/clusters/{clusterId}/capacity | The ClusterCapacity view above |
| GET /api/v1/clusters/{clusterId}/capacity/history?from=&to=&scope=cluster\|zone:\<z>\|role:\<r>&resolution=interval\|1h\|1d | Time series of the same fields |
| GET /api/v1/capacity?groupBy=&clusterSelector=&role=worker | Fleet aggregates for the latest snapshots, one group per combination of groupBy values |
| GET /api/v1/capacity/history?groupBy=&clusterSelector=&from=&to=&resolution=1h\|1d | Fleet aggregates over time |
| GET /api/v1/capacity/forecast?groupBy=&clusterSelector= | Days until each group's commitment crosses its target, from a 90-day trend (roadmap) |

groupBy takes one or more of environment, region, zone, datacenter, provider, cluster and label:\<key>, comma-separated, for example groupBy=region,environment. role defaults to worker, the capacity workloads can actually use.

**Aggregation rules.**

| Field | Rule | Why |
| --- | --- | --- |
| capacity, allocatable, requested, limits, quota\_committed, reserved, used\_avg, node counts | Sum over the group's clusters | Additive |
| utilisation, commitment, request ratio | Recomputed from the summed numerator and denominator | An average of ratios weights a 10-node cluster the same as a 200-node one |
| quota\_headroom, usage\_headroom | Sum of each cluster's headroom, each floored at zero | Capacity cannot move between clusters, so one full cluster must not be offset by another's spare |
| largest\_placement | The largest single cluster's quota headroom in the group | What one new namespace can actually get; the sum overstates it |
| used\_peak | Upper bound: in each time bucket, the sum of cluster peaks; reported as coincident\_peak\_upper | Peaks on different clusters are rarely simultaneous, and the label says so |
| zone\_failure\_headroom | Sum of each cluster's own figure | Each cluster loses its own largest zone |
| status | The worst member status, plus counts per status | One critical cluster must stay visible inside a healthy region |

**Zones across clusters.** A zone key is region/zone, from clusters.yaml metadata, checked against node labels. Two clusters that declare the same region and zone are treated as sharing that failure domain. A groupBy=zone view therefore answers: if us-central-1a fails, which clusters lose capacity, and how much, summed across all of them.

**Freshness and alignment.**

- Every aggregate uses each cluster's latest complete snapshot. Clusters whose snapshot is stale or incomplete are left out and listed under excluded, with the reason and their asOf.
- coverage reports included clusters over matching clusters, so a partial region is never silently reported as smaller.
- Snapshot times are floored to the interval boundary, so history buckets line up across clusters. If the interval changes, history is resampled to the coarser of the two.

**Targets.** capacity.targets in capacity.yaml sets warn and critical levels per environment, for example prod: {commitment: {warn: 0.80, critical: 0.90}, utilisation: {warn: 0.70, critical: 0.85}}. Groups and clusters get a status against them. CmapiCapacityTargetBreached fires per cluster and per region when critical holds for an hour.

**Scope.** Cluster and fleet capacity need capacity:read in the cluster's environment: the totals reveal nothing about any one namespace. A fleet query only aggregates clusters in environments where the caller's roles grant capacity:read, and the response says how many matching clusters were left out.

```json
{
  "groupBy": ["region", "environment"], "role": "worker", "asOf": "2026-11-03T23:30:00Z",
  "groups": [
    {"region": "us-central", "environment": "prod", "clusters": 4, "coverage": 1.0, "status": "warn",
     "statusCounts": {"ok": 3, "warn": 1},
     "cpu": {"allocatable": 2304, "requested": 1480, "usedAvg": 920, "coincidentPeakUpper": 1410,
             "quotaCommitted": 1890, "reserved": 32, "commitment": 0.83, "utilisation": 0.40,
             "quotaHeadroom": 382, "largestPlacement": 148, "zoneFailureHeadroom": 96},
     "memory": {"allocatable": "9.0Ti", "commitment": 0.78, "utilisation": 0.52, "quotaHeadroom": "1.9Ti",
                "largestPlacement": "640Gi"}},
    {"region": "us-central", "environment": "rnd", "clusters": 2, "coverage": 0.5, "status": "ok",
     "excluded": [{"clusterId": "OCP_GF7", "reason": "stale-data", "asOf": "2026-11-03T21:30:00Z"}],
     "cpu": {"allocatable": 512, "commitment": 0.61, "quotaHeadroom": 410, "largestPlacement": 410}}
  ]
}
```

In the example, us-central prod has 382 cores of quota headroom in total, but no single cluster can take more than 148. That second number is the one that answers "can we place a 200-core namespace in this region?"; the answer is no without adding capacity. Aggregates are computed on read from capacity\_snapshots, with an index on (taken\_at, cluster\_id, scope). A materialised hourly rollup is an optional speed-up if fleet history queries become slow.

## Placement

Placement picks the cluster a new namespace should land on and holds its capacity until the namespace is live, so two requests can never both take the last headroom. It decides from three sources, refuses to decide on stale or partial data, and explains every cluster it ranked or excluded.

**Data sources.**

| Source | What it gives | Read when |
| --- | --- | --- |
| capacity\_snapshots | Allocatable, requests, limits, and usage average and peak, per cluster, zone and role | Written every snapshot interval; placement reads the stored rows |
| Kubernetes API watch cache (cmapi-reader) | Committed quota from ResourceQuotas; nodes, zones and schedulable flags | Kept current by watch; read at request time |
| cmapi database | Active reservations | At request time, under the cluster's lock |

Placement makes no Thanos call while a request is being planned. Thanos is read only by the snapshot job.

**Capacity model,** per cluster, per zone and per resource (cpu, memory, pods). Allocatable counts only schedulable workers without NoSchedule taints, from the API node list joined to kube\_node\_status\_allocatable.

- **Committed** is the sum of requests.\* hard quotas, plus the live requests of namespaces that have no quota. A quota's `cpu` and `memory` are the same resources as `requests.cpu` and `requests.memory` ([Resource quotas](https://kubernetes.io/docs/concepts/policy/resource-quotas/)), so they count too; a quota with both counts once, at the smaller value, the bound that quota admission enforces (#393).
- **Committed is known, or the answer is unknown.** When the cluster has no watch cache, its ResourceQuotas have not listed, the API server refuses the reader's ResourceQuota reads (401 or 403), or their watch has had no good read for a relist window (30 minutes), the capacity check answers unknown and not fresh, never a ratio over 0, so the capacity guard stops auto-approval (#393).
- **Reserved** is the sum of active reservations, below.
- **Quota headroom** is allocatable × overcommit − committed − reserved, where overcommit comes from the cluster's placement block or the environment default.
- **Usage headroom** is allocatable − the 14-day p95 of real usage.
- **Zone-failure headroom** (prod only) is quota headroom computed with the largest zone removed, so a placed namespace still fits after losing a zone.

**Accuracy controls.** Each one either excludes the cluster with a named reason or makes the answer more exact.

- At snapshot time: one evaluation instant per run; partial\_response=false and deduplication on; a warned or failed query marks the row incomplete, never zero.
- At snapshot time: if Thanos allocatable and the API node sum differ by more than 5%, the row is marked incomplete (data-mismatch). This catches a scrape gap or a node that just joined.
- At request time: the newest complete snapshot must be no older than two intervals, or the cluster is excluded (stale-data).
- At request time: committed quota comes from the watch cache, so a quota merged since the last snapshot already counts.
- Quotas are parsed with Kubernetes quantity rules. Several ResourceQuotas in one namespace count at the smallest hard value, and a quota cmapi cannot parse counts at the namespace's live requests, with a warning. The live requests are the quota's own `status.used`; the warning is the `quantity-unreadable` problem on the namespace's row of the quota list. A name of the resource that cmapi can read still binds, since Kubernetes enforces both. Only an unscoped managed quota counts this way, since a scoped one is left out of the commitment. If `cpu` and `requests.cpu` (or the two memory names) report different uses, the larger counts. A quantity above 2⁶³−1 is one that cmapi cannot read, like one that does not parse: a hard value or a use, of CPU, memory, pods or any other key, for every reader (#1174). Kubernetes caps a quantity with a binary suffix there and keeps a larger decimal one, so one can arrive.

**The current folder in Git (#1211).** Before sizing a namespace change, a revert or a rebuilt request, `refuse_unread_quota` checks every key of the namespace's own ResourceQuota, the one the change is sized from. Another quota that cmapi manages is kept as Git holds it and counted from the live cluster (`quota_facts`), so it refuses no change. A revert with no ledger estimates the increase from every managed quota in Git now (`_live_committed`), so there each one is checked and refused the same way. In the ledger a managed quota whose `spec` or `spec.hard` is not a mapping is unknown, as an unread quantity is: the capacity check answers unknown and the quota list names the field (`quota_facts`). If `spec.hard` is not a mapping or `read_quantity` cannot read a value, planning stops with 409 `folder-quota-unreadable`. A null `spec` or `spec.hard` is no hard limits, as Kubernetes reads it. A change that renders the quota again is refused, a dry run of a label change too. A change that keeps every quota as Git holds it (an adopted quota on a change of labels, annotations or the expiry, D9) reads none of its values and is not refused (`_plan_namespace`). GET of the namespace still returns 200 and its ETag. A recommendation whose own quota cannot be read remains stale (#1196). For a queued revert the worker records the error and opens no request.

Like `folder-not-yaml`, this is a “conflict with the current state of the target resource” ([RFC 9110 §15.5.10](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.5.10)). Changing the request cannot repair Git. A 422 applies when the server is “unable to process the contained instructions” ([§15.5.21](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.5.21), both consulted 2026-12-21).

**The saved folder (#1199).** A revert checks the saved quotas with the same function in `core/pipeline.py`. `:revert` returns 200 when queued. The worker rejects an unread hard value in the saved folder with an internal 422 `validation-failed`. The error detail names the key and quota. The event retains the first 200 characters of the error while retrying and 300 on the final attempt. Long names can be truncated. For a refused delete revert, the complete warning comes first. If the refusal persists through five attempts, the job ends and the request remains `sync_failed`. Editing Git does not change the saved folder. Use `:retry` only to continue the original change. For a delete, this resumes pruning. If the namespace must be kept, seek operator review. The warning of a refused delete revert is written in `open_revert` (`jobs/open_pr.py`). A branch that holds such a quantity is not rebuilt either (`refused`). While the quota has no `status.used` that cmapi can read, the cluster's capacity is `loading`, the check answers unknown and placement leaves the cluster out, never more headroom than exists (#1175). Each of them reads this from the same totals that it sums.

**Reservations.** Placement takes a reservation inside the same transaction as the capacity check, under a per-cluster advisory lock, so concurrent requests see each other. The reservation ends when the namespace's ResourceQuota appears in cmapi's watch cache of that cluster. Committed quota counts it from then on, so it is never counted twice. It also ends when the request is rejected, cancelled or times out. A revert, and a request rebuilt from its branch, restores a folder over whatever quota is live, so its increase is sized over the live quota and not over Git's. Submit sizes that increase again from the restored quota, under the same lock and in the ledger snapshot that the check sums (`reserve_check`, `core/capacity_backend.py`, #1216). The live quota can still change while such a request waits for approval, for example when the late sync of the lowering that it reverts lands. So its reservation is marked `restore` and records the restored quota as its target, and it is kept even when the increase at submit is 0. Every check that reads it counts the target less the namespace's live quota, never below 0, in place of the stored amount (`held`). Its target is stored rounded up to the millicore and the byte, so that this never counts less than the restore raises. The approval's check sizes the request's own increase the same way and refuses it with 422 `capacity-exceeded` when it no longer fits; a restore that raises nothing at that moment is not refused (`confirm`, #1221). The reservation of a plan keeps the increase that was checked, which is over Git's quota (#710). The column is `restore BOOLEAN NOT NULL DEFAULT false` (migration `0022`), beside the namespace and the two target columns that the table below does not show.

```sql
CREATE TABLE capacity_reservations (
  reservation_id  UUID          PRIMARY KEY,
  request_id      VARCHAR(40)   REFERENCES change_requests (request_id),  -- null while only placed
  cluster_id      VARCHAR(63)   NOT NULL,
  zone            VARCHAR(63),                       -- set when the request pins a zone
  cpu             NUMERIC(12,3) NOT NULL,            -- cores
  memory          BIGINT        NOT NULL,            -- bytes
  pods            INT           NOT NULL,
  created_at      TIMESTAMPTZ   NOT NULL DEFAULT now(),
  expires_at      TIMESTAMPTZ   NOT NULL,            -- 15 minutes while placed; the approval timeout once submitted
  released_at     TIMESTAMPTZ,
  released_why    VARCHAR(20)                        -- observed, rejected, cancelled, timeout, expired
);
CREATE INDEX idx_resv_active ON capacity_reservations (cluster_id) WHERE released_at IS NULL;
```

**Hard filters.** A cluster that fails any of these is excluded, and the reason is returned:

- environment does not match
- not connected or not writable
- placement.enabled is false
- outside the requested region, zones or clusterSelector, or in an environment the caller's roles do not cover
- stale or partial data
- maxNamespaces reached
- does not fit within quota headroom after reservations
- in prod, does not fit within zone-failure headroom

**Score,** 0 to 100 for clusters that pass, with weights in config/placement.yaml:

| Factor | Default weight | Measures |
| --- | --- | --- |
| Quota headroom after placement | 40 | Room left on committed capacity |
| Usage headroom (14-day p95) | 25 | Real pressure, which quota alone hides |
| Balance | 15 | Distance from the fleet's average utilisation in that environment |
| Team affinity | 10 | The team already has namespaces there; can be set negative to spread teams instead |
| Zone spread | 10 | How evenly the cluster's free capacity is spread across its zones |

The total is multiplied by the cluster's placement.weight and capped at 100. Ties go to the lower clusterId, so the same inputs always give the same answer.

**API.** POST /api/v1/capacity:place ranks the candidates and takes a 15-minute reservation on the top one. The create request then carries the placementId, which turns that reservation into the request's own. Reads need capacity:read; creating the reservation needs namespaces:write in the chosen cluster's scope.

```json
{
  "placementId": "pl-20261103-2c81",
  "asOf": "2026-11-03T23:40:00Z",
  "request": {"environment": "prod", "team": "payments", "tier": "medium",
              "cpu": 16, "memory": "32Gi", "pods": 100, "constraints": {"region": "us-central"}},
  "ranked": [
    {"clusterId": "OCP_GF1", "score": 82, "reserved": true,
     "cpu": {"quotaHeadroomBefore": 64, "quotaHeadroomAfter": 48, "zoneFailureHeadroomAfter": 21,
             "usageP95": 0.41}},
    {"clusterId": "OCP_GF2", "score": 67, "reserved": false,
     "cpu": {"quotaHeadroomBefore": 40, "quotaHeadroomAfter": 24, "zoneFailureHeadroomAfter": 3,
             "usageP95": 0.58}}
  ],
  "excluded": [
    {"clusterId": "OCP_GF4", "reason": "stale-data", "detail": "newest kube-state-metrics sample 11m old"},
    {"clusterId": "OCP_GF5", "reason": "zone-failure-headroom", "detail": "needs 16 cores, 9 left without zone c"}
  ]
}
```

**Across the namespace's life.**

| Stage | What placement does |
| --- | --- |
| Create | Place, reserve, open the PR; the reservation ends when the quota appears in the API |
| Quota or tier increase | Checks the current cluster, counting reservations. If it does not fit, it returns 422 capacity-exceeded with the clusters where it would fit, as advice; moving a namespace between clusters is a migration and is never automatic. |
| Approaching expiry | Namespaces expiring within 7 days are reported as soon-free capacity but never counted as free until deleted |
| Delete | Committed quota drops as soon as the API shows the namespace gone; usage drops in the next snapshot |
| Weekly rebalance report | Clusters above their target utilisation, with candidate namespaces to move and where |

**Measuring that it is right.** A backtest job replays 30 days of snapshots. For each placement it checks whether the chosen cluster would ever have exceeded its overcommit limit, and whether a better-scored cluster existed with the data available at the time. The target is zero overcommit breaches. CI runs placement against recorded Thanos responses (golden files) covering stale, partial and mismatched data.

**Metrics:** cmapi\_placement\_requests\_total{result}, cmapi\_placement\_excluded\_total{reason}, cmapi\_capacity\_data\_age\_seconds{cluster}, cmapi\_reservations\_active{cluster} and cmapi\_placement\_backtest\_breaches.

**Usage analysis.** Whether each namespace's quota, requests and real usage agree, the waste between them, and the rightsizing that follows are designed in their own tab: Usage analysis.

## Adoption plugin

Built for one namespace at a time (story #26, criterion 1): `cmapi/src/cmapi/plugins/adoption/router.py` and `cmapi/src/cmapi/core/adoption.py`, with the candidates, the skipped list, `:adopt` and its dry run, the reads of D16 in the delivery jobs, the snapshot as the policies' base (#248), no revert of an adoption, and the Adopt view of the portal's Namespaces tab. Built (#26): `POST .../adoption:scan`, an admin operation of #252 under `adoption:write`. The unmanaged-namespaces report is built (`GET /api/v1/reports/unmanaged-namespaces`, `plugins/reports/router.py:226`, story #27). Not built yet: the namespace admin's SubjectAccessReview path, the worker's comparison after the sync (B4), the in-place change of a named adopted object (B3) and the label removal of D18. The design, with each decision, its reason and its sources, is docs/reviews/2026-11-14-issue-26-adoption/README.md; this section is its short form. The owner decided on #26: opt-in with `cmapi.net/adopt: "true"`, which stays on the namespace and is ignored once it is managed; cmapi reads only the live namespace state from the cluster and stays read-only there; the Namespace, ResourceQuota and LimitRange go to `cmapi-cluster-configs` as raw YAML, as they are, under tier `custom`; values that break a rule, and a missing required key, are adopted and reported, never changed or forced.

![cmapi adopts a namespace that carries the opt-in label. It reads the live Namespace, ResourceQuota and LimitRange from the cluster, drops server-set fields and skipped keys, adds its system keys under tier custom, and lists each difference from the rules as a finding. After approval the bot opens a pull request with the raw YAML; Argo CD applies it, and cmapi checks that only its own keys and the field managers changed. The opt-in label stays, inert.](diagrams/adoption/adoption.light.png)

*The adoption flow, on the owner's sample of an existing namespace. Dashed: designed, not built. The source is `diagrams/adoption/source.html`, drawn by `diagrams/tools/draft-adoption.py`; the picture, this text and the page change together.*

```text
Cluster: Namespace abc-rnd (opt-in cmapi.net/adopt), each ResourceQuota and LimitRange
  1 candidate? opt-in; not excluded; not managed; not tracked by another Argo CD Application
  2 read the live objects from the cluster, with uid, resourceVersion and field managers
  3 drop server-set fields; skip keys only when D3a allows; add cmapi's system keys; tier custom
  4 findings, never changes (a wrong name label; two labels that are annotations now; an adoption label)
  5 approval (built) -> 6 the bot's pull request to cmapi-cluster-configs (built)
    D16: read again at approval, PR opening and the required PR check; stale objects fail, removed opt-in cancels
  7 Argo CD applies the folder: ServerSideApply, FailOnSharedResource, Prune=confirm on each object
  8 the worker checks that only cmapi's keys, the field managers and Argo CD's tracking annotation changed
Not adopted: ServiceAccounts, RoleBindings, SCC grants (they stay unmanaged)
```

**Candidates.** A namespace is one when each step passes: not a built-in exclusion (default, openshift, openshift-\*, kube-\*) or a configured one; not managed already (`cmapi.net/managed`, or a folder in Git: this is what makes the kept `cmapi.net/adopt` inert); not tracked by another Argo CD Application (its `argocd.argoproj.io/tracking-id` names another Application: skipped, with the Application named; the `app.kubernetes.io/instance` label counts only under Argo CD's label tracking); not `Terminating`; and labelled `cmapi.net/adopt: "true"`. `adoptionLabels` of metadata-keys.yaml (#215) only marks a namespace as made by another tool, for the reports; it never selects one, and cmapi never follows it.

**Configuration.** A ConfigMap in the API's namespace (cmapi) on the hub, mounted as a file and re-read on POST /admin/reload:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: cmapi-adoption
  namespace: cmapi
data:
  adoption.yaml: |
    selector:
      label: cmapi.net/adopt
      value: "true"
    exclude:                              # added to the built-in exclusions
      names: [default, openshift]
      patterns: ["openshift-*", "kube-*", "ocp-*", "kubernetes-*"]   # shell globs, lowercase
      labelSelectors:
        - openshift.io/run-level          # key present
        - openshift.io/cluster-monitoring=true
    environments:
      prod:
        patterns: ["vendor-*"]
    clusters:
      OCP_GF1:
        names: [legacy-batch]
    skip:
      # D3a decides which matching keys can be omitted safely; keep others with skipped-key-kept and list their managers.
      keyPrefixes: ["openshift.io/sa.scc.", "kubectl.kubernetes.io/", "kubernetes.io/metadata.name", "pod-security.kubernetes.io/"]
```

Patterns are matched with fnmatch on the full name; exclusions from global, environment and cluster scopes are combined, never subtracted, so a cluster entry can only exclude more.

**What gets adopted.**

| Object | Adopted | Notes |
| --- | --- | --- |
| Namespace | Each label and annotation as it is, minus the skip prefixes when no client-side apply wrote the key (the design, D3a); server-set fields dropped | cmapi adds its system keys (`cmapi.net/managed`, `cluster-id`, `env`, `tier: custom`, `requested-by-user`; annotations `instance`, `request-id`, `requested-by`, `sync-options: Prune=confirm,ServerSideApply=true`). `cmapi.net/adopt` stays |
| ResourceQuota, LimitRange | Each one, as it is, whatever its keys, scopes or item types | Tier `custom`, not mapped to a named tier. Each carries `Prune=confirm`. A value beyond the custom bounds is a finding |
| ServiceAccounts, RoleBindings, SCC grants | No | They stay unmanaged; the plan counts them. Argo CD does not prune an object it never tracked |

Server-set fields (uid, resourceVersion, generation, creationTimestamp, managedFields, status, a Namespace's spec.finalizers) are always stripped. Argo CD adds its `argocd.argoproj.io/tracking-id` annotation on the first sync. Those keys and the change of field managers are the only differences on the live objects; the worker checks it after the sync. A key that a `kubectl apply` wrote under a skip prefix stays in the file, because Argo CD's client-side apply migration would otherwise remove it from the cluster on the first sync.

**Findings, never changes.** The plan checks the Namespace's keys against metadata-keys.yaml and reports each difference: a derived key with another value (for example `name: aao-rnd` on `abc-rnd`), a missing required key, a value that breaks its rule, an empty value, a key that no stanza declares, a label that the stanzas declare as an annotation (kept as it is; the owner's decision on #215), an adoption label, a skipped or kept key, a value beyond the custom bounds, and each policy failure that the base holds. A key that the namespace already had wrong, or lacked, is not checked again while it does not change, in cmapi's plan and worker checks and at admission; each plan lists it until a request fixes it, and it never blocks an adoption or a later request (the owner's decision on #26). With the rendered Kyverno policies in `enforce`, the base at plan time and in the PR check is the approved plan's snapshot, bound to the plan hash and never taken from the PR, as `oldObject` is at admission (#248). cmapi keeps each key in Git that it does not own, such as `company.net/provisioner`, through each later update, and a requester may remove one but not set it.

**Flow.**

1. **Request.** A caller asks to adopt one namespace or scans a cluster. One namespace is self-service (#739, the owner's decision of 2026-11-26 on #26): `namespaces:write` in the cluster's environment, the permission of every change of a namespace, and the approval rules are the gate. The scan is built (`POST .../adoption:scan`, `plugins/adoption/router.py:218`); the namespace admin's SubjectAccessReview path is not built. The request may add the metadata the namespace lacks (`labels`, `annotations`, below).
2. **Plan.** The plugin reads the live objects, drops what is listed above, renders the folder `clusters/<cluster>/namespaces/<namespace>/` and lists the findings. It changes nothing on the cluster.
3. **Approve, then PR.** One request for each namespace, plugin `adoption`, with the findings and the facts `findings`, `beyondTier` and `beyondTierKeys`. The default rules ask one approver of approver-platform, and one more when the plan has findings that a person should judge (`actionableFindingCount`: every finding but `skipped-key`, `not-adopted`, `adoption-label`, `scoped-only` and `uninterpreted-key`, #746); auto-approval never covers an adoption unless a rule names it. Once approved, the bot opens the PR.
4. **Sync.** cmapi reads the objects again on approval, when the bot opens the PR and in the PR check; a changed `uid` or `resourceVersion` fails the request (`adoption-plan-stale`), and removing `cmapi.net/adopt` before the merge cancels it. On merge, the cluster's Argo CD applies the folder with ServerSideApply and FailOnSharedResource. The first sync adds only cmapi's system keys and Argo CD's tracking annotation.
5. **Verify.** The worker compares each live object, field managers included, with the plan's snapshot after Synced and Healthy; any other difference fails the request and names the field. A failed adoption takes no `:revert` (409): a revert would let Argo CD prune objects that existed before cmapi, and each adopted object carries `Prune=confirm`.

**Quotas and LimitRanges, free-form (#251).** Each adopted ResourceQuota and LimitRange is kept raw under its own name, with any content Kubernetes allows (extended resources, `count/<resource>.<group>`, `scopes`, `scopeSelector`, every LimitRange type), one file for each object: `resourcequota-<name>.yaml`, `limitrange-<name>.yaml` (this closes #250). A request names the object it changes and changes it in place, keeping each other field; with one object of a kind the name may be left out. The namespace moves to a named tier only when a request asks for it. The API's quota view returns a list of objects and derived numbers: the hard limit of a key is the smallest `hard` among the quotas with no scope, because each quota is enforced on its own; a scoped quota is shown and not counted; a key that cmapi does not interpret is shown raw, left out of the maths, and reported (`uninterpreted-key`).

**Removing an adopted label later (#251).** An approved request can remove `company.net/provisioner` from Git and from the live namespace (D18). If Argo CD is its only field manager, one removal merge suffices. With a co-owner, the intermediate-value mechanism takes two separate merges: first set `cmapi-removing`, wait for `Synced` and verify in `managedFields` that Argo CD is the sole owner; only then merge the omission and verify that the live label is gone. If ownership is not exclusive, fail with `removal-not-owned` and retain the intermediate value until retry or an approved change. This mechanism is limited to `company.net/provisioner`, requires the intermediate value to pass the instance's rules and policies, excludes reserved prefixes and controllers that still write the label, and shows the intermediate value and duration in the plan. Otherwise the plan says “removed from Git; stays on the cluster” and an operator removes it by hand. B12 also measures the Application-level client-side-apply migration-manager route; D18 prefers it if it works with all fields of that manager preserved in Git. The bulk form is #252's admin operations (Wave 8).

**cmapi's own LimitRanges (#251, the company standard).** A tier namespace gets two LimitRanges, `<ns>-limits-cpu` and `<ns>-limits-memory`, because Kubernetes enforces every LimitRange but picks defaults from several in no fixed order, so no two objects may set the same default. A third LimitRange for storage, `<ns>-limits-storage` (the PVC item's `max.storage`), is behind a switch in tiers.yaml, `storageLimitRange.enabled`, which is off by default in code and in the three instances, whose catalogs carry no such key; an instance or one environment turns it on with `enabled: true` (the owner: "turn it off by default in code and then provide an override"). With it off, a custom `limitRange.pvc.*` value is refused with 422 `policy-violation` and the item code `storage-limits-off`, #212's policies have no storage rule, and storage is governed by the ResourceQuota keys `requests.storage` and `persistentvolumeclaims` only. With it on, the third object is rendered, `limitRange.pvc.max.storage` stays overridable within its bounds, and the policies check it. Built by #253; the decision record is docs/reviews/2026-11-14-issue-253/README.md.

**Endpoints.**

- **GET /adoption/candidates.** Labelled, not excluded, not managed, not tracked elsewhere; marked "recognised" when an adoption label matches.
- **GET /adoption/skipped.** Labelled but skipped, with the rule that matched.
- **POST /namespaces/{ns}:adopt.** Adopt one namespace; supports ?dryRun=true.
- **POST /adoption:scan.** Plan every candidate on the cluster; dryRun=true by default, so a scan never opens PRs unless asked. Built (#26): `adoption:write` in the cluster's environment; at most 25 candidates a call, by name, the rest in `notScanned`; `namespaces` narrows it to some names. `dryRun=false` opens one ordinary adoption request for each candidate whose plan passes (202), each approved by a person; a refused plan is listed with its problem and the others go on. Its Idempotency-Key covers the scan: each namespace's request takes a key derived from it, so the same scan sent again opens none twice (`plugins/adoption/router.py`, `scan`).
- **GET /api/v1/reports/unmanaged-namespaces.** Per cluster: managed, candidates, recognised, unlabelled unmanaged, excluded. Unlabelled namespaces are reported, never adopted. Built (story #27) in the reports plugin, as the module catalog places it, with `reports:read`; each namespace stands as `GET .../adoption/candidates` decides, read from the watch cache.

The three built routes need `namespaces:write` in the cluster's environment (self-service, #739); `adoption:write` stays for #252's admin operations. The candidates list names, for each candidate, the declared keys it lacks (`missingKeys`), with the one value of a key that cmapi fills in or that starts the name. `:adopt` takes optional `labels` and `annotations` for keys the live namespace lacks: each is checked as a change of an existing namespace checks a key it adds (#732), a key the namespace has is 422 `adoption-key-held` (the adoption keeps each key as it is), each key is written to `namespace.yaml` and listed in `metadataDiff` and `adoption.supplied`, and a required one drops its `missing-required-key` finding. Leaving both out is the adoption as before. Later, `GET .../namespaces/{ns}` names what Git still lacks in `git.missingKeys`, and a PATCH adds it. `:adopt` answers 409 `namespace-not-adoptable` for a namespace that is not a candidate, with `rule` (`not-labelled`, `managed`, `tracked-elsewhere`, `excluded`, `terminating`). Its plan carries `adoption`: the objects read with their uid and resourceVersion, the keys under a skip prefix with their field managers, the counts of what stays unmanaged, and the snapshot's hash. The findings are warnings with the codes of the design (D6, D17), and `policy-ratcheted` for each Kyverno failure that the snapshot holds. The request is plugin `adoption`, action `adopt`; the approval floor of `core/approvals.py` gives it one approver of `defaults.group` when no rule gives one, and no auto-approval policy covers it unless its `match.plugin` is `adoption`.

**RBAC.** The adoption plugin adds create on subjectaccessreviews (authorization.k8s.io) to each cluster's read ClusterRole, for the namespace-admin check.

## Approval rules engine

**Superseded in part.** cmapi is now the record of approval: requests wait in pending\_approval and only approved requests are opened as bot PRs, merged when CI passes. Git reviews, approval labels and the reviewer-counting CI check described below are replaced by POST /requests/{id}:approve and the cmapi check (approved request ID, plan hash). The rules engine itself is unchanged.

The n8n approval logic becomes one YAML file evaluated at plan time; the strictest matching rule wins, and the result rides into the PR where the Git host enforces it.

```yaml
# config/approval-rules.yaml
defaults: {required: 0, group: approver-platform, timeoutHours: 24, selfApproval: false}

environments:
  rnd:  {create: 1, change: 0, delete: 1, selfApproval: true,  timeoutHours: 8}   # create waived by baseline-rnd-namespace
  dev:  {create: 1, change: 0, delete: 1, selfApproval: true,  timeoutHours: 8}   # rnd's settings until dev's are agreed
  # each instance's file holds only its allowedEnvironments: nonprod rnd, dev; staging qa, uat; prod prod
  qa:   {create: 1, change: 1, delete: 1, group: approver-qa,     timeoutHours: 24}
  uat:  {create: 1, change: 1, delete: 1, group: approver-uat,    timeoutHours: 24}
  prod: {create: 1, change: 1, delete: 2, group: approver-prod, timeoutHours: 48}

namespacePatterns:              # first match wins; can raise or waive
  - match: "critical-*"
    required: 2
    group: approver-platform
    reason: Critical namespace pattern
  - match: "temp-*"
    waive: [create, change]
    reason: Temporary namespace

thresholds:                     # facts come from the planner and the capacity plugin
  - when: quotaIncreasePct > 100
    add: 1
    group: approver-platform
  - when: requestToPeakRatio > 3   # namespace peak over 14 days, read live when the change is planned
    add: 1
    reason: Possible over-provisioning
  - when: capacity == "warn"
    add: 1
  - when: quotaBelowRequested       # a decrease below what pods already request
    add: 1
  - when: beyondTier                # a custom-tier value that differs from the tier (see Tiers, "Beyond the tier")
    add: 1
    group: approver-platform
    reason: Value beyond the tier
  - when: networkExposure           # the request raises services.loadbalancers or services.nodeports
    add: 1
    group: approver-platform
    reason: Network exposure
  - when: sensitiveKeyChanged       # a sensitiveKeys entry in metadata-keys.yaml changed
    add: 1
    group: approver-platform
  - when: expirationBeyondLimits    # past 180 days from creation, or make permanent
    add: 1
    group: approver-platform
  - when: action == "delete" and reason != "expired" and (namespaceAgeDays > 90 or pods > 20 or pvcs > 10)
    add: 1

protected:                      # never deletable through the API
  labels: ["cmapi.net/protected=true", "do-not-delete=true"]
```

**How it runs.**

1. The planner returns facts (action, environment, namespace age, quota increase, usage ratios, capacity result).
2. The engine applies environment, then pattern, then thresholds, then any auto-approval policy and its guards, and returns an ApprovalRequirement: rule name, required count, approving group and every reason.
3. Core stores it in the approvals table and the request waits in pending\_approval; approvers act through POST /requests/{id}:approve or :reject (see Approval of record in Design and Architecture). A decision is a person's: a service client, an automation account (a holder of the bot role) and a token that names no person are refused with 403 person-required, whatever roles and groups they hold. A person who holds cmapi-onboarding is not one of them. Nothing is written to Git until the count is met.
4. Once the count is met the request is approved and the bot opens the PR. The Git host's CI runs the Kyverno bundle and kubeconform (on GitHub, the configuration repository's Actions jobs `ci/kubeconform` and `ci/kyverno`), and `cmapi/check` confirms that the request is approved and the PR head matches the plan. The worker posts `cmapi/check` alone and never a `ci/*` context, so the CI it waits for comes from a runner it does not hold (#60). It reads CI from the Actions API, not from commit statuses, which its own token can post: the jobs of one workflow file (`instance.git.ciWorkflow`, `ci.yml` by default) in its `pull_request` runs on the approved head, so a job of the same name in another workflow or in a push run is not CI, and CI of another head is never credited to the approved one. Requiring the checks for every merge, the bot's included, needs branch protection with `ci/*` pinned to the GitHub Actions app (#227). The Gitea stand-in has no runner: there the worker still posts all three (#85 retires it).
5. A timeout job marks a request still in pending\_approval as timeout after timeoutHours; no PR exists yet, so nothing in Git changes.

Rule changes are PRs to this file and are versioned with the API; every ChangeRequest records the rules version it was evaluated against.

**Auto-approval.** Baseline requests that the platform team has decided need no human, such as a small rnd namespace or a team label change, can approve and merge themselves. It is off unless switched on, and it can be switched off at three levels.

| Switch | Where | Effect |
| --- | --- | --- |
| Master | autoApproval.enabled in approval-rules.yaml | false: every request follows the normal rules |
| Per policy | policies\[\].enabled | Turns one baseline off and leaves the rest |
| Kill switch | POST /api/v1/admin/auto-approval:pause and :resume (cmapi-admin) | Takes effect immediately, without a PR, and overrides Git until resumed. Stored in the database with who paused it and why; shown on GET /api/v1/admin/integrations and in every affected PR. For incidents and audits. |

```yaml
# config/approval-rules.yaml (continued)
autoApproval:
  enabled: true
  maxPerTeamPerDay: 20                 # beyond this, the team's requests go to human approval
  policies:
    - name: baseline-rnd-namespace
      enabled: true
      match:
        plugin: namespaces
        actions: [create]
        environments: [rnd]
        tiers: [small, medium]
        clusterSelector: {matchLabels: {region: us-central}}   # optional
    - name: team-metadata
      enabled: true
      match:
        plugin: metadata
        actions: [patch, update]
        environments: ["*"]
        keyClasses: [team]             # only team keys; a governed or sensitive key falls back
    - name: baseline-sa-grants
      enabled: false                   # written, not yet switched on
      match:
        plugin: sa-grants
        actions: [create]
        environments: [rnd, qa]
        clusterRoles: [view, edit]
      requester:
        clients: [svc-payments-ci]      # optional: only these callers qualify
```

**Guards that no policy can switch off.** A request matching a policy still goes to humans when any of these holds:

- The action is a delete, other than the delete that follows an expiry grace period (a policy whose match says reason: expired, such as expired-namespace, which has its own guards). The same holds for a request with a value beyond its tier (beyondTier), unless the policy's match says beyondTier: true (the guard is beyond-tier).
- The request was rebuilt from Git after a database restore (the guard is rebuilt): its approval was lost with the database, so people approve it again.
- A namespace pattern or threshold added approvals: capacity warn, request-to-peak ratio, quota increase over 100%, a sensitive label key, or a critical-\* namespace.
- Placement or the capacity check is anything other than fits on fresh data.
- The Plan has warnings.
- The team has used its daily allowance.

CI must still pass: auto-approval replaces the human review, not the checks.

**How it runs.** The engine returns ApprovalRequirement with requiredCount 0, autoApproved true and the policy name. Core then:

- approves the request in cmapi, so the bot opens its PR straight away;
- turns on the Git host's auto-merge, so the PR merges the moment the checks pass;
- has the cmapi check pass, since the request is approved and the PR head matches the plan hash;
- records an approvals row with approver auto:\<policy> and an auto\_approved event.

Where branch protection is available, the intended merge requirements are CI, `ci/kubeconform` and `ci/kyverno` required from the GitHub Actions app (`checks[].app_id`, #60), and `cmapi/check`. Decided 2026-12-01 (#227): the lab's config repository has no branch protection, and the risk is accepted. A request PR can change the workflow that runs the checks (#764). A PR head that differs from the approved head fails the request with a head_moved event. The bot's token needs Actions: Read. Approval of a namespace request takes place in cmapi. A dry run shows whether the request would be auto-approved and, if not, which guard stopped it.

**Changing the policies.** approval-rules.yaml is owned by approver-platform in CODEOWNERS. A PR that adds or widens a policy reaching prod needs two of them. cmapi\_auto\_approvals\_total{policy, environment} and cmapi\_auto\_approval\_fallbacks\_total{guard} show how often each baseline is used, and which guard sends requests back to humans.

## Policy in one place

Every object rule is rendered once as a Kyverno policy and checked at three points: the API at plan time, CI on the PR, and admission on the cluster. cmapi's own checks run as well, so a request is checked the same way when Kyverno is off (#213). **cmapi's own checks are the refusal; Kyverno audits by default (#342).** The owner, 2026-11-17: "Kyverno should be in audit mode. The core logic like we said should be in the cmapi core logic itself." A body that breaks a name, tier or metadata rule gets `422` from cmapi in every mode and with `engine: none`. In `audit` Kyverno's findings are warnings at plan time, warnings on cmapi request PRs and PolicyReport results at admission. The config repository fails audit violations on other PRs (#429). In `enforce`, a violation fails the PR check and is refused at plan time and admission.

| Checkpoint | How it runs | What it does in `audit` (the default) | What it stops in `enforce` |
| --- | --- | --- | --- |
| API plan | cmapi's own checks, then kyverno apply on the rendered manifests, from the CLI baked into the image | cmapi refuses a bad request; a Kyverno finding is a warning on the plan, and on the 422 beside cmapi's errors | Bad requests, before any PR exists |
| `ci/kyverno` on the PR | Apply the environment's rendered bundle to the merge tree | Warns on cmapi request PRs. Fails a violation on other PRs | Fails a violation on every PR |
| Cluster admission | The rendered policies of the cluster's environment, synced by its policies Application; the instance's mode gives Deny, or Audit and Warn | Admits; records the failure in the PolicyReport and returns a warning to the client | Changes that bypass Git entirely |

The workflow recognises cmapi's single-commit request branch by the commit author and matching request trailer. Every PR fails if a policy cannot be evaluated. See the [PR check decision](reviews/2026-11-20-issue-429/README.md) for the branch checks and the limits of unsigned commit metadata.

**Kyverno is optional (#213).** One setting for each instance, `policy` in `instance.yaml` (chart value `instance.policy`), gives the engine and a mode for each environment. cmapi works with or without Kyverno: its own checks (names, tiers, bounds, metadata keys) never depend on it.

```yaml
policy:
  engine: kyverno          # kyverno | none
  mode: audit              # the mode of each environment that `environments` does not name
  environments:
    prod: {mode: enforce}
```

| Mode | Plan time in cmapi | Rendered policies (cluster), with #212 | CI on the PR |
| --- | --- | --- | --- |
| `audit` (the default, #342) | A Kyverno finding is a warning on the plan and the dry run. The request goes on to approval, and the warning keeps the auto-approval rules from applying, so an approver sees it | `validationActions: [Audit, Warn]` | Warns on cmapi request PRs. Fails a violation on other PRs |
| `enforce` | A Kyverno finding refuses the plan (`policy-violation`) | `validationActions: [Deny]` | Fails |
| `off`, or `engine: none` | No Kyverno run; kubeconform and cmapi's own checks still run. cmapi needs no kyverno binary | No policies | Reports that Kyverno is off for the environment |

When a served environment runs Kyverno (`enforce` or `audit`) and the image has no kyverno binary, cmapi does not start (`PolicyEngineMissing`): a missing binary is a configuration error, not a refusal of every plan. A missing binary found while planning stays an error in each mode. `GET /api/v1/admin/integrations` reports the engine, each environment's mode and the Kyverno version that the image pins (v1.20.0, the least version the clusters must run, docs/11); the metric `cmapi_policy_mode{environment, mode}` is 1 for each. A change of an environment's mode is a change of the instance's configuration and gets the platform group's review; GitHub enforces that review only with branch protection (#227). The policies are `policies.kyverno.io/v1`, which the 1.20 CLI applies. With `CMAPI_KYVERNO_VERSION` set, as the image sets it, cmapi does not start with another CLI version. The decision record is `docs/reviews/2026-11-14-issue-213/`. Each rendered policy takes its `validationActions` from the mode, and an `off` environment gets no policies (#212).

**The bundle is rendered, not written (#212).** `core/policygen.py` renders it from the instance's own configuration: `metadata-keys.yaml`, `tiers.yaml` and the `policy` of `instance.yaml`. Nobody edits a policy. Each value is a CEL literal in the policy, and each check is its own `ValidatingPolicy`, because Kyverno reports only the first failed validation of a policy. Each message names the key, the offending value and the configured value: "requests.cpu 40 is above the rnd maximum of 32; a bound of tiers.yaml, which approval does not lift". The decision record, with the two independent designs and their measurements, is `docs/reviews/2026-11-14-issue-212/`.

| Family | Object | What each policy checks |
| --- | --- | --- |
| `cmapi-metadata-<env>` | A managed Namespace | One required or declared key of metadata-keys.yaml: present and not empty, its `pattern`, `enum` or `format`, `namespacePrefix`, a derived key equal to its source; `cmapi.net/cluster-id` and `cmapi.net/managed` present; `cmapi.net/env` equal to the folder's environment; and the keys that no stanza declares (#333): no key that `classify` calls `disallowed`, at most `allowOther.max` other keys of each kind, and the annotations within `maxValueBytes` and `maxBytesTotal` |
| `cmapi-quota-<env>` | A managed ResourceQuota | One key at or below the environment's maximum (`quantity()`, so `40000m` is `40`) |
| `cmapi-limits-<env>` | A managed LimitRange | One `limitRange.*` key at or below its maximum; container `default` not below `defaultRequest`, `max` not below `default` |
| `deny-expiry-in-prod` | Every Namespace of a prod cluster | No `cmapi.net/expires-at`, `cmapi.net/expiry` or `cleanup.kyverno.io/ttl`, as before |

**What stays in Python.** Who may send a key: a requester never sends a system, reserved or adoption key, and only `cmapi-operator` an operator-only one. The object does not say who wrote a key, and a live namespace carries keys that cmapi's renderer, the platform and operators add, so the policies allow those classes and refuse only a key that is in none of them (#333). Checks that need more than one object or outside data: the namespace already exists, an open change request on the object, capacity headroom, the minimum and step of custom values, the fit of a LimitRange in its quota, approval facts, and the caller's namespace-admin check.

**A value that Git already holds is not refused.** The bounds of tiers.py do not check an approved value again, so a later, lower bound does not refuse a namespace that was approved before it. The bundle does the same. At admission, an UPDATE that keeps a key's value from `oldObject` passes. At plan time and in the worker's PR check, where the CLI always evaluates as CREATE, cmapi drops a failure on a key whose value the previous version in Git holds; `env/<env>/index.json` maps each policy to its key. This lets an adopted namespace keep its values through its first sync (#26). The config repository's standalone `ci/kyverno` evaluates every namespace folder without that previous-version comparison. A background scan has no `oldObject` (Kyverno builds its request as a CREATE), so each policy that keeps a value this way has `evaluation.background.enabled: false` and reports at admission only; without it a scan reported each kept value as a failure in the PolicyReport (#345, `docs/reviews/2026-11-17-issue-333/`).

**Keeping it offline.** Every value lives inside the policies, not in ConfigMap lookups, so the CLI evaluates them with no cluster access and gives the same answer the cluster will. A ConfigMap read with `resource.Get()` works offline only with a context file, and the live ConfigMap could differ from the approved plan (#212, M6, M7).

```
cmapi-cluster-configs/
└── policies/
    ├── metadata-keys.yaml            # configuration, read by cmapi; not applied
    └── env/<env>/                    # rendered for each environment that is not off; synced only to its clusters
        ├── cmapi-metadata-<env>.yaml
        ├── cmapi-quota-<env>.yaml
        ├── cmapi-limits-<env>.yaml
        ├── deny-expiry-in-prod.yaml  # prod only
        └── index.json                # policy -> key and rule; not applied
```

Each cluster has a policies Application beside its namespaces Application. It syncs only `policies/env/<its environment>/*.yaml`, with prune, so a namespace's own `cmapi.net/env` cannot choose looser bounds, and an environment that becomes `off` loses its policies (`examples/cluster-configs/clusters/OCP_GF15/argocd/policies-application.yaml`). Each instance renders the folders of its own environments: `cmapi-tools policies render --config-dir <instance> --metadata-keys <file> --out policies`. `cmapi-tools policies check`, with the same arguments, fails when a file differs from the render. This repository's tests run it on the example bundle; the workflow of cmapi-cluster-configs that runs it comes with #244.

**Bundle identity (#244, S1).** For each environment, cmapi hashes the sorted `[name, digest]` pairs of its generated ValidatingPolicies. Version 1 uses SHA-256 over compact UTF-8 JSON with sorted keys and a `format` field of `1`. An empty bundle has a null hash. The Git helper recomputes each document's digest in the marked YAML files and flags `tampered` if an annotation disagrees. The live hash uses the annotations observed on the cluster. A live spec edit that keeps its digest annotation is invisible to this comparison.

`GET /api/v1/policies/results` returns `hashes.rendered`, `hashes.live` and `hashState` for each cluster. Equal hashes give `current`, different hashes give `drift`, and an empty render and live bundle give `off`. A disabled engine or mode also reports `off`. An unavailable policy list or a reports state outside `ok`, `drift` and `capped` otherwise gives `unknown`; `capped` only says that report rows were dropped, and the policy list is still complete. The API has no Git hash in S1, so `behind` (live matches Git while the render differs) cannot occur yet.

`GET /api/v1/policies` (#26, criterion 2: "Policies show bundle versions and failing resources") is the bundle itself, from the same read of each cluster's cache: each cluster's view as above, and for each policy of the environments in scope its version (`digest`, the render's `cmapi.net/policy-digest`), on each cluster whether it is there (`live`), whether it is the render's version (`current`) and whether Kyverno has it `ready`, its counts, and the resources on managed namespaces that it fails, warns or errors on (`failing`, at most 20, `failingTotal`). A value that cannot be known is null, never `false` or zero (`plugins/policies/router.py`, `bundle`). The "bundle tag" of docs/01 is the bundle hash of #244: the render's hash against the hash of the digests on the cluster.

At plan time cmapi renders the bundle in memory from its running configuration, adds any hand-written policy of `/etc/cmapi/policies`, and runs one `kyverno apply` with a JSON report on the Namespace, ResourceQuota and LimitRange. A violation is a finding of source kyverno: a warning in `audit`, an error in `enforce`. An evaluation error, a run with no report, and a policy that gives no result for a file that it matches are findings of source cmapi, errors in each mode. In `enforce` a Kyverno failure maps to the policy-violation problem type, with the policy name in errors. A body that cmapi's metadata check refuses is still rendered and validated, so its policy-violation lists the validator's findings in `findings` beside cmapi's `errors`; a validator refusal lists the warnings of the same run there too.

**The warning guard of auto-approval stays (#342).** With cmapi's checks complete, a Kyverno warning on a body that cmapi passes means Kyverno is stricter than cmapi: a hand-written policy of `/etc/cmapi/policies` that cmapi does not model, or a rendered policy that disagrees with the Python checks, which the agreement tests (#333) must catch. Either way the cluster will report the namespace in its PolicyReport, so a person approves it rather than a policy; the fallback is counted in `cmapi_auto_approval_fallbacks_total{guard="warnings"}`.

Not built here: the bot's pull request when the configuration changes, and the bundle hash in each plan (#244); a PolicyException for each approved beyond-tier value at admission, an owner choice (#242); a policy for each cluster for a key derived from the cluster (#243). The ServiceAccount subject rule, the ClusterRole and SCC allowlists and the protected-namespace delete block are not rendered yet; cmapi's own checks of the first three are built (story #23, `core/access.py`), and their Kyverno policies are #899.

## Observability

The API exposes /metrics for OpenShift user workload monitoring, ships dashboards (Perses in the OpenShift console by default, Grafana optional) and a PrometheusRule; the current set of eight dashboards, alerts, KPIs and the self-reported system metrics (cgroup memory, CPU and throttling per component, event-loop lag, database pool, size, connections and backups) is under Observability, KPIs and dashboards in Design and Architecture, and this section keeps the detail, and logs JSON with clusterId and requestId on every line.

**Metrics.** prometheus-fastapi-instrumentator covers HTTP; prometheus\_client covers the rest. Prefix cmapi\_. Labels stay low-cardinality: cluster\_id, plugin, kind, action, status; never namespace, user or request ID.

| Metric | Type | Labels | Answers |
| --- | --- | --- | --- |
| cmapi\_http\_requests\_total | counter | route, method, status | Traffic and error rate |
| cmapi\_http\_request\_duration\_seconds | histogram | route, method | API latency |
| cmapi\_change\_requests\_total | counter | cluster\_id, plugin, kind, action, status | Volume and outcomes |
| cmapi\_change\_lead\_time\_seconds | histogram | cluster\_id, plugin, action | Submit to synced |
| cmapi\_approval\_wait\_seconds | histogram | cluster\_id, rule | Time waiting on reviewers |
| cmapi\_open\_change\_requests | gauge | cluster\_id, status | Backlog |
| cmapi\_validation\_failures\_total | counter | plugin, code | Which rules users hit |
| cmapi\_git\_operations\_total / \_duration\_seconds | counter / histogram | provider, op, result | Git host health |
| cmapi\_cluster\_api\_calls\_total / \_duration\_seconds | counter / histogram | cluster\_id, verb, result | Cluster API health |
| cmapi\_cluster\_reachable | gauge (0/1) | cluster\_id | Per-cluster reachability |
| cmapi\_thanos\_query\_duration\_seconds | histogram | cluster\_id, result | Thanos health (exported by cmapi-capacity) |
| cmapi\_sync\_drift\_total | counter | cluster\_id | OutOfSync with no open request |
| cmapi\_token\_issuances\_total | counter | cluster\_id, result | SA token use |
| cmapi\_jobs\_pending / cmapi\_job\_failures\_total | gauge / counter | kind | Worker health |
| cmapi\_plugin\_info | gauge (1) | plugin, version | What is deployed |

**Collection.** Enable user workload monitoring on the hub (enableUserWorkload: true in cluster-monitoring-config) and ship a ServiceMonitor in the Helm chart:

```yaml
apiVersion: monitoring.coreos.com/v1
kind: ServiceMonitor
metadata:
  name: cmapi
  namespace: cmapi
spec:
  selector:
    matchLabels: {app: cmapi}
  endpoints:
  - port: http
    path: /metrics
    interval: 30s
```

**Alerts (PrometheusRule).**

| Alert | Condition | Severity |
| --- | --- | --- |
| CmapiHighErrorRate | 5xx over 2% of requests for 10 min | critical |
| CmapiClusterUnreachable | cmapi\_cluster\_reachable == 0 for 10 min | warning |
| CmapiGitUnavailable | Git operation failures over 20% for 5 min | critical |
| CmapiSyncStuck | Request merged but not synced after 30 min | warning |
| CmapiDriftDetected | Any increase in cmapi\_sync\_drift\_total | warning |
| CmapiApprovalBacklog | Open requests waiting on approval over 24 h | info |
| CmapiWorkerBacklog | cmapi\_jobs\_pending above 100 for 15 min | warning |

Capacity adds one gauge and one alert: cmapi\_capacity\_snapshot\_age\_seconds{cluster\_id}, and CmapiCapacitySnapshotStale when it exceeds two snapshot intervals for any cluster (warning).

Adoption adds cmapi\_namespaces{cluster\_id, state} (state = managed, candidate, unmanaged, excluded) and cmapi\_adoptions\_total{cluster\_id, result}; the Change flow dashboard gets a managed-coverage panel per cluster.

**Dashboards** (kept as Grafana JSON in the Helm chart and converted by percli into PersesDashboards for the OpenShift console; dashboards.provider picks perses, grafana or both; the data source is each instance hub's Thanos Querier). The eight are built (see "As built" below). The first three of the eight:

1. **Service health.** Request rate, error rate, p50/p95/p99 latency, pods, worker backlog.
2. **Change flow.** Requests by cluster, plugin and status; lead time and approval wait percentiles; failures and rejections by reason.
3. **Fleet dependencies.** Cluster reachability heatmap, cluster API and Thanos latency per cluster, Git host latency, drift events.

**Logs and traces.** structlog JSON to stdout with request\_id, cluster\_id, plugin, caller and trace\_id; tokens and manifests with secrets are never logged. OpenTelemetry instruments FastAPI, httpx and SQLAlchemy and exports OTLP if a collector exists; it is off by default. Not built: OpenTelemetry (no code uses it, `docs/08-code-status.md`, section 4) and the `trace_id` log field; the log fields are request\_id, caller, cluster\_id and plugin (`cmapi/src/cmapi/core/observability.py:3`).

**As built (2026-12-09).** The API and the worker each ship a ServiceMonitor (`helm/cmapi-api/templates/api.yaml:224`, `helm/cmapi-worker/templates/worker.yaml:229`), and the chart ships a PrometheusRule of 16 alerts (`helm/cmapi-instance/files/prometheus-rules.yaml`; the list is in `docs/01`, "Alerts"). Built (#16, `docs/17-kpis.md`, "The dashboards"): the eight dashboards are PersesDashboards (`perses.dev/v1alpha2`) with the PersesDatasource `cmapi-thanos`, converted from the Grafana JSON in `dashboards/` by `dashboards/convert.py` (`dashboards/convert.py:1-9`). They are in the plain YAML (`deploy/manifests/environments/crc/55-perses-datasource.yaml:14`, `56-perses-dashboards.yaml`) and in the chart cmapi-instance (`helm/cmapi-instance/templates/dashboards.yaml:1`), where `dashboards.provider` defaults to `perses` (`helm/cmapi-instance/values.yaml:32`; `helm/values/kind.yaml:451` sets `none`, `helm/values/crc.yaml:523` sets `perses`). Not built: 25 designed figures have no metric (#1061), and each dashboard shows them as a "Not built yet" panel (`docs/17-kpis.md:173`, `:177`); `grafana` and `both` (#1063). Not deployed on CRC yet. The panel table is `docs/17-kpis.md`, "The dashboards". Not built: `CmapiDriftDetected` and `CmapiApprovalBacklog`, and `CmapiCapacitySnapshotStale`. The code names three metrics of the table differently or not at all: `cmapi_cluster_reachable` is `cmapi_cluster_status{cluster_id, status}`, `cmapi_open_change_requests` is `cmapi_open_change_requests_oldest_age_seconds{status, environment}`, and `cmapi_sync_drift_total` is not declared (`core/observability.py:96`: no code sees an OutOfSync state with no open request). `cmapi_plugin_info`, `cmapi_thanos_query_duration_seconds` and `cmapi_token_issuances_total` are not in the code.

## KPIs

[`docs/17-kpis.md`](17-kpis.md) is the one definition of each KPI: the question that it answers, its formula, its source and labels, its target, its alert and whether code computes it today. Success means that teams get namespaces and access faster, with fewer failures and less wasted quota. Each target is proposed and needs agreement before launch.

| Group | KPIs |
| --- | --- |
| Delivery | Lead time, auto-approved (p90); Lead time, with approval (p90); Approval turnaround (p50 and p90); Auto-approval rate; Self-service rate; Change failure rate |
| Reliability and state | API availability (30 d); Drift events (7 d); Expired namespaces cleaned; Managed coverage; Import health |
| Capacity | Placement accuracy; Capacity freshness; Cluster headroom; Quota efficiency (median); Capacity recovered |
| System | System headroom (p95, 7 d); CPU saturation; Database headroom; Backup freshness |

The KPI review of 2026-11-13 removed two entries of the earlier table here. **Rebuild recovery** (cluster bootstrap to Synced and Healthy, under 1 h) is removed by the owner's decision: "i don't think we should be measuring rebuilding a cluster in under 1 hour. this is not our place." Validation reject rate was "tracked, not targeted": it stays a panel of the Change flow dashboard and is not a KPI.

The Change flow dashboard carries the delivery KPIs. `GET /api/v1/admin/kpi` serves every KPI over the last 30 days, computed where the database or the watch caches give it and null with its reason where they do not (#147, #311), and a monthly report from the database covers the rest by cluster and team: the worker job `kpi_export` and `GET /api/v1/reports/kpis` (story #27).

## Missing pieces needed for success

None of the earlier designs covered these; each is small, but launching without them breaks the async model or trust in it.

| Piece | Why it is needed | Approach |
| --- | --- | --- |
| Status worker | Requests must move from pr\_open to synced without a user polling Git | Async worker on the jobs table (SELECT … FOR UPDATE SKIP LOCKED); runs in the same image with a different command |
| Git webhook receiver | Polling alone is slow and rate-limited | POST /api/v1/webhooks/git with signature check; enqueues sync\_pr\_state. *Built (#783): sync\_pr\_state is the job pr\_checks. A delivery whose `X-Hub-Signature-256` verifies moves the request's waiting pr\_checks to now, in the transaction that records its `X-GitHub-Delivery` in webhook\_deliveries; the same ID again does nothing and answers 200. Only a check that waits for CI with no attempt spent is moved; one that retries after an error keeps its backoff. A payload is never believed for a request's state: the worker reads the host again. Subscribe the webhook to pull\_request and workflow\_run. Polling stays the fallback. Off (404) with no secret; a bad signature is 403. The decisions and sources: docs/reviews/2026-12-01-issue-783/README.md* |
| ArgoCD status watcher | Merged is not done; synced is | Poll the cluster's root Application every 30 s while a request is merged |
| Idempotency and per-object lock | Retries and double clicks must not open two PRs | Idempotency-Key + the partial unique index in Schemas |
| Drift detection | Someone edits a cluster by hand | GET /namespaces/{ns}/drift plus a drift\_detected event when the Application is OutOfSync with no open request |
| Offline validation toolchain | Server-side dry-run would need write RBAC | Bake kubeconform, the Kyverno CLI and per-cluster OpenAPI schemas into the image; refresh schemas nightly |
| Per-cluster bootstrap bundle | A new or rebuilt cluster must be ready for the API and ArgoCD | The cluster-baseline process creates cmapi-reader and its bindings; cmapi's Git folder template adds the ArgoCD root Application and the Kyverno bundle tag for the cluster (no cleanup RBAC: expiry is a delete request) |
| Cluster onboarding endpoint | Adding a cluster should be a reviewed change, not a hand edit | The cluster-onboard operation opens the clusters.yaml PR once the baseline's import Secret connects |
| Credential rotation | Per-cluster tokens and the Git key expire or leak | The cluster baseline (or RHACM) rotates cluster tokens and cmapi alerts before expiry; GitHub App tokens minted hourly |
| Notifier | Requesters and approvers need to know without watching Git | Slack and email on pr\_open, approval needed, synced, failed, timeout (the n8n messages) |
| Rate limits | Protect clusters and the Git host from bursts | Per caller and per team token buckets, as docs/01 and core/ratelimit.py below say (this row said per cluster before #689); 429 with Retry-After |
| Generated CLI and SDK | Automation should not hand-write HTTP calls | openapi-python-client from /openapi.json, published with each release |
| Portal integration | The Namespace Configurator becomes a client, not a file generator | Portal calls POST ?dryRun=true for live validation, then POST |
| Contract and integration tests | Plugins must not break the contract or each other | Spec snapshot test; per-plugin tests against a kind cluster and a local Git server |
| Runbooks | On-call needs steps, not architecture | Cluster unreachable, Git down, sync stuck, drift, token rotation, rebuild verification |
| Deprecation policy | Plugins and fields will change | Sunset header and 6 months' notice for removed fields or endpoints |

Two capacity-specific checks belong in cluster onboarding: confirm the Thanos Route answers with the API token, and confirm platform Prometheus retention is at least 15 days: a shorter retention is a finding that fails the cluster-onboard preflight, so 14-day queries never return silently short data.

## Application layout

One repo for core and the first plugins, one image with two entry points (api and worker); later plugins can live in their own repos and install through the entry-point group.

```
cmapi/
├── pyproject.toml                    # FastAPI, Pydantic v2, SQLAlchemy 2 + asyncpg, Alembic, kubernetes, httpx,
│                                     # PyYAML, PyJWT, prometheus-client, structlog
├── Containerfile                     # UBI9 python-312 minimal; kubeconform + kyverno CLI baked in
├── helm/cmapi/                       # api, worker and capacity Deployments, Route, ServiceMonitor, PrometheusRule,
│                                     # Perses and Grafana dashboards, one ConfigMap per config file, Secrets, PDB
├── config/                           # one instance's files (examples/instances/<instance>/)
│   ├── instance.yaml                 # name, allowedEnvironments, URLs, audience, identity, git, other instances
│   ├── clusters.yaml                 # registry policy and metadata (connections are imported)
│   ├── plugins.yaml
│   ├── approval-rules.yaml           # environment rules, patterns, thresholds, auto-approval
│   ├── authz-roles.yaml              # Keycloak roles to permissions, optional per-role environments
│   ├── tiers.yaml                    # tier catalog
│   ├── expiration.yaml               # optional expiry limits; prod never has an entry
│   ├── capacity.yaml                 # snapshot interval, targets, overcommit
│   ├── placement.yaml                # score weights, freshness limits, reservation TTL
│   ├── integrations.yaml             # sync signal, operations engine, event publisher, approval channels, notifier
│   ├── operations/                   # templates: cluster-onboard, rebuild-verify, adoption-sweep, tiers-rerender, ... (built, #26: they ship in src/cmapi/ops/templates/)
│   ├── policy-bundle.yaml            # tag of the Kyverno bundle in cluster-configs/policies
│   └── adoption.yaml                 # mounted from the cmapi-adoption ConfigMap
├── src/cmapi/
│   ├── main.py                       # app factory: loads config, discovers plugins, mounts routers
│   ├── worker.py                     # runs the jobs in jobs/ (see Module catalog, Worker jobs)
│   ├── core/
│   │   ├── config.py                 # loads one instance's files, cross-file checks, watch and reload
│   │   ├── errors.py                 # RFC 9457 problems
│   │   ├── ports.py                  # Protocols for every extension point and outside dependency
│   │   ├── auth.py                   # Keycloak JWT verification (JWKS cache, stale-on-error)
│   │   ├── identity/                 # claims.py, directory.py, keycloak_admin.py, ldap.py, checks.py
│   │   ├── authz.py                  # RolePolicy: roles to permissions and environments, approving-group paths
│   │   ├── expression.py             # the when: language of approval-rules.yaml
│   │   ├── metadata.py               # key classes, validation, merge patch, render order
│   │   ├── naming.py                 # namespace names: DNS-1123, reserved, never an unmanaged namespace
│   │   ├── tiers.py                  # tier catalog: resolve, check, normalise, compare, render
│   │   ├── approvals.py              # rules engine, auto-approval, approval ledger
│   │   ├── channels/                 # ApprovalChannel adapters: portal, email, servicenow, argo_events, chat
│   │   ├── lifecycle.py              # request state machine
│   │   ├── pipeline.py               # authorize -> idempotency -> lock -> plan -> decide; approve -> commit
│   │   ├── render/                   # manifests.py (default), project_meta.py; plan hash
│   │   ├── validate/                 # Kyverno bundle and kubeconform on the rendered files
│   │   ├── git/                      # workspace.py, transport.py (the Git layer), github.py, gitea.py (PR adapters), oplog.py
│   │   ├── clients/                  # kube.py (watch cache), argocd.py, policyreports.py (all read-only)
│   │   ├── listquery.py              # paging, search, suggest, export
│   │   ├── ratelimit.py              # token buckets, active placements per team
│   │   ├── audit.py                  # audit_events
│   │   ├── notify.py                 # Notifier: email, Teams, Slack
│   │   ├── events.py                 # EventPublisher and the outbox
│   │   ├── sync.py                   # SyncSignal: poll, Argo CD Notifications webhook
│   │   ├── operations.py             # OperationsEngine: builtin (built, #26), Argo Workflows, Tekton
│   │   ├── kpi/                      # system metrics: one definition for /metrics and /admin/kpi
│   │   ├── db/                       # SQLAlchemy models, repositories, Alembic migrations
│   │   └── observability.py          # metrics, structlog, OpenTelemetry
│   ├── routers/                      # core routes: requests, operations, admin, me
│   ├── jobs/                         # worker jobs, one module each
│   ├── ops/                          # operation step library and its templates; runs in the worker (#26) or as the cmapi-ops image
│   ├── capacity/                     # cmapi-capacity service (own entrypoint)
│   └── plugins/
│       ├── namespaces/  metadata/  quotas/  tiers/  expiration/
│       ├── serviceaccounts/  sa_grants/  scc_grants/  sa_tokens/
│       ├── rbac_read/  identity_read/  directory/  policies/
│       ├── adoption/  sync/  reports/
│       └── capacity/                 # each: __init__.py (plugin), router.py, models.py, planner.py, tests/
└── tests/
    ├── contract/test_openapi_snapshot.py
    ├── core/                         # tiers, metadata, approvals, lifecycle, listquery, render, identity, config
    └── integration/                  # kind cluster + local Git server + Keycloak test realm
```

Each plugin folder has the same five files, so adding an offering is copying one folder, renaming it and registering its entry point.

**As built (2026-12-09).** The tree is the design's layout. The repository differs in these places, each checked in the tree of `main`. There is no `config/` folder: an instance's files are in `examples/instances/<instance>/` and `examples/config/`. The charts are in `helm/` (`cmapi-api`, `cmapi-worker`, `cmapi-database`, `cmapi-portal`, `cmapi-instance`); there is no `helm/cmapi/` and no chart of cmapi-capacity (`deploy/helm/` holds earlier charts that are not the deployment path). In `core/`, `channels` is the file `channels.py`, `kpi` is `kpi.py` and `kpi_catalog.py`, and there are no `audit.py`, `notify.py`, `events.py`, `identity/ldap.py` or `clients/argocd.py`. A plugin folder does not always hold five files: `plugins/serviceaccounts/router.py` serves the grants and the SCC grants, so there are no `sa_grants/` or `scc_grants/` folders, and `plugins/quotas`, `plugins/metadata` and `plugins/directory` hold one `__init__.py` each. The tests are `cmapi/tests/core` and `cmapi/tests/service`, and the contract is in `cmapi/contract/`; there are no `tests/contract/` or `tests/integration/` folders.

### The names of instances and environments

The owner gives each instance and each environment its name, and cmapi takes each name from the configuration: the instance from `instance.name`, its environments from `allowedEnvironments` (`instance.yaml`). No code of the service reads a literal instance name. One tool has a default: `tools/realm_sync.py` takes the audience `cmapi-nonprod` when `CMAPI_REALM_AUDIENCE` is not set, and the chart always sets it. The portal's links of the email channel start with the running instance's name, `#<instance>/approvals` (`core/channels.py`, #222). The shipped portal now reads that address (#236): the email link opens the request in the portal. The API authorizes approval using the person's own sign-in.

**One environment name has a meaning in code: `prod`.** A namespace in the environment `prod` never expires, and the policies under `policies/env/prod/` run for it only:

| Rule | Where |
|---|---|
| A request with an expiry date in `prod` is refused (`expiration-not-allowed`) | `core/render/manifests.py`, `render` |
| `expiration.yaml` cannot have an entry for `prod` | `plugins/expiration/rules.py` |
| An instance that serves `prod` and lets `prod` expire does not start | `core/config.py` |
| The Kyverno policies under `env/prod/` run only for `prod` | `core/validate/__init__.py`, `_kyverno` |

So a production environment with another name (for example `production` or `prd`) gets none of these rules. Until that changes, name the production environment `prod`.

**Recommended, not built: production as a setting.** GitLab gives each environment a deployment tier (`development`, `testing`, `staging`, `production`, `other`), guesses it from the name, and lets `deployment_tier` set it (<https://docs.gitlab.com/ci/environments/>, read on 2026-11-14). cmapi can do the same: a list of the production environments in `instance.yaml` (for example `productionEnvironments: [prod]`), with `[prod]` when the key is absent, so that no instance changes behaviour. The four rules above then read that list. #232 holds this work.

## Module catalog

Every module cmapi needs for the features agreed so far: approval-first lifecycle, optional expiration, the Policies, Expiration, Quotas and Approvals views, system KPIs, identity from the token with a directory, the tier catalog, plain-manifest rendering and configurable email domains. Status says how far each is taken. **Reference code** is working, tested Python in examples/src/cmapi (1556 tests in examples/tests, counted by `pytest --collect-only` on 2026-12-09; `examples/src/cmapi` and `examples/tests` are symlinks to `cmapi/src/cmapi` and `cmapi/tests/core`; run with `PYTHONPATH=src:tests python -m pytest -q` from examples/). **Protocol** means the interface is fixed in core/ports.py and the adapter is still to write. **Specified** means the design text is complete and no code exists yet. Phases are the delivery plan's.

### Core (cmapi-core)

| Module | Responsibility | Reads or exposes | Depends on | Phase | Status |
| --- | --- | --- | --- | --- | --- |
| core/config.py | Loads one instance's files, checks them against each other (environments served, prod never expires, auto-approval tiers exist in the catalog), reloads on a ConfigMap change and keeps the running config when the new one fails | config/\*.yaml, metadata-keys.yaml | approvals, tiers, expiration, metadata, authz | 1 | Reference code (load and checks); watch Specified |
| core/errors.py | RFC 9457 problems: one shape for every refusal | {type, status, code, detail, errors\[\]} | — | 1 | Reference code |
| core/ports.py | Protocols for every extension point and outside dependency | Authenticator, Renderer, GitProvider, Validator, CapacityBackend, MetricsSource, SyncSignal, OperationsEngine, EventPublisher, Notifier, ApprovalChannel, KubeReader, PolicyReportReader, AuditLog, Plugin | — | 1 | Reference code (Protocols) |
| core/auth.py | Verifies every bearer token offline against the cached JWKS; stale-on-error | Identity | Keycloak JWKS | 1 | Built (`core/auth.py`) |
| core/identity/claims.py | Identity from the verified token (username, email, names, employee ID); Person for directory entries | Identity, Person | — | 1 | Reference code |
| core/identity/directory.py | DirectoryProvider protocol and the 15-minute cache with stale-on-error | DirectoryProvider, CachedDirectory | an adapter | 1 | Reference code |
| core/identity/keycloak\_admin.py | The only Keycloak admin API client: client credentials as cmapi-directory, read-only lookups by username, employee ID and search | DirectoryProvider | Keycloak admin API | 1 | Reference code (HTTP injected) |
| core/identity/ldap.py | Optional provider: direct read-only LDAP bind | DirectoryProvider | LDAP | Later | Specified |
| core/identity/checks.py | Who the request is for (the caller, or onBehalfOf for services and automation accounts), automated, identity-incomplete, email-in-domains, team DL | Requester | directory | 1 | Reference code |
| core/authz.py | Keycloak roles to permissions, optional per-role environments, approving-group paths; no team or namespace-name scope | RolePolicy: allowed(), require(), environments(), describe() | authz-roles.yaml | 1 | Reference code |
| core/naming.py | Namespace names any caller may ask for: DNS-1123 label, built-in and configured reserved names, never a take-over of an unmanaged namespace | check\_name(), check\_not\_unmanaged(), reserved() | instance.yaml namespaces.reservedPatterns, cluster read | 2 | Reference code |
| core/expression.py | The when: language of approval-rules.yaml: whitelisted AST, unknown facts refused at load | Expression | — | 2 | Reference code |
| core/metadata.py | Key classes, validation and error codes, merge patch, change facts, render order | MetadataKeys | metadata-keys.yaml | 2 | Reference code |
| core/tiers.py | Tier catalog: resolve, custom bounds, normalise, match, compare, render, tier hash | TierCatalog | tiers.yaml | 2 | Reference code |
| core/approvals.py | Rules engine (environment, patterns, thresholds), auto-approval with fixed and policy guards, approval ledger with eligibility | ApprovalRules, Requirement, ApprovalLedger | approval-rules.yaml, expression, authz | 2 | Reference code |
| core/channels/ | ApprovalChannel adapters: portal (default), email signed link, servicenow relay, argo-events, chat | notify\_pending, notify\_decision | Notifier, EventPublisher | 2 (portal, email); later others | Built as `core/channels.py`: portal and email (#997). servicenow, argo-events and chat are not built |
| core/lifecycle.py | Request state machine; lock and reservation ownership follow the state | State, Event, transition() | — | 2 | Reference code |
| core/pipeline.py | authorize, idempotency, lock, plan (plugin planner, render, validate, capacity), decide; on approval, re-check capacity; commit hand-off to the worker | Plan, ChangeRequest | everything above | 2 | Built (`core/pipeline.py`) |
| core/render/manifests.py | Raw manifest renderer: the namespace folder, ordered keys, request ID kept on unchanged objects, folder delete, plan hash, file diff | ManifestRenderer, plan\_hash, diff\_files | tiers, metadata | 2 | Reference code |
| core/render/project\_meta.py | Alternative renderer for the old project-meta format | Renderer | — | Later | Specified |
| core/validate/ | Runs the Kyverno CLI bundle and kubeconform on the rendered files | Validator | kyverno, kubeconform binaries | 2 | Built (`core/validate/__init__.py`) |
| core/git/ | The Git layer (git CLI and OpenSSH) and a thin PR adapter per host: GitHub REST, Gitea REST; bot PRs, merges pinned to a sha | GitProvider | Git host | 2 | Built (`core/git/github.py`, `gitea.py`, `transport.py`) |
| core/clients/ | kube.py watch cache, argocd.py Applications, policyreports.py Kyverno reports; all through the read-only cmapi-reader | KubeReader, SyncSignal, PolicyReportReader | clusters | 1 (kube, argocd), 5 (reports) | Built: `kube.py`, `policyreports.py`, `access.py`, `nodes.py`. There is no `argocd.py`: the Argo CD Application read is in `core/sync.py:490` |
| core/listquery.py | One paging, search, suggest and export contract: keyset cursor signed and bound to filters, letter jump, CSV export | Lister, ListQuery | — | 2 | Reference code |
| core/ratelimit.py | Token buckets per caller and team, separate buckets for :place, :suggest, :export, active placements per team | RateLimiter | — | 2 | Reference code |
| core/audit.py | audit\_events rows: reads of many, exports, approvals, token issuance; never token values | AuditLog | db | 1 | Protocol. There is no `core/audit.py`: the `audit_events` rows are written in `core/db/repo.py:446` |
| core/notify.py | Email (default), Teams, Slack; notices go to the team DL | Notifier | SMTP or webhooks | 2 | Protocol. There is no `core/notify.py`: the email notifier is `EmailNotifier` in `core/channels.py`; Teams and Slack are not built |
| core/events.py | Outbox and EventPublisher (none, signed webhook, Kafka) | EventPublisher | db | Backlog | Protocol |
| core/sync.py | poll (default) or Argo CD Notifications webhook, always confirmed by a read | SyncSignal | argocd client | 2 | Built (`core/sync.py`); the Argo CD webhook is `core/argocd_webhook.py` (#26) |
| core/operations.py | builtin engine, Argo Workflows, Tekton | OperationsEngine | ops/ | 5 | Built: the builtin engine (#26); Argo Workflows and Tekton not built |
| core/kpi/ | One definition per system metric for /metrics and GET /api/v1/admin/kpi | KPI registry | cgroup, db | 1 | Built as `core/kpi.py` and `core/kpi_catalog.py` |
| core/db/ | SQLAlchemy models, repositories, Alembic migrations (expand and contract) | tables in Data model | PostgreSQL | 1 | Built (`core/db/`, 20 migrations in `core/db/migrations/versions/`) |

### Routers and plugins

| Module | Endpoints | Uses | Phase | Status |
| --- | --- | --- | --- | --- |
| routers/requests.py | GET /requests (status=, approver=me, paged), GET /requests/{id}, /events; :approve, :reject, :cancel, :retry, :revert. approver=me keeps a pending request only when :approve would take the caller's approval of it now: one rule, shared with :approve, so a viewer, the requester, the submitter, an owner of the client that filed it and a person who approved it already see none of those rows. It reads the candidates' ledgers in two statements, not two per row (#851) | lifecycle, approvals ledger, authz, listquery | 2 | Specified |
| routers/operations.py | POST, GET /operations, GET /operations/{id}, :cancel | OperationsEngine | 5 | Built (#26) |
| routers/admin.py | GET /admin/kpi, POST /admin/reload, /admin/auto-approval:pause and :resume | kpi, config | 1, 2 | Built. /admin/reload (#26): approval-rules, tiers, expiration, authz-roles and adoption.yaml reload all or nothing; a change of any other file is 409 reload-needs-restart (`core/reload.py`) |
| routers/me.py | GET /me: identity, roles, permissions and their environments | authz, identity | 1 | Built (`routers/me.py`) |
| plugins/namespaces | POST, GET, PATCH, DELETE …/namespaces\[/{ns}\] | tiers, metadata, identity checks, expiration rules, render, approvals | 2 | Built (`plugins/namespaces/router.py`) |
| plugins/metadata | GET, PATCH, PUT …/metadata for namespaces and service accounts | metadata | 2 | Built for service accounts (story #23: `plugins/serviceaccounts/router.py`, `metadata`); the namespace's routes are built too (`GET`, `PATCH` and `PUT` `.../namespaces/{ns}/metadata`, `GET /metadata-keys`; stories #22 and #25) |
| plugins/quotas | GET, PUT, PATCH …/quota; GET /quotas, :suggest, :export | tiers.normalise and compare, listquery, CapacityBackend | 3 | Built (`plugins/quotas/__init__.py`: the quota and LimitRange routes, `GET /quotas`, `:suggest`, `:export`) |
| plugins/tiers | GET /tiers, /tiers/{tier}, /tiers/{tier}/namespaces | tiers, listquery | 2 | Built (#26) |
| plugins/expiration | GET, POST …/expiration, :extend, :set, :makePermanent; GET /expirations | plugins/expiration/rules.py, listquery | 5 | Built (`plugins/expiration/router.py`; the rules are `plugins/expiration/rules.py`) |
| plugins/policies | GET /policies, /policies/results, /policies/rejections | PolicyReportReader, listquery | 5 | Built (#302; GET /policies #26) |
| plugins/directory | GET /directory/users?q=, /directory/users/{username} | identity | 1 | Built (`plugins/directory/__init__.py`) |
| plugins/serviceaccounts, sa\_grants, scc\_grants | …/serviceaccounts, /grants, /scc | `core/access.py` (allowlists of `access.yaml`, the live role checks, serviceaccounts.yaml and rolebindings.yaml), `core/access_plan.py` | 4 | Built (story #23, `plugins/serviceaccounts/router.py`); decisions in `docs/reviews/2026-12-02-sa/README.md` |
| plugins/sa\_tokens | POST …/serviceaccounts/{sa}/tokens (direct TokenRequest) | the token issuer: the issuer import and the cmapi-issuer RoleBinding | 4 | Built (#24) |
| plugins/rbac\_read, identity\_read | Read-only RBAC, users and groups | clients | 1 | Built (story #15): every endpoint of the catalog, from a watch cache of the cluster's access (`core/clients/access.py`) that the first read starts; Identity, OAuth and GroupSync are not read (docs/reviews/2026-12-02-read) |
| plugins/adoption | Adoption requests for labelled namespaces | tiers.match, metadata, render | 5 | Built (#26: `plugins/adoption/router.py`) |
| plugins/sync | POST /webhooks/argocd (per-cluster token) and sync status | SyncSignal | 2 | Built (story #15): GET /sync, the Argo CD Application read live, and GET /namespaces/{ns}/drift, Git against the live cluster by read\_plan. GET /sync shows Argo CD's own messages, so Argo CD must be at or above v2.13.4, v2.12.10 or v2.11.13 (GHSA-47g2-qmh2-749v: earlier versions put secret values in them). The receiver is built (#26) in `routers/webhooks.py` and `core/argocd_webhook.py`: it moves the waiting read of the Application's merged requests to now. The per-cluster `syncSignal: notify` and its 10-minute reconcile pass are #767 |
| plugins/reports | Unmanaged namespaces, creations, quota efficiency, the monthly KPI export; drift is not built | clients, db | 5 | Built (story #27) |
| plugins/capacity | Gateway to cmapi-capacity: capacity, :place, usage, analysis | CapacityBackend | 3 | Built in the embedded mode (`plugins/capacity/router.py`). The gateway to a separate cmapi-capacity is not built (`docs/08-code-status.md`, section 4) |

The limitranges plugin is gone: the LimitRange now comes from the tier catalog, and its read sits under quotas.

### Worker jobs (jobs/)

| Job | Trigger | Does | Phase |
| --- | --- | --- | --- |
| push\_branch | A request becomes approved | Fetches main, refuses a moved folder, renders and checks the plan hash, pushes `cmapi/<cluster>/<requestId>` with a lease: adopts its own earlier push, replaces its own stale one (the same request and the same plan hash), refuses anyone else's, a lost request's included (#286, #797) | 2 |
| open\_pr | The branch is pushed | Opens the PR into the default branch, or takes up the open one from this repository's branch into it (#812) | 2 |
| pr\_checks | Every PR open | Runs the validators and the cmapi check, then the merge check; queues apply (apply mode) or merge; failed or superseded otherwise | 2 |
| apply | Apply mode, a create or a change | `apply_started`, server-side apply of the branch's folder, a confirming read (every object is read from the API server, never from the watch cache; a 404 that is not a Kubernetes NotFound is a failed read, not an absence); then applied | 2 |
| merge | gitops or argocd mode, a delete, or applied | The merge check, then the host's merge pinned to a sha; adopts a merge the default branch holds, and reads the PR back after a refusal or an error (#834, #844); merge\_failed after an apply | 2 |
| merge\_recheck | A pre-apply merge remains unconfirmed after five attempts | Reads the PR. If open, closes it and reads again. Adopts a confirmed merge or fails a confirmed close. While reads fail, keeps the request in pr\_open with its lock and branch, retries with backoff, then queues another recheck after 405 seconds | 2 |
| watch\_sync | merged, or a :retry from sync\_failed | Waits for the full-plan read (`core/plan_read.py`): after Argo CD's own gate in argocd mode, after cmapi's apply in apply mode, alone in gitops mode (#751). Synced; sync\_failed at `syncTimeout` with the differences named; in gitops, awaiting\_prune when only unpruned removals are left. A delete moves to awaiting\_prune | 2 |
| prune | awaiting\_prune | A read confirms the namespace is gone. In apply mode the worker first waits for `POST /admin/prune:confirm` and deletes with the recorded UID and checked `resourceVersion` (#1051, #1202). For a gitops change the worker reads the full plan until each removed object is gone. Failed reads (including smoke workload counts) and version conflicts share one clock from the first failure. Only a poll that completes without either clears it. At `syncTimeout` the request becomes sync\_failed (#1157, #1202) | 2 |
| git\_cleanup | A final state, or merged | Closes a PR left open, deletes the branch with a lease, removes the worktree | 2 |
| git\_reconcile | Every 15 minutes | PRs and branches a crashed worker left. One whose request the database lacks, and whose head is not in main, is kept for the reconcile operation (#796) | 2 |
| webhook\_prune | Daily | Deletes the Git webhook's delivery IDs older than 7 days; GitHub redelivers deliveries of the past 3 days (#783) | 2 |

**Git delivery (#286).** The worker's two layers, the request's states in both modes, and one request in apply mode. The decisions are in `docs/reviews/2026-11-15-issue-286/README.md`.

![Two layers in the worker: a Git layer with one bare partial mirror and one worktree per request in an emptyDir, and a thin PR adapter. The API reads through the host's API. The bot's token is in both pods; its SSH key and known hosts only in the worker. GitLab and Bitbucket are proposed. A pull request's base other than main is refused before the merge, and a merge that main holds is adopted (#818, #844). A rebuild after a restore reads the live cluster first (#813). Only this repository's PR into main is taken up (#812).](diagrams/git-delivery/architecture.light.png)

*Built in PR #288 (#286 PR-A); merged, in use on CRC. The architecture: the Git layer and the thin PR adapter in the worker, the bot account's credentials, and the hosts. Dashed box: proposed, not built.*

```text
cmapi-api: plan-time reads through the host's API (github.py with no workspace)
Secret cmapi-git-bot (token): api and worker. Secret cmapi-git-bot-ssh, ConfigMap cmapi-git-bot-known-hosts: worker only
cmapi-worker, one job at a time:
  jobs: push_branch, open_pr, pr_checks, apply, merge, git_cleanup, git_reconcile, watch_sync, prune
  Git layer (workspace.py, transport.py), emptyDir /var/cache/cmapi/git, sizeLimit 1Gi:
    repo.git, git init --bare, --filter=blob:none, refspec +refs/heads/main:refs/remotes/origin/main only
    <workdir>/<cluster>/<requestId>: one worktree per request, branch cmapi/<cluster>/<requestId>
  PR adapter (github.py, gitea.py): open, state, merge pinned to a sha, comment, close, list; no Checks API
  sweeper between jobs; git_reconcile every 15 minutes
worker -> any Git host (SSH or HTTPS): fetch main, push and delete the request branch with a lease; never main
worker -> the host's PR API: GitHub REST, Gitea REST; proposed: GitLab, Bitbucket (PR-B, PR-C)
apply job -> the cluster: server-side apply, then read back (apply mode). Argo CD reads main (argocd mode)
```

![From approved, a request opens its PR. Before any apply it can end failed, superseded or cancelled with no lock. In argocd mode and for every delete it merges first. In apply mode it records apply_started, becomes applied after a confirming read, then merged and synced; a merge that does not happen is merge_failed, which keeps the lock, the PR and the branch until :retry merges it. A PR whose base is not main is refused with pr_retargeted: the request fails and the PR is closed before an apply, and after an apply it is merge_failed. When a merge is refused or fails, the merge job reads the PR back, and a merge that main holds is adopted.](diagrams/git-delivery/states.light.png)

*Built in PR #288 (#286 PR-A); merged, in use on CRC. The request states from approved to the end, in both delivery modes. `lock`: the state holds the namespace's lock.*

```text
approved (lock) --push_branch, open_pr--> pr_open (lock)
  before any apply: failed | superseded | cancelled            (no lock)
argocd mode, and every delete: pr_open --merge--> merged (lock)
  --> watch_sync --> synced, or sync_failed after syncTimeout (lock)
  a delete: merged --> awaiting_prune (lock) --prune:confirm, read--> synced
apply mode, create or change: pr_open --apply job--> apply_started (event, own transaction)
  --> applied (lock) --merge, pinned to the applied head--> merged --> synced (one transaction)
  apply or read not finished --> sync_failed (lock); :retry applies again
  merge refused after a read-back finds the PR not merged, or 5 attempts --> merge_failed (lock); :retry merges
  no CANCEL, PR_FAILED or BASE_CHANGED from applied or merge_failed (core/lifecycle.py)
```

A merge that the host or a person already made is adopted, never counted as a failure: when the merge check refuses, or the merge call fails for any reason, cmapi reads the PR back, and a PR that the default branch holds goes on as merged. A person can change a PR's base after cmapi opened it, and the merge call names no base. cmapi never merges an open PR whose base is not the default branch, and never takes a merge as its own unless the default branch holds the merge sha. Before an apply, the request fails and the PR is closed with the reason (the event pr\_retargeted). After an apply, it is merge\_failed, the PR and the branch are kept, and :retry merges once a person sets the base back. A PR that a person merges into another base fails the request before an apply; after an apply, a new PR from the same branch is opened into the default branch. GitHub's 405 "Merge already in progress" is waited for, not refused. This holds while a read-back succeeds within the worker's five attempts: a merge job that gives up with its merge call sent and the PR unreadable is not covered yet (#858, #861; PR #863).

![One request in apply mode: fetch, worktree, commit, push of the branch with a lease, the PR, the checks, the merge check, apply_started, the apply and its read, the merge check again, the merge pinned to the applied head, the cleanup; merge_failed when refused after the apply. Step 6 reads the PR and needs its base to be main; step 11 reads it again; a refusal or an error at step 12 reads the PR back, and a merge that main holds is adopted.](diagrams/git-delivery/apply-sequence.light.png)

*Built in PR #288 (#286 PR-A); merged, in use on CRC. One request in apply mode, each numbered step one Git or host operation.*

```text
push_branch  1 fetch origin main   2 worktree add -b cmapi/<cluster>/<requestId> at origin/main
             3 commit (trailers; dates = approved_at)   4 push the branch, lease: must not exist
open_pr      5 open the PR into the default branch, or take up the open one from this repository's branch into it
pr_checks    6 the PR's base is the default branch (else failed, the PR closed), kubeconform, Kyverno, cmapi check   7 fetch main, merge-tree --write-tree, folder = plan's prev
apply        8 check again, apply_started   9 server-side apply   10 confirmed_by_read
merge        11 the PR is open with base the default branch; check again   12 merge pinned to the applied head; a refusal or an error reads the PR back, and a merge the default branch holds is adopted
git_cleanup  13 delete the branch with a lease, worktree remove
refused at 11 or 12 while the PR is not merged, or 5 attempts: merge_failed, PR and branch kept, lock held, :retry
```
| watch\_sync | Requests in merged | SyncSignal plus a direct read; synced, awaiting\_prune, or sync\_failed after 30 minutes | 2 |
| prune\_watch | Requests in awaiting\_prune | Synced once the operator confirms the prune; CmapiPruneAwaiting after 24 hours | 5. Built as the job `prune` (`jobs/watch_sync.py`) |
| approval\_timeout | Hourly | pending\_approval past timeoutHours becomes timeout | 2 |
| channel\_notify | pending\_approval and each decision | ApprovalChannel adapters | 2 |
| expire\_check | Daily | Notices at 14, 7 and 1 days, grace flags, expired-namespace deletes; deletes a guard holds are listed for action | 5 |
| reservation\_expiry | Every minute | Ends placement reservations past their TTL | 3. Not built (`docs/08-code-status.md`, section 4) |
| policy\_report\_sweep | Every 5 minutes | cmapi\_policy\_results and the Policies tab cache | 5. Not built (`docs/08-code-status.md`, section 4) |
| token\_renew | Every minute | Renew bounded baseline imports at the configured point in the issued lifetime | 1 |
| reconcile | After a restore, or on demand | Rebuilds open requests from bot PRs; auto-approval starts paused | 5. Built (#26, #762) as the reconcile operation. It pauses auto-approval and lists the bot branches and PRs whose requests the database lacks. It rebuilds each one whose head is the bot's commit for the request, with files that hash to its plan hash, under its own ID and in pending\_approval: the approval was lost with the database, so people approve it again, with no auto-approval or self-approval. Any other branch is reported, not rebuilt. Approved, the request takes up the same branch and PR (`core/rebuild.py`; docs/reviews/2026-12-01-issue-762). A new request's ID is one past the highest number of the day that the database or a bot branch in Git holds, so after a restore it never repeats the ID of a lost request whose branch is still in Git; a host that cannot list the branches refuses the submit with 502 git-unavailable. A lost request that has no branch is not covered yet (#855). In apply mode a create or a change is rebuilt only when a live read finds the cluster as main holds it: a request lost after its apply, its change on the cluster and not in main, is reported as `cluster-ahead`, so no rejection can leave the cluster ahead of Git; a person merges its PR by the break-glass path, or puts the cluster back and runs reconcile again (#813; docs/reviews/2026-12-01-issue-813) |
| kpi\_export | Monthly | KPI rows for the 30-day KPIs | 5. Built (story #27): runs daily and writes the last complete calendar month once, for the instance, each cluster and each team, to `kpi_exports`; `GET /api/v1/reports/kpis` serves it (`core/kpi_export.py`) |
| outbox\_publish | Continuous, when an EventPublisher is on | Drains the outbox | Backlog |
| operations | POST /operations | tiers-rerender, adoption-sweep, cluster-onboard, rebuild-verify, bulk-migrate through OperationsEngine | 5. Built (#26): the job `operation_step` runs one step of the built-in engine; tiers-rerender, rebuild-verify, reconcile and cluster-onboard. adoption-sweep and bulk-migrate are not built |

### cmapi-capacity (capacity/)

| Module | Responsibility | Phase | Status |
| --- | --- | --- | --- |
| capacity/thanos.py | MetricsSource for each cluster's Thanos Querier | 3 | Built (`capacity/thanos.py`) |
| capacity/snapshots.py | Cluster capacity every capacity.snapshotInterval, per zone and role | 3 | Built (`capacity/snapshots.py`, run by the worker job `capacity_snapshot`) |
| capacity/placement.py | Ranking with reservations and zone-failure headroom, CPU and memory separately | 3 | Built as `core/placement.py` and `plugins/capacity/placement.py` |
| capacity/reservations.py | Reserve, release, expire | 3 | Built in `core/capacity_backend.py` (`reserve`) and the table `capacity_reservations` (#62) |
| capacity/sweep.py | Daily usage verdicts and recommendations (tiers.match snaps within 10%) | 6 | Built (`capacity/sweep.py`, the job `usage_sweep`, #310) |
| capacity/api.py | The internal API behind the gateway | 3 | Not built: the separate service (`docs/08-code-status.md`, section 4) |

### Portal (cmapi-portal-ui)

React with TypeScript, built with Vite, using PatternFly as the component library. PagedTable on the list contract; WorkflowViewer for any request; schema-driven forms; TierPicker from GET /tiers; PeoplePicker from GET /directory/users; the Workflow, New namespace, Quotas, Expiration, Requests, Approvals, Policies, Capacity and KPIs tabs. Built in part, with the clickable mockup as the reference: sign-in with oidc-client-ts 3.5.0 and react-oidc-context 3.3.1, TanStack Query 5.107.1 for the data, PatternFly 6.7.0 on React 19.3.1 (`cmapi-portal-ui/package.json`), and every tab of the mockup on the API (`cmapi-portal-ui/MOCKUP-CONTRACT.md`, "On the API today"). PagedTable, WorkflowViewer, SchemaForm, TierPicker and PeoplePicker are names in comments only: `cmapi-portal-ui/src` holds no component of those names, and no form-generation library is a dependency.

**Why PatternFly.** It is Red Hat's design system, built on React, and the OpenShift console is made from it. Users already know its tables, filters, forms and wizards, and it brings accessibility we would otherwise build and test ourselves. It keeps open the option of turning parts of the portal into an OpenShift console plugin later; those are React and PatternFly too.

**Why not Preact.** Its advantage is bundle size, which matters little for an internal portal. PatternFly and most of these libraries reach Preact only through its React-compatibility layer, which they do not officially support.

| Component | How it is built | Candidate libraries, to confirm in phase 2 |
| --- | --- | --- |
| PagedTable | PatternFly's table and toolbar, plus a data-fetching library for the cursor paging | [TanStack Query](https://www.npmjs.com/package/@tanstack/react-query) |
| SchemaForm | Forms generated from the OpenAPI schema | [react-jsonschema-form](https://www.npmjs.com/package/@rjsf/core) or [JSON Forms](https://www.npmjs.com/package/@jsonforms/react): both read JSON Schema and neither has a PatternFly package, so the PatternFly widgets are ours to write. [Data Driven Forms](https://www.npmjs.com/package/@data-driven-forms/pf4-component-mapper) has a PatternFly 6 mapper but its own schema format, so the OpenAPI schemas need converting. |
| Sign-in | A standard OIDC client handles Keycloak's PKCE flow | [oidc-client-ts](https://www.npmjs.com/package/oidc-client-ts) with [react-oidc-context](https://www.npmjs.com/package/react-oidc-context) |

Each candidate was updated on npm in 2026 (checked 2026-11-04). uniforms-patternfly is not a candidate: its last release was January 2023, on PatternFly 4.

**Standalone mockup.** The standalone HTML version of the portal mockup is separate and stays framework-free: it only renders the existing mockup file.

### The front door (cmapi-portal)

Each instance has one host, on nginx: the portal at `/`, and the API's paths sent to the API pods, so the browser sees one origin and the API needs no CORS (#226, #206). The image is `cmapi-portal-ui/Containerfile`: nginx 1.30.6 (stable), the portal's build and the mockup. The configuration is code in `cmapi-portal-ui/nginx/`, filled at start with four values from the chart; a start check refuses a missing or malformed one.

![The browser and the CLI reach one host, the Route cmapi, which goes to the front door, nginx in the cmapi-portal image. The front door serves the portal's files and sends the API's paths to the API pods, which it finds through the headless Service cmapi-api-pods. A failed GET goes to another pod; a POST is never sent twice. Keycloak is on its own host.](diagrams/front-door/front-door.light.png)

*The request path through the front door, with CRC's host names. Built in the chart; measured on this Mac only (#157). The source is `diagrams/front-door/source.html`, drawn by `diagrams/tools/draft-front-door.py`; the picture, this text and the page change together.*

```text
Browser (portal, Swagger UI, ReDoc) --> Route cmapi (edge TLS) --> cmapi-portal, nginx 1.30.6
CLI, SDK, pipelines ----------------/                               /, /assets/, /config.json: the portal's files
Browser --> Route cmapi-mockup ------------------------------------> the mockup's host: portal.html
Browser --> Keycloak (its own host): sign-in and tokens             /api/, /openapi.*, /docs, /redoc, /problems:
                                                                       --> cmapi-api pods 1..3, found through the
                                                                           headless Service cmapi-api-pods (resolve)
A GET that fails on one pod goes to another. A POST, PATCH or LOCK is never sent twice.
NetworkPolicy: only the router reaches the front door; only the front door reaches the API port.
```

| Path | Goes to | Content-Security-Policy |
|---|---|---|
| `/`, `/index.html`, `/config.json`, `/assets/` | The portal's files (assets cached for a year; the page and `config.json` `no-cache`) | `'self'`, plus the issuer's origin for `connect-src` and `form-action` |
| `/api/`, `/openapi.json`, `/openapi.yaml` | The API pods | `default-src 'none'` |
| `/docs`, `/docs/`, `/problems`, `/problems/`, `/static/swagger/`, `/static/redoc/` | The API pods | As the portal's, with inline scripts and styles for Swagger UI |
| `/redoc` | The API pods | The API's own policy for the page (`REDOC_CSP`): this server only, `'unsafe-eval'` for ReDoc's search |
| `/healthz` | nginx itself | none |
| The mockup's host | `mockups/portal/dist/portal.html` | As the docs', with `'unsafe-eval'` and Google Fonts |

nginx finds the API pods through the headless Service `<release>-api-pods` and follows its DNS answer, so it balances over each ready pod. A request goes to another pod only when it is idempotent and the first pod did not answer or answered 502, 503 or 504; a POST or a PATCH is never sent twice. Every answer has the OWASP security headers, set once. The access log is one JSON line for each request, with the request id and `traceparent`, and without the query string. The limits per caller stay in the API (`core/ratelimit.py`, #225): nginx has no rate limit of its own. Only the front door's pods reach the API port (NetworkPolicy), and only the router reaches the front door. The decision record, with each option not taken and its sources, is `docs/reviews/2026-11-14-issue-226/README.md`.

### Review findings, fixed in this pass

- **One approving group per request was not enough.** Thresholds add approver-platform on top of the environment's group, so ApprovalRequirement is now a list of slots, one per group, and the ledger fills them one person at a time.
- **Missing facts in when: lines.** If every comparison with a missing fact were false, reason != "expired" would be false for an ordinary delete and the delete threshold would never fire. == and != now compare a missing fact as None; ordering and in stay false.
- **Approving groups and token groups.** Rules name approver-prod; tokens carry /cmapi/app-cmapi-rbac-approver-prod. identity.groupPath in instance.yaml is the one convention joining them, per instance, by default /cmapi/app-cmapi-rbac-{name}.
- **List envelope.** Two shapes were written down; the contract is {items, page: {limit, total, from, to, nextCursor, prevCursor}, letters}.
- **Request IDs on objects.** cmapi.net/request-id is the last request that changed an object, so the renderer keeps the old ID on objects whose content did not change, and a tier change touches only the three files it changes.
- **Per-instance files.** instance.yaml and expiration.yaml now exist for each instance beside approval-rules, authz-roles and tiers, and config.py checks them together.
- **Held expiry deletes.** When a guard fails (open request, protected, recent extension, too few notices), expire\_check does not open the delete; it lists the namespace for action and tries again the next day.
- **The limitranges plugin** is folded into tiers and quotas.

An independent review of the reference code against this design then found sixteen more, all fixed, each with a regression test:

- **Sensitive keys** never added approver-platform and could be auto-approved: approval-rules.yaml now has a sensitiveKeyChanged threshold (+1 approver-platform), which also stops team-metadata auto-approval.
- **Expiry beyond limits** (past 180 days, or make permanent) never reached the engine: the plan's expirationBeyondLimits fact now has its threshold.
- **Slots were filled first come, first served,** so a person in two approving groups could block a second approver; the ledger now re-solves the assignment on every approve.
- **Removing the last ServiceAccount or grant left its file in Git** (an access-revocation failure): the renderer now removes files that are no longer rendered.
- **Lifecycle:** :retry from failed now says it must re-take the lock and the reservation; :retry from sync\_failed re-watches the sync without claiming a reservation it no longer has; :revert moves the request to a new terminal state, reverted, which releases its lock for the revert request; operators may cancel. The caller of :revert is the submitter of the new request, and the original requester stays its requester, so under selfApproval: false the caller cannot approve it. The caller's identity is checked at :revert. The rules decide the new request twice, as the worker's request and as the caller's own, and it must satisfy both. A second caller who asks for a revert that is queued gets 409 invalid-transition.
- **Grace starts on the expiry date,** and lasts graceDays including that date. graceDays is a whole number from 0 to 3,652,058, the days between 0001-01-01 and 9999-12-31; another value, a negative one or true, stops the start with a message that names the file and the value (#1144). A date already in Git whose grace would end after 9999-12-31 is recorded as such, with no date arithmetic.
- **A namespace pattern's group** now replaces the environment's group (critical-\* needs 2 from approver-platform, not 2 approver-prod).
- **Requests made on someone's behalf:** the directory's user ID becomes the requester, so that person cannot approve their own request.
- **The previous-page cursor** returned rows overlapping the current page after a letter jump or deletes.
- **Missing capacity facts** no longer count as fits: namespaces and quotas creates and changes need capacity fits on fresh data to auto-approve.
- **Notices** send the nearest threshold, so a short expiry still gets its 1-day notice.
- **Trailing newlines** passed key, value and email checks (`$` matches before a final newline); every check now matches the whole string.
- **Metadata limits and required keys** are checked on the merged result, so a PATCH cannot remove cmapi.net/team or slip past the caps.
- **One fact name,** quotaBelowRequested, for a quota below what pods request (tiers.compare now emits it).
- **Caller labels can no longer override system labels** in the renderer.
- **`not` with a missing fact** stays false (three-valued evaluation), and the quota view's attention facets are part of the list contract.

**Running it end to end.** examples/local runs the reference modules behind a FastAPI app against a real Keycloak 26 (tokens verified on its JWKS, employee\_id and middle\_name claims, the directory through the admin API), a local Git repository (bot PRs on branches, CI, merge with the expected head) and an air-gapped k3s cluster, with a stand-in for Argo CD that applies the merged folder and holds deletes for an operator. examples/local/run.sh stands it up and runs demo.py; transcript.txt is the result. It now also covers role-based refusals, reserved and unmanaged names and bot-user onboarding (14 scenarios). These findings came from running it:

- **The Kyverno 1.16 CLI applies 0 rules to a policies.kyverno.io/v1 document** and reports no failure, so a CI check on it passes vacuously. The policies use v1beta1, and the validator fails whenever the CLI reports "Applying 0 policy rule(s)".
- **Every create counted as a sensitive-key change,** because a create sets cmapi.net/team for the first time, so no create could ever be auto-approved. Setting a sensitive key the first time is not a change; changing or removing it is.
- **Tier refusals must reach the caller as 422 policy-violation** with errors\[\].code from the tier module, not as a server error.
- **POST /admin/prune:confirm with nothing awaiting a prune, and an unknown request ID, returned 500.** They now return 409 nothing-to-prune and 404 object-not-found.
- **Cancel by the requester compared the wrong field** of the stored requester record, so a requester could never cancel; it now reads the requester's username.
- **The access model changed** after running it: Keycloak roles only (authz-roles.yaml), no team or namespace-name gate, cmapi-onboarding for people and cmapi-automation, the bot role, for bot-user and the automation clients, and namespace-name checks in core/naming.py.

### Delivery modes and the read that ends a request (#751)

The owner, 2026-11-27: "It shouldn't matter what apply the rendered yaml." So a request ends with a read of the live
cluster against the full approved plan (`read_plan`, `core/plan_read.py`), in every mode, and a deliverer's report is never
the proof. Argo CD's "Synced" is its own comparison, with its own `ignoreDifferences`, and server-side apply keeps a field
that another manager co-owns. The design, with its primary sources: `docs/reviews/2026-11-27-issue-751/README.md`.

| `delivery.mode` | Who applies | Before the read | A delete | A removal the deliverer does not prune |
| --- | --- | --- | --- | --- |
| `gitops` | Whatever applies `main`: Argo CD, Flux, ACM, a pipeline | Git main's folder is the plan | awaiting\_prune, until a read finds the namespace gone | awaiting\_prune at `syncTimeout`, with an operator's notice |
| `argocd` | Argo CD | Git main's folder is the plan; Argo CD compared a revision holding the merge; this folder's objects Synced | awaiting\_prune, until the operator's confirmation in Argo CD and a read of absence | sync\_failed at `syncTimeout`, as before |
| `apply` | cmapi's worker, before the merge, for a cluster with no deliverer (CRC) | The branch's folder is the plan; cmapi's server-side apply | `POST /admin/prune:confirm`, the worker's Namespace delete with the recorded UID and checked `resourceVersion` (#1051, #1202), a read of absence | cmapi deletes it itself |

`gitops` is the mode for a cluster that has a deliverer; `apply` is for one with none; GitHub Actions never apply, they only
validate (`docs/reviews/2026-11-27-issue-751/should-cmapi-apply-directly.md`). The default stays `argocd`, so a file that
names no mode keeps its behaviour.

**Who writes in apply mode: the hub's own identity writes the hub alone (#983).** The worker writes a cluster with that
cluster's deliverer Secret, mounted at `/etc/cmapi/deliverer/<clusterId>` (`token`, `apiUrl`, `ca.crt`), or, with none, with
its own ServiceAccount (`_deliverer`, `jobs/watch_sync.py`). The chart mounts no deliverer Secret. The worker's own identity
reaches only the cluster its pod runs on, the hub: "pods may reference `kubernetes.default.svc` as a DNS name for the local
API server" (Kubernetes, [Accessing the Kubernetes API from a Pod](https://kubernetes.io/docs/tasks/run-application/access-api-from-pod/),
fetched 2026-12-05). So it writes a cluster only when that cluster's own reader reads the hub's `kube-system` namespace uid
(`_hub_deliverer`), the cluster id that KEP-2149 recommends: "A recommended option that meets these broad restrictions is a
cluster's kube-system.uuid" ([KEP-2149, ClusterId](https://github.com/kubernetes/enhancements/tree/master/keps/sig-multicluster/2149-clusterid),
fetched 2026-12-05). No other cluster holds that uid ("Kubernetes UIDs are universally unique identifiers (also known as
UUIDs)", [Object Names and IDs](https://kubernetes.io/docs/concepts/overview/working-with-objects/names/#uids), fetched
2026-12-05), and it lasts as long as the cluster, whose admission "prevents deletion of three system reserved namespaces
`default`, `kube-system`, `kube-public`" ([NamespaceLifecycle](https://kubernetes.io/docs/reference/access-authn-authz/admission-controllers/#namespacelifecycle),
fetched 2026-12-05). Another cluster with no Secret is refused as a cluster with no deliverer credential, before any write,
at each place the worker writes, after the worker's five attempts: the apply before the merge (`jobs/apply.py`) ends the
request `failed` and closes its PR; watch_sync's apply after a merge, and a delete's prune, end it `sync_failed`, and the
prune deletes nothing. A cluster whose reader is not connected, or does not answer, is a wait (`ClusterUnreachable`), never a
write. The uid is an identifier, not a secret: it shows which cluster the reader's verified connection reaches, and trusts
that cluster's API server to answer truly. So a reader in the `insecure` mode (`insecure: "true"`, "TLS: one mode per
cluster"), which authenticates no server, is refused before any read and before a hub client is built, the hub itself
included (`KubeClient.verified`), as the issuer's TokenRequest refuses it. A delete's prune
also reads the namespace with the identity that deletes it, and deletes only one cmapi manages: the reader's answer may
be older than an import re-pointed since. Both uids are read on each delivery and never cached, because an
import Secret can point the same cluster id at another cluster. Before #983, every cluster in apply mode with no Secret was
written on the hub: a second cluster's create landed there, and its delete removed the hub's namespace of the same name.

**What apply mode writes and prunes (#756, #924).** A folder is whatever Git holds, and the renderer keeps some files as Git
holds them (each ResourceQuota and LimitRange that is not cmapi's own, `serviceaccounts.yaml`, `rolebindings.yaml`) and
drops each file it does not write. So before the first write the worker checks every document the plan writes and every
object it removes (`check_plan`, `core/sync.py`): each must be the request's Namespace or an object in the request's
namespace with a one-segment name, and each must be of a kind that cmapi writes to a folder, `WRITTEN_KINDS`
(`core/render/manifests.py`): Namespace, ResourceQuota, LimitRange, ServiceAccount and RoleBinding. That set sits beside the
renderer, built from its tables (`OBJECT_FILE_STEM`, the access plugins' `ACCESS_KINDS`), and is held equal, by `tests/service/test_apply_kind_scope_924.py`, to what a namespace with a
ServiceAccount and a grant renders and applies and to what the deliverer's ClusterRole may create. The client's table of
paths (`RESOURCES`) is not that set: it also holds what cmapi only reads (Pod, PersistentVolumeClaim, PolicyReport, Role).
Each write must also name the apiVersion of the path the client writes its kind to (`v1`, `rbac.authorization.k8s.io/v1`):
the API server refuses an apply patch of another version ("Incorrect version specified in apply patch", kubernetes
[`structuredmerge.go`](https://github.com/kubernetes/kubernetes/blob/master/staging/src/k8s.io/apimachinery/pkg/util/managedfields/internal/structuredmerge.go), `Apply`, fetched 2026-12-04), so it is refused before the first write too.
A plan that breaks any of these rules writes and deletes nothing: the PR path ends `failed`, the merged path `sync_failed`, and the
note names the object, with `kind-not-written` for a kind (`/problems/kind-not-written`). The rule is an allowlist, as
Argo CD's AppProject `namespaceResourceWhitelist` is: "Deny all namespaced-scoped resources from being created, except for
..." ([project.yaml](https://argo-cd.readthedocs.io/en/stable/operator-manual/project.yaml), fetched 2026-12-04). The
gitops and argocd modes are unchanged: their deliverer applies the folder with its own grants.

**Every request before the first write, each value as Kubernetes reads it (#1048).** `ApplyDelivery.prepare` runs
`check_plan`, which reads every file of the plan and of its previous folder and builds the body of every document the plan
writes (`scoped_documents`, with `apply_body` of `core/clients/kube.py`), and then has the client build every PATCH and every
DELETE of the apply whole, the URL with the cluster's address, the query and the body (`KubeClient.prepare_apply`,
`prepare_delete`), none sent; `deliver` sends what was built and builds nothing. So no value of the plan can stop an apply
after its first write: a file, a value or an object that cmapi refuses is refused before it, naming the file with the line
and the column where the reader stopped, or the object. Before, the body was built at each write, and a plain date in a kept document
(`reviewed: 2026-01-02`, which PyYAML builds as a `datetime.date`) raised `TypeError` after the documents before it were
written. What no check before the first write can know is the API server's answer to each write, and Kubernetes has no
transaction across objects: "These verbs with single resource support have no support for submitting multiple resources
together in an ordered or unordered list or transaction", and "When clients (including kubectl) act on a set of resources,
the client makes a series of single-resource API requests" ([Kubernetes API Concepts, Single resource
API](https://kubernetes.io/docs/reference/using-api/api-concepts/#single-resource-api), fetched 2026-12-08). So a write that
the server refuses (an adoption's changed resourceVersion, an admission webhook) or a connection lost after the first write
leaves the objects written before it, as it would for kubectl, and after a lost answer the last write's outcome is unknown.
The request then goes on as an apply that did not finish: on the PR path a refusal (400, 403, 409, 422) ends it
`sync_failed` at once, its note saying the cluster may hold part of the head, and any other failure is tried again at
`pollInterval` until `syncTimeout`; on the merged path a refusal or a lost connection is tried again until `syncTimeout`,
then `sync_failed`.
A later attempt may finish the request, and `:retry` applies the plan again.

The folder's one reader (`core/kube_yaml.py`) gives a YAML timestamp's text, as kubectl and Argo CD do: their reader,
sigs.k8s.io/yaml, takes it from go-yaml v2, which "for backward compatibility reasons ... set[s] it as a string"
(go.yaml.in/yaml/v2 v2.4.2, `decode.go`), and kubectl 1.37.1 sends `"2001-12-14t21:59:43.10-05:00"` for that plain value. A
key is the name JSON gives it, as sigs.k8s.io/yaml names it (`1` as `"1"`, `true` as `"true"`), named before the mapping is
built: Python's `True == 1` made `{true: a, 1: b}` one annotation where kubectl sends two. It refuses at its place what
Kubernetes tooling refuses or reads otherwise: a value that JSON cannot carry ("Numeric values that cannot be represented in
the grammar below (such as Infinity and NaN) are not permitted", and "A name is a string",
[RFC 8259](https://www.rfc-editor.org/rfc/rfc8259), sections 6 and 4), that is `!!binary`, `!!set`, `!!omap` and `!!pairs`,
also as a merge's source, `.nan` and `.inf`, and a key that is null or a float; an integer key past 64 bits; a key of another
type with the same JSON name as an earlier one (`{true: a, "true": b}`, whose winner in sigs.k8s.io/yaml is Go's map order);
an explicit tag that go-yaml would not read with that tag or value (`!!timestamp 2001-12-14 21:59:43.10 -5`, which is not one
of its time layouts, `!!int 1:30`, `!!float 012`, which go-yaml reads as octal 10); a plain key that go-yaml resolves to
another type (`0o17`, `y`), whose field it names otherwise; a merge that go-yaml reads otherwise (an alias of a sequence as
its source, or a key the mapping writes before a merge that sets it too, which go-yaml overwrites with the merged value); an
alias inside the node of its own anchor, aliases that pass go-yaml's limit ("document contains excessive aliasing", its
ratio of nodes decoded inside an alias) or add more than 3 MiB to a file (cmapi's own limit: the API server's
`MaxRequestBodyBytes`, as go-yaml's ratio counts nodes, not bytes); and an escape that names no character (`"\ud800"`, which
go-yaml's scanner refuses). kubectl refuses `.nan`, `.inf` and a null key too ("json: unsupported value: NaN"), writes
a float key in Go's float32 spelling (`1.0` as `"1"`), and sends the tagged ones without the type their tag declares. A
refusal names the problem, the line and the column, never the file's text: PyYAML's own message quoted an alias or a tag of
the file (`token: *abc` gave "found undefined alias 'abc'") and printed the file's line, and the refusal keeps nothing of
PyYAML's error. A refusal of an object shows its kind, name, namespace and apiVersion only when each is a scalar. The body writes a character past
U+FFFF as its UTF-8, since JSON's escape for it is a surrogate pair (RFC 8259, section 7) and go-yaml refuses each surrogate
escape; every other character keeps `json.dumps`'s escape, so the bytes of every other body are unchanged. The plan's gate
reads the folder with that reader, so the dry run refuses such a file with 409 `folder-not-yaml`, at the line and column
that apply mode's refusal of a stored plan names, and accepts what the apply sends; the confirming read compares a date's
text, and each key's name, with what the API server holds. The record: `docs/reviews/2026-12-08-issue-1048/README.md`.

**The way out of a refused kind on the merged path (#949).** On the PR path the request ends `failed`, holding nothing: a
person takes the object out of the folder in Git and sends the request again. On the merged path main already holds the plan
and the request holds the namespace, so `:retry` is the way out, as for any `sync_failed` request. Only a watch that a person's
`:retry` asked for, after the request last became `sync_failed`, reads main this way: a watch queued before the failure, still
waiting when another job of the request failed it, reads main as the first attempt does (`_retry_asked`, `jobs/watch_sync.py`).
Such a retry (`_apply_scope`) delivers when Git main's folder is the approved plan with only documents that cmapi does not
write taken out (`written_documents_match`, `core/sync.py`): main holds exactly the plan's files less those left with no
document, each file that lost no document holds the plan's text, and each that did holds the plan's other documents, objects or
not (a written `null` is a document, an empty `---` none), compared as the JSON that the deliverer sends, keys sorted, never as Python values. Python takes `True`, `1` and `1.0` as
equal; YAML does not ("Two nodes must have the same tag and content to be equal", [YAML 1.2.2](https://yaml.org/spec/1.2.2/),
3.2.1.3), and JSON writes them as three annotation names, `"true"`, `"1"` and `"1.0"` ("When a dictionary is converted into
JSON, all the keys of the dictionary are converted to strings", [Python `json`](https://docs.python.org/3/library/json.html)).
What it applies is the approved plan with those documents set aside, in the plan's order, never main's text, so exactly the
approved objects of the kinds that cmapi writes are written. A document that cmapi does not write is an object of a kind not in
`WRITTEN_KINDS`, or of such a kind in another API group (`written_document`): Kubernetes "uniquely identifies objects using a
combination of four attributes: API group, Resource type, Namespace, Name" ([Object Names and
IDs](https://kubernetes.io/docs/concepts/overview/working-with-objects/names/), fetched 2026-12-08), and kubectl's
`--prune-allowlist` is "A list of group-version-kinds (GVKs) to consider for pruning" ([Declarative Management of Kubernetes
Objects](https://kubernetes.io/docs/tasks/manage-kubernetes-objects/declarative-config/), fetched 2026-12-08). A DELETE names
no group, so a removed document of another group is refused before the first write with `kind-not-written`, never sent as a
delete of the core object of that name, and a core object of the same name that the plan keeps does not hide it (#1040's review; before it, the prune deleted that object). The retry sets such objects
aside from the previous folder too: one that the plan removes is neither deleted nor refused, and the read does not wait for its
absence. cmapi's prune deletes only the objects of the kinds it writes that the previous folder holds and the delivered folder
does not, as `--prune-allowlist` limits `--prune` to the kinds it names. The note of `applied` names every object set aside,
from the plan and from the previous folder, by kind, group and name only, and the Git revision it read. A main that still holds
such a document is refused again with `kind-not-written`, and a main that differs in anything else is refused as before. The
first attempt is unchanged: main must hold the plan exactly. The watch holds the request's row from its first read to its
commit, and `open_revert` takes the same row first, so a `:revert` cannot release the request while a retry writes the
cluster; the worker records a failure of either job in the same order, the request before the job (`REQUEST_FIRST`,
`worker.py`), so a handler resumed after its lease passed on and the recording of its job's failure never wait on each other. A `:revert` delivers nothing here: it restores the folder as it was before the plan, object included
(`jobs/open_pr.py`, `open_revert`), so the revert's own request is refused the same way and ends `failed`, and main keeps the
change that the cluster lacks.

**What the read compares.** The Namespace's labels and annotations that the plan writes, and the absence of each one it
drops from the previous folder; each ResourceQuota's `spec.hard` in both directions, by value, and its `scopes` and
`scopeSelector`; each LimitRange's `spec.limits` item by item, after the API server's defaults for a Container item
(`SetDefaults_LimitRangeItem`); and the absence of each object the previous folder held and the plan does not. A key that
matches `liveOnlyKeys` or an adoption skip prefix is the cluster's and left out, and a live key that neither the plan nor
the previous folder holds is the drift view's (#481), not the plan's. A read of one object that fails is a difference that
names it, never an absence; a cluster that cannot be read is a wait. Each ServiceAccount the plan writes must be there,
and each RoleBinding with its `roleRef` and `subjects` (the token issuer's binding is on every create). `argocd.argoproj.io/sync-options`,
cmapi's own prune policy, is compared although `liveOnlyKeys` leaves out the rest of `argocd.argoproj.io/*`. A planned
object marked for deletion is a difference. Quantities compare as the API server stores them: by value, rounded up to milli
scale (`SetDefaults_ResourceList`). The reader may list ServiceAccounts, RoleBindings, Pods and PersistentVolumeClaims but not get them, so the read lists
them in the namespace and takes the one of the plan's name (#1165). In gitops mode, `awaiting_prune` reads Git main as `watch_sync` does, and a difference that is not a
removal ends it at `syncTimeout` in `sync_failed` (review of PR #752).

**Every object is read live** (#753 B4; the owner, 2026-12-01: "always read live"). The read gets each object from the API
server through the cluster's reader (`_live`, `jobs/watch_sync.py`), in every mode, and never consults the watch cache. A
watch that has missed an event keeps serving the old object until its next relist, 30 minutes away, so a cache hit could
confirm a cluster that no longer matched the plan, and could keep a removed object present after it was gone. The reader's
get, and its list of ServiceAccounts and RoleBindings, carry no `resourceVersion`, which the API server answers as "Most
Recent": "The returned data must be consistent" (Kubernetes, [API concepts](https://kubernetes.io/docs/reference/using-api/api-concepts/#semantics-for-get-and-list),
"Semantics for get and list", fetched 2026-12-01). `resourceVersion="0"` would be "Any", "Always served from _watch cache_",
so the read never sets it. The watch cache stays for everything else that reads it: the drift view, the lists and capacity.
Each poll costs one call per planned or removed object: a get, or for a ServiceAccount or RoleBinding a list of the namespace.

**The deliverer's status, as signal** (`delivery.signal`, gitops only): `argocd` reads the Application of
`delivery.argocd`; `flux` reads the Kustomization of `delivery.flux` (`kustomize.toolkit.fluxcd.io/v1`: its `Ready`
condition, `lastAppliedRevision` and `lastAttemptedRevision`). The phrase joins each `sync_wait` note and the
`sync_failed` note, so "not applied yet" and "applied and refused" can be told apart; it never confirms and never fails a
request. A Flux signal needs `get` on that Kustomization for the reader, in its namespace; without it the note says
"forbidden to the reader".

**A newer request cannot supersede an unconfirmed one.** The namespace's lock (`uq_cr_open_namespace`) is held in
`merged`, `awaiting_prune` and `sync_failed`, so a later request for the namespace is refused with 409 `change-pending`
until this one ends. A change of the folder that no request made (a direct commit) is refused at once.

![In gitops mode cmapi merges, whatever deliverer applies main, and watch_sync confirms by read_plan: the live Namespace keys, quota hard values, LimitRange limits and the absence of removed objects against the approved plan. Argo CD's gate runs first only in argocd mode. The deliverer's status is signal only. Matches: synced. Differs at syncTimeout: sync_failed with each difference named. Only unpruned removals: awaiting_prune with an operator's notice, then a read of absence. Built in #751 (PR #752).](diagrams/gitops-delivery/gitops-read.light.png)

*Built in #751's pull request (PR #752); merged. On CRC the confirming read has run in apply mode (run 48b); `gitops` mode has not run there yet. One request after the merge, in `gitops` mode, and the read every mode ends with.*

```text
merge (gitops, argocd, every delete) --> main holds the plan's folder --> the deliverer applies main
watch_sync, every pollInterval:
  main's folder is not the plan --> sync_failed at once ("Git main's folder differs")
  argocd mode only: Argo CD Synced at a revision with the merge, first (unchanged)
  read_plan: Namespace keys, quota hard values by value, LimitRange limits after the server's defaults,
             each removed object absent; never liveOnlyKeys or adoption.yaml's skip prefixes;
             every object read live from the API server, never from the watch cache (#753)
    matches --> synced
    differs at syncTimeout --> sync_failed, each difference named (event sync_differences)
    only unpruned removals at syncTimeout --> awaiting_prune, an operator's notice --> prune job reads --> synced
gitops delete: awaiting_prune at the merge --> synced when a read finds the namespace gone
the deliverer's status (delivery.signal): beside the differences in the notes, never the proof
```

## Optional integrations: sync signal, operations, events

cmapi runs fully with no Argo Workflows, no Argo Events and no Argo CD Notifications. Each sits behind an extension point with a built-in default. Turning one on adds capability; turning it off, or losing it, never touches the request path. The reasoning behind each choice is in cmapi — Argo Events and Workflows Technical Review.

| Capability | Built-in default (no Argo) | With the optional integration |
| --- | --- | --- |
| Sync status | The worker reads each merged request's objects every 30 seconds (the full-plan read, #751); every object is read from the API server, never from the watch cache, and a 404 that is not a Kubernetes NotFound is a failed read, not an absence; in argocd mode it reads the root Application first | Argo CD Notifications push results; polling drops to a 10-minute reconcile pass. *Built (#26): the receiver, `POST /api/v1/webhooks/argocd`, with a bearer token per cluster (Secret `cmapi-argocd-webhook`) and a notification acted on once (the SHA-256 of its body, in `webhook_deliveries`); it moves the waiting read to now, and the read decides. Not built: the drop to the reconcile pass and the per-cluster `syncSignal: notify` (#767), so polling stays at `pollInterval`* |
| Operations: cluster-onboard, rebuild-verify, adoption-sweep, bulk-migrate, promote | The built-in engine runs the steps inside the cmapi worker, with state in PostgreSQL | Argo Workflows (or Tekton) runs the same steps as pods, with its UI, archive and S3 reports |
| Fan-out limits | Per-cluster cap enforced through the jobs table | Workflow semaphores |
| Outbound events | Off, or a signed webhook or Kafka topic that any consumer can read | Argo Events Sensors are one such consumer; cmapi does not know they exist |
| Teams and email updates | notify job | Unchanged |

Argo CD Notifications ships with OpenShift GitOps, so it is the cheapest to switch on, but it is still switched on per cluster.

**Configuration.** One file, read at startup and on /admin/reload. A cluster's entry in clusters.yaml can override the sync signal, so notifications roll out one cluster at a time. *Not built (#767): an entry takes only `poll`, and another value stops the start (#264).*

```yaml
# config/integrations.yaml
syncSignal:
  default: poll              # poll | notify
  pollInterval: 30s          # used where notify is off
  reconcileInterval: 10m     # used where notify is on
operations:
  engine: builtin            # builtin | argo-workflows | tekton
  builtin:
    maxConcurrentSteps: 4    # separate from request jobs, so operations never starve them
  argoWorkflows:
    namespace: cmapi-workflows
    image: registry.ephico2real.com/caas/cmapi-ops:1.0.0
  tekton:
    namespace: cmapi-pipelines
    image: registry.ephico2real.com/caas/cmapi-ops:1.0.0
events:
  publisher: none            # none | webhook | kafka
  webhook:
    url: https://events.ephico2real.com/cmapi
    hmacSecretRef: cmapi-events-hmac
  kafka:
    bootstrap: kafka.ephico2real.com:9093
    topic: cmapi.events

# config/clusters.yaml, per cluster (not built: notify is #767, and clusters.yaml refuses it until then, #264)
- clusterId: OCP_GF1
  syncSignal: notify         # this cluster has Argo CD Notifications configured
```

**One step library, any engine.** *Built (#26): the built-in engine, its step library and four templates (tiers-rerender, rebuild-verify, reconcile, cluster-onboard), and the Operations API; the Argo Workflows and Tekton adapters are not. The decisions the design left open, with their sources, are in docs/reviews/2026-12-01-issue-26-operations/design.md: the step's identity (delegation, D3), the retry semantics (Argo's retryStrategy, D4), surviving a dead worker (D5), cancel (D6), how a waiting step ends with its request (D7), and what is not built (D12). The template's exit step, `onExit`, is built with #765: it runs once every other step has ended, whatever the end, a cancel included; a cancel does not stop it; and a run whose other steps succeeded is Failed when it failed, as Argo's controller decides (docs/reviews/2026-12-08-issue-765, D9).* An operation template is data in config/operations/. Its steps are Python functions in cmapi.ops, shipped both in the worker image and as the cmapi-ops container. The built-in engine calls the functions in-process. The Argo adapter renders the same template into a Workflow with one cmapi-ops container per step, and the Tekton adapter renders a PipelineRun. A template changes in one place and behaves the same on every engine.

```yaml
# config/operations/cluster-onboard.yaml
name: cluster-onboard
parameters: [cluster-id]
retry: {limit: 3, backoff: 30s, factor: 2}
steps:
  - {name: wait-import}                    # the baseline's import Secret appears and connects
  - {name: preflight,        after: [wait-import]}
  - {name: propose-registry, after: [preflight], outputs: [request-id]}
  - {name: wait-request,     after: [propose-registry],
     inputs: {request-id: "{{steps.propose-registry.outputs.request-id}}"}}
  - {name: smoke-test,       after: [wait-request]}
onExit: cleanup
```

```python
# cmapi/core/operations.py
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Literal, Protocol

from cmapi.core.models import Api


class RunStatus(Api):
    operation_id: str
    run_name: str
    phase: Literal["Pending", "Running", "Succeeded", "Failed", "Error", "Stopped"]
    finished_at: datetime | None = None
    report: dict | None = None                  # built-in engine keeps the report here
    report_url: str | None = None               # Argo and Tekton put it in S3


class OperationsEngine(Protocol):
    name: Literal["builtin", "argo-workflows", "tekton"]

    async def available(self) -> bool: ...                       # CRDs present, API reachable
    async def submit(self, operation_id: str, template: "OperationTemplate",
                     parameters: dict[str, str]) -> str: ...      # returns the run name
    async def cancel(self, run_name: str) -> None: ...             # stop; onExit still runs
    def watch(self) -> AsyncIterator[RunStatus]: ...               # phase changes for cmapi's runs
```

**Built-in engine.** *Built (#26): `cmapi/src/cmapi/core/operations.py`, migration `0013`; operation_steps also has `cluster_id`, `inputs` and the row's times, and operations is docs/07's table with the changes 0013's docstring lists.* Each step is a job of kind operation\_step in the existing jobs table, and its state lives in operation\_steps, so a worker restart resumes where it stopped. Retries follow the template's retry block. A fan-out step gets one row per item, capped per cluster. Without Argo you lose its UI, the workflow archive and pod-level isolation; reports go into the operations row as JSON instead of S3. Cluster bootstrap is the baseline's job, so no step needs cluster-admin.

```sql
CREATE TABLE operation_steps (
  operation_id  VARCHAR(40)  NOT NULL REFERENCES operations (operation_id),
  step          VARCHAR(80)  NOT NULL,
  item          VARCHAR(253) NOT NULL DEFAULT '',   -- fan-out item; '' for a single step
  phase         VARCHAR(20)  NOT NULL DEFAULT 'Pending',
  attempts      INT          NOT NULL DEFAULT 0,
  outputs       JSONB,
  last_error    TEXT,
  PRIMARY KEY (operation_id, step, item)
);
```

**Operations API, the same on every engine.** POST /api/v1/operations starts a template; GET /api/v1/operations/{id} is the status of record; POST /api/v1/operations/{id}:cancel stops it. Starting one needs operations:run, held by cmapi-operator and cmapi-admin. *Built (#26): each of the four routes, and GET /api/v1/operations, needs operations:run where the run acts (design.md, D9); a start needs an Idempotency-Key.* Four rules apply whichever engine runs the steps:

- Steps change managed objects only by calling cmapi. The only exception is read-only checks.
- Runs start only through cmapi, which records an operations row and labels Argo or Tekton runs cmapi.net/operation-id.
- No pause nodes: a step that needs approval opens a cmapi request and polls it, and people approve it in cmapi, with :approve; the starter of the operation cannot approve what it opened where the environment forbids self-approval.
- Steps call cmapi as svc-cmapi-workflows, and every request they open records both that client and the person who started the operation.

**Events.** The EventPublisher has three adapters: none (the default), webhook (an HMAC-signed POST with the signature in X-Cmapi-Signature) and kafka. The outbox is written only when a publisher is on, in the same transaction as request\_events, and a publish job drains it. Argo Events reads the webhook or the Kafka topic like any other consumer.

**Failure isolation.** No optional integration sits in the request path.

- If the configured engine is unreachable at startup, cmapi starts anyway and stays ready. POST /api/v1/operations returns 503 operations-engine-unavailable until the engine comes back.
- If notifications stop arriving, the reconcile pass catches up.
- If the event bus is down, the outbox holds events until it recovers.

GET /api/v1/admin/integrations reports each integration's mode and health, per cluster for the sync signal.

**Testing.** CI runs every operation template on the built-in engine against a kind cluster. The integration environment runs the same templates on Argo Workflows, with the same expected results.

## Roadmap plugins

Each roadmap item is a plugin or a core extension point, so none of them changes the contract for existing endpoints. Placement and rightsizing come first after launch; the rest are backlog. SA token guardrails (lifetime caps, active-token limits, issuance alerts) are deferred and not designed here.

| Item | Shape | What it adds | Timing |
| --- | --- | --- | --- |
| Placement | Capacity plugin endpoint | POST /api/v1/capacity:place | Phase 3, before launch |
| Rightsizing loop | New plugin, rightsizing | Weekly recommendations and PRs | First quarter after launch |
| Change sets and promote | Core extension | Linked requests across clusters | Backlog |
| Temporary quota bursts | Quotas plugin extension | Quota with an expiry and automatic revert | Backlog |
| Capacity forecasting | Capacity plugin endpoint | Days until each cluster runs short | Backlog |
| Showback | New plugin, showback | Cost per team, cluster and month | Backlog |
| Ownership attestation | New plugin, ownership | Owner and team labels, 90-day confirmation | Backlog |
| Outbound events | Core extension point | CloudEvents to subscribers | Backlog |
| Tamper-evident audit | Core database change | Hash-chained request\_events | Backlog |

**Placement.** Now designed in full in the Placement section, with reservations, zone-failure headroom and accuracy checks, and delivered in Phase 3.

**Rightsizing loop.** Designed in the Usage analysis tab. A daily fleet sweep reads each cluster's last 14 days from Thanos and stores verdicts and recommendations. The weekly loop applies the rnd and qa decreases teams have opted in to.

**Change sets and promote.** POST /api/v1/changesets takes a list of writes across clusters and returns one changeset with a linked ChangeRequest per item. Each item gets its own PR and approval rule, and the changeset status rolls up from its members. POST /clusters/{id}/namespaces/{ns}:promote {targetClusterId} copies the namespace's settings to the target cluster's environment and applies that environment's approvals. Adds a changesets table and a changeset\_id column on change\_requests.

**Temporary quota bursts.** PUT or PATCH on the quota accepts expiresAt. The planner records the current quota as the revert target, and a burst\_revert job opens the revert PR at expiry. That PR needs no approval because it restores an approved value. Maximum burst length is set per environment (proposed: 14 days).

**Capacity forecasting.** GET /capacity/forecast fits a linear trend to 90 days of capacity\_snapshots for quota committed and requested, and returns days until quota headroom falls below 20%. It exports cmapi\_capacity\_days\_to\_threshold{cluster\_id, resource} and alerts at 30 days. It returns insufficient-history until 30 days of snapshots exist.

**Showback.** Rates per environment in config (cost per core-hour and per GiB-hour of requests). GET /api/v1/reports/showback?month=2026-11 groups by cluster, cost-center and team. It needs the cmapi.net/cost-center label, which the policy bundle then requires on new namespaces.

**Ownership attestation.** The policy bundle requires the cmapi.net/team label and the cmapi.net/team-dl annotation. Every 90 days the notifier asks the team DL to confirm the namespace is still needed; confirming records cmapi.net/attested-at. No answer within 14 days opens an expiration:set request 30 days out, for non-prod namespaces only (prod never expires; there it alerts approver-platform instead). A daily check flags namespaces whose requester no longer appears in the directory, so the team DL can confirm who owns it now.

**Outbound events.** An EventPublisher extension point emits CloudEvents 1.0 over HTTPS webhooks: net.cmapi.changerequest.created, .approved, .merged, .synced, .failed and .timeout, each with clusterId and requestId. Subscriptions live in an event\_subscriptions table with a signing secret per subscriber. A ServiceNow subscriber can open a change ticket for prod requests.

**Tamper-evident audit.** request\_events gains prev\_hash and row\_hash, where row\_hash = SHA-256(prev\_hash + the canonical row). The application's database role gets INSERT and SELECT only on that table, with no UPDATE or DELETE. A daily job verifies the chain and alerts on a break.

These items add three keys to the conventions table: cmapi.net/team-dl, cmapi.net/team and cmapi.net/cost-center, plus the cmapi.net/attested-at annotation.

## Delivery plan

Superseded by the resequenced plan in Design and Architecture; kept here for reference. Five phases to launch, each ending in something a team can use, then one post-launch phase and a backlog; no phase starts until the previous one's exit check passes. Adoption and the single policy bundle are both in before launch.

1. **Core and reads.** App factory, plugin discovery, cluster import (cmapi-imports Secrets plus clusters.yaml policy), Keycloak auth (realm as code, LDAP federation, token verification, roles mapped to permissions), problem errors, metrics and logs; read plugins: namespaces (read), rbac-read, identity-read, sync. Exit: every read endpoint live on two clusters, Service health dashboard populated.
2. **First write path.** Pipeline, idempotency and lock, the Kyverno policy bundle (API plan, CI and admission on every cluster), raw manifest renderer with config/tiers.yaml, Git provider in rest mode, status worker, webhook receivers (Git; Argo CD Notifications where a cluster opts in, polling elsewhere), approvals engine; namespaces and metadata writes. Exit: an rnd namespace goes from POST to synced with no manual step.
3. **Quota and capacity.** cmapi-capacity in remote mode, with the reader's monitoring grants from the cluster baseline and snapshots every capacity.snapshotInterval, and the capacity plugin as its gateway; quotas and limitranges planners with capacity checks, quota analyses, cluster metadata and selectors in clusters.yaml, placement with reservations (POST /capacity:place), Change flow dashboard. Exit: an oversized quota request is flagged and routed to platform approval.
4. **Access.** serviceaccounts, sa-grants and scc-grants with allowlists, sa-tokens. Exit: a team SA with a namespace edit grant and the anyuid SCC created through the API, audited end to end.
5. **Lifecycle and launch.** adoption of labelled namespaces with the exclusion ConfigMap and the unmanaged-namespaces report, expiration, delete with extra approvals and Prune=confirm, reports, notifier, operations engine (built-in by default; Argo Workflows and Tekton adapters optional) with cluster-onboard and rebuild-verify, portal integration, generated CLI, runbooks, alerts. Exit: KPIs reported for one month; v1 contract frozen.

**After launch.**

- **Phase 6, first quarter after launch.** The rightsizing loop and the weekly rebalance report. Exit: the first rightsizing PRs are merged, and the placement backtest shows zero overcommit breaches over 30 days.
- **Backlog, in any order.** Change sets and promote, temporary quota bursts, capacity forecasting, showback, ownership attestation, outbound events, tamper-evident audit. SA token guardrails are deferred.

## Diagram sources

The gitops delivery figure (#751) is `docs/diagrams/gitops-delivery/source.html`, written by hand from the diagram-kit template. To render again: `/Users/olasumbo/gitRepos/diagram-kit/.venv/bin/diagram-render docs/diagrams/gitops-delivery/source.html docs/diagrams/gitops-delivery gitops-read`, which writes the light PNG only when its checks pass. The picture, its text twin and the page change together.

The Git delivery figures (#286) are `docs/diagrams/git-delivery/source.html`. It is edited by hand with diagram-kit's `/visual`, as the gitops figure is; the draft script that wrote it until 2026-12-01 is removed, because two sources of one figure drift (#869). To render again: `/Users/olasumbo/gitRepos/diagram-kit/.venv/bin/diagram-render docs/diagrams/git-delivery/source.html docs/diagrams/git-delivery architecture,states,apply-sequence`: diagram-kit at main `548d42f`, whose `pyproject.toml` says 0.2.6 (the installed package's metadata says 0.2.5). It writes the light PNGs only when its checks pass. The picture, its text twin and the page change together.
