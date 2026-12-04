"""What the live reads of one cluster share (story #15): who may read the cluster, the one page of rows, and who can do what.

The rbac-read and identity-read plugins read the cluster's access cache (core/clients/access.py). Each answer carries a
`coverage` block, one entry for each kind it read, so a kind that the cluster does not serve or the reader may not list is
said, never shown as an empty list (docs/02, "Rules for every read").

Effective access (docs/02: "GET /users/{name}/bindings returns direct grants, grants through each of the user's groups, and SCC
access, each marked with its path") is computed here from the cached objects, by Kubernetes' own matching rules:

- a subject matches a user by kind User and name, a group by kind Group and name, byte for byte (rule.go, appliesToUser);
- a ServiceAccount subject matches the user named system:serviceaccount:<namespace>:<name> (rule.go, appliesToUser:
  "serviceaccount.MatchesUsername(saNamespace, subject.Name, user.GetName())"), and that user is in the groups
  system:serviceaccounts and system:serviceaccounts:<namespace> (kubernetes v1.31.0
  staging/src/k8s.io/apiserver/pkg/authentication/serviceaccount/util.go, MakeGroupNames);
- a rule grants `use` on an SCC when its verbs hold `use` or `*`, its API groups `security.openshift.io` or `*`, its resources
  `securitycontextconstraints` or `*`, and its resource names that SCC or none (kubernetes v1.31.0
  pkg/apis/rbac/v1/evaluation_helpers.go: VerbMatches, APIGroupMatches, ResourceMatches, ResourceNameMatches). OpenShift
  grants an SCC "through its own users and groups fields or through RBAC use on it" (docs/02), and "You can specify SCCs as
  resources that are handled by RBAC" (openshift-docs enterprise-4.18, modules/security-context-constraints-rbac.adoc).

The groups that OpenShift gives every user (system:authenticated, system:authenticated:oauth) are not Group objects, and a
user's grants through them are the same for every user, so they are not listed as the user's.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

from cmapi.core.access import exception_of
from cmapi.core.clients.access import MANAGED_LABEL, AccessCache, KindRead
from cmapi.core.context import AppContext
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity
from cmapi.core.listquery import Lister, ListQuery
from cmapi.core.registry import ClusterState

SCC_GROUP, SCC_RESOURCE = "security.openshift.io", "securitycontextconstraints"
KEY_SEPARATOR = "\x00"          # in a row's paging key: below every character a name can hold, so the key sorts by name first


def scoped(c: AppContext, who: Identity, cluster_id: str, permission: str) -> ClusterState:
    """The cluster, once the caller holds `permission` in its environment: 404 cluster-not-found for an unknown cluster, 403
    environment-forbidden for a role limited to other environments.

    A cluster with no clusters.yaml entry has no environment. A role limited to some environments does not cover it, so only a
    role that no environment limits reads it, as for `:probe` (routers/me.py) and the adoption list (plugins/adoption): what
    the cluster's RBAC and users say is not for a grant that was limited to other environments."""
    st = c.registry.snapshot(cluster_id)
    env = st.environment
    if env is not None:
        c.cfg.roles.require(who, permission, env)
    elif not c.cfg.roles.allowed(who, permission, ""):
        raise Problem.forbidden(f"{cluster_id} has no clusters.yaml entry, so no environment: only a role that no environment "
                                f"limits may read it with {permission}", code="environment-forbidden")
    return st


def read_kinds(c: AppContext, cluster_id: str, kinds: tuple[str, ...]) -> dict[str, KindRead]:
    """Each kind of the cluster's access cache as one read sees it; 503 cluster-unreachable when the cluster is not
    connected."""
    cache: AccessCache = c.registry.access(cluster_id, kinds)
    return {kind: cache.read(kind) for kind in kinds}


def coverage(reads: Mapping[str, KindRead]) -> list[dict[str, Any]]:
    return [r.coverage() for r in reads.values()]


def page(c: AppContext, cluster_id: str, rows: list[dict[str, Any]], q: str, limit: int, cursor: str | None,
         context: Mapping[str, str], reads: Mapping[str, KindRead], **extra: Any) -> dict[str, Any]:
    """One page of rows by name, on the one list contract (docs/01, Lists): a signed cursor bound to the cluster, the text and
    `context`, and the letter counts. A row whose `_key` is set is paged by it and answers its own `name`."""
    for r in rows:
        r["clusterId"] = cluster_id
    keyed = [{**r, "name": r.get("_key") or r["name"], "_name": r["name"]} for r in rows]
    query = ListQuery(q=q, sort="name", limit=limit, cursor=cursor, context={"clusterId": cluster_id, **context})
    out = Lister(c.lister.secret).page(keyed, query)
    items = [{**{k: v for k, v in item.items() if not k.startswith("_")}, "name": item["_name"]} for item in out["items"]]
    # A key starts with the row's name, so the letters that the Lister counts are the names' letters.
    return {"clusterId": cluster_id, "items": items, "page": out["page"], "letters": out["letters"],
            "coverage": coverage(reads), **extra}


# --------------------------------------------------------------------------- the rows

def binding_row(kind: str, b: Mapping[str, Any]) -> dict[str, Any]:
    """A RoleBinding or ClusterRoleBinding as the read shows it, with who made it (docs/02, "Rules for every read":
    cmapi.net/managed is cmapi's; an exception is "an annotation on the object itself (cmapi.net/unmanaged-exception)"), and
    a finding for each User subject: "A User subject is a direct grant, reported as a finding because it survives
    offboarding"."""
    exception = exception_of(b["annotations"])
    users = [s["name"] for s in b["subjects"] if s["kind"] == "User"]
    findings = [] if exception else [f"User {u} is bound directly: the grant outlives the person's offboarding" for u in users]
    return {**b, "managedBy": "cmapi" if b["labels"].get(MANAGED_LABEL) == "true" else None, "exception": exception,
            "findings": findings}


def _matches(values: Iterable[str], wanted: str, wildcard: str = "*") -> bool:
    return any(v in (wanted, wildcard) for v in values)


def scc_uses(rules: Iterable[Mapping[str, Any]], scc_names: Iterable[str]) -> list[str]:
    """The SCCs of `scc_names` that the rules grant `use` on, by Kubernetes' matching (VerbMatches, APIGroupMatches,
    ResourceMatches, ResourceNameMatches): an empty resourceNames matches every SCC."""
    names = list(scc_names)
    out: set[str] = set()
    for r in rules:
        if not (_matches(r["verbs"], "use") and _matches(r["apiGroups"], SCC_GROUP) and _matches(r["resources"], SCC_RESOURCE)):
            continue
        out.update(names if not r["resourceNames"] else [n for n in names if n in r["resourceNames"]])
    return sorted(out)


def _role_of(binding_kind: str, binding: Mapping[str, Any], roles: Mapping[tuple[str | None, str], Mapping[str, Any]],
             cluster_roles: Mapping[str, Mapping[str, Any]]) -> Mapping[str, Any] | None:
    ref = binding["roleRef"]
    if ref["kind"] == "ClusterRole":
        return cluster_roles.get(ref["name"])
    if ref["kind"] == "Role" and binding_kind == "RoleBinding":
        return roles.get((binding["namespace"], ref["name"]))
    return None


def service_account_groups(user: str | None) -> tuple[str, ...]:
    """The groups of a ServiceAccount's user name, system:serviceaccount:<namespace>:<name>: every ServiceAccount, and those
    of its namespace (MakeGroupNames). They are no Group objects, and, unlike system:authenticated, not every user's: an SCC
    or a binding often names system:serviceaccounts:<namespace>. Any other name has none."""
    parts = (user or "").split(":")
    if len(parts) != 4 or parts[:2] != ["system", "serviceaccount"] or not parts[2] or not parts[3]:
        return ()
    return "system:serviceaccounts", f"system:serviceaccounts:{parts[2]}"


def grants(reads: Mapping[str, KindRead], *, user: str | None = None, groups: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Every grant to `user` (directly) and to `groups` (the user's, or the one group asked about), each with its path.

    For a user, `groups` are the Group objects that list the user, and a ServiceAccount's own two groups; for a group, `user`
    is None and `groups` is the group. Only the kinds that the read could read add rows: their coverage says which could
    not."""
    group_set = {*groups, *service_account_groups(user)}
    rows: list[dict[str, Any]] = []
    bound: list[tuple[str, Mapping[str, Any]]] = []               # (binding kind, binding) of each row above
    for kind in ("RoleBinding", "ClusterRoleBinding"):
        r = reads.get(kind)
        for b in r.items if r is not None and r.available else ():
            paths: set[tuple[str, str | None]] = set()      # a binding can name one ServiceAccount as a User and as itself
            for s in b["subjects"]:
                if user is not None and s["kind"] == "User" and s["name"] == user:
                    path, via = "direct", None
                elif (s["kind"] == "ServiceAccount" and s["namespace"]         # none: a ClusterRoleBinding's, matches nobody
                      and user == f"system:serviceaccount:{s['namespace']}:{s['name']}"):
                    path, via = "direct", None
                elif s["kind"] == "Group" and s["name"] in group_set:
                    path, via = ("group", s["name"]) if user is not None else ("direct", None)
                else:
                    continue
                if (path, via) in paths:
                    continue
                paths.add((path, via))
                managed = "cmapi" if b["labels"].get(MANAGED_LABEL) == "true" else None
                rows.append({"kind": kind, "name": b["name"], "namespace": b["namespace"], "path": path, "via": via,
                             "roleRef": b["roleRef"], "managedBy": managed})
                bound.append((kind, b))
    scc = reads.get("SecurityContextConstraints")
    if scc is None or not scc.available:
        return rows
    sccs = {s["name"]: s for s in scc.items}
    for s in sccs.values():
        if user is not None and user in s["users"]:
            rows.append(_scc_row(s["name"], "scc-users", None))
        for g in sorted(group_set & set(s["groups"])):
            rows.append(_scc_row(s["name"], "scc-groups", g if user is not None else None))
    roles_read, cluster_roles_read = reads.get("Role"), reads.get("ClusterRole")
    roles = {(x["namespace"], x["name"]): x for x in roles_read.items} if roles_read and roles_read.available else {}
    cluster_roles = {x["name"]: x for x in cluster_roles_read.items} \
        if cluster_roles_read and cluster_roles_read.available else {}
    seen: set[str] = set()
    for kind, b in bound:
        via = f"{kind}/{b['namespace'] or ''}/{b['name']}"
        role = _role_of(kind, b, roles, cluster_roles)
        if role is None or via in seen:          # a binding that names the user and one of the user's groups grants once
            continue
        seen.add(via)
        for name in scc_uses(role["rules"], sccs):
            row = _scc_row(name, "scc-rbac", via)
            row["namespace"] = b["namespace"]                  # a RoleBinding's use holds in its namespace only
            rows.append(row)
    return rows


def _scc_row(name: str, path: str, via: str | None) -> dict[str, Any]:
    return {"kind": "SecurityContextConstraints", "name": name, "namespace": None, "path": path, "via": via,
            "roleRef": None, "managedBy": None}


def grant_keys(rows: list[dict[str, Any]]) -> None:
    """The paging key of each grant: unique, and by name first, so pages stay put as grants come and go."""
    for r in rows:
        r["_key"] = KEY_SEPARATOR.join((r["name"], r["namespace"] or "", r["kind"], r["path"], r["via"] or ""))


def groups_of(reads: Mapping[str, KindRead], user: str) -> list[str] | None:
    """The Group objects whose users list holds `user`, byte-exact; None when the groups cannot be read."""
    r = reads.get("Group")
    if r is None or not r.available:
        return None
    return sorted(g["name"] for g in r.items if user in g["users"])
