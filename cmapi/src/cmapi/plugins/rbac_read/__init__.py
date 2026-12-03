"""The rbac-read plugin (story #15; docs/02, "Endpoint catalog": rbac-read, "Read live"): a cluster's Roles, RoleBindings,
ClusterRoles, ClusterRoleBindings and SecurityContextConstraints, read through the cluster's cmapi-reader.

Every answer comes from the cluster's access cache (core/clients/access.py), on the one list contract (docs/01, Lists), with
the `coverage` of each kind it read. Nothing here writes: a grant is changed through a request, rendered to Git.
"""
from __future__ import annotations

from typing import Annotated, Any, Iterable

from fastapi import Depends, Query

from cmapi import __version__
from cmapi.core.context import AppContext
from cmapi.core.docs import DocumentedRouter
from cmapi.core.identity.claims import Identity
from cmapi.core.live_read import binding_row, page, read_kinds, scoped
from cmapi.core.models import BindingList, RoleList, SccList
from cmapi.routers import ClusterId, Cursor, Limit, NamespaceName, ctx, require

router = DocumentedRouter("rbac_read", prefix="/api/v1/clusters/{cluster_id}", version=__version__, group="Access",
                          description="Who may do what on a cluster, as its RBAC says: its Roles and RoleBindings by namespace, "
                                      "its ClusterRoles and ClusterRoleBindings, and its SecurityContextConstraints, read live "
                                      "through the cluster's read-only credential.")

PERMISSION = "objects:read"
PROBLEMS = ["cluster-not-found", "environment-forbidden", "cluster-unreachable", "invalid-cursor", "invalid-limit"]
Text = Annotated[str, Query(max_length=253, examples=["admin"], description="Text that the name starts with or contains. Case "
                                                                             "does not matter.")]


def _in_namespace(items: Iterable[dict[str, Any]], namespace: str) -> list[dict[str, Any]]:
    return [dict(i) for i in items if i["namespace"] == namespace]


@router.read("/namespaces/{ns}/roles", summary="List the Roles of a namespace",
             returns="One page of the namespace's Roles with their rules, and the coverage of the read.",
             permission=PERMISSION, response_model=RoleList, problems=PROBLEMS)
def list_roles(cluster_id: ClusterId, ns: NamespaceName, q: Text = "", limit: Limit = 50, cursor: Cursor = None,
               who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """The Roles of one namespace on the cluster, by name, each with its rules. A namespace that does not exist has none.
    `coverage` says how current the read is; with the Role list forbidden to the reader, it says so and lists none."""
    scoped(c, who, cluster_id, PERMISSION)
    reads = read_kinds(c, cluster_id, ("Role",))
    rows = _in_namespace(reads["Role"].items, ns)
    return page(c, cluster_id, rows, q, limit, cursor, {"namespace": ns, "kind": "Role"}, reads)


@router.read("/namespaces/{ns}/rolebindings", summary="List the RoleBindings of a namespace",
             returns="One page of the namespace's RoleBindings, each with its role, its subjects and who made it, and the "
                     "coverage of the read.",
             permission=PERMISSION, response_model=BindingList, problems=PROBLEMS)
def list_rolebindings(cluster_id: ClusterId, ns: NamespaceName, q: Text = "", limit: Limit = 50, cursor: Cursor = None,
                      who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """The RoleBindings of one namespace, by name. Each subject is listed once, as the authorizer matches it: a ServiceAccount
    that names no namespace is the binding's own. `managedBy` is `cmapi` for a binding made through cmapi
    (`cmapi.net/managed: "true"`). Each User subject is a finding, a direct grant that outlives the person's offboarding,
    unless the binding carries the annotation `cmapi.net/unmanaged-exception`."""
    scoped(c, who, cluster_id, PERMISSION)
    reads = read_kinds(c, cluster_id, ("RoleBinding",))
    rows = [binding_row("RoleBinding", b) for b in _in_namespace(reads["RoleBinding"].items, ns)]
    return page(c, cluster_id, rows, q, limit, cursor, {"namespace": ns, "kind": "RoleBinding"}, reads)


@router.read("/clusterroles", summary="List the ClusterRoles of a cluster",
             returns="One page of the cluster's ClusterRoles with their rules, and the coverage of the read.",
             permission=PERMISSION, response_model=RoleList, problems=PROBLEMS)
def list_clusterroles(cluster_id: ClusterId, q: Text = "", limit: Limit = 50, cursor: Cursor = None,
                      who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """The ClusterRoles of the cluster, by name, each with its rules. `aggregated` is true for a ClusterRole whose rules an
    aggregationRule fills from other ClusterRoles (admin, edit and view are)."""
    scoped(c, who, cluster_id, PERMISSION)
    reads = read_kinds(c, cluster_id, ("ClusterRole",))
    rows = [dict(i) for i in reads["ClusterRole"].items]
    return page(c, cluster_id, rows, q, limit, cursor, {"kind": "ClusterRole"}, reads)


@router.read("/clusterrolebindings", summary="List the ClusterRoleBindings of a cluster",
             returns="One page of the cluster's ClusterRoleBindings, each with its role, its subjects and who made it, and "
                     "the coverage of the read.",
             permission=PERMISSION, response_model=BindingList, problems=PROBLEMS)
def list_clusterrolebindings(cluster_id: ClusterId, q: Text = "", limit: Limit = 50, cursor: Cursor = None,
                             who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """The ClusterRoleBindings of the cluster, by name, as the RoleBindings of a namespace are listed. A ServiceAccount
    subject that names no namespace keeps none here, as the authorizer reads it: it matches no ServiceAccount."""
    scoped(c, who, cluster_id, PERMISSION)
    reads = read_kinds(c, cluster_id, ("ClusterRoleBinding",))
    rows = [binding_row("ClusterRoleBinding", b) for b in reads["ClusterRoleBinding"].items]
    return page(c, cluster_id, rows, q, limit, cursor, {"kind": "ClusterRoleBinding"}, reads)


@router.read("/sccs", summary="List the SecurityContextConstraints of a cluster",
             returns="One page of the cluster's SecurityContextConstraints, each with its priority, the users and groups it "
                     "names and what it allows, and the coverage of the read.",
             permission=PERMISSION, response_model=SccList, problems=PROBLEMS)
def list_sccs(cluster_id: ClusterId, q: Text = "", limit: Limit = 50, cursor: Cursor = None,
              who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """OpenShift's SecurityContextConstraints (security.openshift.io/v1), by name. An SCC is granted through its own `users`
    and `groups`, shown here, or through RBAC `use` on it, which `GET .../users/{name}/bindings` follows. On a cluster that is
    not OpenShift, `coverage` says `not-served` and the list is empty."""
    scoped(c, who, cluster_id, PERMISSION)
    reads = read_kinds(c, cluster_id, ("SecurityContextConstraints",))
    rows = [dict(i) for i in reads["SecurityContextConstraints"].items]
    return page(c, cluster_id, rows, q, limit, cursor, {"kind": "SecurityContextConstraints"}, reads)
