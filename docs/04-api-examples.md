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

### Scan a cluster's adoption candidates

`POST /api/v1/clusters/{cluster_id}/adoption:scan`

Permission: `adoption:write`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/adoption:scan -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'Content-Type: application/json' -d '{"justification": "Bring the platform'"'"'s namespaces under cmapi", "namespaces": ["xyz-rnd"]}'
```

The run sent `POST /api/v1/clusters/CRC/adoption:scan?dryRun=false` with this body:

```json
{
  "justification": "Bring the platform's namespaces under cmapi",
  "namespaces": [
    "xyz-rnd"
  ]
}
```

The answer was 202 (`application/json`):

```json
{
  "candidates": 1,
  "clusterId": "CRC",
  "dryRun": false,
  "items": [
    {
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
            "needed": 2
          }
        ],
        "rule": "dev-change",
        "selfApproval": true,
        "slots": [
          {
            "count": 2,
            "group": "approver-platform",
            "reason": "Adoption of an existing namespace; Adoption with findings"
          }
        ],
        "timeoutHours": 8
      },
      "findings": 4,
      "namespace": "xyz-rnd",
      "outcome": "requested",
      "planHash": "2616f7da3b0a8356b25dce488d6956d0af8445ad3bd4f6906226b1fcf192611f",
      "problem": null,
      "requestId": "req-20261204-0031",
      "status": "pending_approval"
    }
  ],
  "notScanned": []
}
```

`body.items[0].approval.reasons` has 3 items in the run. The first is shown.

The run sent `POST /api/v1/clusters/CRC/adoption:scan` with this body:

```json
{
  "namespaces": [
    "xyz-rnd"
  ]
}
```

The answer was 200 (`application/json`):

```json
{
  "candidates": 1,
  "clusterId": "CRC",
  "dryRun": true,
  "items": [
    {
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
            "needed": 2
          }
        ],
        "rule": "dev-change",
        "selfApproval": true,
        "slots": [
          {
            "count": 2,
            "group": "approver-platform",
            "reason": "Adoption of an existing namespace; Adoption with findings"
          }
        ],
        "timeoutHours": 8
      },
      "findings": 4,
      "namespace": "xyz-rnd",
      "outcome": "planned",
      "planHash": "2616f7da3b0a8356b25dce488d6956d0af8445ad3bd4f6906226b1fcf192611f",
      "problem": null,
      "requestId": null,
      "status": null
    }
  ],
  "notScanned": []
}
```

`body.items[0].approval.reasons` has 3 items in the run. The first is shown.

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
  "baseSha": "5695fae84c49cfd850f6a113576c301a387371e1",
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
  "createdAt": "2026-12-04T19:44:04.760649Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:44:04.793732Z",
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
    "events": "/api/v1/requests/req-20261204-0022/events",
    "self": "/api/v1/requests/req-20261204-0022"
  },
  "mergeSha": null,
  "namespace": "abc-rnd",
  "planHash": "45d0538ad5f9f2d1d16e0ed59dafb2d63499b215c54639ca3e05bf22f2dc8312",
  "plugin": "adoption",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0022",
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
  "updatedAt": "2026-12-04T19:44:04.635872Z"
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

### Get a namespace's expiry and its ETag

`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/expiration -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces/sprint-dev/expiration`.

The answer was 200 (`application/json`, `etag: "c78acd415b55c909"`):

```json
{
  "actions": [
    "extend"
  ],
  "clusterId": "CRC",
  "created": "2026-12-04",
  "daysLeft": 20,
  "enabled": true,
  "env": "dev",
  "etag": "c78acd415b55c909",
  "expiresAt": "2026-12-24",
  "graceEnds": "2026-12-31",
  "lifetimeDays": 20,
  "liveExpiresAt": "2026-12-24",
  "namespace": "sprint-dev",
  "notices": [],
  "openRequest": null,
  "rules": {
    "graceDays": 7,
    "maxExtensionDays": 30,
    "maxLifetimeDays": 180,
    "notifyDaysBefore": [
      14
    ]
  },
  "state": "active",
  "team": "payments",
  "today": "2026-12-04"
}
```

`body.actions` has 2 items in the run. The first is shown.
`body.rules.notifyDaysBefore` has 3 items in the run. The first is shown.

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
      "created": "2026-12-04",
      "daysLeft": 21,
      "env": "dev",
      "expiresAt": "2026-12-25",
      "graceEnds": "2027-01-01",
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
  "today": "2026-12-04"
}
```

`body.items` has 3 items in the run. The first is shown.
`body.items[0].actions` has 2 items in the run. The first is shown.
`body.rules.dev.notifyDaysBefore` has 3 items in the run. The first is shown.

Read labels and annotations on namespaces and ServiceAccounts, compare their cluster and Git values, and update them through a change request.

### Get a namespace's labels and annotations and its ETag

`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/metadata`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/metadata -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces/payments-dev/metadata`.

The answer was 200 (`application/json`, `etag: "1f22c51c10ec60e5"`):

```json
{
  "annotations": {
    "argocd.argoproj.io/sync-options": {
      "git": "Prune=confirm,ServerSideApply=true",
      "owner": "reserved",
      "value": "Prune=confirm,ServerSideApply=true"
    },
    "cmapi.net/instance": {
      "git": "nonprod",
      "owner": "system",
      "value": "nonprod"
    },
    "cmapi.net/request-id": {
      "git": "req-20261204-0002",
      "owner": "system",
      "value": "req-20261204-0002"
    },
    "cmapi.net/requested-by": {
      "git": "ola@ephico2real.com",
      "owner": "system",
      "value": "ola@ephico2real.com"
    },
    "cmapi.net/team-dl": {
      "git": "payments-team@ephico2real.com",
      "owner": "governed",
      "value": "payments-team@ephico2real.com"
    },
    "cmapi.net/token-serviceaccounts": {
      "git": "",
      "owner": "system",
      "value": ""
    }
  },
  "clusterId": "CRC",
  "etag": "1f22c51c10ec60e5",
  "labels": {
    "cmapi.net/cluster-id": {
      "git": "CRC",
      "owner": "system",
      "value": "CRC"
    },
    "cmapi.net/cost-center": {
      "git": "cc-4410",
      "owner": "governed",
      "value": "cc-4410"
    },
    "cmapi.net/env": {
      "git": "dev",
      "owner": "system",
      "value": "dev"
    },
    "cmapi.net/managed": {
      "git": "true",
      "owner": "system",
      "value": "true"
    },
    "cmapi.net/requested-by-user": {
      "git": "ola",
      "owner": "system",
      "value": "ola"
    },
    "cmapi.net/team": {
      "git": "payments",
      "owner": "governed",
      "value": "payments"
    },
    "cmapi.net/tier": {
      "git": "large",
      "owner": "system",
      "value": "large"
    }
  },
  "liveFresh": true,
  "namespace": "payments-dev",
  "openRequest": null
}
```

### Change some of a namespace's labels and annotations

`PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}/metadata`

Permission: `namespaces:write`.

```bash
curl -X PATCH https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/metadata -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"' -H 'Content-Type: application/json' -d '{"justification": "Name the component", "labels": {"app.ephico2real.com/component": "api"}}'
```

The run sent `PATCH /api/v1/clusters/CRC/namespaces/payments-dev/metadata` with this body:

```json
{
  "justification": "Name the component",
  "labels": {
    "app.ephico2real.com/component": "api"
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
  "baseSha": "9bfc9c321c7dc44087f73b194925a07259a7329e",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:44.487193Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:44.639532Z",
      "by": "ola",
      "event": "plan_auto_approved",
      "note": "auto:team-metadata",
      "status": "approved"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": "Name the component",
  "links": {
    "events": "/api/v1/requests/req-20261204-0007/events",
    "self": "/api/v1/requests/req-20261204-0007"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "a9fdb1b2591c1b279263b841abc221ced17ada00ae44a8a337aa1ac46da14143",
  "plugin": "metadata",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0007",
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
  "updatedAt": "2026-12-04T19:43:44.481775Z"
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.

The run sent `PATCH /api/v1/clusters/CRC/namespaces/payments-dev/metadata?dryRun=true` with this body:

```json
{
  "labels": {
    "app.ephico2real.com/component": "api"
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
    "bindingResource": "cpu",
    "clusterId": "CRC",
    "cpu": 0.234,
    "fresh": true,
    "memory": 0.2,
    "reserved": {
      "cpu": 0.0,
      "memory": 0
    },
    "source": "simulated",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "changed"
  },
  "etag": "d31e6b9c0db3e373",
  "files": {
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: custom\n    cmapi.net/cost-center: cc-4410\n    cmapi.net/team: payments\n    app.ephico2real.com/component: api\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: ''\n    cmapi.net/team-dl: payments-team@ephico2real.com\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": {
    "annotations": {},
    "labels": {
      "app.ephico2real.com/component": {
        "after": "api",
        "before": null,
        "source": "request"
      }
    }
  },
  "planHash": "5f9ee7d0a8e7bf4d4b286bdc8376d97688115b73e94e31df6666abe7b3d0750d",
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

### Replace a namespace's labels and annotations

`PUT /api/v1/clusters/{cluster_id}/namespaces/{ns}/metadata`

Permission: `namespaces:write`.

```bash
curl -X PUT https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/metadata -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"' -H 'Content-Type: application/json' -d '{"annotations": {"cmapi.net/team-dl": "payments-team@ephico2real.com"}, "justification": "Name the owner", "labels": {"app.ephico2real.com/component": "api", "app.ephico2real.com/owner": "payments", "cmapi.net/cost-center": "cc-4410", "cmapi.net/team": "payments"}}'
```

The run sent `PUT /api/v1/clusters/CRC/namespaces/payments-dev/metadata` with this body:

```json
{
  "annotations": {
    "cmapi.net/team-dl": "payments-team@ephico2real.com"
  },
  "justification": "Name the owner",
  "labels": {
    "app.ephico2real.com/component": "api",
    "app.ephico2real.com/owner": "payments",
    "cmapi.net/cost-center": "cc-4410",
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
  "baseSha": "9f6d4532b1a14ed879fc96820eda9cde1ee31db2",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:45.685449Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:45.776492Z",
      "by": "ola",
      "event": "plan_auto_approved",
      "note": "auto:team-metadata",
      "status": "approved"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": "Name the owner",
  "links": {
    "events": "/api/v1/requests/req-20261204-0008/events",
    "self": "/api/v1/requests/req-20261204-0008"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "b9220d49cae8f23c945d2b7d90c392f6060fed1013357cb82bb6aa6859a700ce",
  "plugin": "metadata",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0008",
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
  "updatedAt": "2026-12-04T19:43:45.619411Z"
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.

The run sent `PUT /api/v1/clusters/CRC/namespaces/payments-dev/metadata?dryRun=true` with this body:

```json
{
  "annotations": {
    "cmapi.net/team-dl": "payments-team@ephico2real.com"
  },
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
    "cpu": 0.234,
    "fresh": true,
    "memory": 0.2,
    "reserved": {
      "cpu": 0.0,
      "memory": 0
    },
    "source": "simulated",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "changed"
  },
  "etag": "d31e6b9c0db3e373",
  "files": {
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: custom\n    cmapi.net/team: payments\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: ''\n    cmapi.net/team-dl: payments-team@ephico2real.com\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": {
    "annotations": {},
    "labels": {
      "cmapi.net/cost-center": {
        "after": null,
        "before": "cc-4410",
        "source": "request"
      }
    }
  },
  "planHash": "e7dfcf5def9bb1a592380cb7372dde16fc804a37009373c093f0b28e85084662",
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

### Get a ServiceAccount's labels and annotations

`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/metadata`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/metadata -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/payments-deployer/metadata`.

The answer was 200 (`application/json`, `etag: "b70837c63bff60d6"`):

```json
{
  "annotations": {
    "cmapi.net/instance": {
      "owner": "system",
      "value": "nonprod"
    },
    "cmapi.net/request-id": {
      "owner": "system",
      "value": "req-20261204-0023"
    },
    "cmapi.net/team-dl": {
      "owner": "governed",
      "value": "payments-team@ephico2real.com"
    }
  },
  "clusterId": "CRC",
  "etag": "b70837c63bff60d6",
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
  "baseSha": "0bdf99db2e9eb5e4486a1831ab0bbaced24a531f",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:44:10.873901Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:44:10.916067Z",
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
    "events": "/api/v1/requests/req-20261204-0026/events",
    "self": "/api/v1/requests/req-20261204-0026"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "55fee02ce3beb477d7c84a800c536c1a5b940c54521e7b41bf4f4bc10963b632",
  "plugin": "metadata",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0026",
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
  "updatedAt": "2026-12-04T19:44:10.759095Z"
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
  "etag": "b70837c63bff60d6",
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
  "planHash": "508a7f7ed8c3bed7f6979df04bed11d464c55cdf8cbba8a45f84844c231cc922",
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
  "baseSha": "c34aaab474040962756b0a73810e17e6ddcf369a",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:44:11.896908Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:44:11.937047Z",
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
    "events": "/api/v1/requests/req-20261204-0027/events",
    "self": "/api/v1/requests/req-20261204-0027"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "6b197b4e7595516a764c08f435e784598d1c858292a8b5f30ebbe402f1a47792",
  "plugin": "metadata",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0027",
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
  "updatedAt": "2026-12-04T19:44:11.780318Z"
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
  "etag": "f2c562f96ca392bc",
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
  "planHash": "b3be4282b61cd3dddbe2d0d1590a09671b7169779cc9a0087944ad43952507d1",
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
        "cmapi.net/request-id": "req-20261204-0001",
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
  "createdAt": "2026-12-04T19:43:34.021631Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:34.154578Z",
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
    "events": "/api/v1/requests/req-20261204-0001/events",
    "self": "/api/v1/requests/req-20261204-0001"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "2312e16cacc384f1d2f2f1ede1d892253c776b611b35111605f39c8557efb106",
  "plugin": "namespaces",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0001",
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
  "updatedAt": "2026-12-04T19:43:33.981462Z"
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
  "baseSha": "02fd1c97e17a92087a93712bfce46a0dff67ff48",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:51.057053Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:51.092414Z",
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
    "events": "/api/v1/requests/req-20261204-0014/events",
    "self": "/api/v1/requests/req-20261204-0014"
  },
  "mergeSha": null,
  "namespace": "search-dev",
  "planHash": "c490196334dad591c3196aa59224d119861392145360aee1d428c93109235dbe",
  "plugin": "namespaces",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0014",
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
  "updatedAt": "2026-12-04T19:43:50.933977Z"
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
  "etag": "b76fd756eb96d0b9",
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

The answer was 200 (`application/json`, `etag: "60d002f0c0a0ab0f"`):

```json
{
  "annotations": {
    "argocd.argoproj.io/sync-options": "Prune=confirm,ServerSideApply=true",
    "cmapi.net/instance": "nonprod",
    "cmapi.net/request-id": "req-20261204-0001",
    "cmapi.net/requested-by": "ola@ephico2real.com",
    "cmapi.net/team-dl": "payments-team@ephico2real.com",
    "cmapi.net/token-serviceaccounts": ""
  },
  "clusterId": "CRC",
  "env": "dev",
  "etag": "60d002f0c0a0ab0f",
  "expiresAt": null,
  "git": {
    "annotations": {
      "argocd.argoproj.io/sync-options": "Prune=confirm,ServerSideApply=true",
      "cmapi.net/instance": "nonprod",
      "cmapi.net/request-id": "req-20261204-0001",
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
  "baseSha": "18e22c6cac832cbd1d874cd05a78b4513fa8c3e2",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:36.272663Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:36.361489Z",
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
    "events": "/api/v1/requests/req-20261204-0002/events",
    "self": "/api/v1/requests/req-20261204-0002"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "15babe7faf50235a279901f4c08669075b76cb232a79757c07fd3a9751868163",
  "plugin": "namespaces",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0002",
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
  "updatedAt": "2026-12-04T19:43:36.202130Z"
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
    "cpu": 0.234,
    "fresh": true,
    "memory": 0.2,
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
  "etag": "3f80245aaf435750",
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "apiVersion: v1\nkind: LimitRange\nmetadata:\n  name: payments-dev-limits-cpu\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: medium\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 44fd85f2d7cb\nspec:\n  limits:\n  - type: Container\n    defaultRequest:\n      cpu: 100m\n    default:\n      cpu: 500m\n    max:\n      cpu: '4'\n",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "apiVersion: v1\nkind: LimitRange\nmetadata:\n  name: payments-dev-limits-memory\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: medium\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 44fd85f2d7cb\nspec:\n  limits:\n  - type: Container\n    defaultRequest:\n      memory: 256Mi\n    default:\n      memory: 512Mi\n    max:\n      memory: 8Gi\n",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: medium\n    cmapi.net/team: payments\n    app.ephico2real.com/component: api\n    app.ephico2real.com/owner: payments\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: ''\n    cmapi.net/team-dl: payments-team@ephico2real.com\n    runbook.ephico2real.com/url: https://wiki.ephico2real.com/payments/runbook\n",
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
  "planHash": "6e2558ebbb2379a3619a1ee3de2a2a2e85db4dc0e355e996a42c2b5851cee428",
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
      "quota": 30000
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
  "baseSha": "5419736ebd9394d4fc058265f79e8cc2cce54ef2",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:47.949795Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:48.040764Z",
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
    "events": "/api/v1/requests/req-20261204-0010/events",
    "self": "/api/v1/requests/req-20261204-0010"
  },
  "mergeSha": null,
  "namespace": "sprint-dev",
  "planHash": "642c7adeaead8ac21515a51823297f3b70b3f1d807eaef608a47c6c87641defb",
  "plugin": "namespaces",
  "pr": null,
  "reason": "expiration:extend",
  "requestId": "req-20261204-0010",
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
  "updatedAt": "2026-12-04T19:43:47.883874Z"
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
    "cpu": 0.234,
    "fresh": true,
    "memory": 0.2,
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
  "etag": "a3a4b1e1eaff2145",
  "files": {
    "clusters/CRC/namespaces/sprint-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: sprint-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/expiry: managed\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: small\n    cmapi.net/cost-center: cc-4410\n    cmapi.net/team: payments\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/expires-at: '2027-01-07'\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: ''\n    cmapi.net/team-dl: payments-team@ephico2real.com\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": {
    "annotations": {},
    "labels": {}
  },
  "planHash": "cc0cb18c36bb3777cd509ffaedb72633d1add7a8321c7ce7f80a78009cfe646b",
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
  "baseSha": "10fcf31d1bf8dbcf61e2aef79292ee097dfcbb7a",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:56.962227Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:57.042550Z",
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
    "events": "/api/v1/requests/req-20261204-0019/events",
    "self": "/api/v1/requests/req-20261204-0019"
  },
  "mergeSha": null,
  "namespace": "sprint-dev",
  "planHash": "e24f6e672bfcab2744cbec3d70423681a2a2e61ff9e6ec922c5fba08bfbf0dfb",
  "plugin": "namespaces",
  "pr": null,
  "reason": "expiration:makePermanent",
  "requestId": "req-20261204-0019",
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
  "updatedAt": "2026-12-04T19:43:56.884949Z"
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
    "cpu": 0.234,
    "fresh": true,
    "memory": 0.2,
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
  "etag": "a3a4b1e1eaff2145",
  "files": {
    "clusters/CRC/namespaces/sprint-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: sprint-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: small\n    cmapi.net/cost-center: cc-4410\n    cmapi.net/team: payments\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: ''\n    cmapi.net/team-dl: payments-team@ephico2real.com\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": {
    "annotations": {},
    "labels": {}
  },
  "planHash": "41e201fde0416baa9f07bae4c9485ca0d820cbcfa16814b5c06b00c033d2f7d2",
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
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/expiration:set -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"' -H 'Content-Type: application/json' -d '{"justification": "A load test this sprint", "until": "2026-12-25"}'
```

The run sent `POST /api/v1/clusters/CRC/namespaces/notes-dev/expiration:set` with this body:

```json
{
  "justification": "A load test this sprint",
  "until": "2026-12-25"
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
  "baseSha": "629e64c32efe8e3c386a58b7aeaea071d19a25da",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:55.673909Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:55.755518Z",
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
    "events": "/api/v1/requests/req-20261204-0018/events",
    "self": "/api/v1/requests/req-20261204-0018"
  },
  "mergeSha": null,
  "namespace": "notes-dev",
  "planHash": "31c231d803d3c9904f83d584d58e01af503a743ddcdc2748ee598d57aa5433ef",
  "plugin": "namespaces",
  "pr": null,
  "reason": "expiration:set",
  "requestId": "req-20261204-0018",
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
  "updatedAt": "2026-12-04T19:43:55.598170Z"
}
```

The run sent `POST /api/v1/clusters/CRC/namespaces/notes-dev/expiration:set?dryRun=true` with this body:

```json
{
  "justification": "A load test this sprint",
  "until": "2026-12-25"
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
    "cpu": 0.234,
    "fresh": true,
    "memory": 0.2,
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
  "etag": "7c0a43327ba06406",
  "files": {
    "clusters/CRC/namespaces/notes-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: notes-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/expiry: managed\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: small\n    cmapi.net/cost-center: cc-4410\n    cmapi.net/team: payments\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/expires-at: '2026-12-25'\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: ''\n    cmapi.net/team-dl: payments-team@ephico2real.com\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": {
    "annotations": {},
    "labels": {}
  },
  "planHash": "2a9bd9f4e49a99c1f5e1ff0c76dcd9c31fbd0ac22d4114a9361f25a4191610e0",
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

### Get the policy bundle and its readiness

`GET /api/v1/policies`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/policies -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/policies?clusterId=CRC`.

The answer was 200 (`application/json`):

```json
{
  "clusters": [
    {
      "asOf": "2026-12-04T19:43:57.015571Z",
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
  "policies": [
    {
      "check": {
        "key": "limitRange.container.default.cpu",
        "kind": "limit",
        "rule": "max"
      },
      "clusters": [
        {
          "actions": [
            "Audit"
          ],
          "clusterId": "CRC",
          "current": true,
          "live": true,
          "ready": true
        }
      ],
      "counts": {
        "error": 0,
        "fail": 0,
        "pass": 0,
        "skip": 0,
        "warn": 0
      },
      "description": "Each LimitRange value of a managed namespace at or below the dev maximum; limits never below requests.",
      "digest": "787e7f0f36da9099308831a17835561ac0f87fe00c814e81d6bd90094aaf3e02",
      "environments": [
        "dev"
      ],
      "failing": [],
      "failingTotal": 0,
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
`body.policies[0].clusters[0].actions` has 2 items in the run. The first is shown.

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
  "from": "2026-11-27T19:43:57.158957Z",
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
      "firstAt": "2026-12-04T19:43:53.837143Z",
      "id": "rej-2",
      "lastAt": "2026-12-04T19:43:53.837143Z",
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
      "asOf": "2026-12-04T19:43:57.015571Z",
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

How a cluster's delivery stands: the Argo CD Application that delivers it, and how one managed namespace on the cluster differs from its folder in Git, both read live.

### Get how a namespace on the cluster differs from Git

`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/drift`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/drift -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces/payments-dev/drift`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "compared": "1 Namespace, 1 ResourceQuota and 2 LimitRanges match the plan, as do 1 RoleBinding",
  "differences": [
    {
      "acknowledgement": null,
      "digest": "sha256:78490bc275f5eafbc9a2e4ef65966885e7efebe57af7e1bf029773b64fb7902f",
      "exception": null,
      "field": "",
      "git": null,
      "live": "present",
      "object": "Role/reader-crc",
      "removal": false
    }
  ],
  "driftedKeys": [],
  "gitCommit": "3aa59939843f46289fe643ce5f792779c1d603f4",
  "namespace": "payments-dev",
  "openRequest": null,
  "readAt": "2026-12-04T19:44:17.476838Z",
  "state": "drift"
}
```

`body.differences` has 3 items in the run. The first is shown.

### Get how Argo CD delivers a cluster

`GET /api/v1/clusters/{cluster_id}/sync`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/sync -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/sync`.

The answer was 200 (`application/json`):

```json
{
  "applications": [],
  "clusterId": "CRC",
  "detail": "delivery mode apply: the worker applies CRC's folders, and no Argo CD Application does",
  "mode": "apply",
  "readAt": "2026-12-04T19:44:17.355550Z",
  "state": "not-applicable"
}
```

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

The OpenShift users and groups of a cluster, and each one's grants there: its bindings, directly and through its groups, and the SecurityContextConstraints it may use, read live through the cluster's read-only credential.

### List the groups of a cluster

`GET /api/v1/clusters/{cluster_id}/groups`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/groups -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/groups`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "coverage": [
    {
      "asOf": "2026-12-04T19:44:16.523967Z",
      "cacheAgeSeconds": 0.6,
      "detail": null,
      "kind": "Group",
      "state": "ok"
    }
  ],
  "items": [
    {
      "annotations": {},
      "clusterId": "CRC",
      "createdAt": "2026-12-01T10:00:00Z",
      "labels": {},
      "name": "empty",
      "namespace": null,
      "users": []
    }
  ],
  "letters": {
    "E": 1,
    "P": 1
  },
  "page": {
    "from": 1,
    "limit": 50,
    "nextCursor": null,
    "prevCursor": null,
    "to": 2,
    "total": 2
  }
}
```

`body.items` has 2 items in the run. The first is shown.

### Get one group of a cluster

`GET /api/v1/clusters/{cluster_id}/groups/{name}`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/groups/payments-admins -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/groups/payments-admins`.

The answer was 200 (`application/json`):

```json
{
  "coverage": [
    {
      "asOf": "2026-12-04T19:44:16.523967Z",
      "cacheAgeSeconds": 0.6,
      "detail": null,
      "kind": "Group",
      "state": "ok"
    }
  ],
  "group": {
    "annotations": {},
    "clusterId": "CRC",
    "createdAt": "2026-12-01T10:00:00Z",
    "labels": {},
    "name": "payments-admins",
    "namespace": null,
    "users": [
      "pdoe"
    ]
  }
}
```

`body.group.users` has 2 items in the run. The first is shown.

### List a group's grants on a cluster

`GET /api/v1/clusters/{cluster_id}/groups/{name}/bindings`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/groups/payments-admins/bindings -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/groups/payments-admins/bindings`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "coverage": [
    {
      "asOf": "2026-12-04T19:44:16.523666Z",
      "cacheAgeSeconds": 0.8,
      "detail": null,
      "kind": "RoleBinding",
      "state": "ok"
    }
  ],
  "items": [
    {
      "clusterId": "CRC",
      "kind": "SecurityContextConstraints",
      "managedBy": null,
      "name": "anyuid",
      "namespace": null,
      "path": "scc-rbac",
      "roleRef": null,
      "via": "ClusterRoleBinding//anyuid-crc"
    }
  ],
  "letters": {
    "A": 3,
    "P": 3
  },
  "page": {
    "from": 1,
    "limit": 50,
    "nextCursor": null,
    "prevCursor": null,
    "to": 6,
    "total": 6
  },
  "subject": "payments-admins"
}
```

`body.coverage` has 5 items in the run. The first is shown.
`body.items` has 6 items in the run. The first is shown.

### List the users of a cluster

`GET /api/v1/clusters/{cluster_id}/users`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/users -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/users`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "coverage": [
    {
      "asOf": "2026-12-04T19:44:16.523927Z",
      "cacheAgeSeconds": 0.4,
      "detail": null,
      "kind": "User",
      "state": "ok"
    }
  ],
  "items": [
    {
      "annotations": {},
      "clusterId": "CRC",
      "createdAt": "2026-12-01T10:00:00Z",
      "fullName": null,
      "groups": [],
      "identities": [],
      "labels": {},
      "name": "PDoe",
      "namespace": null
    }
  ],
  "letters": {
    "P": 2
  },
  "page": {
    "from": 1,
    "limit": 50,
    "nextCursor": null,
    "prevCursor": null,
    "to": 2,
    "total": 2
  }
}
```

`body.coverage` has 2 items in the run. The first is shown.
`body.items` has 2 items in the run. The first is shown.

### Get one user of a cluster

`GET /api/v1/clusters/{cluster_id}/users/{name}`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/users/pdoe -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/users/pdoe`.

The answer was 200 (`application/json`):

```json
{
  "coverage": [
    {
      "asOf": "2026-12-04T19:44:16.523927Z",
      "cacheAgeSeconds": 0.4,
      "detail": null,
      "kind": "User",
      "state": "ok"
    }
  ],
  "user": {
    "annotations": {},
    "clusterId": "CRC",
    "createdAt": "2026-12-01T10:00:00Z",
    "fullName": "Pat Doe",
    "groups": [
      "payments-admins"
    ],
    "identities": [
      "ldap:pdoe"
    ],
    "labels": {},
    "name": "pdoe",
    "namespace": null
  }
}
```

`body.coverage` has 2 items in the run. The first is shown.

### List a user's grants on a cluster

`GET /api/v1/clusters/{cluster_id}/users/{name}/bindings`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/users/pdoe/bindings -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/users/pdoe/bindings`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "coverage": [
    {
      "asOf": "2026-12-04T19:44:16.523666Z",
      "cacheAgeSeconds": 0.5,
      "detail": null,
      "kind": "RoleBinding",
      "state": "ok"
    }
  ],
  "items": [
    {
      "clusterId": "CRC",
      "kind": "SecurityContextConstraints",
      "managedBy": null,
      "name": "anyuid",
      "namespace": null,
      "path": "scc-rbac",
      "roleRef": null,
      "via": "ClusterRoleBinding//anyuid-crc"
    }
  ],
  "letters": {
    "A": 3,
    "P": 5
  },
  "page": {
    "from": 1,
    "limit": 50,
    "nextCursor": null,
    "prevCursor": null,
    "to": 8,
    "total": 8
  },
  "subject": "pdoe"
}
```

`body.coverage` has 6 items in the run. The first is shown.
`body.items` has 8 items in the run. The first is shown.

Who may do what on a cluster, as its RBAC says: its Roles and RoleBindings by namespace, its ClusterRoles and ClusterRoleBindings, and its SecurityContextConstraints, read live through the cluster's read-only credential.

### List the ClusterRoleBindings of a cluster

`GET /api/v1/clusters/{cluster_id}/clusterrolebindings`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/clusterrolebindings -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/clusterrolebindings`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "coverage": [
    {
      "asOf": "2026-12-04T19:44:16.523826Z",
      "cacheAgeSeconds": 0.2,
      "detail": null,
      "kind": "ClusterRoleBinding",
      "state": "ok"
    }
  ],
  "items": [
    {
      "annotations": {},
      "clusterId": "CRC",
      "createdAt": "2026-12-01T10:00:00Z",
      "exception": null,
      "findings": [],
      "labels": {},
      "managedBy": null,
      "name": "anyuid-crc",
      "namespace": null,
      "roleRef": {
        "apiGroup": "rbac.authorization.k8s.io",
        "kind": "ClusterRole",
        "name": "scc-anyuid-user-crc"
      },
      "subjects": [
        {
          "apiGroup": "rbac.authorization.k8s.io",
          "kind": "Group",
          "name": "payments-admins",
          "namespace": null
        }
      ]
    }
  ],
  "letters": {
    "A": 1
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

`body.items[0].subjects` has 2 items in the run. The first is shown.

### List the ClusterRoles of a cluster

`GET /api/v1/clusters/{cluster_id}/clusterroles`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/clusterroles -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/clusterroles?q=admin`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "coverage": [
    {
      "asOf": "2026-12-04T19:44:16.523785Z",
      "cacheAgeSeconds": 0.2,
      "detail": null,
      "kind": "ClusterRole",
      "state": "ok"
    }
  ],
  "items": [
    {
      "aggregated": true,
      "annotations": {},
      "clusterId": "CRC",
      "createdAt": "2026-12-01T10:00:00Z",
      "labels": {},
      "name": "admin",
      "namespace": null,
      "rules": [
        {
          "apiGroups": [
            "*"
          ],
          "nonResourceURLs": [],
          "resourceNames": [],
          "resources": [
            "*"
          ],
          "verbs": [
            "*"
          ]
        }
      ]
    }
  ],
  "letters": {
    "A": 1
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

### List the RoleBindings of a namespace

`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/rolebindings`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/rolebindings -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces/payments-dev/rolebindings`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "coverage": [
    {
      "asOf": "2026-12-04T19:44:16.523666Z",
      "cacheAgeSeconds": 0.1,
      "detail": null,
      "kind": "RoleBinding",
      "state": "ok"
    }
  ],
  "items": [
    {
      "annotations": {
        "cmapi.net/instance": "nonprod",
        "cmapi.net/request-id": "req-20261204-0001"
      },
      "clusterId": "CRC",
      "createdAt": null,
      "exception": null,
      "findings": [],
      "labels": {
        "cmapi.net/cluster-id": "CRC",
        "cmapi.net/managed": "true"
      },
      "managedBy": "cmapi",
      "name": "cmapi-issuer",
      "namespace": "payments-dev",
      "roleRef": {
        "apiGroup": "rbac.authorization.k8s.io",
        "kind": "ClusterRole",
        "name": "cmapi-issuer"
      },
      "subjects": [
        {
          "apiGroup": null,
          "kind": "ServiceAccount",
          "name": "cmapi-issuer",
          "namespace": "cmapi-system"
        }
      ]
    }
  ],
  "letters": {
    "C": 1,
    "P": 1
  },
  "page": {
    "from": 1,
    "limit": 50,
    "nextCursor": null,
    "prevCursor": null,
    "to": 2,
    "total": 2
  }
}
```

`body.items` has 2 items in the run. The first is shown.

### List the Roles of a namespace

`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/roles`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/roles -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces/payments-dev/roles`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "coverage": [
    {
      "asOf": "2026-12-04T19:44:16.523536Z",
      "cacheAgeSeconds": 0.1,
      "detail": null,
      "kind": "Role",
      "state": "ok"
    }
  ],
  "items": [
    {
      "aggregated": null,
      "annotations": {},
      "clusterId": "CRC",
      "createdAt": "2026-12-01T10:00:00Z",
      "labels": {},
      "name": "reader-crc",
      "namespace": "payments-dev",
      "rules": [
        {
          "apiGroups": [
            ""
          ],
          "nonResourceURLs": [],
          "resourceNames": [],
          "resources": [
            "pods"
          ],
          "verbs": [
            "get"
          ]
        }
      ]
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

`body.items[0].rules[0].verbs` has 2 items in the run. The first is shown.

### List the SecurityContextConstraints of a cluster

`GET /api/v1/clusters/{cluster_id}/sccs`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/sccs -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/sccs`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "coverage": [
    {
      "asOf": "2026-12-04T19:44:16.523886Z",
      "cacheAgeSeconds": 0.3,
      "detail": null,
      "kind": "SecurityContextConstraints",
      "state": "ok"
    }
  ],
  "items": [
    {
      "allowHostNetwork": false,
      "allowHostPID": false,
      "allowPrivilegeEscalation": true,
      "allowPrivilegedContainer": false,
      "allowedCapabilities": [],
      "annotations": {},
      "clusterId": "CRC",
      "createdAt": "2026-12-01T10:00:00Z",
      "groups": [
        "system:cluster-admins"
      ],
      "labels": {},
      "name": "anyuid",
      "namespace": null,
      "priority": 10,
      "readOnlyRootFilesystem": false,
      "runAsUser": "RunAsAny",
      "seLinuxContext": "MustRunAs",
      "users": [],
      "volumes": [
        "configMap"
      ]
    }
  ],
  "letters": {
    "A": 1,
    "P": 1
  },
  "page": {
    "from": 1,
    "limit": 50,
    "nextCursor": null,
    "prevCursor": null,
    "to": 2,
    "total": 2
  }
}
```

`body.items` has 2 items in the run. The first is shown.
`body.items[0].volumes` has 2 items in the run. The first is shown.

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
  "etag": "4150ea82d67f95b4",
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
  "baseSha": "928b6e6b5b6423f4d8ca3e14216985a96d65bb02",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:44:08.058228Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:44:08.093615Z",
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
    "events": "/api/v1/requests/req-20261204-0024/events",
    "self": "/api/v1/requests/req-20261204-0024"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "7d92bec473264bac270b3683b15685f259c5032e4a33b71f91a7d766e8686fbd",
  "plugin": "sa-grants",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0024",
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
  "updatedAt": "2026-12-04T19:44:07.936603Z"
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
  "etag": "9171a727d71da880",
  "files": {
    "clusters/CRC/namespaces/payments-dev/rolebindings.yaml": "apiVersion: rbac.authorization.k8s.io/v1\nkind: RoleBinding\nmetadata:\n  name: payments-deployer-admin\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\nroleRef:\n  apiGroup: rbac.authorization.k8s.io\n  kind: ClusterRole\n  name: admin\nsubjects:\n- kind: ServiceAccount\n  name: payments-deployer\n  namespace: payments-dev\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": null,
  "planHash": "ecdc38d302faf7d4b55650aa435c999d78926d6606ea0c5f8c54e72b182e1481",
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
  "baseSha": "800c57a4a94ef09d911035cb1b07e8b48ca5439f",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:44:13.747616Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:44:13.780041Z",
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
    "events": "/api/v1/requests/req-20261204-0029/events",
    "self": "/api/v1/requests/req-20261204-0029"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "294247370b7716884f9a0fbc9e2b2b66ed3b72553f96819ef8808241dee1faa5",
  "plugin": "sa-grants",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0029",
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
  "updatedAt": "2026-12-04T19:44:13.623036Z"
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
  "etag": "63c642724454a7b1",
  "files": {},
  "findings": [],
  "metadata": null,
  "metadataDiff": null,
  "planHash": "294247370b7716884f9a0fbc9e2b2b66ed3b72553f96819ef8808241dee1faa5",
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
  "expiresAt": "2026-12-04T20:44:17Z",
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
  "etag": "b70837c63bff60d6",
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
  "baseSha": "a81cfa281e662fc4c03a934eb7cd994da7df6575",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:44:09.406954Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:44:09.445642Z",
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
    "events": "/api/v1/requests/req-20261204-0025/events",
    "self": "/api/v1/requests/req-20261204-0025"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "90d6da01785252dd8fd695bdf1ca9c63cae1a97bffcf2096511c55ebe344ff63",
  "plugin": "scc-grants",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0025",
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
  "updatedAt": "2026-12-04T19:44:09.287912Z"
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
  "etag": "4150ea82d67f95b4",
  "files": {
    "clusters/CRC/namespaces/payments-dev/rolebindings.yaml": "apiVersion: rbac.authorization.k8s.io/v1\nkind: RoleBinding\nmetadata:\n  name: payments-deployer-edit\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: req-20261204-0024\nroleRef:\n  apiGroup: rbac.authorization.k8s.io\n  kind: ClusterRole\n  name: edit\nsubjects:\n- kind: ServiceAccount\n  name: payments-deployer\n  namespace: payments-dev\n---\napiVersion: rbac.authorization.k8s.io/v1\nkind: RoleBinding\nmetadata:\n  name: payments-deployer-scc-anyuid\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\nroleRef:\n  apiGroup: rbac.authorization.k8s.io\n  kind: ClusterRole\n  name: system:openshift:scc:anyuid\nsubjects:\n- kind: ServiceAccount\n  name: payments-deployer\n  namespace: payments-dev\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": null,
  "planHash": "1f3a702115aa7b83498f18cfb494e15bacc61e088922270075a1c92e52ec4878",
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
  "baseSha": "5732eaa45e720ccb894a85b86483af395cd91342",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:44:12.838430Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:44:12.872084Z",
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
    "events": "/api/v1/requests/req-20261204-0028/events",
    "self": "/api/v1/requests/req-20261204-0028"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "ee2d714411b4687a7974f40017868b3370096fe1bb7ca76d8499a6f32fb8ae58",
  "plugin": "scc-grants",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0028",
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
  "updatedAt": "2026-12-04T19:44:12.715632Z"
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
  "etag": "bde5af2578a47957",
  "files": {
    "clusters/CRC/namespaces/payments-dev/rolebindings.yaml": "apiVersion: rbac.authorization.k8s.io/v1\nkind: RoleBinding\nmetadata:\n  name: payments-deployer-edit\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: req-20261204-0024\nroleRef:\n  apiGroup: rbac.authorization.k8s.io\n  kind: ClusterRole\n  name: edit\nsubjects:\n- kind: ServiceAccount\n  name: payments-deployer\n  namespace: payments-dev\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": null,
  "planHash": "ee2d714411b4687a7974f40017868b3370096fe1bb7ca76d8499a6f32fb8ae58",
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
      "etag": "9171a727d71da880",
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
  "baseSha": "5695fae84c49cfd850f6a113576c301a387371e1",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:44:05.818391Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:44:05.863644Z",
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
    "events": "/api/v1/requests/req-20261204-0023/events",
    "self": "/api/v1/requests/req-20261204-0023"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "e645918f496c2bab0f348ef7797474f6612a4084fada0f23a0e83c293c282cfd",
  "plugin": "serviceaccounts",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0023",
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
  "updatedAt": "2026-12-04T19:44:05.705466Z"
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
  "etag": "3f80245aaf435750",
  "files": {
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: custom\n    cmapi.net/cost-center: cc-4410\n    cmapi.net/team: payments\n    app.ephico2real.com/component: api\n    app.ephico2real.com/owner: payments\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: payments-deployer\n    cmapi.net/team-dl: payments-team@ephico2real.com\n",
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
  "planHash": "101831cce26a358a3a93977babfedd8b5eadd39fcc6ba2c2c2cdc87458dc8e57",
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
  "baseSha": "1418b412cc0e3e160ecd4d522b77c62938b0dc09",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:44:14.586460Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:44:14.618748Z",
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
    "events": "/api/v1/requests/req-20261204-0030/events",
    "self": "/api/v1/requests/req-20261204-0030"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "827fa4debf8a61f24305bc94c918de933508a4417617eb5995451af5b7178cdf",
  "plugin": "serviceaccounts",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0030",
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
  "updatedAt": "2026-12-04T19:44:14.461799Z"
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
  "etag": "c323a95139dbc5ce",
  "files": {
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: custom\n    cmapi.net/cost-center: cc-4410\n    cmapi.net/team: payments\n    app.ephico2real.com/component: api\n    app.ephico2real.com/owner: payments\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: ''\n    cmapi.net/team-dl: payments-team@ephico2real.com\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": null,
  "planHash": "58d0a1f76c5d73f1080a319c36159134d52a9df03f207b3aa0aaa95248d0edc6",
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

The answer was 200 (`application/json`, `etag: "9171a727d71da880"`):

```json
{
  "annotations": {
    "cmapi.net/instance": "nonprod",
    "cmapi.net/request-id": "req-20261204-0023",
    "cmapi.net/team-dl": "payments-team@ephico2real.com"
  },
  "clusterId": "CRC",
  "etag": "9171a727d71da880",
  "git": {
    "annotations": {
      "cmapi.net/instance": "nonprod",
      "cmapi.net/request-id": "req-20261204-0023",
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

The answer was 200 (`application/json`, `etag: "342619ac234686bf7aa408400de18bb5"`):

```json
{
  "clusters": [
    {
      "asOf": "2026-12-04T19:43:00Z",
      "basis": "simulated",
      "boundBy": "cpu",
      "clusterId": "CRC",
      "cpu": {
        "allocatable": 7800,
        "commitment": 0.3594,
        "committed": 46000,
        "headroom": 82000,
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
        "commitment": 0.3594,
        "committed": 46000,
        "headroom": 82000,
        "largestPlacement": {
          "clusterId": "CRC",
          "value": 82000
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

### Get the capacity forecast by group

`GET /api/v1/capacity/forecast`

Permission: `capacity:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/capacity/forecast -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/capacity/forecast?groupBy=environment`.

The answer was 200 (`application/json`):

```json
{
  "asOf": "2026-12-04",
  "groupBy": [
    "environment"
  ],
  "groups": [
    {
      "clusterIds": [
        "CRC"
      ],
      "cpu": {
        "commitmentNow": null,
        "commitmentSlopePerDay": null,
        "daysToCritical": null,
        "daysToWarn": null,
        "requestRatioNow": null,
        "requestRatioSlopePerDay": null,
        "target": {
          "critical": 0.95,
          "warn": 0.85
        }
      },
      "historyDays": 1,
      "key": {
        "environment": "dev"
      },
      "memory": {
        "commitmentNow": null,
        "commitmentSlopePerDay": null,
        "daysToCritical": null,
        "daysToWarn": null,
        "requestRatioNow": null,
        "requestRatioSlopePerDay": null,
        "target": {
          "critical": 0.95,
          "warn": 0.85
        }
      },
      "name": "dev",
      "state": "insufficient-history"
    }
  ],
  "hiddenClusters": 0,
  "minHistoryDays": 30,
  "windowDays": 90
}
```

### Get fleet capacity history by group

`GET /api/v1/capacity/history`

Permission: `capacity:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/capacity/history -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/capacity/history?groupBy=environment&resolution=1d`.

The answer was 200 (`application/json`):

```json
{
  "from": "2026-11-27T19:44:00.573292Z",
  "groupBy": [
    "environment"
  ],
  "groups": [
    {
      "clusterIds": [
        "CRC"
      ],
      "key": {
        "environment": "dev"
      },
      "name": "dev",
      "points": [
        {
          "at": "2026-12-04T00:00:00Z",
          "coverage": 1.0,
          "cpu": {
            "allocatable": 7800,
            "coincidentPeakUpper": null,
            "commitment": 0.3594,
            "headroom": 82000,
            "limit": 128000,
            "quotaCommitted": 46000,
            "requested": null,
            "unit": "millicores",
            "usedAvg": null,
            "utilisation": null
          },
          "excluded": [],
          "included": 1,
          "matching": 1,
          "memory": {
            "allocatable": 20493357056,
            "coincidentPeakUpper": null,
            "commitment": 0.3,
            "headroom": 240518168576,
            "limit": 343597383680,
            "quotaCommitted": 103079215104,
            "requested": null,
            "unit": "bytes",
            "usedAvg": null,
            "utilisation": null
          }
        }
      ]
    }
  ],
  "hiddenClusters": 0,
  "resolution": "1d",
  "to": "2026-12-04T19:44:00.573292Z"
}
```

### List the stored rebalance reports or placement backtests

`GET /api/v1/capacity/reports`

Permission: `reports:read`.

```bash
curl -X GET 'https://cmapi-nonprod.ephico2real.com/api/v1/capacity/reports?kind=placement-backtest' -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/capacity/reports?kind=placement-backtest&limit=1`.

The answer was 200 (`application/json`):

```json
{
  "items": [
    {
      "body": {
        "from": "2026-11-04",
        "notReplayed": [
          "usageHeadroom"
        ],
        "placements": [
          {
            "betterScored": null,
            "breached": null,
            "breaches": [],
            "chosenExcluded": null,
            "clusterId": "CRC",
            "environment": "dev",
            "observations": 0,
            "placedAt": "2026-12-04T19:43:58.159891+00:00",
            "placementId": "pl-20261204-c3a2233f",
            "replayedFirst": "CRC",
            "team": "billing"
          }
        ],
        "to": "2026-12-04"
      },
      "createdAt": "2026-12-04T19:44:00.875794Z",
      "periodEnd": "2026-12-04",
      "periodStart": "2026-11-04",
      "summary": {
        "betterScored": 0,
        "breachRows": 0,
        "breaches": 0,
        "hiddenRows": 0,
        "met": null,
        "placements": 1,
        "target": 0,
        "unknown": 1,
        "windowDays": 30
      }
    }
  ],
  "kind": "placement-backtest"
}
```

`body.items[0].body.notReplayed` has 3 items in the run. The first is shown.

### Check whether a size fits a cluster

`POST /api/v1/capacity:check`

Permission: `capacity:read`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/capacity:check -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"clusterId": "CRC", "tier": "medium"}'
```

The run sent `POST /api/v1/capacity:check` with this body:

```json
{
  "clusterId": "CRC",
  "tier": "medium"
}
```

The answer was 200 (`application/json`):

```json
{
  "asked": {
    "cpu": 16000,
    "memory": 34359738368
  },
  "bindingResource": "cpu",
  "clusterId": "CRC",
  "commitment": {
    "cpu": 0.547,
    "memory": 0.45
  },
  "environment": "dev",
  "fresh": true,
  "namespace": null,
  "reason": null,
  "reserved": {
    "cpu": 8000,
    "memory": 17179869184
  },
  "source": "simulated",
  "status": "fits"
}
```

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
  "asOf": "2026-12-04T19:43:58Z",
  "clusterId": "CRC",
  "excluded": [],
  "expiresAt": "2026-12-04T19:58:58.159891Z",
  "placementId": "pl-20261204-c3a2233f",
  "ranked": [
    {
      "basis": "simulated",
      "boundBy": "cpu",
      "clusterId": "CRC",
      "cpu": {
        "quotaHeadroomAfter": 74000,
        "quotaHeadroomBefore": 82000,
        "unit": "millicores",
        "usageP95": null,
        "zoneFailureHeadroomAfter": null
      },
      "factors": {
        "balance": 0.4375,
        "quotaHeadroom": 0.5781,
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
      "score": 30,
      "snapshotAt": "2026-12-04T19:30:00Z"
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
  "asOf": "2026-12-04T19:43:57Z",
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
        "quotaHeadroomAfter": 74000,
        "quotaHeadroomBefore": 82000,
        "unit": "millicores",
        "usageP95": null,
        "zoneFailureHeadroomAfter": null
      },
      "factors": {
        "balance": 0.4375,
        "quotaHeadroom": 0.5781,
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
      "score": 40,
      "snapshotAt": "2026-12-04T19:30:00Z"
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

### List a cluster's namespaces by usage verdict

`GET /api/v1/clusters/{cluster_id}/analysis/namespaces`

Permission: `capacity:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/analysis/namespaces -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/analysis/namespaces?kind=waste&limit=25`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "counts": {
    "info": 0,
    "ok": 0,
    "risk": 0,
    "waste": 1
  },
  "day": "2026-12-04",
  "items": [
    {
      "clusterId": "CRC",
      "freedCpu": 15000,
      "kind": "waste",
      "name": "payments-dev",
      "reason": "Pods request 4.00 cores of CPU and use 0.30 cores at p95 over 14 days: 8%, below dev's floor of 20%. Pods request 6.0 GiB of memory and use 1.0 GiB at p95 over 14 days: 17%, below dev's floor of 20%.",
      "recommendationId": "117e9b7a-ef42-4534-a958-35891a47b3d5",
      "resources": [
        "cpu"
      ],
      "team": "payments",
      "verdict": "requests-oversized",
      "verdicts": [
        "requests-oversized"
      ]
    }
  ],
  "page": {
    "from": 1,
    "limit": 25,
    "nextCursor": null,
    "prevCursor": null,
    "to": 1,
    "total": 1
  },
  "reason": null,
  "shadowUntil": null,
  "state": "ok",
  "sweepStatus": "complete"
}
```

`body.items[0].resources` has 2 items in the run. The first is shown.

### List a cluster's rightsizing recommendations

`GET /api/v1/clusters/{cluster_id}/analysis/recommendations`

Permission: `capacity:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/analysis/recommendations -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/analysis/recommendations?state=open`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "items": [
    {
      "adviceOnly": false,
      "clusterId": "CRC",
      "createdOn": "2026-12-04",
      "current": {
        "cpu": {
          "quota": 30000,
          "requested": 4000
        },
        "memory": {
          "quota": 68719476736,
          "requested": 6442450944
        },
        "pods": "220"
      },
      "direction": "decrease",
      "dismissedReason": null,
      "dismissedUntil": null,
      "environment": "dev",
      "evidence": {
        "coverage": 1.0,
        "environment": "dev",
        "evaluatedAt": "2026-12-04T19:43:59.269726+00:00",
        "figures": {
          "cpu": {
            "mean": 0.3,
            "p95": 0.3,
            "peak": 0.5
          },
          "memory": {
            "mean": 1073741824.0,
            "p95": 1073741824.0,
            "peak": 1610612736.0
          }
        },
        "guardrails": [
          "cpu: the decrease is capped at 50% of 30 cores for this step"
        ],
        "headroomFactor": 1.1,
        "method": "CPU requests: p95 \u00d7 headroom, up to 0.25 cores; memory requests: peak \u00d7 headroom, up to 256 MiB; quota: the larger of those and the requests now \u00d7 buffer, up to whole cores and GiB",
        "quotaBuffer": 1.1,
        "verdicts": [
          {
            "kind": "waste",
            "reason": "Pods request 4.00 cores of CPU and use 0.30 cores at p95 over 14 days: 8%, below dev's floor of 20%.",
            "resource": "cpu",
            "verdict": "requests-oversized"
          }
        ],
        "window": "14d"
      },
      "expiresOn": "2026-12-18",
      "freed": {
        "cpu": {
          "nodes": 3500,
          "quota": 15000
        },
        "memory": {
          "nodes": 4563402752,
          "quota": 34359738368
        }
      },
      "id": "117e9b7a-ef42-4534-a958-35891a47b3d5",
      "namespace": "payments-dev",
      "notifiedOn": null,
      "optedIn": false,
      "proposed": {
        "cpu": {
          "quota": 15000,
          "requests": 500
        },
        "memory": {
          "quota": 34359738368,
          "requests": 1879048192
        },
        "quota": {
          "pods": "220",
          "requests.cpu": "15",
          "requests.memory": "32Gi"
        },
        "tier": null
      },
      "requestId": null,
      "state": "open",
      "stateAt": "2026-12-04T19:43:59.326659Z",
      "stateBy": null,
      "workloads": null
    }
  ],
  "shadowUntil": null
}
```

`body.items[0].evidence.guardrails` has 2 items in the run. The first is shown.
`body.items[0].evidence.verdicts` has 2 items in the run. The first is shown.

### Run a cluster's usage sweep now

`POST /api/v1/clusters/{cluster_id}/analysis/sweeps:run`

Permission: `operations:run`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/analysis/sweeps:run -H "Authorization: Bearer $TOKEN"
```

The run sent `POST /api/v1/clusters/CRC/analysis/sweeps:run`.

The answer was 202 (`application/json`):

```json
{
  "clusterId": "CRC",
  "queued": true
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
        "quotaCommitted": 46000,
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
    "takenAt": "2026-12-04T19:30:00Z"
  },
  "staleAfterSeconds": 3600
}
```

### Get a cluster's capacity history

`GET /api/v1/clusters/{cluster_id}/capacity/history`

Permission: `capacity:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/capacity/history -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/capacity/history?scope=cluster&resolution=1h`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "env": "dev",
  "from": "2026-11-27T19:44:00.485168Z",
  "intervalSeconds": 1800,
  "points": [
    {
      "at": "2026-12-04T19:00:00Z",
      "complete": false,
      "cpu": {
        "allocatable": 7800,
        "capacity": 7800,
        "commitment": 0.3594,
        "limit": 128000,
        "limits": null,
        "quotaCommitted": 46000,
        "requested": null,
        "unit": "millicores",
        "usedAvg": null,
        "usedPeak": null
      },
      "detail": "1 of 2 snapshots in this bucket",
      "expected": 2,
      "memory": {
        "allocatable": 20493357056,
        "capacity": 20493357056,
        "commitment": 0.3,
        "limit": 343597383680,
        "limits": null,
        "quotaCommitted": 103079215104,
        "requested": null,
        "unit": "bytes",
        "usedAvg": null,
        "usedPeak": null
      },
      "nodes": {
        "notReady": 0,
        "schedulable": 1,
        "total": 1
      },
      "pods": {
        "allocatable": 250,
        "running": null
      },
      "samples": 1
    }
  ],
  "resolution": "1h",
  "scope": "cluster",
  "to": "2026-12-04T19:44:00.485168Z"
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

### Get a namespace's usage analysis

`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/analysis`

Permission: `capacity:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/analysis -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces/payments-dev/analysis`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "day": "2026-12-04",
  "environment": "dev",
  "headline": {
    "kind": "waste",
    "reason": "Pods request 4.00 cores of CPU and use 0.30 cores at p95 over 14 days: 8%, below dev's floor of 20%. Pods request 6.0 GiB of memory and use 1.0 GiB at p95 over 14 days: 17%, below dev's floor of 20%.",
    "resources": [
      "cpu"
    ],
    "verdict": "requests-oversized"
  },
  "namespace": "payments-dev",
  "notMeasured": [
    "workloads"
  ],
  "reason": null,
  "recommendation": {
    "adviceOnly": false,
    "clusterId": "CRC",
    "createdOn": "2026-12-04",
    "current": {
      "cpu": {
        "quota": 30000,
        "requested": 4000
      },
      "memory": {
        "quota": 68719476736,
        "requested": 6442450944
      },
      "pods": "220"
    },
    "direction": "decrease",
    "dismissedReason": null,
    "dismissedUntil": null,
    "environment": "dev",
    "evidence": {
      "coverage": 1.0,
      "environment": "dev",
      "evaluatedAt": "2026-12-04T19:43:59.269726+00:00",
      "figures": {
        "cpu": {
          "mean": 0.3,
          "p95": 0.3,
          "peak": 0.5
        },
        "memory": {
          "mean": 1073741824.0,
          "p95": 1073741824.0,
          "peak": 1610612736.0
        }
      },
      "guardrails": [
        "cpu: the decrease is capped at 50% of 30 cores for this step"
      ],
      "headroomFactor": 1.1,
      "method": "CPU requests: p95 \u00d7 headroom, up to 0.25 cores; memory requests: peak \u00d7 headroom, up to 256 MiB; quota: the larger of those and the requests now \u00d7 buffer, up to whole cores and GiB",
      "quotaBuffer": 1.1,
      "verdicts": [
        {
          "kind": "waste",
          "reason": "Pods request 4.00 cores of CPU and use 0.30 cores at p95 over 14 days: 8%, below dev's floor of 20%.",
          "resource": "cpu",
          "verdict": "requests-oversized"
        }
      ],
      "window": "14d"
    },
    "expiresOn": "2026-12-18",
    "freed": {
      "cpu": {
        "nodes": 3500,
        "quota": 15000
      },
      "memory": {
        "nodes": 4563402752,
        "quota": 34359738368
      }
    },
    "id": "117e9b7a-ef42-4534-a958-35891a47b3d5",
    "namespace": "payments-dev",
    "notifiedOn": null,
    "optedIn": false,
    "proposed": {
      "cpu": {
        "quota": 15000,
        "requests": 500
      },
      "memory": {
        "quota": 34359738368,
        "requests": 1879048192
      },
      "quota": {
        "pods": "220",
        "requests.cpu": "15",
        "requests.memory": "32Gi"
      },
      "tier": null
    },
    "requestId": null,
    "state": "open",
    "stateAt": "2026-12-04T19:43:59.326659Z",
    "stateBy": null,
    "workloads": null
  },
  "shadowUntil": null,
  "state": "ok",
  "sweepStatus": "complete",
  "team": "payments",
  "verdicts": [
    {
      "evidence": {
        "coverage": 1.0,
        "efficiency": 0.075,
        "environment": "dev",
        "mean": 0.3,
        "p95": 0.3,
        "peak": 0.5,
        "quota": 30.0,
        "requested": 4.0,
        "threshold": 0.2,
        "window": "14d"
      },
      "kind": "waste",
      "reason": "Pods request 4.00 cores of CPU and use 0.30 cores at p95 over 14 days: 8%, below dev's floor of 20%.",
      "resource": "cpu",
      "verdict": "requests-oversized"
    }
  ]
}
```

`body.headline.resources` has 2 items in the run. The first is shown.
`body.notMeasured` has 6 items in the run. The first is shown.
`body.recommendation.evidence.guardrails` has 2 items in the run. The first is shown.
`body.recommendation.evidence.verdicts` has 2 items in the run. The first is shown.
`body.verdicts` has 2 items in the run. The first is shown.

### Apply a rightsizing recommendation

`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/recommendations/{rid}:apply`

Permission: `quotas:write`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/recommendations/5b0c2f1e-8d1a-4c3e-9a77-1f2e3d4c5b6a:apply -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"' -H 'Content-Type: application/json' -d '{"justification": "Agreed with the team"}'
```

The run sent `POST /api/v1/clusters/CRC/namespaces/payments-dev/recommendations/117e9b7a-ef42-4534-a958-35891a47b3d5:apply` with this body:

```json
{
  "justification": "Agreed with the team"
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
  "baseSha": "4ba7087408c5f9d29f8c3073b92d9a0b7cc51000",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:44:18.324335Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:44:18.415302Z",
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
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": "Agreed with the team \u2014 Rightsizing recommendation 117e9b7a-ef42-4534-a958-35891a47b3d5 of 2026-12-04 (14d window, coverage 1.0): cpu requests-oversized: Pods request 4.00 cores of CPU and use 0.30 cores at p95 over 14 days: 8%, below dev's floor of 20%.; memory requests-oversized: Pods request 6.0 GiB of memory and use 1.0 GiB at p95 over 14 days: 17%, below dev's floor of 20%.. Figures: cpu p95 0.3 peak 0.5, memory p95 1073741824.0 peak 1610612736.0. Headroom factor 1.1, quota buffer 1.1. Guardrails: cpu: the decrease is capped at 50% of 30 cores for this step; memory: the decrease is capped at 50% of 64 GiB for this step.",
  "links": {
    "events": "/api/v1/requests/req-20261204-0032/events",
    "self": "/api/v1/requests/req-20261204-0032"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "bd1b65199b793b9f433021f10342b176f8b2651a70ef16f9d19340871dd9c0fe",
  "plugin": "namespaces",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0032",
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
  "updatedAt": "2026-12-04T19:44:18.258585Z"
}
```

The run sent `POST /api/v1/clusters/CRC/namespaces/payments-dev/recommendations/117e9b7a-ef42-4534-a958-35891a47b3d5:apply?dryRun=true`.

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
    "cpu": 0.422,
    "fresh": true,
    "memory": 0.35,
    "reserved": {
      "cpu": 8.0,
      "memory": 17179869184
    },
    "source": "simulated",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "changed"
  },
  "etag": "3f80245aaf435750",
  "files": {
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "apiVersion: v1\nkind: ResourceQuota\nmetadata:\n  name: payments-dev-quota\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: custom\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 77ae5f8f5ddd\nspec:\n  hard:\n    requests.cpu: '15'\n    requests.memory: 32Gi\n    pods: '220'\n    persistentvolumeclaims: '20'\n    requests.storage: 200Gi\n    services.loadbalancers: '0'\n    services.nodeports: '0'\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": {
    "annotations": {},
    "labels": {}
  },
  "planHash": "978fc574caf60b1c14e29afaa86371ce69fb821e4a3752adbb0d5b5e316df9b6",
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
    "coverage": 1.0,
    "cpu": {
      "avg7d": 300,
      "newOverPeak": 30.0,
      "newQuota": 15000,
      "now": 300,
      "p95": 300,
      "peak": 500,
      "quota": 30000
    },
    "evaluatedAt": "2026-12-04T19:44:00.238171+00:00",
    "memory": {
      "avg7d": 1073741824,
      "newOverPeak": 21.33,
      "newQuota": 34359738368,
      "now": 1073741824,
      "p95": 1073741824,
      "peak": 1610612736,
      "quota": 68719476736
    },
    "reason": null,
    "state": "ok",
    "units": {
      "cpu": "millicores",
      "memory": "bytes"
    },
    "window": "14d"
  }
}
```

### Dismiss a rightsizing recommendation

`POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/recommendations/{rid}:dismiss`

Permission: `quotas:write`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/recommendations/5b0c2f1e-8d1a-4c3e-9a77-1f2e3d4c5b6a:dismiss -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"reason": "Month-end batch needs the headroom", "until": "2027-01-03"}'
```

The run sent `POST /api/v1/clusters/CRC/namespaces/audit-dev/recommendations/06e016df-8730-42e4-9353-5ebe0d705d8c:dismiss` with this body:

```json
{
  "reason": "Month-end batch needs the headroom",
  "until": "2027-01-03"
}
```

The answer was 200 (`application/json`):

```json
{
  "adviceOnly": false,
  "clusterId": "CRC",
  "createdOn": "2026-12-04",
  "current": {
    "cpu": {
      "quota": 8000,
      "requested": 4000
    },
    "memory": {
      "quota": 17179869184,
      "requested": 6442450944
    },
    "pods": "50"
  },
  "direction": "decrease",
  "dismissedReason": "Month-end batch needs the headroom",
  "dismissedUntil": "2027-01-03",
  "environment": "dev",
  "evidence": {
    "coverage": 1.0,
    "environment": "dev",
    "evaluatedAt": "2026-12-04T19:44:19.102015+00:00",
    "figures": {
      "cpu": {
        "mean": 0.3,
        "p95": 0.3,
        "peak": 0.5
      },
      "memory": {
        "mean": 1073741824.0,
        "p95": 1073741824.0,
        "peak": 1610612736.0
      }
    },
    "guardrails": [
      "memory: the decrease is capped at 50% of 16 GiB for this step"
    ],
    "headroomFactor": 1.1,
    "method": "CPU requests: p95 \u00d7 headroom, up to 0.25 cores; memory requests: peak \u00d7 headroom, up to 256 MiB; quota: the larger of those and the requests now \u00d7 buffer, up to whole cores and GiB",
    "quotaBuffer": 1.1,
    "verdicts": [
      {
        "kind": "waste",
        "reason": "Pods request 4.00 cores of CPU and use 0.30 cores at p95 over 14 days: 8%, below dev's floor of 20%.",
        "resource": "cpu",
        "verdict": "requests-oversized"
      }
    ],
    "window": "14d"
  },
  "expiresOn": "2026-12-18",
  "freed": {
    "cpu": {
      "nodes": 3500,
      "quota": 3000
    },
    "memory": {
      "nodes": 4563402752,
      "quota": 8589934592
    }
  },
  "id": "06e016df-8730-42e4-9353-5ebe0d705d8c",
  "namespace": "audit-dev",
  "notifiedOn": null,
  "optedIn": false,
  "proposed": {
    "cpu": {
      "quota": 5000,
      "requests": 500
    },
    "memory": {
      "quota": 8589934592,
      "requests": 1879048192
    },
    "quota": {
      "pods": "50",
      "requests.cpu": "5",
      "requests.memory": "8Gi"
    },
    "tier": null
  },
  "requestId": null,
  "state": "dismissed",
  "stateAt": "2026-12-04T19:44:19.523419Z",
  "stateBy": "ola",
  "workloads": null
}
```

`body.evidence.verdicts` has 2 items in the run. The first is shown.

### Get a namespace's live usage

`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/usage`

Permission: `capacity:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/usage -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces/payments-dev/usage?window=14d`.

The answer was 200 (`application/json`):

```json
{
  "clusterId": "CRC",
  "coverage": 1.0,
  "cpu": {
    "limits": 8000,
    "mean": 300,
    "now": 300,
    "p95": 300,
    "peak": 500,
    "quota": 30000,
    "quotaUsed": 4000,
    "requested": 4000
  },
  "environment": "dev",
  "evaluatedAt": "2026-12-04T19:43:59.523798Z",
  "memory": {
    "limits": 12884901888,
    "mean": 1073741824,
    "now": 1073741824,
    "p95": 1073741824,
    "peak": 1610612736,
    "quota": 68719476736,
    "quotaUsed": 6442450944,
    "requested": 6442450944
  },
  "namespace": "payments-dev",
  "reason": null,
  "state": "ok",
  "window": "14d"
}
```

The quota of each managed namespace on every cluster of the instance: a paged list, type-ahead matches and a CSV export; and one namespace's quota and container limits, read with its ETag and changed through a change request.

### Get a namespace's container limits and its ETag

`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/limitrange`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/limitrange -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces/payments-dev/limitrange`.

The answer was 200 (`application/json`, `etag: "1f22c51c10ec60e5"`):

```json
{
  "clusterId": "CRC",
  "custom": false,
  "env": "dev",
  "etag": "1f22c51c10ec60e5",
  "limitRange": {
    "container": {
      "default": {
        "cpu": "1",
        "memory": "1Gi"
      },
      "defaultRequest": {
        "cpu": "250m",
        "memory": "512Mi"
      },
      "max": {
        "cpu": "8",
        "memory": "16Gi"
      }
    }
  },
  "limitRanges": [
    "payments-dev-limits-cpu"
  ],
  "live": {
    "fresh": true,
    "limitRange": {
      "container": {
        "default": {
          "cpu": "1",
          "memory": "1Gi"
        },
        "defaultRequest": {
          "cpu": "250m",
          "memory": "512Mi"
        },
        "max": {
          "cpu": "8",
          "memory": "16Gi"
        }
      }
    }
  },
  "namespace": "payments-dev",
  "openRequest": null,
  "overridable": [
    "limitRange.container.defaultRequest.cpu"
  ],
  "overrides": [],
  "storageLimitRange": false,
  "tier": "large",
  "tierLimitRange": {
    "container": {
      "default": {
        "cpu": "1",
        "memory": "1Gi"
      },
      "defaultRequest": {
        "cpu": "250m",
        "memory": "512Mi"
      },
      "max": {
        "cpu": "8",
        "memory": "16Gi"
      }
    }
  }
}
```

`body.limitRanges` has 2 items in the run. The first is shown.
`body.overridable` has 7 items in the run. The first is shown.

### Change some of a namespace's container limits

`PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}/limitrange`

Permission: `quotas:write`.

```bash
curl -X PATCH https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/limitrange -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"' -H 'Content-Type: application/json' -d '{"justification": "Batch jobs need 4 cores", "limitRange": {"container": {"max": {"cpu": "4"}}}}'
```

The run sent `PATCH /api/v1/clusters/CRC/namespaces/payments-dev/limitrange` with this body:

```json
{
  "justification": "Batch jobs need 4 cores",
  "limitRange": {
    "container": {
      "max": {
        "cpu": "4"
      }
    }
  }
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
        "reason": "Value beyond the tier"
      }
    ],
    "timeoutHours": 8
  },
  "baseSha": "fa9c8ab0209a11ea7ebef6842c6d8685b838e476",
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
        "key": "limitRange.container.max.cpu",
        "requested": "4",
        "tier": "2"
      }
    ]
  },
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:40.563160Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:40.647545Z",
      "by": "ola",
      "event": "plan_needs_approval",
      "note": "waiting for [('approver-platform', 1)]",
      "status": "pending_approval"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": "Batch jobs need 4 cores",
  "links": {
    "events": "/api/v1/requests/req-20261204-0005/events",
    "self": "/api/v1/requests/req-20261204-0005"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "2e0d14ff1c6d070c098d1028a302c92ac87881c4ed555ae39ec8e48713c17ce1",
  "plugin": "quotas",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0005",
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
  "updatedAt": "2026-12-04T19:43:40.485750Z"
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.

The run sent `PATCH /api/v1/clusters/CRC/namespaces/payments-dev/limitrange?dryRun=true` with this body:

```json
{
  "limitRange": {
    "container": {
      "max": {
        "cpu": "4"
      }
    }
  }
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
        "reason": "Value beyond the tier"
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
        "key": "limitRange.container.max.cpu",
        "requested": "4",
        "tier": "2"
      }
    ]
  },
  "capacity": {
    "bindingResource": "cpu",
    "clusterId": "CRC",
    "cpu": 0.234,
    "fresh": true,
    "memory": 0.2,
    "reserved": {
      "cpu": 0.0,
      "memory": 0
    },
    "source": "simulated",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "changed"
  },
  "etag": "6824a1182d683fe6",
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "apiVersion: v1\nkind: LimitRange\nmetadata:\n  name: payments-dev-limits-cpu\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: custom\n  annotations:\n    cmapi.net/beyond-tier: limitRange.container.max.cpu\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 77ae5f8f5ddd\nspec:\n  limits:\n  - type: Container\n    defaultRequest:\n      cpu: 100m\n    default:\n      cpu: 500m\n    max:\n      cpu: '4'\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": {
    "annotations": {},
    "labels": {}
  },
  "planHash": "2aa5e169643508cb84f077eabea2776dbaf883a5665a26b07169d06b99a94f43",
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

### Replace a namespace's container limits

`PUT /api/v1/clusters/{cluster_id}/namespaces/{ns}/limitrange`

Permission: `quotas:write`.

```bash
curl -X PUT https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/limitrange -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"' -H 'Content-Type: application/json' -d '{"justification": "Batch jobs need 8Gi too", "limitRange": {"container": {"max": {"cpu": "4", "memory": "8Gi"}}}}'
```

The run sent `PUT /api/v1/clusters/CRC/namespaces/payments-dev/limitrange` with this body:

```json
{
  "justification": "Batch jobs need 8Gi too",
  "limitRange": {
    "container": {
      "max": {
        "cpu": "4",
        "memory": "8Gi"
      }
    }
  }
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
        "reason": "Value beyond the tier"
      }
    ],
    "timeoutHours": 8
  },
  "baseSha": "5a2989901ef2d57c896e3fee928cf767b5de2e1a",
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
        "key": "limitRange.container.max.memory",
        "requested": "8Gi",
        "tier": "4Gi"
      }
    ]
  },
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:42.320209Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:42.399630Z",
      "by": "ola",
      "event": "plan_needs_approval",
      "note": "waiting for [('approver-platform', 1)]",
      "status": "pending_approval"
    }
  ],
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "unchanged",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": "Batch jobs need 8Gi too",
  "links": {
    "events": "/api/v1/requests/req-20261204-0006/events",
    "self": "/api/v1/requests/req-20261204-0006"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "52f64f3cc5d48144beb6924d587acfe337ed1c686e2b1818d307d9fb6d066919",
  "plugin": "quotas",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0006",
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
  "updatedAt": "2026-12-04T19:43:42.242321Z"
}
```

`body.approval.reasons` has 2 items in the run. The first is shown.

The run sent `PUT /api/v1/clusters/CRC/namespaces/payments-dev/limitrange?dryRun=true` with this body:

```json
{
  "limitRange": {
    "container": {
      "max": {
        "cpu": "4",
        "memory": "8Gi"
      }
    }
  }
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
        "reason": "Value beyond the tier"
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
        "key": "limitRange.container.max.cpu",
        "requested": "4",
        "tier": "2"
      }
    ]
  },
  "capacity": {
    "bindingResource": "cpu",
    "clusterId": "CRC",
    "cpu": 0.234,
    "fresh": true,
    "memory": 0.2,
    "reserved": {
      "cpu": 0.0,
      "memory": 0
    },
    "source": "simulated",
    "status": "fits"
  },
  "changes": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "changed"
  },
  "etag": "6824a1182d683fe6",
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "apiVersion: v1\nkind: LimitRange\nmetadata:\n  name: payments-dev-limits-cpu\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: custom\n  annotations:\n    cmapi.net/beyond-tier: limitRange.container.max.cpu\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 77ae5f8f5ddd\nspec:\n  limits:\n  - type: Container\n    defaultRequest:\n      cpu: 100m\n    default:\n      cpu: 500m\n    max:\n      cpu: '4'\n",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "apiVersion: v1\nkind: LimitRange\nmetadata:\n  name: payments-dev-limits-memory\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: custom\n  annotations:\n    cmapi.net/beyond-tier: limitRange.container.max.memory\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 77ae5f8f5ddd\nspec:\n  limits:\n  - type: Container\n    defaultRequest:\n      memory: 256Mi\n    default:\n      memory: 512Mi\n    max:\n      memory: 8Gi\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": {
    "annotations": {},
    "labels": {}
  },
  "planHash": "a0a49cd3685ee685feb88e78870e209e0aed4c0c76d60b1d8c3b39e458e18a98",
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
`body.beyondTier.keys` has 2 items in the run. The first is shown.

### Get a namespace's quota and its ETag

`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/quota`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/quota -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/namespaces/payments-dev/quota`.

The answer was 200 (`application/json`, `etag: "1f22c51c10ec60e5"`):

```json
{
  "beyondTier": [],
  "clusterId": "CRC",
  "custom": false,
  "env": "dev",
  "etag": "1f22c51c10ec60e5",
  "hard": {
    "persistentvolumeclaims": "50",
    "pods": "200",
    "requests.cpu": "32",
    "requests.memory": "64Gi",
    "requests.storage": "1Ti",
    "services.loadbalancers": "0",
    "services.nodeports": "0"
  },
  "live": {
    "fresh": true,
    "hard": {
      "persistentvolumeclaims": "50",
      "pods": "200",
      "requests.cpu": "32",
      "requests.memory": "64Gi",
      "requests.storage": "1Ti",
      "services.loadbalancers": "0",
      "services.nodeports": "0"
    },
    "used": {
      "persistentvolumeclaims": "0",
      "pods": "0",
      "requests.cpu": "0",
      "requests.memory": "0",
      "requests.storage": "0",
      "services.loadbalancers": "0",
      "services.nodeports": "0"
    }
  },
  "namespace": "payments-dev",
  "openRequest": null,
  "resourceQuota": "payments-dev-quota",
  "resourceQuotas": [
    {
      "hard": {
        "persistentvolumeclaims": "50",
        "pods": "200",
        "requests.cpu": "32",
        "requests.memory": "64Gi",
        "requests.storage": "1Ti",
        "services.loadbalancers": "0",
        "services.nodeports": "0"
      },
      "name": "payments-dev-quota",
      "scoped": false
    }
  ],
  "sizable": [
    "requests.cpu"
  ],
  "tier": "large",
  "tierHash": "86ef0ed86a2e",
  "tierOutdated": false
}
```

`body.sizable` has 3 items in the run. The first is shown.

### Change some of a namespace's quota values

`PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}/quota`

Permission: `quotas:write`.

```bash
curl -X PATCH https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/quota -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"' -H 'Content-Type: application/json' -d '{"hard": {"pods": "220"}, "justification": "More pods for the load test"}'
```

The run sent `PATCH /api/v1/clusters/CRC/namespaces/payments-dev/quota` with this body:

```json
{
  "hard": {
    "pods": "220"
  },
  "justification": "More pods for the load test"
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
  "baseSha": "ec9a0fc2def8edefd19842d179119a2a6c4a8dd3",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:38.039827Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:38.116677Z",
      "by": "ola",
      "event": "plan_auto_approved",
      "note": "none-required",
      "status": "approved"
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
  "justification": "More pods for the load test",
  "links": {
    "events": "/api/v1/requests/req-20261204-0003/events",
    "self": "/api/v1/requests/req-20261204-0003"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "c45c72491c22b68d32ebc3ef818032b92dad529163c5e589fcb13d1fc604453e",
  "plugin": "quotas",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0003",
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
  "updatedAt": "2026-12-04T19:43:37.959112Z"
}
```

The run sent `PATCH /api/v1/clusters/CRC/namespaces/payments-dev/quota?dryRun=true` with this body:

```json
{
  "hard": {
    "pods": "220"
  }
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
    "cpu": 0.25,
    "fresh": true,
    "memory": 0.2,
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
  "etag": "1f22c51c10ec60e5",
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "apiVersion: v1\nkind: LimitRange\nmetadata:\n  name: payments-dev-limits-cpu\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: custom\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 77ae5f8f5ddd\nspec:\n  limits:\n  - type: Container\n    defaultRequest:\n      cpu: 100m\n    default:\n      cpu: 500m\n    max:\n      cpu: '2'\n",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "apiVersion: v1\nkind: LimitRange\nmetadata:\n  name: payments-dev-limits-memory\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: custom\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 77ae5f8f5ddd\nspec:\n  limits:\n  - type: Container\n    defaultRequest:\n      memory: 256Mi\n    default:\n      memory: 512Mi\n    max:\n      memory: 4Gi\n",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: custom\n    cmapi.net/cost-center: cc-4410\n    cmapi.net/team: payments\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: ''\n    cmapi.net/team-dl: payments-team@ephico2real.com\n",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "apiVersion: v1\nkind: ResourceQuota\nmetadata:\n  name: payments-dev-quota\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: custom\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 77ae5f8f5ddd\nspec:\n  hard:\n    requests.cpu: '32'\n    requests.memory: 64Gi\n    pods: '220'\n    persistentvolumeclaims: '20'\n    requests.storage: 200Gi\n    services.loadbalancers: '0'\n    services.nodeports: '0'\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": {
    "annotations": {},
    "labels": {}
  },
  "planHash": "d7909110d0c6a9ec677262b7872919775e9d64be735448e34d3f502a9b06dd8c",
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
      "newQuota": 32000,
      "now": null,
      "p95": null,
      "peak": null,
      "quota": 32000
    },
    "evaluatedAt": null,
    "memory": {
      "avg7d": null,
      "newOverPeak": null,
      "newQuota": 68719476736,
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

### Replace a namespace's quota

`PUT /api/v1/clusters/{cluster_id}/namespaces/{ns}/quota`

Permission: `quotas:write`.

```bash
curl -X PUT https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/namespaces/payments-dev/quota -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10' -H 'If-Match: "3f9a1c0b7e2d4a68"' -H 'Content-Type: application/json' -d '{"hard": {"pods": "220", "requests.cpu": "30", "requests.memory": "64Gi"}, "justification": "Two cores back after the load test"}'
```

The run sent `PUT /api/v1/clusters/CRC/namespaces/payments-dev/quota` with this body:

```json
{
  "hard": {
    "pods": "220",
    "requests.cpu": "30",
    "requests.memory": "64Gi"
  },
  "justification": "Two cores back after the load test"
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
  "baseSha": "d107bd47a9ed083975663466b854c54d95357938",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:39.038962Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:39.123902Z",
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
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "changed",
    "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml": "unchanged"
  },
  "instance": "nonprod",
  "justification": "Two cores back after the load test",
  "links": {
    "events": "/api/v1/requests/req-20261204-0004/events",
    "self": "/api/v1/requests/req-20261204-0004"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "79cca1e03a71e66a9474698a7ca3cff6235d7c6e1611b28bded6564d95a78bbc",
  "plugin": "quotas",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0004",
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
  "updatedAt": "2026-12-04T19:43:38.965460Z"
}
```

The run sent `PUT /api/v1/clusters/CRC/namespaces/payments-dev/quota?dryRun=true` with this body:

```json
{
  "hard": {
    "pods": "100",
    "requests.cpu": "16",
    "requests.memory": "32Gi"
  }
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
    "cpu": 0.25,
    "fresh": true,
    "memory": 0.2,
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
  "etag": "1f22c51c10ec60e5",
  "files": {
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-cpu.yaml": "apiVersion: v1\nkind: LimitRange\nmetadata:\n  name: payments-dev-limits-cpu\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: medium\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 44fd85f2d7cb\nspec:\n  limits:\n  - type: Container\n    defaultRequest:\n      cpu: 100m\n    default:\n      cpu: 500m\n    max:\n      cpu: '4'\n",
    "clusters/CRC/namespaces/payments-dev/limitrange-payments-dev-limits-memory.yaml": "apiVersion: v1\nkind: LimitRange\nmetadata:\n  name: payments-dev-limits-memory\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: medium\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 44fd85f2d7cb\nspec:\n  limits:\n  - type: Container\n    defaultRequest:\n      memory: 256Mi\n    default:\n      memory: 512Mi\n    max:\n      memory: 8Gi\n",
    "clusters/CRC/namespaces/payments-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/env: dev\n    cmapi.net/managed: 'true'\n    cmapi.net/requested-by-user: ola\n    cmapi.net/tier: medium\n    cmapi.net/cost-center: cc-4410\n    cmapi.net/team: payments\n  annotations:\n    argocd.argoproj.io/sync-options: Prune=confirm,ServerSideApply=true\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/requested-by: ola@ephico2real.com\n    cmapi.net/token-serviceaccounts: ''\n    cmapi.net/team-dl: payments-team@ephico2real.com\n",
    "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml": "apiVersion: v1\nkind: ResourceQuota\nmetadata:\n  name: payments-dev-quota\n  namespace: payments-dev\n  labels:\n    cmapi.net/cluster-id: CRC\n    cmapi.net/managed: 'true'\n    cmapi.net/tier: medium\n  annotations:\n    cmapi.net/instance: nonprod\n    cmapi.net/request-id: (planned)\n    cmapi.net/tier-hash: 44fd85f2d7cb\nspec:\n  hard:\n    requests.cpu: '16'\n    requests.memory: 32Gi\n    pods: '100'\n    persistentvolumeclaims: '30'\n    requests.storage: 500Gi\n    services.loadbalancers: '0'\n    services.nodeports: '0'\n"
  },
  "findings": [],
  "metadata": null,
  "metadataDiff": {
    "annotations": {},
    "labels": {}
  },
  "planHash": "2f93cf47c21628c9705851194685f400bde65af931a8711e2c5c48ebf395a795",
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
      "verdictResources": [],
      "verdictShadowUntil": null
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

The tier catalog: the quota and LimitRange values that each environment offers, and the namespaces on each tier with the catalog they were rendered from.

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

### Get one tier

`GET /api/v1/tiers/{tier}`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/tiers/small -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/tiers/small?environment=dev`.

The answer was 200 (`application/json`):

```json
{
  "catalogHash": "1bc749aee0645c62",
  "environments": {
    "dev": {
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
  },
  "name": "small"
}
```

### List the namespaces on one tier

`GET /api/v1/tiers/{tier}/namespaces`

Permission: `objects:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/tiers/small/namespaces -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/tiers/small/namespaces?limit=25`.

The answer was 200 (`application/json`):

```json
{
  "facets": {
    "current": 0,
    "outdated": 0
  },
  "items": [
    {
      "clusterId": "CRC",
      "currentHash": "f192fb6ba493",
      "env": "dev",
      "name": "notes-dev",
      "openRequest": null,
      "renderedHash": null,
      "state": null,
      "team": "payments"
    }
  ],
  "letters": {
    "N": 1,
    "S": 1
  },
  "page": {
    "from": 1,
    "limit": 25,
    "nextCursor": null,
    "prevCursor": null,
    "to": 2,
    "total": 2
  }
}
```

`body.items` has 2 items in the run. The first is shown.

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
      "baseSha": "18e22c6cac832cbd1d874cd05a78b4513fa8c3e2",
      "beyondTier": null,
      "clusterId": "CRC",
      "createdAt": "2026-12-04T19:43:36.272663Z",
      "env": "dev",
      "events": [
        {
          "at": "2026-12-04T19:43:36.361489Z",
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
        "events": "/api/v1/requests/req-20261204-0002/events",
        "self": "/api/v1/requests/req-20261204-0002"
      },
      "mergeSha": null,
      "namespace": "payments-dev",
      "planHash": "15babe7faf50235a279901f4c08669075b76cb232a79757c07fd3a9751868163",
      "plugin": "namespaces",
      "pr": null,
      "reason": null,
      "requestId": "req-20261204-0002",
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
      "updatedAt": "2026-12-04T19:43:36.202130Z"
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

The run sent `GET /api/v1/requests?decidedSince=7d&limit=2`.

The answer was 200 (`application/json`):

```json
{
  "items": [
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
      "baseSha": "629e64c32efe8e3c386a58b7aeaea071d19a25da",
      "beyondTier": null,
      "clusterId": "CRC",
      "createdAt": "2026-12-04T19:43:55.673909Z",
      "env": "dev",
      "events": [
        {
          "at": "2026-12-04T19:43:55.755518Z",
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
        "events": "/api/v1/requests/req-20261204-0018/events",
        "pr": "https://git.test/pulls/16",
        "self": "/api/v1/requests/req-20261204-0018"
      },
      "mergeSha": "10fcf31d",
      "namespace": "notes-dev",
      "planHash": "31c231d803d3c9904f83d584d58e01af503a743ddcdc2748ee598d57aa5433ef",
      "plugin": "namespaces",
      "pr": {
        "branch": "cmapi/CRC/req-20261204-0018",
        "head": "10fcf31d",
        "number": 16,
        "url": "https://git.test/pulls/16"
      },
      "reason": "expiration:set",
      "requestId": "req-20261204-0018",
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
      "updatedAt": "2026-12-04T19:43:56.111361Z"
    }
  ],
  "letters": {
    "R": 16
  },
  "page": {
    "from": 1,
    "limit": 2,
    "nextCursor": "eyJrIjpbLTE3OTY0MTM0MzQuMTY4MDIxLCJyZXEtMjAyNjEyMDQtMDAxNyIsIkNSQyJdLCJkIjoibmV4dCIsImgiOiI4MzVmNWRmZTIyYTcxMTA0In1dMHOF-eqCZyE--N8",
    "prevCursor": null,
    "to": 2,
    "total": 16
  }
}
```

`body.items` has 2 items in the run. The first is shown.
`body.items[0].events` has 9 items in the run. The first is shown.

### Get a request

`GET /api/v1/requests/{request_id}`

Permission: `requests:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/requests/req-20261105-0001 -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/requests/req-20261204-0001`.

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
  "createdAt": "2026-12-04T19:43:34.021631Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:34.154578Z",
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
    "events": "/api/v1/requests/req-20261204-0001/events",
    "pr": "https://git.test/pulls/1",
    "self": "/api/v1/requests/req-20261204-0001"
  },
  "mergeSha": "18e22c6c",
  "namespace": "payments-dev",
  "planHash": "2312e16cacc384f1d2f2f1ede1d892253c776b611b35111605f39c8557efb106",
  "plugin": "namespaces",
  "pr": {
    "branch": "cmapi/CRC/req-20261204-0001",
    "head": "18e22c6c",
    "number": 1,
    "url": "https://git.test/pulls/1"
  },
  "reason": null,
  "requestId": "req-20261204-0001",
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
  "updatedAt": "2026-12-04T19:43:34.538424Z"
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

The run sent `GET /api/v1/requests/req-20261204-0001/approval-status`.

The answer was 200 (`application/json`):

```json
{
  "approved": true,
  "planHash": "2312e16cacc384f1d2f2f1ede1d892253c776b611b35111605f39c8557efb106",
  "requestId": "req-20261204-0001",
  "status": "synced"
}
```

### List a request's events

`GET /api/v1/requests/{request_id}/events`

Permission: `requests:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/requests/req-20261105-0001/events -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/requests/req-20261204-0001/events`.

The answer was 200 (`application/json`):

```json
{
  "events": [
    {
      "at": "2026-12-04T19:43:34.154578Z",
      "by": "ola",
      "event": "plan_auto_approved",
      "note": "auto:baseline-rnd-namespace",
      "status": "approved"
    }
  ],
  "requestId": "req-20261204-0001",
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

The run sent `POST /api/v1/requests/req-20261204-0002:approve` with this body:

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
        "at": "2026-12-04T19:43:36.558443Z",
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
  "baseSha": "18e22c6cac832cbd1d874cd05a78b4513fa8c3e2",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:36.272663Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:36.361489Z",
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
    "events": "/api/v1/requests/req-20261204-0002/events",
    "self": "/api/v1/requests/req-20261204-0002"
  },
  "mergeSha": null,
  "namespace": "payments-dev",
  "planHash": "15babe7faf50235a279901f4c08669075b76cb232a79757c07fd3a9751868163",
  "plugin": "namespaces",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0002",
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
  "updatedAt": "2026-12-04T19:43:36.459653Z"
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

The run sent `POST /api/v1/requests/req-20261204-0011:cancel`.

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
  "baseSha": "6db436887d761d9ef3a9c7b54cf9f176a82866c5",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:48.683566Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:48.722694Z",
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
    "events": "/api/v1/requests/req-20261204-0011/events",
    "self": "/api/v1/requests/req-20261204-0011"
  },
  "mergeSha": null,
  "namespace": "ledger-dev",
  "planHash": "89b2441d13502c3600c7cb3c990d2bdf1cd22df17c910c87a267df890e61836d",
  "plugin": "namespaces",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0011",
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
  "updatedAt": "2026-12-04T19:43:48.994857Z"
}
```

`body.events` has 2 items in the run. The first is shown.

### Reject a request

`POST /api/v1/requests/{request_id}:reject`

Permission: `requests:reject`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/requests/req-20261105-0001:reject -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"comment": "Use the medium tier"}'
```

The run sent `POST /api/v1/requests/req-20261204-0012:reject` with this body:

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
  "baseSha": "6db436887d761d9ef3a9c7b54cf9f176a82866c5",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:48.866317Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:48.900606Z",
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
    "events": "/api/v1/requests/req-20261204-0012/events",
    "self": "/api/v1/requests/req-20261204-0012"
  },
  "mergeSha": null,
  "namespace": "billing-dev",
  "planHash": "39d80d76bec50c4478632cdb49a8dc83ee15b49ce7616372daf71186920f7161",
  "plugin": "namespaces",
  "pr": null,
  "reason": null,
  "requestId": "req-20261204-0012",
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
  "updatedAt": "2026-12-04T19:43:48.877875Z"
}
```

`body.events` has 2 items in the run. The first is shown.

### Retry a failed request

`POST /api/v1/requests/{request_id}:retry`

Permission: `requests:retry`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/requests/req-20261105-0001:retry -H "Authorization: Bearer $TOKEN"
```

The run sent `POST /api/v1/requests/req-20261204-0013:retry`.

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
  "baseSha": "6db436887d761d9ef3a9c7b54cf9f176a82866c5",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:49.670252Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:49.710532Z",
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
    "events": "/api/v1/requests/req-20261204-0013/events",
    "pr": "https://git.test/pulls/11",
    "self": "/api/v1/requests/req-20261204-0013"
  },
  "mergeSha": null,
  "namespace": "search-dev",
  "planHash": "eec30ca41391874ad236b32cb88b832a26bc48fbab3535266db95033d922f6d9",
  "plugin": "namespaces",
  "pr": {
    "branch": "cmapi/CRC/req-20261204-0013",
    "head": "02fd1c97",
    "number": 11,
    "url": "https://git.test/pulls/11"
  },
  "reason": null,
  "requestId": "req-20261204-0013",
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
  "updatedAt": "2026-12-04T19:43:50.022765Z"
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

The run sent `POST /api/v1/requests/req-20261204-0015:revert`.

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
  "baseSha": "6db436887d761d9ef3a9c7b54cf9f176a82866c5",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:52.042870Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:52.086599Z",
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
    "events": "/api/v1/requests/req-20261204-0015/events",
    "pr": "https://git.test/pulls/14",
    "self": "/api/v1/requests/req-20261204-0015"
  },
  "mergeSha": "c38c1d57",
  "namespace": "orders-dev",
  "planHash": "cc4ef841d3c77fb7891cc3a3054a03be0235f4c51e11c7bf451a284481295fb0",
  "plugin": "namespaces",
  "pr": {
    "branch": "cmapi/CRC/req-20261204-0015",
    "head": "c38c1d57",
    "number": 14,
    "url": "https://git.test/pulls/14"
  },
  "reason": null,
  "requestId": "req-20261204-0015",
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
  "updatedAt": "2026-12-04T19:43:52.528338Z"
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
      "checkedAt": "2026-12-04T19:43:31.924713Z",
      "clusterId": "CRC",
      "environment": "dev",
      "findingDetails": [],
      "findings": [],
      "gitopsPath": "clusters/CRC",
      "labels": {
        "region": "us-central"
      },
      "lastProbeAt": "2026-12-04T19:43:31.924713Z",
      "secretName": "cmapi-cluster-crc",
      "serverVersion": "v1.35.6-fake",
      "status": "connected",
      "statusSince": "2026-12-04T19:43:31.924713Z",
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

### Get one cluster

`GET /api/v1/clusters/{cluster_id}`

Permission: `clusters:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC`.

The answer was 200 (`application/json`):

```json
{
  "checkedAt": "2026-12-04T19:43:33.138680Z",
  "clusterId": "CRC",
  "environment": "dev",
  "findingDetails": [],
  "findings": [],
  "gitopsPath": "clusters/CRC",
  "labels": {
    "region": "us-central"
  },
  "lastProbeAt": "2026-12-04T19:43:33.138680Z",
  "secretName": "cmapi-cluster-crc",
  "serverVersion": "v1.35.6-fake",
  "status": "connected",
  "statusSince": "2026-12-04T19:43:31.924713Z",
  "tokenExpiresAt": null,
  "trust": {
    "downgrade": false,
    "serverName": null,
    "source": "trusted"
  },
  "writes": true
}
```

### Get one cluster's health

`GET /api/v1/clusters/{cluster_id}/health`

Permission: `clusters:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/clusters/CRC/health -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/clusters/CRC/health`.

The answer was 200 (`application/json`):

```json
{
  "checkedAt": "2026-12-04T19:43:33.138680Z",
  "clusterId": "CRC",
  "findings": [],
  "healthy": true,
  "nodes": {
    "asOf": "2026-12-04T19:43:57.486718Z",
    "cordoned": 0,
    "detail": null,
    "notReady": 0,
    "state": "ok",
    "tainted": 0,
    "total": 1
  },
  "serverVersion": "v1.35.6-fake",
  "status": "connected",
  "statusSince": "2026-12-04T19:43:31.924713Z",
  "watches": [
    {
      "asOf": "2026-12-04T19:44:03.205310Z",
      "cacheAgeSeconds": 13.2,
      "detail": null,
      "kind": "Namespace",
      "state": "ok"
    }
  ]
}
```

`body.watches` has 3 items in the run. The first is shown.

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
  "checkedAt": "2026-12-04T19:43:33.138680Z",
  "clusterId": "CRC",
  "environment": "dev",
  "findingDetails": [],
  "findings": [],
  "gitopsPath": "clusters/CRC",
  "labels": {
    "region": "us-central"
  },
  "lastProbeAt": "2026-12-04T19:43:33.138680Z",
  "secretName": "cmapi-cluster-crc",
  "serverVersion": "v1.35.6-fake",
  "status": "connected",
  "statusSince": "2026-12-04T19:43:31.924713Z",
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

### Receive a notification of a cluster's Argo CD

`POST /api/v1/webhooks/argocd`

Permission: none. A valid token is necessary.

Set `CMAPI_ARGOCD_HEADER_FILE` to a mode-0600 file containing the sending cluster’s `Authorization: Bearer <token>` header.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/webhooks/argocd -H @"$CMAPI_ARGOCD_HEADER_FILE" -H 'Content-Type: application/json' -d '{"application": "cluster-configs-crc", "clusterId": "CRC", "finishedAt": "2026-12-02T10:00:00Z", "healthStatus": "Healthy", "phase": "Succeeded", "revision": "0a1b2c3d4e5f60718293a4b5c6d7e8f901234567", "syncStatus": "Synced"}'
```

The run sent `POST /api/v1/webhooks/argocd` with this body:

```json
{
  "application": "cluster-configs-crc",
  "clusterId": "CRC",
  "finishedAt": "2026-12-02T10:00:00Z",
  "healthStatus": "Healthy",
  "phase": "Succeeded",
  "revision": "0a1b2c3d4e5f60718293a4b5c6d7e8f901234567",
  "syncStatus": "Synced"
}
```

The answer was 200 (`application/json`):

```json
{
  "deliveryId": "sha256:38b957c6967ba9ed453cf59ace587a2e82f59dbec81021dc2bf7c1bd61b753e1",
  "outcome": "ignored",
  "reason": "this cluster does not use an Argo CD Application for delivery",
  "requestIds": []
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
        "cancel": "/api/v1/operations/op-20261204-2b87a1fe:cancel",
        "self": "/api/v1/operations/op-20261204-2b87a1fe"
      },
      "operationId": "op-20261204-2b87a1fe",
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
      "runName": "op-20261204-2b87a1fe",
      "startedAt": "2026-12-04T19:44:15.743975Z",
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
    "cancel": "/api/v1/operations/op-20261204-2b87a1fe:cancel",
    "self": "/api/v1/operations/op-20261204-2b87a1fe"
  },
  "operationId": "op-20261204-2b87a1fe",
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
  "runName": "op-20261204-2b87a1fe",
  "startedAt": "2026-12-04T19:44:15.743975Z",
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
      "startedAt": "2026-12-04T19:44:15.662649Z",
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

The run sent `GET /api/v1/operations/op-20261204-2b87a1fe`.

The answer was 200 (`application/json`):

```json
{
  "cancelRequestedAt": "2026-12-04T19:44:15.867286Z",
  "cancelRequestedBy": "opal",
  "engine": "builtin",
  "environments": [
    "dev"
  ],
  "finishedAt": "2026-12-04T19:44:16.005640Z",
  "links": {
    "cancel": "/api/v1/operations/op-20261204-2b87a1fe:cancel",
    "self": "/api/v1/operations/op-20261204-2b87a1fe"
  },
  "operationId": "op-20261204-2b87a1fe",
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
  "runName": "op-20261204-2b87a1fe",
  "startedAt": "2026-12-04T19:44:15.743975Z",
  "startedBy": "opal",
  "steps": [
    {
      "attempts": 0,
      "clusterId": "",
      "finishedAt": "2026-12-04T19:44:15.980782Z",
      "item": "",
      "lastError": null,
      "outputs": {
        "note": "stopped by opal"
      },
      "phase": "Stopped",
      "startedAt": "2026-12-04T19:44:15.662649Z",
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

The run sent `POST /api/v1/operations/op-20261204-2b87a1fe:cancel`.

The answer was 200 (`application/json`):

```json
{
  "cancelRequestedAt": "2026-12-04T19:44:15.867286Z",
  "cancelRequestedBy": "opal",
  "engine": "builtin",
  "environments": [
    "dev"
  ],
  "finishedAt": null,
  "links": {
    "cancel": "/api/v1/operations/op-20261204-2b87a1fe:cancel",
    "self": "/api/v1/operations/op-20261204-2b87a1fe"
  },
  "operationId": "op-20261204-2b87a1fe",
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
  "runName": "op-20261204-2b87a1fe",
  "startedAt": "2026-12-04T19:44:15.743975Z",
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
      "startedAt": "2026-12-04T19:44:15.662649Z",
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
  "setAt": "2026-12-04T19:43:49.260924+00:00",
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
  "setAt": "2026-12-04T19:43:49.220711+00:00",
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
    "18e22c6c Merge cmapi/CRC/req-20261204-0001"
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
  "absentComponents": [
    {
      "component": "worker",
      "reason": "no worker process has sampled itself in the last 90 seconds"
    }
  ],
  "components": [
    {
      "component": "api",
      "cpuCores": null,
      "cpuLimitCores": null,
      "cpuPeriods": null,
      "cpuRatio": null,
      "cpuThrottledPeriods": null,
      "cpuThrottledRatio": null,
      "cpuThrottledSeconds": null,
      "cpuUsageSeconds": null,
      "intervalSeconds": null,
      "measuredAt": 1796413415.397563,
      "memoryBytes": null,
      "memoryLimitBytes": null,
      "memoryRatio": null,
      "pod": "cmapi-api-7d9f8b6c5-x2k4q"
    }
  ],
  "database": {
    "connections": 9,
    "connectionsMax": 100,
    "oldestTransactionSeconds": 0.0,
    "poolInUse": 0,
    "poolSize": 5,
    "sizeBytes": 9395223,
    "walBytes": 83886080
  },
  "instance": "nonprod",
  "kpis": [
    {
      "group": "Delivery",
      "id": "lead-time-auto-p90",
      "name": "Lead time, auto-approved (p90)",
      "result": "on-target",
      "samples": 1,
      "source": "database: submit to synced, requests that a policy approved, synced in the window",
      "target": "under 10 min",
      "targetStatus": "proposed",
      "threshold": {
        "comparison": "below",
        "value": 600.0
      },
      "unavailableReason": null,
      "unit": "seconds",
      "value": 0.509881,
      "window": "30d"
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
  "unavailable": "a null value means not measured, never zero",
  "window": {
    "days": 30,
    "since": "2026-11-04T19:43:35.397563Z",
    "until": "2026-12-04T19:43:35.397563Z"
  }
}
```

`body.absentComponents` has 2 items in the run. The first is shown.
`body.kpis` has 21 items in the run. The first is shown.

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

`body.items` has 21 items in the run. The first is shown.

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
        "at": "2026-12-04T19:43:51.204272Z",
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
  "baseSha": "02fd1c97e17a92087a93712bfce46a0dff67ff48",
  "beyondTier": null,
  "clusterId": "CRC",
  "createdAt": "2026-12-04T19:43:51.057053Z",
  "env": "dev",
  "events": [
    {
      "at": "2026-12-04T19:43:51.092414Z",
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
    "events": "/api/v1/requests/req-20261204-0014/events",
    "pr": "https://git.test/pulls/13",
    "self": "/api/v1/requests/req-20261204-0014"
  },
  "mergeSha": "6db43688",
  "namespace": "search-dev",
  "planHash": "c490196334dad591c3196aa59224d119861392145360aee1d428c93109235dbe",
  "plugin": "namespaces",
  "pr": {
    "branch": "cmapi/CRC/req-20261204-0014",
    "head": "6db43688",
    "number": 13,
    "url": "https://git.test/pulls/13"
  },
  "reason": null,
  "requestId": "req-20261204-0014",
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
  "updatedAt": "2026-12-04T19:43:51.665872Z"
}
```

`body.events` has 11 items in the run. The first is shown.

### Reload the instance's rules

`POST /api/v1/admin/reload`

Permission: `admin:reload`.

```bash
curl -X POST https://cmapi-nonprod.ephico2real.com/api/v1/admin/reload -H "Authorization: Bearer $TOKEN"
```

The run sent `POST /api/v1/admin/reload`.

The answer was 200 (`application/json`):

```json
{
  "changed": [],
  "hashes": {
    "adoption.yaml": null,
    "analysis.yaml": "3a2d393463870e7a",
    "approval-rules.yaml": "6d6fa73f9c29e034",
    "authz-roles.yaml": "8f30167be107212c",
    "capacity.yaml": "c0b5cd429ad4169f",
    "clusters.yaml": "9d50859a3c72a102",
    "expiration.yaml": "f4d2a5545bf086ec",
    "instance.yaml": "38a4aa230660309b",
    "integrations.yaml": "89c7cf77dfb57bb7",
    "metadata-keys.yaml": "5a119a60a3de6262",
    "placement.yaml": null,
    "plugins.yaml": null,
    "tiers.yaml": "de254a0305f8a500"
  },
  "othersWithinSeconds": 30,
  "outcome": "unchanged",
  "reloadedFiles": [
    "approval-rules.yaml"
  ]
}
```

`body.reloadedFiles` has 5 items in the run. The first is shown.

Reports of the instance for the platform team: the namespaces created in a window, the quota efficiency of each namespace from the usage sweep, the namespaces that cmapi does not manage on each cluster, and the monthly KPI export.

### Get a monthly KPI export

`GET /api/v1/reports/kpis`

Permission: `reports:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/reports/kpis -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/reports/kpis`.

The answer was 200 (`application/json`):

```json
{
  "exportedAt": "2026-12-04T19:43:58.966924Z",
  "from": "2026-11-01T00:00:00Z",
  "items": [
    {
      "kpiId": "lead-time-auto-p90",
      "name": "Lead time, auto-approved (p90)",
      "samples": 0,
      "scope": "instance",
      "scopeValue": "",
      "unit": "seconds",
      "value": null
    }
  ],
  "month": "2026-11",
  "months": [
    "2026-11"
  ],
  "to": "2026-12-01T00:00:00Z"
}
```

`body.items` has 8 items in the run. The first is shown.

### List the namespaces created in a window

`GET /api/v1/reports/namespaces`

Permission: `reports:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/reports/namespaces -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/reports/namespaces?createdSince=30d&limit=2`.

The answer was 200 (`application/json`):

```json
{
  "byApproval": {
    "auto:baseline-rnd-namespace": 4
  },
  "byCluster": {
    "CRC": 4
  },
  "byEnvironment": {
    "dev": 4
  },
  "byTeam": {
    "payments": 4
  },
  "createdSince": "30d",
  "from": "2026-11-04T19:43:58.549539Z",
  "items": [
    {
      "approval": "auto:baseline-rnd-namespace",
      "clusterId": "CRC",
      "createdAt": "2026-12-04T19:43:54.383746Z",
      "environment": "dev",
      "leadTimeSeconds": 0.257117,
      "namespace": "notes-dev",
      "requestId": "req-20261204-0017",
      "requestedBy": "ola",
      "submittedAt": "2026-12-04T19:43:54.126629Z",
      "team": "payments",
      "tier": "small"
    }
  ],
  "page": {
    "from": 1,
    "limit": 2,
    "nextCursor": "eyJrIjpbLTE3OTY0MTM0MzAuMzk3ODY2LCJzZWFyY2gtZGV2IiwiQ1JDIl0sImQiOiJuZXh0IiwiaCI6IjUxOTE1MDFkM2E0ZDcyN2YifRFdlJJC3b5swTF7bQ",
    "prevCursor": null,
    "to": 2,
    "total": 4
  },
  "to": "2026-12-04T19:43:58.549539Z",
  "total": 4
}
```

`body.items` has 2 items in the run. The first is shown.

### Get the quota efficiency of each namespace

`GET /api/v1/reports/quota-efficiency`

Permission: `reports:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/reports/quota-efficiency -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/reports/quota-efficiency`.

The answer was 200 (`application/json`):

```json
{
  "byCluster": {
    "CRC": 0.3
  },
  "byEnvironment": {
    "dev": 0.3
  },
  "items": [
    {
      "clusterId": "CRC",
      "cpu": {
        "peak": 0.6,
        "quota": 2.0,
        "ratio": 0.3
      },
      "day": "2026-12-04",
      "efficiency": 0.3,
      "environment": "dev",
      "memory": {
        "peak": 1073741824.0,
        "quota": 4294967296.0,
        "ratio": 0.25
      },
      "namespace": "payments-dev"
    }
  ],
  "measured": 1,
  "median": 0.3,
  "notMeasured": 1,
  "page": {
    "from": 1,
    "limit": 50,
    "nextCursor": null,
    "prevCursor": null,
    "to": 2,
    "total": 2
  },
  "target": "over 40%"
}
```

`body.items` has 2 items in the run. The first is shown.

### List the namespaces that cmapi does not manage

`GET /api/v1/reports/unmanaged-namespaces`

Permission: `reports:read`.

```bash
curl -X GET https://cmapi-nonprod.ephico2real.com/api/v1/reports/unmanaged-namespaces -H "Authorization: Bearer $TOKEN"
```

The run sent `GET /api/v1/reports/unmanaged-namespaces`.

The answer was 200 (`application/json`):

```json
{
  "clusters": [
    {
      "clusterId": "CRC",
      "counts": {
        "candidate": 0,
        "excluded": 0,
        "managed": 4,
        "skipped": 0,
        "unlabelled": 1
      },
      "environment": "dev",
      "measured": true,
      "namespaces": [
        {
          "application": null,
          "name": "legacy-app",
          "recognised": [],
          "rule": "not-labelled",
          "state": "unlabelled"
        }
      ],
      "reason": null,
      "recognised": 0
    }
  ]
}
```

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
  "detail": "req-20261204-0021 holds audit-dev",
  "requestId": "req-20261204-0021",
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
  "requestId": "req-20261204-0021",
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

`POST /api/v1/requests/req-20261204-0013:revert`:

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
  "detail": "Placement pl-20261204-c3a2233f was made for another target: the placement's team is 'billing', the create's 'payments'",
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
  "etag": "3f80245aaf435750",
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

### 503 `read-unavailable`

`GET /api/v1/clusters/CRC/users/pdoe`:

```json
{
  "code": "read-unavailable",
  "detail": "the cluster does not serve user.openshift.io/v1: it is not OpenShift",
  "kind": "User",
  "state": "not-served",
  "status": 503,
  "title": "read unavailable",
  "type": "https://cmapi.ephico2real.com/problems/read-unavailable"
}
```

### 409 `recommendation-not-open`

`POST /api/v1/clusters/CRC/namespaces/payments-dev/recommendations/117e9b7a-ef42-4534-a958-35891a47b3d5:apply`:

```json
{
  "code": "recommendation-not-open",
  "detail": "Recommendation 117e9b7a-ef42-4534-a958-35891a47b3d5 is applied, not open",
  "status": 409,
  "title": "recommendation not open",
  "type": "https://cmapi.ephico2real.com/problems/recommendation-not-open"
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

### 404 `tier-not-found`

`GET /api/v1/tiers/xlarge`:

```json
{
  "code": "tier-not-found",
  "detail": "No tier named xlarge in the catalog: the tiers are custom, large, medium, small",
  "status": 404,
  "title": "tier not found",
  "type": "https://cmapi.ephico2real.com/problems/tier-not-found"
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

`POST /api/v1/clusters/CRC/namespaces/payments-dev/recommendations/117e9b7a-ef42-4534-a958-35891a47b3d5:dismiss`, with a body:

```json
{
  "code": "validation-failed",
  "detail": "until is after 2026-12-04 and at most 180 days away, not 2026-01-01",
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

### 401 `webhook-token-invalid`

`POST /api/v1/webhooks/argocd`, with a body:

```json
{
  "code": "webhook-token-invalid",
  "detail": "Authorization is missing, or its bearer token is not one cluster's token in Secret cmapi-argocd-webhook",
  "status": 401,
  "title": "webhook token invalid",
  "type": "https://cmapi.ephico2real.com/problems/webhook-token-invalid"
}
```

### 403 `forbidden` (Reload the instance's rules)

`POST /api/v1/admin/reload`:

```json
{
  "code": "forbidden",
  "detail": "Missing permission admin:reload: no role in your token grants it (roles: ['cmapi-requester'])",
  "status": 403,
  "title": "forbidden",
  "type": "https://cmapi.ephico2real.com/problems/forbidden"
}
```

### 400 `idempotency-key-required` (Scan a cluster's adoption candidates)

`POST /api/v1/clusters/CRC/adoption:scan?dryRun=false`, with a body:

```json
{
  "code": "idempotency-key-required",
  "detail": "Idempotency-Key header is required on writes",
  "status": 400,
  "title": "idempotency key required",
  "type": "https://cmapi.ephico2real.com/problems/idempotency-key-required"
}
```

### 412 `precondition-failed` (Get cluster capacity by group)

`GET /api/v1/capacity`:

```json
{
  "code": "precondition-failed",
  "detail": "If-Match does not list the current ETag of this answer: read it again",
  "etag": "81cfb0aab7cfee26b05c732114e1df7b",
  "status": 412,
  "title": "precondition failed",
  "type": "https://cmapi.ephico2real.com/problems/precondition-failed"
}
```

### 404 `webhook-not-configured` (Receive a notification of a cluster's Argo CD)

`POST /api/v1/webhooks/argocd`, with a body, with no token:

```json
{
  "code": "webhook-not-configured",
  "detail": "This instance has no token in Secret cmapi-argocd-webhook, so its Argo CD receiver is off; the worker polls each cluster instead",
  "status": 404,
  "title": "webhook not configured",
  "type": "https://cmapi.ephico2real.com/problems/webhook-not-configured"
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

### 404 `object-not-found` (Get one group of a cluster)

`GET /api/v1/clusters/CRC/groups/nobody`:

```json
{
  "code": "object-not-found",
  "detail": "CRC has no group nobody",
  "status": 404,
  "title": "object not found",
  "type": "https://cmapi.ephico2real.com/problems/object-not-found"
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

### 422 `validation-failed` (Change a namespace)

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

### 409 `invalid-transition` (Cancel an operation)

`POST /api/v1/operations/op-20261204-2b87a1fe:cancel`:

```json
{
  "code": "invalid-transition",
  "detail": "op-20261204-2b87a1fe ended Stopped",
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
