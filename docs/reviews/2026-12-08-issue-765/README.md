# #765: cluster-onboard's smoke-test, and the cleanup that runs after it

Part of story #26, criterion 3. Closes #765. Designed and built by the implementer (Opus 5.5) on 2026-12-08, from the files
on `origin/main` 4ff330a3 and the sources below, each fetched that day. Reviewed on PR #1047 by Codex gpt-6.2-astra xhigh
(reviewer 1) and a separate Opus 5.5 xhigh (reviewer 2): see "The #1047 review" below.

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
Argo CD. So the smoke test waits in `awaiting_prune` with a note that says how to confirm: `POST
/api/v1/admin/prune:confirm`, since it runs only in apply mode (D15). A smoke test that confirmed its own prune would change
docs/01's rule; that would be the owner's decision, and nothing here needs it.

**D7. How a wait ends.** `synced` moves on. Unlike a re-render (#26 D7), a smoke request that ends `rejected`, `cancelled` or
`timeout` fails the step: a smoke test that did not run proved nothing, and D12 says a step "never reports a pass for what it
did not do". `failed`, `superseded` and `reverted` fail it as they do a re-render. Every other state waits, `sync_failed` and
`merge_failed` included, with the request's last event and what a person does (`:retry`; a smoke request is never
reverted, D14). Retrying the request resumes the smoke test in the same run.

**D8. It never touches a namespace it did not create.** What the smoke test deletes is what its own create made, identified
by that create, never by the name alone (the two #1047 reviews, below). No other request can take the name (D13).

- The create's plan, on the commit it reads, refuses a folder that holds any file at any depth (a delete removes them all,
  #616): `Pipeline._plan_namespace` with `smoke`. A file that lands after that commit makes the folder differ from the plan's,
  and push_branch supersedes the create before anything is written.
- The create's first write to the cluster, in the apply job or in watch_sync after a hand merge, is a create-only POST of its
  Namespace (`jobs/delivery.make_smoke_namespace`), which the API server refuses with 409 for a name it holds; server-side
  apply would combine its write with the namespace there. The UID of the answer is recorded at once, an event
  `namespace_created` of the create committed in its own transaction before any other write. A resumed delivery goes on only
  on that UID. A 409 fails the create with nothing applied; its own POST whose answer was lost is the same case, which an
  operator checks.
- Before the delete: the live Namespace must have the recorded UID (a copy, an object with no UID, or none at all is refused),
  and the delete's own plan, read at one commit, must remove exactly the paths the create wrote, each as it wrote it: only an
  edit of Git outside cmapi can change them.
- At the prune (apply mode): no record of the UID refuses the delete; another UID under the name refuses it; no namespace on the
  deliverer's read sends no delete; a pod or a PVC in it, read just before the delete, refuses it (D16); otherwise the delete
  carries the UID as `DeleteOptions.preconditions`, so one made under the name between that read and the delete is refused
  with 409. The workload read has its own clock: when it keeps failing, `delivery.syncTimeout` ends the wait.

Otherwise the step fails and the namespace is left as it is, named in the report; a prune that is refused leaves the delete
`sync_failed` for a person.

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
| a smoke delete that ended otherwise | fails, naming the namespace that remains, which an operator removes by hand (D13) |

**D10. No step timeout.** Every wait is the wait of a request, which cmapi already bounds (the approval rules' timeoutHours;
`delivery.syncTimeout`) or alerts on as an operator's wait (`CmapiSyncStuck`, `CmapiMergeFailed`, `CmapiPruneStuck`,
`deploy/helm/cmapi/templates/monitoring.yaml`). A step timeout on top would only fail a run whose requests are still
legitimately waiting (prod: 48 hours for each approval). A cancel is the way out, and cleanup then removes what was made.

**D11. The report names the requests.** A single step's `outputs.requests` (`{"create": ..., "delete": ...}`) goes into its
step's entry of the run's report, so a run's report names the smoke test's two requests (the issue's proof). A single step
that Failed or Errored also puts its `outcome`, `note`, `error` and `namespace` there, so the report itself names the
namespace a failed smoke test or cleanup left (the #1047 review's Medium 3).

**D12. One Idempotency-Key per request a row opens.** `<operation>/<step>/<item>#create` and `#delete` (hashed past 100
characters, as `StepContext.key`). The request IDs are written to the row's outputs in the transaction that opens them; the
key lookup (`by_idempotency`, held 24 hours) is the fallback only.

**D13. A smoke name is the smoke test's alone.** `cmapi-smoke-*` and `*-cmapi-smoke-*`, the smoke name between the instance's
name ends (D3), are refused with 422 `reserved-namespace` for every request but the smoke step's own create and delete:
`Pipeline.refuse_smoke_name`, which every planner calls first (a create, a change and its sub-resources, a delete and the
expiry's, an adoption, a ServiceAccount's, a rightsizing, a rebuild). So the smoke test owns the only namespace that can have
the name, and no other request changes it between its create and its delete. The request's kind is read from its own `namespace`
field, `is_smoke_name(row.namespace)`, where the coordinator asked for a field on the request: the name is in Git, so a restore
or a row from before cannot lose it, where a stored flag could be missing and read as "ordinary". tiers-rerender selects no
smoke namespace. Kubernetes has no rename, and cmapi none. The price: a smoke namespace the run leaves (a rejected delete, a
refused provenance) is removed by an operator by hand, from Git and the cluster, since no request may take its name.

**D14. A smoke request is never reverted.** `:revert` opens an ordinary request on the folder: a create's revert is a delete by
name, which would remove a namespace the create refused to touch; a delete's revert is a create with none of D8. The route
refuses it (409 invalid-transition) and so does `open_revert` for one queued before, as they do an adoption's. `:retry` is the
way on, and it takes D8's checks again.

**D15. The smoke test runs only where cmapi delivers: apply mode.** Only there does cmapi make the namespace with a
create-only write, record its UID and delete that UID. In argocd and gitops modes another deliverer applies and prunes, and
it reads neither, so the step refuses before it opens anything, naming this decision. CRC delivers in apply mode.

**D16. A workload made after the last read is the window that stays.** Kubernetes has no delete-if-empty: a delete's
preconditions are the target's UID and resourceVersion only ("Specifies the target UID", "Specifies the target
ResourceVersion", `Preconditions` in k8s.io/apimachinery `pkg/apis/meta/v1/types.go`), and a namespace's delete "deletes
_everything_ under the namespace" (kubernetes.io, Namespaces, "Deleting a namespace"). So the prune reads the pods and PVCs
just before the delete and refuses if it finds any; a pod made between that read and the delete goes with the namespace. With
D13 no request of cmapi's puts one there, so one is a person's misuse of a namespace named for the smoke test.

**D17. Off unless enabled (owner decision 37, 2026-12-08).** "Fix these six once more, then land with operations.smokeTest
disabled by default; an operator enables it per cluster; CRC proves #26 with it enabled; edge cases found after this round
become follow-up issues, not blockers." `integrations.yaml operations.smokeTest.enabled` is false in the code, the chart's
values and docs/18; the kind and CRC lab manifests set it true. Off, `smoke-test` is Skipped with outcome `not-enabled` and
the reason, opens nothing, and the run can succeed: docs/02 lists the smoke test as onboarding's last step, and #26's criterion
3 asks that built-in operations report progress and survive retries, which a Skipped step does with its reason in the report.
Skipped is not a pass (D12): the report names it. A run whose create was opened while it was on goes on to its delete if it is
turned off. The switch is per instance, as integrations.yaml is: a per-cluster choice would be a follow-up issue.

## The #1047 review

The first review's fixes below were replaced by the second review's redesign (D13 to D16, the next section); the table is kept
as the record of what was found. Reviewer 1, Codex gpt-6.2-astra xhigh, confirmed delegation, the exit step and request
idempotency, and found four things on 890412b9. Reviewer 2, a separate Opus 5.5 xhigh, reproduced or refuted each with a service
test run on 890412b9 and on the fix (the measured runs are below), and wrote the fix. The principle: the smoke test deletes what
its own create request wrote, identified by that request and by the live object's UID, never by the name alone. Sources, fetched
2026-12-08:

- Kubernetes `DeleteOptions.preconditions` (k8s.io/apimachinery `pkg/apis/meta/v1/types.go`): "Must be fulfilled before a
  deletion is carried out. If not possible, a 409 Conflict status will be returned", with `Preconditions.UID` "Specifies the
  target UID".
- Kubernetes, Object Names and IDs (<https://kubernetes.io/docs/concepts/overview/working-with-objects/names/>): "Every object
  created over the whole lifetime of a Kubernetes cluster has a distinct UID. It is intended to distinguish between historical
  occurrences of similar entities."
- Server-Side Apply (<https://kubernetes.io/docs/reference/using-api/server-side-apply/>): an apply "either creates a new object
  [...] or is combined, by the API server, with the existing object", and a forced apply "changes the value of the field, and
  removes the field from all other managers' entries", so an apply alone cannot tell a namespace it made from one it took over.

| Finding | Result | Introduced or before | What was done |
|---|---|---|---|
| High 1: a name can change owners between the step's read and delivery, or before the prune | Reproduced, three ways: a managed namespace made under the name before the create's apply, or before watch_sync applies a hand-merged PR, is taken over and later deleted; one made while the delete waits for its prune is deleted | Introduced: the smoke test deletes what it believes it made. A create over a managed namespace that Git lacks is docs/01's rule for every create, and every other delete's prune is by name, both before this PR | `freshNamespace` on the create's plan (apply job and watch_sync); the live Namespace's request ID checked before the delete opens; `liveNamespace` (the UID) on the delete's plan, checked at the prune and sent as the precondition. Codex's admission policy with request-ID names was not taken: it changes D3 and the request-ID allocator, needs a policy in every cluster's baseline, and the step would refuse on a cluster without it, so cluster-onboard could never finish on CRC. In argocd mode Argo CD, not cmapi's deliverer, makes the namespace, which the policy's user check does not cover |
| High 2: the create's inspection and the delete's authorization cover different Git contents | Reproduced: a file under the folder, before the create or after it, is deleted with it; a quota a tiers-rerender rewrote is deleted with it. Codex's own example is refuted by the run: a quota change through `.../quota` moves the namespace's `cmapi.net/tier` label, so namespace.yaml takes the change's ID and the writer check refuses it | Introduced | Codex's fix, narrowed: the folder read at any depth before the create; the delete's own plan, read at one commit, must remove exactly the paths the create wrote, each as it wrote it. Not taken: the re-check after the create's plan (the delete's check covers it), and the event-history rule with its push_branch hook (push_branch already supersedes a delete whose folder changed since its plan, `jobs/push_branch.py`; a folder byte-identical to the create's is the create's own text) |
| Medium 3: the report drops the namespace left behind | Reproduced | Introduced | Codex's fix: a single step that Failed or Errored puts `outcome`, `note`, `error` and `namespace` in the report; the report's description in the contract says so |
| Claim 5: the mutation coverage | Confirmed for the two mutants Codex named (the holder check removed; a key that changes on every call), which pass the PR's own tests | Introduced | A test of the holder check alone, and Codex's test of the cleanup's own delete across a lost transaction |
| Found by reviewer 2: a namespace's delete takes the pods and PVCs in it, which the smoke test never makes | Reproduced, at the delete's opening and at the prune | Introduced | The delete is neither opened nor pruned while the namespace holds a pod or a PVC |

What stays: the apply's read and its write are two calls, so a namespace made in the milliseconds between them is taken over,
as it is for the unmanaged-namespace check on the same line before this PR. In argocd and gitops modes cmapi writes nothing to
the cluster; there the live check before the delete opens still holds, and the prune is the operator's in the deliverer.
Every other delete's prune is by name (before this PR); binding each delete to the UID its plan read is a separate change.

## The second #1047 review

Codex reviewed reviewer 2's fixes at f9e31ea1 and found that each per-path guard left another path (its report:
`review-1047b/export/codex-report.md`, six High and two Medium). The coordinator's direction was to remove the classes, not to
add guards: a reserved name (D13), smoke requests as a kind of their own (D13, D14), a create that is a create with its birth
UID (D8), the workload window stated truthfully (D16), one commit for the create's check and plan (D8), and apply mode only
(D15). Each finding was reproduced first, with a service test that fails on f9e31ea1. Sources, fetched 2026-12-08:

- Kubernetes API conventions (kubernetes/community `contributors/devel/sig-architecture/api-conventions.md`): "POST
  /<resourceNamePlural> - Create a new resource from the JSON object provided by the client", and, under Idempotency, "All
  compatible Kubernetes APIs MUST support "name idempotency" and respond with an HTTP status code 409 when a request is made to
  POST an object that has the same name as an existing object in the system." Server-side apply instead "is combined, by the
  API server, with the existing object" (above): so the smoke create's first write is a POST.
- `Preconditions` (k8s.io/apimachinery `pkg/apis/meta/v1/types.go`): "Specifies the target UID", "Specifies the target
  ResourceVersion"; nothing about what the object holds. Kubernetes, Namespaces, "Deleting a namespace"
  (`kubernetes/website`, `content/en/docs/tasks/administer-cluster/namespaces.md`): "This deletes _everything_ under the
  namespace!" and "This delete is asynchronous". So there is no delete-if-empty (D16).

| Finding | Reproduced on f9e31ea1 by | Fix |
|---|---|---|
| H1: no birth UID; the first write is an upsert | `test_the_smoke_create_makes_its_namespace_or_writes_nothing[at-the-write]` (a namespace that arrives with the write is taken over and the run goes on to delete it); `test_the_smoke_delete_needs_the_namespace_its_create_made[copied]` (a copy with the create's annotations passes the delete's opening); `test_a_retried_smoke_create_goes_on_only_on_the_namespace_it_made` | D8: the create-only POST and its `namespace_created` record; the delete opens only on that UID |
| H2: a missing identity turns the prune into a delete by name | `test_a_smoke_prune_with_no_record_of_its_namespace_deletes_nothing` (a delete by name of a managed replacement); `test_a_smoke_prune_whose_deliverer_finds_no_namespace_sends_no_delete`; `[gone]` and `[uidless]` of the opening test | D8: no record, no delete; no namespace on the deliverer's read, no delete sent |
| H3: workload counts are snapshots | Confirmed from the sources above and by a scratch run on the redesign (not committed): a pod admitted after the Pod list returned empty is deleted with the namespace | D16: the read stays just before the delete and the window is stated; with D13 a workload there is misuse |
| H4: revert drops the smoke restrictions | `test_after_a_hand_merge_the_create_makes_its_namespace_and_is_never_reverted` (:revert answered 200) | D14 |
| H5: the empty-folder check and the create plan read different commits | `test_a_manifest_put_in_the_folder_while_the_create_is_planned_is_never_taken` (the create went on over the other file) | D8: the plan's own base, at any depth; a file landing after it supersedes the create at push_branch |
| H6: reconcile rebuilds a smoke PR as an ordinary write | `test_reconcile_rebuilds_no_smoke_request` (plan_rebuild accepted a smoke delete) | D13: `plan_rebuild` refuses the name; the branch is reported `refused` |
| M1: external delivery has no enforcement point | `test_the_smoke_test_runs_only_where_cmapi_delivers` (a create opened in argocd and gitops modes) | D15 |
| M2: a failing workload list never ends the prune | `test_a_workload_list_that_keeps_failing_ends_the_prune_at_its_timeout` (still awaiting_prune past the timeout) | The workload read's own clock (`WORKLOADS_CLOCK`) |
| Low: a precondition's 409 reaches the job's generic failure | Not changed: a Low finding goes to the Backlog batch (CLAUDE.md); nothing is deleted on that path | Recorded for the coordinator to file |

The per-path guards that D13 to D16 make unnecessary were removed, from f9e31ea1: the step's own Git and cluster reads before
the create (`ops/__init__.py:553-558`, now the plan's own-commit check and the create-only write); at the delete's opening the
holder check, the writer check, the live request-ID check with the `liveNamespace` binding and the pod/PVC check
(`ops/__init__.py:590-618`, `:637-638`, `:654-656`); `freshNamespace`, `liveNamespace` and `not_its_own`
(`jobs/delivery.py:101-118`) with its calls (`jobs/apply.py:116-117`, `jobs/watch_sync.py:202-203`) and the `liveNamespace`
check at the prune (`jobs/watch_sync.py:431-436`); `plan_namespace(extra_facts=)`; and `_prune_hint`'s argocd and gitops
notes (`ops/__init__.py:487-497`). What stays at the delete's opening is the recorded UID and the exact files, which
nothing else checks.

## The third #1047 review

Codex reviewed the redesign at 974eedbb (`review-1047c/export/codex-report.md`: three High, three Medium). Under decision 37
(D17) each was reproduced by a test that fails on 974eedbb and fixed with the smallest change, with no further redesign:

| Finding | Reproduced by | Fix |
|---|---|---|
| High 1: after the POST, the folder's apply sent the Namespace again by name | `test_the_smoke_namespace_is_written_once_by_its_create_only_post` (two Namespace writes) | `make_smoke_namespace` returns the folder without namespace.yaml: the POST is the Namespace's one write |
| High 2: the birth was looked up by name, so another create's record served; an ordinary create of a reserved name approved before D13 was delivered as a smoke create; an answer with no UID was recorded | `test_a_second_smoke_run_under_the_same_name_needs_its_own_birth`, `test_a_create_of_a_smoke_name_that_is_not_the_smoke_tests_is_never_delivered`, `test_an_answer_without_a_uid_stops_the_smoke_create` | `smoke_birth(repo, create_id, cluster, name)`: one create's own record; the delete names its create (`smokeCreate`), which the prune reads; delivery refuses a create whose reason and sending client are not the smoke step's (`is_smoke_create`); an answer must name the namespace and a UID |
| High 3: the workload lists and the absence came from the registry's reader, the delete from the deliverer | `test_the_prune_counts_and_confirms_on_the_cluster_it_deletes_on` (Pod, PVC, reader absent) | The reader must see the recorded UID too, and the lists use that same reader; a smoke delete's absence is the deliverer's read |
| Medium 1: apply mode was checked only when the create opened | `test_a_delivery_mode_changed_during_the_run_stops_the_smoke_test` (before the delete, before the merge) | The delete's opening and `pr_checks` refuse a smoke request outside apply mode |
| Medium 2: a nested file after a clean plan survived push_branch's read | `test_a_nested_file_after_a_clean_plan_supersedes_the_smoke_create` | push_branch reads a smoke create's folder at any depth: anything there supersedes it |
| Medium 3: a failed smoke create could be retried after its run ended | `test_a_failed_smoke_create_is_not_retried_after_its_run_ended` | `:retry` refuses a failed smoke request; cleanup's note no longer says nothing reached the cluster |

Left for follow-up issues (D17), from the same report: a namespace replaced between the POST and its child writes, which only
a cluster-side admission rule could close; a hand-merged tree holding an extra path, and the adapter's fetch of a branch base
after push_branch's read; a delivery mode switched while a smoke folder is published; a pre-D13 ordinary delete of a reserved
name; the owning run's state checked on a `sync_failed` retry; and the Low: a UID precondition's 409 reaching the job's generic
failure path.

## Where it is built

- `core/operations.py`: `onExit` in the template (one step name, a function of the library); the exit row made in
  `_create_ready_rows` once nothing is in flight, never stopped by a cancel (`_create_ready_rows`, `run_step`); the run's phase
  in `_end_if_done`; `StepContext.key_for`; `requests` in `build_report`; `OperationsSettings.smoke_test`.
- `core/pipeline.py`: `plan_delete(..., submitted_by=)`; `refuse_smoke_name`, which every planner calls first, and the
  `smoke` of `plan_namespace` and `plan_delete` (D13); the smoke create's empty folder at its own base (D8).
  `core/access_plan.py`: the same call. `core/naming.py`: `is_smoke_name`, with which the revert route, `open_revert`, the
  apply job and watch_sync read a request's kind.
- `jobs/delivery.py`: `make_smoke_namespace` (the create-only first write and its `namespace_created` record) and
  `smoke_birth`, which `jobs/apply.py` and `jobs/watch_sync.py` use; `jobs/watch_sync.py` `prune`: a smoke delete's UID,
  workload read and its clock (D8, D16). `core/clients/kube.py`: `KubeClient.create` (POST) and `delete(..., uid=)`.
- `routers/requests.py` `revert` and `jobs/open_pr.py` `open_revert`: a smoke request is never reverted (D14).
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
| `test_a_smoke_create_that_fails_its_sync_waits_for_a_retry_and_the_run_goes_on` | The sync timeout: sync_failed waits, the note names `:retry`; a retry resumes the run |
| `test_a_rejected_smoke_delete_fails_the_run_and_names_what_remains` | D7: a rejection fails the step; cleanup asks nothing again and names what remains |
| `test_cancel_while_the_delete_waits_for_its_prune_leaves_the_cleanup_to_finish_it` | D9: the exit step runs after a cancel, waits on the smoke test's own delete, and the run ends Stopped |
| `test_cancel_before_the_delete_leaves_the_cleanup_to_open_it` | D9: cleanup waits for an open create, then opens and sees the delete through |
| `test_a_delegated_delete_needs_what_the_starters_own_delete_needs` | D5: `plan_delete(submitted_by=)` is decided twice; a person's delete is as before |
| `test_no_request_but_the_smoke_tests_takes_a_smoke_name` | D13: a person's create, adoption, change and delete of a smoke name are refused (422 reserved-namespace) |
| `test_the_smoke_create_makes_its_namespace_or_writes_nothing` (the other namespace there before the step, before the apply, or arriving with the write) | D8: the create-only first write fails the create with nothing applied |
| `test_after_a_hand_merge_the_create_makes_its_namespace_and_is_never_reverted` | D8 on watch_sync's path; D14: its `:revert` is refused |
| `test_the_smoke_delete_needs_the_namespace_its_create_made` (a copy with another UID, none, one with no UID) | D8: no delete is opened for an object that is not the recorded UID |
| `test_the_prune_deletes_only_the_namespace_its_create_made`, `test_a_smoke_prune_with_no_record_of_its_namespace_deletes_nothing`, `test_a_smoke_prune_whose_deliverer_finds_no_namespace_sends_no_delete`, `test_the_prune_sends_the_uid_it_read_as_the_deletes_precondition` | D8 at the prune: the recorded UID only, no delete without a record or a namespace, the UID as the precondition |
| `test_the_prune_deletes_nothing_when_a_pod_was_put_in_the_namespace`, `test_a_workload_list_that_keeps_failing_ends_the_prune_at_its_timeout` | D16: the workload read before the delete, and its own clock |
| `test_a_file_in_the_folder_that_the_create_did_not_write_is_never_deleted` (before and after the create), `test_a_manifest_put_in_the_folder_while_the_create_is_planned_is_never_taken` | D8: the create's own commit is empty; the delete removes exactly the create's files |
| `test_a_tiers_rerender_leaves_a_smoke_namespace_to_its_run` | D13: tiers-rerender selects no smoke namespace; a quota changed in Git outside cmapi is not deleted |
| `test_reconcile_rebuilds_no_smoke_request` | D13: a smoke branch is never rebuilt after a restore |
| `test_the_smoke_test_runs_only_where_cmapi_delivers` (argocd, gitops) | D15 |
| `test_a_cleanup_delete_lost_with_its_transaction_is_opened_again_under_the_same_key` | D12 on the cleanup's own delete across a lost transaction |
| `test_kube_client_create_is_a_post_and_delete_sends_the_uid_precondition` | The two calls on the wire |
| `test_an_exit_step_that_fails_fails_a_run_that_succeeded`, `test_the_exit_step_runs_after_a_step_failed_and_the_run_keeps_its_phase`, `test_a_cancel_does_not_stop_the_exit_step`, `test_on_exit_names_a_function_under_a_name_no_step_has` | D9 in the engine |
| `test_operations_smoke_test_is_read_and_checked`, `test_the_smoke_name_takes_the_instances_name_ends` | D4 and D3, the latter on CRC's own metadata-keys.yaml and smokeTest block |

`cmapi/tests/service/test_operations_26.py::test_cluster_onboard_with_the_smoke_test_enabled_and_no_metadata_names_each_key`
replaces the test that pinned the run's Failed end at smoke-test's `notBuilt`: with the smoke test enabled and no labels or
annotations, the create is refused, each missing key named, nothing is opened, and cleanup is Skipped. With it off, the
default (decision 37), the step is Skipped: `test_the_smoke_test_is_off_unless_enabled`.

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

### Measured for the #1047 review (2026-12-08, PostgreSQL 16, no cluster)

- Before, on 890412b9 with the review's tests and fake cluster copied in: the smoke file and `test_operations_26.py`, 12 failed
  and 37 passed. The 12 are the reproductions, each failing on what it proves (the run's report without the namespace; a
  namespace taken over at the apply and after a hand merge; a live namespace that is not the create's; the prune of a
  replaced namespace, of one that holds a pod, and without the UID precondition; a file under the folder, before and after
  the create; a quota a tiers-rerender rewrote; a pod at the delete's opening; `KubeClient.delete` with a UID). The holder
  test and the lost-transaction test pass there, as mutation-coverage tests do.
- Codex's quota example, run on 890412b9: namespace.yaml took the quota change's ID (`req-20261208-0002`, not the create's
  `-0001`), so the existing writer check refuses it; the class reproduces through a tiers-rerender instead.
- Codex's two mutants, on 890412b9 against the PR's own smoke file and `test_operations_26.py`: both survive, 36 passed each
  (the holder check removed; an Idempotency-Key that changes on every call).
- After, at the review's commit: the smoke file (27), `test_operations_26.py` and 31 more service files that the change or the
  fake cluster's UIDs touch (adoption, apply, prune, delete, delivery, watch_sync, the hub deliverer, the contract, the doc
  citations, the API samples): 571 passed. 17 mutants of the review's code and of the PR's, each run against the test that
  should catch it: 17 killed. `scripts/doc-citations.py`: 13 citations moved, 0 problems. The portal's `api-types --check`:
  ok; `tests/api/portal-admin.test.mjs`: 21 ok.
- Not tested: a real cluster, and the UID precondition on a real API server (the fake cluster answers 409 as the API
  reference says it does).

### Measured for the second #1047 review (2026-12-08 and 09, PostgreSQL 16, no cluster)

- Before, on f9e31ea1 with the second review's tests and fake cluster copied in: the smoke file, 22 failed and 14 passed. The
  failures are each finding's reproduction (the table of "The second #1047 review") and the tests whose expectation the
  redesign changes (a smoke name refused to a person, no `:revert` offered, the create opened and failed at its POST rather
  than refused by the step).
- H3, a scratch test on the redesign, not committed: a pod admitted after the prune's Pod list returned empty is deleted with
  the namespace (D16's window).
- After: the smoke file (36) and `test_operations_26.py` (22): 58 passed. With 38 more service files (adoption, apply, prune,
  delete, delivery states, recovery, the hub deliverer and its grants, the contract, the API samples, the doc citations, the
  models against the migrations, ServiceAccounts, revert, reconcile): 756 passed. 18 mutants of the redesign, each run
  against the test that should catch it: 18 killed. `scripts/doc-citations.py`: the moved citations relocated, five read and
  recorded by hand, 0 problems. The portal's `api-types --check`: ok; `event-labels` and `extract-model` `--check`: ok, with
  `namespace_created` labelled in the mockup's EVENT_LABELS, and #840's check of the labels against the events cmapi writes
  replayed: none missing, none extra; `tests/api/portal-admin.test.mjs`: 21 ok.
- Not tested: a real cluster. The create-only POST's 409, the UID precondition and D16's window are proven on the fake
  cluster, which answers as the API conventions and the API reference say the API server does.

### Measured for the third #1047 review (2026-12-09, PostgreSQL 16, no cluster)

- Before, on 974eedbb with the third review's tests copied in (its fixture without the switch, which 974eedbb does not read):
  the smoke file, 13 failed and 35 passed: the 11 reproductions of the six findings and the 2 tests of the switch.
- After, at 694efb47: 51 service files (the smoke file, `test_operations_26.py`, the 38 delivery, contract and citation files
  of the second review, the chart and plain-manifest files, and the delivery-state, merge and non-UTF-8 files the change
  touches): 1066 passed. `tests/core`: 1206 passed, 117 skipped. The portal's `api-types`, `event-labels` and `extract-model`
  `--check`: ok; `tests/api/portal-admin.test.mjs`: 21 ok. `scripts/doc-citations.py`: two citations read and recorded, 0
  problems.

