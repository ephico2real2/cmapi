# #765: cluster-onboard's smoke-test, and the cleanup that runs after it

Part of story #26, criterion 3. Closes #765. Designed and built by the implementer (Opus 5.5) on 2026-12-08, from the files
on `origin/main` 4ff330a3 and the sources below, each fetched that day. Reviews: not yet.

## What the design already says

- docs/02, "Onboarding becomes shorter", step 5: "smoke-test: an rnd namespace is created, synced and deleted."
- docs/07, the Argo design of the same template, line 187: `smoke-test  # rnd namespace: create, wait synced, delete, wait
  synced`; line 28: cluster onboarding needs "Ordered steps with retries, a wait for merge, a smoke test, and cleanup on
  failure".
- docs/02's template (line 2676) ends with `onExit: cleanup`, and its OperationsEngine Protocol says of `cancel`: "stop;
  onExit still runs". docs/07: `:cancel` "sets the Workflow's shutdown to Stop so exit handlers still clean up".
- docs/02, rule 1 of every engine: "Steps change managed objects only by calling cmapi" (an ordinary request: plan, approval
  rules, pull request). Rule 4: "Steps call cmapi as svc-cmapi-workflows, and every request they open records both that
  client and the person who started the operation."
- docs/01, line 580: "Namespaces are rendered with the Argo CD sync option Prune=confirm, so every namespace delete, by
  request or by expiry, waits for an operator." Line 894 gives the reason: "A bad commit or renderer bug cannot remove
  namespaces and their data."
- #26's design record (docs/reviews/2026-12-01-issue-26-operations/design.md): D3 delegation, D5 a dead worker, D6 a cancel
  does not cancel the requests a run opened, D7 how a wait ends, D12 "it never reports a pass for what it did not do".

## Outside sources (fetched 2026-12-08)

- Argo Workflows, exit handlers (<https://argo-workflows.readthedocs.io/en/latest/walk-through/exit-handlers/>): "An exit
  handler is a template that always executes, irrespective of success or failure, at the end of the workflow", used for
  "cleaning up after a workflow runs".
- `argo stop` (<https://argo-workflows.readthedocs.io/en/latest/cli/argo_stop/>): "Stop a workflow but still run exit
  handlers".
- Argo's controller (`workflow/controller/operator.go`, main): the workflow is not finalized until the onExit node is
  fulfilled, and then "if main workflow succeeded, but the exit node was unsuccessful the workflow is now considered
  unsuccessful" (Failed for a failed exit node, Error for an errored one); a main run that failed keeps its own phase.
- Kubernetes e2e framework (`test/e2e/framework/test_context.go`, `framework.go`): a test namespace is made from a base name
  and a random part, and `--delete-namespace` ("If true tests will delete namespace after completion") and
  `--delete-namespace-on-failure` ("If true, framework will delete test namespace on failure") both default to true. The
  framework deletes only the namespaces it created.
- Argo WorkflowTemplates (<https://argo-workflows.readthedocs.io/en/latest/workflow-templates/>): "definitions of
  `Workflows` that live in your cluster"; arguments passed at submission "will be merged with workflow template arguments".
  The data a site fixes once lives with the template the site owns; a run passes only what changes per run.

## Decisions

**D1. One step, four moves.** `smoke-test` opens a namespace create, waits for it to be synced, opens the delete of that
namespace, and waits for the delete to be synced (docs/07). One step, so a retry, a dead worker or a poll resumes from the
row's own outputs: `namespace`, `createRequestId`, `deleteRequestId`.

**D2. Its environment is the cluster's.** A namespace takes the environment of its cluster (`Pipeline._plan_namespace`:
`env = st.policy.environment`); no request can choose another. docs/02's "rnd" is the example cluster's environment. On a
prod cluster the smoke namespace is a prod namespace, approved as one.

**D3. Its name.** `cmapi-smoke-<the 8 hex of the operation ID>`, so a step that runs again computes the same name, wrapped in
the instance's naming rules: `<value>-` in front when metadata-keys.yaml has a namespacePrefix key (its value from the
configured labels), `-<value>` behind when it has a namespaceSuffix key (its filled value, the environment on CRC). On CRC:
`abc-cmapi-smoke-3f9a1c2e-dev`. A name longer than 63 characters is refused before anything is opened.

**D4. Its labels, annotations and tier come from the instance: `integrations.yaml operations.smokeTest`.** The required
keys of metadata-keys.yaml differ per instance (team and team DL in the examples; mnemonic, line of business and critical
level on CRC), so cmapi cannot make them up, and an example value is not a rule. The values are the platform team's, set once
per instance, as the site's WorkflowTemplate would hold them under Argo. They are checked by the create's plan exactly as a
person's create is: a missing or wrong key fails the step with each key named. Run parameters were weighed and not chosen: the
approved Admin tab starts cluster-onboard with `cluster-id` alone (`cmapi-portal-ui/src/portal/admin.ts`, TEMPLATES), so a
portal start could never pass; the engine has no map-valued parameter type; and the operator would retype the same values on
every onboarding. Absent, the block is empty, which passes on an instance with no required key.

**D5. Who asks: delegation, as every step.** The create is `plan_namespace(starter, ..., submitted_by=svc-cmapi-workflows)`
(#26 D3). `plan_delete` gains the same `submitted_by`: the delete records the starter as requester and the workflow client as
sender, and `starterApprovalFacts` make the rules decide it twice, so the smoke test never gets an approval the starter's own
delete would not. Both requests carry reason `operation:cluster-onboard`.

**D6. The prune is an operator's, as every delete's.** docs/01 decides it ("every namespace delete [...] waits for an
operator"), and in argocd mode cmapi cannot confirm at all: the confirmation is made in Argo CD, and cmapi writes nothing to
Argo CD. So the smoke test waits in `awaiting_prune` with a note that says how to confirm in the cluster's mode (apply:
`POST /api/v1/admin/prune:confirm`; argocd: in Argo CD; gitops: the deliverer removes it). A smoke test that confirmed its own
prune would change docs/01's rule; that would be the owner's decision, and nothing here needs it.

**D7. How a wait ends.** `synced` moves on. Unlike a re-render (#26 D7), a smoke request that ends `rejected`, `cancelled` or
`timeout` fails the step: a smoke test that did not run proved nothing, and D12 says a step "never reports a pass for what it
did not do". `failed`, `superseded` and `reverted` fail it as they do a re-render. Every other state waits, `sync_failed` and
`merge_failed` included, with the request's last event and what a person does (`:retry`, `:revert`). Retrying the request
resumes the smoke test in the same run.

**D8. It never touches a namespace it did not create.** Before the create: the name must be in neither Git nor the cluster,
or the step is refused (a managed namespace on the cluster that Git lacks would otherwise pass the create's plan). Before the
delete: Git's Namespace must still carry `cmapi.net/request-id` of the smoke create, and no other request may hold it;
otherwise the step fails and the namespace is left as it is, named in the report.

**D9. Cleanup is the template's exit step (`onExit: cleanup`).** Built in the engine with Argo's semantics: once every row of
the run is final, whatever the end and also after a cancel, the exit step's row is made and run; a cancel does not stop it;
the run ends when it ends. The run's phase is its main rows', except that a run whose main rows succeeded and whose exit step
failed is Failed (Error for Error), as operator.go decides. `cleanup` reads the smoke-test row's outputs:

| What it finds | It |
|---|---|
| no smoke create | is Skipped: nothing was created |
| a smoke delete that is synced when cleanup first runs | is Skipped: the smoke test removed its namespace |
| a smoke create that ended without reaching the cluster (rejected, cancelled, timeout, failed, superseded), or reverted (its revert's own request removes the folder) | is Skipped, naming it |
| a smoke create still open | waits for it to end, with the note that its requester may cancel it. It does not cancel it: #26 D6 holds, a run's end does not decide a request's |
| a synced smoke create with no delete | opens the delete through D8's checks, and waits for it |
| a smoke delete still open | waits for it (an operator confirms the prune, D6), and is Succeeded once it is synced |
| a smoke delete that ended otherwise | fails, naming the namespace that remains and how to delete it |

**D10. No step timeout.** Every wait is the wait of a request, which cmapi already bounds (the approval rules' timeoutHours;
`delivery.syncTimeout`) or alerts on as an operator's wait (`CmapiSyncStuck`, `CmapiMergeFailed`, `CmapiPruneStuck`,
`deploy/helm/cmapi/templates/monitoring.yaml`). A step timeout on top would only fail a run whose requests are still
legitimately waiting (prod: 48 hours for each approval). A cancel is the way out, and cleanup then removes what was made.

**D11. The report names the requests.** A single step's `outputs.requests` (`{"create": ..., "delete": ...}`) goes into its
step's entry of the run's report, so a run's report names the smoke test's two requests (the issue's proof).

**D12. One Idempotency-Key per request a row opens.** `<operation>/<step>/<item>#create` and `#delete` (hashed past 100
characters, as `StepContext.key`). The request IDs are written to the row's outputs in the transaction that opens them; the
key lookup (`by_idempotency`, held 24 hours) is the fallback only.

## Where it is built

- `core/operations.py`: `onExit` in the template (one step name, a function of the library); the exit row made in
  `_create_ready_rows` once nothing is in flight, never stopped by a cancel (`_create_ready_rows`, `run_step`); the run's phase
  in `_end_if_done`; `StepContext.key_for`; `requests` in `build_report`; `OperationsSettings.smoke_test`.
- `core/pipeline.py`: `plan_delete(..., submitted_by=)`.
- `ops/__init__.py`: `smoke-test` and `cleanup`; `ops/templates/cluster-onboard.yaml`: `notBuilt` removed, `onExit: cleanup`.
- Configuration: `integrations.yaml operations.smokeTest`; the chart's `operations.smokeTest` value; kind's and CRC's plain
  manifests with values their metadata-keys.yaml accepts.
- Docs: docs/02 (onboarding, step library, built-in engine), docs/18 (the new key), docs/08, #26's design record (D12 row).

## Tests

`cmapi/tests/service/test_cluster_onboard_smoke_765.py` (the service suite's fake cluster, apply mode; each drives the API and
the worker's jobs):

| Test | What it proves |
|---|---|
| `test_cluster_onboard_runs_to_succeeded_and_its_report_names_both_smoke_requests` | The issue's proof: the create (auto-approved as opal's own small dev create is) and the delete (one approver-platform approval, then the operator's prune) both reach synced; the run is Succeeded; its report names both; cleanup is Skipped; the namespace is gone; both requests record opal and svc-cmapi-workflows |
| `test_a_smoke_create_that_fails_its_sync_waits_for_a_retry_and_the_run_goes_on` | The sync timeout: sync_failed waits, the note names `:retry` and `:revert`; a retry resumes the run |
| `test_a_rejected_smoke_delete_fails_the_run_and_names_what_remains` | D7: a rejection fails the step; cleanup asks nothing again and names what remains |
| `test_cancel_while_the_delete_waits_for_its_prune_leaves_the_cleanup_to_finish_it` | D9: the exit step runs after a cancel, waits on the smoke test's own delete, and the run ends Stopped |
| `test_cancel_before_the_delete_leaves_the_cleanup_to_open_it` | D9: cleanup waits for an open create, then opens and sees the delete through |
| `test_a_smoke_name_that_the_cluster_holds_already_is_refused_and_nothing_is_opened` | D8: a managed namespace on the cluster that Git lacks is refused |
| `test_a_smoke_namespace_that_another_request_changed_is_left_as_it_is` | D8: a namespace another request wrote is left alone by both steps |
| `test_a_delegated_delete_needs_what_the_starters_own_delete_needs` | D5: `plan_delete(submitted_by=)` is decided twice; a person's delete is as before |
| `test_an_exit_step_that_fails_fails_a_run_that_succeeded`, `test_the_exit_step_runs_after_a_step_failed_and_the_run_keeps_its_phase`, `test_a_cancel_does_not_stop_the_exit_step`, `test_on_exit_names_a_function_under_a_name_no_step_has` | D9 in the engine |
| `test_operations_smoke_test_is_read_and_checked`, `test_the_smoke_name_takes_the_instances_name_ends` | D4 and D3, the latter on CRC's own metadata-keys.yaml and smokeTest block |

`cmapi/tests/service/test_operations_26.py::test_cluster_onboard_with_no_smoke_metadata_stops_at_the_smoke_create_and_names_each_key`
replaces the test that pinned the run's Failed end at smoke-test's `notBuilt`: with no `operations.smokeTest`, the create is
refused, each missing key named, nothing is opened, and cleanup is Skipped.

### Measured (2026-12-08, the service suite on PostgreSQL 16, no cluster)

- Before, on `origin/main` 4ff330a3 with these tests copied in: the 15 new and changed tests fail, 12 failed and 3 errors (the
  exit-step fixture cannot parse `onExit`).
- After: `test_cluster_onboard_smoke_765.py` and `test_operations_26.py`, 36 passed. With them, `test_operations_review_774`,
  `test_onboard_preflight_763`, `test_reconcile_rebuild_762`, `test_api_docs` (the committed contract), `test_plain_manifests`,
  `test_review_g_chart`, `test_helm_metadata_values`, `test_namespace_contract_479`, `test_doc_citations`,
  `test_cluster_delivery_968` and `test_flow`: 423 passed. The core tests that read the plain manifests' configuration: 82
  passed, 18 skipped. The portal's `tests/api/portal-admin.test.mjs`, which holds the Admin tab's templates to
  `ops/templates/*.yaml`: 21 ok.
- Not tested: a real cluster. The suite's world delivers in apply mode, as CRC does, so the argocd and gitops notes of D6
  are proven by no run yet.
