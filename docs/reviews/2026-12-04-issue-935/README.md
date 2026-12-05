# #935: the drift read reports the Roles and RoleBindings that Git does not hold

Written by Opus 5.5, 2026-12-04.

> **Superseded by the owner's decision 28 (2026-12-04), #973.** The owner: "Remember that cmapi should not concern itself with
> things that it didnt create or owned for the role or clusterroles. It doenst have fo report drift on them." The drift read
> covers only what cmapi creates and owns (Git's folder, `read_plan`) and lists no Role, RoleBinding or ClusterRole that cmapi
> did not create. #973 removed what this record describes (`unheld_rbac`, `is_platform_binding`, the drift route's Role list,
> `test_drift_unheld_rbac_935.py`), and the admin-risk sentence lost "; the drift read reports them" in the mockup, the portal
> card and `cmapi-portal-ui/MOCKUP-CONTRACT.md`. The live RBAC reads of story #15 are unchanged. This record stays as the
> history of #948.

## What was wrong

The owner approved an admin grant "with one more approval and its risk in the plan" (2026-12-02). The approved mockup says the
risk (`mockups/portal/Main.dc.html`, `ADMIN_RISK`): "admin can create Roles and RoleBindings in this namespace outside Git;
the drift read reports them". `GET .../namespaces/{ns}/drift` ran `read_plan` alone, which compares the objects of Git's folder
with the cluster. A Role or RoleBinding that only the cluster holds was in neither list, so nothing reported it.

## The choice

The issue offered two options: the drift read lists the namespace's live Roles and RoleBindings that Git does not hold, or the
mockup's sentence names the live RBAC reads instead. **The first**, because:

- The design already gives the drift view this job. docs/02, "What the read compares": "a live key that neither the plan nor the
  previous folder holds is the drift view's (#481), not the plan's"; and on keys added by hand: "A new key added by hand stays,
  and shows as unmanaged in GET and in the drift report until a request adopts it into Git." An object added by hand is the
  same case one level up.
- It is what GitOps tools do. Argo CD, "Orphaned Resources Monitoring",
  https://argo-cd.readthedocs.io/en/stable/user-guide/orphaned-resources/ (read 2026-12-04): "An orphaned Kubernetes resource
  is a top-level namespaced resource that does not belong to any Argo CD Application. The Orphaned Resources Monitoring
  feature allows detecting orphaned resources"; and "each project application that has any orphaned resources in its target
  namespace will get a warning". It also leaves out what every namespace has (the `default` ServiceAccount,
  `kube-root-ca.crt`).
- The second option keeps the risk without a control: the live reads list the objects but compare nothing with Git.

**Where.** In the drift route (`plugins/sync/__init__.py`, `namespace_drift`), not in `read_plan`. `read_plan` is the read that
ends a request (docs/02, "Delivery modes and the read that ends a request"): an unrelated hand-made RoleBinding in the
namespace would hold every request of that namespace in `sync_failed`. The comparison is `core/plan_read.py`, `unheld_rbac`,
which the drift route alone calls.

**Why Roles and RoleBindings only.** They are the kinds that grant access in the namespace, and the ones the admin risk names.
Kubernetes, RBAC, "User-facing roles", https://kubernetes.io/docs/reference/access-authn-authz/rbac/ (read 2026-12-04): admin
"If used in a RoleBinding, allows read/write access to most resources in a namespace, including the ability to create roles
and role bindings within the namespace." The reader may list both (`deploy/manifests/environments/crc/reader/00-cmapi-reader.yaml` and `deploy/kind-import/reader.yaml`, #748), and one list of
each is made per read; the RoleBinding list is the one `read_plan` already made (`_OnceReader`).

**What is left out.** The three RoleBindings that OpenShift's controllers make in every namespace, as
openshift/openshift-controller-manager release-4.18 `pkg/authorization/defaultrolebindings/project_policy.go` writes them:
`system:image-pullers` (ClusterRole `system:image-puller`, group `system:serviceaccounts:<ns>`), `system:image-builders`
(`system:image-builder`, ServiceAccount `builder`) and `system:deployers` (`system:deployer`, ServiceAccount `deployer`). Each
is annotated "It is auto-managed by a controller; remove subjects to disable." So one is left out only with its own ClusterRole
and no subject but the controller's: fewer subjects are the documented way to turn it off; another subject, or another role
under the name, is a grant someone made and is reported. The group name is `ServiceAccountGroupPrefix + namespace`,
`"system:serviceaccounts:"` (kubernetes release-1.31, `staging/src/k8s.io/apiserver/pkg/authentication/serviceaccount/util.go`).

**How a difference reads.** As the existing whole-object differences: `object` `RoleBinding/<name>` or `Role/<name>`, `field`
empty, `git` null, `live` `present`, never a `removal`: its labels prove nothing of Git, since whoever may create it in the
namespace (admin) sets `cmapi.net/managed` too, and nothing prunes an object for that label (reviewer 2). A
list that the cluster refuses is `Role/*` or `RoleBinding/*` with `git` `readable` and `live` `cannot read: ...`, never an
empty namespace; a cluster that cannot be read is 503, as before. `GET .../rolebindings` and `.../roles` show what each grants.

**The portal.** The Service accounts card (PR #934) said the risk without "; the drift read reports them" and listed that in
`cmapi-portal-ui/MOCKUP-CONTRACT.md`. It now says the mockup's whole sentence, and the contract row says why it holds.

## Proof

`cmapi/tests/service/test_drift_unheld_rbac_935.py` on the two stand-in clusters of `test_live_reads_15.py`, PostgreSQL 16
`cmapi_fp_935`: the issue's proof (a live RoleBinding `extra` that Git does not hold is named), a Role made outside Git, the
platform's three bindings and Git's own not reported, a platform name with another subject or role reported, a binding
labelled `cmapi.net/managed` by hand reported as present and not as a removal, and a refused Role list and a refused
RoleBinding list each as a difference.

| Run | Before (origin/main 06568806, the new test file only) | After |
|---|---|---|
| `test_drift_unheld_rbac_935.py` | 5 failed (`'in-sync' == 'drift'`, `[] == [...]`), 1 passed (the case that nothing is over-reported) | 6 passed |
| `test_live_reads_15.py` (its two call-count tests now count one Role list and one RoleBinding list) | - | 34 passed |
| `test_api_docs.py`, `test_api_standard.py`, `test_api_contract.py`, `test_doc_citations.py`, `test_api_samples.py` | - | all passed |
| tests/core `test_read_plan_751.py`, `test_read_plan_review_1130.py`, `test_read_unapplied_813.py`, `test_removed_objects_754.py` | - | 35 passed |

`test_api_samples.py` failed once after the change, rightly: the samples' scenario seeds a Role and a RoleBinding in
payments-dev for the story #15 reads, and the drift sample now names them. Only `sync_namespace_drift` was taken from a run
with `CMAPI_WRITE_SAMPLES=1`; every other sample is kept as main has it, since the portal's checks read recorded values (as
PR #908 kept `admin_kpi`, #905). Then the contract, docs/04's examples and the portal's types were written again by the
documented steps. Evidence: `evidence/`.

The portal: `tsc --noEmit` and `vite build` clean; `PW_CHANNEL=chrome CHECK=23-G node tests/api/portal.test.mjs` (Chrome 158)
passes, and fails on main's `ServiceAccountsCard.tsx` with this branch's test (`evidence/portal-23G.txt`).

**Not run:** CRC and kind (no cluster touched); the portal's other checks and the parity test (the demo build renders the
mockup's own sentence, unchanged); the full service suite (CI is the gate).
