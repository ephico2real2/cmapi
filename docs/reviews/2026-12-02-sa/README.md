# ServiceAccounts, grants and SCC grants (story #23): the decisions

Stream `sa` of the 2026-12-02 feature push. It builds docs/02's plugins `serviceaccounts`, `sa-grants`, `scc-grants` and the
ServiceAccount part of `metadata` (docs/02, "Endpoint catalog"; docs/01, "What cmapi writes to Git", Delivery plan phase 4).
This record says what the design left open, what was chosen, and the source each choice rests on. Each source was read on
2026-12-02.

## What the design already decided, and is built as it says

| Decision | Where it is decided | As built |
|---|---|---|
| cmapi writes only ServiceAccounts, their RoleBindings and SCC grants, and only through Git | docs/01, "Requirements and constraints", ServiceAccount access | Each write is a change request on the namespace's folder (`core/access_plan.py`), approved in cmapi and delivered by the bot PR |
| An SCC grant is a RoleBinding to the ClusterRole `system:openshift:scc:<name>`; cmapi never creates an SCC | docs/01, "What cmapi writes to Git" | `core/access.py`, `SCC_ROLE_PREFIX`; no route writes an SCC or its `users` or `groups` |
| Every binding names a ServiceAccount of the same namespace | docs/05, "Subject rule" | The body has no subject field (`extra="forbid"`): the subject is always the ServiceAccount of the path, in the namespace of the path |
| User and group access is a separate process | docs/01, "Users and groups on clusters" | No route writes a User or Group subject; the test reads the whole OpenAPI document for such a field |
| `serviceaccounts:write`, `grants:write` | docs/14, the roles table | `serviceaccounts:write` for a ServiceAccount and its metadata; `grants:write` for a role grant and an SCC grant |
| Normal approval: the rules decide on the plan's facts | docs/02, "Approval rules engine" | The facts `serviceAccount`, `clusterRoles` (always a list), `roleKind`, `scc` |
| The metadata of a ServiceAccount follows the key classes of a namespace's; a create needs the governed required keys | docs/02, "Labels and annotations", the table of Endpoints | `MetadataKeys.check` with `create=True` on a create, `existing=True` on PATCH and PUT |

## What the design left open, and what was chosen

### D1. Where the allowlists live: `access.yaml`, optional, per instance

docs/05 lists "Allowlist contents" as an open question and proposes "allowlisted ClusterRoles such as view and edit" and
"nonroot-v2 and anyuid grantable, anyuid with platform approval". The story asks for "a configured anyuid SCC".

Chosen: an optional `access.yaml` beside `adoption.yaml`, the instance's other optional policy file (docs/18): `clusterRoles`,
`sccs` and per-environment lists that replace them. Without the file the lists are docs/05's proposal with `admin` added by
the owner (view, edit, admin; nonroot-v2, anyuid; D2a). The loader refuses an unknown key, an environment the instance does not serve, a name that is not an RBAC
name or an SCC name, and a ClusterRole of an SCC in `clusterRoles`, which would grant an SCC past the SCC allowlist and its
approval fact. The platform owns the file as it owns `approval-rules.yaml`.

"anyuid with platform approval" is an approval rule, not a list: every shipped `approval-rules.yaml` gains
`when: scc == "anyuid"`, +1 approver-platform. The rules engine is the one place approvals are decided (docs/02, "Approval
rules engine": "The rules engine turns the plan's facts into an ApprovalRequirement").

### D2. A role on the allowlist is still read live, and refused when it reaches past the namespace

Kubernetes, [RBAC, "Restrictions on role binding creation or update"](https://kubernetes.io/docs/reference/access-authn-authz/rbac/#restrictions-on-role-binding-creation-or-update):
"You can only create/update a role binding if you already have all the permissions contained in the referenced role (at
the same scope as the role binding) _or_ if you have been authorized to perform the `bind` verb on the referenced role."

The same page, "User-facing roles", on `admin`: "allows read/write access to most resources in a namespace, including the
ability to create roles and role bindings within the namespace"; on `edit`: "This role does not allow viewing or modifying
roles or role bindings. However, this role allows accessing Secrets and running Pods as any ServiceAccount in the namespace".

So a ServiceAccount that holds `admin` can bind any role it holds to any subject in its namespace, a user or a group too,
which cmapi never writes. docs/05 says "Block admin, cluster-admin and any role with escalate, bind or impersonate". `edit`,
which the design names as the grant to prove, impersonates the namespace's ServiceAccounts; that stays within the
namespace.

Chosen (`core/access.py`, `unsafe_rules`): a Role of the namespace, and an allowlisted ClusterRole, are read live before the
plan, and refused (`policy-violation`, `role_unsafe`) when a rule lets the holder write RBAC objects (roles, rolebindings,
clusterroles, clusterrolebindings, in `rbac.authorization.k8s.io` or OpenShift's `authorization.openshift.io`), escalate or
bind, impersonate a user, a group, a uid or user extras, or `use` an SCC. The last one keeps a Role from granting an SCC
that the SCC allowlist does not name. `edit` and `view` pass; `cluster-admin` is refused by its rules and by the default allowlist; `admin` passes by the owner's
decision of 2026-12-02 (D2a), which exempts its RBAC writes alone. The live read is the grant: a RoleBinding binds the role as the cluster holds it, aggregation
included. That read is at plan time only: `admin`, `edit` and `view` are aggregated ClusterRoles, and OpenShift 4.18 says
"The default admin, edit, view, and cluster-reader cluster roles support cluster role aggregation, where the cluster rules
for each role are dynamically updated as new rules are created" ([openshift-docs, enterprise-4.18, `modules/rbac-overview.adoc`](https://github.com/openshift/openshift-docs/blob/enterprise-4.18/modules/rbac-overview.adoc),
read 2026-12-04), so a grant in place grows, with no new plan or approval, when an operator adds an aggregated rule later.

Rejected: a name blocklist alone (it misses a Role of the namespace, which a team writes), and checking only the allowlist
(a ClusterRole changed on the cluster after it was allowlisted would be granted as it is now).

### D2a. The owner's decision: `admin` is grantable (2026-12-02)

The owner: "we should be able to grant service account edit or view or admin role in a namespace in addition to predefined
scc." This supersedes docs/05's "Block admin" for `admin` only (decision record: workbench decisions, 2026-12-01 owner
answers, item 16). As built:

- `admin` is on the default allowlist, beside `view` and `edit`, bound only by a RoleBinding in the ServiceAccount's own
  namespace. The SCC allowlist is unchanged.
- `unsafe_rules` exempts, for the allowlisted ClusterRole `admin` alone, the one finding that defines it: writes of Roles and
  RoleBindings. Escalate, bind, impersonating a user or a group and SCC use still refuse it, so an `admin` widened by
  aggregation on a cluster is refused; a Role named `admin` gets no exemption; `cluster-admin` is not on the list.
- Every shipped `approval-rules.yaml` adds one approver of approver-platform for `"admin" in clusterRoles and action !=
  "remove"`, as anyuid has one.

**The risk, recorded.** A ServiceAccount that holds `admin` can create Roles and RoleBindings in its namespace (Kubernetes,
"User-facing roles"), so it can bind roles it holds to other subjects, users and groups too, outside cmapi's Git. The approval
rule puts a platform approver on each such grant; the bindings it makes are not in Git and are not cmapi's; the deliverer's
containment (#898) and the Kyverno policies (#899) must admit `admin` when they are built.

### D3. An SCC grant needs the SCC's ClusterRole as OpenShift ships it

OpenShift 4.18 ships one ClusterRole for each default SCC, whose one rule is `use` on that SCC:
[`openshift/cluster-kube-apiserver-operator`, release-4.18, `bindata/bootkube/scc-manifests/0000_20_kube-apiserver-operator_00_cr-scc-anyuid.yaml`](https://github.com/openshift/cluster-kube-apiserver-operator/blob/release-4.18/bindata/bootkube/scc-manifests/0000_20_kube-apiserver-operator_00_cr-scc-anyuid.yaml):
`name: system:openshift:scc:anyuid`, `rules: [{apiGroups: [security.openshift.io], resourceNames: [anyuid], resources: [securitycontextconstraints], verbs: [use]}]`.
The folder holds one for each of anyuid, hostaccess, hostmount-anyuid(-v2), hostnetwork(-v2), nonroot(-v2), privileged and
restricted(-v2).

OKD 4.18, [Managing security context constraints](https://docs.okd.io/4.18/authentication/managing-security-context-constraints.html):
"You can specify SCCs as resources that are handled by RBAC", and "Because RBAC is designed to prevent escalation, even project
administrators are unable to grant access to an SCC." The brief's rule, RBAC `use` and never the SCC's `users:` or `groups:`,
is what this binding does.

Chosen: the plan reads `system:openshift:scc:<scc>` live and refuses (`scc_role_unusable`) when the cluster has none (an SCC
that OpenShift does not ship, for which a platform has made no role), or when the role grants more than `use` on that one SCC.

### D4. The namespace renderer keeps the access files as Git holds them

Before this change `ManifestRenderer.render` rebuilt `serviceaccounts.yaml` and `rolebindings.yaml` on every namespace
change from the names alone, so a namespace PATCH would have dropped a ServiceAccount's labels. Now the access plugins own
those two files (`core/access.py`, `render`) and a namespace change keeps them byte for byte; a ServiceAccount write changes
only them, so it never carries a tier or quota change. `NamespaceSpec` loses `service_accounts`, `grants` and `scc_grants`;
`spec_from` drops them from a plan stored before, and the plan hash check refuses a stored plan that rendered otherwise.

### D5. Names and identities

- A ServiceAccount name is a DNS-1123 subdomain (Kubernetes' `ValidateServiceAccountName`). `default`, `builder` and
  `deployer` are made in every namespace by the platform's controllers: refused (`reserved-serviceaccount`). A name the
  cluster has without `cmapi.net/managed` is 409 `serviceaccount-exists-unmanaged`, as a namespace is.
- A grant's RoleBinding is `<sa>-<clusterrole>` (the renderer's name before this change), `<sa>-role-<role>` for a Role, and
  `<sa>-scc-<scc>`; a taken name, or the same role under another name, is 409 `grant-exists`.
- Deleting a ServiceAccount removes every grant cmapi wrote for it in the same request: a binding left behind would give its
  role to a ServiceAccount of the same name made later. A binding written by hand that also names it is kept, with a warning.

### D6. Optimistic concurrency: the namespace's ETag

A ServiceAccount and its grants are files of the namespace's folder, so the folder's ETag (`folder_etag`) is theirs. A
delete and a change of metadata need If-Match with it (RFC 9110, section 13.1.1, as the namespace writes do); a create takes
none, since it adds an object and a duplicate is 409. One open request per namespace (the existing lock) covers them.

### D7. `clusterRoles` fails closed (#257, carried to this story)

`ApprovalRules._matches` read `set(f.get("clusterRoles", [])) <= set(policy)`: a missing fact was the empty set, a subset of
every list, so `baseline-sa-grants` would have auto-approved any role. Now a policy that names `clusterRoles` matches only a
request whose fact is a non-empty list, each role listed; and every access request sets the fact.

### D8a. A revert of a ServiceAccount request is that plugin's

`open_revert` judged every revert as a namespace update. The revert of an anyuid removal would have given anyuid back with the
change count (0 in rnd and dev) and no check of today's allowlist. Now a revert of an access request keeps its plugin, and
the grants it gives back are judged as new ones (`restored_access_facts`): against today's allowlist (refused otherwise, the
request stays `sync_failed`), with the facts `clusterRoles` and `scc`. A revert that gives back more than one SCC is refused,
since the rules read one SCC. The shipped anyuid rule reads `action != "remove"`: removing anyuid needs no platform approver.

Extended by the review of #901 (finding 1): a **namespace** restore gives grants back too, since the revert of a namespace's
delete writes the whole folder back, its ServiceAccounts and grants with it. So `open_revert` judges the grants of every
restore, whatever the plugin (`restored_access_facts`): each one that the restore adds is judged as a new grant, against
today's allowlist and by a **live re-read** of its role (`check_role`, `check_scc`, the same checks a grant takes), and a
ServiceAccount whose labels or annotations it writes gives `keyClasses` and `sensitiveKeyChanged` as a change of them would
(finding 3). The ruled choices: a plain grant given back by a namespace restore takes no extra seat beyond the rules' own
(as an access revert does), and the two fail-closed refusals of a restore (several SCCs; a grant that today's checks refuse)
stand.

### D8b. A removal is action `remove`, never `delete`

The lifecycle reads `delete` as a namespace's delete: the whole folder goes and the namespace waits for a prune
(`jobs/pr_checks.py`, `merge.py`, `watch_sync.py`). Removing a ServiceAccount or a grant keeps both, so its request is
`remove`: delivered as a change, its objects pruned in apply mode and read back absent (`plan_read.removed_objects`). The
approval rules count it as a change (`action_kind`).

### D8c. Reads only for a namespace cmapi manages

The reader lists ServiceAccounts and RoleBindings in every namespace of the cluster. The ServiceAccount reads answer only for
a namespace whose folder Git holds, as the writes do (`plan_access`); any other is 404 `object-not-found`
(`plugins/serviceaccounts/router.py`, `_service_accounts`; the review's missed finding B). Without this, `objects:read` in the
cluster's environment read the access of `kube-system`, the platform's namespaces and other tenants' through these routes.

### D8. The confirming read compares a ServiceAccount's labels and annotations

`read_plan` compared only the Namespace's metadata (#751). A ServiceAccount's metadata is now a request's own (PATCH and PUT
`.../metadata`), so its labels and annotations are compared the same way; a key that only the cluster writes, such as
OpenShift's pull-secret annotation, is not in the plan and is not compared.

## Review and ruling (#901, 2026-12-02)

Reviewer 1 (Codex gpt-6.2-astra) and reviewer 2 (Fable, checking reviewer 1's code) reviewed the PR. Reviewer 1's report and
patch are `review/reviewer-1-codex.md` and `review/reviewer-1-codex-fix.diff`; reviewer 2's final patch, applied byte for byte
as commit `dfcbe928`, is `review/reviewer-2-final-fix.diff`. Reviewer 2's report reached the coordinator as its final message
and is not a file of this folder. The coordinator accepted reviewer 2's rulings:

| Finding | Ruling | As built |
|---|---|---|
| 1. A namespace restore gives grants back unjudged | Accepted | D8a: every restore's grants judged, with a live re-read |
| 2. The inverse copies the whole previous folder | Rejected | A revert restores the folder as it was before the plan, as docs/01 defines it |
| 3. An SA metadata revert takes the Namespace's key classes | Accepted | `restored_access_facts` gives the ServiceAccounts' `keyClasses` and `sensitiveKeyChanged` |
| 4. A role name could carry a query or fragment into the URL | Accepted | The name is one path segment (`core/clients/kube.py`) |
| 5. Recheck the role at delivery | Rejected, recorded as a residual | See "Residual" below |
| 6. The admin exemption covers all RBAC resources | Accepted | Narrowed to roles and rolebindings: decision 16 as the owner meant it |
| 7, missed A. A Role or ClusterRole could be applied | Accepted | `core/sync.py` refuses both kinds in apply; `test_apply_write_scope_756` passes again |
| 8. A live-only binding of the generated name | Accepted | 409 `grant-exists` after a live list of the namespace's RoleBindings (the ruled extra list per grant create) |
| 9a. An unchanged sibling stamped with the new request ID | Accepted | Written back as Git holds it |
| 9b, 9c. Mixed-file rewrites, non-canonical file names | Rejected | The access files are the renderer's own; a hand-made layout is out of scope |
| 10. Unmapped-cluster reads and replay environment re-checks | Rejected here | Filed as #923, for the helpers every plugin shares |
| 11. Git and live bind different roles under one name | Accepted | Two rows (`_rows` keys on name and role) |
| Missed B. Reads of namespaces cmapi does not manage | Accepted | D8c |
| C | Filed as #924 | — |

**Residual (finding 5).** The plan reads the role live and judges it; the RoleBinding is delivered later. A RoleBinding's
`roleRef` cannot change once made (kubernetes/api release-1.31, `rbac/v1/types.go`, RoleBinding: "RoleRef can reference a
Role in the current namespace or a ClusterRole in the global namespace. ... This field is immutable", read 2026-12-02), so the
binding always names the role the plan judged; and widening that role after the plan needs `escalate` on it or holding the
added permissions (Kubernetes RBAC, "Restrictions on role creation or update"), which is the cluster's own control, not
cmapi's. A role widened between plan and delivery is not caught by cmapi; the admission policy of #899 is where it would be.

## Not built here

| Part | Why | Follow-up |
|---|---|---|
| `sa-tokens` (`POST .../tokens`) | Not in this stream's brief; docs/01 keeps SA token guardrails deferred | Story #23 mentions the token-issuance boundary review |
| The Kyverno rendering of the subject rule and the allowlists | docs/02, "Policy in one place": "not rendered yet"; cmapi's own checks are the refusal (#342) | #899 (sev:low) |
| The deliverer's rights for apply mode on CRC: `bind` on the allowlisted roles and a ValidatingAdmissionPolicy that admits these RoleBindings | A change of a reviewed containment (`test_deliverer_cannot_bind_admin_edit_or_view_anywhere` pins it) that needs its own design and both reviewers; no cluster access in this stream | #898 (sev:high: it blocks the CRC proof) |
| A ClusterRoleBinding to a ServiceAccount | docs/05: "never through self-service; platform GitOps only" | None |
