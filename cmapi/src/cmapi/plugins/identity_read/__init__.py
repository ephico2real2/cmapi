"""The identity-read plugin (story #15; docs/02, "Endpoint catalog": identity-read, "Read live"): a cluster's OpenShift users
and groups (user.openshift.io/v1), and what each can do there.

Every answer comes from the cluster's access cache (core/clients/access.py), with the `coverage` of each kind it read. A
cluster that is not OpenShift serves no users or groups: its lists say `not-served`, and a read of one user or group is 503
`read-unavailable`, never 404, because cmapi cannot tell that it is not there.
"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, Path, Query

from cmapi import __version__
from cmapi.core.clients.access import KindRead
from cmapi.core.context import AppContext
from cmapi.core.docs import DocumentedRouter
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity
from cmapi.core.live_read import coverage, grant_keys, grants, groups_of, page, read_kinds, scoped
from cmapi.core.models import AccessGrantList, GroupList, GroupRead, UserList, UserRead
from cmapi.routers import ClusterId, Cursor, Limit, ctx, require

router = DocumentedRouter("identity_read", prefix="/api/v1/clusters/{cluster_id}", version=__version__, group="Access",
                          description="The OpenShift users and groups of a cluster, and each one's grants there: its bindings, "
                                      "directly and through its groups, and the SecurityContextConstraints it may use, read "
                                      "live through the cluster's read-only credential.")

PERMISSION = "objects:read"
LIST_PROBLEMS = ["cluster-not-found", "environment-forbidden", "cluster-unreachable", "invalid-cursor", "invalid-limit"]
ONE_PROBLEMS = ["cluster-not-found", "environment-forbidden", "cluster-unreachable", "object-not-found", "read-unavailable"]
# What a user's or a group's grants read: the bindings, the roles they name (for `use` on an SCC), and the SCCs.
GRANT_KINDS = ("RoleBinding", "ClusterRoleBinding", "Role", "ClusterRole", "SecurityContextConstraints")
Text = Annotated[str, Query(max_length=253, examples=["pdoe"], description="Text that the name starts with or contains. Case "
                                                                            "does not matter.")]
UserName = Annotated[str, Path(description="The user's name, as OpenShift holds it: case matters.", examples=["pdoe"])]
GroupName = Annotated[str, Path(description="The group's name, as OpenShift holds it: case matters.",
                                examples=["payments-admins"])]


def _available(read: KindRead) -> None:
    """A read of one object needs its kind: without it, cmapi cannot say whether the object is there (503, not 404)."""
    if not read.available:
        extra: dict[str, Any] = {"kind": read.kind, "state": read.state}
        if read.state == "loading":
            extra["retryAfter"] = 5
        raise Problem(503, "read-unavailable", read.detail or f"{read.kind} cannot be read", extra=extra)


def _user_row(user: dict[str, Any], reads: dict[str, KindRead]) -> dict[str, Any]:
    return {**user, "groups": groups_of(reads, user["name"])}


@router.read("/users", summary="List the users of a cluster",
             returns="One page of the cluster's OpenShift users, each with its identities and groups, and the coverage of the "
                     "read.",
             permission=PERMISSION, response_model=UserList, problems=LIST_PROBLEMS)
def list_users(cluster_id: ClusterId, q: Text = "", limit: Limit = 50, cursor: Cursor = None,
               who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """The User objects of the cluster, by name. OpenShift makes a User at its first login; one with no `identities` was made
    by hand, and nobody has logged in as it. `groups` are the Group objects that list the user; null when they cannot be
    read."""
    scoped(c, who, cluster_id, PERMISSION)
    reads = read_kinds(c, cluster_id, ("User", "Group"))
    # The groups of the page's users alone, from one pass over the memberships: `groups_of` for every user of the cluster
    # read every membership once for each user, before the page was cut. The text `q` matches names only (match_rank), so
    # the page is the same. Members are matched byte for byte, and each group's users are already unique.
    rows = [dict(u) for u in reads["User"].items]
    result = page(c, cluster_id, rows, q, limit, cursor, {"kind": "User"}, reads)
    members = {u["name"]: [] for u in result["items"]}
    for group in sorted(reads["Group"].items, key=lambda g: g["name"]):
        for name in group["users"]:
            if name in members:
                members[name].append(group["name"])
    for u in result["items"]:
        u["groups"] = members[u["name"]] if reads["Group"].available else None
    return result


@router.read("/users/{name}", summary="Get one user of a cluster",
             returns="The user with its identities and groups, and the coverage of the read.",
             permission=PERMISSION, response_model=UserRead, problems=ONE_PROBLEMS)
def get_user(cluster_id: ClusterId, name: UserName, who: Identity = Depends(require(PERMISSION)),
             c: AppContext = Depends(ctx)) -> dict:
    """One User object, by its exact name: two users whose names differ only in case are two people. 404 `object-not-found`
    when the cluster has no such user; 503 `read-unavailable` when the users cannot be read, and `state` says why."""
    scoped(c, who, cluster_id, PERMISSION)
    reads = read_kinds(c, cluster_id, ("User", "Group"))
    _available(reads["User"])
    user = next((u for u in reads["User"].items if u["name"] == name), None)
    if user is None:
        raise Problem(404, "object-not-found", f"{cluster_id} has no user {name}")
    return {"user": {**_user_row(dict(user), reads), "clusterId": cluster_id}, "coverage": coverage(reads)}


@router.read("/users/{name}/bindings", summary="List a user's grants on a cluster",
             returns="One page of the user's grants, each with its path: direct, through a group, or an SCC that the user "
                     "may use, and the coverage of the read.",
             permission=PERMISSION, response_model=AccessGrantList, problems=LIST_PROBLEMS)
def user_bindings(cluster_id: ClusterId, name: UserName, q: Text = "", limit: Limit = 50, cursor: Cursor = None,
                  who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """What the user may do on the cluster, and how: each RoleBinding and ClusterRoleBinding that names the user (`direct`) or
    a group whose users list holds the user (`group`, with the group in `via`), and each SecurityContextConstraints that the
    user may use, through its own users field (`scc-users`), its groups field (`scc-groups`) or a bound role that grants `use`
    on it (`scc-rbac`, with the binding in `via`).

    The name need not be a User object: a binding can name a person who has not logged in yet. A ServiceAccount is read by
    its user name, `system:serviceaccount:<namespace>:<name>`: the bindings that name it as a ServiceAccount subject are
    `direct`, and those of its two groups, `system:serviceaccounts` and `system:serviceaccounts:<namespace>`, are `group`.
    The groups that OpenShift gives every user (system:authenticated and system:authenticated:oauth) are not Group objects,
    and grants through them are the same for everyone, so they are not listed."""
    scoped(c, who, cluster_id, PERMISSION)
    reads = read_kinds(c, cluster_id, (*GRANT_KINDS, "Group"))
    rows = grants(reads, user=name, groups=groups_of(reads, name) or ())
    grant_keys(rows)
    return page(c, cluster_id, rows, q, limit, cursor, {"user": name}, reads, subject=name)


@router.read("/groups", summary="List the groups of a cluster",
             returns="One page of the cluster's OpenShift groups, each with its members, and the coverage of the read.",
             permission=PERMISSION, response_model=GroupList, problems=LIST_PROBLEMS)
def list_groups(cluster_id: ClusterId, q: Text = "", limit: Limit = 50, cursor: Cursor = None,
                who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """The Group objects of the cluster, by name, each with its members once and sorted. A group synchronised from LDAP keeps
    its sync labels and annotations (`openshift.io/ldap.uid`, `openshift.io/ldap.sync-time`) in `labels` and
    `annotations`."""
    scoped(c, who, cluster_id, PERMISSION)
    reads = read_kinds(c, cluster_id, ("Group",))
    rows = [dict(g) for g in reads["Group"].items]
    return page(c, cluster_id, rows, q, limit, cursor, {"kind": "Group"}, reads)


@router.read("/groups/{name}", summary="Get one group of a cluster",
             returns="The group with its members, and the coverage of the read.",
             permission=PERMISSION, response_model=GroupRead, problems=ONE_PROBLEMS)
def get_group(cluster_id: ClusterId, name: GroupName, who: Identity = Depends(require(PERMISSION)),
              c: AppContext = Depends(ctx)) -> dict:
    """One Group object, by its exact name. 404 `object-not-found` when the cluster has no such group; 503 `read-unavailable`
    when the groups cannot be read, and `state` says why."""
    scoped(c, who, cluster_id, PERMISSION)
    reads = read_kinds(c, cluster_id, ("Group",))
    _available(reads["Group"])
    group = next((g for g in reads["Group"].items if g["name"] == name), None)
    if group is None:
        raise Problem(404, "object-not-found", f"{cluster_id} has no group {name}")
    return {"group": {**group, "clusterId": cluster_id}, "coverage": coverage(reads)}


@router.read("/groups/{name}/bindings", summary="List a group's grants on a cluster",
             returns="One page of the group's grants: each binding that names it, and each SCC that it may use, and the "
                     "coverage of the read.",
             permission=PERMISSION, response_model=AccessGrantList, problems=LIST_PROBLEMS)
def group_bindings(cluster_id: ClusterId, name: GroupName, q: Text = "", limit: Limit = 50, cursor: Cursor = None,
                   who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """What the group's members may do on the cluster through it: each RoleBinding and ClusterRoleBinding that names the group
    (`direct`), and each SecurityContextConstraints that names it in its groups field (`scc-groups`) or that a role bound to
    the group grants `use` on (`scc-rbac`, with the binding in `via`). The name need not be a Group object: OpenShift's
    virtual groups, such as system:authenticated, are bound by name too."""
    scoped(c, who, cluster_id, PERMISSION)
    reads = read_kinds(c, cluster_id, GRANT_KINDS)
    rows = grants(reads, groups=(name,))
    grant_keys(rows)
    return page(c, cluster_id, rows, q, limit, cursor, {"group": name}, reads, subject=name)
