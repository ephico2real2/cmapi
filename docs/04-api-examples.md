# cmapi: API examples

This document shows each operation of the cmapi API that is built, with a curl sample and a real request and response. The payloads are not written by hand. A run of the service suite recorded them, and the OpenAPI document holds the same ones, so Swagger UI at `/docs` and ReDoc at `/redoc` show what this document shows.

## How to read it

- **Where the payloads come from.** `cmapi/tests/service/test_api_samples.py` walks the API in one scenario on the test instance of the service suite: PostgreSQL 16, a fake Git host and a fake cluster named `CRC` in environment `dev`, with a fake Kyverno report and a fake Node for the Policies and Capacity calls. It writes `cmapi/src/cmapi/contract/samples.json`, whose last commit is of 2026-11-23. Every operation of `cmapi/contract/openapi.json` has a recorded call, and the same test fails when one has none (`test_each_operation_has_a_sample_from_a_run`). No payload here is from CRC or from kind.
- **What differs on a real instance.** Request IDs, times, etags, cursors and hashes are those of that run. The host in each curl sample is the `publicUrl` of the test instance.
- **Tokens.** Each sample sends `Authorization: Bearer $TOKEN`. No token is in the samples. [`docs/15-keycloak-integration.md`](15-keycloak-integration.md) says how a caller gets a token, and [`docs/14-authorization.md`](14-authorization.md) says which role each permission needs.
- **Long lists.** A list in a response is cut to its first item, and a line under the block says so.

## Rules for each call

| Rule | Detail |
|---|---|
| The instance | Call the instance that serves the environment of the cluster. Another instance answers 422 `environment-not-served` |
| Writes | A write to a namespace returns 202 with a change request. The change reaches the cluster through a pull request after approval |
| `Idempotency-Key` | Necessary on each write to a namespace, at most 100 characters, and not read on a `?dryRun=true` call (`plugins/namespaces/router.py`, `_idem`). For 24 hours, the same caller retrying the same request with the same key gets the original request in its current state, with the same `requestId` (`_replay` and `core/views.py`, `request_view`), not a stored copy of the first response. The caller is the token's subject, and the key is stored and looked up under it (#592): a service that sends `onBehalfOf` holds its own key, so its retry replays, and the person it names cannot replay that request with the key. The person's own use of that key is a request of their own (#603). Without it the answer is 400 `idempotency-key-required`. The same key with a different request is 409 `idempotency-replay`. The expiry calls do not compare `justification`, so a retry that changes only it gets the original request. Make a new key for each new action (`$(uuidgen)` in a shell), and send the same key again only to retry that same call. The fixed keys in the samples below are examples, not values to copy. Clients that generate the key, so that a person never types one, are #282 |
| `If-Match` | Necessary on a change, a delete, an extension, a new expiry date and the removal of the expiry (`:extend`, `:set`, `:makePermanent`). Its value is the `etag` of `GET .../namespaces/{ns}` in double quotes, as the `ETag` header gives it. A list of tags (`If-Match: "a", "b"`) passes when one of them is the current etag (RFC 9110, section 13.1.1). Send the list in one comma-separated `If-Match` field: the front door's nginx answers 400 to a second `If-Match` line (#582). Without it, or with `If-Match: *`, the answer is 428 `precondition-required`: cmapi refuses `*` on purpose, where RFC 9110 lets it match any namespace that exists, because it proves no read (RFC 6585, section 3; #571). A weak tag (`W/"..."`) never matches, and with an old value the answer is 412 `precondition-failed`, whose `etag` is the current one. An Idempotency-Key replay still needs If-Match and refuses `*`, and returns the original request in its current state without comparing the tag |
| Conditional reads | `/openapi.json`, `/openapi.yaml`, `GET /api/v1/metadata-keys`, `GET /api/v1/capacity` and the files under `/static/swagger` and `/static/redoc` send an `ETag`, and evaluate the preconditions in the order of RFC 9110, section 13.2.2 (`core/etag.py`, `not_modified`). An `If-Match` that is not `*` and lists no strong tag equal to the `ETag` is 412 `precondition-failed`, with the current tag in `etag`, before `If-None-Match` is read. Then a matching `If-None-Match` (weak comparison, `*` matches) is 304 with no body. The static files also send `Last-Modified`: without `If-Match`, an `If-Unmodified-Since` earlier than it is 412, and without `If-None-Match`, an `If-Modified-Since` at or after it is 304. A date field that is not one valid HTTP-date, a list of dates or a second line of it is ignored (#604, #619, #620). A valid date has the day name of its date, a year from 1900, and a time to 23:59:59, or 23:59:60 on the last day of a month (a leap second) |
| `Range` | Not supported. The files under `/static/swagger` and `/static/redoc` ignore `Range` and `If-Range`: they answer 200 with the whole file, or 304, and both say `Accept-Ranges: none`. The preconditions above are unchanged (RFC 9110, sections 14.2 and 14.3; `main.py`, `ConditionalStaticFiles`; #649). No other route reads `Range` |
| `Content-Type` | Each call with a body sends `Content-Type: application/json`, as each sample does; a media type that ends in `+json`, such as `application/merge-patch+json`, is read too. A body with no `Content-Type`, or with one that is not JSON, is not read as JSON and is 422 `validation-failed`: FastAPI's strict check since 0.132.0, which cmapi keeps (#651) |
| `HEAD` | Every `GET` also answers `HEAD` (RFC 9110, sections 9.1 and 9.3.2), with the status and headers of the `GET` and no body: the same sign-in and permission, and the same `ETag`, `Cache-Control` and `Content-Length`, so `curl -I` checks a tag or a 401 without the body. A `HEAD` of `GET /api/v1/quotas:export` sends no rows, so it writes no audit event: only the `GET` is an export. The OpenAPI document lists the `GET` only (#605) |
| `?dryRun=true` | On every write to a namespace (a create, a change, a delete and each of the three expiry calls), it returns 200 with the plan and writes nothing: no request, no pull request. It makes the checks of the call it previews, so it is refused where that call would be. A delete's plan lists each file of the folder, at any depth and whatever made it, as `removed` and renders none (#602, #616); a folder that holds a submodule is 409 `folder-holds-submodule`. Every other write (`:approve`, `:reject`, `:cancel`, `:retry`, `:revert`, the admin calls, `:probe`) has no dry run and answers any `dryRun` with 400 `dry-run-not-supported`, so a preview never runs for real (`core/docs.py`, `refuse_dry_run`; #606) |
| A change of metadata | `PATCH .../namespaces/{ns}` is a JSON merge patch (RFC 7396) inside `labels` and `annotations`: a key left out keeps its value, a value sets it, and `null` removes it. The keys that the namespace name is made of (`namespacePrefix`, `namespaceSuffix`) and the keys that cmapi fills in (`value: {from: ...}`) keep their values: sending the value back is accepted, and another value is refused. `x-cmapi-edit` of each key in `GET /api/v1/metadata-keys` says how it may change, and the dry run's `metadataDiff` lists each effective change with `before`, `after` and `source` (`core/metadata.py`, `edit_rule` and `metadata_diff`; #481) |
| One request per namespace | A second submit while a request holds the namespace is 409 `change-pending`, with the holder's `requestId`. `GET .../namespaces/{ns}` shows the holder in `sync.openRequest`, and `sync.state` compares Git (`git`) with the live namespace: `pending`, `drift` (each key in `sync.driftedKeys`), `in-sync` or `unknown` (`plugins/namespaces/state.py`, `sync_state`) |
| Finding a namespace | `GET .../namespaces?q=pay&mnemonic=abc&limit=10` matches the name, the team and the app, names that start with `q` first, and returns `total` and `facets.mnemonics`. With no parameter it is every managed namespace by name |
| Protected namespaces | A delete of a namespace whose labels in Git match `protected.labels` of `approval-rules.yaml` is 422 `namespace-protected`. `GET .../namespaces/{ns}` shows `protected` and `protectedBy` (`core/approvals.py`, `decide`; `core/models.py`) |
| Errors | RFC 9457 problems, media type `application/problem+json`, with a `code` field. The last section lists the ones that the run met |

## To write this document again

After a change to the API, in `cmapi/`:

1. `CMAPI_WRITE_SAMPLES=1 PYTHONPATH=src:tests/service python -m pytest tests/service/test_api_samples.py -q -W ignore`
2. `CMAPI_WRITE_CONTRACT=1 PYTHONPATH=src:tests/service python -m pytest tests/service/test_api_docs.py -q -W ignore -k committed_contract`
3. `python ../scripts/api-examples-doc.py --write`

The CI job `api-contract` fails when the part below is not what `scripts/api-examples-doc.py` writes.

## Designed and not built

`docs/02` specifies more endpoints than the code has. These have no example here, because `cmapi/contract/openapi.json` has no operation for them. The list is the paths of `docs/01` and `docs/02` that the OpenAPI document lacks, compared on 2026-11-18:

- Namespaces: `GET .../namespaces/{ns}/expiration`, `.../quota` writes, `.../limitrange`, `.../usage`, `.../analysis`, `.../drift`, namespace and service-account metadata, service accounts with their grants and SCC grants (their tokens are built, #24), `:promote`, and adoption (`/adoption/candidates`, `/adoption/skipped`, `:adopt`, `/adoption:scan`). The built namespace calls are the list, create, read, change, delete and `:extend`, `:set` and `:makePermanent`.
- Clusters: `GET /clusters/{id}`, `GET` and `/health` on the cluster path, `/clusters/{id}:probe`, `/admin/clusters:propose`, `/sync`, the analysis routes with `/analysis/sweeps:run`, and `/analysis/summary`. Cluster import has no endpoint: it is done with Secrets (`docs/18-configuration.md`).
- Live RBAC and identity reads: `.../namespaces/{ns}/roles` and `/rolebindings`, `/clusterroles`, `/clusterrolebindings`, `/sccs`, `/users`, `/users/{name}` with its bindings, and `/groups`, `/groups/{name}` with its bindings.
- Tiers: `GET /tiers/{tier}` and `/tiers/{tier}/namespaces`. Only `GET /tiers` is built.
- Capacity: `/capacity:check`, `/capacity:place`, `/capacity/forecast`, `/capacity/history`, `/clusters/{id}/capacity`, its history and `snapshots:run`. Only `GET /capacity` is built.
- Policies: `GET /policies`. Only `GET /policies/results` and `GET /policies/rejections` are built.
- Reports (`/reports/*`), operations (`/operations`, `/operations/{id}`, `:cancel`), `/changesets`, the webhooks (`/webhooks/git`, `/webhooks/argocd`) and `POST /admin/reload`.

The routes `/healthz`, `/readyz`, `/problems`, `/problems/{code}`, `/openapi.json`, `/openapi.yaml`, `/docs`, `/docs/oauth2-redirect`, `/docs/redoc-start.js`, `/docs/swagger.css`, `/redoc` and `/docs/changelog`, and the files under `/static/swagger` and `/static/redoc`, are built and have no example, because they are not in the OpenAPI document (`include_in_schema=False` in `cmapi/main.py` and `routers/health.py`; the static files are mounts). `docs/08-code-status.md`, section 4, lists the same gaps and may lag the code.

<!-- examples:begin -->
## Namespaces and metadata

Adopt a namespace that exists on a cluster and that cmapi does not manage: list the candidates, see why a labelled namespace is skipped, and plan or request one adoption. Each adoption is a change request, approved by a person, delivered by a pull request.

### List the namespaces that can be adopted

`GET /api/v1/clusters/{cluster_id}/adoption/candidates`

Permission: `namespaces:write`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/adoption/candidates -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/adoption/candidates`.

The answer was 200 (`application/json`):

```json
{
  "items": [
    {
      "application": null,
      "detail": "",
      "labelled": true,
      "missingKeys": [
        {
          "key": "cmapi.net/team",
          "kind": "label",
          "required": true,
          "value": null
        }
      ],
      "name": "abc-rnd",
      "recognised": [
        "company.net/provisioner=cluster-configs"
      ],
      "rule": null,
      "state": "candidate"
    }
  ],
  "label": "cmapi.net/adopt",
  "total": 1
}
```

`body.items[0].missingKeys` has 5 items in the run. The first is shown.

### List the labelled namespaces that a rule skips

`GET /api/v1/clusters/{cluster_id}/adoption/skipped`

Permission: `namespaces:write`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/adoption/skipped -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/adoption/skipped`.

The answer was 200 (`application/json`):

```json
{
  "items": [
    {
      "application": "legacy-tools",
      "detail": "The Argo CD Application legacy-tools tracks legacy-tools",
      "labelled": true,
      "missingKeys": null,
      "name": "legacy-tools",
      "recognised": [],
      "rule": "tracked-elsewhere",
      "state": "skipped"
    }
  ],
  "label": "cmapi.net/adopt",
  "total": 1
}
```

### Adopt an existing namespace

`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}:adopt`

Permission: `namespaces:write`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev:adopt -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'Content-Type: application/json' -d '{"annotations": {"cmapi.net/team-dl": "abc-team@ephico2real.com"}, "justification": "Bring abc-rnd under cmapi", "labels": {"cmapi.net/team": "abc"}}'
```

The run sent `POST /api/v1/clusters/CRC/namespaces/abc-rnd:adopt` with this body:

```json
{
  "annotations": {
    "cmapi.net/team-dl": "abc-team@ephico2real.com"
  },
  "justification": "Bring abc-rnd under cmapi",
  "labels": {
    "cmapi.net/team": "abc"
  }
}
```

The answer was 202 (`application/json`):

```json
{
  "action": "adopt",
  "approval": {
    "approvals": [],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [
      {
        "group": "approver-platform",
        "needed": 3
      }
    ],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [
      {
        "count": 3,
        "group": "approver-platform",
        "reason": "Value beyond the tier; Adoption of an existing namespace; Adoption with findings"
      }
    ],
    "timeoutHours": 8
  },
  "baseSha": "36b471a3fb9539a534e21e0c7ba20cfca575c6af",
  "beyondTier": {
    "approvals": [
      {
        "count": 1,
        "group": "approver-platform",
        "reason": "Value beyond the tier"
      }
    ],
    "keys": [
      {
        "key": "requests.cpu",
        "requested": "40",
        "tier": "32"
      }
    ]
  },
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:46.841648Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:46.867092Z",
      "by": "ola",
      "event": "plan_needs_approval",
      "note": "waiting for [('approver-platform', 3)]",
      "status": "pending_approval"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/abc-rnd/limitrange-abc-rnd-limits-cpu.yaml": "added",
    "clusters/CRC/namespaces/abc-rnd/limitrange-abc-rnd-limits-memory.yaml": "added",
    "clusters/CRC/namespaces/abc-rnd/namespace.yaml": "added",
    "clusters/CRC/namespaces/abc-rnd/resourcequota-abc-rnd-quota.yaml": "added"
  },
  "instance": "nonprod",
  "justification": "Bring abc-rnd under cmapi",
  "links": {
    "events": "/api/v1/requests/req-20261203-0016/events",
    "self": "/api/v1/requests/req-20261203-0016"
  },
  "mergeSha": null,
  "namespace": "abc-rnd",
  "planHash": "b947543cf33bc4bacc0f349a4f53f478d50c13d12392db481bbe60f53eddaf41",
  "plugin": "adoption",
  "pr": null,
  "reason": null,
  "requestId": "req-20261203-0016",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "pending_approval",
  "updatedAt": "2026-12-03T02:52:46.709948Z"
}
```

`body.approval.reasons` has 4 items in the run. The first is shown.

The run sent `POST /api/v1/clusters/CRC/namespaces/abc-rnd:adopt?dryRun=true` with this body:

```json
{
  "justification": "Bring abc-rnd under cmapi"
}
```

The answer was 200 (`application/json`):

```json
{
  "adoption": {
    "keys": [
      {
        "kept": false,
        "key": "kubernetes.io/metadata.name",
        "kind": "label",
        "managers": [
          "kube-apiserver"
        ],
        "why": "none of its managers is kubectl-client-side-apply, whose fields Argo CD's client-side apply migration takes over, so it stays on the cluster"
      }
    ],
    "label": "cmapi.net/adopt",
    "missingKeys": [
      {
        "key": "cmapi.net/team",
        "kind": "label",
        "required": true,
        "value": null
      }
    ],
    "notAdopted": {
      "RoleBinding": 0,
      "ServiceAccount": 0
    },
    "objects": [
      {
        "kind": "Namespace",
        "name": "abc-rnd",
        "resourceVersion": "100",
        "uid": "uid-ns-1"
      }
    ],
    "recognised": [
      "company.net/provisioner=cluster-configs"
    ],
    "snapshotHash": "4faf2e011429cbd08f98b6a27fd293c9bb220471dc4084f383d8e48d4dcc9435",
    "supplied": {
      "annotations": {},
      "labels": {}
    }
  },
  "approval": {
    "approvals": [],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [
      {
        "group": "approver-platform",
        "needed": 3
      }
    ],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [
      {
        "count": 3,
        "group": "approver-platform",
        "reason": "Value beyond the tier; Adoption of an existing namespace; Adoption with findings"
      }
    ],
    "timeoutHours": 8
  },
  "beyondTier": {
    "approvals": [
      {
        "count": 1,
        "group": "approver-platform",
        "reason": "Value beyond the tier"
      }
    ],
    "keys": [
      {
        "key": "requests.cpu",
        "requested": "40",
        "tier": "32"
      }
    ]
  },
  "capacity": {
    "bindingResource": null,
    "fresh": true,
    "source": "adoption",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/abc-rnd/limitrange-abc-rnd-limits-cpu.yaml": "added",
    "clusters/CRC/namespaces/abc-rnd/limitrange-abc-rnd-limits-memory.yaml": "added",
    "clusters/CRC/namespaces/abc-rnd/namespace.yaml": "added",
    "clusters/CRC/namespaces/abc-rnd/resourcequota-abc-rnd-quota.yaml": "added"
  },
  "etag": "0",
  "files": {
    "clusters/CRC/namespaces/abc-rnd/limitrange-abc-rnd-limits-cpu.yaml": "apiVersion: v1\nkind: LimitRange\nmetadata:\n  name: abc-rnd-limits-cpu\n  namespace: abc-rnd\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: custom\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\nspec:\n  limits:\n  - type: Container\n    defaultRequest:\n      cpu: 100m\n    max:\n      cpu: '2'\n",
    "clusters/CRC/namespaces/abc-rnd/limitrange-abc-rnd-limits-memory.yaml": "apiVersion: v1\nkind: LimitRange\nmetadata:\n  name: abc-rnd-limits-memory\n  namespace: abc-rnd\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: custom\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\nspec:\n  limits:\n  - type: Container\n    defaultRequest:\n      memory: 128Mi\n    max:\n      memory: 4Gi\n",
    "clusters/CRC/namespaces/abc-rnd/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: abc-rnd\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: custom\n    company.net/provisioner: cluster-configs\n    cmapi.net/adopt: 'true'\n    company.net/app-environment: rnd\n    company.net/cl: '1'\n    company.net/lob: amgsst\n    company.net/mnemonic: abc\n    company.net/mnemonic-confluence: ''\n    company.net/mnemonic-group-contact: ''\n    name: aao-rnd\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    company.net/app-environment: rnd\n",
    "clusters/CRC/namespaces/abc-rnd/resourcequota-abc-rnd-quota.yaml": "apiVersion: v1\nkind: ResourceQuota\nmetadata:\n  name: abc-rnd-quota\n  namespace: abc-rnd\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: custom\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\nspec:\n  hard:\n    requests.cpu: '40'\n    requests.memory: 64Gi\n    pods: '100'\n  scopes:\n  - NotTerminating\n"
  },
  "findings": [
    {
      "kyvernoRule": null,
      "message": "label company.net/app-environment: no rule of this instance admits the label company.net/app-environment: kept; a request may remove it, never set it",
      "path": "clusters/CRC/namespaces/abc-rnd/namespace.yaml",
      "rule": "unknown-key",
      "severity": "warning",
      "source": "cmapi"
    }
  ],
  "metadata": null,
  "metadataDiff": null,
  "planHash": "f0e04fd12b310dc184cec1612861bc4fbf0a48c0f5e4f54f80e6cb144a954a2c",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "usage": null
}
```

`body.adoption.keys` has 2 items in the run. The first is shown.
`body.adoption.missingKeys` has 5 items in the run. The first is shown.
`body.adoption.objects` has 4 items in the run. The first is shown.
`body.approval.reasons` has 4 items in the run. The first is shown.
`body.findings` has 16 items in the run. The first is shown.

The managed namespaces by expiry: a paged list of each namespace that can expire, with its date, the days left and its state. A date is changed with :extend, :set or :makePermanent of the namespaces plugin.

### List namespaces by expiry

`GET /api/v1/expirations`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/expirations -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/expirations?limit=25`.

The answer was 200 (`application/json`):

```json
{
  "facets": {
    "active": 2,
    "attention": 0,
    "expiring": 0,
    "grace": 0,
    "pending_delete": 0,
    "permanent": 1
  },
  "items": [
    {
      "actions": [
        "extend"
      ],
      "app": null,
      "clusterId": "CRC",
      "created": "2026-12-03",
      "daysLeft": 21,
      "env": "dev",
      "expiresAt": "2026-12-24",
      "graceEnds": "2026-12-31",
      "lifetimeDays": 21,
      "name": "notes-dev",
      "noticesSent": 0,
      "openRequest": null,
      "state": "active",
      "team": "payments"
    }
  ],
  "letters": {
    "N": 1,
    "P": 1,
    "S": 1
  },
  "page": {
    "from": 1,
    "limit": 25,
    "nextCursor": null,
    "prevCursor": null,
    "to": 3,
    "total": 3
  },
  "rules": {
    "dev": {
      "graceDays": 7,
      "maxExtensionDays": 30,
      "maxLifetimeDays": 180,
      "notifyDaysBefore": [
        14
      ]
    }
  },
  "today": "2026-12-03"
}
```

`body.items` has 3 items in the run. The first is shown.
`body.items[0].actions` has 2 items in the run. The first is shown.
`body.rules.dev.notifyDaysBefore` has 3 items in the run. The first is shown.

The managed namespaces of a cluster: read them, and create, change, delete or extend one. Each write returns a change request and becomes a pull request after approval.

### List managed namespaces on a cluster

`GET /api/v1/clusters/{cluster_id}/namespaces`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces?q=pay&limit=10`.

The answer was 200 (`application/json`):

```json
{
  "facets": {
    "mnemonics": {}
  },
  "items": [
    {
      "annotations": {
        "argocd.argoproj.io/sync-options": "Prune=confirm,ServerSideApply=true",
        "cmapi.net/instance": "nonprod",
        "cmapi.net/request-id": "req-20261203-0001",
        "cmapi.net/requested-by": "ola@ephico2real.com",
        "cmapi.net/team-dl": "payments-team@ephico2real.com",
        "cmapi.net/token-serviceaccounts": ""
      },
      "clusterId": "CRC",
      "env": "dev",
      "etag": null,
      "expiresAt": null,
      "git": null,
      "labels": {
        "cmapi.net/cluster-id": "CRC",
        "cmapi.net/cost-center": "cc-4410",
        "cmapi.net/env": "dev",
        "cmapi.net/managed": "true",
        "cmapi.net/requested-by-user": "ola",
        "cmapi.net/team": "payments",
        "cmapi.net/tier": "small"
      },
      "managed": true,
      "mnemonic": null,
      "name": "payments-dev",
      "openRequest": null,
      "protected": null,
      "protectedBy": null,
      "sync": {
        "driftedKeys": [],
        "openRequest": null,
        "state": "unknown"
      },
      "team": "payments",
      "tier": "small"
    }
  ],
  "total": 1
}
```

### Create a namespace

`POST /api/v1/clusters/{cluster_id}/namespaces`

Permission: `namespaces:create`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'Content-Type: application/json' -d '{"annotations": {"cmapi.net/team-dl": "payments-team@ephico2real.com"}, "justification": "Payments service dev namespace", "labels": {"cmapi.net/team": "payments", "cmapi.net/cost-center": "cc-4410"}, "namespace": "payments-dev", "tier": "small"}'
```

With expiration (choose a future date when sending)

```json
{
  "annotations": {
    "cmapi.net/team-dl": "payments-team@ephico2real.com"
  },
  "expiresAt": "2026-12-15",
  "justification": "Payments service dev namespace",
  "labels": {
    "cmapi.net/cost-center": "cc-4410",
    "cmapi.net/team": "payments"
  },
  "namespace": "payments-dev",
  "tier": "small"
}
```

The run sent `POST /api/v1/clusters/CRC/namespaces` with this body:

```json
{
  "annotations": {
    "cmapi.net/team-dl": "payments-team@ephico2real.com"
  },
  "justification": "Payments service dev namespace",
  "labels": {
    "cmapi.net/cost-center": "cc-4410",
    "cmapi.net/team": "payments"
  },
  "namespace": "payments-dev",
  "tier": "small"
}
```

The answer was 202 (`application/json`):

```json
{
  "action": "create",
  "approval": {
    "approvals": [],
    "auto": "auto:baseline-rnd-namespace",
    "autoFallback": null,
    "reasons": [
      "dev create: 1 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-create",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "baseSha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:31.754441Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:31.807636Z",
      "by": "ola",
      "event": "plan_auto_approved",
      "note": "auto:baseline-rnd-namespace",
      "status": "approved"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "added",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "added",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "added",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "added",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "added"
  },
  "instance": "nonprod",
  "justification": "Payments service dev namespace",
  "links": {
    "events": "/api/v1/requests/req-20261203-0001/events",
    "self": "/api/v1/requests/req-20261203-0001"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "f49ca71385b1c2dc2d5727f9783949755e4efa5787ea5a7a37759bb10ad3e169",
  "plugin": "namespaces",
  "pr": null,
  "reason": null,
  "requestId": "req-20261203-0001",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "approved",
  "updatedAt": "2026-12-03T02:52:31.647666Z"
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.

The run sent `POST /api/v1/clusters/CRC/namespaces?dryRun=true` with this body:

```json
{
  "annotations": {
    "cmapi.net/team-dl": "payments-team@ephico2real.com"
  },
  "justification": "Payments service dev namespace",
  "labels": {
    "cmapi.net/cost-center": "cc-4410",
    "cmapi.net/team": "payments"
  },
  "limitRange": {
    "container": {
      "default": {
        "cpu": "1",
        "memory": "1Gi"
      },
      "max": {
        "cpu": "4",
        "memory": "8Gi"
      }
    }
  },
  "namespace": "payments-dev",
  "quota": {
    "pods": "20",
    "requests.cpu": "4",
    "requests.memory": "8Gi",
    "requests.storage": "500Gi"
  },
  "tier": "custom"
}
```

The answer was 200 (`application/json`):

```json
{
  "adoption": null,
  "approval": {
    "approvals": [],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev create: 1 from approver-platform"
    ],
    "remaining": [
      {
        "group": "approver-platform",
        "needed": 2
      }
    ],
    "rule": "dev-create",
    "selfApproval": true,
    "slots": [
      {
        "count": 2,
        "group": "approver-platform",
        "reason": "dev create: 1 from approver-platform; Value beyond the tier"
      }
    ],
    "timeoutHours": 8
  },
  "beyondTier": {
    "approvals": [
      {
        "count": 1,
        "group": "approver-platform",
        "reason": "Value beyond the tier"
      }
    ],
    "keys": [
      {
        "key": "limitRange.container.default.cpu",
        "requested": "1",
        "tier": "500m"
      }
    ]
  },
  "capacity": {
    "bindingResource": "cpu",
    "clusterId": "CRC",
    "cpu": 0.031,
    "fresh": true,
    "memory": 0.025,
    "reserved": {
      "cpu": 0.0,
      "memory": 0
    },
    "source": "simulated",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "added",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "added",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "added",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "added",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "added"
  },
  "etag": "0",
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "apiVersion: v1\nkind: LimitRange\nmetadata:\n  name: payments-dev-limits-cpu\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: custom\n  annotations:\n    cmapi.net/beyond-tier: limitRange.container.default.cpu,limitRange.container.max.cpu\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 77ae5f8f5ddd\nspec:\n  limits:\n  - type: Container\n    defaultRequest:\n      cpu: 100m\n    default:\n      cpu: '1'\n    max:\n      cpu: '4'\n",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "apiVersion: v1\nkind: LimitRange\nmetadata:\n  name: payments-dev-limits-memory\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: custom\n  annotations:\n    cmapi.net/beyond-tier: limitRange.container.default.memory,limitRange.container.max.memory\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 77ae5f8f5ddd\nspec:\n  limits:\n  - type: Container\n    defaultRequest:\n      memory: 256Mi\n    default:\n      memory: 1Gi\n    max:\n      memory: 8Gi\n",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: custom\n    cmapi.net/cost-center: cc-4410\n    cmapi.net/team: payments\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: ''\n    cmapi.net/team-dl: payments-team@ephico2real.com\n",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "apiVersion: v1\nkind: ResourceQuota\nmetadata:\n  name: payments-dev-quota\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: custom\n  annotations:\n    cmapi.net/beyond-tier: requests.storage\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 77ae5f8f5ddd\nspec:\n  hard:\n    requests.cpu: '4'\n    requests.memory: 8Gi\n    pods: '20'\n    persistentvolumeclaims: '20'\n    requests.storage: 500Gi\n    services.loadbalancers: '0'\n    services.nodeports: '0'\n",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "apiVersion: rbac.authorization.k8s.io/v1\nkind: RoleBinding\nmetadata:\n  name: cmapi-issuer\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\nroleRef:\n  apiGroup: rbac.authorization.k8s.io\n  kind: ClusterRole\n  name: cmapi-issuer\nsubjects:\n- kind: ServiceAccount\n  name: cmapi-issuer\n  namespace: cmapi-system\n"
  },
  "findings": [],
  "metadata": {
    "annotations": {
      "cmapi.net/team-dl": {
        "source": "request",
        "value": "payments-team@ephico2real.com"
      }
    },
    "labels": {
      "cmapi.net/cost-center": {
        "source": "request",
        "value": "cc-4410"
      },
      "cmapi.net/team": {
        "source": "request",
        "value": "payments"
      }
    },
    "namespace": "payments-dev"
  },
  "metadataDiff": null,
  "planHash": "eaed5837f63e4c89eded1ef59ed85f2eef3416cb2a40cf1f62499a376209765d",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "usage": null
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.
`body.beyondTier.keys` has 5 items in the run. The first is shown.

### Delete a namespace

`DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}`

Permission: `namespaces:write`.

```bash
curl -X DELETE https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"'
```

The run sent `DELETE /api/v1/clusters/CRC/namespaces/search-dev`.

The answer was 202 (`application/json`):

```json
{
  "action": "delete",
  "approval": {
    "approvals": [],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev delete: 1 from approver-platform"
    ],
    "remaining": [
      {
        "group": "approver-platform",
        "needed": 1
      }
    ],
    "rule": "dev-delete",
    "selfApproval": true,
    "slots": [
      {
        "count": 1,
        "group": "approver-platform",
        "reason": "dev delete: 1 from approver-platform"
      }
    ],
    "timeoutHours": 8
  },
  "baseSha": "5b2e75c6b39a8a0d3ce8fb28ca3c2819b5e4a16e",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:37.720393Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:37.739885Z",
      "by": "ola",
      "event": "plan_needs_approval",
      "note": "waiting for [('approver-platform', 1)]",
      "status": "pending_approval"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/search-dev/limitrange-search-dev-limits-cpu.yaml": "removed",
    "clusters/CRC/namespaces/search-dev/limitrange-search-dev-limits-memory.yaml": "removed",
    "clusters/CRC/namespaces/search-dev/namespace.yaml": "removed",
    "clusters/CRC/namespaces/search-dev/resourcequota-search-dev-quota.yaml": "removed",
    "clusters/CRC/namespaces/search-dev/token-issuer-rolebinding.yaml": "removed"
  },
  "instance": "nonprod",
  "justification": null,
  "links": {
    "events": "/api/v1/requests/req-20261203-0008/events",
    "self": "/api/v1/requests/req-20261203-0008"
  },
  "mergeSha": null,
  "namespace": "search-dev",
  "planHash": "c490196334dad591c3196aa59224d119861392145360aee1d428c93109235dbe",
  "plugin": "namespaces",
  "pr": null,
  "reason": null,
  "requestId": "req-20261203-0008",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "pending_approval",
  "updatedAt": "2026-12-03T02:52:37.583443Z"
}
```

The run sent `DELETE /api/v1/clusters/CRC/namespaces/search-dev?dryRun=true`.

The answer was 200 (`application/json`):

```json
{
  "adoption": null,
  "approval": {
    "approvals": [],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev delete: 1 from approver-platform"
    ],
    "remaining": [
      {
        "group": "approver-platform",
        "needed": 1
      }
    ],
    "rule": "dev-delete",
    "selfApproval": true,
    "slots": [
      {
        "count": 1,
        "group": "approver-platform",
        "reason": "dev delete: 1 from approver-platform"
      }
    ],
    "timeoutHours": 8
  },
  "beyondTier": null,
  "capacity": {
    "bindingResource": null,
    "fresh": true,
    "source": "delete",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/search-dev/limitrange-search-dev-limits-cpu.yaml": "removed",
    "clusters/CRC/namespaces/search-dev/limitrange-search-dev-limits-memory.yaml": "removed",
    "clusters/CRC/namespaces/search-dev/namespace.yaml": "removed",
    "clusters/CRC/namespaces/search-dev/resourcequota-search-dev-quota.yaml": "removed",
    "clusters/CRC/namespaces/search-dev/token-issuer-rolebinding.yaml": "removed"
  },
  "etag": "7b53f2904c60b0c0",
  "files": {},
  "findings": [],
  "metadata": null,
  "metadataDiff": null,
  "planHash": "c490196334dad591c3196aa59224d119861392145360aee1d428c93109235dbe",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "usage": null
}
```

### Get a namespace and its ETag

`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces/payments-dev`.

The answer was 200 (`application/json`, `etag: "57bb3204bdcc59da"`):

```json
{
  "annotations": {
    "argocd.argoproj.io/sync-options": "Prune=confirm,ServerSideApply=true",
    "cmapi.net/instance": "nonprod",
    "cmapi.net/request-id": "req-20261203-0001",
    "cmapi.net/requested-by": "ola@ephico2real.com",
    "cmapi.net/team-dl": "payments-team@ephico2real.com",
    "cmapi.net/token-serviceaccounts": ""
  },
  "clusterId": "CRC",
  "env": "dev",
  "etag": "57bb3204bdcc59da",
  "expiresAt": null,
  "git": {
    "annotations": {
      "argocd.argoproj.io/sync-options": "Prune=confirm,ServerSideApply=true",
      "cmapi.net/instance": "nonprod",
      "cmapi.net/request-id": "req-20261203-0001",
      "cmapi.net/requested-by": "ola@ephico2real.com",
      "cmapi.net/team-dl": "payments-team@ephico2real.com",
      "cmapi.net/token-serviceaccounts": ""
    },
    "edits": {
      "annotations": {
        "argocd.argoproj.io/sync-options": {
          "mode": "fixed",
          "reason": "Reserved for the platform.",
          "removable": false,
          "sensitive": false
        },
        "cmapi.net/instance": {
          "mode": "fixed",
          "reason": "Managed by cmapi.",
          "removable": false,
          "sensitive": false
        },
        "cmapi.net/request-id": {
          "mode": "fixed",
          "reason": "Managed by cmapi.",
          "removable": false,
          "sensitive": false
        },
        "cmapi.net/requested-by": {
          "mode": "fixed",
          "reason": "Managed by cmapi.",
          "removable": false,
          "sensitive": false
        },
        "cmapi.net/token-serviceaccounts": {
          "mode": "fixed",
          "reason": "Managed by cmapi.",
          "removable": false,
          "sensitive": false
        }
      },
      "labels": {
        "cmapi.net/cluster-id": {
          "mode": "fixed",
          "reason": "Managed by cmapi.",
          "removable": false,
          "sensitive": false
        },
        "cmapi.net/env": {
          "mode": "fixed",
          "reason": "Managed by cmapi.",
          "removable": false,
          "sensitive": false
        },
        "cmapi.net/managed": {
          "mode": "fixed",
          "reason": "Managed by cmapi.",
          "removable": false,
          "sensitive": false
        },
        "cmapi.net/requested-by-user": {
          "mode": "fixed",
          "reason": "Managed by cmapi.",
          "removable": false,
          "sensitive": false
        },
        "cmapi.net/tier": {
          "mode": "fixed",
          "reason": "Managed by cmapi.",
          "removable": false,
          "sensitive": false
        }
      }
    },
    "labels": {
      "cmapi.net/cluster-id": "CRC",
      "cmapi.net/cost-center": "cc-4410",
      "cmapi.net/env": "dev",
      "cmapi.net/managed": "true",
      "cmapi.net/requested-by-user": "ola",
      "cmapi.net/team": "payments",
      "cmapi.net/tier": "small"
    },
    "missingKeys": [
      {
        "key": "cmapi.net/app",
        "kind": "label",
        "required": false,
        "value": null
      }
    ]
  },
  "labels": {
    "cmapi.net/cluster-id": "CRC",
    "cmapi.net/cost-center": "cc-4410",
    "cmapi.net/env": "dev",
    "cmapi.net/managed": "true",
    "cmapi.net/requested-by-user": "ola",
    "cmapi.net/team": "payments",
    "cmapi.net/tier": "small"
  },
  "managed": true,
  "mnemonic": null,
  "name": "payments-dev",
  "openRequest": null,
  "protected": false,
  "protectedBy": [],
  "sync": {
    "driftedKeys": [],
    "openRequest": null,
    "state": "in-sync"
  },
  "team": "payments",
  "tier": "small"
}
```

`body.git.missingKeys` has 2 items in the run. The first is shown.

### Change a namespace

`PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}`

Permission: `namespaces:write`.

```bash
curl -X PATCH https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"' -H 'Content-Type: application/json' -d '{"annotations": {"runbook.ephico2real.com/url": "https://wiki.ephico2real.com/payments/runbook"}, "justification": "A smaller size after the load test, with the metadata tidied", "labels": {"cmapi.net/cost-center": null}, "tier": "medium"}'
```

Change labels and annotations: a value sets a key, null removes it (add dryRun=true to check)

```json
{
  "annotations": {
    "runbook.ephico2real.com/url": "https://wiki.ephico2real.com/payments/runbook"
  },
  "justification": "A smaller size after the load test, with the metadata tidied",
  "labels": {
    "cmapi.net/cost-center": null
  },
  "tier": "medium"
}
```

The run sent `PATCH /api/v1/clusters/CRC/namespaces/payments-dev` with this body:

```json
{
  "justification": "Load test next sprint",
  "tier": "large"
}
```

The answer was 202 (`application/json`):

```json
{
  "action": "update",
  "approval": {
    "approvals": [],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [
      {
        "group": "approver-platform",
        "needed": 1
      }
    ],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [
      {
        "count": 1,
        "group": "approver-platform",
        "reason": "quotaIncreasePct > 100"
      }
    ],
    "timeoutHours": 8
  },
  "baseSha": "019b0008ea7539a675e1e7704a387f4caafa049a",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:33.342108Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:33.457098Z",
      "by": "ola",
      "event": "plan_needs_approval",
      "note": "waiting for [('approver-platform', 1)]",
      "status": "pending_approval"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": "Load test next sprint",
  "links": {
    "events": "/api/v1/requests/req-20261203-0002/events",
    "self": "/api/v1/requests/req-20261203-0002"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "053b3a31c13a7f5adcf814f402757c03f19b3fd89454df9a882e295ca91f4a3c",
  "plugin": "namespaces",
  "pr": null,
  "reason": null,
  "requestId": "req-20261203-0002",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "pending_approval",
  "updatedAt": "2026-12-03T02:52:33.296304Z"
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.

The run sent `PATCH /api/v1/clusters/CRC/namespaces/payments-dev?dryRun=true` with this body:

```json
{
  "annotations": {
    "runbook.ephico2real.com/url": "https://wiki.ephico2real.com/payments/runbook"
  },
  "justification": "A smaller size after the load test, with the metadata tidied",
  "labels": {
    "cmapi.net/cost-center": null
  },
  "tier": "medium"
}
```

The answer was 200 (`application/json`):

```json
{
  "adoption": null,
  "approval": {
    "approvals": [],
    "auto": "none-required",
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "beyondTier": null,
  "capacity": {
    "bindingResource": "cpu",
    "clusterId": "CRC",
    "cpu": 0.062,
    "fresh": true,
    "memory": 0.05,
    "reserved": {
      "cpu": 0.0,
      "memory": 0
    },
    "source": "simulated",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "changed"
  },
  "etag": "5a2e1a93d5f77525",
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "apiVersion: v1\nkind: LimitRange\nmetadata:\n  name: payments-dev-limits-cpu\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: medium\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 44fd85f2d7cb\nspec:\n  limits:\n  - type: Container\n    defaultRequest:\n      cpu: 100m\n    default:\n      cpu: 500m\n    max:\n      cpu: '4'\n",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "apiVersion: v1\nkind: LimitRange\nmetadata:\n  name: payments-dev-limits-memory\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: medium\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 44fd85f2d7cb\nspec:\n  limits:\n  - type: Container\n    defaultRequest:\n      memory: 256Mi\n    default:\n      memory: 512Mi\n    max:\n      memory: 8Gi\n",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: medium\n    cmapi.net/team: payments\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: ''\n    cmapi.net/team-dl: payments-team@ephico2real.com\n    runbook.ephico2real.com/url: https://wiki.ephico2real.com/payments/runbook\n",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "apiVersion: v1\nkind: ResourceQuota\nmetadata:\n  name: payments-dev-quota\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: medium\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 44fd85f2d7cb\nspec:\n  hard:\n    requests.cpu: '16'\n    requests.memory: 32Gi\n    pods: '100'\n    persistentvolumeclaims: '30'\n    requests.storage: 500Gi\n    services.loadbalancers: '0'\n    services.nodeports: '0'\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": {
    "annotations": {
      "runbook.ephico2real.com/url": {
        "after": "https://wiki.ephico2real.com/payments/runbook",
        "before": null,
        "source": "request"
      }
    },
    "labels": {
      "cmapi.net/cost-center": {
        "after": null,
        "before": "cc-4410",
        "source": "request"
      }
    }
  },
  "planHash": "8ba815e79d475f6a262b9114ec4a96c72c5e7c25d5c109658547a8a18c8d531e",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "usage": {
    "coverage": null,
    "cpu": {
      "avg7d": null,
      "newOverPeak": null,
      "newQuota": 16000,
      "now": null,
      "p95": null,
      "peak": null,
      "quota": 32000
    },
    "evaluatedAt": null,
    "memory": {
      "avg7d": null,
      "newOverPeak": null,
      "newQuota": 34359738368,
      "now": null,
      "p95": null,
      "peak": null,
      "quota": 68719476736
    },
    "reason": "No usage source is configured on this instance (capacity.yaml usage.source is none), so there is no 14-day usage.",
    "state": "insufficient-data",
    "units": {
      "cpu": "millicores",
      "memory": "bytes"
    },
    "window": "14d"
  }
}
```

### Extend a namespace's expiry

`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration:extend`

Permission: `namespaces:write`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/expiration:extend -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"' -H 'Content-Type: application/json' -d '{"days": 7, "justification": "Another sprint"}'
```

The run sent `POST /api/v1/clusters/CRC/namespaces/sprint-dev/expiration:extend` with this body:

```json
{
  "days": 7,
  "justification": "Another sprint"
}
```

The answer was 202 (`application/json`):

```json
{
  "action": "update",
  "approval": {
    "approvals": [],
    "auto": "none-required",
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "baseSha": "c6fcb9d9a0be85901a459d8d3ddfaa1f56752b26",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:35.107422Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:35.181997Z",
      "by": "ola",
      "event": "plan_auto_approved",
      "note": "none-required",
      "status": "approved"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/sprint-dev/limitrange-sprint-dev-limits-cpu.yaml": "unchanged",
    "clusters/CRC/namespaces/sprint-dev/limitrange-sprint-dev-limits-memory.yaml": "unchanged",
    "clusters/CRC/namespaces/sprint-dev/namespace.yaml": "changed",
    "clusters/CRC/namespaces/sprint-dev/resourcequota-sprint-dev-quota.yaml": "unchanged",
    "clusters/CRC/namespaces/sprint-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": "Another sprint",
  "links": {
    "events": "/api/v1/requests/req-20261203-0004/events",
    "self": "/api/v1/requests/req-20261203-0004"
  },
  "mergeSha": null,
  "namespace": "sprint-dev",
  "planHash": "d7e043cee15d5bf4a2af04f20e930ae6f40321f1664c1353b84c22a3388ef19d",
  "plugin": "namespaces",
  "pr": null,
  "reason": "expiration:extend",
  "requestId": "req-20261203-0004",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "approved",
  "updatedAt": "2026-12-03T02:52:35.025260Z"
}
```

The run sent `POST /api/v1/clusters/CRC/namespaces/sprint-dev/expiration:extend?dryRun=true` with this body:

```json
{
  "days": 7
}
```

The answer was 200 (`application/json`):

```json
{
  "adoption": null,
  "approval": {
    "approvals": [],
    "auto": "none-required",
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "beyondTier": null,
  "capacity": {
    "bindingResource": "cpu",
    "clusterId": "CRC",
    "cpu": 0.062,
    "fresh": true,
    "memory": 0.05,
    "reserved": {
      "cpu": 0.0,
      "memory": 0
    },
    "source": "simulated",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/sprint-dev/namespace.yaml": "changed"
  },
  "etag": "a8fe864fd327ef00",
  "files": {
    "clusters/CRC/namespaces/sprint-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: sprint-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/expiry: managed\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: small\n    cmapi.net/cost-center: cc-4410\n    cmapi.net/team: payments\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/expires-at: '2027-01-06'\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: ''\n    cmapi.net/team-dl: payments-team@ephico2real.com\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": {
    "annotations": {},
    "labels": {}
  },
  "planHash": "7c3a2a8f4a317dd75cad3e0fa162ea2e563cb4b2e4aab1f4c43a804b6e0f2ea1",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "usage": null
}
```

### Remove a namespace's expiry

`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration:makePermanent`

Permission: `namespaces:write`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/expiration:makePermanent -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"' -H 'Content-Type: application/json' -d '{"justification": "In production use"}'
```

The run sent `POST /api/v1/clusters/CRC/namespaces/sprint-dev/expiration:makePermanent` with this body:

```json
{
  "justification": "In production use"
}
```

The answer was 202 (`application/json`):

```json
{
  "action": "update",
  "approval": {
    "approvals": [],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [
      {
        "group": "approver-platform",
        "needed": 1
      }
    ],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [
      {
        "count": 1,
        "group": "approver-platform",
        "reason": "Expiry beyond limits"
      }
    ],
    "timeoutHours": 8
  },
  "baseSha": "2c4424b096dd2d813318e13dd60a1e4c7932b1c5",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:42.621591Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:42.691477Z",
      "by": "ola",
      "event": "plan_needs_approval",
      "note": "waiting for [('approver-platform', 1)]",
      "status": "pending_approval"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/sprint-dev/limitrange-sprint-dev-limits-cpu.yaml": "unchanged",
    "clusters/CRC/namespaces/sprint-dev/limitrange-sprint-dev-limits-memory.yaml": "unchanged",
    "clusters/CRC/namespaces/sprint-dev/namespace.yaml": "changed",
    "clusters/CRC/namespaces/sprint-dev/resourcequota-sprint-dev-quota.yaml": "unchanged",
    "clusters/CRC/namespaces/sprint-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": "In production use",
  "links": {
    "events": "/api/v1/requests/req-20261203-0013/events",
    "self": "/api/v1/requests/req-20261203-0013"
  },
  "mergeSha": null,
  "namespace": "sprint-dev",
  "planHash": "dee7c0577d5bf521caae317cdce2d50de71472af2a2e15c0de5570fadd3882a8",
  "plugin": "namespaces",
  "pr": null,
  "reason": "expiration:makePermanent",
  "requestId": "req-20261203-0013",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "pending_approval",
  "updatedAt": "2026-12-03T02:52:42.534810Z"
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.

The run sent `POST /api/v1/clusters/CRC/namespaces/sprint-dev/expiration:makePermanent?dryRun=true` with this body:

```json
{
  "justification": "In production use"
}
```

The answer was 200 (`application/json`):

```json
{
  "adoption": null,
  "approval": {
    "approvals": [],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [
      {
        "group": "approver-platform",
        "needed": 1
      }
    ],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [
      {
        "count": 1,
        "group": "approver-platform",
        "reason": "Expiry beyond limits"
      }
    ],
    "timeoutHours": 8
  },
  "beyondTier": null,
  "capacity": {
    "bindingResource": "cpu",
    "clusterId": "CRC",
    "cpu": 0.062,
    "fresh": true,
    "memory": 0.05,
    "reserved": {
      "cpu": 0.0,
      "memory": 0
    },
    "source": "simulated",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/sprint-dev/namespace.yaml": "changed"
  },
  "etag": "a8fe864fd327ef00",
  "files": {
    "clusters/CRC/namespaces/sprint-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: sprint-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: small\n    cmapi.net/cost-center: cc-4410\n    cmapi.net/team: payments\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: ''\n    cmapi.net/team-dl: payments-team@ephico2real.com\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": {
    "annotations": {},
    "labels": {}
  },
  "planHash": "ded765922ee2aed1a27782496c89f5e3086e18e43722dc138a3957aec6429ad2",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "usage": null
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.

### Give a permanent namespace an expiry date

`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration:set`

Permission: `namespaces:write`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/expiration:set -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"' -H 'Content-Type: application/json' -d '{"justification": "A load test this sprint", "until": "2026-12-24"}'
```

The run sent `POST /api/v1/clusters/CRC/namespaces/notes-dev/expiration:set` with this body:

```json
{
  "justification": "A load test this sprint",
  "until": "2026-12-24"
}
```

The answer was 202 (`application/json`):

```json
{
  "action": "update",
  "approval": {
    "approvals": [],
    "auto": "none-required",
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "baseSha": "27bf70ee4308a6d5cf940906d3214ef31e495e0b",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:41.607926Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:41.679740Z",
      "by": "ola",
      "event": "plan_auto_approved",
      "note": "none-required",
      "status": "approved"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/notes-dev/limitrange-notes-dev-limits-cpu.yaml": "unchanged",
    "clusters/CRC/namespaces/notes-dev/limitrange-notes-dev-limits-memory.yaml": "unchanged",
    "clusters/CRC/namespaces/notes-dev/namespace.yaml": "changed",
    "clusters/CRC/namespaces/notes-dev/resourcequota-notes-dev-quota.yaml": "unchanged",
    "clusters/CRC/namespaces/notes-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": "A load test this sprint",
  "links": {
    "events": "/api/v1/requests/req-20261203-0012/events",
    "self": "/api/v1/requests/req-20261203-0012"
  },
  "mergeSha": null,
  "namespace": "notes-dev",
  "planHash": "e8430a236d00e7a700b0335d8a584df4326b219487cd50a36036ee0bd25dc453",
  "plugin": "namespaces",
  "pr": null,
  "reason": "expiration:set",
  "requestId": "req-20261203-0012",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "approved",
  "updatedAt": "2026-12-03T02:52:41.523625Z"
}
```

The run sent `POST /api/v1/clusters/CRC/namespaces/notes-dev/expiration:set?dryRun=true` with this body:

```json
{
  "justification": "A load test this sprint",
  "until": "2026-12-24"
}
```

The answer was 200 (`application/json`):

```json
{
  "adoption": null,
  "approval": {
    "approvals": [],
    "auto": "none-required",
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "beyondTier": null,
  "capacity": {
    "bindingResource": "cpu",
    "clusterId": "CRC",
    "cpu": 0.062,
    "fresh": true,
    "memory": 0.05,
    "reserved": {
      "cpu": 0.0,
      "memory": 0
    },
    "source": "simulated",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/notes-dev/namespace.yaml": "changed"
  },
  "etag": "a99f4a5df66f5435",
  "files": {
    "clusters/CRC/namespaces/notes-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: notes-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/expiry: managed\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: small\n    cmapi.net/cost-center: cc-4410\n    cmapi.net/team: payments\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/expires-at: '2026-12-24'\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: ''\n    cmapi.net/team-dl: payments-team@ephico2real.com\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": {
    "annotations": {},
    "labels": {}
  },
  "planHash": "50b73eaa6b86d479d04ea11c77d1b5a1c63d34174e94ba4eaa1324cb56a445f6",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "usage": null
}
```

What the Kyverno bundle decided on each cluster, read from its policy reports, and the requests that cmapi refused before Git, with Kyverno's warnings on plans that went on.

### List policy rejections before Git

`GET /api/v1/policies/rejections`

Permission: `requests:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/policies/rejections -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/policies/rejections?since=7d`.

The answer was 200 (`application/json`):

```json
{
  "from": "2026-11-26T02:52:42.983227Z",
  "items": [
    {
      "action": "create",
      "automated": false,
      "clusterId": "CRC",
      "count": 1,
      "env": "dev",
      "findings": [
        {
          "kyvernoRule": null,
          "message": "kube-tools is reserved (kube-*)",
          "path": null,
          "policy": "reserved-namespace",
          "rule": null,
          "severity": "error",
          "source": "cmapi"
        }
      ],
      "firstAt": "2026-12-03T02:52:40.042789Z",
      "id": "rej-2",
      "lastAt": "2026-12-03T02:52:40.042789Z",
      "namespace": "kube-tools",
      "outcome": "refused",
      "plugin": "namespaces",
      "problem": "reserved-namespace",
      "requestId": null,
      "stage": "plan",
      "username": "ola"
    }
  ],
  "letters": {
    "K": 1,
    "S": 1
  },
  "page": {
    "from": 1,
    "limit": 50,
    "nextCursor": null,
    "prevCursor": null,
    "to": 2,
    "total": 2
  },
  "since": "7d",
  "truncated": false
}
```

`body.items` has 2 items in the run. The first is shown.

### List Kyverno results by cluster

`GET /api/v1/policies/results`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/policies/results -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/policies/results?limit=25`.

The answer was 200 (`application/json`):

```json
{
  "clusters": [
    {
      "asOf": "2026-12-03T02:52:42.857573Z",
      "bundle": {
        "actionsDiffer": [],
        "actionsDifferTotal": 0,
        "current": 31,
        "differing": [],
        "expected": 31,
        "live": 31,
        "missing": [],
        "ready": 31
      },
      "clusterId": "CRC",
      "counts": {
        "error": 0,
        "fail": 1,
        "pass": 1,
        "skip": 0,
        "warn": 0
      },
      "dropped": 0,
      "env": "dev",
      "hashState": "current",
      "hashes": {
        "live": "abdfa970618114f446a34b682e668b8db5c443640956a87c68bc564b53cc66e1",
        "rendered": "abdfa970618114f446a34b682e668b8db5c443640956a87c68bc564b53cc66e1"
      },
      "hidden": {
        "otherPolicies": 0,
        "stale": 0,
        "unmanaged": 0
      },
      "liveActions": [
        "Audit"
      ],
      "mode": "audit",
      "state": "ok",
      "stateDetail": null
    }
  ],
  "items": [
    {
      "clusterId": "CRC",
      "env": "dev",
      "kyvernoRule": "validation",
      "message": "the label keys other.example/x are not declared in metadata-keys.yaml, and are outside extraLabels.allowOther.prefixes",
      "mode": "audit",
      "namespace": "payments-dev",
      "observedAt": "2026-11-17T13:41:10Z",
      "policy": "cmapi-metadata-dev-label-other-keys-prefix",
      "process": "background scan",
      "resource": {
        "apiVersion": "v1",
        "kind": "Namespace",
        "name": "payments-dev"
      },
      "result": "fail",
      "rule": "prefix",
      "source": "KyvernoValidatingPolicy"
    }
  ],
  "letters": {
    "P": 1
  },
  "page": {
    "from": 1,
    "limit": 25,
    "nextCursor": null,
    "prevCursor": null,
    "to": 1,
    "total": 1
  },
  "policies": [
    {
      "check": {
        "key": "limitRange.container.default.cpu",
        "kind": "limit",
        "rule": "max"
      },
      "counts": {
        "error": 0,
        "fail": 0,
        "pass": 0,
        "skip": 0,
        "warn": 0
      },
      "description": "Each LimitRange value of a managed namespace at or below the dev maximum; limits never below requests.",
      "environments": [
        "dev"
      ],
      "generated": true,
      "kind": "ValidatingPolicy",
      "name": "cmapi-limits-dev-limit-limitrange-container-default-cpu-max"
    }
  ],
  "policy": {
    "engine": "kyverno",
    "environments": {
      "dev": "audit",
      "rnd": "audit"
    },
    "kyvernoVersion": null
  }
}
```

`body.clusters[0].liveActions` has 2 items in the run. The first is shown.
`body.policies` has 31 items in the run. The first is shown.

## Access

The people that Keycloak knows: a search for the people picker, and one person by username.

### Search people

`GET /api/v1/directory/users`

Permission: `objects:read`.

```bash
curl -X GET 'https://cmapi-nonprod.ephico2real.com/api/v1/directory/users?q=ada' -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/directory/users?q=ola`.

The answer was 200 (`application/json`):

```json
{
  "items": [
    {
      "email": "ola@ephico2real.com",
      "employeeId": null,
      "name": "Ola Adeyemi",
      "username": "ola"
    }
  ]
}
```

### Get a directory user

`GET /api/v1/directory/users/{username}`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/directory/users/cmapi.requester -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/directory/users/ola`.

The answer was 200 (`application/json`):

```json
{
  "email": "ola@ephico2real.com",
  "employeeId": null,
  "name": "Ola Adeyemi",
  "username": "ola"
}
```

The labels and annotations of a ServiceAccount that cmapi manages, by the same key classes and rules as a namespace's.

### Get a ServiceAccount's labels and annotations

`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/metadata`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/metadata -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/metadata`.

The answer was 200 (`application/json`, `etag: "3cb30809d2d86d43"`):

```json
{
  "annotations": {
    "cmapi.net/instance": {
      "owner": "system",
      "value": "nonprod"
    },
    "cmapi.net/request-id": {
      "owner": "system",
      "value": "req-20261203-0017"
    },
    "cmapi.net/team-dl": {
      "owner": "governed",
      "value": "payments-team@ephico2real.com"
    }
  },
  "clusterId": "CRC",
  "etag": "3cb30809d2d86d43",
  "labels": {
    "cmapi.net/cluster-id": {
      "owner": "system",
      "value": "CRC"
    },
    "cmapi.net/managed": {
      "owner": "system",
      "value": "true"
    },
    "cmapi.net/team": {
      "owner": "governed",
      "value": "payments"
    }
  },
  "namespace": "payments-dev",
  "serviceAccount": "payments-deployer"
}
```

### Change a ServiceAccount's labels and annotations

`PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/metadata`

Permission: `serviceaccounts:write`.

```bash
curl -X PATCH https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/metadata -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"' -H 'Content-Type: application/json' -d '{"justification": "Name the component", "labels": {"app.ephico2real.com/component": "deployer"}}'
```

The run sent `PATCH /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/metadata` with this body:

```json
{
  "justification": "Name the component",
  "labels": {
    "app.ephico2real.com/component": "deployer"
  }
}
```

The answer was 202 (`application/json`):

```json
{
  "action": "patch",
  "approval": {
    "approvals": [],
    "auto": "auto:team-metadata",
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "baseSha": "2e9039933cef1fe501392f1469eaf7be556bc6f7",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:51.549819Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:51.587764Z",
      "by": "ola",
      "event": "plan_auto_approved",
      "note": "auto:team-metadata",
      "status": "approved"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/rolebindings.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/serviceaccounts.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": "Name the component",
  "links": {
    "events": "/api/v1/requests/req-20261203-0020/events",
    "self": "/api/v1/requests/req-20261203-0020"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "41fd77e43e865b4c37d7f354e991c0928073de29ffe903b01cefe55d59ddade5",
  "plugin": "metadata",
  "pr": null,
  "reason": null,
  "requestId": "req-20261203-0020",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "approved",
  "updatedAt": "2026-12-03T02:52:51.430628Z"
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.

The run sent `PATCH /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/metadata?dryRun=true` with this body:

```json
{
  "justification": "Name the component",
  "labels": {
    "app.ephico2real.com/component": "deployer"
  }
}
```

The answer was 200 (`application/json`):

```json
{
  "adoption": null,
  "approval": {
    "approvals": [],
    "auto": "auto:team-metadata",
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "beyondTier": null,
  "capacity": {
    "bindingResource": null,
    "fresh": true,
    "source": "metadata",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/payments-dev/serviceaccounts.yaml": "changed"
  },
  "etag": "3cb30809d2d86d43",
  "files": {
    "clusters/CRC/namespaces/payments-dev/serviceaccounts.yaml": "apiVersion: v1\nkind: ServiceAccount\nmetadata:\n  name: payments-deployer\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/team: payments\n    app.ephico2real.com/component: deployer\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/team-dl: payments-team@ephico2real.com\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": {
    "annotations": {},
    "labels": {
      "app.ephico2real.com/component": {
        "after": "deployer",
        "before": null,
        "source": "request"
      }
    }
  },
  "planHash": "bb9d88d7b2b79cbbe1c402304f79eb934ed44c46065719bc41d3ebe48082da69",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "usage": null
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.

### Replace a ServiceAccount's labels and annotations

`PUT /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/metadata`

Permission: `serviceaccounts:write`.

```bash
curl -X PUT https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/metadata -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"' -H 'Content-Type: application/json' -d '{"annotations": {"cmapi.net/team-dl": "payments-team@ephico2real.com"}, "justification": "Back to the required keys", "labels": {"cmapi.net/team": "payments"}}'
```

The run sent `PUT /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/metadata` with this body:

```json
{
  "annotations": {
    "cmapi.net/team-dl": "payments-team@ephico2real.com"
  },
  "justification": "Back to the required keys",
  "labels": {
    "cmapi.net/team": "payments"
  }
}
```

The answer was 202 (`application/json`):

```json
{
  "action": "update",
  "approval": {
    "approvals": [],
    "auto": "auto:team-metadata",
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "baseSha": "2bb413dedb10d6ce70cc6be6b864bf85c48e193a",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:52.369280Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:52.405902Z",
      "by": "ola",
      "event": "plan_auto_approved",
      "note": "auto:team-metadata",
      "status": "approved"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/rolebindings.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/serviceaccounts.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": "Back to the required keys",
  "links": {
    "events": "/api/v1/requests/req-20261203-0021/events",
    "self": "/api/v1/requests/req-20261203-0021"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "dd5680af0d398932dd69e4ae23f965fef46ce91058549d0f7ca4bab3ea45c0e9",
  "plugin": "metadata",
  "pr": null,
  "reason": null,
  "requestId": "req-20261203-0021",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "approved",
  "updatedAt": "2026-12-03T02:52:52.248797Z"
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.

The run sent `PUT /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/metadata?dryRun=true` with this body:

```json
{
  "annotations": {
    "cmapi.net/team-dl": "payments-team@ephico2real.com"
  },
  "justification": "Back to the required keys",
  "labels": {
    "cmapi.net/team": "payments"
  }
}
```

The answer was 200 (`application/json`):

```json
{
  "adoption": null,
  "approval": {
    "approvals": [],
    "auto": "auto:team-metadata",
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "beyondTier": null,
  "capacity": {
    "bindingResource": null,
    "fresh": true,
    "source": "metadata",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/payments-dev/serviceaccounts.yaml": "changed"
  },
  "etag": "fb0fa5566c4fd310",
  "files": {
    "clusters/CRC/namespaces/payments-dev/serviceaccounts.yaml": "apiVersion: v1\nkind: ServiceAccount\nmetadata:\n  name: payments-deployer\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/team: payments\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/team-dl: payments-team@ephico2real.com\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": {
    "annotations": {},
    "labels": {
      "app.ephico2real.com/component": {
        "after": null,
        "before": "deployer",
        "source": "request"
      }
    }
  },
  "planHash": "7296e8b052a1f281a8e93f8fc66485fc43106ed1da959fb8749846f5b2d87185",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "usage": null
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.

A ServiceAccount's roles in its namespace: a Role of the namespace or an allowlisted ClusterRole, granted by a RoleBinding whose one subject is the ServiceAccount.

### List a ServiceAccount's role grants

`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/grants`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/grants -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/grants`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "etag": "821e4245ce46e7d2",
  "items": [
    {
      "inGit": true,
      "kind": "ClusterRole",
      "managed": true,
      "name": "payments-deployer-edit",
      "onCluster": true,
      "role": "edit"
    }
  ],
  "namespace": "payments-dev",
  "serviceAccount": "payments-deployer"
}
```

### Grant a ServiceAccount a role

`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/grants`

Permission: `grants:write`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/grants -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'Content-Type: application/json' -d '{"justification": "The pipeline deploys the payments service", "kind": "ClusterRole", "name": "edit"}'
```

The run sent `POST /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/grants` with this body:

```json
{
  "justification": "The pipeline deploys the payments service",
  "kind": "ClusterRole",
  "name": "edit"
}
```

The answer was 202 (`application/json`):

```json
{
  "action": "create",
  "approval": {
    "approvals": [],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev create: 1 from approver-platform"
    ],
    "remaining": [
      {
        "group": "approver-platform",
        "needed": 1
      }
    ],
    "rule": "dev-create",
    "selfApproval": true,
    "slots": [
      {
        "count": 1,
        "group": "approver-platform",
        "reason": "dev create: 1 from approver-platform"
      }
    ],
    "timeoutHours": 8
  },
  "baseSha": "20dc180ffb2f096053d6807cee609a3839af9208",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:49.169358Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:49.201033Z",
      "by": "ola",
      "event": "plan_needs_approval",
      "note": "waiting for [('approver-platform', 1)]",
      "status": "pending_approval"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/rolebindings.yaml": "added",
    "clusters/CRC/namespaces/payments-dev/serviceaccounts.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": "The pipeline deploys the payments service",
  "links": {
    "events": "/api/v1/requests/req-20261203-0018/events",
    "self": "/api/v1/requests/req-20261203-0018"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "2eff154b61fe0ade4a5148cb44e5d65bbe1cfef1b6f6127931c25cf1be7bd7f4",
  "plugin": "sa-grants",
  "pr": null,
  "reason": null,
  "requestId": "req-20261203-0018",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "pending_approval",
  "updatedAt": "2026-12-03T02:52:49.043658Z"
}
```

The run sent `POST /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/grants?dryRun=true` with this body:

```json
{
  "justification": "The team's operator SA",
  "kind": "ClusterRole",
  "name": "admin"
}
```

The answer was 200 (`application/json`):

```json
{
  "adoption": null,
  "approval": {
    "approvals": [],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev create: 1 from approver-platform"
    ],
    "remaining": [
      {
        "group": "approver-platform",
        "needed": 2
      }
    ],
    "rule": "dev-create",
    "selfApproval": true,
    "slots": [
      {
        "count": 2,
        "group": "approver-platform",
        "reason": "dev create: 1 from approver-platform; ClusterRole admin"
      }
    ],
    "timeoutHours": 8
  },
  "beyondTier": null,
  "capacity": {
    "bindingResource": null,
    "fresh": true,
    "source": "sa-grants",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/payments-dev/rolebindings.yaml": "added"
  },
  "etag": "977f63ebffacf64b",
  "files": {
    "clusters/CRC/namespaces/payments-dev/rolebindings.yaml": "apiVersion: rbac.authorization.k8s.io/v1\nkind: RoleBinding\nmetadata:\n  name: payments-deployer-admin\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\nroleRef:\n  apiGroup: rbac.authorization.k8s.io\n  kind: ClusterRole\n  name: admin\nsubjects:\n- kind: ServiceAccount\n  name: payments-deployer\n  namespace: payments-dev\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": null,
  "planHash": "6ad81846adca7d1088aedf9c6cb191959faf6492c5a80f92927b8a745c487996",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "usage": null
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.

### Remove a ServiceAccount's role grant

`DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/grants/{grant}`

Permission: `grants:write`.

```bash
curl -X DELETE https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/grants/payments-deployer-edit -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"'
```

The run sent `DELETE /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/grants/payments-deployer-edit`.

The answer was 202 (`application/json`):

```json
{
  "action": "remove",
  "approval": {
    "approvals": [],
    "auto": "none-required",
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "baseSha": "e73719026be8fed85ee37e9ae39dc6746e93f4c7",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:54.014496Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:54.044710Z",
      "by": "ola",
      "event": "plan_auto_approved",
      "note": "none-required",
      "status": "approved"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/rolebindings.yaml": "removed",
    "clusters/CRC/namespaces/payments-dev/serviceaccounts.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": null,
  "links": {
    "events": "/api/v1/requests/req-20261203-0023/events",
    "self": "/api/v1/requests/req-20261203-0023"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "50b6ae9d34ca6ce0287a926e2f471f1cf6dc0685fc0fbd6b953703ed9f2ad3d6",
  "plugin": "sa-grants",
  "pr": null,
  "reason": null,
  "requestId": "req-20261203-0023",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "approved",
  "updatedAt": "2026-12-03T02:52:53.888058Z"
}
```

The run sent `DELETE /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/grants/payments-deployer-edit?dryRun=true`.

The answer was 200 (`application/json`):

```json
{
  "adoption": null,
  "approval": {
    "approvals": [],
    "auto": "none-required",
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "beyondTier": null,
  "capacity": {
    "bindingResource": null,
    "fresh": true,
    "source": "sa-grants",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/payments-dev/rolebindings.yaml": "removed"
  },
  "etag": "2ca1c23a12f37e71",
  "files": {},
  "findings": [],
  "metadata": null,
  "metadataDiff": null,
  "planHash": "50b6ae9d34ca6ce0287a926e2f471f1cf6dc0685fc0fbd6b953703ed9f2ad3d6",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "usage": null
}
```

ServiceAccount tokens: a short-lived TokenRequest token for a ServiceAccount that cmapi manages, issued directly on the cluster, audited without the token and never stored.

### Create a ServiceAccount token

`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/tokens`

Permission: `serviceaccounts:token`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/ci-deployer/tokens -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"audiences": ["https://vault.ephico2real.com"], "expirationSeconds": 3600}'
```

The run sent `POST /api/v1/clusters/CRC/namespaces/audit-dev/serviceaccounts/ci-deployer/tokens` with this body:

```json
{
  "audiences": [
    "https://vault.ephico2real.com"
  ],
  "expirationSeconds": 3600
}
```

The answer was 200 (`application/json`):

```json
{
  "audiences": [
    "https://vault.ephico2real.com"
  ],
  "clusterId": "CRC",
  "expiresAt": "2026-12-03T03:52:55Z",
  "namespace": "audit-dev",
  "serviceAccount": "ci-deployer",
  "token": "fake-sa-token-for-the-recorded-sample"
}
```

A ServiceAccount's SCCs: a RoleBinding to the cluster's system:openshift:scc:<name> ClusterRole for an allowlisted SCC. cmapi never creates or changes an SCC.

### List a ServiceAccount's SCC grants

`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/scc`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/scc -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/scc`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "etag": "3cb30809d2d86d43",
  "items": [
    {
      "inGit": true,
      "managed": true,
      "name": "payments-deployer-scc-anyuid",
      "onCluster": true,
      "scc": "anyuid"
    }
  ],
  "namespace": "payments-dev",
  "serviceAccount": "payments-deployer"
}
```

### Grant a ServiceAccount an SCC

`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/scc`

Permission: `grants:write`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/scc -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'Content-Type: application/json' -d '{"justification": "The vendor image runs as a fixed UID", "scc": "anyuid"}'
```

The run sent `POST /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/scc` with this body:

```json
{
  "justification": "The vendor image runs as a fixed UID",
  "scc": "anyuid"
}
```

The answer was 202 (`application/json`):

```json
{
  "action": "create",
  "approval": {
    "approvals": [],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev create: 1 from approver-platform"
    ],
    "remaining": [
      {
        "group": "approver-platform",
        "needed": 2
      }
    ],
    "rule": "dev-create",
    "selfApproval": true,
    "slots": [
      {
        "count": 2,
        "group": "approver-platform",
        "reason": "dev create: 1 from approver-platform; SCC anyuid"
      }
    ],
    "timeoutHours": 8
  },
  "baseSha": "450e17da1e93399540599b1c54b08ecaa8846e0a",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:50.312951Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:50.349768Z",
      "by": "ola",
      "event": "plan_needs_approval",
      "note": "waiting for [('approver-platform', 2)]",
      "status": "pending_approval"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/rolebindings.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/serviceaccounts.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": "The vendor image runs as a fixed UID",
  "links": {
    "events": "/api/v1/requests/req-20261203-0019/events",
    "self": "/api/v1/requests/req-20261203-0019"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "2132e9f196432a7d763494b531369907d2040e2a9175216f83a7019592c64426",
  "plugin": "scc-grants",
  "pr": null,
  "reason": null,
  "requestId": "req-20261203-0019",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "pending_approval",
  "updatedAt": "2026-12-03T02:52:50.193123Z"
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.

The run sent `POST /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/scc?dryRun=true` with this body:

```json
{
  "justification": "The vendor image runs as a fixed UID",
  "scc": "anyuid"
}
```

The answer was 200 (`application/json`):

```json
{
  "adoption": null,
  "approval": {
    "approvals": [],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev create: 1 from approver-platform"
    ],
    "remaining": [
      {
        "group": "approver-platform",
        "needed": 2
      }
    ],
    "rule": "dev-create",
    "selfApproval": true,
    "slots": [
      {
        "count": 2,
        "group": "approver-platform",
        "reason": "dev create: 1 from approver-platform; SCC anyuid"
      }
    ],
    "timeoutHours": 8
  },
  "beyondTier": null,
  "capacity": {
    "bindingResource": null,
    "fresh": true,
    "source": "scc-grants",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/payments-dev/rolebindings.yaml": "changed"
  },
  "etag": "821e4245ce46e7d2",
  "files": {
    "clusters/CRC/namespaces/payments-dev/rolebindings.yaml": "apiVersion: rbac.authorization.k8s.io/v1\nkind: RoleBinding\nmetadata:\n  name: payments-deployer-edit\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: req-20261203-0018\nroleRef:\n  apiGroup: rbac.authorization.k8s.io\n  kind: ClusterRole\n  name: edit\nsubjects:\n- kind: ServiceAccount\n  name: payments-deployer\n  namespace: payments-dev\n---\napiVersion: rbac.authorization.k8s.io/v1\nkind: RoleBinding\nmetadata:\n  name: payments-deployer-scc-anyuid\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\nroleRef:\n  apiGroup: rbac.authorization.k8s.io\n  kind: ClusterRole\n  name: system:openshift:scc:anyuid\nsubjects:\n- kind: ServiceAccount\n  name: payments-deployer\n  namespace: payments-dev\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": null,
  "planHash": "386588666fddf89075eee09d2ff94384ea2d33a0dcd6b91150966db58c7d0901",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "usage": null
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.

### Remove a ServiceAccount's SCC grant

`DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/scc/{scc}`

Permission: `grants:write`.

```bash
curl -X DELETE https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/scc/anyuid -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"'
```

The run sent `DELETE /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/scc/anyuid`.

The answer was 202 (`application/json`):

```json
{
  "action": "remove",
  "approval": {
    "approvals": [],
    "auto": "none-required",
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "baseSha": "7e9d06280d7983912a40f43800f24b63444883e9",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:53.217434Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:53.247728Z",
      "by": "ola",
      "event": "plan_auto_approved",
      "note": "none-required",
      "status": "approved"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/rolebindings.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/serviceaccounts.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": null,
  "links": {
    "events": "/api/v1/requests/req-20261203-0022/events",
    "self": "/api/v1/requests/req-20261203-0022"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "3b4e29b84867ba1533a294a1fb4cf26b8a5bd4103c7e4e1e7c94baf23175c77c",
  "plugin": "scc-grants",
  "pr": null,
  "reason": null,
  "requestId": "req-20261203-0022",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "approved",
  "updatedAt": "2026-12-03T02:52:53.090464Z"
}
```

The run sent `DELETE /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/scc/anyuid?dryRun=true`.

The answer was 200 (`application/json`):

```json
{
  "adoption": null,
  "approval": {
    "approvals": [],
    "auto": "none-required",
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "beyondTier": null,
  "capacity": {
    "bindingResource": null,
    "fresh": true,
    "source": "scc-grants",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/payments-dev/rolebindings.yaml": "changed"
  },
  "etag": "5777eeca945382af",
  "files": {
    "clusters/CRC/namespaces/payments-dev/rolebindings.yaml": "apiVersion: rbac.authorization.k8s.io/v1\nkind: RoleBinding\nmetadata:\n  name: payments-deployer-edit\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: req-20261203-0018\nroleRef:\n  apiGroup: rbac.authorization.k8s.io\n  kind: ClusterRole\n  name: edit\nsubjects:\n- kind: ServiceAccount\n  name: payments-deployer\n  namespace: payments-dev\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": null,
  "planHash": "3b4e29b84867ba1533a294a1fb4cf26b8a5bd4103c7e4e1e7c94baf23175c77c",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "usage": null
}
```

The ServiceAccounts of a namespace: read them live, and create or delete one. Each write returns a change request and becomes a pull request after approval.

### List a namespace's ServiceAccounts

`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts`.

The answer was 200 (`application/json`):

```json
{
  "items": [
    {
      "annotations": {},
      "clusterId": "CRC",
      "etag": "977f63ebffacf64b",
      "git": null,
      "grants": [],
      "labels": {},
      "managed": false,
      "managedBy": "other",
      "name": "legacy",
      "namespace": "payments-dev",
      "onCluster": true,
      "sccs": []
    }
  ]
}
```

`body.items` has 2 items in the run. The first is shown.

### Create a ServiceAccount

`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts`

Permission: `serviceaccounts:write`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'Content-Type: application/json' -d '{"annotations": {"cmapi.net/team-dl": "payments-team@ephico2real.com"}, "justification": "The pipeline deploys with it", "labels": {"cmapi.net/team": "payments"}, "name": "payments-deployer"}'
```

The run sent `POST /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts` with this body:

```json
{
  "annotations": {
    "cmapi.net/team-dl": "payments-team@ephico2real.com"
  },
  "justification": "The pipeline deploys with it",
  "labels": {
    "cmapi.net/team": "payments"
  },
  "name": "payments-deployer"
}
```

The answer was 202 (`application/json`):

```json
{
  "action": "create",
  "approval": {
    "approvals": [],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev create: 1 from approver-platform"
    ],
    "remaining": [
      {
        "group": "approver-platform",
        "needed": 1
      }
    ],
    "rule": "dev-create",
    "selfApproval": true,
    "slots": [
      {
        "count": 1,
        "group": "approver-platform",
        "reason": "dev create: 1 from approver-platform"
      }
    ],
    "timeoutHours": 8
  },
  "baseSha": "36b471a3fb9539a534e21e0c7ba20cfca575c6af",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:47.479057Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:47.506169Z",
      "by": "ola",
      "event": "plan_needs_approval",
      "note": "waiting for [('approver-platform', 1)]",
      "status": "pending_approval"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/serviceaccounts.yaml": "added",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": "The pipeline deploys with it",
  "links": {
    "events": "/api/v1/requests/req-20261203-0017/events",
    "self": "/api/v1/requests/req-20261203-0017"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "4fcd82a1a0b65e79c2bdf497339b3709dec37d623e18c18c5665437f67b48d4f",
  "plugin": "serviceaccounts",
  "pr": null,
  "reason": null,
  "requestId": "req-20261203-0017",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "pending_approval",
  "updatedAt": "2026-12-03T02:52:47.349177Z"
}
```

The run sent `POST /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts?dryRun=true` with this body:

```json
{
  "annotations": {
    "cmapi.net/team-dl": "payments-team@ephico2real.com"
  },
  "justification": "The pipeline deploys with it",
  "labels": {
    "cmapi.net/team": "payments"
  },
  "name": "payments-deployer"
}
```

The answer was 200 (`application/json`):

```json
{
  "adoption": null,
  "approval": {
    "approvals": [],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev create: 1 from approver-platform"
    ],
    "remaining": [
      {
        "group": "approver-platform",
        "needed": 1
      }
    ],
    "rule": "dev-create",
    "selfApproval": true,
    "slots": [
      {
        "count": 1,
        "group": "approver-platform",
        "reason": "dev create: 1 from approver-platform"
      }
    ],
    "timeoutHours": 8
  },
  "beyondTier": null,
  "capacity": {
    "bindingResource": null,
    "fresh": true,
    "source": "serviceaccounts",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/serviceaccounts.yaml": "added"
  },
  "etag": "5a2e1a93d5f77525",
  "files": {
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: large\n    cmapi.net/cost-center: cc-4410\n    cmapi.net/team: payments\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: payments-deployer\n    cmapi.net/team-dl: payments-team@ephico2real.com\n",
    "clusters/CRC/namespaces/payments-dev/serviceaccounts.yaml": "apiVersion: v1\nkind: ServiceAccount\nmetadata:\n  name: payments-deployer\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/team: payments\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/team-dl: payments-team@ephico2real.com\n"
  },
  "findings": [],
  "metadata": {
    "annotations": {
      "cmapi.net/team-dl": {
        "source": "request",
        "value": "payments-team@ephico2real.com"
      }
    },
    "labels": {
      "cmapi.net/team": {
        "source": "request",
        "value": "payments"
      }
    },
    "namespace": "payments-dev"
  },
  "metadataDiff": null,
  "planHash": "e75a5b8115458e0627f02cc50ee1271c59599de3d8dda4ace973d4ffca6ff8b0",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "usage": null
}
```

### Delete a ServiceAccount

`DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}`

Permission: `serviceaccounts:write`.

```bash
curl -X DELETE https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"'
```

The run sent `DELETE /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer`.

The answer was 202 (`application/json`):

```json
{
  "action": "remove",
  "approval": {
    "approvals": [],
    "auto": "none-required",
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "baseSha": "ee182b30a764fdad53f4aa1c698fc362034cfede",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:54.816869Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:54.839954Z",
      "by": "ola",
      "event": "plan_auto_approved",
      "note": "none-required",
      "status": "approved"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/serviceaccounts.yaml": "removed",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": null,
  "links": {
    "events": "/api/v1/requests/req-20261203-0024/events",
    "self": "/api/v1/requests/req-20261203-0024"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "40063a0df97f2e2b47daa1ccde382ba9b88f433717368c197b9f122a57f45152",
  "plugin": "serviceaccounts",
  "pr": null,
  "reason": null,
  "requestId": "req-20261203-0024",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "approved",
  "updatedAt": "2026-12-03T02:52:54.683711Z"
}
```

The run sent `DELETE /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer?dryRun=true`.

The answer was 200 (`application/json`):

```json
{
  "adoption": null,
  "approval": {
    "approvals": [],
    "auto": "none-required",
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "beyondTier": null,
  "capacity": {
    "bindingResource": null,
    "fresh": true,
    "source": "serviceaccounts",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/serviceaccounts.yaml": "removed"
  },
  "etag": "21d2295a39b6af34",
  "files": {
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: large\n    cmapi.net/cost-center: cc-4410\n    cmapi.net/team: payments\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: ''\n    cmapi.net/team-dl: payments-team@ephico2real.com\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": null,
  "planHash": "9b2109d43249300f1276d5c3509ac7efb3377b8b0d50fd7349b714ea1b57c744",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "usage": null
}
```

### Get a ServiceAccount and its namespace's ETag

`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer`.

The answer was 200 (`application/json`, `etag: "977f63ebffacf64b"`):

```json
{
  "annotations": {
    "cmapi.net/instance": "nonprod",
    "cmapi.net/request-id": "req-20261203-0017",
    "cmapi.net/team-dl": "payments-team@ephico2real.com"
  },
  "clusterId": "CRC",
  "etag": "977f63ebffacf64b",
  "git": {
    "annotations": {
      "cmapi.net/instance": "nonprod",
      "cmapi.net/request-id": "req-20261203-0017",
      "cmapi.net/team-dl": "payments-team@ephico2real.com"
    },
    "labels": {
      "cmapi.net/cluster-id": "CRC",
      "cmapi.net/managed": "true",
      "cmapi.net/team": "payments"
    }
  },
  "grants": [],
  "labels": {
    "cmapi.net/cluster-id": "CRC",
    "cmapi.net/managed": "true",
    "cmapi.net/team": "payments"
  },
  "managed": true,
  "managedBy": "cmapi",
  "name": "payments-deployer",
  "namespace": "payments-dev",
  "onCluster": true,
  "sccs": []
}
```

## Capacity and placement

Each cluster's quota commitment against its size, live from the watch of its quotas and nodes, and the groups of clusters by clusters.yaml: the Capacity tab. Each cluster's stored capacity snapshots, and placement: the clusters ranked for a new namespace, and a 15-minute hold on the first.

### Get cluster capacity by group

`GET /api/v1/capacity`

Permission: `capacity:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/capacity -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/capacity`.

The answer was 200 (`application/json`, `etag: "7794ae72204026d19a1144f28e24fa50"`):

```json
{
  "clusters": [
    {
      "asOf": "2026-12-03T02:52:00Z",
      "basis": "simulated",
      "boundBy": "cpu",
      "clusterId": "CRC",
      "cpu": {
        "allocatable": 7800,
        "commitment": 0.375,
        "committed": 48000,
        "headroom": 80000,
        "limit": 128000,
        "overcommit": 2.0,
        "quotaUsed": 0,
        "quotaUsedMissing": 0,
        "requested": null,
        "simulated": 64000,
        "status": "ok",
        "unit": "millicores",
        "usedAvg": null,
        "usedPeak": null
      },
      "env": "dev",
      "history": null,
      "managedNamespaces": 3,
      "memory": {
        "allocatable": 20493357056,
        "commitment": 0.3,
        "committed": 103079215104,
        "headroom": 240518168576,
        "limit": 343597383680,
        "overcommit": 1.25,
        "quotaUsed": 0,
        "quotaUsedMissing": 0,
        "requested": null,
        "simulated": 274877906944,
        "status": "ok",
        "unit": "bytes",
        "usedAvg": null,
        "usedPeak": null
      },
      "nodes": {
        "cordoned": 0,
        "counted": 1,
        "notReady": 0,
        "tainted": 0,
        "total": 1
      },
      "nodesDetail": null,
      "nodesState": "ok",
      "region": "us-central",
      "scopedQuotas": 0,
      "snapshot": {
        "detail": "no snapshot yet",
        "source": null,
        "state": "none",
        "takenAt": null
      },
      "state": "ok",
      "stateDetail": null,
      "status": "ok",
      "writes": true,
      "zones": []
    }
  ],
  "groupBy": [
    "region"
  ],
  "groups": [
    {
      "boundBy": "cpu",
      "clusterIds": [
        "CRC"
      ],
      "coverage": 1.0,
      "cpu": {
        "commitment": 0.375,
        "committed": 48000,
        "headroom": 80000,
        "largestPlacement": {
          "clusterId": "CRC",
          "value": 80000
        },
        "limit": 128000,
        "unit": "millicores"
      },
      "excluded": [],
      "included": 1,
      "key": {
        "environment": "dev",
        "region": "us-central"
      },
      "matching": 1,
      "memory": {
        "commitment": 0.3,
        "committed": 103079215104,
        "headroom": 240518168576,
        "largestPlacement": {
          "clusterId": "CRC",
          "value": 240518168576
        },
        "limit": 343597383680,
        "unit": "bytes"
      },
      "name": "us-central \u00b7 dev",
      "status": "ok",
      "statusCounts": {
        "critical": 0,
        "ok": 1,
        "over": 0,
        "warn": 0
      }
    }
  ],
  "hiddenClusters": 0,
  "notMeasured": [
    "requested"
  ],
  "snapshotIntervalSeconds": 1800,
  "snapshotState": "stored",
  "source": "live",
  "staleAfterSeconds": 3600,
  "targets": [
    {
      "commitment": {
        "critical": 0.95,
        "warn": 0.85
      },
      "env": "dev",
      "overcommit": {
        "cpu": 2.0,
        "memory": 1.25
      },
      "overcommitDefault": false
    }
  ]
}
```

`body.groupBy` has 2 items in the run. The first is shown.
`body.notMeasured` has 4 items in the run. The first is shown.
`body.targets` has 2 items in the run. The first is shown.

### Place a new namespace: rank the clusters and hold the first

`POST /api/v1/capacity:place`

Permission: `capacity:read`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/capacity:place -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"constraints": {"region": "us-central"}, "environment": "dev", "team": "billing", "tier": "small"}'
```

The run sent `POST /api/v1/capacity:place` with this body:

```json
{
  "constraints": {
    "region": "us-central"
  },
  "environment": "dev",
  "team": "billing",
  "tier": "small"
}
```

The answer was 201 (`application/json`):

```json
{
  "asOf": "2026-12-03T02:52:43Z",
  "clusterId": "CRC",
  "excluded": [],
  "expiresAt": "2026-12-03T03:07:43.705108Z",
  "placementId": "pl-20261203-1a25eeac",
  "ranked": [
    {
      "basis": "simulated",
      "boundBy": "cpu",
      "clusterId": "CRC",
      "cpu": {
        "quotaHeadroomAfter": 72000,
        "quotaHeadroomBefore": 80000,
        "unit": "millicores",
        "usageP95": null,
        "zoneFailureHeadroomAfter": null
      },
      "factors": {
        "balance": 0.4375,
        "quotaHeadroom": 0.5625,
        "teamAffinity": 0.0,
        "usageHeadroom": 0.0,
        "zoneSpread": 0.0
      },
      "memory": {
        "quotaHeadroomAfter": 223338299392,
        "quotaHeadroomBefore": 240518168576,
        "unit": "bytes",
        "usageP95": null,
        "zoneFailureHeadroomAfter": null
      },
      "reserved": true,
      "score": 29,
      "snapshotAt": "2026-12-03T02:30:00Z"
    }
  ],
  "request": {
    "constraints": {
      "clusterSelector": null,
      "region": "us-central",
      "zones": []
    },
    "cpu": 8000,
    "environment": "dev",
    "memory": 17179869184,
    "pods": 50,
    "team": "billing",
    "tier": "small"
  }
}
```

The run sent `POST /api/v1/capacity:place?dryRun=true` with this body:

```json
{
  "constraints": {
    "region": "us-central"
  },
  "environment": "dev",
  "team": "payments",
  "tier": "small"
}
```

The answer was 200 (`application/json`):

```json
{
  "asOf": "2026-12-03T02:52:43Z",
  "clusterId": null,
  "excluded": [],
  "expiresAt": null,
  "placementId": null,
  "ranked": [
    {
      "basis": "simulated",
      "boundBy": "cpu",
      "clusterId": "CRC",
      "cpu": {
        "quotaHeadroomAfter": 72000,
        "quotaHeadroomBefore": 80000,
        "unit": "millicores",
        "usageP95": null,
        "zoneFailureHeadroomAfter": null
      },
      "factors": {
        "balance": 0.4375,
        "quotaHeadroom": 0.5625,
        "teamAffinity": 1.0,
        "usageHeadroom": 0.0,
        "zoneSpread": 0.0
      },
      "memory": {
        "quotaHeadroomAfter": 223338299392,
        "quotaHeadroomBefore": 240518168576,
        "unit": "bytes",
        "usageP95": null,
        "zoneFailureHeadroomAfter": null
      },
      "reserved": false,
      "score": 39,
      "snapshotAt": "2026-12-03T02:30:00Z"
    }
  ],
  "request": {
    "constraints": {
      "clusterSelector": null,
      "region": "us-central",
      "zones": []
    },
    "cpu": 8000,
    "environment": "dev",
    "memory": 17179869184,
    "pods": 50,
    "team": "payments",
    "tier": "small"
  }
}
```

### Get a cluster's capacity snapshot

`GET /api/v1/clusters/{cluster_id}/capacity`

Permission: `capacity:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/capacity -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/capacity`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "env": "dev",
  "intervalSeconds": 1800,
  "scopes": [
    {
      "cpu": {
        "allocatable": 7800,
        "capacity": 7800,
        "limits": null,
        "quotaCommitted": 48000,
        "requested": null,
        "unit": "millicores",
        "usedAvg": null,
        "usedPeak": null
      },
      "memory": {
        "allocatable": 20493357056,
        "capacity": 20493357056,
        "limits": null,
        "quotaCommitted": 103079215104,
        "requested": null,
        "unit": "bytes",
        "usedAvg": null,
        "usedPeak": null
      },
      "nodes": {
        "diskPressure": 0,
        "memoryPressure": 0,
        "notReady": 0,
        "schedulable": 1,
        "total": 1
      },
      "pods": {
        "allocatable": 250,
        "running": null
      },
      "scope": "cluster"
    }
  ],
  "snapshot": {
    "detail": null,
    "source": "api",
    "state": "ok",
    "takenAt": "2026-12-03T02:30:00Z"
  },
  "staleAfterSeconds": 3600
}
```

### Run a cluster's capacity snapshot now

`POST /api/v1/clusters/{cluster_id}/capacity/snapshots:run`

Permission: `operations:run`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/capacity/snapshots:run -H "Authorization: Bearer $TOKEN"
```

The run sent `POST /api/v1/clusters/CRC/capacity/snapshots:run`.

The answer was 202 (`application/json`):

```json
{
  "clusterId": "CRC",
  "queued": true
}
```

The quota of each managed namespace on every cluster of the instance: a paged list, type-ahead matches and a CSV export.

### List namespace quotas

`GET /api/v1/quotas`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/quotas -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/quotas?limit=25`.

The answer was 200 (`application/json`):

```json
{
  "facets": {
    "idle": 0,
    "near-limit": 0,
    "needs-attention": 0,
    "open-request": 0,
    "oversized": 0,
    "quota-tight": 0,
    "tier-outdated": 0
  },
  "items": [
    {
      "app": null,
      "clusterId": "CRC",
      "cpu": [
        "0"
      ],
      "env": "dev",
      "expiresAt": null,
      "memory": [
        "0"
      ],
      "name": "payments-dev",
      "openRequest": null,
      "pods": [
        "0"
      ],
      "team": "payments",
      "tier": "small",
      "tierHash": "f192fb6ba493",
      "tierOutdated": false,
      "used": 0.0,
      "verdict": "insufficient-data",
      "verdictDay": null,
      "verdictKind": "info",
      "verdictReason": "No usage source is configured on this instance (capacity.yaml usage.source is none), so there is no 14-day usage.",
      "verdictResources": []
    }
  ],
  "letters": {
    "P": 1
  },
  "page": {
    "from": 1,
    "limit": 25,
    "nextCursor": null,
    "prevCursor": null,
    "to": 1,
    "total": 1
  }
}
```

`body.items[0].cpu` has 2 items in the run. The first is shown.
`body.items[0].memory` has 2 items in the run. The first is shown.
`body.items[0].pods` has 2 items in the run. The first is shown.

### Export the quota list as CSV

`GET /api/v1/quotas:export`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/quotas:export -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/quotas:export`.

The answer was 200 (`text/csv`, `content-disposition: attachment; filename="quotas.csv"`):

```text
name,clusterId,env,team,tier,cpuUsed,cpuHard,memoryUsed,memoryHard,podsUsed,podsHard,used,expiresAt,tierOutdated,verdict
payments-dev,CRC,dev,payments,small,0,8,0,16Gi,0,50,0.0,,False,insufficient-data
```

### List quota search suggestions

`GET /api/v1/quotas:suggest`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/quotas:suggest -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/quotas:suggest?q=pay`.

The answer was 200 (`application/json`):

```json
{
  "items": [
    {
      "clusterId": "CRC",
      "name": "payments-dev",
      "why": "name starts with"
    }
  ]
}
```

The tier catalog: the quota and LimitRange values that each environment offers.

### Get the tier catalog

`GET /api/v1/tiers`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/tiers -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/tiers?environment=dev`.

The answer was 200 (`application/json`):

```json
{
  "catalogHash": "1bc749aee0645c62",
  "environments": {
    "dev": {
      "custom": {
        "max": {
          "limitRange.container.default.cpu": "16",
          "limitRange.container.default.memory": "32Gi",
          "limitRange.container.defaultRequest.cpu": "16",
          "limitRange.container.defaultRequest.memory": "32Gi",
          "limitRange.container.max.cpu": "16",
          "limitRange.container.max.memory": "32Gi",
          "limitRange.pvc.max.storage": "500Gi",
          "persistentvolumeclaims": "100",
          "pods": "300",
          "requests.cpu": "32",
          "requests.memory": "64Gi",
          "requests.storage": "2Ti",
          "services.loadbalancers": "2",
          "services.nodeports": "10"
        },
        "min": {
          "pods": "10",
          "requests.cpu": "2",
          "requests.memory": "4Gi"
        },
        "step": {
          "pods": "10",
          "requests.cpu": "1",
          "requests.memory": "1Gi"
        }
      },
      "storageLimitRange": {
        "enabled": false
      },
      "tiers": [
        {
          "custom": false,
          "description": "A team sandbox or a single service",
          "hash": "f192fb6ba493",
          "limitRange": {
            "container": {
              "default": {
                "cpu": "500m",
                "memory": "512Mi"
              },
              "defaultRequest": {
                "cpu": "100m",
                "memory": "256Mi"
              },
              "max": {
                "cpu": "2",
                "memory": "4Gi"
              }
            }
          },
          "name": "small",
          "order": 1,
          "quota": {
            "persistentvolumeclaims": "20",
            "pods": "50",
            "requests.cpu": "8",
            "requests.memory": "16Gi",
            "requests.storage": "200Gi",
            "services.loadbalancers": "0",
            "services.nodeports": "0"
          }
        }
      ]
    }
  },
  "overridable": [
    "persistentvolumeclaims"
  ],
  "sizable": [
    "requests.cpu"
  ]
}
```

`body.environments.dev.tiers` has 4 items in the run. The first is shown.
`body.overridable` has 11 items in the run. The first is shown.
`body.sizable` has 3 items in the run. The first is shown.

## Requests and approvals

The change requests: each write to a namespace is one request, with its approvals, its pull request and its events. Approve, reject, cancel, retry or revert a request here.

### List requests

`GET /api/v1/requests`

Permission: `requests:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/requests -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/requests?status=pending_approval&approver=me`.

The answer was 200 (`application/json`):

```json
{
  "items": [
    {
      "action": "update",
      "approval": {
        "approvals": [],
        "auto": null,
        "autoFallback": null,
        "reasons": [
          "dev change: 0 from approver-platform"
        ],
        "remaining": [
          {
            "group": "approver-platform",
            "needed": 1
          }
        ],
        "rule": "dev-change",
        "selfApproval": true,
        "slots": [
          {
            "count": 1,
            "group": "approver-platform",
            "reason": "quotaIncreasePct > 100"
          }
        ],
        "timeoutHours": 8
      },
      "baseSha": "019b0008ea7539a675e1e7704a387f4caafa049a",
      "beyondTier": null,
      "clusterId": "CRC",
      "createdAt": "2026-12-03T02:52:33.342108Z",
      "env": "dev",
      "events": [
        {
          "at": "2026-12-03T02:52:33.457098Z",
          "by": "ola",
          "event": "plan_needs_approval",
          "note": "waiting for [('approver-platform', 1)]",
          "status": "pending_approval"
        }
      ],
      "files": {
        "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "changed",
        "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "changed",
        "clusters/CRC/namespaces/payments-dev/namespace.yaml": "changed",
        "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "changed",
        "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
      },
      "instance": "nonprod",
      "justification": "Load test next sprint",
      "links": {
        "events": "/api/v1/requests/req-20261203-0002/events",
        "self": "/api/v1/requests/req-20261203-0002"
      },
      "mergeSha": null,
      "namespace": "payments-dev",
      "planHash": "053b3a31c13a7f5adcf814f402757c03f19b3fd89454df9a882e295ca91f4a3c",
      "plugin": "namespaces",
      "pr": null,
      "reason": null,
      "requestId": "req-20261203-0002",
      "requester": {
        "automated": false,
        "requester": {
          "clientId": "cmapi-portal",
          "email": "ola@ephico2real.com",
          "employeeId": "1001",
          "familyName": "Doe",
          "givenName": "Ola",
          "kind": "user",
          "middleName": null,
          "sub": "sub-ola",
          "username": "ola"
        },
        "submittedBy": null,
        "submittedByClient": null
      },
      "status": "pending_approval",
      "updatedAt": "2026-12-03T02:52:33.296304Z"
    }
  ],
  "letters": {
    "R": 1
  },
  "page": {
    "from": 1,
    "limit": 50,
    "nextCursor": null,
    "prevCursor": null,
    "to": 1,
    "total": 1
  }
}
```

`body.items[0].approval.reasons` has 2 items in the run. The first is shown.

### Get a request

`GET /api/v1/requests/{request_id}`

Permission: `requests:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/requests/req-20261105-0001 -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/requests/req-20261203-0001`.

The answer was 200 (`application/json`):

```json
{
  "action": "create",
  "approval": {
    "approvals": [],
    "auto": "auto:baseline-rnd-namespace",
    "autoFallback": null,
    "reasons": [
      "dev create: 1 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-create",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "baseSha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:31.754441Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:31.807636Z",
      "by": "ola",
      "event": "plan_auto_approved",
      "note": "auto:baseline-rnd-namespace",
      "status": "approved"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "added",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "added",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "added",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "added",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "added"
  },
  "instance": "nonprod",
  "justification": "Payments service dev namespace",
  "links": {
    "events": "/api/v1/requests/req-20261203-0001/events",
    "pr": "https://git.test/pulls/1",
    "self": "/api/v1/requests/req-20261203-0001"
  },
  "mergeSha": "019b0008",
  "namespace": "payments-dev",
  "planHash": "f49ca71385b1c2dc2d5727f9783949755e4efa5787ea5a7a37759bb10ad3e169",
  "plugin": "namespaces",
  "pr": {
    "branch": "cmapi/CRC/req-20261203-0001",
    "head": "019b0008",
    "number": 1,
    "url": "https://git.test/pulls/1"
  },
  "reason": null,
  "requestId": "req-20261203-0001",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "synced",
  "updatedAt": "2026-12-03T02:52:32.069012Z"
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.
`body.events` has 9 items in the run. The first is shown.

### Get a request's approval status

`GET /api/v1/requests/{request_id}/approval-status`

Permission: `requests:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/requests/req-20261105-0001/approval-status -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/requests/req-20261203-0001/approval-status`.

The answer was 200 (`application/json`):

```json
{
  "approved": true,
  "planHash": "f49ca71385b1c2dc2d5727f9783949755e4efa5787ea5a7a37759bb10ad3e169",
  "requestId": "req-20261203-0001",
  "status": "synced"
}
```

### List a request's events

`GET /api/v1/requests/{request_id}/events`

Permission: `requests:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/requests/req-20261105-0001/events -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/requests/req-20261203-0001/events`.

The answer was 200 (`application/json`):

```json
{
  "events": [
    {
      "at": "2026-12-03T02:52:31.807636Z",
      "by": "ola",
      "event": "plan_auto_approved",
      "note": "auto:baseline-rnd-namespace",
      "status": "approved"
    }
  ],
  "requestId": "req-20261203-0001",
  "status": "synced"
}
```

`body.events` has 9 items in the run. The first is shown.

### Approve a request

`POST /api/v1/requests/{request_id}:approve`

Permission: `requests:approve`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/requests/req-20261105-0001:approve -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"comment": "sizing reviewed"}'
```

The run sent `POST /api/v1/requests/req-20261203-0002:approve` with this body:

```json
{
  "comment": "sizing reviewed"
}
```

The answer was 200 (`application/json`):

```json
{
  "action": "update",
  "approval": {
    "approvals": [
      {
        "at": "2026-12-03T02:52:33.673537Z",
        "comment": "sizing reviewed",
        "relayedBy": null,
        "sub": "sub-amy",
        "username": "amy"
      }
    ],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev change: 0 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-change",
    "selfApproval": true,
    "slots": [
      {
        "count": 1,
        "group": "approver-platform",
        "reason": "quotaIncreasePct > 100"
      }
    ],
    "timeoutHours": 8
  },
  "baseSha": "019b0008ea7539a675e1e7704a387f4caafa049a",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:33.342108Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:33.457098Z",
      "by": "ola",
      "event": "plan_needs_approval",
      "note": "waiting for [('approver-platform', 1)]",
      "status": "pending_approval"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": "Load test next sprint",
  "links": {
    "events": "/api/v1/requests/req-20261203-0002/events",
    "self": "/api/v1/requests/req-20261203-0002"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "053b3a31c13a7f5adcf814f402757c03f19b3fd89454df9a882e295ca91f4a3c",
  "plugin": "namespaces",
  "pr": null,
  "reason": null,
  "requestId": "req-20261203-0002",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "approved",
  "updatedAt": "2026-12-03T02:52:33.567679Z"
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.
`body.events` has 3 items in the run. The first is shown.

### Cancel a request

`POST /api/v1/requests/{request_id}:cancel`

Permission: `requests:cancel`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/requests/req-20261105-0001:cancel -H "Authorization: Bearer $TOKEN"
```

The run sent `POST /api/v1/requests/req-20261203-0005:cancel`.

The answer was 200 (`application/json`):

```json
{
  "action": "create",
  "approval": {
    "approvals": [],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev create: 1 from approver-platform"
    ],
    "remaining": [
      {
        "group": "approver-platform",
        "needed": 1
      }
    ],
    "rule": "dev-create",
    "selfApproval": true,
    "slots": [
      {
        "count": 1,
        "group": "approver-platform",
        "reason": "dev create: 1 from approver-platform"
      }
    ],
    "timeoutHours": 8
  },
  "baseSha": "2227ac516c8c8f8f54bd270baaeb25a789eac03a",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:35.748173Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:35.781083Z",
      "by": "ola",
      "event": "plan_needs_approval",
      "note": "waiting for [('approver-platform', 1)]",
      "status": "pending_approval"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/ledger-dev/limitrange-ledger-dev-limits-cpu.yaml": "added",
    "clusters/CRC/namespaces/ledger-dev/limitrange-ledger-dev-limits-memory.yaml": "added",
    "clusters/CRC/namespaces/ledger-dev/namespace.yaml": "added",
    "clusters/CRC/namespaces/ledger-dev/resourcequota-ledger-dev-quota.yaml": "added",
    "clusters/CRC/namespaces/ledger-dev/token-issuer-rolebinding.yaml": "added"
  },
  "instance": "nonprod",
  "justification": "Payments service dev namespace",
  "links": {
    "events": "/api/v1/requests/req-20261203-0005/events",
    "self": "/api/v1/requests/req-20261203-0005"
  },
  "mergeSha": null,
  "namespace": "ledger-dev",
  "planHash": "e4db024703ec16bd5e83efe45de3f6bb0c7d57c678fd869cba96ba0488877742",
  "plugin": "namespaces",
  "pr": null,
  "reason": null,
  "requestId": "req-20261203-0005",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "cancelled",
  "updatedAt": "2026-12-03T02:52:36.007257Z"
}
```

`body.events` has 2 items in the run. The first is shown.

### Reject a request

`POST /api/v1/requests/{request_id}:reject`

Permission: `requests:reject`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/requests/req-20261105-0001:reject -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"comment": "Use the medium tier"}'
```

The run sent `POST /api/v1/requests/req-20261203-0006:reject` with this body:

```json
{
  "comment": "Use the medium tier"
}
```

The answer was 200 (`application/json`):

```json
{
  "action": "create",
  "approval": {
    "approvals": [],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev create: 1 from approver-platform"
    ],
    "remaining": [
      {
        "group": "approver-platform",
        "needed": 1
      }
    ],
    "rule": "dev-create",
    "selfApproval": true,
    "slots": [
      {
        "count": 1,
        "group": "approver-platform",
        "reason": "dev create: 1 from approver-platform"
      }
    ],
    "timeoutHours": 8
  },
  "baseSha": "2227ac516c8c8f8f54bd270baaeb25a789eac03a",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:35.912612Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:35.949100Z",
      "by": "ola",
      "event": "plan_needs_approval",
      "note": "waiting for [('approver-platform', 1)]",
      "status": "pending_approval"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/billing-dev/limitrange-billing-dev-limits-cpu.yaml": "added",
    "clusters/CRC/namespaces/billing-dev/limitrange-billing-dev-limits-memory.yaml": "added",
    "clusters/CRC/namespaces/billing-dev/namespace.yaml": "added",
    "clusters/CRC/namespaces/billing-dev/resourcequota-billing-dev-quota.yaml": "added",
    "clusters/CRC/namespaces/billing-dev/token-issuer-rolebinding.yaml": "added"
  },
  "instance": "nonprod",
  "justification": "Payments service dev namespace",
  "links": {
    "events": "/api/v1/requests/req-20261203-0006/events",
    "self": "/api/v1/requests/req-20261203-0006"
  },
  "mergeSha": null,
  "namespace": "billing-dev",
  "planHash": "8e5975479c78c2c1887cd410eb1650a5b74bc0a7c17ee048857b2f1ef872720f",
  "plugin": "namespaces",
  "pr": null,
  "reason": null,
  "requestId": "req-20261203-0006",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "rejected",
  "updatedAt": "2026-12-03T02:52:35.908510Z"
}
```

`body.events` has 2 items in the run. The first is shown.

### Retry a failed request

`POST /api/v1/requests/{request_id}:retry`

Permission: `requests:retry`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/requests/req-20261105-0001:retry -H "Authorization: Bearer $TOKEN"
```

The run sent `POST /api/v1/requests/req-20261203-0007:retry`.

The answer was 200 (`application/json`):

```json
{
  "action": "create",
  "approval": {
    "approvals": [],
    "auto": "auto:baseline-rnd-namespace",
    "autoFallback": null,
    "reasons": [
      "dev create: 1 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-create",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "baseSha": "2227ac516c8c8f8f54bd270baaeb25a789eac03a",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:36.590054Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:36.623751Z",
      "by": "ola",
      "event": "plan_auto_approved",
      "note": "auto:baseline-rnd-namespace",
      "status": "approved"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/search-dev/limitrange-search-dev-limits-cpu.yaml": "added",
    "clusters/CRC/namespaces/search-dev/limitrange-search-dev-limits-memory.yaml": "added",
    "clusters/CRC/namespaces/search-dev/namespace.yaml": "added",
    "clusters/CRC/namespaces/search-dev/resourcequota-search-dev-quota.yaml": "added",
    "clusters/CRC/namespaces/search-dev/token-issuer-rolebinding.yaml": "added"
  },
  "instance": "nonprod",
  "justification": "Payments service dev namespace",
  "links": {
    "events": "/api/v1/requests/req-20261203-0007/events",
    "pr": "https://git.test/pulls/5",
    "self": "/api/v1/requests/req-20261203-0007"
  },
  "mergeSha": null,
  "namespace": "search-dev",
  "planHash": "daeafae8d783a9ea583f600a297e69dc2b4f48104cfbc708e892c61af9e2ac58",
  "plugin": "namespaces",
  "pr": {
    "branch": "cmapi/CRC/req-20261203-0007",
    "head": "5b2e75c6",
    "number": 5,
    "url": "https://git.test/pulls/5"
  },
  "reason": null,
  "requestId": "req-20261203-0007",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "approved",
  "updatedAt": "2026-12-03T02:52:36.851066Z"
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.
`body.events` has 9 items in the run. The first is shown.

### Revert a sync-failed request

`POST /api/v1/requests/{request_id}:revert`

Permission: `requests:retry`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/requests/req-20261105-0001:revert -H "Authorization: Bearer $TOKEN"
```

The run sent `POST /api/v1/requests/req-20261203-0009:revert`.

The answer was 200 (`application/json`):

```json
{
  "action": "create",
  "approval": {
    "approvals": [],
    "auto": "auto:baseline-rnd-namespace",
    "autoFallback": null,
    "reasons": [
      "dev create: 1 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-create",
    "selfApproval": true,
    "slots": [],
    "timeoutHours": 8
  },
  "baseSha": "2227ac516c8c8f8f54bd270baaeb25a789eac03a",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:38.494848Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:38.526784Z",
      "by": "ola",
      "event": "plan_auto_approved",
      "note": "auto:baseline-rnd-namespace",
      "status": "approved"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/orders-dev/limitrange-orders-dev-limits-cpu.yaml": "added",
    "clusters/CRC/namespaces/orders-dev/limitrange-orders-dev-limits-memory.yaml": "added",
    "clusters/CRC/namespaces/orders-dev/namespace.yaml": "added",
    "clusters/CRC/namespaces/orders-dev/resourcequota-orders-dev-quota.yaml": "added",
    "clusters/CRC/namespaces/orders-dev/token-issuer-rolebinding.yaml": "added"
  },
  "instance": "nonprod",
  "justification": "Payments service dev namespace",
  "links": {
    "events": "/api/v1/requests/req-20261203-0009/events",
    "pr": "https://git.test/pulls/8",
    "self": "/api/v1/requests/req-20261203-0009"
  },
  "mergeSha": "571ea0f3",
  "namespace": "orders-dev",
  "planHash": "6bf5c6de9fcecdc440fc6569dbb1b466dcb472eddcfcde5ec12f7c9ad029fe6a",
  "plugin": "namespaces",
  "pr": {
    "branch": "cmapi/CRC/req-20261203-0009",
    "head": "571ea0f3",
    "number": 8,
    "url": "https://git.test/pulls/8"
  },
  "reason": null,
  "requestId": "req-20261203-0009",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "sync_failed",
  "updatedAt": "2026-12-03T02:52:38.934532Z"
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.
`body.events` has 9 items in the run. The first is shown.

## Operations

The instance itself: who the caller is and what the caller can do, the clusters that the instance knows, the rules of a new namespace's labels and annotations, the version of the running build, and the receiver of the Git host's webhook.

### List known clusters

`GET /api/v1/clusters`

Permission: `clusters:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters`.

The answer was 200 (`application/json`):

```json
{
  "items": [
    {
      "checkedAt": "2026-12-03T02:52:29.988610Z",
      "clusterId": "CRC",
      "environment": "dev",
      "findingDetails": [],
      "findings": [],
      "gitopsPath": "clusters/CRC",
      "labels": {
        "region": "us-central"
      },
      "lastProbeAt": "2026-12-03T02:52:29.988610Z",
      "secretName": "cmapi-cluster-crc",
      "serverVersion": "v1.35.6-fake",
      "status": "connected",
      "statusSince": "2026-12-03T02:52:29.988610Z",
      "tokenExpiresAt": null,
      "trust": {
        "downgrade": false,
        "serverName": null,
        "source": "trusted"
      },
      "writes": true
    }
  ]
}
```

### Probe one cluster's held credential

`POST /api/v1/clusters/{id}:probe`

Permission: `operations:run`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC:probe -H "Authorization: Bearer $TOKEN"
```

The run sent `POST /api/v1/clusters/CRC:probe`.

The answer was 200 (`application/json`):

```json
{
  "checkedAt": "2026-12-03T02:52:30.838993Z",
  "clusterId": "CRC",
  "environment": "dev",
  "findingDetails": [],
  "findings": [],
  "gitopsPath": "clusters/CRC",
  "labels": {
    "region": "us-central"
  },
  "lastProbeAt": "2026-12-03T02:52:30.838993Z",
  "secretName": "cmapi-cluster-crc",
  "serverVersion": "v1.35.6-fake",
  "status": "connected",
  "statusSince": "2026-12-03T02:52:29.988610Z",
  "tokenExpiresAt": null,
  "trust": {
    "downgrade": false,
    "serverName": null,
    "source": "trusted"
  },
  "writes": true
}
```

### Get the caller's identity and permissions

`GET /api/v1/me`

Permission: none. A valid token is necessary.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/me -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/me`.

The answer was 200 (`application/json`):

```json
{
  "access": {
    "permissions": [
      "capacity:read"
    ],
    "roles": [
      {
        "environments": "all",
        "permissions": [
          "capacity:read"
        ],
        "role": "cmapi-requester"
      }
    ]
  },
  "client": "cmapi-portal",
  "groups": [
    "/cmapi/app-cmapi-rbac-requester"
  ],
  "identity": {
    "clientId": "cmapi-portal",
    "email": "ola@ephico2real.com",
    "employeeId": "1001",
    "familyName": "Doe",
    "givenName": "Ola",
    "kind": "user",
    "middleName": null,
    "sub": "sub-ola",
    "username": "ola"
  },
  "instance": "nonprod",
  "kind": "user",
  "operator": false,
  "operatorEnvironments": [],
  "roles": [
    "cmapi-requester"
  ],
  "username": "ola"
}
```

`body.access.permissions` has 11 items in the run. The first is shown.
`body.access.roles[0].permissions` has 11 items in the run. The first is shown.

### Get namespace label and annotation rules

`GET /api/v1/metadata-keys`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/metadata-keys -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/metadata-keys`.

The answer was 200 (`application/json`, `etag: "1f774baf9bf093f8d4ebc497eb0d5b96"`):

```json
{
  "annotations": {
    "additionalProperties": {
      "maxLength": 4096,
      "type": "string"
    },
    "properties": {
      "cmapi.net/protected": {
        "description": "An operator only (namespaces:protect): another caller gets 403 forbidden.",
        "type": "string",
        "x-cmapi-edit": {
          "mode": "optional",
          "reason": "Needs namespaces:protect in the namespace's environment. Changing this key needs one more approval.",
          "sensitive": true
        },
        "x-cmapi-operator-only": true
      },
      "cmapi.net/team-dl": {
        "description": "Your team's distribution list, in one of the organisation's email domains (emailDomains); format only. An address in ['ephico2real.com'].",
        "examples": [
          "payments-team@ephico2real.com"
        ],
        "minLength": 1,
        "pattern": "^[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]+@(?:[eE][pP][hH][iI][cC][oO]2[rR][eE][aA][lL]\\.[cC][oO][mM])$",
        "title": "Team DL",
        "type": "string",
        "x-cmapi-edit": {
          "mode": "required",
          "reason": "Required on every namespace.",
          "sensitive": false
        },
        "x-cmapi-format": "email-in-domains",
        "x-cmapi-rule": "an address in ['ephico2real.com']"
      },
      "do-not-delete": {
        "description": "An operator only (namespaces:protect): another caller gets 403 forbidden.",
        "type": "string",
        "x-cmapi-edit": {
          "mode": "optional",
          "reason": "Needs namespaces:protect in the namespace's environment. Changing this key needs one more approval.",
          "sensitive": true
        },
        "x-cmapi-operator-only": true
      }
    },
    "propertyNames": {
      "anyOf": [
        {
          "enum": [
            "cmapi.net/team-dl"
          ]
        }
      ],
      "maxLength": 317,
      "not": {
        "pattern": "^[^/]{254}"
      },
      "pattern": "^(?:[a-z0-9](?:[-a-z0-9]*[a-z0-9])?(?:\\.[a-z0-9](?:[-a-z0-9]*[a-z0-9])?)*/)?[A-Za-z0-9](?:[-A-Za-z0-9_.]{0,61}[A-Za-z0-9])?$"
    },
    "required": [
      "cmapi.net/team-dl"
    ],
    "type": "object",
    "x-cmapi-other-keys": {
      "max": 50,
      "maxBytesTotal": 65536,
      "maxValueBytes": 4096,
      "prefixes": [
        ""
      ],
      "sensitiveKeys": [
        "network.ephico2real.com/zone"
      ]
    }
  },
  "labels": {
    "additionalProperties": {
      "maxLength": 63,
      "pattern": "^(?:[A-Za-z0-9](?:[-A-Za-z0-9_.]*[A-Za-z0-9])?)?$",
      "type": "string"
    },
    "properties": {
      "cmapi.net/app": {
        "allOf": [
          {
            "pattern": "^(?:[A-Za-z0-9](?:[-A-Za-z0-9_.]*[A-Za-z0-9])?)?$",
            "type": "string"
          }
        ],
        "description": "Links an app's environments. Must match ^[a-z0-9-]{2,40}$.",
        "maxLength": 63,
        "pattern": "^(?:^[a-z0-9-]{2,40}$)$",
        "type": "string",
        "x-cmapi-edit": {
          "mode": "optional",
          "reason": null,
          "sensitive": false
        },
        "x-cmapi-rule": "must match ^[a-z0-9-]{2,40}$"
      },
      "cmapi.net/cost-center": {
        "allOf": [
          {
            "pattern": "^(?:[A-Za-z0-9](?:[-A-Za-z0-9_.]*[A-Za-z0-9])?)?$",
            "type": "string"
          }
        ],
        "description": "Must match ^cc-[0-9]{4}$.",
        "examples": [
          "cc-4410"
        ],
        "maxLength": 63,
        "pattern": "^(?:^cc-[0-9]{4}$)$",
        "type": "string",
        "x-cmapi-edit": {
          "mode": "optional",
          "reason": null,
          "sensitive": false
        },
        "x-cmapi-rule": "must match ^cc-[0-9]{4}$"
      },
      "cmapi.net/protected": {
        "description": "An operator only (namespaces:protect): another caller gets 403 forbidden.",
        "maxLength": 63,
        "pattern": "^(?:[A-Za-z0-9](?:[-A-Za-z0-9_.]*[A-Za-z0-9])?)?$",
        "type": "string",
        "x-cmapi-edit": {
          "mode": "optional",
          "reason": "Needs namespaces:protect in the namespace's environment. Changing this key needs one more approval.",
          "sensitive": true
        },
        "x-cmapi-operator-only": true
      },
      "cmapi.net/rightsizing": {
        "allOf": [
          {
            "pattern": "^(?:[A-Za-z0-9](?:[-A-Za-z0-9_.]*[A-Za-z0-9])?)?$",
            "type": "string"
          }
        ],
        "description": "Opt-in to automatic rnd and qa decreases. Must match ^(auto|manual)$.",
        "maxLength": 63,
        "pattern": "^(?:^(auto|manual)$)$",
        "type": "string",
        "x-cmapi-edit": {
          "mode": "optional",
          "reason": null,
          "sensitive": false
        },
        "x-cmapi-rule": "must match ^(auto|manual)$"
      },
      "cmapi.net/team": {
        "allOf": [
          {
            "pattern": "^(?:[A-Za-z0-9](?:[-A-Za-z0-9_.]*[A-Za-z0-9])?)?$",
            "type": "string"
          }
        ],
        "description": "Who owns it, for cost and notices: any team name. Not checked against who you are; your Keycloak roles decide what you may do. Must match ^[a-z0-9-]{2,40}$.",
        "examples": [
          "payments"
        ],
        "maxLength": 63,
        "minLength": 1,
        "pattern": "^(?:^[a-z0-9-]{2,40}$)$",
        "title": "Team",
        "type": "string",
        "x-cmapi-edit": {
          "mode": "required",
          "reason": "Required on every namespace. Changing this key needs one more approval.",
          "sensitive": true
        },
        "x-cmapi-rule": "must match ^[a-z0-9-]{2,40}$"
      },
      "do-not-delete": {
        "description": "An operator only (namespaces:protect): another caller gets 403 forbidden.",
        "maxLength": 63,
        "pattern": "^(?:[A-Za-z0-9](?:[-A-Za-z0-9_.]*[A-Za-z0-9])?)?$",
        "type": "string",
        "x-cmapi-edit": {
          "mode": "optional",
          "reason": "Needs namespaces:protect in the namespace's environment. Changing this key needs one more approval.",
          "sensitive": true
        },
        "x-cmapi-operator-only": true
      }
    },
    "propertyNames": {
      "anyOf": [
        {
          "enum": [
            "cmapi.net/team"
          ]
        }
      ],
      "maxLength": 317,
      "not": {
        "pattern": "^[^/]{254}"
      },
      "pattern": "^(?:[a-z0-9](?:[-a-z0-9]*[a-z0-9])?(?:\\.[a-z0-9](?:[-a-z0-9]*[a-z0-9])?)*/)?[A-Za-z0-9](?:[-A-Za-z0-9_.]{0,61}[A-Za-z0-9])?$"
    },
    "required": [
      "cmapi.net/team"
    ],
    "type": "object",
    "x-cmapi-other-keys": {
      "max": 50,
      "prefixes": [
        ""
      ],
      "sensitiveKeys": [
        "network.ephico2real.com/zone"
      ]
    }
  },
  "x-cmapi-expiration": {
    "environments": {
      "dev": {
        "allowedAtCreate": true,
        "enabled": true,
        "graceDays": 7,
        "maxLifetimeDays": 180,
        "notifyDaysBefore": [
          14
        ]
      },
      "rnd": {
        "allowedAtCreate": true,
        "enabled": true,
        "graceDays": 7,
        "maxLifetimeDays": 180,
        "notifyDaysBefore": [
          14
        ]
      }
    }
  }
}
```

`body.annotations.propertyNames.anyOf` has 2 items in the run. The first is shown.
`body.annotations.propertyNames.anyOf[0].enum` has 3 items in the run. The first is shown.
`body.annotations.x-cmapi-other-keys.prefixes` has 2 items in the run. The first is shown.
`body.labels.propertyNames.anyOf` has 2 items in the run. The first is shown.
`body.labels.propertyNames.anyOf[0].enum` has 6 items in the run. The first is shown.
`body.labels.x-cmapi-other-keys.prefixes` has 2 items in the run. The first is shown.
`body.x-cmapi-expiration.environments.dev.notifyDaysBefore` has 3 items in the run. The first is shown.
`body.x-cmapi-expiration.environments.rnd.notifyDaysBefore` has 3 items in the run. The first is shown.

### Get the running build's version and commit

`GET /api/v1/version`

Permission: none, and no token.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/version
```

The run sent `GET /api/v1/version`.

The answer was 200 (`application/json`):

```json
{
  "commit": "unknown",
  "component": "api",
  "version": "0.2.0"
}
```

### Receive a delivery of the Git host's webhook

`POST /api/v1/webhooks/git`

Permission: none, and no token.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/webhooks/git -H 'Content-Type: application/json' -d '{"action": "completed", "repository": {"full_name": "cmapi/cluster-configs-test"}, "workflow_run": {"event": "pull_request", "head_branch": "cmapi/CRC/req-20261201-0001", "head_repository": {"full_name": "cmapi/cluster-configs-test"}}}'
```

The run sent `POST /api/v1/webhooks/git` with this body:

```json
{
  "action": "completed",
  "repository": {
    "full_name": "cmapi/cluster-configs-test"
  },
  "workflow_run": {
    "event": "pull_request",
    "head_branch": "cmapi/CRC/req-20261201-0001",
    "head_repository": {
      "full_name": "cmapi/cluster-configs-test"
    }
  }
}
```

The answer was 200 (`application/json`):

```json
{
  "deliveryId": "72d3162e-cc78-11e3-81ab-4c9367dc0958",
  "event": "workflow_run",
  "outcome": "ignored",
  "reason": "no request with an open pull request has the branch cmapi/CRC/req-20261201-0001",
  "requestId": null
}
```

Operations: runs of a template of steps (tiers-rerender, rebuild-verify, reconcile, cluster-onboard) that report each step's progress, retry a step that fails, and open ordinary requests, approved as any request is, for every change they make.

### List operations

`GET /api/v1/operations`

Permission: `operations:run`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/operations -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/operations?template=tiers-rerender`.

The answer was 200 (`application/json`):

```json
{
  "items": [
    {
      "cancelRequestedAt": null,
      "cancelRequestedBy": null,
      "engine": "builtin",
      "environments": [
        "dev"
      ],
      "finishedAt": null,
      "links": {
        "cancel": "/api/v1/operations/op-20261203-e3846988:cancel",
        "self": "/api/v1/operations/op-20261203-e3846988"
      },
      "operationId": "op-20261203-e3846988",
      "parameters": {
        "batchSize": 20,
        "environments": [
          "dev"
        ],
        "maxOpenPerCluster": 5,
        "tier": "small"
      },
      "phase": "Running",
      "progress": {
        "finished": 0,
        "phases": {
          "Running": 1
        },
        "total": 1
      },
      "runName": "op-20261203-e3846988",
      "startedAt": "2026-12-03T02:52:55.303331Z",
      "startedBy": "opal",
      "template": "tiers-rerender"
    }
  ],
  "letters": {
    "T": 1
  },
  "page": {
    "from": 1,
    "limit": 50,
    "nextCursor": null,
    "prevCursor": null,
    "to": 1,
    "total": 1
  }
}
```

### Start an operation

`POST /api/v1/operations`

Permission: `operations:run`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/operations -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'Content-Type: application/json' -d '{"parameters": {"environments": ["dev"], "tier": "small"}, "template": "tiers-rerender"}'
```

The run sent `POST /api/v1/operations` with this body:

```json
{
  "parameters": {
    "environments": [
      "dev"
    ],
    "tier": "small"
  },
  "template": "tiers-rerender"
}
```

The answer was 202 (`application/json`):

```json
{
  "cancelRequestedAt": null,
  "cancelRequestedBy": null,
  "engine": "builtin",
  "environments": [
    "dev"
  ],
  "finishedAt": null,
  "links": {
    "cancel": "/api/v1/operations/op-20261203-e3846988:cancel",
    "self": "/api/v1/operations/op-20261203-e3846988"
  },
  "operationId": "op-20261203-e3846988",
  "parameters": {
    "batchSize": 20,
    "environments": [
      "dev"
    ],
    "maxOpenPerCluster": 5,
    "tier": "small"
  },
  "phase": "Running",
  "progress": {
    "finished": 0,
    "phases": {
      "Running": 1
    },
    "total": 1
  },
  "report": null,
  "runName": "op-20261203-e3846988",
  "startedAt": "2026-12-03T02:52:55.303331Z",
  "startedBy": "opal",
  "steps": [
    {
      "attempts": 0,
      "clusterId": "",
      "finishedAt": null,
      "item": "",
      "lastError": null,
      "outputs": null,
      "phase": "Running",
      "startedAt": "2026-12-03T02:52:55.194886Z",
      "step": "select-outdated"
    }
  ],
  "template": "tiers-rerender"
}
```

### Get an operation

`GET /api/v1/operations/{operation_id}`

Permission: `operations:run`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/operations/op-20261201-3f9a1c2e -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/operations/op-20261203-e3846988`.

The answer was 200 (`application/json`):

```json
{
  "cancelRequestedAt": "2026-12-03T02:52:55.366067Z",
  "cancelRequestedBy": "opal",
  "engine": "builtin",
  "environments": [
    "dev"
  ],
  "finishedAt": "2026-12-03T02:52:55.453457Z",
  "links": {
    "cancel": "/api/v1/operations/op-20261203-e3846988:cancel",
    "self": "/api/v1/operations/op-20261203-e3846988"
  },
  "operationId": "op-20261203-e3846988",
  "parameters": {
    "batchSize": 20,
    "environments": [
      "dev"
    ],
    "maxOpenPerCluster": 5,
    "tier": "small"
  },
  "phase": "Stopped",
  "progress": {
    "finished": 1,
    "phases": {
      "Stopped": 1
    },
    "total": 1
  },
  "report": {
    "steps": [
      {
        "items": [],
        "phases": {
          "Stopped": 1
        },
        "step": "select-outdated"
      }
    ]
  },
  "runName": "op-20261203-e3846988",
  "startedAt": "2026-12-03T02:52:55.303331Z",
  "startedBy": "opal",
  "steps": [
    {
      "attempts": 0,
      "clusterId": "",
      "finishedAt": "2026-12-03T02:52:55.431657Z",
      "item": "",
      "lastError": null,
      "outputs": {
        "note": "stopped by opal"
      },
      "phase": "Stopped",
      "startedAt": "2026-12-03T02:52:55.194886Z",
      "step": "select-outdated"
    }
  ],
  "template": "tiers-rerender"
}
```

### Cancel an operation

`POST /api/v1/operations/{operation_id}:cancel`

Permission: `operations:run`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/operations/op-20261201-3f9a1c2e:cancel -H "Authorization: Bearer $TOKEN"
```

The run sent `POST /api/v1/operations/op-20261203-e3846988:cancel`.

The answer was 200 (`application/json`):

```json
{
  "cancelRequestedAt": "2026-12-03T02:52:55.366067Z",
  "cancelRequestedBy": "opal",
  "engine": "builtin",
  "environments": [
    "dev"
  ],
  "finishedAt": null,
  "links": {
    "cancel": "/api/v1/operations/op-20261203-e3846988:cancel",
    "self": "/api/v1/operations/op-20261203-e3846988"
  },
  "operationId": "op-20261203-e3846988",
  "parameters": {
    "batchSize": 20,
    "environments": [
      "dev"
    ],
    "maxOpenPerCluster": 5,
    "tier": "small"
  },
  "phase": "Running",
  "progress": {
    "finished": 0,
    "phases": {
      "Running": 1
    },
    "total": 1
  },
  "report": null,
  "runName": "op-20261203-e3846988",
  "startedAt": "2026-12-03T02:52:55.303331Z",
  "startedBy": "opal",
  "steps": [
    {
      "attempts": 0,
      "clusterId": "",
      "finishedAt": null,
      "item": "",
      "lastError": null,
      "outputs": null,
      "phase": "Running",
      "startedAt": "2026-12-03T02:52:55.194886Z",
      "step": "select-outdated"
    }
  ],
  "template": "tiers-rerender"
}
```

## Admin

What an operator of the instance uses: the auto-approval switch, the prune confirmation, the integration modes, the plugins, the Git log and the system KPIs.

### Get the auto-approval switch state

`GET /api/v1/admin/auto-approval`

Permission: `requests:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/admin/auto-approval -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/admin/auto-approval`.

The answer was 200 (`application/json`):

```json
{
  "paused": false,
  "reason": null,
  "setAt": null,
  "setBy": null
}
```

### Pause auto-approval

`POST /api/v1/admin/auto-approval:pause`

Permission: `approvals:pause`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/admin/auto-approval:pause -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"reason": "incident 1234"}'
```

The run sent `POST /api/v1/admin/auto-approval:pause` with this body:

```json
{
  "reason": "incident 1234"
}
```

The answer was 200 (`application/json`):

```json
{
  "paused": true,
  "reason": "incident 1234",
  "setAt": "2026-12-03T02:52:36.247842+00:00",
  "setBy": "ada"
}
```

### Resume auto-approval

`POST /api/v1/admin/auto-approval:resume`

Permission: `approvals:pause`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/admin/auto-approval:resume -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"reason": "incident 1234 closed"}'
```

The run sent `POST /api/v1/admin/auto-approval:resume` with this body:

```json
{
  "reason": "incident 1234 closed"
}
```

The answer was 200 (`application/json`):

```json
{
  "paused": false,
  "reason": "incident 1234 closed",
  "setAt": "2026-12-03T02:52:36.186783+00:00",
  "setBy": "ada"
}
```

### List recent commits in cluster-configs

`GET /api/v1/admin/git-log`

Permission: `reports:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/admin/git-log -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/admin/git-log`.

The answer was 200 (`application/json`):

```json
{
  "log": [
    "019b0008 Merge cmapi/CRC/req-20261203-0001"
  ]
}
```

`body.log` has 2 items in the run. The first is shown.

### Get integration modes and health

`GET /api/v1/admin/integrations`

Permission: `clusters:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/admin/integrations -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/admin/integrations`.

The answer was 200 (`application/json`):

```json
{
  "clusters": {
    "CRC": "connected"
  },
  "delivery": {
    "mode": "apply",
    "pollSeconds": 1,
    "syncTimeoutSeconds": 30
  },
  "events": {
    "publisher": "none"
  },
  "operations": {
    "engine": "builtin"
  },
  "policy": {
    "engine": "kyverno",
    "environments": {
      "dev": "audit",
      "rnd": "audit"
    },
    "kyvernoVersion": null
  },
  "syncSignal": {
    "default": "poll",
    "pollInterval": "1s"
  }
}
```

### Get system KPIs

`GET /api/v1/admin/kpi`

Permission: `reports:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/admin/kpi -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/admin/kpi`.

The answer was 200 (`application/json`):

```json
{
  "components": [
    {
      "component": "api",
      "cpuLimitCores": null,
      "cpuPeriods": null,
      "cpuThrottledPeriods": null,
      "cpuThrottledSeconds": null,
      "cpuUsageSeconds": null,
      "measuredAt": 1796266352.84323,
      "memoryBytes": null,
      "memoryLimitBytes": null
    }
  ],
  "database": {
    "connections": 9,
    "connectionsMax": 100,
    "oldestTransactionSeconds": 0.0,
    "poolInUse": 0,
    "poolSize": 5,
    "sizeBytes": 9567255,
    "walBytes": 83886080
  },
  "instance": "nonprod",
  "kpis": [
    {
      "id": "lead-time-auto-p90",
      "name": "Lead time, auto-approved (p90)",
      "source": "database: submit to synced, requests that a policy approved",
      "target": "under 10 min",
      "targetStatus": "proposed",
      "unit": "seconds",
      "value": 0.307666
    }
  ],
  "thresholds": {
    "backupMaxAgeHours": 26.0,
    "cpuPercent": 80.0,
    "dbConnectionsPercent": 80.0,
    "dbVolumePercent": 80.0,
    "memoryPercent": 80.0,
    "throttledPercent": 1.0
  },
  "unavailable": "a null value means not measured, never zero"
}
```

`body.kpis` has 7 items in the run. The first is shown.

### List this instance's plugins

`GET /api/v1/admin/plugins`

Permission: `clusters:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/admin/plugins -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/admin/plugins`.

The answer was 200 (`application/json`):

```json
{
  "configured": false,
  "instance": "nonprod",
  "items": [
    {
      "core": true,
      "disabledEnvironments": [],
      "enabled": true,
      "name": "admin",
      "version": "0.2.0"
    }
  ]
}
```

`body.items` has 17 items in the run. The first is shown.

### Confirm the prune of a deleted namespace

`POST /api/v1/admin/prune:confirm`

Permission: `operations:run`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/admin/prune:confirm -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"clusterId": "CRC", "namespace": "search-dev"}'
```

The run sent `POST /api/v1/admin/prune:confirm` with this body:

```json
{
  "clusterId": "CRC",
  "namespace": "search-dev"
}
```

The answer was 200 (`application/json`):

```json
{
  "action": "delete",
  "approval": {
    "approvals": [
      {
        "at": "2026-12-03T02:52:37.822892Z",
        "comment": "",
        "relayedBy": null,
        "sub": "sub-amy",
        "username": "amy"
      }
    ],
    "auto": null,
    "autoFallback": null,
    "reasons": [
      "dev delete: 1 from approver-platform"
    ],
    "remaining": [],
    "rule": "dev-delete",
    "selfApproval": true,
    "slots": [
      {
        "count": 1,
        "group": "approver-platform",
        "reason": "dev delete: 1 from approver-platform"
      }
    ],
    "timeoutHours": 8
  },
  "baseSha": "5b2e75c6b39a8a0d3ce8fb28ca3c2819b5e4a16e",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-03T02:52:37.720393Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-03T02:52:37.739885Z",
      "by": "ola",
      "event": "plan_needs_approval",
      "note": "waiting for [('approver-platform', 1)]",
      "status": "pending_approval"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/search-dev/limitrange-search-dev-limits-cpu.yaml": "removed",
    "clusters/CRC/namespaces/search-dev/limitrange-search-dev-limits-memory.yaml": "removed",
    "clusters/CRC/namespaces/search-dev/namespace.yaml": "removed",
    "clusters/CRC/namespaces/search-dev/resourcequota-search-dev-quota.yaml": "removed",
    "clusters/CRC/namespaces/search-dev/token-issuer-rolebinding.yaml": "removed"
  },
  "instance": "nonprod",
  "justification": null,
  "links": {
    "events": "/api/v1/requests/req-20261203-0008/events",
    "pr": "https://git.test/pulls/7",
    "self": "/api/v1/requests/req-20261203-0008"
  },
  "mergeSha": "2227ac51",
  "namespace": "search-dev",
  "planHash": "c490196334dad591c3196aa59224d119861392145360aee1d428c93109235dbe",
  "plugin": "namespaces",
  "pr": {
    "branch": "cmapi/CRC/req-20261203-0008",
    "head": "2227ac51",
    "number": 7,
    "url": "https://git.test/pulls/7"
  },
  "reason": null,
  "requestId": "req-20261203-0008",
  "requester": {
    "automated": false,
    "requester": {
      "clientId": "cmapi-portal",
      "email": "ola@ephico2real.com",
      "employeeId": "1001",
      "familyName": "Doe",
      "givenName": "Ola",
      "kind": "user",
      "middleName": null,
      "sub": "sub-ola",
      "username": "ola"
    },
    "submittedBy": null,
    "submittedByClient": null
  },
  "status": "awaiting_prune",
  "updatedAt": "2026-12-03T02:52:38.152712Z"
}
```

`body.events` has 11 items in the run. The first is shown.

## Problems

Each refusal is an RFC 9457 problem with the media type `application/problem+json`. These are the ones that the run met.

### 422 `adoption-key-held`

`POST /api/v1/clusters/CRC/namespaces/abc-rnd:adopt?dryRun=true`, with a body:

```json
{
  "code": "adoption-key-held",
  "detail": "abc-rnd already has the label company.net/lob: an adoption keeps each key it finds as it is. Leave it out, and change it with a request after the adoption",
  "keys": [
    {
      "key": "company.net/lob",
      "kind": "label"
    }
  ],
  "status": 422,
  "title": "adoption key held",
  "type": "https://cmapi.ephico2real.com/problems/adoption-key-held"
}
```

### 409 `change-pending`

`PATCH /api/v1/clusters/CRC/namespaces/audit-dev`, with a body:

```json
{
  "code": "change-pending",
  "detail": "req-20261203-0015 holds audit-dev",
  "requestId": "req-20261203-0015",
  "status": 409,
  "title": "change pending",
  "type": "https://cmapi.ephico2real.com/problems/change-pending"
}
```

### 404 `cluster-not-found`

`GET /api/v1/clusters/NOPE/capacity`:

```json
{
  "code": "cluster-not-found",
  "detail": "Unknown cluster NOPE",
  "status": 404,
  "title": "cluster not found",
  "type": "https://cmapi.ephico2real.com/problems/cluster-not-found"
}
```

### 400 `dry-run-not-supported`

`POST /api/v1/admin/auto-approval:pause?dryRun=true`, with a body:

```json
{
  "code": "dry-run-not-supported",
  "detail": "This call has no dry run, and nothing was done",
  "status": 400,
  "title": "dry run not supported",
  "type": "https://cmapi.ephico2real.com/problems/dry-run-not-supported"
}
```

### 422 `expiration-already-set`

`POST /api/v1/clusters/CRC/namespaces/sprint-dev/expiration:set`, with a body:

```json
{
  "code": "expiration-already-set",
  "detail": "Use :extend to move an existing date",
  "status": 422,
  "title": "expiration already set",
  "type": "https://cmapi.ephico2real.com/problems/expiration-already-set"
}
```

### 403 `forbidden`

`POST /api/v1/admin/auto-approval:pause`, with a body:

```json
{
  "code": "forbidden",
  "detail": "Missing permission approvals:pause: no role in your token grants it (roles: ['cmapi-requester'])",
  "status": 403,
  "title": "forbidden",
  "type": "https://cmapi.ephico2real.com/problems/forbidden"
}
```

### 409 `grant-exists`

`POST /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/grants?dryRun=true`, with a body:

```json
{
  "code": "grant-exists",
  "detail": "payments-deployer already has ClusterRole edit through RoleBinding payments-deployer-edit",
  "grant": "payments-deployer-edit",
  "status": 409,
  "title": "grant exists",
  "type": "https://cmapi.ephico2real.com/problems/grant-exists"
}
```

### 400 `idempotency-key-required`

`POST /api/v1/clusters/CRC/namespaces`, with a body:

```json
{
  "code": "idempotency-key-required",
  "detail": "Idempotency-Key header is required on writes",
  "status": 400,
  "title": "idempotency key required",
  "type": "https://cmapi.ephico2real.com/problems/idempotency-key-required"
}
```

### 409 `idempotency-replay`

`PATCH /api/v1/clusters/CRC/namespaces/audit-dev`, with a body:

```json
{
  "code": "idempotency-replay",
  "detail": "Idempotency-Key was used for a different request",
  "requestId": "req-20261203-0015",
  "status": 409,
  "title": "idempotency replay",
  "type": "https://cmapi.ephico2real.com/problems/idempotency-replay"
}
```

### 400 `invalid-sort`

`GET /api/v1/quotas?sort=nope`:

```json
{
  "code": "invalid-sort",
  "detail": "Unknown sort nope",
  "status": 400,
  "title": "invalid sort",
  "type": "https://cmapi.ephico2real.com/problems/invalid-sort"
}
```

### 409 `invalid-transition`

`POST /api/v1/requests/req-20261203-0007:revert`:

```json
{
  "code": "invalid-transition",
  "detail": "revert is not allowed in state synced",
  "state": "synced",
  "status": 409,
  "title": "invalid transition",
  "type": "https://cmapi.ephico2real.com/problems/invalid-transition"
}
```

### 409 `namespace-exists`

`POST /api/v1/clusters/CRC/namespaces`, with a body:

```json
{
  "code": "namespace-exists",
  "detail": "payments-dev is already in Git",
  "status": 409,
  "title": "namespace exists",
  "type": "https://cmapi.ephico2real.com/problems/namespace-exists"
}
```

### 409 `namespace-not-adoptable`

`POST /api/v1/clusters/CRC/namespaces/legacy-tools:adopt?dryRun=true`, with a body:

```json
{
  "application": "legacy-tools",
  "code": "namespace-not-adoptable",
  "detail": "legacy-tools is not a candidate for adoption: The Argo CD Application legacy-tools tracks legacy-tools",
  "rule": "tracked-elsewhere",
  "state": "skipped",
  "status": 409,
  "title": "namespace not adoptable",
  "type": "https://cmapi.ephico2real.com/problems/namespace-not-adoptable"
}
```

### 422 `no-change`

`PATCH /api/v1/clusters/CRC/namespaces/payments-dev?dryRun=true`, with a body:

```json
{
  "code": "no-change",
  "detail": "The request changes nothing",
  "status": 422,
  "title": "no change",
  "type": "https://cmapi.ephico2real.com/problems/no-change"
}
```

### 422 `no-placement`

`POST /api/v1/capacity:place`, with a body:

```json
{
  "code": "no-placement",
  "detail": "No dev cluster can take 8 cores and 16Gi: every candidate was excluded",
  "excluded": [
    {
      "clusterId": "CRC",
      "detail": "region us-central, not eu-west",
      "reason": "outside-region"
    }
  ],
  "status": 422,
  "title": "no placement",
  "type": "https://cmapi.ephico2real.com/problems/no-placement"
}
```

### 404 `object-not-found`

`GET /api/v1/requests/req-00000000-0000`:

```json
{
  "code": "object-not-found",
  "detail": "No request req-00000000-0000",
  "status": 404,
  "title": "object not found",
  "type": "https://cmapi.ephico2real.com/problems/object-not-found"
}
```

### 422 `operation-template-unknown`

`POST /api/v1/operations`, with a body:

```json
{
  "code": "operation-template-unknown",
  "detail": "No operation template 'tier-rerender'; this build has ['cluster-onboard', 'rebuild-verify', 'reconcile', 'tiers-rerender']",
  "status": 422,
  "templates": [
    "cluster-onboard",
    "rebuild-verify",
    "reconcile",
    "tiers-rerender"
  ],
  "title": "operation template unknown",
  "type": "https://cmapi.ephico2real.com/problems/operation-template-unknown"
}
```

### 422 `placement-mismatch`

`POST /api/v1/clusters/CRC/namespaces?dryRun=true`, with a body:

```json
{
  "code": "placement-mismatch",
  "detail": "Placement pl-20261203-1a25eeac was made for another target: the placement's team is 'billing', the create's 'payments'",
  "status": 422,
  "title": "placement mismatch",
  "type": "https://cmapi.ephico2real.com/problems/placement-mismatch"
}
```

### 422 `placement-not-found`

`POST /api/v1/clusters/CRC/namespaces?dryRun=true`, with a body:

```json
{
  "code": "placement-not-found",
  "detail": "No active placement pl-20260101-00000000: it expired, was used by another create, or never existed. Place again.",
  "status": 422,
  "title": "placement not found",
  "type": "https://cmapi.ephico2real.com/problems/placement-not-found"
}
```

### 422 `policy-violation`

`POST /api/v1/clusters/CRC/namespaces?dryRun=true`, with a body:

```json
{
  "code": "policy-violation",
  "detail": "Metadata refused",
  "errors": [
    {
      "code": "invalid_value",
      "detail": "must match ^[a-z0-9-]{2,40}$",
      "key": "cmapi.net/team",
      "kind": "label"
    },
    {
      "code": "missing_required_key",
      "detail": "an address in ['ephico2real.com']",
      "key": "cmapi.net/team-dl",
      "kind": "annotation"
    }
  ],
  "findings": [],
  "status": 422,
  "title": "policy violation",
  "type": "https://cmapi.ephico2real.com/problems/policy-violation"
}
```

### 412 `precondition-failed`

`PATCH /api/v1/clusters/CRC/namespaces/payments-dev`, with a body:

```json
{
  "code": "precondition-failed",
  "detail": "The namespace changed in Git since you read it",
  "etag": "5a2e1a93d5f77525",
  "status": 412,
  "title": "precondition failed",
  "type": "https://cmapi.ephico2real.com/problems/precondition-failed"
}
```

### 428 `precondition-required`

`PATCH /api/v1/clusters/CRC/namespaces/payments-dev`, with a body:

```json
{
  "code": "precondition-required",
  "detail": "If-Match is required on a change; GET the namespace for its etag",
  "status": 428,
  "title": "precondition required",
  "type": "https://cmapi.ephico2real.com/problems/precondition-required"
}
```

### 422 `reserved-namespace`

`POST /api/v1/clusters/CRC/namespaces`, with a body:

```json
{
  "code": "reserved-namespace",
  "detail": "kube-tools is reserved (kube-*)",
  "pattern": "kube-*",
  "status": 422,
  "title": "reserved namespace",
  "type": "https://cmapi.ephico2real.com/problems/reserved-namespace"
}
```

### 422 `reserved-serviceaccount`

`POST /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts?dryRun=true`, with a body:

```json
{
  "code": "reserved-serviceaccount",
  "detail": "builder is made in every namespace by the platform; cmapi does not manage it. Choose another name",
  "status": 422,
  "title": "reserved serviceaccount",
  "type": "https://cmapi.ephico2real.com/problems/reserved-serviceaccount"
}
```

### 409 `serviceaccount-exists`

`POST /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts?dryRun=true`, with a body:

```json
{
  "code": "serviceaccount-exists",
  "detail": "payments-deployer is already a ServiceAccount of payments-dev in Git",
  "status": 409,
  "title": "serviceaccount exists",
  "type": "https://cmapi.ephico2real.com/problems/serviceaccount-exists"
}
```

### 409 `serviceaccount-exists-unmanaged`

`POST /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts?dryRun=true`, with a body:

```json
{
  "code": "serviceaccount-exists-unmanaged",
  "detail": "legacy already exists in payments-dev on CRC and cmapi does not manage it",
  "status": 409,
  "title": "serviceaccount exists unmanaged",
  "type": "https://cmapi.ephico2real.com/problems/serviceaccount-exists-unmanaged"
}
```

### 422 `serviceaccount-not-managed`

`POST /api/v1/clusters/CRC/namespaces/audit-dev/serviceaccounts/builder/tokens`, with a body:

```json
{
  "code": "serviceaccount-not-managed",
  "detail": "builder is not a ServiceAccount that cmapi manages in audit-dev: the namespace's folder in Git does not declare it",
  "status": 422,
  "title": "serviceaccount not managed",
  "type": "https://cmapi.ephico2real.com/problems/serviceaccount-not-managed"
}
```

### 422 `token-issuer-not-imported`

`POST /api/v1/clusters/CRC/namespaces/audit-dev/serviceaccounts/ci-deployer/tokens`, with a body:

```json
{
  "code": "token-issuer-not-imported",
  "detail": "No token-issuer import names CRC",
  "status": 422,
  "title": "token issuer not imported",
  "type": "https://cmapi.ephico2real.com/problems/token-issuer-not-imported"
}
```

### 401 `unauthenticated`

`GET /api/v1/me`, with no token:

```json
{
  "code": "unauthenticated",
  "detail": "Bearer token required",
  "status": 401,
  "title": "unauthenticated",
  "type": "https://cmapi.ephico2real.com/problems/unauthenticated"
}
```

### 422 `validation-failed`

`PATCH /api/v1/clusters/CRC/namespaces/payments-dev?dryRun=true`, with a body:

```json
{
  "code": "validation-failed",
  "detail": "The request is not valid: body.labels: Input should be a valid dictionary",
  "errors": [
    {
      "code": "dict_type",
      "field": "body.labels",
      "message": "Input should be a valid dictionary"
    }
  ],
  "status": 422,
  "title": "validation failed",
  "type": "https://cmapi.ephico2real.com/problems/validation-failed"
}
```

### 404 `webhook-not-configured`

`POST /api/v1/webhooks/git`, with a body, with no token:

```json
{
  "code": "webhook-not-configured",
  "detail": "This instance has no Git webhook secret, so its receiver is off; the worker polls the pull requests instead",
  "status": 404,
  "title": "webhook not configured",
  "type": "https://cmapi.ephico2real.com/problems/webhook-not-configured"
}
```

### 403 `webhook-signature-invalid`

`POST /api/v1/webhooks/git`, with a body, with no token:

```json
{
  "code": "webhook-signature-invalid",
  "detail": "X-Hub-Signature-256 is missing, or is not the HMAC-SHA256 of the body with this instance's webhook secret",
  "status": 403,
  "title": "webhook signature invalid",
  "type": "https://cmapi.ephico2real.com/problems/webhook-signature-invalid"
}
```

### 412 `precondition-failed` (Get cluster capacity by group)

`GET /api/v1/capacity`:

```json
{
  "code": "precondition-failed",
  "detail": "If-Match does not list the current ETag of this answer: read it again",
  "etag": "820822336a21963416bf247b5bf614ae",
  "status": 412,
  "title": "precondition failed",
  "type": "https://cmapi.ephico2real.com/problems/precondition-failed"
}
```

### 412 `precondition-failed` (Get namespace label and annotation rules)

`GET /api/v1/metadata-keys`:

```json
{
  "code": "precondition-failed",
  "detail": "If-Match does not list the current ETag of this answer: read it again",
  "etag": "1f774baf9bf093f8d4ebc497eb0d5b96",
  "status": 412,
  "title": "precondition failed",
  "type": "https://cmapi.ephico2real.com/problems/precondition-failed"
}
```

### 404 `cluster-not-found` (Get a namespace and its ETag)

`GET /api/v1/clusters/NOPE/namespaces/payments-dev`:

```json
{
  "code": "cluster-not-found",
  "detail": "Unknown cluster NOPE",
  "status": 404,
  "title": "cluster not found",
  "type": "https://cmapi.ephico2real.com/problems/cluster-not-found"
}
```

### 404 `object-not-found` (Get a namespace and its ETag)

`GET /api/v1/clusters/CRC/namespaces/not-there-dev`:

```json
{
  "code": "object-not-found",
  "detail": "not-there-dev is not on CRC and not in Git",
  "status": 404,
  "title": "object not found",
  "type": "https://cmapi.ephico2real.com/problems/object-not-found"
}
```

### 404 `cluster-not-found` (List managed namespaces on a cluster)

`GET /api/v1/clusters/NOPE/namespaces?q=pay`:

```json
{
  "code": "cluster-not-found",
  "detail": "Unknown cluster NOPE",
  "status": 404,
  "title": "cluster not found",
  "type": "https://cmapi.ephico2real.com/problems/cluster-not-found"
}
```

### 422 `validation-failed` (List managed namespaces on a cluster)

`GET /api/v1/clusters/CRC/namespaces?limit=0`:

```json
{
  "code": "validation-failed",
  "detail": "The request is not valid: query.limit: Input should be greater than or equal to 1",
  "errors": [
    {
      "code": "greater_than_equal",
      "field": "query.limit",
      "message": "Input should be greater than or equal to 1"
    }
  ],
  "status": 422,
  "title": "validation failed",
  "type": "https://cmapi.ephico2real.com/problems/validation-failed"
}
```

### 404 `cluster-not-found` (Change a namespace)

`PATCH /api/v1/clusters/NOPE/namespaces/payments-dev?dryRun=true`, with a body:

```json
{
  "code": "cluster-not-found",
  "detail": "Unknown cluster NOPE",
  "status": 404,
  "title": "cluster not found",
  "type": "https://cmapi.ephico2real.com/problems/cluster-not-found"
}
```

### 403 `forbidden` (Change a namespace)

`PATCH /api/v1/clusters/CRC/namespaces/payments-dev?dryRun=true`, with a body:

```json
{
  "code": "forbidden",
  "detail": "Missing permission namespaces:write: no role in your token grants it (roles: ['cmapi-approver'])",
  "status": 403,
  "title": "forbidden",
  "type": "https://cmapi.ephico2real.com/problems/forbidden"
}
```

### 400 `idempotency-key-required` (Change a namespace)

`PATCH /api/v1/clusters/CRC/namespaces/payments-dev`, with a body:

```json
{
  "code": "idempotency-key-required",
  "detail": "Idempotency-Key header is required on writes",
  "status": 400,
  "title": "idempotency key required",
  "type": "https://cmapi.ephico2real.com/problems/idempotency-key-required"
}
```

### 404 `object-not-found` (Change a namespace)

`PATCH /api/v1/clusters/CRC/namespaces/not-there-dev?dryRun=true`, with a body:

```json
{
  "code": "object-not-found",
  "detail": "not-there-dev is not managed on CRC",
  "status": 404,
  "title": "object not found",
  "type": "https://cmapi.ephico2real.com/problems/object-not-found"
}
```

### 422 `policy-violation` (Change a namespace)

`PATCH /api/v1/clusters/CRC/namespaces/payments-dev?dryRun=true`, with a body:

```json
{
  "code": "policy-violation",
  "detail": "Metadata refused",
  "errors": [
    {
      "code": "reserved_key",
      "key": "cmapi.net/tier"
    },
    {
      "code": "invalid_key",
      "detail": "prefix not allowed",
      "key": "other.example/x"
    },
    {
      "code": "invalid_value",
      "detail": "must match ^[a-z0-9-]{2,40}$",
      "key": "cmapi.net/team",
      "kind": "label"
    },
    {
      "code": "missing_required_key",
      "detail": "an address in ['ephico2real.com']",
      "key": "cmapi.net/team-dl",
      "kind": "annotation"
    }
  ],
  "findings": [],
  "status": 422,
  "title": "policy violation",
  "type": "https://cmapi.ephico2real.com/problems/policy-violation"
}
```

### 401 `unauthenticated` (Change a namespace)

`PATCH /api/v1/clusters/CRC/namespaces/payments-dev?dryRun=true`, with a body, with no token:

```json
{
  "code": "unauthenticated",
  "detail": "Bearer token required",
  "status": 401,
  "title": "unauthenticated",
  "type": "https://cmapi.ephico2real.com/problems/unauthenticated"
}
```

### 409 `invalid-transition` (Cancel an operation)

`POST /api/v1/operations/op-20261203-e3846988:cancel`:

```json
{
  "code": "invalid-transition",
  "detail": "op-20261203-e3846988 ended Stopped",
  "state": "Stopped",
  "status": 409,
  "title": "invalid transition",
  "type": "https://cmapi.ephico2real.com/problems/invalid-transition"
}
```

### 400 `invalid-sort` (Export the quota list as CSV)

`GET /api/v1/quotas:export?sort=nope`:

```json
{
  "code": "invalid-sort",
  "detail": "Unknown sort nope",
  "status": 400,
  "title": "invalid sort",
  "type": "https://cmapi.ephico2real.com/problems/invalid-sort"
}
```

### 422 `policy-violation` (Grant a ServiceAccount a role)

`POST /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/grants?dryRun=true`, with a body:

```json
{
  "code": "policy-violation",
  "detail": "ClusterRole cluster-admin is not on the dev allowlist",
  "errors": [
    {
      "code": "not_allowlisted",
      "detail": "the ClusterRoles a ServiceAccount may get in dev are ['view', 'edit', 'admin']",
      "field": "name"
    }
  ],
  "status": 422,
  "title": "policy violation",
  "type": "https://cmapi.ephico2real.com/problems/policy-violation"
}
```
<!-- examples:end -->
