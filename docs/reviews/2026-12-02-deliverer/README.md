# #898: the apply-mode deliverer may apply ServiceAccount grants, and nothing more

Part of story #23. Issue #898 (sev:high): in `delivery.mode: apply` the worker's containment let it bind only
`cmapi-token-issuer`, so every ServiceAccount grant that story #23 plans (`rolebindings.yaml`: `edit`, a Role,
`system:openshift:scc:anyuid`) was refused when the worker applied it, and the request ended `sync_failed`.

## What the design says

- docs/05, "Access": a RoleBinding with a ServiceAccount subject is "GitOps; binds a Role or ClusterRole in the SA's
  namespace"; an SCC grant is a "GitOps RoleBinding to ClusterRole system:openshift:scc:{name}". "**Subject rule.** Every binding
  the API writes names a ServiceAccount in the same namespace. CI rejects any other subject, and a Kyverno policy can enforce
  the same rule at admission." "**Role allowlist (proposed).** Any Role in the SA's namespace, plus allowlisted ClusterRoles
  such as view and edit." "**SCC allowlist (proposed).** nonroot-v2 and anyuid grantable".
- The owner's decision of 2026-12-02 (workbench decisions, item 16; the comment on #898): `admin` is grantable to a
  ServiceAccount in its own namespace (default allowlist `view`, `edit`, `admin`), `cluster-admin` still refused.
- docs/01, "ServiceAccount access": the only access cmapi grants is ServiceAccounts, their RoleBindings and SCC grants.
- The allowlists are the instance's `access.yaml` (story #23, PR #901: `core/access.py`, `AccessSettings`; per environment
  under `environments`, which replace the top lists for that environment).

## The sources (read 2026-12-02)

1. Kubernetes RBAC, "Restrictions on role binding creation or update" (website `release-1.31`,
   `content/en/docs/reference/access-authn-authz/rbac.md`; https://kubernetes.io/docs/reference/access-authn-authz/rbac/#restrictions-on-role-binding-creation-or-update):
   "You can only create/update a role binding if you already have all the permissions contained in the referenced role (at the
   same scope as the role binding) *or* if you have been authorized to perform the `bind` verb on the referenced role." Its
   example grants `bind` on `clusterroles` with `resourceNames: ["admin","edit","view"]`, with the comment "omit resourceNames
   to allow binding any ClusterRole".
2. The same page: "For `resourceNames`, an empty set means that everything is allowed." And `k8s.io/api` `release-1.31`,
   `rbac/v1/types.go`: "ResourceNames is an optional white list of names that the rule applies to. An empty set means that
   everything is allowed."
3. Kubernetes source `release-1.31`, `pkg/registry/rbac/escalation_check.go`, `BindingAuthorized`: the check is `Verb: "bind"`
   in `Namespace: bindingNamespace` ("check against the namespace where the binding is being created"), on `Resource:
   "clusterroles"` for a ClusterRole and `Resource: "roles"` for a Role, `Name: roleRef.Name`. So `bind` on `roles` with no
   names lets the worker bind a Role in whichever namespace it may write a RoleBinding, which the admission policy keeps to
   managed namespaces.
4. Kubernetes source `release-1.31`, `pkg/apis/rbac/validation/validation.go`, `ValidateRoleBindingSubject`: a ServiceAccount
   subject's namespace is required only when the binding is not namespaced (`if !isNamespaced && len(subject.Namespace) == 0`);
   `pkg/registry/rbac/validation/rule.go`, `appliesToUser`: "default the namespace to namespace we're working in if its
   available. This allows rolebindings that reference SAs in th local namespace to avoid having to qualify them." So a subject
   with no namespace is a ServiceAccount of the binding's own namespace, and the policy admits it as such.
5. Kubernetes ValidatingAdmissionPolicy (website `release-1.31`, `validating-admission-policy.md`; "Stable since Kubernetes
   v1.30"): "`namespaceObject` - The namespace, as a Kubernetes resource, that the incoming object belongs to. The value is
   null if the incoming object is cluster-scoped."; "A variable is lazily evaluated when it is first referred."; "`Fail` means
   that an error calling the ValidatingAdmissionPolicy causes the admission to fail and the API request to be rejected."
6. The RBAC page, "User-facing roles": `cluster-admin` "When used in a RoleBinding, it gives full control over every resource in
   the role binding's namespace, including the namespace itself."; `admin` "If used in a RoleBinding, allows read/write access to
   most resources in a namespace, including the ability to create roles and role bindings within the namespace."
7. OpenShift `openshift/cluster-kube-apiserver-operator` `release-4.18`, `bindata/bootkube/scc-manifests/`
   `0000_20_kube-apiserver-operator_00_cr-scc-anyuid.yaml` and `..._cr-scc-nonroot-v2.yaml`: ClusterRoles
   `system:openshift:scc:anyuid` and `system:openshift:scc:nonroot-v2`, each with the one rule `use` on
   `securitycontextconstraints` named for its SCC. These are the roles an SCC grant binds on OpenShift 4.18 and later.

## Decisions

1. **bind on exactly the allowlist, by name.** The worker gets `bind` on the ClusterRoles of `access.yaml` and on
   `system:openshift:scc:<name>` for each of its SCCs, in one rule with `resourceNames` (source 1). The rule is never written
   with an empty list (source 2): with every list empty the chart writes no such rule
   (`test_an_environments_lists_widen_the_deliverer_and_an_empty_allowlist_leaves_only_the_token_issuer`). The token issuer's
   rule stays its own, so PR #890's change to it merges as a one-line change.
2. **bind on `roles` without names.** A team names its own Roles (docs/05: "Any Role in the SA's namespace"), so they cannot
   be listed. RBAC checks the bind in the binding's namespace (source 3), and the admission policy admits a RoleBinding only in a
   managed namespace. A Role holds nothing its author did not hold: "You can only create/update a role if ... You already have
   all the permissions contained in the role" (RBAC, "Restrictions on role creation or update"). cmapi's own live check of the
   Role's rules (`core/access.py`, `unsafe_rules`, PR #901) refuses a Role that writes RBAC, escalates, binds, impersonates or
   uses an SCC before a plan is made.
3. **The admission policy is the second wall, with the same names.** A RoleBinding is admitted when it is the token issuer's,
   or when every subject is a ServiceAccount of the binding's own namespace (no namespace counts as the binding's, source 4),
   there is at least one subject, and the role is a Role or one of the same ClusterRoles (`variables.grantableClusterRoles`).
   So a user, a group, another namespace's ServiceAccount, `cluster-admin` or any other ClusterRole is refused by the policy
   even if RBAC were widened by mistake: measured on kind with the worker given `bind` on every ClusterRole (below). The
   namespace is read from `namespaceObject.metadata.name` (source 5), not from the object, which the policy already trusts for
   the managed label.
4. **One list for the whole instance: the union of every environment's lists.** RBAC's `bind` is by role name, cluster-wide;
   it cannot depend on a namespace's labels. A per-environment list in the policy would read the namespace's `cmapi.net/env`,
   a label the same worker writes, so it would not contain that writer further; cmapi holds each environment to its own list
   before it plans (`AccessSettings.allowlist(environment)`). The simpler union keeps every guarantee the containment can
   give ("over-build only if it is the only solution").
5. **The names come from the chart's values, once.** `access.clusterRoles`, `access.sccs` and `access.environments` render
   both the instance's `access.yaml` (`templates/config.yaml`) and the deliverer's names (`templates/rbac.yaml`); `configFiles`
   cannot hold `access.yaml` (the schema refuses another name). CRC's plain files carry the same lists, held equal by
   `test_crc_deliverer_is_the_charts` and `test_crc_deliverer_binds_what_crc_access_allows`.
6. **cluster-admin is refused at render.** `cmapi` never grants it (source 6: in a RoleBinding it is "full control over every
   resource in the role binding's namespace, including the namespace itself"; `core/access.py` refuses any role that may write
   RBAC, escalate, bind or impersonate), so the chart fails when an `access` list names it, instead of letting the deliverer bind
   it. A `system:openshift:scc:` name in a `clusterRoles` list fails too: an SCC is granted through `sccs` (as
   `AccessSettings.parse` refuses it).
7. **The same policy contains Argo CD and the gitops deliverer.** The issue says "In argocd and gitops mode the deliverer is
   Argo CD or Flux, outside this containment". I retract that part: the chart's `cmapi-deliverer-managed-only` matches whichever
   identity applies Git main (`$writer`: the worker, `argocd.controllerServiceAccount`, or
   `delivery.gitops.delivererServiceAccount`), so in those modes it refused the grants too. The new clause admits them in every
   mode (`test_the_policy_admits_the_same_grants_for_argo_cd`); only the RBAC `bind` is apply mode's, since Argo CD and Flux
   hold their own RBAC.

## Proof

`deploy/tests/deliverer-policy-test.sh <kubeconfig> [<file>]` applies the deliverer file to a kind cluster and, as the worker
(`--as=system:serviceaccount:cmapi:cmapi-worker`), server-side applies each binding with `--dry-run=server`, the way the worker
delivers. CI runs it on its kind cluster (the manifests job), and `deploy/kind-test.sh` runs it.

Measured on kind v1.35.8 (node image `kindest/node:v1.35.8@sha256:07b2536e...`), cluster `fp-deliverer`, 2026-12-02:

- **Before** (`origin/main`'s file): 8 grants refused by RBAC ("is attempting to grant RBAC permissions not currently held"):
  `view`, `edit`, `admin`, both SCC roles, a Role, a subject without a namespace, two subjects. 15 cases wrong in all.
  [evidence/kind-before.txt](evidence/kind-before.txt)
- **After**: all 22 cases as they must be: the 9 admitted (the token issuer's binding among them), `cluster-admin` and
  `system:openshift:scc:privileged` refused by RBAC, a user, a group, another namespace's ServiceAccount, a mixed list, no
  subject, and both bindings in an unmanaged namespace refused by the policy, a ClusterRoleBinding refused by RBAC; then, with
  `bind` on every ClusterRole, `cluster-admin`, `system:openshift:scc:privileged` and `system:aggregate-to-edit` refused by the
  policy alone. [evidence/kind-after.txt](evidence/kind-after.txt)
- The script now has 26 cases (#919's review): the issuer's binding to the issuer alone admitted; the issuer's ClusterRole to a
  ServiceAccount of the namespace, a Role of the namespace to a user, and an update that adds a user to a grant that stands,
  each refused by the policy; and `cluster-admin` and `system:openshift:scc:privileged` must be refused by RBAC itself, no
  longer by either layer. The 22 above were measured on kind; CI's kind job measures all 26.
- The policy's type checking on 1.35.8 warns only about the token issuer's validation read for the four other kinds
  (`undefined field 'roleRef'`), as on `origin/main`: filed as #918 (sev:low). No warning names `s.namespace` or the new variables.

Not measured: Kubernetes 1.31 (OpenShift 4.18) itself. Every API this uses is GA there (ValidatingAdmissionPolicy v1 since
1.30, source 5; `bind` and `namespaceObject` as quoted at `release-1.31`). CRC is the deployment target; story #23's CRC walk
(a namespace `edit` grant and the `anyuid` SCC through the API) is the proof there.

## Order with PR #890

PR #890 (story #24) changes the same policy: it adds the `cmapi-issuer` binding and checks `roleRef.kind`. It was open when
this was built, so this PR is built on `main`, and its clause leaves the token issuer's clause as it was. When #890 merges, its
clauses join this one with `||`, unchanged.
