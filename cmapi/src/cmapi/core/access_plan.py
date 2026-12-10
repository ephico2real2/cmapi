"""The plans of the ServiceAccount writes (story #23): create and delete a ServiceAccount, grant it a role or an SCC and
take the grant back, and change its labels and annotations.

Each write is a change of the namespace's folder in Git, planned as a namespace change is (docs/01, Request lifecycle):
the permission in the cluster's environment, the plugin offered there, the requester's identity, the folder read from Git
and checked, the namespace's lock, the validator on the files, the approval rules on the plan's facts, and the request
delivered by a bot PR. serviceaccounts.yaml and rolebindings.yaml change (core/access.py), with what follows from them and
what every change of a folder writes: the Namespace's list for the token issuer (token_accounts) and the issuer's RoleBinding
(manifests.token_issuer_file, #1103). Every other file of the folder stays as Git holds it, so a ServiceAccount write never
carries a tier or a quota change.

The facts every one of these requests gives the approval rules: serviceAccount, and clusterRoles, always a list (#257: a
policy that limits roles never matches a request without one), with roleKind on a grant and scc on an SCC grant.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping

from cmapi.core import kube_yaml
from cmapi.core.access import (ACCESS_FILES, ADMIN_ROLE, BINDINGS_FILE, PLATFORM_SERVICE_ACCOUNTS, SCC_ROLE_PREFIX, AccessFolder,
                               binding_doc, declared_service_accounts, grant_name, is_managed, is_rbac_name, is_scc_binding, is_subdomain, names_subject,
                               render, scc_grant_name, scc_role_problem, unsafe_rules)
from cmapi.core.clients.kube import BadResponse, ClusterUnreachable, KubeError
from cmapi.core.cluster_tokens import TOKEN_ACCOUNTS_ANNOTATION
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity
from cmapi.core.pipeline import (Pipeline, Plan, check_if_match, count_refusal, folder_etag, metadata_of, namespace_doc,
                                 refuse_errors)
from cmapi.core.ports import CapacityResult, Finding
from cmapi.core.render.manifests import diff_files, folder, token_issuer_file

# The plugins of docs/02's module table, each its own name in plugins.yaml and in the approval rules' `plugin` fact.
SERVICEACCOUNTS, SA_GRANTS, SCC_GRANTS, METADATA = "serviceaccounts", "sa-grants", "scc-grants", "metadata"
ACCESS_PLUGINS = frozenset({SERVICEACCOUNTS, SA_GRANTS, SCC_GRANTS, METADATA})
# docs/14: serviceaccounts:write for a ServiceAccount and its metadata, grants:write for a grant of a role or an SCC.
SA_PERMISSION, GRANT_PERMISSION = "serviceaccounts:write", "grants:write"


@dataclass
class Edit:
    """What one write does to the folder's access objects, and what it tells the rules and the approvers."""

    after: AccessFolder
    facts: dict[str, Any] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    metadata: dict[str, Any] | None = None          # a create's labels and annotations, each with its source
    metadata_diff: dict[str, Any] | None = None     # a change's effective label and annotation changes


@dataclass(frozen=True)
class Target:
    """The cluster and namespace of a write, and what the edit reads about them."""

    pipeline: Pipeline
    who: Identity
    cluster_id: str
    namespace: str
    env: str
    instance: str
    before: AccessFolder

    @property
    def sources(self) -> dict[str, str]:
        """The request's target, from which cmapi fills each value.from key of metadata-keys.yaml."""
        return {"namespace": self.namespace, "environment": self.env, "cluster": self.cluster_id, "instance": self.instance}

    def live(self, what: str, read: Callable[[Any], Any]) -> Any:
        return live_read(self.pipeline, self.cluster_id, what, read)


def live_read(p: Pipeline, cluster_id: str, what: str, read: Callable[[Any], Any]) -> Any:
    """One live read through the cluster's reader. A cluster that cannot be read is 503, never "not there"."""
    try:
        return read(p.registry.cache(cluster_id).client)
    except (ClusterUnreachable, KubeError, BadResponse) as exc:
        raise Problem(503, "cluster-unreachable", f"Cannot read {what} on {cluster_id}: {str(exc)[:200]}",
                      extra={"retryAfter": 30}) from exc


def plan_access(p: Pipeline, who: Identity, cluster_id: str, ns: str, edit: Callable[[Target], Edit], *, plugin: str,
                action: str, permission: str, body: Mapping[str, Any], if_match: str | None = None,
                precondition: str | None = None) -> Plan:
    """The plan of one ServiceAccount write. `edit` changes the folder's access objects; `precondition` names the write
    whose If-Match is checked against the folder's ETag (a delete or a change), and None takes none (a create, which adds
    an object and refuses one that exists). Nothing is written."""
    try:
        return _plan_access(p, who, cluster_id, ns, edit, plugin=plugin, action=action, permission=permission, body=body,
                            if_match=if_match, precondition=precondition)
    except Problem as exc:
        count_refusal(exc)
        raise


def _plan_access(p: Pipeline, who: Identity, cluster_id: str, ns: str, edit: Callable[[Target], Edit], *, plugin: str,
                 action: str, permission: str, body: Mapping[str, Any], if_match: str | None,
                 precondition: str | None) -> Plan:
    p.refuse_smoke_name(ns)
    st = p.registry.writable(cluster_id)
    env = st.policy.environment
    p.check_env_served(env)
    p.cfg.roles.require(who, permission, env)
    p.check_plugin_offered(plugin, env)
    requester = p.requester_for(who, body.get("onBehalfOf"))
    prev, base_sha = p.read_folder(cluster_id, ns)
    ns_doc = namespace_doc(prev)
    if ns_doc is None:
        raise Problem(404, "object-not-found", f"{ns} is not managed on {cluster_id}")
    etag = folder_etag(prev)
    if precondition:
        check_if_match(if_match, etag, precondition)
    labels = (ns_doc.get("metadata") or {}).get("labels") or {}
    target = Target(p, who, cluster_id, ns, env, p.cfg.name, AccessFolder.read(prev, ns))
    result = edit(target)
    base = folder(cluster_id, ns)

    def rerender(request_id: str) -> dict[str, str | None]:
        order = p.cfg.metadata.ordered
        out = {**prev, **render(base, target.before, result.after, prev, request_id=request_id, order=order)}
        return {**out, **token_accounts(base, prev, out, ns, request_id, order),
                **token_issuer_file(cluster_id, ns, target.instance, request_id, prev, order)}

    files = rerender("(planned)")
    changes = {path: state for path, state in diff_files(prev, files).items() if state != "unchanged"}
    # A write changes the ServiceAccounts or their grants. The issuer's list and binding go with that change and never make
    # one (#1103), as a write of a namespace's .../metadata that changes no key is refused though its renderer would bring the
    # folder up to date (Pipeline._plan_namespace, #710).
    if not changes.keys() & {base + name for name in ACCESS_FILES}:
        raise Problem.unprocessable("no-change", "The request changes nothing")
    findings = [*p.validator.validate(files, cluster_id, env, previous=prev), *result.findings]
    refuse_errors(findings)
    facts = {"plugin": plugin, "action": action, "environment": env, "namespace": ns, "clusterId": cluster_id,
             "team": p.cfg.metadata.team_of(labels), "automated": requester.automated,
             "requesterClient": who.client_id if who.kind == "service" else None, "clusterLabels": dict(st.policy.labels),
             "warnings": [f.message for f in findings], "reason": None, "capacity": "fits", "capacityFresh": True,
             "clusterRoles": [], **result.facts}
    requirement = p._decide(facts)
    return Plan(cluster_id, ns, env, action, plugin, None, files, prev, changes, requirement,
                CapacityResult("fits", True, None, {"source": plugin}), facts, requester, findings, base_sha, etag=etag,
                warnings=facts["warnings"], metadata=result.metadata, metadata_diff=result.metadata_diff, rerender=rerender)


def token_accounts(base: str, prev: Mapping[str, str], files: Mapping[str, str | None], ns: str, request_id: str,
                   order: Callable[[Mapping[str, str]], dict[str, str]]) -> dict[str, str]:
    """namespace.yaml again when the request changes which ServiceAccounts the folder declares: the Namespace's list for the
    token issuer (cmapi.net/token-serviceaccounts, #24) is the names of serviceaccounts.yaml (declared_service_accounts), so a
    ServiceAccount made here can be issued a token once this request is delivered, and one removed here no longer can. Only
    that annotation and the request ID change; empty when the list is the same."""
    names = ",".join(declared_service_accounts(files, ns))
    path = base + "namespace.yaml"
    text = prev.get(path)
    docs = kube_yaml.load_all(text)
    namespace = next((d for d in docs if d.get("kind") == "Namespace"), None)
    if namespace is None:
        return {}
    annotations = dict((namespace.get("metadata") or {}).get("annotations") or {})
    if annotations.get(TOKEN_ACCOUNTS_ANNOTATION) == names:
        return {}
    annotations.update({TOKEN_ACCOUNTS_ANNOTATION: names, "cmapi.net/request-id": request_id})
    namespace["metadata"]["annotations"] = order(annotations)
    return {path: "---\n".join(kube_yaml.dump(d, sort_keys=False, default_flow_style=False) for d in docs)}


# ---------------------------------------------------------------------------------------------------- ServiceAccounts


def managed_service_account(t: Target, sa: str) -> dict[str, Any]:
    """The ServiceAccount of the path as Git holds it, made by cmapi; 404 otherwise. A ServiceAccount that Git holds without
    cmapi.net/managed was written by hand: cmapi does not change it or grant it anything."""
    doc = t.before.service_account(sa)
    if doc is None or not is_managed(doc):
        raise Problem(404, "object-not-found", f"{sa} is not a ServiceAccount that cmapi manages in {t.namespace} on "
                                               f"{t.cluster_id}")
    return doc


def _system_labels(t: Target) -> dict[str, str]:
    return {"cmapi.net/cluster-id": t.cluster_id, "cmapi.net/managed": "true"}


def create_service_account(name: str, labels: Mapping[str, str], annotations: Mapping[str, str]) -> Callable[[Target], Edit]:
    def edit(t: Target) -> Edit:
        if not is_subdomain(name):
            raise Problem.unprocessable("validation-failed", f"{name!r} is not a ServiceAccount name: a DNS-1123 subdomain of "
                                                             "at most 253 characters")
        if name in PLATFORM_SERVICE_ACCOUNTS:
            raise Problem.unprocessable("reserved-serviceaccount", f"{name} is made in every namespace by the platform; "
                                                                   "cmapi does not manage it. Choose another name")
        if t.before.service_account(name) is not None:
            raise Problem.conflict("serviceaccount-exists", f"{name} is already a ServiceAccount of {t.namespace} in Git")
        live = t.live(f"the ServiceAccounts of {t.namespace}",
                      lambda c: c.list("ServiceAccount", namespace=t.namespace)["items"])
        on_cluster = next((o for o in live if (o.get("metadata") or {}).get("name") == name), None)
        if on_cluster is not None and not is_managed(on_cluster):
            raise Problem.conflict("serviceaccount-exists-unmanaged",
                                   f"{name} already exists in {t.namespace} on {t.cluster_id} and cmapi does not manage it")
        keys = t.pipeline.cfg.metadata
        # docs/02, "Labels and annotations": a ServiceAccount's create sets its first keys as a namespace's create does, by
        # the same classes and rules; the governed required keys must be present.
        keys.check(dict(labels), dict(annotations), operator=t.pipeline.cfg.roles.is_operator(t.who, t.env),
                   current_labels={}, current_annotations={}, sources=t.sources, existing=False, create=True)
        filled = keys.filled(labels, annotations, t.sources)
        by_kind = keys.value_sources(labels, annotations, filled)
        doc = {"apiVersion": "v1", "kind": "ServiceAccount",
               "metadata": {"name": name, "namespace": t.namespace,
                            "labels": {**{k: v for k, v in filled["label"].items() if v is not None}, **_system_labels(t)},
                            "annotations": {**{k: v for k, v in filled["annotation"].items() if v is not None},
                                            "cmapi.net/instance": t.instance}}}
        after = replace(t.before, service_accounts=[*t.before.service_accounts, doc])
        return Edit(after, {"serviceAccount": name,
                            **keys.change_facts({}, doc["metadata"]["labels"], {}, doc["metadata"]["annotations"])},
                    metadata={"namespace": t.namespace, "labels": by_kind["label"], "annotations": by_kind["annotation"]})
    return edit


def delete_service_account(name: str) -> Callable[[Target], Edit]:
    """The ServiceAccount and every grant that cmapi wrote for it go in one request: a grant left behind would give its role
    to a ServiceAccount of the same name made later. A binding written by hand that also names it is kept, and said."""
    def edit(t: Target) -> Edit:
        doc = managed_service_account(t, name)
        removed = [*t.before.grants_of(name, scc=False), *t.before.grants_of(name, scc=True)]
        kept = [b for b in t.before.bindings if b not in removed and names_subject(b, name, t.namespace)]
        path = folder(t.cluster_id, t.namespace) + BINDINGS_FILE
        findings = [Finding("cmapi", "binding-kept", path, f"RoleBinding {b['metadata']['name']} also names {name}: cmapi did "
                                                           "not write it, and keeps it as Git holds it", "warning") for b in kept]
        after = replace(t.before, service_accounts=[d for d in t.before.service_accounts if d is not doc],
                        bindings=[b for b in t.before.bindings if b not in removed])
        roles = sorted({b["roleRef"]["name"] for b in removed if b["roleRef"].get("kind") == "ClusterRole"
                        and not b["roleRef"]["name"].startswith(SCC_ROLE_PREFIX)})
        return Edit(after, {"serviceAccount": name, "clusterRoles": roles}, findings)
    return edit


# ---------------------------------------------------------------------------------------------------- grants


def _role(p: Pipeline, cluster_id: str, ns: str, kind: str, role: str) -> dict[str, Any] | None:
    namespace = ns if kind == "Role" else None
    return live_read(p, cluster_id, f"{kind} {role}", lambda c: c.get_object(kind, namespace, role))


def check_role(p: Pipeline, cluster_id: str, ns: str, env: str, kind: str, role: str) -> None:
    """Refuses a role that may not be granted to a ServiceAccount of the namespace today: a ClusterRole that the environment's
    allowlist does not name, a role the cluster does not have, or one whose live rules are unsafe (core/access.py,
    unsafe_rules). A new grant and a grant that a revert gives back (restored_access_facts) are both judged here."""
    if not is_rbac_name(role):
        raise Problem.unprocessable("validation-failed", f"{role!r} is not a {kind} name")
    allowlist = p.cfg.access.allowlist(env)
    if kind == "ClusterRole" and role not in allowlist.cluster_roles:
        raise Problem.policy_violation(f"ClusterRole {role} is not on the {env} allowlist", [
            {"code": "not_allowlisted", "field": "name", "detail": f"the ClusterRoles a ServiceAccount may get in {env} "
                                                                  f"are {list(allowlist.cluster_roles)}"}])
    live = _role(p, cluster_id, ns, kind, role)
    if live is None:
        raise Problem.policy_violation(f"{kind} {role} is not on {cluster_id}", [
            {"code": "role_not_found", "field": "name", "detail": f"no {kind} {role}"
                                                                 + (f" in {ns}" if kind == "Role" else "")}])
    # The owner's decision of 2026-12-02: the allowlisted ClusterRole admin may write Roles and RoleBindings, which is what
    # it is; nothing else of it is exempt, and no other role (a Role named admin included) is.
    unsafe = unsafe_rules(live.get("rules"), exempt_rbac_writes=kind == "ClusterRole" and role == ADMIN_ROLE)
    if unsafe:
        raise Problem.policy_violation(f"{kind} {role} cannot be granted to a ServiceAccount", [
            {"code": "role_unsafe", "field": "name", "detail": reason} for reason in unsafe])


def check_scc(p: Pipeline, cluster_id: str, ns: str, env: str, scc: str) -> str:
    """Refuses an SCC that may not be granted today: one that the environment's allowlist does not name, or whose ClusterRole
    system:openshift:scc:<scc> is missing or grants more than `use` on it (scc_role_problem). Returns that ClusterRole's name."""
    if not is_subdomain(scc):
        raise Problem.unprocessable("validation-failed", f"{scc!r} is not an SCC name")
    allowlist = p.cfg.access.allowlist(env)
    if scc not in allowlist.sccs:
        raise Problem.policy_violation(f"SCC {scc} is not on the {env} allowlist", [
            {"code": "not_allowlisted", "field": "scc", "detail": f"the SCCs a ServiceAccount may get in {env} are "
                                                                 f"{list(allowlist.sccs)}"}])
    role = SCC_ROLE_PREFIX + scc
    problem = scc_role_problem(_role(p, cluster_id, ns, "ClusterRole", role), scc)
    if problem:
        raise Problem.policy_violation(f"SCC {scc} cannot be granted on {cluster_id}", [
            {"code": "scc_role_unusable", "field": "scc", "detail": problem}])
    return role


def create_grant(sa: str, kind: str, role: str) -> Callable[[Target], Edit]:
    """A RoleBinding in the ServiceAccount's namespace to a Role of that namespace, or to a ClusterRole that the
    environment's allowlist names (docs/05, "Role allowlist"). The role is read live, and refused when its rules would let the
    ServiceAccount grant access itself (core/access.py, unsafe_rules)."""
    def edit(t: Target) -> Edit:
        managed_service_account(t, sa)
        check_role(t.pipeline, t.cluster_id, t.namespace, t.env, kind, role)
        name = grant_name(sa, kind, role)
        _refuse_taken(t, sa, kind, role, name)
        binding = binding_doc(t.namespace, name, sa, kind, role, _system_labels(t), t.instance)
        return Edit(replace(t.before, bindings=[*t.before.bindings, binding]),
                    {"serviceAccount": sa, "roleKind": kind, "clusterRoles": [role] if kind == "ClusterRole" else []})
    return edit


def _refuse_taken(t: Target, sa: str, kind: str, role: str, name: str) -> None:
    same = t.before.same_grant(sa, kind, role)
    if same is not None:
        raise Problem.conflict("grant-exists", f"{sa} already has {kind} {role} through RoleBinding {same['metadata']['name']}",
                               grant=same["metadata"]["name"])
    # Taken on the cluster too, as a ServiceAccount's name is (serviceaccount-exists-unmanaged): server-side apply with force
    # would take over a RoleBinding of this name that Git does not hold, one made by hand or the renderer's own
    # cmapi-token-issuer, and replace its subjects (rbac/v1 RoleBinding.subjects: "+listType=atomic").
    live = t.live(f"the RoleBindings of {t.namespace}", lambda c: c.list("RoleBinding", namespace=t.namespace)["items"])
    if (t.before.binding(name) is not None or len(name) > 253
            or any((b.get("metadata") or {}).get("name") == name for b in live)):
        raise Problem.conflict("grant-exists", f"The RoleBinding {name[:80]} that this grant would write is taken in "
                                               f"{t.namespace}, or its name is longer than 253 characters", grant=name[:253])


def delete_grant(sa: str, grant: str) -> Callable[[Target], Edit]:
    def edit(t: Target) -> Edit:
        managed_service_account(t, sa)
        binding = next((b for b in t.before.grants_of(sa, scc=False) if b["metadata"]["name"] == grant), None)
        if binding is None:
            raise Problem(404, "object-not-found", f"{grant} is not a grant that cmapi made for {sa} in {t.namespace}")
        ref = binding["roleRef"]
        return Edit(replace(t.before, bindings=[b for b in t.before.bindings if b is not binding]),
                    {"serviceAccount": sa, "roleKind": ref.get("kind"),
                     "clusterRoles": [ref["name"]] if ref.get("kind") == "ClusterRole" else []})
    return edit


def create_scc_grant(sa: str, scc: str) -> Callable[[Target], Edit]:
    """A RoleBinding in the ServiceAccount's namespace to system:openshift:scc:<scc>, the way OpenShift grants an SCC through
    RBAC (`use` on the SCC), for an SCC that the environment's allowlist names. cmapi never creates or changes an SCC, and
    never writes its users or groups."""
    def edit(t: Target) -> Edit:
        managed_service_account(t, sa)
        role = check_scc(t.pipeline, t.cluster_id, t.namespace, t.env, scc)
        name = scc_grant_name(sa, scc)
        _refuse_taken(t, sa, "ClusterRole", role, name)
        binding = binding_doc(t.namespace, name, sa, "ClusterRole", role, _system_labels(t), t.instance)
        return Edit(replace(t.before, bindings=[*t.before.bindings, binding]), {"serviceAccount": sa, "scc": scc})
    return edit


def delete_scc_grant(sa: str, scc: str) -> Callable[[Target], Edit]:
    def edit(t: Target) -> Edit:
        managed_service_account(t, sa)
        binding = next((b for b in t.before.grants_of(sa, scc=True) if b["roleRef"]["name"] == SCC_ROLE_PREFIX + scc), None)
        if binding is None:
            raise Problem(404, "object-not-found", f"{sa} has no SCC grant of {scc} that cmapi made in {t.namespace}")
        return Edit(replace(t.before, bindings=[b for b in t.before.bindings if b is not binding]),
                    {"serviceAccount": sa, "scc": scc})
    return edit


# ---------------------------------------------------------------------------------------------------- metadata


def change_metadata(sa: str, labels: Mapping[str, str | None], annotations: Mapping[str, str | None], *,
                    replace_all: bool) -> Callable[[Target], Edit]:
    """PATCH (a JSON merge patch, RFC 7396: null removes a key, a key left out stays) or PUT (`replace_all`: the governed and
    team keys become what the body sends, each one it leaves out removed). System keys are the renderer's and stay; any other
    key that the body does not name, an operator-only one too, stays on a PUT as on a PATCH (docs/02, MetadataPut: "system
    keys are untouched"). Each key the body sets or removes is checked as on a change of an existing namespace."""
    def edit(t: Target) -> Edit:
        doc = managed_service_account(t, sa)
        keys = t.pipeline.cfg.metadata
        meta = doc.get("metadata") or {}
        held = {"label": dict(meta.get("labels") or {}), "annotation": dict(meta.get("annotations") or {})}
        current = {kind: {k: v for k, v in held[kind].items() if keys.classify(k, kind) != "system"} for kind in held}
        sent = {"label": dict(labels), "annotation": dict(annotations)}
        if replace_all:
            for kind in sent:
                for key in current[kind]:
                    if key not in sent[kind] and keys.classify(key, kind) in ("governed", "team"):
                        sent[kind][key] = None
        keys.check(sent["label"], sent["annotation"], operator=t.pipeline.cfg.roles.is_operator(t.who, t.env),
                   current_labels=current["label"], current_annotations=current["annotation"], sources=t.sources,
                   existing=True)
        new = {kind: keys.merge_patch(current[kind], sent[kind]) for kind in sent}
        system = {kind: {k: v for k, v in held[kind].items() if keys.classify(k, kind) == "system"} for kind in held}
        changed = {**doc, "metadata": {**meta, "labels": {**new["label"], **system["label"], **_system_labels(t)},
                                       "annotations": {**new["annotation"], **system["annotation"],
                                                       "cmapi.net/instance": t.instance}}}
        after = replace(t.before, service_accounts=[changed if d is doc else d for d in t.before.service_accounts])
        diff = keys.metadata_diff(current, new, sent)
        return Edit(after, {"serviceAccount": sa, **keys.change_facts(current["label"], new["label"], current["annotation"],
                                                                      new["annotation"], existing=True)},
                    metadata_diff=diff)
    return edit


def restored_access_facts(p: Pipeline, cluster_id: str, env: str, ns: str, current: Mapping[str, str | None],
                          restored: Mapping[str, str | None]) -> dict[str, Any]:
    """The access facts of a revert (jobs/open_pr.py, open_revert), which writes back the folder Git held before a request: of a
    ServiceAccount request, and of a namespace's delete, whose revert writes the namespace's ServiceAccounts and grants back
    with it. "The revert is a new request through the same approval rules" (docs/01, the state reverted):

    - Each grant it gives back is judged as a new grant is: against today's allowlist of the environment, and by the role as
      the cluster holds it now (check_role, check_scc). One that would be refused today is refused, 422, and the request
      stays sync_failed. The rules read the same facts (clusterRoles, scc), so the shipped anyuid and admin rules ask
      approver-platform again.
    - Each ServiceAccount whose labels or annotations it writes gives keyClasses and sensitiveKeyChanged, as the change of
      them did (change_metadata). Without them the facts were the Namespace's alone, which a ServiceAccount's revert does
      not change: no key class, so an auto-approval policy for team keys covered the revert of a governed or sensitive key."""
    before, after = AccessFolder.read(current, ns), AccessFolder.read(restored, ns)
    added = [b for b in after.bindings if b not in before.bindings]
    allowlist = p.cfg.access.allowlist(env)
    roles, sccs, errors = [], [], []
    for b in added:
        ref = b.get("roleRef") or {}
        name = str(ref.get("name") or "")
        if ref.get("kind") == "ClusterRole" and name.startswith(SCC_ROLE_PREFIX):
            sccs.append(name.removeprefix(SCC_ROLE_PREFIX))
            if sccs[-1] not in allowlist.sccs:
                errors.append({"code": "not_allowlisted", "field": "scc", "detail": f"SCC {sccs[-1]} is not on the {env} "
                                                                                   "allowlist"})
        elif ref.get("kind") == "ClusterRole":
            roles.append(name)
            if name not in allowlist.cluster_roles:
                errors.append({"code": "not_allowlisted", "field": "name", "detail": f"ClusterRole {name} is not on the {env} "
                                                                                    "allowlist"})
    if len(set(sccs)) > 1:
        # The rules read one SCC (`scc`, a text): a revert that gives back several would be judged on one of them only.
        errors.append({"code": "several_sccs", "field": "scc", "detail": f"the revert gives back the SCCs {sorted(set(sccs))}: "
                                                                        "ask for each grant again"})
    if errors:
        raise Problem.policy_violation("The revert gives back grants that cannot be judged as new ones", errors)
    for scc in sorted(set(sccs)):
        check_scc(p, cluster_id, ns, env, scc)
    for kind, name in sorted({(str((b.get("roleRef") or {}).get("kind")), str((b.get("roleRef") or {}).get("name") or ""))
                              for b in added if not is_scc_binding(b)}):
        if kind in ("Role", "ClusterRole"):
            check_role(p, cluster_id, ns, env, kind, name)
    facts: dict[str, Any] = {"clusterRoles": sorted(set(roles))}
    if sccs:
        facts["scc"] = sccs[0]
    keys, classes, sensitive = p.cfg.metadata, set(), False
    for sa in after.service_accounts:
        was = before.service_account(str((sa.get("metadata") or {}).get("name")))
        if was == sa:
            continue
        # The team's own keys, as change_metadata reads them: a system key (the request ID, the instance) is the renderer's.
        old, new = ({kind: {k: v for k, v in held.items() if keys.classify(k, kind) != "system"}
                     for kind, held in metadata_of(doc).items()} for doc in (was, sa))
        delta = keys.change_facts(old["label"], new["label"], old["annotation"], new["annotation"], existing=was is not None)
        classes |= set(delta["keyClasses"])
        sensitive = sensitive or delta["sensitiveKeyChanged"]
    return {**facts, "keyClasses": sorted(classes), "sensitiveKeyChanged": sensitive}


__all__ = ["ACCESS_PLUGINS", "GRANT_PERMISSION", "METADATA", "SA_GRANTS", "SA_PERMISSION", "SCC_GRANTS", "SERVICEACCOUNTS",
           "change_metadata", "create_grant", "create_scc_grant", "create_service_account",
           "delete_grant", "delete_scc_grant", "delete_service_account", "managed_service_account", "plan_access",
           "restored_access_facts"]
