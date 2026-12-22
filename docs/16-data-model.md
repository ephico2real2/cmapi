# The data model of the service

This document describes each table of the cmapi database. It says only what the migrations and the code do. The column tables come from a live database at the head of the migrations, so they cannot differ from the schema.

The database is PostgreSQL through CloudNativePG, or an existing PostgreSQL server (`docs/12`). The migrations are in `cmapi/src/cmapi/core/db/migrations/versions/`, and `cmapi-migrate` applies them before each API and worker process starts. The models are in `cmapi/src/cmapi/core/db/models.py`.

## What each table holds

| Table | One row is | Written by | Read by |
|---|---|---|---|
| `change_requests` | One write to a namespace: its plan, its approval rule, its requester, its pull request and its state | The API when a write is submitted (`RequestRepo.insert`, `core/db/repo.py:217`), then the API and the worker on each state change (`RequestRepo.move`, `repo.py:250`) | The request routes, the worker jobs, the KPI report |
| `request_events` | One state change or note of a request, in order | `RequestRepo.event` and `RequestRepo.move` (`repo.py:245-250`) | `GET /api/v1/requests/{request_id}/events` |
| `approvals` | One decision of one person on one request: an approval or, since migration `0014`, a rejection (#780) | `RequestRepo.record_approval` (`repo.py:321`) and `RequestRepo.record_rejection` (`repo.py:332`) | The approval ledger (`RequestRepo.ledgers`, `repo.py:298`), which reads the approvals only, of all the requests it builds in one SELECT (`repo.py:315-318`, #851) |
| `jobs` | One unit of work for the worker, with its lease | `JobRepo.enqueue` (`repo.py:344`) | The worker: `JobRepo.claim` (`repo.py:357`) |
| `audit_events` | One recorded action: who, what and on which target | `AuditRepo.record` (`repo.py:429`) | No route reads it yet. `AuditRepo.recent` exists (`repo.py:433`) |
| `jwks_keys` | The last good signing keys of one issuer | `DbKeyStore.save` (`repo.py:470`) | `DbKeyStore.load` (`repo.py:465`), when a pod starts while Keycloak does not answer |
| `admin_switches` | One switch of the instance, for example `auto-approval`, with who set it | `SwitchRepo.set` (`repo.py:451`) | `SwitchRepo.get` (`repo.py:441`), for the admin view. Each approval decision reads the value with `SwitchRepo.value` (`repo.py:445`), in the caller's transaction when it has one |
| `approval_notifications` | One notice that a channel recorded for a request | The worker job `channel_notify` (`jobs/channel_notify.py:31`) | The same job, to send a notice only once |
| `expiration_notices` | One expiry notice for a namespace | The worker job `expire_check` (`jobs/expire_check.py:169`, `:188`, `:223`) | `jobs/expire_check.py:264`, `:273`; `plugins/expiration/router.py:103` |
| `policy_rejections` | One refusal of cmapi before Git on one UTC day, or Kyverno's warnings on a plan that became a request (#302) | `RejectionRepo.record` (`core/rejections.py`), from the namespace routes, `_submit` and the job `pr_checks`; pruned by the job `rejections_prune` | `GET /api/v1/policies/rejections` |
| `capacity_reservations` | The CPU and memory that one open request holds on its cluster until its quota is live (#62; docs/02, Placement, "Reservations") | `POST /api/v1/capacity:place` for a placement's 15-minute hold (#21, `plugins/capacity/placement.py`); `Pipeline.submit` through `SimulatedCapacity.reserve` (`core/capacity_backend.py`), under the cluster's advisory lock; `RequestRepo.move` releases a hold as the request leaves a holding state, takes it again on a `:retry` into one, and moves its expiry on at each step between | The capacity check of every plan, dry run, submit, last approval and `:retry` (`SimulatedCapacity.check`), and placement |
| `operations` | One run of an operation template on the built-in engine: its parameters, its phase, who started it, and its report once it ends (#26, migration `0013`) | `POST /api/v1/operations` (`routers/operations.py`, `start`); the scheduler of the engine (`advance`, `core/operations.py`) moves its phase and writes its report; `:cancel` records who stopped it | `GET /api/v1/operations` and `GET /api/v1/operations/{operation_id}`; the scheduler |
| `operation_steps` | One step of a run, or one item of a fan-out step: its phase, its failed attempts, its outputs (a request it opened) and its last error (#26, `0013`) | The scheduler creates and starts each row (`advance`), and the job `operation_step` records what the step did (`run_step`, `core/operations.py`) | The same, and `GET /api/v1/operations/{operation_id}` |
| `webhook_deliveries` | One delivery of the Git host's webhook, by its delivery ID, with what it did (#783); and one notification of a cluster's Argo CD Notifications, provider `argocd`, by the SHA-256 of its body, since Argo CD sends no delivery ID (#26) | `POST /api/v1/webhooks/git` (`core/webhooks.py`, `receive`), in the transaction that moves the request's waiting PR check or merge recheck to now; `POST /api/v1/webhooks/argocd` (`core/argocd_webhook.py`, `receive`), in the transaction that moves the waiting reads to now, the first request moved in `request_id`; deleted after 7 days by the job `webhook_prune` | The same routes, which find a delivery they received before and do nothing again |
| `capacity_snapshots` | One scope (the cluster, a zone or a node role) of one cluster's capacity at the end of one snapshot interval (#21; docs/02, "Stored capacity") | The worker job `capacity_snapshot` (`jobs/capacity_snapshot.py`, `capacity/snapshots.py`), every capacity.yaml `snapshotInterval`, and on `POST /api/v1/clusters/{clusterId}/capacity/snapshots:run`; it deletes the rows past 13 months | Placement (freshness, zones, the 14-day p95 of use), `GET /api/v1/clusters/{clusterId}/capacity` and `GET /api/v1/capacity` |
| `component_samples` | The last two cgroup samples of one process, a component's pod, written every 30 seconds (#147, #311, migration `0018`) | Each api and worker process, `Sampler` (`core/component_samples.py`), one upsert that moves the sample before to `previous`; a row past an hour is deleted by the next writer | `GET /api/v1/admin/kpi`: each component and its CPU rate (`components`, `core/component_samples.py`) |
| `kpi_exports` | One KPI of one calendar month (UTC) for the instance, a cluster or a team (story #27, migration `0018`) | The worker job `kpi_export` (`jobs/kpi_export.py`, `core/kpi_export.py`), once for each month, `ON CONFLICT DO NOTHING` | `GET /api/v1/reports/kpis` |
| `recommendations` | One rightsizing recommendation for one namespace: the size it has, the size it should have, what that frees, the evidence and its state (#29; docs/03, "Recommendations and rightsizing"; migration `0016`) | After each complete usage sweep, in its transaction (`recommend_cluster`, `capacity/advice.py`); `:apply` and `:dismiss` (`plugins/capacity/router.py`) and the weekly rightsizing loop (`capacity/rightsizing.py`) move it; deleted after 13 months unless open | `GET .../namespaces/{ns}/analysis`, `GET .../analysis/namespaces`, `GET .../analysis/recommendations`, the weekly loop |
| `capacity_reports` | One stored report of one kind and period: the weekly rebalance report or the 30-day placement backtest (#29, `0016`) | The worker jobs `capacity_weekly` and `placement_backtest` (`capacity/reports.py`, `ReportRepo.put`); deleted after 13 months | `GET /api/v1/capacity/reports` |
| `adoption_scans` | One adoption scan per caller and `Idempotency-Key`, with its selected candidates and saved items (migration `0017`) | `POST /api/v1/clusters/{cluster_id}/adoption:scan` | The same route reads the selection and saved items when the caller retries |

## Relations

`change_requests` is the centre. Eight tables refer to it with a foreign key on `request_id`: `request_events`, `approvals`, `jobs` (optional), `approval_notifications`, `policy_rejections` (optional), `capacity_reservations` (optional), `webhook_deliveries` (optional) and `recommendations` (optional, the request that applied it). The other tables, `capacity_snapshots` among them, have no foreign key.

```text
change_requests (request_id)
  |-- request_events.request_id          many events for one request
  |-- approvals.request_id               many decisions for one request, one for each person
  |-- jobs.request_id                    many jobs for one request; a job can have no request
  |-- approval_notifications.request_id  many notices for one request
  |-- policy_rejections.request_id       many stored findings for one request; a refusal before a request has none
  |-- capacity_reservations.request_id   the holds of one request, one active at a time; a placement's hold has none until a create claims it (#21)
  |-- webhook_deliveries.request_id      the Git webhook's deliveries about one request's pull request; a delivery about none has none (#783)

operations (operation_id)
  |-- operation_steps.operation_id       the steps of one run, one row per step or per fan-out item

audit_events, jwks_keys, admin_switches, expiration_notices: no foreign key

held in Git, not in a table (story #23), each written by a request whose request_id it carries in cmapi.net/request-id:
  ServiceAccount                  serviceaccounts.yaml
  RoleBinding, role grant         rolebindings.yaml: ClusterRole view, edit, admin (+1 approval) or a Role, in the SA's namespace only
  RoleBinding, SCC grant          rolebindings.yaml: system:openshift:scc:<scc>, nonroot-v2 or anyuid (+1 approval)
  each RoleBinding's one subject  the ServiceAccount, of the same namespace
```

A request that a step opens is not linked by a key: its ID is in the step's `outputs.requestId`, and the request records the
step's client `svc-cmapi-workflows` and the person who started the run (#26, docs/reviews/2026-12-01-issue-26-operations/design.md, D8).

<!-- markdownlint-disable MD033 -->
<img src="diagrams/data-model/data-model.light.png" alt="The cmapi database has 17 tables at migration 0015. change_requests is the centre: request_events, approvals, jobs, approval_notifications, policy_rejections, capacity_reservations and webhook_deliveries refer to it by request_id. operation_steps refers to operations. Seven tables have no foreign key. Highlighted, built on 2026-12-02 for story #23 and held in Git, not in the database: a namespace's ServiceAccount (serviceaccounts.yaml), the RoleBinding of a role grant (a ClusterRole view, edit or admin, admin with one more approval, or a Role of the namespace, in the ServiceAccount's namespace only, never a ClusterRoleBinding) and the RoleBinding of an SCC grant (system:openshift:scc:nonroot-v2 or anyuid, anyuid with one more approval), each with that one ServiceAccount as its subject, written by a change request whose request_id it carries.">
<!-- markdownlint-enable MD033 -->

*One request has many events, many decisions (one for each person), many jobs, many notices, many stored refusals, many capacity holds and many webhook deliveries. The picture has all 17 tables. Highlighted: what story #23 added on 2026-12-02, a namespace's ServiceAccounts and their role and SCC grants, objects in Git beside the tables that a request writes ("ServiceAccounts and their grants" below). The text block above is the twin of this figure.*

## The rules that the schema holds

These indexes and constraints carry correctness. The code relies on each of them.

| Rule | How the schema holds it | Source |
|---|---|---|
| One open request for each namespace | The partial unique index `uq_cr_open_namespace` on `(cluster_id, namespace)`, for the eight open states (six in migration `0001`, and `applied` and `merge_failed` added by `0005`) | Migration `0001`, line 57, and `0005` |
| One request for each idempotency key of a caller | The partial unique index `uq_cr_idempotency_caller` on `(idempotency_sub, idempotency_key)`, the caller's (#592), and the check `ck_cr_idempotency_caller`: a row with a key names its caller, so no keyed row escapes the index, whose NULLs are distinct. Migration `0009` (#603) dropped the requester's index `uq_cr_idempotency`, which release 1 kept for 0007 pods. So a person may use a key that a service holds for them, and gets a request of their own (docs/12) | Migrations `0008` and `0009` |
| One decision for each person on a request: a person who approved cannot then reject (409 `already-approved`, #779) | The unique index `uq_approvals_person` on `(request_id, approver_sub)` | Migration `0002` |
| A decision is an approval or a rejection, and each row from before the column is an approval | The check `ck_approvals_decision` on `decision IN ('approve', 'reject')`, and the column's default `'approve'`. Only an approval fills a slot (`RequestRepo.approvals`). The downgrade refuses while a rejection is stored | Migration `0014` |
| An approval says which approving group it counted for | `approvals.counted_for`. Each new approval writes the column again for each approval of the request, because the ledger can move an earlier approval to another slot. It is null for an approval from before the column | Migration `0004` |
| One pending job for each kind, request and payload kind. A job with no request counts the request as empty. A second `enqueue` with the same three values does nothing (`JobRepo.enqueue`, `repo.py:344`) | The partial unique index `uq_jobs_pending` on `(kind, coalesce(request_id, ''), coalesce(payload->>'kind', ''))`, for rows with no `done_at` | Migration `0001`, line 108 |
| A worker that lost its lease cannot commit | `jobs.lease_generation` increases at each claim, and the commit checks it | Migration `0003`, `JobRepo.assert_lease` (`repo.py:370`) |
| A requester is a person or a service | The check `ck_cr_requester_kind` | Migration `0001`, line 54 |
| A request's cluster ID has the form of a cluster ID, so that its `clusterId` satisfies the ChangeRequest response's pattern (#891, #1030) | The check `ck_cr_cluster_id`: `(cluster_id COLLATE "C") ~ '^[A-Z][A-Z0-9_]{0,61}[A-Z0-9]$'`, built in the models from `CLUSTER_ID_PATTERN` (core/models.py). Migration `0019` refuses, changing nothing, while a stored request holds another form, and `0020`, which ends the form with a letter or digit, while a stored request's ID ends in `_`; docs/12 has the repair | Migrations `0019` and `0020` |
| One delivery of the Git webhook is acted on once (#783) | The primary key `webhook_deliveries_pkey` on `(provider, delivery_id)`. `receive` inserts the row with `ON CONFLICT DO NOTHING` before it moves anything, in the same transaction: a second delivery with the same ID, even one sent at the same moment, waits for the first transaction and then finds the row, so it moves nothing. The check `ck_webhook_queued_request`: a delivery that moved a check names its request | Migration `0015` |
| A hold is released with its reason, or not at all | The check `ck_resv_released`: `released_at` and `released_why` are both set or both null. `released_why` is the state the request moved to (`synced`, `rejected`, `cancelled`, `timeout`, `failed`, `superseded`, `sync_failed`) or `expired`. No code writes `observed` (docs/02's list): each reader stops counting a hold from its own watch, and the row stays active until the lifecycle releases it | Migration `0011` |
| Two requests cannot both take a cluster's last headroom | Not an index: the advisory lock of the cluster (`ReservationRepo.lock_cluster`, `repo.py`), taken in the transaction that checks a hold and writes it. The partial index `idx_resv_active` keeps the sum of a cluster's active holds cheap | Migration `0011`, #62 |

| One run per Idempotency-Key of a caller | The partial unique index `uq_op_idempotency` on `(started_by_sub, idempotency_key)`, and the check `ck_op_idempotency`: a key has its fingerprint | Migration `0013` |
| A run or a step is final exactly when it has its end time | The checks `ck_op_finished` (`finished_at` is set when the phase is not `Pending` or `Running`) and `ck_opstep_finished` (the same, for a phase not `Pending`, `Running` or `Waiting`), with `ck_op_phase` and `ck_opstep_phase` naming the phases | Migration `0013` |
| One row per step and fan-out item of a run | The primary key of `operation_steps`, `(operation_id, step, item)`; `item` is `''` for a step that is not fanned out. One pending job per row: its `operation_step` job's `payload.kind` is `<operation>/<step>/<item>`, under `uq_jobs_pending` | Migration `0013`, `queue_step` (`core/operations.py`) |
| The engine's caps count what is in flight across every run | Not an index: the advisory lock of the engine (`lock_engine`, `core/operations.py`), taken by every scheduler pass; the partial index `idx_opstep_active` keeps the count of rows `Running` or `Waiting` cheap | Migration `0013` |

The states of a request are in `cmapi/src/cmapi/core/lifecycle.py`. The eight open states are `pending_approval`, `approved`, `pr_open`, `applied`, `merge_failed`, `merged`, `awaiting_prune` and `sync_failed` (`core/db/models.py:23`). `applied` and `merge_failed` came with #286: the cluster holds the change and `main` does not yet, so the lock must hold.

## The models and the migrations agree

The migrations make the schema. The models in `cmapi/src/cmapi/core/db/models.py` describe the same schema for the code. A test of the service suite holds the two together (`cmapi/tests/service/test_models_match_migrations.py`):

| Check | What it finds |
|---|---|
| `alembic check` on the migrated test database | A column, a table or an index that only the models have, or only the database has. A model change with no migration fails here |
| The definition of each index, as PostgreSQL writes it, in a schema that is made from the models alone | A different WHERE of a partial index. `alembic check` does not see that (measured with Alembic 1.20.1 on PostgreSQL 16), and three unique indexes of cmapi are partial |
| The definition of each constraint of each table (check, primary key, foreign key, unique), as PostgreSQL writes it, in the same schema | A CHECK that only the migrations have, or that differs. `alembic check` does not compare CHECK constraints: Alembic 1.20.1 lists them under "Autogenerate can optionally detect", "off by default", and "name-based only" (<https://alembic.sqlalchemy.org/en/latest/autogenerate.html>, fetched 2026-11-23). The models lacked `ck_cr_requester_kind` of `0001` until the review of PR #630 |

Before this check, the models did not declare eight indexes of the migrations. `alembic revision --autogenerate` would then have written a migration that drops them, the lock index `uq_cr_open_namespace` among them. The models now declare each index.

A changed server default is not compared. To add a column: change the model, write the migration, and run the suite.

## What the database does not hold

- The names and the employee ID of a requester are in `change_requests.requester` only. They are never written to Git (`cmapi/src/cmapi/core/identity/claims.py:73-78`).
- No token, password or client secret is in any table. `jwks_keys` holds public keys.
- The live state of a namespace is not stored. It comes from the watch cache of each cluster, in the memory of the process.
- The capacity ledger (the committed CPU and memory of each cluster) has no table. The watch cache builds it in memory as it admits each quota (`cmapi/src/cmapi/core/capacity_ledger.py`, #302). Only the holds of open requests are stored (`capacity_reservations`, #62), since they must outlive a process and be seen by every API pod.

## What each column holds

The type, the null rule and the default of each column are in "The tables" at the end of this document. This part says what a column holds, and which code writes it. A column that this part does not list is a plain copy of its name.

### `change_requests`

One row is one write to one namespace. The row is the only record of a request: Git holds the result, and this table holds the plan, the decision and the history.

| Column | What it holds | Written by |
|---|---|---|
| `request_id` | `req-YYYYMMDD-NNNN`: the day and a number for that day. The number is one past the day's highest, compared as a number, that this table, a bot branch `cmapi/<cluster>/<requestId>` in Git, or a PR from such a branch of the configuration repository (never a fork's) that the Git host created that day holds, under a transaction lock for the day (`RequestRepo.next_id`). Git counts because a database restore can lose requests whose branches remain (#797), and the PRs because the branch of a request that merged or ended unmerged is deleted while its PR, and a merged one's merge commit on main, still name it (#855) | `Pipeline.submit` (`core/pipeline.py`) |
| `instance`, `cluster_id`, `namespace`, `env` | The instance name from `instance.yaml`, the cluster, the namespace, and the environment of that cluster | `Pipeline.submit` |
| `plugin`, `action` | The plugin that planned the write (`namespaces`, `adoption`, and since story #23 `serviceaccounts`, `sa-grants`, `scc-grants` and `metadata`), and the action: `create`, `update` (a PATCH, an expiry extension, a PUT of a ServiceAccount's metadata, or the revert of a change), `delete` (a namespace's DELETE, or the revert of a create), `adopt`, `patch` (a PATCH of a ServiceAccount's metadata) or `remove` (a ServiceAccount or a grant leaves the folder; delivered as a change, never as a namespace's delete) | `Pipeline.submit` |
| `status` | One of 15 states (`S` in `core/lifecycle.py`). See "The states" below | `RequestRepo.insert` and `RequestRepo.move`, from the table in `core/lifecycle.py` |
| `reason` | A short code for the cause of a request: `expiration:extend` for an expiry extension, and `revert` for a revert request. Null for a plain write. The design has `expired` for the delete that the daily expiry check opens, and a rule of `approval-rules.yaml` reads it. The check is not built, and no code sets `expired` today | `Pipeline.submit` |
| `justification` | The text that the requester wrote | `Pipeline.submit` |
| `team` | The value of the team label at plan time: the label that metadata-keys.yaml names in `teamKey`, `cmapi.net/team` by default (#258). The daily allowance of auto-approvals counts requests for this value (`RequestRepo.auto_approvals_today`) | `Pipeline.submit` |
| `plan` | The stored plan, as JSON. See "The JSON columns" below | `Plan.stored` (`core/pipeline.py`) |
| `plan_hash` | SHA-256 of the rendered files. The worker checks that the files of the pull request still have this hash before it merges | `Pipeline.submit` |
| `base_sha` | The Git commit that the plan read, shown as `baseSha` in the request view. No code compares it. `open_pr` compares the folder as Git holds it now with `plan.prev`, and a difference moves the request to `superseded` (`jobs/open_pr.py`) | `Pipeline.submit` |
| `requirement` | The approval requirement that the rules decided, as JSON (`requirement_to_json`, `repo.py`) | `Pipeline.submit` |
| `requester` | The record of the person and of the caller, as JSON. See "The JSON columns" below | `Requester.record` (`core/identity/checks.py`) |
| `requester_sub`, `requester_kind`, `requester_client`, `requester_username` | The person's token subject, `user` or `service`, the client that got the token, and the person's username. The ledger refuses `requester_sub` as an approver unless the rule has `selfApproval` | `Pipeline.submit` |
| `idempotency_key`, `idempotency_fingerprint` | The `Idempotency-Key` header, and a hash of the inputs that the route chooses (`fingerprint`, `repo.py`; the expiry routes leave out `justification`). The same key from the same caller with the same hash returns the original request in its current state. The same key with another hash is `idempotency-replay` | `Pipeline.submit`; `RequestRepo.by_idempotency` clears both after 24 hours |
| `idempotency_sub` | The token subject of the caller that sent the key: the service, not the person, on a write sent with `onBehalfOf`. A key belongs to its caller, so `_replay` looks it up under the caller's subject, and the person a service names cannot replay the service's request (#592, migration `0008`). Never null on a row that holds a key (`ck_cr_idempotency_caller`). Null when the row holds no key, except where a 0007 pod's expiry cleared the key and the fingerprint and left it: nothing reads it there. Migrations `0008` and `0009` filled it from `requester.submittedBySub`, or else `requester_sub`: `0008` for the live keys it found, `0009` for the keyed rows that 0007 pods wrote in release 1's window (#603) | `Pipeline.submit`; `RequestRepo.by_idempotency` clears it with the key |
| `pr` | The pull request: `number`, `url`, `branch` and `head` (the head commit). Null until `open_pr` runs | `open_pr` (`jobs/open_pr.py`) |
| `merge_sha` | The merge commit of the pull request | `pr_checks` (`jobs/pr_checks.py`) |
| `attempts` | A counter that starts at 0. `:retry` sets it to 0 again (`cmapi/src/cmapi/routers/requests.py`). No built code adds to it | `:retry` |
| `created_at`, `updated_at` | The insert time, and the time of the last event. Each event of the request moves `updated_at` (`RequestRepo.event`) | Database default, `RequestRepo.event` |
| `approved_at` | The time of the last move to `approved` | `RequestRepo.insert` for an auto-approval, and `RequestRepo.move` |
| `merged_at` | The time of the move to `merged` | `RequestRepo.move` |
| `finished_at` | The time of the last move to `synced`, `rejected`, `cancelled`, `timeout`, `failed`, `superseded`, `reverted` or `sync_failed` | `RequestRepo.move` |

#### The states

The table `_T` in `cmapi/src/cmapi/core/lifecycle.py` holds each allowed move. No other code changes `status`.

| Group | States |
|---|---|
| Open: the request holds the lock of its namespace (the eight states of `uq_cr_open_namespace`, `OPEN_STATES` in `core/db/models.py`) | `pending_approval`, `approved`, `pr_open`, `applied`, `merge_failed`, `merged`, `awaiting_prune`, `sync_failed` |
| Closed for good (`TERMINAL`) | `synced`, `rejected`, `cancelled`, `timeout`, `superseded`, `reverted` |
| Closed, and `:retry` can open it again | `failed` (the move `retry` goes to `approved`) |

`approved_at` and the other time columns follow the table above. A request in `failed` has no lock, so another request can take the namespace. `:retry` of a `failed` request then answers 409 `change-pending` (`RequestRepo.move`).

#### The JSON columns

| Column | Keys | Source |
|---|---|---|
| `plan` | `files` (the rendered files of the folder, path to text, null for a file that the plan removes), `prev` (the folder as Git held it), `changes` (path to `added`, `changed` or `removed`), `facts` (what the approval rules read, for example `beyondTier`, `beyondTierKeys`, `networkExposure`, `tierChange`, `quotaIncreasePct`, `keyClasses`), `capacity`, `spec` (the namespace spec that the renderer used), `findings` (each finding of the validator, with its severity and source) and `beyondTier` (the keys of a custom tier that differ from the tier, and the approvals that they add; null when none). A request rebuilt from its bot branch after a restore (#762) also has `rebuilt`: the branch, its head and base, the PR's number and URL, the operation, and the requester and approval that the commit names, kept as unverified claims | `Plan.stored` |
| `requirement` | `rule` (for example `rnd-create`), `slots` (each `group`, `count` and `reason`), `selfApproval`, `timeoutHours`, `reasons`, `auto` (`auto:<policy>`, `none-required`, or null), `autoFallback` (the guard that stopped a matching auto-approval policy) and `groupPath` (the `identity.groupPath` of the instance when the rule was decided) | `requirement_to_json` |
| `requester` | `requester` (the person: `sub`, `username`, `email`, `givenName`, `middleName`, `familyName`, `employeeId`, `kind`, and `clientId` when the person is an `Identity`), `automated`, and, when a service sent the request for a person, or a person or service other than the requester called the `:revert` that opened it (#807): `submittedBy`, `submittedBySub` and `submittedByClient` (for a service); and, when a service client with an entry in `identity.clientOwners` sent it or called the `:revert` that opened it, `clientOwners` (`client`, `subs`, `groups`: its owners when it filed, #789); and, for a step of an operation that a service client with an entry started, `starterClientOwners` (the same three keys, for the client that started the run) | `Requester.record` |
| `pr` | `number`, `url`, `branch`, `head` | `open_pr` |

`submittedBySub`, `clientOwners` and `starterClientOwners` stay in the database. The API leaves them out of each view (`public_record`, `cmapi/src/cmapi/core/identity/checks.py`). A request keeps its own `clientOwners`, so a later change of `identity.clientOwners` cannot move who may decide an open request. A request keeps its own `groupPath`, so a later change of `identity.groupPath` cannot move the approvers of an open request. A row from before that key was written is read with the older template `/cmapi/cmapi-{name}` (`LEGACY_GROUP_PATH`, `core/authz.py`).

### `request_events`

One row is one event of one request. `idx_request_events_request` serves the read in order.

| Column | What it holds |
|---|---|
| `event` | The name of the event: a lifecycle event (`plan_needs_approval`, `plan_auto_approved`, `approved`, `rejected`, `cancel`, `approval_timeout`, `pr_opened`, `pr_failed`, `base_changed`, `applied`, `merge_failed`, `merged`, `synced`, `prune_pending`, `prune_confirmed`, `sync_timeout`, `retry`, `revert`) or a note that a handler wrote: `rebuilt` (the request was restored from its bot branch), `adoption-plan-stale` (the adoption no longer matches the plan), `adoption-label-removed` (the opt-in label was removed), `approval`, `error`, `prune_confirm`, `revert_requested`, `revert_opened`, `revert_partial` (#616: the paths of a delete that its revert does not restore, with the commit that holds them), `revert_noop`, `pr_closed`, `ci`, `ci_wait`, `head_moved`, and since #286 `branch_pushed`, `branch_refused`, `branch_kept`, `branch_deleted`, `merge_check`, `apply_started`, `merge_verified`, `merge_failed` (the note), `merge_retries_spent`, `pr_reopened`, `sync_wait`, `argocd`, `applied`, `refused`, `prune_waiting`, `pruned`, since #818 `pr_retargeted` (the PR's base, or the branch it was merged into, is not the default branch; `detail` holds `base`, and `merge_sha` for a merge), `argocd_webhook`, since #783 `git_webhook` (by `git-webhook`: a delivery of the Git host moved the waiting PR check or merge recheck to now; `detail` holds `delivery`, `event` and `action`), since #858 `merge_started` (before any apply, committed before the merge request to the Git host; `detail.head` is the head merged; from then on the request is never cancelled or failed for spent attempts) and `merge_unconfirmed` (by `worker`: the merge job's attempts ran out with no read of the PR; the request stays `pr_open` and the `merge_recheck` job reads the PR), and since #751 `sync_differences` (at `syncTimeout`: every difference between the full approved plan and the cluster in `detail.differences`, each `{object, field, plan, live, removal}`, and the deliverer's signal in `detail.signal`) |
| `status` | The status of the request after the event |
| `by` | A username, or `worker`, `ci`, `cmapi-bot`, `argocd` or `cmapi-deliverer` |
| `note`, `detail` | A text, and optional JSON |

`POST /api/v1/webhooks/argocd` writes `argocd_webhook` for each request whose waiting cluster read it brings forward (#26).

`core/lifecycle.py` also defines `plan_failed`, but no code writes it. The rebuild note comes from `core/rebuild.py`. The adoption notes come from `jobs/delivery.py`.

### `approvals`

One row is one decision of one person on one request: an approval, or a rejection (#780; docs/01, "Each decision is an approvals row and an audit event"). A person decides a request once (`uq_approvals_person`). A rejection ends the request, so a request has at most one.

| Column | What it holds |
|---|---|
| `approver_sub`, `username` | The approver's token subject and username |
| `groups` | The approver's groups from the token, as full paths, sorted. An approving group of the rule counts when its path (`identity.groupPath` applied to the short name) is in this list |
| `decision` | `approve` or `reject` (migration `0014`). The default `approve` makes each row from before the column an approval, and each insert of an earlier release's pod during a rolling update one too |
| `counted_for` | For an approval, the short name of the approving group whose slot it fills (`approver-platform`, for example). `RequestRepo.record_approval` writes it for each approval of the request after each new approval, because the matching of approvers to slots can move an earlier approval. For a rejection, a group that the request still needs when the rejecter is in one; otherwise the group that the rejecter's approval would have counted for, by the same matching. A rejection moves no approval (`ApprovalLedger.reject`). Null for an approval from before migration `0004`. The self-service rate reads it (`docs/17`); it counts `synced` requests only, and a rejected request is never synced |
| `comment` | The approver's comment, an empty text when none. A rejection's comment is required |
| `relayed_by` | The client that relayed the approval, when a channel relayed it. No route accepts a relayed approval yet (`docs/14`) |
| `at` | The time of the approval |

### `jobs`

One row is one unit of work. The worker claims a due row with `FOR UPDATE SKIP LOCKED` (`JobRepo.claim`).

| Column | What it holds |
|---|---|
| `kind` | One of `push_branch`, `open_pr`, `open_revert`, `pr_checks`, `apply`, `merge`, `merge_recheck` (#858), `git_cleanup`, `git_reconcile` (#286), `watch_sync`, `prune`, `approval_timeout`, `channel_notify`, `rejections_prune` (#302), `operation_step` (#26), `webhook_prune` (#783) (`HANDLERS`, `cmapi/src/cmapi/jobs/__init__.py`) |
| `request_id`, `cluster_id` | The request, and its cluster. `approval_timeout`, `git_reconcile`, `rejections_prune` and `webhook_prune` have no request and no cluster. Each queues itself again: every hour, every 15 minutes, every day and every day (`RECURRING`, `APPROVAL_TIMEOUT_EVERY`, `GIT_RECONCILE_EVERY`, `REJECTIONS_PRUNE_EVERY`, `WEBHOOK_PRUNE_EVERY`) |
| `payload` | Optional JSON. `operation_step` has `kind` (`<operation>/<step>/<item>`, one pending job per step row), `operationId`, `step` and `item`. `channel_notify` has `kind`: `pending`, `approved`, `rejected` or `timeout`. `watch_sync` has `since` when `:retry` queued it. `open_revert` has `by`, the caller's name, and since #807 `initiator` (the caller's `sub`, `username`, `kind` and `clientId`, and since #815 `automated`, as `:revert` decided it from the caller's roles; a job without it counts a service client as automated and anyone else as a person) and, for a service client with an entry in `identity.clientOwners`, `clientOwners` as resolved at `:revert`; a job without `initiator` opens the revert for the original requester alone. One `open_revert` is pending for a request at a time (`uq_jobs_pending`): while it is, `:revert` answers the same caller 200 again and records nothing more, and refuses every other caller with 409 `invalid-transition` (PR #810's review). `approval_timeout`, `git_reconcile`, `rejections_prune` and `webhook_prune` have `every` |
| `run_after` | The earliest time that a worker can claim the job. A retry moves it, and so does a delivery of the Git webhook: `JobRepo.hasten` moves a waiting `pr_checks` or `merge_recheck` to now, unless a worker holds it or it has spent an attempt, which is a retry after an error (#783) |
| `attempts` | Added 1 at each claim. At 5 attempts (`MAX_ATTEMPTS`), a failed job closes. If its request is `approved` or `pr_open`, the request moves to `failed`, except in `pr_open` after `apply_started` (`sync_failed`) or after the open PR's `merge_started` (#858: it stays `pr_open`; when the job is `merge` or `merge_recheck`, `merge_recheck` reads the PR after `RECHECK_SECONDS`: merged, adopted; closed, `failed`; open, the PR is closed and read again. Another job's failure there changes nothing). If its request is `applied`, it moves to `merge_failed`. If its request is `merged` or `awaiting_prune`, the request moves to `sync_failed` (`Worker._record_failure`, `cmapi/src/cmapi/worker.py`) |
| `last_error`, `locked_until`, `locked_by`, `lease_generation` | The last error (cut to 2000 characters), the end of the lease (300 seconds from the claim), the worker that holds it, and the fencing token |
| `done_at` | Set when the job ends. A row with `done_at` is out of `uq_jobs_pending` and `idx_jobs_due` |

### `audit_events`

One row is one action by one caller: `action` is for example `namespace.create`, `request.approve`, `request.reject`, `request.cancel`, `request.retry`, `request.revert`, `prune.confirm`, `auto-approval.pause`, `auto-approval.resume`, `quotas.export` or `serviceaccount.token`, and since story #23 `serviceaccount.create`, `serviceaccount.delete`, `grant.create`, `grant.delete`, `scc-grant.create`, `scc-grant.delete`, `serviceaccount-metadata.patch` and `serviceaccount-metadata.update`. `target` is the object (`<cluster>/<namespace>`, `<cluster>/<namespace>/<serviceAccount>` for a token or a ServiceAccount, with the grant after it for a grant, a request ID, `instance`, or `csv` for the export). Each write route calls `AuditRepo.record`, and so does the CSV export of the quota list, which is a read route. A token's row (#24) holds in `detail` the requested seconds, the granted `expiresAt`, the `audiences` and the token's `jti` as `credentialId`, never the token, and is committed before the token is returned. No route reads the rows yet.

### `jwks_keys`, `admin_switches`

| Table | Rows |
|---|---|
| `jwks_keys` | One row for each issuer. `keys` is the list of signing keys as JSON. The row is replaced at each good fetch |
| `admin_switches` | One row for each switch. The one switch today is `auto-approval`, with `value` as `{"paused": true or false, "reason": text}`. `set_by` and `set_at` say who and when |

### `approval_notifications`

One row is one notice of one channel for one request. `channel` is `portal` or `email`. `kind` is the kind of the `channel_notify` job: `pending`, `approved`, `rejected` or `timeout`. `recipients` is the list that the channel reports. `link_id` is the signed ID in the link of an email, which identifies the message. It is no credential: no route reads it, and approving takes the person's own sign-in (owner decision 33, #997). `used_at` was meant for a single use of the link; no code sets it, and since decision 33 the link grants nothing to use up. A channel that fails records `detail.error` and stops no other channel (`cmapi/src/cmapi/jobs/channel_notify.py`).

### `expiration_notices`

No code writes this table. The design is in `docs/01`, "Namespace expiration". `expires_at` is a date as text. `threshold_days` is 14, 7 or 1 for a notice before the date, 0 for the grace, and -1 for the delete (`models.py`).

### `policy_rejections`

Migration 0006 (#302). One row is one refusal on one UTC day: `stage` `plan` with `outcome` `refused` (a 422 that never became a request: `request_id` is NULL and `problem` holds its code), `plan` with `warned` (Kyverno's findings on a plan in audit mode, with its `request_id`), or `ci` with `refused` (the worker's checks failed the pull request). Two CHECK constraints hold that pairing. The same refusal again that day (`fingerprint`, a SHA-256 of who, where, what and the findings, unique with `day`) adds to `count` and moves `last_at`; the list is in the order of `first_at`, which never moves. `findings` is at most 20 items, each with `source`, `policy`, `rule`, `kyvernoRule`, `path`, `severity` and a `message` of at most 300 characters. Who asked is `username` and `automated` only: never the email, the employee ID or the justification (the owner, 2026-11-17). The daily job `rejections_prune` deletes the rows last seen more than `policy.rejections.retentionDays` ago (90 by default).

### `capacity_reservations`

Migration 0011 (#62). One row is the capacity that one request holds on its cluster: `cpu` (cores, to the millicore) and `memory` (bytes) are the increase its plan was checked for, rounded up, and `pods` its increase of the `pods` quota, kept for the record. A request that raises neither CPU nor memory (a decrease, a label change, a delete) holds nothing. `namespace`, `target_cpu` and `target_memory` are not in docs/02's table: they are the namespace and its binding quota after the change, rounded down so that the exact live quota reaches them, and the capacity check stops counting a hold once the cluster's quota ledger shows that quota there, so a quota is never counted both as committed and as held (docs/02: "Committed quota counts it from then on, so it is never counted twice"). The plan and the submit of a change to a namespace do not count a hold on that same namespace: only the namespace's one open request can hold there (the Reservation states lie within the lock's), and its hold and the change are both sized from the quota that Git holds, so they are alternatives, never both; the change is refused 409 `change-pending` until that request ends (#725). `zone` is always null: placement does not pin a zone yet.

A hold is active while `released_at` is null and `expires_at` is ahead. `expires_at` is one term after the request's last step: its approval rule's `timeoutHours`, plus one hour for the hourly `approval_timeout` job (`hold_term`, `core/db/repo.py`). The term starts at submit and starts again at each step that keeps the hold (`RequestRepo.move`), so a request that stops moving lets its hold go one term later. The next hold taken on the cluster marks such a row `expired`. A hold that the ledger shows is not marked: each API pod and the worker reads the holds and its own ledger at one instant (`CapacityLedger.snapshot`) and stops counting it from its own watch, so a reader whose watch is behind still counts it. The last `:approve` takes a hold that lapsed again before it checks capacity. Migration `0011` gives the requests already in flight their holds: the increase of each stored plan in a holding state, and a released one for a failed request's `:retry`.

Migration 0012 (#21) adds what a placement's hold needs before any request exists: `placement_id` (the id that `POST /api/v1/capacity:place` returns, unique where it is set), and `env` and `team`, which the create must match and which count a team's active placements (at most 3 in an environment, docs/01), and `placed_by`, the caller, whose own placements are counted instead on an instance whose metadata keys have no team label. A placement holds the tier's `requests.cpu`, `requests.memory` and `pods` for 15 minutes (placement.yaml `reservation`) with `request_id` and `namespace` null. The create that sends its `placementId` turns the same row into its own: it takes the request, the namespace, the amounts its plan was checked for, the targets and the request's term (`ReservationRepo.claim`). A placement that no create claims stops counting when it expires, and the next hold on its cluster marks it `expired`.

Migration 0022 (#1221) adds `restore`: true for the hold of a revert or of a request rebuilt from its branch, false for every other. Such a request raises the quota to its target from whatever quota is live, and the live quota can change while it waits. So its row is kept even when the increase at submit is 0, and the capacity check counts `target_cpu` and `target_memory` less the namespace's live quota for it, never below 0, at each read (`held`, `core/capacity_backend.py`). Its `cpu` and `memory` record the increase that submit checked, or the estimate kept while the check answered unknown, and are counted only where `restore` is not read: the replay of a past placement, which has no ledger (`capacity/backtest.py`), and a pod of the release before. The last `:approve` and a `:retry` size the request's own increase again from the target (`confirm`). A restore's targets are stored rounded up to the millicore and the byte, where a plan's are rounded down: the increase is read as the target less the live quota, and a target rounded down counted less than the restore raises (31.9995 cores read as 31.999). The cost is that such a hold still counts the rounding, under one millicore and one byte, once the exact quota is live, until the request releases it. The check reports `reserved` rounded up the same way, so a hold that counts is never shown as 0.

### `webhook_deliveries`

Migration 0015 (#783). One row is one delivery of the Git host's webhook that passed its signature check, kept by `provider` (`github` or `gitea`, CMAPI_GIT_PROVIDER) and `delivery_id` (X-GitHub-Delivery, which "will be the same as in the original delivery" on a redelivery: docs.github.com, "Best practices for using webhooks", read 2026-12-01). `event` is X-GitHub-Event. `outcome` is `queued` when the delivery moved its request's waiting `pr_checks` or `merge_recheck` job to now, else `ignored`; `request_id` is the request whose open pull request has the delivery's branch, when there is one, and `reason` says what was done, or why nothing was. A refused delivery (403, 400, 422) and a delivery while the receiver is off (404) write no row. The daily job `webhook_prune` deletes the rows older than 7 days (`DELIVERY_RETENTION`, `core/webhooks.py`): GitHub can redeliver "webhook deliveries that occurred in the past 3 days" (docs.github.com, "Redelivering webhooks", read 2026-12-01), and a redelivery past the rows only moves a waiting check once more.

### `capacity_snapshots`

Migration 0012 (#21). One row is one scope of one cluster at `taken_at`, the end of an interval floored to `interval_seconds` (capacity.yaml `snapshotInterval`, 30 minutes by default): `cluster`, `zone:<name>` (the nodes' `topology.kubernetes.io/zone`) or `role:<worker|infra|master>` (`node-role.kubernetes.io/<role>`; a node with several role labels counts in each). `cpu` (cores) and `memory` (bytes) hold `capacity` and `allocatable` from the API's nodes, `requested`, `limits`, `usedAvg` and `usedPeak` from Thanos per node, `nodeUsedAvg` (not queried yet, null) and, on the cluster row, `quotaCommitted` from the watch's ledger. `pods` holds `allocatable` and `running`, `nodes` the counts of the nodes and their conditions, `storage` is null (not queried yet). `source` is `thanos` when capacity.yaml `usage.source` is thanos, else `api`, and then every figure only Thanos gives is null, never 0. `complete` is false, with `detail` saying why, when a query failed or warned, the nodes could not be listed, or Thanos's allocatable and the API's differ by more than 5%. The columns are docs/02's with `source` and `detail` added; like 0010's tables it is not partitioned by month (#705) and lives in the cmapi schema, since the worker runs the job in the embedded mode. The job deletes rows past 395 days.

### `operations`

Migration 0013 (#26). One row is one run of a template of `cmapi/src/cmapi/ops/templates/`. `parameters` are the run's, with
the template's defaults. `engine` is the engine that runs it (`builtin`: the Argo Workflows and Tekton adapters are not built)
and `run_name` its name there, the operation's own ID on the built-in engine. `phase` is `Pending`, `Running`, or a final
`Succeeded`, `Failed` (a step failed, or a step after it never ran), `Error` (the engine failed) or `Stopped` (cancelled).
`environments` is where the run acts, null for the whole instance: each read and the cancel check `operations:run` there.
`started_by` is the starter's identity record with the roles and groups of the token that started it, the grant its steps act
under (design.md, D3). `idempotency_key` and `idempotency_fingerprint` are the start's Idempotency-Key and a hash of its
template and parameters, kept with the run. `cancel_requested_by` and `cancel_requested_at` say who stopped it. `report` is set
when the run ends: each step's rows by phase, and each item that did not succeed or found something, with why.

### `operation_steps`

Migration 0013 (#26). One row is one step of a run, or one item of a fan-out step (`item` is the item's key, such as
`CRC/payments-dev`; `''` for a step that is not fanned out). `cluster_id` is the item's cluster, for the per-cluster cap.
`phase` is `Pending` (not started), `Running` (its job queued or running), `Waiting` (for a request, an import or a retry's
backoff; its next job is queued for later), or a final `Succeeded`, `Skipped`, `Failed`, `Error` or `Stopped`. `attempts`
counts the failed attempts the template's retry block retried; `last_error` is the last one. `inputs` is the item's value from
the step that listed the items, and `outputs` what the step recorded: `requestId` of a request it opened, `outcome`, `note` and
the step's own results (`items` of a step that fans another out).

## Planned adoption quota view (#26, #251; not built)

This section describes the proposed model in docs/reviews/2026-11-14-issue-26-adoption/README.md, D8 and D17–D19.
The tables below continue to describe only the implemented schema.

Git is the desired-state record: each adopted ResourceQuota and LimitRange has its original name and free-form
content in `resourcequota-<name>.yaml` or `limitrange-<name>.yaml`, one object per file, after D3's removals and D4's
system keys. There is no new table holding the current objects. The existing `change_requests.plan` JSONB records
the planned files and approved adoption snapshot; the design requires the plan hash to bind the snapshot used for
policy checks. Live objects come from each cluster's watch cache, rather than a database copy of current state.

The planned namespace quota API returns `resourceQuotas` and `limitRanges` lists, each entry with its `name` and raw
YAML. ResourceQuota entries also expose `scopes`, `scopeSelector`, `hard` and `used`. A `derived` map supplies used/hard
pairs for interpreted resources; `uninterpreted` lists other keys. Each number identifies its source, including
whether live state differs from Git. The quota columns, capacity reservation and KPIs use these derived values.

For each resource, the namespace-wide hard value is the smallest quantity among unscoped quotas, never their sum;
the used value comes from that same quota. Empty scopes and no selector expressions mean unscoped. Normalize `cpu`
to `requests.cpu` and `memory` to `requests.memory` for comparison while preserving raw spelling. The other interpreted
keys are `pods`, `persistentvolumeclaims`, `requests.storage`, `services.loadbalancers` and `services.nodeports`.
Scoped quotas remain visible but do not enter namespace-wide numbers. A key held only by scoped quotas is null
(unknown), with `scoped-only`; capacity excludes that namespace for the key and reports the omission, and KPIs count
it as unknown. Built for capacity in #302 (`core/capacity_ledger.py`): the plan's check and `GET /api/v1/capacity` count, per
managed namespace, the smallest unscoped quota of `requests.cpu`/`cpu` and `requests.memory`/`memory`, take `status.used` from
that quota, and leave scoped quotas out, counting them in `scopedQuotas`. The ledger is in memory, kept by the watch: no table. Other keys remain raw and visible, excluded from these calculations, with `uninterpreted-key`.
Overlapping LimitRange defaults remain raw and produce `duplicate-default`.

Requests edit raw objects by kind and name, preserving fields they do not change; only an explicit request replaces
them with a named tier's objects. Tier rendering uses CPU and memory LimitRanges and an optional storage LimitRange.
`storageLimitRange.enabled` defaults to false in code when absent; a true instance or environment override enables
storage rendering and policies. Off refuses custom `limitRange.pvc.*` requests with 422 `policy-violation` and item
code `storage-limits-off`. Adopted storage LimitRanges remain raw regardless of the switch. D19's separate build
changes the renderer, catalog, policies, hashes and tests together; these behaviors are not implemented by this PR.

## Caches, and why cmapi has no Redis or Valkey

The owner's rule, 2026-11-13: "we can use postgress for cache as well if needed so we don't have to use redis or vakkey". cmapi has no Redis and no Valkey, and adds none. The state that more than one replica must share is already in PostgreSQL:

| Shared state | Where it is | Expiry |
|---|---|---|
| The copy of the signing keys | `jwks_keys`, one row for each issuer, replaced at each good fetch | None. A newer fetch replaces the row |
| The idempotency records | `change_requests.idempotency_key`, `idempotency_fingerprint` and `idempotency_sub` | 24 hours from the creation of the request, by the database's `now()`. The caller's lookup clears the caller's older key (`RequestRepo.by_idempotency`, `core/db/repo.py:152`, #142, #603). Another caller's expired key stays on its row, and never replays, until its own caller sends it again |
| The lock of a namespace | The index `uq_cr_open_namespace` | The request leaves the open states |
| The work queue | `jobs`, claimed with a lease | `locked_until` |

These caches are in the memory of each process, and are not shared: the signing keys for ten minutes (`cmapi/src/cmapi/core/auth.py:40`), the watch cache of each cluster, the directory lookups, and the rate limits (`cmapi/src/cmapi/core/ratelimit.py:4-5`, #689).

**Decision, 2026-11-13: no new cache table and no cache library.** Nothing in the built code needs a general key-value cache that replicas share. When a feature needs one, the reference is the owner's `github.com/inkcasthq/kvpg` at commit `f654a121820f`: its contract v1 (rules S1 to S14), a logged table, expiry by the database's `now()`, and cleanup in batches. The choice between a small store of cmapi's own and a public Python library is open until then, with the checks in `OB1-PROMPT.md`. OB1 did not read kvpg for this decision, because the decision adds nothing.

## ServiceAccounts and their grants (held in Git, not in the database)

Story #23. A namespace's ServiceAccounts and the grants cmapi writes for them are objects of the namespace's folder in Git,
`clusters/<cluster>/namespaces/<ns>/`; like the namespace itself, they are not rows of the database (docs/01, principle 3:
"PostgreSQL holds history, not state"). Two files hold them, written only by the access plugins
(`cmapi/src/cmapi/core/access.py:343`, `render`); a change of the namespace keeps both as Git holds them
(`cmapi/src/cmapi/core/render/manifests.py`, `ACCESS_FILES`).

| Object | File | Fields cmapi writes | Written by |
|---|---|---|---|
| ServiceAccount | `serviceaccounts.yaml` | `metadata.name` (a DNS-1123 subdomain; never `default`, `builder` or `deployer`), `metadata.namespace`, `labels` (the request's, by the key classes of `metadata-keys.yaml`, plus `cmapi.net/cluster-id` and `cmapi.net/managed: "true"`, which say cmapi manages it), `annotations` (the request's, plus `cmapi.net/instance` and `cmapi.net/request-id`) | `cmapi/src/cmapi/core/access_plan.py:204` (create), `change_metadata` (PATCH, PUT) |
| RoleBinding of a role grant | `rolebindings.yaml` | `metadata.name` `<sa>-<clusterrole>` or `<sa>-role-<role>` (`cmapi/src/cmapi/core/access.py:272`), in the ServiceAccount's namespace; `roleRef` kind `ClusterRole` or `Role` and its name; `subjects`: the one ServiceAccount, of the same namespace; the same labels and annotations | `cmapi/src/cmapi/core/access.py:327`, `binding_doc` |
| RoleBinding of an SCC grant | `rolebindings.yaml` | `metadata.name` `<sa>-scc-<scc>` (`cmapi/src/cmapi/core/access.py:278`); `roleRef` the ClusterRole `system:openshift:scc:<scc>` (`cmapi/src/cmapi/core/access.py:40`); the one ServiceAccount subject | `binding_doc` |

Never written: a ClusterRoleBinding (a ClusterRole grant is a RoleBinding in the ServiceAccount's namespace; the owner,
2026-12-02, decision 17), a subject other than the ServiceAccount of the path (the request bodies have no subject field), an
SCC or its `users` and `groups`, a Role. The token issuer's binding is the namespace's own file, `token-issuer-rolebinding.yaml`.

**The rules**, decided at plan time (`cmapi/src/cmapi/core/access_plan.py`, `create_grant`, `create_scc_grant`; the decisions
and their sources: `docs/reviews/2026-12-02-sa/README.md`):

| Rule | Value | Where it is set | Refusal |
|---|---|---|---|
| ClusterRole allowlist | `view`, `edit`, `admin` by default (`cmapi/src/cmapi/core/access.py:44`; `admin` by the owner's decision of 2026-12-02); per environment in `access.yaml` | `access.yaml` `clusterRoles`, `environments.<env>.clusterRoles` | 422 `policy-violation`, `not_allowlisted`, naming the allowed ones |
| A Role of the namespace | Any Role that exists there | — | `role_not_found` |
| Rules of the role, read live | Refused: RBAC writes, escalate, bind, impersonating a user or a group, SCC use (`cmapi/src/cmapi/core/access.py:171`, `unsafe_rules`); the allowlisted ClusterRole `admin` passes its RBAC writes alone; `cluster-admin` is never on the default list | The cluster | `role_unsafe` |
| SCC allowlist | `nonroot-v2`, `anyuid` by default (`cmapi/src/cmapi/core/access.py:49`); a site may narrow prod, as `environments.prod.sccs: [nonroot-v2]` | `access.yaml` `sccs` | `not_allowlisted`; `scc_role_unusable` when `system:openshift:scc:<scc>` is missing or grants more than `use` (`cmapi/src/cmapi/core/access.py:222`) |
| Subject | The ServiceAccount of the path, in the path's namespace, managed by cmapi | The route | 422 `validation-failed` (a body with a subject), 404 `object-not-found` (another ServiceAccount) |
| Approvals | The environment's rule for the action (`create`; a removal is `remove`, counted as a change), plus one approver-platform for `scc == "anyuid"` and for `"admin" in clusterRoles`, each `action != "remove"` | `approval-rules.yaml` | — |

**What the database holds about them.** Each write is a row of `change_requests` with `plugin` `serviceaccounts`, `sa-grants`,
`scc-grants` or `metadata` and `action` `create`, `remove`, `patch` or `update`, its plan (the files) in `plan`, and its facts
(`serviceAccount`, `clusterRoles`, `roleKind`, `scc`) in `plan.facts`; its lifecycle in `request_events`; its decisions in
`approvals`; and the caller's write in `audit_events` (`serviceaccount.create`, `serviceaccount.delete`, `grant.create`,
`grant.delete`, `scc-grant.create`, `scc-grant.delete`, `serviceaccount-metadata.patch`, `serviceaccount-metadata.update`,
target `<cluster>/<namespace>/<serviceaccount>` and the grant). **It does not hold** the ServiceAccounts or the RoleBindings
themselves, the allowlists (configuration), or any token: a read is live, from the cluster and from Git, and only for a
namespace that cmapi manages (its folder in Git); another namespace's ServiceAccounts are 404 through these routes, though the
reader could list them (the review of #901).

## Diagram sources

The figure is `docs/diagrams/data-model/source.html`, drawn to diagram-kit's `/visual` standard. Render it again with `diagram-render docs/diagrams/data-model/source.html docs/diagrams/data-model data-model`. The picture, its text twin and the page change together.

## The tables

Written by `scripts/db-schema-doc.py` from the test database of the service suite (PostgreSQL 16 on `127.0.0.1:55432`, macOS, 2026-11-13; written again on 2026-11-23 for migrations `0008` (#592) and `0009` (#603), on 2026-11-26 for `0011` (#62) and `0012` (#21), on 2026-12-01 for `0015` (#783), on 2026-12-08 for `0019` (#891) and `0020` (#1030), and on 2026-12-21 for `0022` (#1221)). The test `tests/service/test_data_model_doc.py` fails when this part differs from the database. To write it again: `CMAPI_DATABASE_URL=... python scripts/db-schema-doc.py`, and replace the text between the two marker lines.

<!-- schema:begin -->
Migration head: `0022`. Tables: 22.

### `admin_switches`

| Column | Type | Null | Default |
|---|---|---|---|
| `name` | varchar(60) | no |  |
| `value` | jsonb | no |  |
| `set_by` | varchar(100) | no |  |
| `set_at` | timestamptz | no | `now()` |

| Constraint or index | Kind | Definition |
|---|---|---|
| `admin_switches_pkey` | Primary key | `PRIMARY KEY (name)` |

### `adoption_scans`

| Column | Type | Null | Default |
|---|---|---|---|
| `caller` | varchar(100) | no |  |
| `key` | varchar(100) | no |  |
| `fingerprint` | varchar(64) | no |  |
| `candidates` | jsonb | no |  |
| `items` | jsonb | no | `'{}'::jsonb` |
| `created_at` | timestamptz | no | `now()` |

| Constraint or index | Kind | Definition |
|---|---|---|
| `adoption_scans_pkey` | Primary key | `PRIMARY KEY (caller, key)` |
| `ix_adoption_scans_created_at` | Index | `btree (created_at)` |

### `analysis_sweeps`

| Column | Type | Null | Default |
|---|---|---|---|
| `cluster_id` | varchar(63) | no |  |
| `day` | date | no |  |
| `evaluated_at` | timestamptz | no |  |
| `status` | varchar(10) | no |  |
| `step` | varchar(5) | no |  |
| `namespaces` | integer | yes |  |
| `detail` | text | yes |  |

| Constraint or index | Kind | Definition |
|---|---|---|
| `ck_sweep_status` | Check | `CHECK (((status)::text = ANY ((ARRAY['complete'::character varying, 'partial'::character varying, 'failed'::character varying])::text[])))` |
| `analysis_sweeps_pkey` | Primary key | `PRIMARY KEY (cluster_id, day)` |

### `approval_notifications`

| Column | Type | Null | Default |
|---|---|---|---|
| `id` | bigint | no | `nextval('approval_notifications_id_seq'::regclass)` |
| `request_id` | varchar(40) | no |  |
| `channel` | varchar(40) | no |  |
| `kind` | varchar(20) | no |  |
| `recipients` | jsonb | no |  |
| `link_id` | varchar(64) | yes |  |
| `used_at` | timestamptz | yes |  |
| `sent_at` | timestamptz | no | `now()` |
| `detail` | jsonb | yes |  |

| Constraint or index | Kind | Definition |
|---|---|---|
| `approval_notifications_request_id_fkey` | Foreign key | `FOREIGN KEY (request_id) REFERENCES change_requests(request_id)` |
| `approval_notifications_pkey` | Primary key | `PRIMARY KEY (id)` |
| `idx_approval_notifications_request` | Index | `btree (request_id)` |

### `approvals`

| Column | Type | Null | Default |
|---|---|---|---|
| `id` | bigint | no | `nextval('approvals_id_seq'::regclass)` |
| `request_id` | varchar(40) | no |  |
| `approver_sub` | varchar(100) | no |  |
| `username` | varchar(100) | no |  |
| `groups` | jsonb | no |  |
| `comment` | text | no | `''::text` |
| `relayed_by` | varchar(100) | yes |  |
| `at` | timestamptz | no | `now()` |
| `counted_for` | varchar(100) | yes |  |
| `decision` | varchar(10) | no | `'approve'::character varying` |

| Constraint or index | Kind | Definition |
|---|---|---|
| `ck_approvals_decision` | Check | `CHECK (((decision)::text = ANY ((ARRAY['approve'::character varying, 'reject'::character varying])::text[])))` |
| `approvals_request_id_fkey` | Foreign key | `FOREIGN KEY (request_id) REFERENCES change_requests(request_id)` |
| `approvals_pkey` | Primary key | `PRIMARY KEY (id)` |
| `idx_approvals_request` | Index | `btree (request_id)` |
| `uq_approvals_person` | Unique index | `btree (request_id, approver_sub)` |

### `audit_events`

| Column | Type | Null | Default |
|---|---|---|---|
| `id` | bigint | no | `nextval('audit_events_id_seq'::regclass)` |
| `at` | timestamptz | no | `now()` |
| `actor_sub` | varchar(100) | no |  |
| `actor_username` | varchar(100) | no |  |
| `actor_client` | varchar(100) | no | `''::character varying` |
| `action` | varchar(60) | no |  |
| `target` | varchar(255) | no |  |
| `detail` | jsonb | yes |  |

| Constraint or index | Kind | Definition |
|---|---|---|
| `audit_events_pkey` | Primary key | `PRIMARY KEY (id)` |
| `idx_audit_at` | Index | `btree (at)` |

### `capacity_reports`

| Column | Type | Null | Default |
|---|---|---|---|
| `kind` | varchar(20) | no |  |
| `period_end` | date | no |  |
| `period_start` | date | no |  |
| `created_at` | timestamptz | no | `now()` |
| `summary` | jsonb | no |  |
| `body` | jsonb | no |  |

| Constraint or index | Kind | Definition |
|---|---|---|
| `ck_report_kind` | Check | `CHECK (((kind)::text = ANY ((ARRAY['rebalance'::character varying, 'placement-backtest'::character varying])::text[])))` |
| `ck_report_period` | Check | `CHECK ((period_start <= period_end))` |
| `capacity_reports_pkey` | Primary key | `PRIMARY KEY (kind, period_end)` |

### `capacity_reservations`

| Column | Type | Null | Default |
|---|---|---|---|
| `reservation_id` | uuid | no |  |
| `request_id` | varchar(40) | yes |  |
| `cluster_id` | varchar(63) | no |  |
| `namespace` | varchar(63) | yes |  |
| `zone` | varchar(63) | yes |  |
| `cpu` | numeric | no |  |
| `memory` | bigint | no |  |
| `pods` | integer | no |  |
| `target_cpu` | numeric | yes |  |
| `target_memory` | bigint | yes |  |
| `created_at` | timestamptz | no | `now()` |
| `expires_at` | timestamptz | no |  |
| `released_at` | timestamptz | yes |  |
| `released_why` | varchar(20) | yes |  |
| `placement_id` | varchar(40) | yes |  |
| `env` | varchar(20) | yes |  |
| `team` | varchar(63) | yes |  |
| `placed_by` | varchar(100) | yes |  |
| `restore` | boolean | no | `false` |

| Constraint or index | Kind | Definition |
|---|---|---|
| `ck_resv_amounts` | Check | `CHECK (((cpu >= (0)::numeric) AND (memory >= 0) AND (pods >= 0)))` |
| `ck_resv_released` | Check | `CHECK (((released_at IS NULL) = (released_why IS NULL)))` |
| `capacity_reservations_request_id_fkey` | Foreign key | `FOREIGN KEY (request_id) REFERENCES change_requests(request_id)` |
| `capacity_reservations_pkey` | Primary key | `PRIMARY KEY (reservation_id)` |
| `idx_resv_active` | Index | `btree (cluster_id) WHERE (released_at IS NULL)` |
| `idx_resv_request` | Index | `btree (request_id)` |
| `uq_resv_placement` | Unique index | `btree (placement_id) WHERE (placement_id IS NOT NULL)` |

### `capacity_snapshots`

| Column | Type | Null | Default |
|---|---|---|---|
| `cluster_id` | varchar(63) | no |  |
| `taken_at` | timestamptz | no |  |
| `scope` | varchar(80) | no |  |
| `interval_seconds` | integer | no |  |
| `source` | varchar(10) | no |  |
| `cpu` | jsonb | no |  |
| `memory` | jsonb | no |  |
| `pods` | jsonb | no |  |
| `storage` | jsonb | yes |  |
| `nodes` | jsonb | no |  |
| `complete` | boolean | no |  |
| `detail` | text | yes |  |

| Constraint or index | Kind | Definition |
|---|---|---|
| `ck_snapshot_detail` | Check | `CHECK ((complete = (detail IS NULL)))` |
| `ck_snapshot_source` | Check | `CHECK (((source)::text = ANY ((ARRAY['thanos'::character varying, 'api'::character varying])::text[])))` |
| `capacity_snapshots_pkey` | Primary key | `PRIMARY KEY (cluster_id, taken_at, scope)` |
| `idx_snapshots_cluster_taken` | Index | `btree (cluster_id, taken_at)` |
| `idx_snapshots_taken` | Index | `btree (taken_at)` |

### `change_requests`

| Column | Type | Null | Default |
|---|---|---|---|
| `request_id` | varchar(40) | no |  |
| `instance` | varchar(40) | no |  |
| `cluster_id` | varchar(63) | no |  |
| `namespace` | varchar(63) | no |  |
| `env` | varchar(20) | no |  |
| `plugin` | varchar(40) | no |  |
| `action` | varchar(20) | no |  |
| `status` | varchar(20) | no |  |
| `reason` | varchar(80) | yes |  |
| `justification` | text | yes |  |
| `team` | varchar(63) | yes |  |
| `plan` | jsonb | no |  |
| `plan_hash` | varchar(64) | no |  |
| `base_sha` | varchar(64) | yes |  |
| `requirement` | jsonb | yes |  |
| `requester` | jsonb | no |  |
| `requester_sub` | varchar(100) | no |  |
| `requester_kind` | varchar(8) | no |  |
| `requester_client` | varchar(100) | no |  |
| `requester_username` | varchar(100) | no |  |
| `idempotency_key` | varchar(100) | yes |  |
| `idempotency_fingerprint` | varchar(64) | yes |  |
| `pr` | jsonb | yes |  |
| `merge_sha` | varchar(64) | yes |  |
| `attempts` | integer | no | `0` |
| `created_at` | timestamptz | no | `now()` |
| `updated_at` | timestamptz | no | `now()` |
| `approved_at` | timestamptz | yes |  |
| `merged_at` | timestamptz | yes |  |
| `finished_at` | timestamptz | yes |  |
| `idempotency_sub` | varchar(100) | yes |  |

| Constraint or index | Kind | Definition |
|---|---|---|
| `ck_cr_cluster_id` | Check | `CHECK ((((cluster_id)::text COLLATE "C") ~ '^[A-Z][A-Z0-9_]{0,61}[A-Z0-9]$'::text))` |
| `ck_cr_idempotency_caller` | Check | `CHECK (((idempotency_key IS NULL) OR (idempotency_sub IS NOT NULL)))` |
| `ck_cr_requester_kind` | Check | `CHECK (((requester_kind)::text = ANY ((ARRAY['user'::character varying, 'service'::character varying])::text[])))` |
| `change_requests_pkey` | Primary key | `PRIMARY KEY (request_id)` |
| `idx_cr_namespace` | Index | `btree (cluster_id, namespace, created_at)` |
| `idx_cr_page` | Index | `btree (created_at DESC, request_id COLLATE "C")` |
| `idx_cr_status` | Index | `btree (status, created_at)` |
| `uq_cr_idempotency_caller` | Unique index | `btree (idempotency_sub, idempotency_key) WHERE (idempotency_key IS NOT NULL)` |
| `uq_cr_open_namespace` | Unique index | `btree (cluster_id, namespace) WHERE ((status)::text = ANY ((ARRAY['pending_approval'::character varying, 'approved'::character varying, 'pr_open'::character varying, 'applied'::character varying, 'merge_failed'::character varying, 'merged'::character varying, 'awaiting_prune'::character varying, 'sync_failed'::character varying])::text[]))` |

### `component_samples`

| Column | Type | Null | Default |
|---|---|---|---|
| `component` | varchar(20) | no |  |
| `pod` | varchar(253) | no |  |
| `sampled_at` | timestamptz | no |  |
| `figures` | jsonb | no |  |
| `previous_at` | timestamptz | yes |  |
| `previous` | jsonb | yes |  |

| Constraint or index | Kind | Definition |
|---|---|---|
| `ck_sample_previous` | Check | `CHECK (((previous_at IS NULL) = (previous IS NULL)))` |
| `component_samples_pkey` | Primary key | `PRIMARY KEY (component, pod)` |

### `expiration_notices`

| Column | Type | Null | Default |
|---|---|---|---|
| `id` | bigint | no | `nextval('expiration_notices_id_seq'::regclass)` |
| `cluster_id` | varchar(63) | no |  |
| `namespace` | varchar(63) | no |  |
| `expires_at` | varchar(10) | no |  |
| `threshold_days` | integer | no |  |
| `sent_at` | timestamptz | no | `now()` |
| `request_id` | varchar(40) | yes |  |
| `ok` | boolean | no | `true` |
| `detail` | text | no | `''::text` |

| Constraint or index | Kind | Definition |
|---|---|---|
| `expiration_notices_pkey` | Primary key | `PRIMARY KEY (id)` |
| `idx_expiration_notices_ns` | Index | `btree (cluster_id, namespace, expires_at, threshold_days)` |

### `jobs`

| Column | Type | Null | Default |
|---|---|---|---|
| `job_id` | bigint | no | `nextval('jobs_job_id_seq'::regclass)` |
| `kind` | varchar(40) | no |  |
| `request_id` | varchar(40) | yes |  |
| `cluster_id` | varchar(63) | no | `''::character varying` |
| `payload` | jsonb | yes |  |
| `run_after` | timestamptz | no | `now()` |
| `attempts` | integer | no | `0` |
| `last_error` | text | yes |  |
| `locked_until` | timestamptz | yes |  |
| `locked_by` | varchar(100) | yes |  |
| `done_at` | timestamptz | yes |  |
| `created_at` | timestamptz | no | `now()` |
| `lease_generation` | integer | no | `0` |

| Constraint or index | Kind | Definition |
|---|---|---|
| `jobs_request_id_fkey` | Foreign key | `FOREIGN KEY (request_id) REFERENCES change_requests(request_id)` |
| `jobs_pkey` | Primary key | `PRIMARY KEY (job_id)` |
| `idx_jobs_due` | Index | `btree (run_after) WHERE (done_at IS NULL)` |
| `uq_jobs_pending` | Unique index | `btree (kind, COALESCE(request_id, ''::character varying), COALESCE((payload ->> 'kind'::text), ''::text)) WHERE (done_at IS NULL)` |

### `jwks_keys`

| Column | Type | Null | Default |
|---|---|---|---|
| `issuer` | varchar(255) | no |  |
| `keys` | jsonb | no |  |
| `fetched_at` | timestamptz | no | `now()` |

| Constraint or index | Kind | Definition |
|---|---|---|
| `jwks_keys_pkey` | Primary key | `PRIMARY KEY (issuer)` |

### `kpi_exports`

| Column | Type | Null | Default |
|---|---|---|---|
| `month` | date | no |  |
| `kpi_id` | varchar(40) | no |  |
| `scope` | varchar(10) | no |  |
| `scope_value` | varchar(100) | no |  |
| `value` | double precision | yes |  |
| `unit` | varchar(10) | no |  |
| `samples` | integer | no |  |
| `exported_at` | timestamptz | no | `now()` |

| Constraint or index | Kind | Definition |
|---|---|---|
| `ck_kpi_export_samples` | Check | `CHECK ((samples >= 0))` |
| `ck_kpi_export_scope` | Check | `CHECK (((scope)::text = ANY ((ARRAY['instance'::character varying, 'cluster'::character varying, 'team'::character varying])::text[])))` |
| `ck_kpi_export_scope_value` | Check | `CHECK ((((scope)::text = 'instance'::text) = ((scope_value)::text = ''::text)))` |
| `kpi_exports_pkey` | Primary key | `PRIMARY KEY (month, kpi_id, scope, scope_value)` |

### `namespace_verdicts`

| Column | Type | Null | Default |
|---|---|---|---|
| `cluster_id` | varchar(63) | no |  |
| `namespace` | varchar(63) | no |  |
| `day` | date | no |  |
| `resource` | varchar(10) | no |  |
| `verdict` | varchar(30) | no |  |
| `kind` | varchar(8) | no |  |
| `evidence` | jsonb | no |  |

| Constraint or index | Kind | Definition |
|---|---|---|
| `ck_verdict_kind` | Check | `CHECK (((kind)::text = ANY ((ARRAY['ok'::character varying, 'info'::character varying, 'waste'::character varying, 'risk'::character varying])::text[])))` |
| `ck_verdict_resource` | Check | `CHECK (((resource)::text = ANY ((ARRAY['cpu'::character varying, 'memory'::character varying, 'pods'::character varying])::text[])))` |
| `namespace_verdicts_pkey` | Primary key | `PRIMARY KEY (cluster_id, namespace, day, resource, verdict)` |
| `idx_verdicts_cluster_day` | Index | `btree (cluster_id, day)` |
| `idx_verdicts_day` | Index | `btree (day)` |

### `operation_steps`

| Column | Type | Null | Default |
|---|---|---|---|
| `operation_id` | varchar(40) | no |  |
| `step` | varchar(80) | no |  |
| `item` | varchar(253) | no | `''::character varying` |
| `cluster_id` | varchar(63) | no | `''::character varying` |
| `phase` | varchar(20) | no | `'Pending'::character varying` |
| `attempts` | integer | no | `0` |
| `inputs` | jsonb | yes |  |
| `outputs` | jsonb | yes |  |
| `last_error` | text | yes |  |
| `started_at` | timestamptz | yes |  |
| `finished_at` | timestamptz | yes |  |
| `updated_at` | timestamptz | no | `now()` |

| Constraint or index | Kind | Definition |
|---|---|---|
| `ck_opstep_attempts` | Check | `CHECK ((attempts >= 0))` |
| `ck_opstep_finished` | Check | `CHECK (((finished_at IS NULL) = ((phase)::text = ANY ((ARRAY['Pending'::character varying, 'Running'::character varying, 'Waiting'::character varying])::text[]))))` |
| `ck_opstep_phase` | Check | `CHECK (((phase)::text = ANY ((ARRAY['Pending'::character varying, 'Running'::character varying, 'Waiting'::character varying, 'Succeeded'::character varying, 'Skipped'::character varying, 'Failed'::character varying, 'Error'::character varying, 'Stopped'::character varying])::text[])))` |
| `operation_steps_operation_id_fkey` | Foreign key | `FOREIGN KEY (operation_id) REFERENCES operations(operation_id)` |
| `operation_steps_pkey` | Primary key | `PRIMARY KEY (operation_id, step, item)` |
| `idx_opstep_active` | Index | `btree (phase, cluster_id) WHERE ((phase)::text = ANY ((ARRAY['Running'::character varying, 'Waiting'::character varying])::text[]))` |

### `operations`

| Column | Type | Null | Default |
|---|---|---|---|
| `operation_id` | varchar(40) | no |  |
| `template` | varchar(80) | no |  |
| `parameters` | jsonb | no |  |
| `engine` | varchar(20) | no |  |
| `run_name` | varchar(253) | no |  |
| `phase` | varchar(20) | no | `'Pending'::character varying` |
| `environments` | jsonb | yes |  |
| `started_by_sub` | varchar(100) | no |  |
| `started_by` | jsonb | no |  |
| `idempotency_key` | varchar(100) | yes |  |
| `idempotency_fingerprint` | varchar(64) | yes |  |
| `cancel_requested_by` | varchar(100) | yes |  |
| `cancel_requested_at` | timestamptz | yes |  |
| `report` | jsonb | yes |  |
| `started_at` | timestamptz | no | `now()` |
| `updated_at` | timestamptz | no | `now()` |
| `finished_at` | timestamptz | yes |  |

| Constraint or index | Kind | Definition |
|---|---|---|
| `ck_op_cancel` | Check | `CHECK (((cancel_requested_at IS NULL) = (cancel_requested_by IS NULL)))` |
| `ck_op_finished` | Check | `CHECK (((finished_at IS NULL) = ((phase)::text = ANY ((ARRAY['Pending'::character varying, 'Running'::character varying])::text[]))))` |
| `ck_op_idempotency` | Check | `CHECK (((idempotency_key IS NULL) = (idempotency_fingerprint IS NULL)))` |
| `ck_op_phase` | Check | `CHECK (((phase)::text = ANY ((ARRAY['Pending'::character varying, 'Running'::character varying, 'Succeeded'::character varying, 'Failed'::character varying, 'Error'::character varying, 'Stopped'::character varying])::text[])))` |
| `operations_pkey` | Primary key | `PRIMARY KEY (operation_id)` |
| `idx_op_active` | Index | `btree (phase) WHERE (finished_at IS NULL)` |
| `idx_op_started` | Index | `btree (started_at)` |
| `uq_op_idempotency` | Unique index | `btree (started_by_sub, idempotency_key) WHERE (idempotency_key IS NOT NULL)` |

### `policy_rejections`

| Column | Type | Null | Default |
|---|---|---|---|
| `id` | bigint | no | `nextval('policy_rejections_id_seq'::regclass)` |
| `day` | date | no |  |
| `first_at` | timestamptz | no | `now()` |
| `last_at` | timestamptz | no | `now()` |
| `count` | integer | no | `1` |
| `stage` | varchar(4) | no |  |
| `outcome` | varchar(8) | no |  |
| `problem` | varchar(60) | yes |  |
| `cluster_id` | varchar(63) | no |  |
| `env` | varchar(20) | no |  |
| `namespace` | varchar(63) | no |  |
| `plugin` | varchar(40) | no |  |
| `action` | varchar(40) | no |  |
| `request_id` | varchar(40) | yes |  |
| `username` | varchar(100) | no |  |
| `automated` | boolean | no |  |
| `findings` | jsonb | no |  |
| `fingerprint` | varchar(64) | no |  |

| Constraint or index | Kind | Definition |
|---|---|---|
| `ck_rej_count` | Check | `CHECK ((count >= 1))` |
| `ck_rej_outcome` | Check | `CHECK (((outcome)::text = ANY ((ARRAY['refused'::character varying, 'warned'::character varying])::text[])))` |
| `ck_rej_problem` | Check | `CHECK (((((stage)::text = 'plan'::text) AND ((outcome)::text = 'refused'::text)) = (problem IS NOT NULL)))` |
| `ck_rej_request` | Check | `CHECK (((((stage)::text = 'plan'::text) AND ((outcome)::text = 'refused'::text)) = (request_id IS NULL)))` |
| `ck_rej_stage` | Check | `CHECK (((stage)::text = ANY ((ARRAY['plan'::character varying, 'ci'::character varying])::text[])))` |
| `policy_rejections_request_id_fkey` | Foreign key | `FOREIGN KEY (request_id) REFERENCES change_requests(request_id)` |
| `policy_rejections_pkey` | Primary key | `PRIMARY KEY (id)` |
| `idx_rej_env_first` | Index | `btree (env, first_at, id)` |
| `idx_rej_last` | Index | `btree (last_at)` |
| `uq_rej_fingerprint_day` | Unique index | `btree (fingerprint, day)` |

### `recommendations`

| Column | Type | Null | Default |
|---|---|---|---|
| `recommendation_id` | uuid | no |  |
| `cluster_id` | varchar(63) | no |  |
| `namespace` | varchar(63) | no |  |
| `environment` | varchar(20) | no |  |
| `created_on` | date | no |  |
| `state` | varchar(12) | no | `'open'::character varying` |
| `direction` | varchar(10) | no |  |
| `current_size` | jsonb | no |  |
| `proposed_size` | jsonb | no |  |
| `freed` | jsonb | no |  |
| `evidence` | jsonb | no |  |
| `workloads` | jsonb | yes |  |
| `opted_in` | boolean | no |  |
| `request_id` | varchar(40) | yes |  |
| `state_at` | timestamptz | no | `now()` |
| `state_by` | varchar(100) | yes |  |
| `state_by_sub` | varchar(100) | yes |  |
| `dismissed_reason` | text | yes |  |
| `dismissed_until` | date | yes |  |
| `notified_on` | date | yes |  |

| Constraint or index | Kind | Definition |
|---|---|---|
| `ck_reco_applied` | Check | `CHECK ((((state)::text <> 'applied'::text) OR (request_id IS NOT NULL)))` |
| `ck_reco_direction` | Check | `CHECK (((direction)::text = ANY ((ARRAY['decrease'::character varying, 'increase'::character varying, 'mixed'::character varying])::text[])))` |
| `ck_reco_dismissed` | Check | `CHECK ((((state)::text <> 'dismissed'::text) OR ((dismissed_reason IS NOT NULL) AND (dismissed_until IS NOT NULL))))` |
| `ck_reco_state` | Check | `CHECK (((state)::text = ANY ((ARRAY['open'::character varying, 'applied'::character varying, 'dismissed'::character varying, 'superseded'::character varying, 'expired'::character varying])::text[])))` |
| `recommendations_request_id_fkey` | Foreign key | `FOREIGN KEY (request_id) REFERENCES change_requests(request_id)` |
| `recommendations_pkey` | Primary key | `PRIMARY KEY (recommendation_id)` |
| `idx_reco_cluster_state` | Index | `btree (cluster_id, state)` |
| `idx_reco_namespace` | Index | `btree (cluster_id, namespace, created_on)` |
| `uq_reco_open` | Unique index | `btree (cluster_id, namespace) WHERE ((state)::text = 'open'::text)` |

### `request_events`

| Column | Type | Null | Default |
|---|---|---|---|
| `id` | bigint | no | `nextval('request_events_id_seq'::regclass)` |
| `request_id` | varchar(40) | no |  |
| `at` | timestamptz | no | `clock_timestamp()` |
| `event` | varchar(40) | no |  |
| `status` | varchar(20) | yes |  |
| `by` | varchar(100) | no |  |
| `note` | text | no | `''::text` |
| `detail` | jsonb | yes |  |

| Constraint or index | Kind | Definition |
|---|---|---|
| `request_events_request_id_fkey` | Foreign key | `FOREIGN KEY (request_id) REFERENCES change_requests(request_id)` |
| `request_events_pkey` | Primary key | `PRIMARY KEY (id)` |
| `idx_decision_page` | Index | `btree (at DESC, request_id COLLATE "C") WHERE ((event)::text = ANY ((ARRAY['approved'::character varying, 'plan_auto_approved'::character varying, 'rejected'::character varying])::text[]))` |
| `idx_request_events_request` | Index | `btree (request_id, id)` |

### `webhook_deliveries`

| Column | Type | Null | Default |
|---|---|---|---|
| `provider` | varchar(20) | no |  |
| `delivery_id` | varchar(100) | no |  |
| `event` | varchar(60) | no |  |
| `received_at` | timestamptz | no | `now()` |
| `outcome` | varchar(10) | no |  |
| `request_id` | varchar(40) | yes |  |
| `reason` | text | no |  |

| Constraint or index | Kind | Definition |
|---|---|---|
| `ck_webhook_outcome` | Check | `CHECK (((outcome)::text = ANY ((ARRAY['queued'::character varying, 'ignored'::character varying])::text[])))` |
| `ck_webhook_queued_request` | Check | `CHECK ((((outcome)::text = 'ignored'::text) OR (request_id IS NOT NULL)))` |
| `webhook_deliveries_request_id_fkey` | Foreign key | `FOREIGN KEY (request_id) REFERENCES change_requests(request_id)` |
| `webhook_deliveries_pkey` | Primary key | `PRIMARY KEY (provider, delivery_id)` |
| `idx_webhook_received` | Index | `btree (received_at)` |
<!-- schema:end -->
