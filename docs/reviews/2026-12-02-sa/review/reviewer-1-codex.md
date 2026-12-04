# PR 901 · Reviewer 1 · 2026-12-02

**Request changes.** The ordinary grant constructor makes a namespaced RoleBinding with one local ServiceAccount subject. The most consequential exceptions occur on other paths. A namespace restore can give back grants under namespace approval rules, a metadata restore can miss a sensitive-key change, and the role inspected by the planner can differ from the one bound at delivery.

All source locations below refer to the original `head/` tree. For Python implementation files, paths beginning with `core/`, `jobs/` and `plugins/` are relative to `cmapi/src/cmapi/`. The full proposed fixes and regression tests are in the appendix and in [codex-fix.diff](codex-fix.diff). Each test named below is **not run**. The required load probe returned `Operation not permitted`. No database, cluster, Git command or test runner was used. Python syntax was checked by parsing the edited files. The code index pointed at a different checkout and reported 30 stale files, so line references come from the supplied snapshot.

## Findings requiring changes

| Severity | Original source | Scenario and fix | Regression in the patch |
|---|---|---|---|
| High | `jobs/open_pr.py:126`, `core/access_plan.py:345` | A namespace delete saves its access files. Restoring that namespace skips the access branch entirely. Even for an access revert, the detector compares binding name and stringified roleRef, ignores the subject, and accepts a local Role without reading it. Re-evaluate the actual inverse for every plugin. Check the restored subject, ownership, role kind, enabled plugin, current role rules and allowlist. Keep the renderer’s specific token-issuer binding. Carry each restored plugin into the approval decision so a namespace auto-policy cannot waive its grant approvals. | `test_namespace_restore_judges_the_access_it_restores` checks the actual inverse of a namespace delete and its two dev admin approval seats. The existing test at line 485 checks an SCC removed from today’s allowlist. |
| High | `jobs/open_pr.py:84`, `core/access_plan.py:112` | The inverse copies the entire previous folder. A change to a different file after delivery can be undone under the original request’s plugin. Preserve current bytes for files the access request did not change, preserve independent access edits on namespace updates, and refuse a conflicting later edit to a file being reversed. Namespace create/delete retain their whole-folder semantics. | `test_revert_preserves_independent_paths` covers an independent namespace edit, a changed grants file and a same-file conflict. |
| High | `jobs/open_pr.py:135`, `core/pipeline.py:1153`, `core/approvals.py:314` | The inverse of an SA metadata change takes key classes and sensitivity from the Namespace. An unchanged Namespace contributes an empty set, which satisfies the shipped team-only auto-policy, including in environments whose ordinary change requires review. Compute the metadata delta for the actual SA, merge classes and sensitivity with the namespace facts, and require affirmative evidence of a key class for that auto-policy. | `test_metadata_revert_uses_the_serviceaccounts_changed_keys`, `test_missing_metadata_facts_do_not_match_team_only_policy`. |
| High | `core/access.py:61`, `core/clients/kube.py:353`, `core/access_plan.py:223` | Legal RBAC path-segment data can contain a query or fragment delimiter. Interpolating the name into a URL can read a different object while the binding contains the original name. Percent-encode the segment and verify the returned kind, namespace and name before judging its rules. | `test_role_reader_encodes_the_object_name_as_one_segment` checks the outbound path without making a network call. |
| High | `core/access_plan.py:230`, `jobs/apply.py:136`, `jobs/merge.py:163`, `jobs/watch_sync.py:152` | A role can change while the request is waiting for approvals. A hash of the binding’s YAML does not cover the referenced role. Recheck newly granted access before cmapi applies or merges it, including the post-merge apply path. Preserve the existing retry behavior for unavailable readers and uncertain merges. | `test_role_is_checked_again_at_delivery` changes the synthetic reader’s role after planning and expects delivery to stop before writing the binding. |
| Medium · security | `core/access.py:138`, `:184`, `:190`, `:205` | The admin exemption suppresses writes to all RBAC resources, beyond the owner’s exception for Roles and RoleBindings. The impersonation filter misses wildcard subresources, malformed SCC rule elements are skipped, and the loader accepts a configured cluster-admin name. Narrow the exception, recognize subresource wildcards, reject malformed rules and reserve the prohibited ClusterRole name in configuration. A forbidden rule in a ClusterRole is a policy finding even when namespace scope independently limits its effect. | `test_role_target_and_exception_boundaries`, `test_impersonation_filter_recognizes_subresource_wildcards`. |
| Medium · security | `core/clients/kube.py:45`, `core/sync.py:106` | Adding a read endpoint for Role extends the resource table that authorizes namespaced apply and prune. A folder containing a Role can now pass the worker’s local kind check. Keep role definitions read-only, including on restores. The shipped deliverer RBAC independently limits actual writes. | `test_a_role_reader_path_does_not_enable_delivery`. |
| High | `core/access_plan.py:243`, `core/access.py:288` | Grant creation checks one Git file. A live-only binding can already own the generated name. With the same immutable roleRef, applying the generated binding can replace its subjects. A multi-subject binding or a binding in a different manifest can already grant the requested role. Check all folder bindings and the namespace’s live bindings, and reserve the renderer’s token-issuer name. | `test_new_binding_respects_live_ownership` expects a conflict before approval. |
| Medium | `core/access.py:272`, `:325`, `core/render/manifests.py:283` | Editing one access document can stamp an unrelated handwritten sibling with the new request ID or drop a different kind filtered out on read. A namespace edit marks a noncanonical file containing a grant for removal. Preserve unchanged objects verbatim at the data level, refuse a destructive mixed-file rewrite, and preserve standalone access files during namespace rendering. | `test_access_edit_preserves_handwritten_siblings`, `test_namespace_edit_preserves_grants_in_nonstandard_files`. |
| Medium · security | `plugins/serviceaccounts/router.py:75`, `:249`, `plugins/namespaces/router.py:92` | A connected cluster without a clusters.yaml policy skips the environment check for reads. An idempotent replay can also return a request after the caller’s environment grant is narrowed. Require an unrestricted read grant for an unmapped cluster, and check the current target and stored request environments for access replays. This includes the replay lookup following a submit conflict. | `test_unmapped_access_reads_need_an_unrestricted_role`, `test_access_replay_rechecks_the_environment`. |
| Medium | `plugins/serviceaccounts/router.py:169` | When Git and the live cluster bind different roles under the same binding name, the API reports the Git role as present on the cluster and omits the live role. Join on binding name **and** role reference. The existing response fields can express two rows with independent provenance. | `test_roles_that_drift_between_git_and_the_cluster_are_listed_separately`. |

The delivery check narrows the interval during which roles can drift. Kubernetes resolves a RoleBinding by reference throughout its lifetime. An application-level read cannot make a Git merge atomic with an API-server role change or constrain subsequent role edits. The decision record already assigns admission and deliverer containment to #899 and #898. None of the unit fixtures proves either control in a cluster.

For an inverse affecting more than one ServiceAccount or mixing role kinds, the proposed patch refuses when the approval rules’ singular facts cannot describe it. This extends the existing multiple-SCC behavior. A conflicting later edit to the same access file likewise requires a fresh plan. These are observable choices for reviewer 2 to verify.

## Results against the six claims

1. **Grant scope.** `core/models.py:26` forbids extra fields and `:1497` admits two role kinds. `core/access.py:294` constructs the kind, namespace, subject and roleRef server-side. `core/access_plan.py:219` uses exact ClusterRole membership. A differently cased name denotes a different object. A literal copy of cluster-admin rules is refused by the wildcard escalation check, regardless of its name. The default admin exception applies only to that named ClusterRole. A local Role named admin receives ordinary inspection. Regular role grants inspect SCC use independently of the role’s name. `core/access_plan.py:274` checks SCC membership and then the dedicated ClusterRole. The findings above limit the stronger claim that *all* write paths enforce these properties.
2. **Approval facts.** `core/access_plan.py:121`, `:237`, `:286` supply the SA and plugin-specific facts. A local Role has an empty ClusterRole list. `core/approvals.py:316` requires a nonempty list wholly contained in the policy list. `core/expression.py:36` admits the new fact names. The extra platform seat for admin and anyuid occurs in all seven approval-rules files and both embedded ConfigMaps, e.g. `examples/config/approval-rules.yaml:65`, `:69`, CRC `20-config.yaml:136` and kind `20-config.yaml:126`. Thresholds follow pattern waivers and an added seat prevents auto-approval (`core/approvals.py:217`, `:279`). The shipped baseline SA grant auto-policy is disabled. An ordinary dev create therefore needs its base seat plus the extra seat for these two grants. The remove exception and the environment’s base counts stand as shipped.
3. **Reverts.** `jobs/open_pr.py:117` preserves the access plugin. A single access-plugin anyuid restoration does check today’s SCC list and can require one seat as a dev update. The namespace restore, live-rule, subject, snapshot and metadata exceptions are material. The existing revert test uses an SCC grant removal and cannot establish the namespace-delete case.
4. **Write path.** `core/access_plan.py:103` checks the folder ETag, `:112` overlays the access render on the previous folder, and `core/access.py:319` iterates the two owned files. The namespace renderer copies their normal paths at `core/render/manifests.py:271`. Stored namespace specs are rerendered and hash checked at `jobs/delivery.py:78`. `plugins/serviceaccounts/router.py:248` handles dry run before submit, `:263` fingerprints route, target and body, and `:377` distinguishes PUT from PATCH. `plugins/namespaces/router.py:77` requires a key for submit. Removals and metadata changes carry the precondition through planning and replay. A replay requires an If-Match value but does not compare the old successful request against a newer folder. The new route/target regression also checks a successful replay and a missing replay precondition. The normal two-file guarantee does not cover the original whole-folder revert or noncanonical renderer cleanup.
5. **Reads and grants to the reader.** `plugins/serviceaccounts/router.py:95`, `:140` combine live SAs with Git, expose grants and SCCs on the list, and derive management from Git’s label plus platform names. `:157` and the metadata GET expose the quoted folder ETag. It measures Git concurrency and can remain constant through live drift. CRC and kind readers grant exactly get on roles and clusterroles (`deploy/manifests/environments/crc/reader/00-cmapi-reader.yaml:44`, `deploy/kind-import/reader.yaml:36`). SAs and bindings use list. The separate onboarding example already grants get/list/watch on RBAC (`examples/baseline/cmapi-reader-rbac.yaml:30`). The shipped CRC deliverer has a narrower bind grant, a documented dependency for live delivery.
6. **Tests.** The 21 functions in `cmapi/tests/service/test_serviceaccounts_23.py` describe 22 pytest cases because line 470 runs against two manifests. The following is an assertion-level review. It does not claim an observed mutation score.

| Original test line(s) | What removal of a guard would expose, and what can survive |
|---|---|
| 124 | Checks the create plan, metadata, approval, delivery, delete precondition and absence. Checking for open PRs alone does not prove a dry run left zero pending rows. |
| 153, 180 | Check grant types, same-grant conflict, removal and cascade diff. The second case uses a single managed grant. It does not exercise a live-only collision or mixed-subject ownership. |
| 191 | The changes map detects an access-file delta. Reading main again after a dry run alone would pass even if the plan were wrong. The core test at `test_render_listquery_config.py:249` compares rendered bytes. |
| 205 | Checks missing If-Match, reserved metadata, PATCH delivery and PUT omission. There is no metadata inverse or stale-tag case here. |
| 246, 259 | The first catches loss of the positive ClusterRole fact and role kind. The default empty list masks removal of an explicitly empty Role fact. The second exercises missing, empty, allowed and mixed membership against an **enabled** policy. Replacing the guard with the old subset expression fails its assertions. |
| 280, 320, 333 | Reach concrete refusal codes, configuration replacement, wildcard rules, the normal admin exemption and a bind denial. The anyuid test mutates a valid role. These tests miss malformed rule elements, the breadth of the admin exception and URL-level name resolution. |
| 345, 363, 380 | Check schema refusal, local subject construction, reserved create names, unmanaged create conflicts and missing managed SAs. The schema scan checks top-level properties of referenced bodies. It cannot establish a property of every nested schema or historical revert. |
| 406 | Checks the exact anyuid seats, distinct approvers, PR, audit events and live subject. **Low** at line 445: the fallback to a truthy merge SHA lets the history assertion pass without a matching request ID in any commit. Report only. |
| 448 | Removing SA metadata comparison leaves the missing-label assertion with zero differences. It does not independently test dropped annotations or every skip rule. |
| 460 | Three POSTs as viewer refuse. Removing one permission check can still pass via the other layer. It does not distinguish grants:write from serviceaccounts:write or cover PATCH, PUT and DELETE. |
| 470 (CRC and kind) | Removing get from either checked manifest fails that case. **Low** at line 481: selecting only the exact resource/group pair cannot detect a separate wildcard rule that broadens effective authority. Report only. |
| 485 | The positive branch pins plugin, update, SCC and exact seat. The negative branch changes the allowlist and checks transaction rollback. It leaves the live role definition unchanged. |
| 525, 556, 568 | Pin list provenance for ordinary fixtures, allowed-value messages, and admin’s two-seat create, live rule rejection and zero-seat dev removal. Uniform live/Git references mask the drift bug. |

Two regression concerns also predate the feature. For #257, the planner test at 246 and the fail-closed rule test at 259 cover different guards as described above. For confirming reads, `cmapi/tests/core/test_read_plan_751.py:180` checks missing children and a drifted binding; the new line-448 test checks SA metadata. The two pre-existing core regression tests **adapted in the supplied diff** remain meaningful: `cmapi/tests/core/test_render_listquery_config.py:236` checks the final binding file becomes a removal, and `cmapi/tests/core/test_yaml_quoting_355.py:88` sends ambiguous SA names through the access renderer and checks the resulting scalar types. No guard was removed and executed in this review.

## Primary sources consulted on 2026-12-02

Kubernetes describes admin as including the “ability to create roles and role bindings within the namespace”. Its binding restriction evaluates permissions “at the same scope as the role binding” and also recognizes explicit bind authority. The edit role can run workloads with other ServiceAccounts in the namespace. This is a property of the accepted role itself. [Kubernetes RBAC, user-facing roles](https://kubernetes.io/docs/reference/access-authn-authz/rbac/#user-facing-roles) · [Privilege escalation prevention](https://kubernetes.io/docs/reference/access-authn-authz/rbac/#restrictions-on-role-binding-creation-or-update)

Kubernetes’ bootstrap policy aggregates admin from named selectors and grants read/write on “roles”, “rolebindings” in its admin contribution. The editor contribution includes ServiceAccount impersonation. [Kubernetes 1.31 bootstrap policy](https://github.com/kubernetes/kubernetes/blob/release-1.31/plugin/pkg/auth/authorizer/rbac/bootstrappolicy/policy.go)

OpenShift release-4.18 ships “name: system:openshift:scc:anyuid” with one rule containing security.openshift.io, securitycontextconstraints, the single resource name anyuid and the verb use. The nonroot-v2 manifest has the analogous single named rule. Both manifests were read from the release branch. OKD explains that “even project administrators are unable to grant access to an SCC” by default. [OpenShift anyuid manifest](https://github.com/openshift/cluster-kube-apiserver-operator/blob/release-4.18/bindata/bootkube/scc-manifests/0000_20_kube-apiserver-operator_00_cr-scc-anyuid.yaml) · [OpenShift nonroot-v2 manifest](https://github.com/openshift/cluster-kube-apiserver-operator/blob/release-4.18/bindata/bootkube/scc-manifests/0000_20_kube-apiserver-operator_00_cr-scc-nonroot-v2.yaml) · [OKD 4.18 SCC authorization](https://docs.okd.io/4.18/authentication/managing-security-context-constraints.html#role-based-access-to-security-context-constraints)

RFC 3986 identifies “?” and “#” as generic URI delimiters. RFC 9110 requires the “strong comparison function” for If-Match. D6 separately defines the namespace-folder token and the shipped replay behavior. [RFC 3986 §2.2, January 2005](https://www.rfc-editor.org/rfc/rfc3986#section-2.2) · [RFC 9110 §13.1.1, June 2022](https://www.rfc-editor.org/rfc/rfc9110#section-13.1.1)

## Full fix and test code

The unified diff uses paths relative to the reviewed tree. All regression tests in it are **not run**.

```diff
--- a/cmapi/src/cmapi/core/access.py
+++ b/cmapi/src/cmapi/core/access.py
@@ -28,6 +28,7 @@
 from typing import Any, Iterable, Mapping
 
 from cmapi.core import kube_yaml
+from cmapi.core.errors import Problem
 
 SERVICE_ACCOUNTS_FILE = "serviceaccounts.yaml"
 BINDINGS_FILE = "rolebindings.yaml"
@@ -137,6 +138,8 @@
             if key == "clusterRoles":
                 if not is_rbac_name(name):
                     problems.append(f"{where}{key}: {name!r} is not a ClusterRole name")
+                elif name == "cluster-admin":
+                    problems.append(f"{where}{key}: cluster-admin cannot be granted")
                 elif name.startswith(SCC_ROLE_PREFIX):
                     # One gate for each SCC: the sccs list, and its own approval facts (scc). A ClusterRole of an SCC here would
                     # grant the SCC through the role allowlist instead.
@@ -174,20 +177,31 @@
     passes the writes of Roles and RoleBindings that define it. Every other finding still refuses it: escalate or bind,
     impersonating a user or a group, using an SCC (an `admin` aggregated with such a rule on a cluster is not the default role)."""
     reasons: list[str] = []
-    for rule in rules if isinstance(rules, list) else []:
+    if rules is None:
+        return []  # Kubernetes omits rules on an empty role.
+    if not isinstance(rules, list):
+        return ["malformed role rules"]
+    for rule in rules:
         if not isinstance(rule, Mapping):
-            continue
+            return ["malformed role rule"]
+        for key in ("apiGroups", "resources", "verbs"):
+            values = rule.get(key, [])
+            if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
+                return ["malformed role rule"]
         groups = set(rule.get("apiGroups") or [])
         resources = set(rule.get("resources") or [])
         verbs = set(rule.get("verbs") or [])
         if groups & _RBAC_GROUPS and resources & _RBAC_RESOURCES:
-            if verbs & _RBAC_WRITES and not exempt_rbac_writes:
+            writes = resources & _RBAC_RESOURCES
+            if exempt_rbac_writes:
+                writes -= {"roles", "rolebindings"}
+            if verbs & _RBAC_WRITES and writes:
                 reasons.append(f"it may {'/'.join(sorted(verbs & _RBAC_WRITES))} "
-                               f"{'/'.join(sorted(resources & _RBAC_RESOURCES))}")
+                               f"{'/'.join(sorted(writes))}")
             if verbs & _RBAC_ESCALATION:
                 reasons.append(f"it may {'/'.join(sorted(verbs & _RBAC_ESCALATION))} "
                                f"{'/'.join(sorted(resources & _RBAC_RESOURCES))}")
-        impersonated = sorted(r for r in resources if r in _IMPERSONATED or r.startswith("userextras"))
+        impersonated = sorted(r for r in resources if r in _IMPERSONATED or r == "userextras" or r.startswith(("userextras/", "*/")))
         if verbs & {"impersonate", "*"} and groups & _IMPERSONATION_GROUPS and impersonated:
             reasons.append(f"it may impersonate {'/'.join(impersonated)}")
         if groups & _SCC_GROUPS and resources & _SCC_RESOURCES and verbs & {"use", "*"}:
@@ -203,8 +217,7 @@
     want = {"apiGroups": ["security.openshift.io"], "resources": ["securitycontextconstraints"],
             "resourceNames": [scc], "verbs": ["use"]}
     rules = role.get("rules") or []
-    if role.get("aggregationRule") or not rules or any(
-            {k: sorted(r.get(k) or []) for k in want} != want for r in rules if isinstance(r, Mapping)):
+    if "aggregationRule" in role or not isinstance(rules, list) or not rules or any(r != want for r in rules):
         return f"{SCC_ROLE_PREFIX}{scc} grants more than use on the SCC {scc}"
     return None
 
@@ -287,7 +300,7 @@
 
     def same_grant(self, sa: str, kind: str, role: str) -> dict[str, Any] | None:
         """A binding that already gives the ServiceAccount this role, whatever its name."""
-        return next((b for b in self.bindings if sole_subject(b, self.namespace) == sa
+        return next((b for b in self.bindings if names_subject(b, sa, self.namespace)
                      and (b.get("roleRef") or {}).get("kind") == kind and (b.get("roleRef") or {}).get("name") == role), None)
 
 
@@ -320,11 +333,18 @@
                              (BINDINGS_FILE, after.bindings, before.bindings)):
         if docs == held:
             continue
+        path = folder_path + name
+        if len(kube_yaml.load_all(previous.get(path))) != len(held):
+            raise Problem.conflict("invalid-transition", f"{name} contains other objects: separate them before editing")
+
         written = []
         for doc in sorted(docs, key=lambda d: str(_meta(d).get("name"))):
+            was = old.get((doc.get("kind"), _meta(doc).get("name")))
+            if was == doc:
+                written.append(doc)
+                continue
             d = _without_request_id(doc)
             meta = d.get("metadata") or {}
-            was = old.get((d.get("kind"), meta.get("name")))
             kept_id = ((_meta(was).get("annotations") or {}).get("cmapi.net/request-id")
                        if was is not None and _without_request_id(was) == d else None)
             # The order the namespace renderer writes: name, namespace, labels (system first), annotations, then the rest.
--- a/cmapi/src/cmapi/core/access_plan.py
+++ b/cmapi/src/cmapi/core/access_plan.py
@@ -15,15 +15,16 @@
 from dataclasses import dataclass, field, replace
 from typing import Any, Callable, Mapping
 
-from cmapi.core.access import (ADMIN_ROLE, BINDINGS_FILE, PLATFORM_SERVICE_ACCOUNTS, SCC_ROLE_PREFIX, AccessFolder,
-                               binding_doc, grant_name, is_managed, is_rbac_name, is_subdomain, names_subject, render, scc_grant_name,
+from cmapi.core import kube_yaml
+from cmapi.core.access import (ACCESS_FILES, ADMIN_ROLE, BINDINGS_FILE, RBAC_GROUP, PLATFORM_SERVICE_ACCOUNTS, SCC_ROLE_PREFIX, AccessFolder,
+                               binding_doc, grant_name, is_managed, is_rbac_name, is_subdomain, names_subject, render, sole_subject, scc_grant_name,
                                scc_role_problem, unsafe_rules)
 from cmapi.core.clients.kube import BadResponse, ClusterUnreachable, KubeError
 from cmapi.core.errors import Problem
 from cmapi.core.identity.claims import Identity
-from cmapi.core.pipeline import Pipeline, Plan, check_if_match, count_refusal, folder_etag, namespace_doc, refuse_errors
+from cmapi.core.pipeline import Pipeline, Plan, check_if_match, count_refusal, folder_etag, metadata_of, namespace_doc, refuse_errors
 from cmapi.core.ports import CapacityResult, Finding
-from cmapi.core.render.manifests import diff_files, folder
+from cmapi.core.render.manifests import TOKEN_ISSUER, diff_files, folder, objects_of
 
 # The plugins of docs/02's module table, each its own name in plugins.yaml and in the approval rules' `plugin` fact.
 SERVICEACCOUNTS, SA_GRANTS, SCC_GRANTS, METADATA = "serviceaccounts", "sa-grants", "scc-grants", "metadata"
@@ -55,6 +56,7 @@
     instance: str
     before: AccessFolder
     namespace_labels: Mapping[str, str]
+    git_bindings: list[dict[str, Any]] = field(default_factory=list)
 
     @property
     def sources(self) -> dict[str, str]:
@@ -104,7 +106,7 @@
     if precondition:
         check_if_match(if_match, etag, precondition)
     labels = (ns_doc.get("metadata") or {}).get("labels") or {}
-    target = Target(p, who, cluster_id, ns, env, p.cfg.name, AccessFolder.read(prev, ns), labels)
+    target = Target(p, who, cluster_id, ns, env, p.cfg.name, AccessFolder.read(prev, ns), labels, objects_of(prev, "RoleBinding"))
     result = edit(target)
     base = folder(cluster_id, ns)
 
@@ -136,7 +138,7 @@
     """The ServiceAccount of the path as Git holds it, made by cmapi; 404 otherwise. A ServiceAccount that Git holds without
     cmapi.net/managed was written by hand: cmapi does not change it or grant it anything."""
     doc = t.before.service_account(sa)
-    if doc is None or not is_managed(doc):
+    if doc is None or not is_managed(doc) or doc["metadata"].get("namespace") != t.namespace or sa in PLATFORM_SERVICE_ACCOUNTS:
         raise Problem(404, "object-not-found", f"{sa} is not a ServiceAccount that cmapi manages in {t.namespace} on "
                                                f"{t.cluster_id}")
     return doc
@@ -202,9 +204,54 @@
 # ---------------------------------------------------------------------------------------------------- grants
 
 
-def _role(t: Target, kind: str, role: str) -> dict[str, Any] | None:
-    namespace = t.namespace if kind == "Role" else None
-    return t.live(f"{kind} {role}", lambda c: c.get_object(kind, namespace, role))
+def _role(p: Pipeline, cluster: str, ns: str, kind: str, name: str) -> dict[str, Any] | None:
+    namespace = ns if kind == "Role" else None
+    try:
+        obj = p.registry.cache(cluster).client.get_object(kind, namespace, name)
+    except (ClusterUnreachable, KubeError, BadResponse) as exc:
+        raise Problem(503, "cluster-unreachable", f"Cannot read {kind} {name} on {cluster}", extra={"retryAfter": 30}) from exc
+    if obj is not None:
+        meta = obj.get("metadata") or {}
+        if obj.get("kind") != kind or meta.get("name") != name or meta.get("namespace") != namespace:
+            raise Problem(503, "cluster-unreachable", f"Reader returned a different object for {kind} {name}")
+    return obj
+
+
+def check_role(p: Pipeline, cluster: str, ns: str, env: str, kind: str, role: str) -> None:
+    if not is_rbac_name(role):
+        raise Problem.unprocessable("validation-failed", f"{role!r} is not a {kind} name")
+    allowlist = p.cfg.access.allowlist(env)
+    if kind == "ClusterRole" and role not in allowlist.cluster_roles:
+        raise Problem.policy_violation(f"ClusterRole {role} is not on the {env} allowlist", [
+            {"code": "not_allowlisted", "field": "name", "detail": f"the ClusterRoles a ServiceAccount may get in {env} "
+                                                                  f"are {list(allowlist.cluster_roles)}"}])
+    live = _role(p, cluster, ns, kind, role)
+    if live is None:
+        raise Problem.policy_violation(f"{kind} {role} is not on {cluster}", [
+            {"code": "role_not_found", "field": "name", "detail": f"no {kind} {role}"
+                                                                 + (f" in {ns}" if kind == "Role" else "")}])
+    # The owner's decision of 2026-12-02: the allowlisted ClusterRole admin may write Roles and RoleBindings, which is what
+    # it is; nothing else of it is exempt, and no other role (a Role named admin included) is.
+    unsafe = unsafe_rules(live.get("rules"), exempt_rbac_writes=kind == "ClusterRole" and role == ADMIN_ROLE)
+    if unsafe:
+        raise Problem.policy_violation(f"{kind} {role} cannot be granted to a ServiceAccount", [
+            {"code": "role_unsafe", "field": "name", "detail": reason} for reason in unsafe])
+
+
+def check_scc(p: Pipeline, cluster: str, ns: str, env: str, scc: str) -> str:
+    if not is_subdomain(scc):
+        raise Problem.unprocessable("validation-failed", f"{scc!r} is not an SCC name")
+    allowlist = p.cfg.access.allowlist(env)
+    if scc not in allowlist.sccs:
+        raise Problem.policy_violation(f"SCC {scc} is not on the {env} allowlist", [
+            {"code": "not_allowlisted", "field": "scc", "detail": f"the SCCs a ServiceAccount may get in {env} are "
+                                                                 f"{list(allowlist.sccs)}"}])
+    role = SCC_ROLE_PREFIX + scc
+    problem = scc_role_problem(_role(p, cluster, ns, "ClusterRole", role), scc)
+    if problem:
+        raise Problem.policy_violation(f"SCC {scc} cannot be granted on {cluster}", [
+            {"code": "scc_role_unusable", "field": "scc", "detail": problem}])
+    return role
 
 
 def create_grant(sa: str, kind: str, role: str) -> Callable[[Target], Edit]:
@@ -213,24 +260,7 @@
     ServiceAccount grant access itself (core/access.py, unsafe_rules)."""
     def edit(t: Target) -> Edit:
         managed_service_account(t, sa)
-        if not is_rbac_name(role):
-            raise Problem.unprocessable("validation-failed", f"{role!r} is not a {kind} name")
-        allowlist = t.pipeline.cfg.access.allowlist(t.env)
-        if kind == "ClusterRole" and role not in allowlist.cluster_roles:
-            raise Problem.policy_violation(f"ClusterRole {role} is not on the {t.env} allowlist", [
-                {"code": "not_allowlisted", "field": "name", "detail": f"the ClusterRoles a ServiceAccount may get in {t.env} "
-                                                                      f"are {list(allowlist.cluster_roles)}"}])
-        live = _role(t, kind, role)
-        if live is None:
-            raise Problem.policy_violation(f"{kind} {role} is not on {t.cluster_id}", [
-                {"code": "role_not_found", "field": "name", "detail": f"no {kind} {role}"
-                                                                     + (f" in {t.namespace}" if kind == "Role" else "")}])
-        # The owner's decision of 2026-12-02: the allowlisted ClusterRole admin may write Roles and RoleBindings, which is what
-        # it is; nothing else of it is exempt, and no other role (a Role named admin included) is.
-        unsafe = unsafe_rules(live.get("rules"), exempt_rbac_writes=kind == "ClusterRole" and role == ADMIN_ROLE)
-        if unsafe:
-            raise Problem.policy_violation(f"{kind} {role} cannot be granted to a ServiceAccount", [
-                {"code": "role_unsafe", "field": "name", "detail": reason} for reason in unsafe])
+        check_role(t.pipeline, t.cluster_id, t.namespace, t.env, kind, role)
         name = grant_name(sa, kind, role)
         _refuse_taken(t, sa, kind, role, name)
         binding = binding_doc(t.namespace, name, sa, kind, role, _system_labels(t), t.instance)
@@ -240,11 +270,16 @@
 
 
 def _refuse_taken(t: Target, sa: str, kind: str, role: str, name: str) -> None:
-    same = t.before.same_grant(sa, kind, role)
-    if same is not None:
-        raise Problem.conflict("grant-exists", f"{sa} already has {kind} {role} through RoleBinding {same['metadata']['name']}",
-                               grant=same["metadata"]["name"])
-    if t.before.binding(name) is not None or len(name) > 253:
+    live = t.live(f"RoleBindings of {t.namespace}", lambda c: c.list("RoleBinding", namespace=t.namespace)["items"])
+    bindings = [*t.git_bindings, *live]
+    for binding in bindings:
+        ref = binding.get("roleRef") or {}
+        if names_subject(binding, sa, t.namespace) and ref.get("kind") == kind and ref.get("name") == role:
+            existing = binding["metadata"]["name"]
+            raise Problem.conflict("grant-exists", f"{sa} already has {kind} {role} through RoleBinding {existing}",
+                                   grant=existing)
+    if (len(name) > 253 or name == TOKEN_ISSUER["role"]
+            or any(b.get("metadata", {}).get("name") == name for b in bindings)):
         raise Problem.conflict("grant-exists", f"The RoleBinding {name[:80]} that this grant would write is taken in "
                                                f"{t.namespace}, or its name is longer than 253 characters", grant=name[:253])
 
@@ -268,18 +303,7 @@
     never writes its users or groups."""
     def edit(t: Target) -> Edit:
         managed_service_account(t, sa)
-        if not is_subdomain(scc):
-            raise Problem.unprocessable("validation-failed", f"{scc!r} is not an SCC name")
-        allowlist = t.pipeline.cfg.access.allowlist(t.env)
-        if scc not in allowlist.sccs:
-            raise Problem.policy_violation(f"SCC {scc} is not on the {t.env} allowlist", [
-                {"code": "not_allowlisted", "field": "scc", "detail": f"the SCCs a ServiceAccount may get in {t.env} are "
-                                                                     f"{list(allowlist.sccs)}"}])
-        role = SCC_ROLE_PREFIX + scc
-        problem = scc_role_problem(_role(t, "ClusterRole", role), scc)
-        if problem:
-            raise Problem.policy_violation(f"SCC {scc} cannot be granted on {t.cluster_id}", [
-                {"code": "scc_role_unusable", "field": "scc", "detail": problem}])
+        role = check_scc(t.pipeline, t.cluster_id, t.namespace, t.env, scc)
         name = scc_grant_name(sa, scc)
         _refuse_taken(t, sa, "ClusterRole", role, name)
         binding = binding_doc(t.namespace, name, sa, "ClusterRole", role, _system_labels(t), t.instance)
@@ -335,40 +359,109 @@
     return edit
 
 
-def restored_access_facts(access: Any, env: str, ns: str, current: Mapping[str, str | None],
+def revert_target(cluster: str, ns: str, plugin: str, previous: dict, planned: dict, current: dict) -> dict:
+    """Keep unrelated access edits, and keep unrelated folder edits when reverting an access request."""
+    target = dict(previous)
+    paths = {folder(cluster, ns) + name for name in ACCESS_FILES}
+    if plugin in ACCESS_PLUGINS and namespace_doc(current) is None:
+        raise Problem.conflict("invalid-transition", "The namespace of the access request no longer exists")
+    for path in set(previous) | set(planned) | set(current):
+        if not previous or not planned or (plugin not in ACCESS_PLUGINS and path not in paths):
+            continue  # namespace creation and deletion own the whole folder
+        if previous.get(path) == planned.get(path):
+            if path in current:
+                target[path] = current[path]
+            else:
+                target.pop(path, None)
+        elif current.get(path) not in (planned.get(path), previous.get(path)):
+            raise Problem.conflict("invalid-transition", f"{path} changed since delivery: plan the inverse again")
+    return target
+
+
+def restored_access_facts(p: Pipeline, cluster: str, env: str, ns: str, current: Mapping[str, str | None],
                           restored: Mapping[str, str | None]) -> dict[str, Any]:
-    """The facts of a revert of a ServiceAccount request (jobs/open_pr.py, open_revert), which writes back the folder Git held
-    before it: the grants it gives again are judged as a new grant is, against today's allowlist of the environment (a role
-    or an SCC taken off the list since is refused, 422, and the request stays sync_failed), and the rules read the same facts
-    (clusterRoles, scc), so the shipped anyuid rule asks approver-platform again. "The revert is a new request through the
-    same approval rules" (docs/01, the state reverted)."""
+    """Judge changed grant identities, subjects and ServiceAccount metadata from the actual inverse."""
+    def refuse(detail: str) -> None:
+        raise Problem.policy_violation(detail, [{"code": "unsafe_restore", "detail": detail}])
+
+    for path, text in restored.items():
+        if text == current.get(path):
+            continue
+        held_docs = kube_yaml.load_all(current.get(path))
+        for doc in kube_yaml.load_all(text):
+            if doc in held_docs:
+                continue
+            kind = doc.get("kind", "")
+            if (kind in ("Role", "ClusterRole", "SecurityContextConstraints") or str(kind).endswith("List")
+                    or (kind == "RoleBinding" and doc.get("apiVersion") != f"{RBAC_GROUP}/v1")):
+                refuse(f"{kind} in {path} cannot be restored as an access grant")
     before, after = AccessFolder.read(current, ns), AccessFolder.read(restored, ns)
-    held = {(b["metadata"]["name"], str(b.get("roleRef"))) for b in before.bindings}
-    added = [b for b in after.bindings if (b["metadata"]["name"], str(b.get("roleRef"))) not in held]
-    allowlist = access.allowlist(env)
-    roles, sccs, errors = [], [], []
-    for b in added:
-        ref = b.get("roleRef") or {}
-        name = str(ref.get("name") or "")
-        if ref.get("kind") == "ClusterRole" and name.startswith(SCC_ROLE_PREFIX):
-            sccs.append(name.removeprefix(SCC_ROLE_PREFIX))
-            if sccs[-1] not in allowlist.sccs:
-                errors.append({"code": "not_allowlisted", "field": "scc", "detail": f"SCC {sccs[-1]} is not on the {env} "
-                                                                                   "allowlist"})
-        elif ref.get("kind") == "ClusterRole":
-            roles.append(name)
-            if name not in allowlist.cluster_roles:
-                errors.append({"code": "not_allowlisted", "field": "name", "detail": f"ClusterRole {name} is not on the {env} "
-                                                                                    "allowlist"})
-    if len(set(sccs)) > 1:
-        # The rules read one SCC (`scc`, a text): a revert that gives back several would be judged on one of them only.
-        errors.append({"code": "several_sccs", "field": "scc", "detail": f"the revert gives back the SCCs {sorted(set(sccs))}: "
-                                                                        "ask for each grant again"})
-    if errors:
-        raise Problem.policy_violation("The revert gives back grants that cannot be judged as new ones", errors)
-    facts: dict[str, Any] = {"clusterRoles": sorted(set(roles))}
-    if sccs:
-        facts["scc"] = sccs[0]
+    accounts, roles, kinds, sccs, classes = set(), set(), set(), set(), set()
+    sensitive = False
+    plugins = set()
+    for sa in {d["metadata"]["name"] for d in before.service_accounts + after.service_accounts}:
+        old, new = before.service_account(sa), after.service_account(sa)
+        if old == new:
+            continue
+        accounts.add(sa)
+        if new:
+            plugins.add(METADATA if old else SERVICEACCOUNTS)
+        left, right = metadata_of(old), metadata_of(new)
+        for meta in (left, right):
+            meta["annotation"].pop("cmapi.net/request-id", None)
+        delta = p.cfg.metadata.change_facts(left["label"], right["label"], left["annotation"], right["annotation"],
+                                            existing=old is not None)
+        classes.update(delta["keyClasses"])
+        sensitive |= delta["sensitiveKeyChanged"]
+
+    for kind in ("ClusterRoleBinding", "RoleBinding"):
+        held = objects_of(current, kind)
+        for binding in objects_of(restored, kind):
+            subject = sole_subject(binding, ns)
+            revived = subject and before.service_account(subject) is None and after.service_account(subject) is not None
+            if binding in held and not revived:
+                continue
+            meta = binding.get("metadata") or {}
+            ref = binding.get("roleRef") or {}
+            name, role_kind = ref.get("name"), ref.get("kind")
+            if kind != "RoleBinding" or meta.get("namespace") != ns or ref.get("apiGroup") != RBAC_GROUP:
+                refuse("Only a RoleBinding of the restored namespace can be restored")
+            # The namespace renderer owns exactly one cross-namespace reader binding.
+            if (meta.get("name") == TOKEN_ISSUER["role"] and role_kind == "ClusterRole" and name == TOKEN_ISSUER["role"]
+                    and binding.get("subjects") == [{"kind": "ServiceAccount", "name": TOKEN_ISSUER["sa"],
+                                                     "namespace": TOKEN_ISSUER["sa_namespace"]}]):
+                continue
+            sa = sole_subject(binding, ns)
+            account = after.service_account(sa) if sa else None
+            if (not account or not is_managed(account) or account["metadata"].get("namespace") != ns
+                    or sa in PLATFORM_SERVICE_ACCOUNTS or not is_managed(binding) or binding not in after.bindings):
+                refuse("A restored grant must belong to one managed ServiceAccount of this namespace")
+            accounts.add(sa)
+            if role_kind == "ClusterRole" and isinstance(name, str) and name.startswith(SCC_ROLE_PREFIX):
+                scc = name.removeprefix(SCC_ROLE_PREFIX)
+                plugins.add(SCC_GRANTS)
+                if scc not in p.cfg.access.allowlist(env).sccs:
+                    raise Problem.policy_violation("The restored SCC is no longer allowed", [
+                        {"code": "not_allowlisted", "field": "scc", "detail": f"SCC {scc} is not on the {env} allowlist"}])
+                check_scc(p, cluster, ns, env, scc)
+                sccs.add(scc)
+            elif role_kind in ("ClusterRole", "Role"):
+                plugins.add(SA_GRANTS)
+                check_role(p, cluster, ns, env, role_kind, name)
+                kinds.add(role_kind)
+                if role_kind == "ClusterRole":
+                    roles.add(name)
+            else:
+                refuse("Unknown role reference in restored binding")
+    if len(sccs) > 1 or len(kinds) > 1 or len(accounts) > 1:
+        refuse("The approval facts cannot describe every restored ServiceAccount, role kind or SCC")
+    for plugin in plugins:
+        p.check_plugin_offered(plugin, env)
+    facts: dict[str, Any] = {"restoredPlugins": sorted(plugins), "clusterRoles": sorted(roles),
+                             "keyClasses": sorted(classes), "sensitiveKeyChanged": sensitive}
+    for key, values in (("scc", sccs), ("roleKind", kinds), ("serviceAccount", accounts)):
+        if values:
+            facts[key] = next(iter(values))
     return facts
 
 
--- a/cmapi/src/cmapi/core/approvals.py
+++ b/cmapi/src/cmapi/core/approvals.py
@@ -185,6 +185,21 @@
         replace the facts about the sender). It must satisfy both, so delegation never lowers what the starter's own request
         needs (RFC 8693, section 1.1: the delegate acts with rights the starter delegated, no more), and a rule about the
         workflow client or about automated requests still adds its approvers."""
+        if facts.get("restoredPlugins"):
+            base = dict(facts)
+            plugins = base.pop("restoredPlugins")
+            req = self.decide(base, paused=paused, team_auto_today=team_auto_today)
+            for plugin in plugins:
+                component = self.decide({**base, "plugin": plugin}, paused=paused, team_auto_today=team_auto_today)
+                if component.approved_at_plan:
+                    continue
+                slots = {slot.group: slot for slot in component.slots}
+                for slot in req.slots:
+                    if slot.group not in slots or slot.count > slots[slot.group].count:
+                        slots[slot.group] = slot
+                req = replace(component, slots=tuple(slots.values()), reasons=tuple(dict.fromkeys(
+                    (*req.reasons, *component.reasons, f"restores access from {plugin}"))))
+            return req
         req = self._requirement(facts, paused, team_auto_today)
         if "starterApprovalFacts" not in facts:
             return req
@@ -311,7 +326,7 @@
             return False
         if "reason" in m and m["reason"] != f.get("reason"):
             return False
-        if "keyClasses" in m and not set(f.get("keyClasses", [])) <= set(m["keyClasses"]):
+        if "keyClasses" in m and (not f.get("keyClasses") or not set(f["keyClasses"]) <= set(m["keyClasses"])):
             return False
         if "clusterRoles" in m:
             # Fail closed (#257, story #23): a policy that limits the roles covers only a request that names the cluster roles
--- a/cmapi/src/cmapi/core/clients/kube.py
+++ b/cmapi/src/cmapi/core/clients/kube.py
@@ -350,7 +350,7 @@
 
     def get_object(self, kind: str, namespace: str | None, name: str) -> dict[str, Any] | None:
         collection = resource_path(kind, namespace)
-        path = f"{collection}/{name}"
+        path = f"{collection}/{quote(name, safe='')}"
         r = self._request("GET", path)
         if r.status_code == 404:
             # A proxy or a missing API route can also answer 404. Only a named
--- a/cmapi/src/cmapi/core/render/manifests.py
+++ b/cmapi/src/cmapi/core/render/manifests.py
@@ -279,6 +279,18 @@
             name = object_file(d["kind"], _name(d))
             text = (previous or {}).get(base + name)
             out[base + name] = text if text is not None and prev.get(name) == [d] else _dump([d])
+        for name, docs in prev.items():
+            if name in ACCESS_FILES:
+                continue
+            access = [d for d in docs if d.get("kind") in ("ServiceAccount", "RoleBinding", "ClusterRoleBinding")]
+            if name == "token-issuer-rolebinding.yaml":
+                access = [d for d in access if _identity(d) != _identity(files[name][0])]
+            if access:
+                if len(access) == len(docs) and base + name not in out:
+                    out[base + name] = previous[base + name]
+                else:
+                    raise Problem.conflict("invalid-transition", f"{name} mixes access objects with namespace manifests: "
+                                           "separate them before changing the namespace")
         for name in prev:                     # a file of the old layout: the file goes
             if base + name not in out:
                 out[base + name] = None
--- a/cmapi/src/cmapi/core/sync.py
+++ b/cmapi/src/cmapi/core/sync.py
@@ -105,6 +105,8 @@
     empty name is the collection: the API server trims the trailing "/" (apiserver requestinfo.go, splitPath)."""
     if not isinstance(kind, str) or kind not in RESOURCES:
         return f"{kind}/{name}: cmapi has no API path for {kind}"
+    if kind in ("Role", "ClusterRole"):
+        return f"{kind}/{name}: cmapi reads role definitions and cannot write or prune them"
     if ns != namespace:
         return f"{kind}/{name} names namespace {ns}, not the request's {namespace}"
     if not RESOURCES[kind][1]:
--- a/cmapi/src/cmapi/jobs/apply.py
+++ b/cmapi/src/cmapi/jobs/apply.py
@@ -40,6 +40,7 @@
 from cmapi.core.ports import PrStatus
 from cmapi.core.render.manifests import folder
 from cmapi.core.sync import ApplyDelivery, ApplyRefused, PruneRefused, confirmed_by_read, scoped_documents
+from cmapi.jobs.delivery import check_delivery_grants
 from cmapi.jobs.delivery import (ADOPTION_STALE, APPLY_STARTED, PR_RETARGETED, adoption_stored, adoption_writes, apply_started,
                                  end_adoption, end_merged_elsewhere, end_pr, mark_apply_started, merged_elsewhere, mode_of,
                                  planned, pr_of, request_context, retargeted)
@@ -114,6 +115,12 @@
                 return _stop(ctx, repo, jobs, row, job, f"{row.namespace} exists on the cluster and cmapi does not manage it; nothing applied",
                              started)
         # A document outside the request's namespace is refused before apply_started, so the PR ends with nothing applied (#756).
+        try:
+            check_delivery_grants(ctx, row)
+        except Problem as exc:
+            if exc.status >= 500:
+                raise
+            return _stop(ctx, repo, jobs, row, job, exc.detail, started)
         scoped_documents(writes, row.namespace)
         if not started:
             # The PR, read once before the first write (#818): a PR a person moved onto another base would be merged there
--- a/cmapi/src/cmapi/jobs/delivery.py
+++ b/cmapi/src/cmapi/jobs/delivery.py
@@ -23,6 +23,7 @@
 from cmapi.core.context import AppContext
 from cmapi.core.db.models import JobRow
 from cmapi.core.db.repo import JobRepo, RequestRepo
+from cmapi.core.errors import Problem
 from cmapi.core.git.base import BranchRequest, GitUnavailable
 from cmapi.core.git.oplog import git_context
 from cmapi.core.git.workspace import TRAILER_PLAN_HASH, TRAILER_REQUEST, request_branch
@@ -92,6 +93,20 @@
     approved = row.approved_at or row.created_at or datetime.now(timezone.utc)
     return BranchRequest(row.cluster_id, row.request_id, folder(row.cluster_id, row.namespace), row.plan_hash, commit_message(row),
                          rendered(ctx, row), dict(row.plan.get("prev") or {}), approved)
+
+
+def check_delivery_grants(ctx: AppContext, row) -> None:
+    from cmapi.core.access import BINDINGS_FILE
+    from cmapi.core.access_plan import restored_access_facts
+
+    previous, files = row.plan.get("prev") or {}, row.plan["files"]
+    path = folder(row.cluster_id, row.namespace) + BINDINGS_FILE
+    if not files.get(path) or files[path] == previous.get(path):
+        return
+    policy = ctx.registry.writable(row.cluster_id).policy
+    if policy.environment != row.env:
+        raise Problem.conflict("invalid-transition", "The cluster's environment changed after the grant was approved")
+    restored_access_facts(ctx.pipeline, row.cluster_id, row.env, row.namespace, previous, files)
 
 
 def planned(row: Any) -> dict[str, str]:
--- a/cmapi/src/cmapi/jobs/merge.py
+++ b/cmapi/src/cmapi/jobs/merge.py
@@ -36,6 +36,7 @@
 
 from sqlalchemy.orm import Session
 
+from cmapi.core.errors import Problem
 from cmapi.core.context import AppContext
 from cmapi.core.db.models import JobRow
 from cmapi.core.db.repo import JobRepo, RequestRepo
@@ -45,8 +46,9 @@
 from cmapi.core.observability import GIT_ORPHANS, LEAD_TIME, MERGE_CONFLICTS
 from cmapi.core.ports import PrRef, PrStatus
 from cmapi.core.render.manifests import folder
+from cmapi.jobs.delivery import check_delivery_grants
 from cmapi.jobs.delivery import (PR_RETARGETED, body_of, branch_request, end_merged_elsewhere, end_pr, mark_merge_started,
-                                 merged_elsewhere, merged_meanwhile, mode_of, planned, pr_of, request_context, retargeted,
+                                 merge_started, merged_elsewhere, merged_meanwhile, mode_of, planned, pr_of, request_context, retargeted,
                                  title_of)
 
 AFTER_APPLY = (S.APPLIED.value, S.MERGE_FAILED.value)
@@ -146,6 +148,18 @@
     # Before an apply, merge_started commits first, in its own transaction (#858): an attempt whose answer is lost rolls back,
     # and the mark must outlive it. A :cancel that came first is seen there, and nothing merges. The fence comes first, so a
     # worker whose lease was taken over writes no mark for a merge it will never send.
+    try:
+        check_delivery_grants(ctx, row)
+    except Problem as exc:
+        if exc.status >= 500 or (not after_apply and merge_started(repo, row) is not None):
+            raise  # an earlier merge may still be in flight; merge_recheck resolves it
+        if after_apply:
+            merge_failed(ctx, repo, jobs, row, exc.detail)
+        else:
+            repo.move(row, E.PR_FAILED, "worker", exc.detail[:240])
+            end_pr(ctx, repo, jobs, row, exc.detail)
+        jobs.done(job)
+        return
     before = row.status
     jobs.fence()
     if not after_apply and not mark_merge_started(ctx, row.request_id, pinned):
--- a/cmapi/src/cmapi/jobs/open_pr.py
+++ b/cmapi/src/cmapi/jobs/open_pr.py
@@ -66,7 +66,7 @@
     from cmapi.core.identity.checks import Requester, initiator_facts, with_initiator
     from cmapi.core.identity.claims import Identity
     from cmapi.core.pipeline import Plan, CapacityResult, created_day, metadata_of, namespace_doc, utc_today
-    from cmapi.core.access_plan import ACCESS_PLUGINS, restored_access_facts
+    from cmapi.core.access_plan import ACCESS_PLUGINS, restored_access_facts, revert_target
 
     repo, jobs = RequestRepo(s), JobRepo(s)
     row = repo.get(job.request_id)
@@ -75,6 +75,7 @@
         return
     prev = row.plan.get("prev") or {}
     now_files, base_sha = ctx.git.read_folder(folder(row.cluster_id, row.namespace))
+    prev = revert_target(row.cluster_id, row.namespace, row.plugin, prev, row.plan.get("files") or {}, now_files)
     # A revert of a create is a delete, and a delete removes every file of the folder, at any depth (#616). A submodule cannot
     # be removed inside the folder: push_branch then finds the folder is not the plan's, and the revert ends superseded.
     listed = {} if prev else ctx.git.list_folder(folder(row.cluster_id, row.namespace), base_sha)[0]
@@ -123,8 +124,6 @@
     # As sent, the worker's facts. The caller of :revert as on its own revert: its automated and its client (#815). The rules
     # decide both and the request satisfies both (ApprovalRules.decide), so a rule about a person who starts a change, or
     # about a named client, adds its approvers. Stored with the plan, so the decision that submit takes again is the same.
-    if plugin in ACCESS_PLUGINS:
-        facts.update(restored_access_facts(ctx.cfg.access, row.env, row.namespace, now_files, prev))
     starter = initiator_facts(job.payload or {})
     if starter is not None:
         facts["starterApprovalFacts"] = starter
@@ -136,6 +135,12 @@
         cap, restore_facts, usage, beyond, hold = ctx.pipeline.restore_facts(row.cluster_id, row.env, row.namespace, now_files,
                                                                              prev, session=s)
         facts.update(restore_facts, tier=labels.get("cmapi.net/tier"))
+        access = restored_access_facts(ctx.pipeline, row.cluster_id, row.env, row.namespace, now_files, prev)
+        access["keyClasses"] = sorted(set(facts.get("keyClasses", [])) | set(access["keyClasses"]))
+        access["sensitiveKeyChanged"] |= bool(facts.get("sensitiveKeyChanged"))
+        facts.update(access)
+        if plugin in ACCESS_PLUGINS and "serviceAccount" not in facts:
+            facts["serviceAccount"] = row.plan.get("facts", {}).get("serviceAccount")
         # Its findings go to the approvers, as a plan's do ("when the plan has warnings", docs/01), since the PR check passes
         # an audit finding as one the approvers saw (pr_checks). An outage of the validator fails the job as a Git outage does.
         findings = ctx.pipeline.validator.validate(prev, row.cluster_id, row.env, previous=now_files)
--- a/cmapi/src/cmapi/jobs/watch_sync.py
+++ b/cmapi/src/cmapi/jobs/watch_sync.py
@@ -20,6 +20,7 @@
 from cmapi.core.render.manifests import folder
 from cmapi.core.sync import (ApplyDelivery, ApplyRefused, ArgoCdSignal, PlanRead, PruneRefused, Unreadable, application_name,
                              confirmed_by_read, deliverer_signal, not_synced, read_plan)
+from cmapi.jobs.delivery import check_delivery_grants
 from cmapi.jobs.delivery import ADOPTION_STALE, adoption_stored, adoption_writes
 
 
@@ -145,6 +146,12 @@
                 if live is not None and not _managed(live):
                     # The plan-time check is hours old by now. Server-side apply with force would take it over.
                     return _refuse(repo, jobs, row, job, f"{row.namespace} exists on the cluster and cmapi does not manage it; nothing applied")
+            try:
+                check_delivery_grants(ctx, row)
+            except Problem as exc:
+                if exc.status >= 500:
+                    raise ClusterUnreachable(exc.detail) from exc
+                return _refuse(repo, jobs, row, job, exc.detail)
             jobs.fence()
             n = d.apply_folder(writes, row.namespace)
             d.prune_objects(row.namespace, files, previous)
--- a/cmapi/src/cmapi/plugins/namespaces/router.py
+++ b/cmapi/src/cmapi/plugins/namespaces/router.py
@@ -84,7 +84,7 @@
     return key
 
 
-def _replay(c: AppContext, who: Identity, key: str | None, body: dict[str, Any]) -> dict | None:
+def _replay(c: AppContext, who: Identity, key: str | None, body: dict[str, Any], *, permission: str | None = None) -> dict | None:
     if key is None:
         return None
     with c.db.session() as s:
@@ -92,6 +92,8 @@
         row = repo.by_idempotency(who.sub, key)
         if row is None:
             return None
+        if permission:
+            c.cfg.roles.require(who, permission, row.env)
         if row.idempotency_fingerprint != fingerprint(body):
             raise Problem.conflict("idempotency-replay", "Idempotency-Key was used for a different request",
                                    requestId=row.request_id)
@@ -99,7 +101,7 @@
 
 
 def _submit(c: AppContext, who: Identity, plan: Any, key: str | None, body: dict[str, Any], justification: str | None,
-            audit: tuple[str, str] | None = None) -> dict:
+            audit: tuple[str, str] | None = None, permission: str | None = None) -> dict:
     """Records the plan as a change request, with its audit event: `audit` is (action, target), by default the namespace's
     (namespace.<action>, <cluster>/<namespace>); a write of another object of the folder names its own (story #23)."""
     action, target = audit or (f"namespace.{plan.action}", f"{plan.cluster_id}/{plan.namespace}")
@@ -116,7 +118,7 @@
     except Problem as exc:
         # Lost a race to the same key: the winner's commit is visible now, and its request is this caller's answer. So
         # for the team's 429: a retry that missed the winner at its first lookup gets the winner, not a wait (#695 review).
-        replay = _replay(c, who, key, body) if exc.status in (409, 429) else None
+        replay = _replay(c, who, key, body, permission=permission) if exc.status in (409, 429) else None
         if replay:
             return replay
         raise
--- a/cmapi/src/cmapi/plugins/serviceaccounts/router.py
+++ b/cmapi/src/cmapi/plugins/serviceaccounts/router.py
@@ -72,6 +72,9 @@
 def _read(c: AppContext, who: Identity, cluster_id: str, ns: str) -> tuple[dict[str, str], AccessFolder]:
     """The namespace's folder in Git and its access objects, after objects:read in the cluster's environment."""
     st = c.registry.get(cluster_id)
+    if st.policy is None and not any(g.environments is None and "objects:read" in g.permissions
+                                     for g in c.cfg.roles.held(who)):
+        raise Problem.forbidden("No environment is configured for this cluster", code="environment-forbidden")
     if st.policy:
         c.cfg.roles.require(who, "objects:read", st.policy.environment)
     files, _ = c.pipeline.read_folder(cluster_id, ns)
@@ -96,7 +99,7 @@
              folder_: AccessFolder, live_bindings: list[dict[str, Any]]) -> dict[str, Any]:
     meta = (live or {}).get("metadata") or {}
     gmeta = (git or {}).get("metadata") or {}
-    managed = git is not None and is_managed(git)
+    managed = git is not None and is_managed(git) and name not in PLATFORM_SERVICE_ACCOUNTS and gmeta.get("namespace") == ns
     by = "cmapi" if managed else "platform" if name in PLATFORM_SERVICE_ACCOUNTS else "other"
     return {"clusterId": cluster_id, "namespace": ns, "name": name, "managed": managed, "managedBy": by,
             "onCluster": live is not None, "labels": dict(meta.get("labels") or {}),
@@ -162,13 +165,18 @@
 
 def _rows(folder_: AccessFolder, live_bindings: list[dict[str, Any]], ns: str, sa: str, *, of_scc: bool) -> list[dict]:
     """The RoleBindings of the namespace that name the ServiceAccount, live or in Git: the SCC grants or the others."""
-    live = {_name(b): b for b in live_bindings if names_subject(b, sa, ns) and is_scc_binding(b) == of_scc}
-    git = {_name(b): b for b in folder_.bindings if names_subject(b, sa, ns) and is_scc_binding(b) == of_scc}
+    def grants(bindings):
+        return {(_name(b), b["roleRef"].get("kind"), b["roleRef"].get("name")): b for b in bindings
+                if names_subject(b, sa, ns) and is_scc_binding(b) == of_scc
+                and (b.get("roleRef") or {}).get("kind") in ("ClusterRole", "Role")
+                and isinstance(b["roleRef"].get("name"), str)}
+
+    live, git = grants(live_bindings), grants(folder_.bindings)
     rows = []
-    for name in sorted(set(live) | set(git)):
-        doc = git.get(name) or live[name]
-        rows.append({"name": name, "ref": doc.get("roleRef") or {}, "onCluster": name in live, "inGit": name in git,
-                     "managed": name in git and is_managed(git[name]) and sole_subject(git[name], ns) == sa})
+    for key in sorted(live.keys() | git.keys()):
+        doc = git.get(key) or live[key]
+        rows.append({"name": key[0], "ref": doc["roleRef"], "onCluster": key in live, "inGit": key in git,
+                     "managed": key in git and is_managed(doc) and sole_subject(doc, ns) == sa})
     return rows
 
 
@@ -247,7 +255,12 @@
     """The one path of every write here, as the namespace writes take it: the Idempotency-Key (a replay of a write that needs
     If-Match still needs it, #495), the plan, the dry run, and the submit with its audit event."""
     key = _idem(key, dry_run)
-    replay = _replay(c, who, key, raw)
+    if key is not None:
+        st = c.registry.get(cluster_id)
+        if st.policy is None:
+            raise Problem.unprocessable("cluster-not-writable", f"No write policy for {cluster_id}")
+        c.cfg.roles.require(who, permission, st.policy.environment)
+    replay = _replay(c, who, key, raw, permission=permission)
     if replay:
         if precondition:
             require_if_match(etag, precondition)
@@ -257,7 +270,7 @@
                            body=raw, if_match=etag, precondition=precondition)
     if dry_run:
         return JSONResponse(PlanView.model_validate(plan.view()).model_dump(by_alias=True), status_code=200)
-    return _submit(c, who, plan, key, raw, justification, audit=(audit, target[:255]))
+    return _submit(c, who, plan, key, raw, justification, audit=(audit, target[:255]), permission=permission)
 
 
 def _raw(body: Any, cluster_id: str, ns: str, route: str, **path: str) -> dict[str, Any]:
--- a/cmapi/tests/core/test_render_listquery_config.py
+++ b/cmapi/tests/core/test_render_listquery_config.py
@@ -285,3 +285,29 @@
     ch = cat.compare("prod", "large", cat.quota_for("prod", "large"), "small", cat.quota_for("prod", "small"),
                      used={"requests.cpu": "12", "requests.memory": "10Gi", "pods": "30"})
     assert ch.facts() == {"tierChange": "down", "quotaIncreasePct": -75.0, "quotaBelowRequested": True}
+
+
+def test_namespace_edit_preserves_grants_in_nonstandard_files(renderer):
+    prev = example_folder()
+    prev[FOLDER + "extra.yaml"] = prev.pop(FOLDER + "rolebindings.yaml")
+    got = renderer.render(spec(), previous=prev)
+    assert got[FOLDER + "extra.yaml"] == prev[FOLDER + "extra.yaml"]
+    prev[FOLDER + "extra.yaml"] += "\n---\nkind: ConfigMap\nmetadata: {name: manual}\n"
+    with pytest.raises(Problem, match="mixes access objects"):
+        renderer.render(spec(), previous=prev)
+
+
+def test_access_edit_preserves_handwritten_siblings():
+    from dataclasses import replace
+    from cmapi.core.access import AccessFolder, render
+    prev = example_folder()
+    path = FOLDER + "rolebindings.yaml"
+    manual = {"kind": "RoleBinding", "metadata": {"name": "manual", "namespace": "payments-dev"}}
+    prev[path] += "\n---\n" + yaml.safe_dump(manual)
+    old = AccessFolder.read(prev, "payments-dev")
+    new = replace(old, bindings=[manual])
+    result = render(FOLDER, old, new, prev, request_id="req", order=dict)
+    assert yaml.safe_load(result[path]) == manual
+    prev[path] += "\n---\nkind: ConfigMap\nmetadata: {name: kept}\n"
+    with pytest.raises(Problem, match="other objects"):
+        render(FOLDER, AccessFolder.read(prev, "payments-dev"), new, prev, request_id="req", order=dict)
--- a/cmapi/tests/service/test_serviceaccounts_23.py
+++ b/cmapi/tests/service/test_serviceaccounts_23.py
@@ -587,3 +587,152 @@
     removed = client.delete(f"{grants}/payments-deployer-admin?dryRun=true",
                             headers={**auth(keys, "ola", **OLA), "If-Match": etag(client, keys)})
     assert removed.status_code == 200 and removed.json()["approval"]["slots"] == [], removed.text   # a removal asks nobody in dev
+
+
+def test_role_reader_encodes_the_object_name_as_one_segment(monkeypatch):
+    import httpx
+    from cmapi.core.clients.kube import KubeClient
+
+    client = object.__new__(KubeClient)
+    paths = []
+    def read(method, path):
+        paths.append(path)
+        return httpx.Response(200, json={"metadata": {"name": "review?#"}})
+    monkeypatch.setattr(client, "_request", read)
+    monkeypatch.setattr(client, "_object", lambda response, path: response.json())
+    client.get_object("Role", "payments-dev", "review?#")
+    assert paths == ["/apis/rbac.authorization.k8s.io/v1/namespaces/payments-dev/roles/review%3F%23"]
+
+
+def test_role_target_and_exception_boundaries():
+    with pytest.raises(ValueError, match="cluster-admin"):
+        AccessSettings.parse({"clusterRoles": ["cluster-admin"]}, {"dev"})
+    assert unsafe_rules([{"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["roles", "clusterroles"],
+                          "verbs": ["patch"]}], exempt_rbac_writes=True)
+    assert scc_role_problem({"rules": [None]}, "anyuid")
+    assert unsafe_rules({"invalid": True})
+
+
+def test_new_binding_respects_live_ownership(sa_world):
+    from cmapi.core.access import binding_doc
+    client, ctx, git, kube, validator, keys = sa_world
+    with_sa(sa_world)
+    name = SA["name"] + "-view"
+    kube.objects[("RoleBinding", "payments-dev", name)] = binding_doc(
+        "payments-dev", name, "legacy", "ClusterRole", "view", {}, "other")
+    status, body = refusal(client, keys, f"{BASE}/serviceaccounts/{SA['name']}/grants", {"kind": "ClusterRole", "name": "view"})
+    assert status == 409 and body["code"] == "grant-exists"
+
+
+def test_roles_that_drift_between_git_and_the_cluster_are_listed_separately():
+    from cmapi.core.access import AccessFolder, binding_doc
+    from cmapi.plugins.serviceaccounts.router import _rows
+    desired = binding_doc("dev", "reader", "bot", "ClusterRole", "view", {"cmapi.net/managed": "true"}, "nonprod")
+    actual = {**desired, "roleRef": {**desired["roleRef"], "name": "edit"}}
+    rows = _rows(AccessFolder("dev", [], [desired]), [actual], "dev", "bot", of_scc=False)
+    assert [(r["ref"]["name"], r["onCluster"], r["inGit"]) for r in rows] == [
+        ("edit", True, False), ("view", False, True)]
+
+
+def test_access_replay_rechecks_the_environment(sa_world):
+    from cmapi.core.authz import RolePolicy
+    client, ctx, git, kube, validator, keys = sa_world
+    headers = auth(keys, "ola", **OLA)
+    path = f"{BASE}/serviceaccounts"
+    assert client.post(path, json=SA, headers=headers).status_code == 202
+    ctx.cfg.roles = RolePolicy({"roles": {"cmapi-requester": {"environments": ["rnd"]}}}, {"rnd", "dev"})
+    replay = client.post(path, json=SA, headers=headers)
+    assert replay.status_code == 403 and replay.json()["code"] == "environment-forbidden"
+
+
+def test_unmapped_access_reads_need_an_unrestricted_role(sa_world, monkeypatch):
+    from cmapi.core.authz import RolePolicy
+    client, ctx, git, kube, validator, keys = sa_world
+    ctx.cfg.roles = RolePolicy({"roles": {"viewer-rnd": {"inherits": ["cmapi-viewer"], "environments": ["rnd"]}}})
+    monkeypatch.setattr(ctx.registry.clusters["CRC"], "policy", None)
+    got = client.get(f"{BASE}/serviceaccounts", headers=auth(keys, "viewer", roles=["viewer-rnd"]))
+    assert got.status_code == 403 and got.json()["code"] == "environment-forbidden"
+
+
+def test_namespace_restore_judges_the_access_it_restores(sa_world):
+    from test_revert_inverse_policy import facts_of, revert_once, view
+    client, ctx, git, kube, validator, keys = sa_world
+    with_sa(sa_world)
+    deliver(client, ctx, keys, "POST", f"{BASE}/serviceaccounts/{SA['name']}/grants", {"kind": "ClusterRole", "name": "admin"},
+            approvers=(("amy", AMY), ("pat", PAT)))
+    gone = client.delete(BASE, headers={**auth(keys, "ola", **OLA), "If-Match": etag(client, keys)}).json()["requestId"]
+    approve_all(client, ctx, keys, gone, ("amy", AMY))
+    child = revert_once(sa_world, gone)
+    facts = facts_of(sa_world, child)
+    assert facts["clusterRoles"] == ["admin"] and facts["serviceAccount"] == SA["name"]
+    assert view(sa_world, child)["approval"]["slots"][0]["count"] == 2
+
+
+def test_metadata_revert_uses_the_serviceaccounts_changed_keys(sa_world):
+    from test_revert_inverse_policy import facts_of, revert_once
+    client, ctx, git, kube, validator, keys = sa_world
+    with_sa(sa_world)
+    path = f"{BASE}/serviceaccounts/{SA['name']}/metadata"
+    change = deliver(client, ctx, keys, "PATCH", path, {"labels": {"cmapi.net/team": "finance"}},
+                     headers={"If-Match": etag(client, keys)})
+    facts = facts_of(sa_world, revert_once(sa_world, change["requestId"]))
+    assert facts["sensitiveKeyChanged"] and "governed" in facts["keyClasses"]
+
+
+def test_role_is_checked_again_at_delivery(sa_world):
+    client, ctx, git, kube, validator, keys = sa_world
+    with_sa(sa_world)
+    req = client.post(f"{BASE}/serviceaccounts/{SA['name']}/grants", json={"kind": "ClusterRole", "name": "view"},
+                      headers=auth(keys, "ola", **OLA)).json()
+    kube.objects[("ClusterRole", "", "view")]["rules"] = ADMIN
+    final = approve_all(client, ctx, keys, req["requestId"], ("amy", AMY))
+    assert final["status"] == "failed"
+    assert binding(kube, SA["name"] + "-view") is None
+
+
+def test_revert_preserves_independent_paths():
+    from cmapi.core.access_plan import revert_target
+    from cmapi.core.errors import Problem
+    ns = FOLDER + "namespace.yaml"
+    grants = FOLDER + "rolebindings.yaml"
+    account = FOLDER + "serviceaccounts.yaml"
+    prev = {ns: "kind: Namespace", account: "before", grants: "older"}
+    planned = {**prev, account: "after"}
+    current = {**planned, ns: "kind: Namespace\nmetadata: {}", grants: "newer"}
+    assert revert_target("CRC", "payments-dev", "metadata", prev, planned, current) == {**current, account: "before"}
+    with pytest.raises(Problem):
+        revert_target("CRC", "payments-dev", "metadata", prev, planned, {**current, account: "later edit"})
+
+
+def test_impersonation_filter_recognizes_subresource_wildcards():
+    assert unsafe_rules([{"apiGroups": ["authentication.k8s.io"], "resources": ["*/scope"],
+                          "verbs": ["impersonate"]}])
+
+
+def test_missing_metadata_facts_do_not_match_team_only_policy():
+    policy = {"match": {"plugin": "metadata", "keyClasses": ["team"]}}
+    assert not ApprovalRules._matches(policy, {"plugin": "metadata"})
+    assert not ApprovalRules._matches(policy, {"plugin": "metadata", "keyClasses": []})
+
+
+def test_access_idempotency_is_scoped_to_route_and_target(sa_world):
+    client, ctx, git, kube, validator, keys = sa_world
+    with_sa(sa_world)
+    headers = {**auth(keys, "ola", **OLA), "If-Match": etag(client, keys)}
+    path = f"{BASE}/serviceaccounts/{SA['name']}/metadata"
+    body = {"labels": {"app.ephico2real.com/component": "ci"}, "annotations": {}}
+    result = client.patch(path, headers=headers, json=body)
+    assert result.status_code == 202
+    assert client.patch(path, headers=headers, json=body).json()["requestId"] == result.json()["requestId"]
+    assert client.put(path, headers=headers, json=body).status_code == 409
+    assert client.patch(path.replace(SA["name"], "another-account"), headers=headers, json=body).status_code == 409
+    missing = {k: v for k, v in headers.items() if k != "If-Match"}
+    assert client.patch(path, headers=missing, json=body).status_code == 428
+
+
+def test_a_role_reader_path_does_not_enable_delivery():
+    from cmapi.core.sync import ApplyRefused, scoped_documents
+    doc = {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "Role",
+           "metadata": {"name": "read-only", "namespace": "dev"}, "rules": []}
+    with pytest.raises(ApplyRefused, match="cannot write"):
+        scoped_documents({"role.yaml": yaml.safe_dump(doc)}, "dev")
```
