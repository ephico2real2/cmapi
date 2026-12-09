# Story #26, criterion 3: the built-in operations engine

The criterion: "Built-in cluster-onboard, rebuild-verify, reconcile and tier re-render operations report progress, survive
retries and honor approvals; optional workflow engines are not required." This record holds the decisions the design left
open, each with the source it rests on. The design itself is docs/02, "Optional integrations: sync signal, operations, events"
("One step library, any engine", the OperationsEngine Protocol, "Built-in engine", the four rules), "Changing a tier", and
"Onboarding becomes shorter"; docs/07 gives the template catalogue and the operations table. It is built as written; nothing
here reopens it.

Written by the implementer (Opus 5.5, high) on 2026-12-01. Every source below was fetched that day.

## What is built in this first slice

- The built-in engine (`cmapi/src/cmapi/core/operations.py`): steps run in the cmapi worker as jobs of kind `operation_step`,
  with their state in PostgreSQL (`operations`, `operation_steps`, migration `0013`).
- The step library and four templates (`cmapi/src/cmapi/ops/`): tiers-rerender and rebuild-verify end to end; reconcile and
  cluster-onboard as far as what they need is built (D12).
- The Operations API (`cmapi/src/cmapi/routers/operations.py`): `POST /api/v1/operations`, `GET /api/v1/operations`,
  `GET /api/v1/operations/{id}`, `POST /api/v1/operations/{id}:cancel`, each needing `operations:run`.
- Not built: the Argo Workflows and Tekton adapters, which the criterion does not need; a screen (the mockup has none).

## D1. An engine with no adapter answers 503; reads go on

docs/02, "Failure isolation": "If the configured engine is unreachable at startup, cmapi starts anyway and stays ready. POST
/api/v1/operations returns 503 operations-engine-unavailable until the engine comes back." This build has no adapter for
`argo-workflows` or `tekton`, so an instance whose integrations.yaml names one starts and is ready, and every start is 503
`operations-engine-unavailable` (`UnavailableEngine`). A value that integrations.yaml cannot hold (`airflow`, or
`maxConcurrentSteps: 0`) stops the start, as a bad `delivery.mode` does (`OperationsSettings.from_integrations`). A run the
built-in engine started keeps running if integrations.yaml later names another engine (`Operations.builtin`).

## D2. One job per step row, one scheduler

docs/02, "Built-in engine": "Each step is a job of kind operation_step in the existing jobs table, and its state lives in
operation_steps, so a worker restart resumes where it stopped. Retries follow the template's retry block. A fan-out step gets
one row per item, capped per cluster." So:

- Each row that is due has one pending `operation_step` job. Its `payload.kind` is `<operation>/<step>/<item>`, so the existing
  `uq_jobs_pending` index keeps it to one.
- One function moves every run (`advance`), under one advisory lock for the engine. It creates the rows of the steps whose
  `after` steps all ended Succeeded or Skipped, starts Pending rows within the caps, and ends a run with nothing in flight.
- A row that waits on something outside the engine (a request, an import, a retry's backoff) is `Waiting`, with its next job
  queued for later. `maxConcurrentSteps` (integrations.yaml, default 4) counts only the rows `Running` across every run: the
  jobs that are due or running now. docs/02: "separate from request jobs, so operations never starve them". A run of 500
  namespaces therefore never puts 500 due jobs ahead of the request jobs.
  A Waiting row's poll, and the next attempt of a retry after its backoff, run without taking a slot (review of #774,
  reviewer 1's finding 6, not taken): each is the row's one job, a fan-out's `parallelism` bounds how many rows of a run
  wait, and a second job to admit each poll would double the jobs the cap is there to keep down.

## D3. The step's identity: delegation, not impersonation

docs/02, rule 4: "Steps call cmapi as svc-cmapi-workflows, and every request they open records both that client and the person
who started the operation." On the built-in engine a step runs in the worker, with no token. RFC 8693, section 1.1
(<https://www.rfc-editor.org/rfc/rfc8693.html>): "With delegation semantics, principal A still has its own identity separate
from B", where impersonation makes A "indistinguishable from B in that context". cmapi takes the delegation side:

- The step acts as `svc-cmapi-workflows` (`StepContext.actor`), a service identity of its own, holding the roles of the token
  that started the run (stored in `operations.started_by`). A step can do no more than its starter could, in the environments
  where the starter could (a confused deputy is not possible), and a plan checks `namespaces:write` against those roles.
- Each request it opens has the starter as its requester and the step's client as the sender
  (`Pipeline.plan_namespace(starter, ..., submitted_by=actor)`): `requester_username` and `requester_sub` are the starter's,
  `requester_kind` is `service`, `requester_client` and `requester.submittedByClient` are `svc-cmapi-workflows`, and
  `automated` is true.
- The plan checks the starter as it checks the starter's own request (review of #774): the permission, and the identity
  rules of `resolve_requester` (a token with no `employee_id` where the instance requires one is 422 `identity-incomplete`,
  and the step's row is Failed with it).
- The approval rules decide the request twice (`ApprovalRules.decide`, review of #774): as sent (`automated` true,
  `requesterClient` `svc-cmapi-workflows`, the operation's `reason`), and as the starter's own request (the plan's
  `starterApprovalFacts`: the starter's `automated` and client, and no `reason`). The request must satisfy both: where both
  need approvers, every slot of each, with the larger count in a group both name. So an operation never gets an approval
  that the starter's own request would not get. An auto-approval policy that names `svc-cmapi-workflows` in
  `requester.clients`, or the operation's reason in `match.reason`, cannot approve alone what the starter's request needs a
  person for. A rule that reads the sender can still add approvers to an operation's requests. This is the delegation of
  RFC 8693, section 1.1: "while B may have delegated some of its rights to A, any actions taken are being taken by A
  representing B" (fetched 2026-12-01); the rights are B's, the starter's, and no more.
- The plan of an operation's change carries the `missing_required_key` warning of a namespace that lacks a required key,
  as the starter's own PATCH does, so the warning guard of auto-approval holds for both (`Pipeline._plan_namespace`).
- The approval ledger refuses the requester's subject as an approver, so the starter cannot approve the requests of the run
  where the environment forbids self-approval. docs/01, "Approval of record": the approver is "not the person who started the
  operation". Where an environment allows self-approval (rnd and dev in the examples), the same rule as for a person's own
  request applies.
- Limitation, recorded: roles are those of the token at the start. A role removed from the starter later does not stop a run
  already started; an operator cancels it.

## D4. Retries: Argo's retryStrategy, and what is retried

The template's `retry: {limit: 3, backoff: 30s, factor: 2}` (docs/02) follows Argo Workflows' RetryStrategy, read from the
source (<https://github.com/argoproj/argo-workflows/blob/main/pkg/apis/workflow/v1alpha1/workflow_types.go>): `Limit` "is the
maximum number of retry attempts [...] It does not include the original [...]; the maximum number of total attempts will be
limit + 1"; `Backoff.Duration` "is the amount to back off"; `Backoff.Factor` "is a factor to multiply the base duration after
each failed retry". So a step is tried at most 4 times, waiting 30, 60 and 120 seconds (`Retry.delay`).

What is retried, and what is not:

| The step | The row |
|---|---|
| raises `StepRefused` (a step that is not built, a refusal the same call would give again) | Failed, no retry |
| raises a problem with a 4xx status other than 409 and 412 (policy-violation, capacity-exceeded, not found) | Failed, no retry: the same plan gives the same answer |
| raises a 5xx problem (git-unavailable, cluster-unreachable, validator-busy), a 409, a 412, or any other exception | Waiting, `attempts` + 1, `last_error`, the next job after the backoff; Failed past the limit |
| rolls back the whole transaction (RequestRepo.insert does on a lost race for the namespace lock) | the exception goes to the worker, which retries the job as it does every job (`worker.py`, BACKOFF): nothing of the step was kept |

A worker that fails a job's own bookkeeping five times (`MAX_ATTEMPTS`) ends the row `Error` (`job_gave_up`), so the run ends
instead of showing Running for ever.

## D5. Surviving a worker that dies mid-step

Three things hold together:

1. A step runs in its job's transaction. What it writes (a request, its outputs) and its row's new phase commit together, or not
   at all. A worker that dies before the commit leaves nothing.
2. The job's lease (`jobs.locked_until`) runs out, and another worker claims the same job. The fencing token
   (`lease_generation`, `JobRepo.assert_lease`) refuses the commit of a worker that lost its lease.
3. A step that opens a request finds the one it opened before: each row has its own Idempotency-Key (`<operation>/<step>/<item>`,
   under the subject `svc-cmapi-workflows`), and the step looks it up first (`RequestRepo.by_idempotency`). A step that waits
   reads the request ID from its own outputs.

`test_a_worker_that_dies_mid_step_leaves_the_step_to_the_next_worker_and_one_request_is_opened` proves it: the first worker
opens the request and dies before its commit; the next worker claims the job when the lease runs out; one request is opened.

## D6. Cancel

The long-running operations contract (<https://github.com/googleapis/googleapis/blob/master/google/longrunning/operations.proto>,
CancelOperation): "The server makes a best effort to cancel the operation, but success is not guaranteed", and "On successful
cancellation, the operation is not deleted". Argo Workflows' `argo stop` (<https://argo-workflows.readthedocs.io/en/latest/cli/argo_stop/>):
"Stop a workflow but still run exit handlers". So `:cancel` records who asked and when, and the run is kept:

- No new step starts. A Pending row is Stopped at once, and so is a Waiting row that no job holds. A row whose job runs at that
  moment is Stopped by its job, before it calls the step again.
- The run ends `Stopped` once no row is in flight; in the common case that is in the cancel's own answer.
- A request that a step opened is not cancelled: it is an ordinary request, which its requester or an operator cancels on its
  own (`POST /api/v1/requests/{id}:cancel`). The report lists it. Cancelling an approval in flight behind people's backs would
  be a decision the person who cancels the run did not make.
- A cancel of a run that ended is 409 `invalid-transition`. No template had an exit handler in this slice (D12); since #765 a template's exit step runs after a cancel, and the cancel does not stop it (docs/reviews/2026-12-08-issue-765, D9).

## D7. How a waiting step ends with its request

docs/02, rule 3: "a step that needs approval opens a cmapi request and polls it, and people approve in the PR". docs/07: it
"polls GET /api/v1/requests/{id} with backoff until it is synced or terminal". The step reads the request's state every 30
seconds (`wait_for_request`):

| The request | The row | Why |
|---|---|---|
| `synced` | Succeeded | the change is on the cluster |
| `rejected`, `cancelled`, `timeout` | Skipped, `outcome` names it | the approval path ended it: a decision, or none in time. A rejected re-render is a person's call, not the engine's failure |
| `failed`, `superseded`, `reverted` | Failed | the delivery failed |
| any open state, `sync_failed` and `merge_failed` among them | Waiting | a person can still `:retry` it |

A tiers-rerender whose namespace another request holds waits for it (docs/07: "the step treats 409 as wait and retry"), and
one whose Git folder is already current (422 `no-change`) is Skipped with `outcome: current`.

## D8. No `operation_id` column on `change_requests`

docs/07 adds `change_requests.operation_id`; docs/02's built-in engine does not. The request a step opens is in the step's
`outputs.requestId`, and the request records the step's client and the starter (D3), so the table of every write is not touched.
A later screen that lists a request's operation can add the column then, as an expand-only migration.

## D9. Who may read and cancel a run

docs/02 names `operations:run` for the start. The reads and the cancel need it too, where the run acts: every environment a
tiers-rerender names, the environment of the cluster of rebuild-verify and cluster-onboard, and every environment (an
unrestricted grant) for reconcile, which acts on the whole instance, and for a cluster that clusters.yaml does not name yet.
This is how `POST /api/v1/clusters/{id}:probe` treats an import with no environment (`routers/me.py`). The list shows only the
runs the caller may read. reconcile pauses auto-approval, an admin's switch (`approvals:pause`), so its start also needs that
permission (the template's `permissions`).

## D10. Fan-out, batches and the per-cluster cap

A fan-out step names the step that lists its items with `withParam: "{{steps.<step>.outputs.items}}"`, Argo's own key: "WithParam
expands a step into multiple parallel steps from the value in the parameter, which is expected to be a JSON list"
(workflow_types.go). `parallelism` caps the items in flight at once (Argo's WorkflowSpec `parallelism`: "limits the max total
parallel pods that can execute at the same time"; <https://argo-workflows.readthedocs.io/en/latest/fields/>), and `perCluster`
caps them per cluster. tiers-rerender maps docs/02's `batchSize` (default 20) to `parallelism` and `maxOpenPerCluster` (default
5) to `perCluster`: at most 20 of the run's requests open at once, at most 5 on one cluster. An item is in flight from its
start until its request ends.

## D11. Templates ship with the build

docs/02: "An operation template is data in config/operations/. Its steps are Python functions in cmapi.ops". A template names
steps by their functions, so a template and the functions it names must change together. The templates are data in the package
(`cmapi/src/cmapi/ops/templates/*.yaml`, in `pyproject.toml`'s package data), parsed and checked when the process starts: an
unknown key, a step after a step that does not come before it, a reference to no step or parameter, or a step with no function
stops the start (`parse_template`). An instance does not override them in this slice.

## D12. What is not built, and where it stops

| Template | Step | Today | Issue |
|---|---|---|---|
| cluster-onboard | propose-registry | Skipped when clusters.yaml names the cluster; refuses otherwise. `POST /api/v1/admin/clusters:propose` is not built, and which repository holds clusters.yaml is an owner decision | #761 |
| cluster-onboard | smoke-test | built (#765): a namespace of its own created and deleted through ordinary requests, each waited on until synced (docs/reviews/2026-12-08-issue-765) | #765 |
| cluster-onboard | preflight | checks the import: connected, no finding (with the Thanos grants, #724). Thanos retention and the root Application's sync are listed as not checked | #763 |
| reconcile | rebuild-requests | succeeds when every bot branch and pull request has its request; refuses when find-unrecorded lists any (a security design: a rebuilt row is an approved request made from Git text) | #762 |
| every template | `onExit` | built with #765: the exit step runs once every other step has ended, a cancel included, and cluster-onboard's `cleanup` removes what its smoke test left (docs/02's `onExit: cleanup` was for the bootstrap Secret, which left cluster-onboard for the baseline) | #765 |

A step that is not built refuses with its issue's number in `last_error`, so a run stops there and says why; it never reports
a pass for what it did not do.

## D13. The start's Idempotency-Key

draft-ietf-httpapi-idempotency-key-header-07, section 2.3 (<https://datatracker.ietf.org/doc/html/draft-ietf-httpapi-idempotency-key-header-07>):
"The resource SHOULD define such expiration policy and publish it in the documentation"; section 2.4: "An idempotency fingerprint
MAY be used in conjunction with an idempotency key". The start requires the header. The key is kept with its run, with a
fingerprint of the template and the parameters: the same caller, key and body get the run it started for as long as the run is
kept; the same key with another body is 409 `idempotency-replay`. The header's description in the API says so.

A replay is a read of the run, so it is checked as `GET /api/v1/operations/{id}` is (D9): `operations:run`, and the
template's own permissions, where the stored run acts, before the run or its ID is returned (review of #774). The key is
read under the engine's lock, so two starts with one key at the same moment start one run and both answer with it.

## D14. Smaller choices

- Operation IDs are `op-YYYYMMDD-<8 hex>`, random like a placement's ID, so a start takes no day lock.
- The OperationsEngine Protocol (`core/ports.py`) is synchronous, as the rest of cmapi is, with docs/02's `available`, `submit`
  and `cancel`; the built-in engine writes its own state, so it has no `watch`.
- tiers-rerender selects the outdated namespaces from the same watch cache that `GET /api/v1/quotas` reads for `tierOutdated`;
  each plan then reads Git, as every plan does. A cluster that cannot be read is retried, never taken as having none. A
  namespace with no ResourceQuota that cmapi rendered (an adopted one) is not selected.
- "a decrease below current use is skipped": the live quota's `status.used` against the plan's new hard values, through
  `TierCatalog.compare`'s `below_used`.
- A step about a cluster runs only while the cluster is in the environments recorded at the start (`operations.environments`,
  D9); a cluster that clusters.yaml moved to another environment since fails the step, so a report is never read under an
  environment's grant that no longer covers its cluster (review of #774).
- A step's Idempotency-Key is `<operation>/<step>/<item>` when that fits the 100 characters of
  `change_requests.idempotency_key`, and `op-step:` with its SHA-256 otherwise (a cluster ID and a namespace are up to 63
  characters each).
- The report lists the steps in the template's order, then the items by name.
- The requests a run opens do not take tokens from the team's rate-limit bucket (`team_request`, #689), which counts the writes
  of callers of the API. A run is bounded by its own caps instead: `batchSize` and `maxOpenPerCluster` (D10).
- The locks, in one order everywhere: a step's job locks its own row, then the engine's advisory lock, then the runs' rows; a
  cancel takes the engine's lock before its run's row. A scheduler pass touches only Pending rows and the Waiting rows it can
  lock without waiting (`SKIP LOCKED`), never a row whose job runs (`lock_engine`).
- rebuild-verify reads each folder against the cluster with the read that ends a request (`read_plan`, #751), each object
  read live from the API server and never from the watch cache (#753 B4), not Argo CD's
  sync status: "a deliverer's report is never the proof" (docs/02, "Delivery modes and the read that ends a request").

## Tests

`cmapi/tests/service/test_operations_26.py`, on the service suite's fakes (no cluster): start and progress; the approval-gated
step waiting until a platform approver approves; a decrease below use skipped; a rejection reported; a retry with backoff, and a
step out of retries; a worker that dies mid-step; batchSize and cancel; 403 without `operations:run` and outside the
environment; the refusals at the start; the Idempotency-Key; 503 `operations-engine-unavailable`; a bad integrations.yaml;
`maxConcurrentSteps`; rebuild-verify's drift report; reconcile; cluster-onboard; migration `0013`'s constraints, up and down.
