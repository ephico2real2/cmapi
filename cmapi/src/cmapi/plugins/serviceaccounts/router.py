"""Routes of the ServiceAccount plugins (story #23; docs/02, Endpoint catalog):

    serviceaccounts   GET, POST .../namespaces/{ns}/serviceaccounts; GET, DELETE .../serviceaccounts/{sa}
    sa-grants         GET, POST .../serviceaccounts/{sa}/grants; DELETE .../grants/{grant}
    scc-grants        GET, POST .../serviceaccounts/{sa}/scc; DELETE .../scc/{scc}
    metadata          GET, PATCH, PUT .../serviceaccounts/{sa}/metadata

Reads are live, through the cluster's reader, beside what Git holds; each write is a change request on the namespace's
folder, approved by the rules and delivered by a bot PR (core/access_plan.py). Each plugin is its own name in plugins.yaml.
"""
from __future__ import annotations

from typing import Annotated, Any, Callable

from fastapi import Depends, Path, Response
from fastapi.responses import JSONResponse

from cmapi import __version__
from cmapi.core.access import PLATFORM_SERVICE_ACCOUNTS, SCC_ROLE_PREFIX, AccessFolder, is_managed, is_scc_binding, names_subject, sole_subject
from cmapi.core import access_plan as edits
from cmapi.core.access_plan import (GRANT_PERMISSION, METADATA, SA_GRANTS, SA_PERMISSION, SCC_GRANTS, SERVICEACCOUNTS,
                                    plan_access)
from cmapi.core.clients.kube import BadResponse, ClusterUnreachable, KubeError
from cmapi.core.context import AppContext
from cmapi.core.docs import DocumentedRouter
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity
from cmapi.core.models import (ChangeRequest, GrantCreate, GrantList, PlanView, SccGrantCreate, SccGrantList,
                               ServiceAccountCreate, ServiceAccountList, ServiceAccountMetadataPatch, ServiceAccountMetadataPut,
                               ServiceAccountMetadataView, ServiceAccountView)
from cmapi.core.pipeline import folder_etag, namespace_doc, require_if_match
from cmapi.core.rejections import refusals
from cmapi.plugins.namespaces.reads import require_read
from cmapi.plugins.namespaces.router import NAMESPACE_ETAG_HEADER, ON_BEHALF_PROBLEMS, WRITE_PROBLEMS, _idem, _replay, _submit
from cmapi.routers import ClusterId, DryRun, NamespaceName, ctx, delete_idempotency_key, idempotency_key, if_match, require

PREFIX = "/api/v1/clusters/{cluster_id}"
GROUP = "Access"
serviceaccounts = DocumentedRouter(SERVICEACCOUNTS, prefix=PREFIX, version=__version__, group=GROUP,
                                   description="The ServiceAccounts of a namespace: read them live, and create or delete one. "
                                               "Each write returns a change request and becomes a pull request after approval.")
grants = DocumentedRouter(SA_GRANTS, prefix=PREFIX, version=__version__, group=GROUP,
                          description="A ServiceAccount's roles in its namespace: a Role of the namespace or an allowlisted "
                                      "ClusterRole, granted by a RoleBinding whose one subject is the ServiceAccount.")
scc_grants = DocumentedRouter(SCC_GRANTS, prefix=PREFIX, version=__version__, group=GROUP,
                       description="A ServiceAccount's SCCs: a RoleBinding to the cluster's system:openshift:scc:<name> "
                                   "ClusterRole for an allowlisted SCC. cmapi never creates or changes an SCC.")
metadata = DocumentedRouter(METADATA, prefix=PREFIX, version=__version__, group="Namespaces and metadata",
                            description="Read labels and annotations on namespaces and ServiceAccounts, compare their "
                                        "cluster and Git values, and update them through a change request.")

ServiceAccountName = Annotated[str, Path(description="The ServiceAccount's name in that namespace.",
                                         examples=["payments-deployer"])]
GrantName = Annotated[str, Path(description="The grant's RoleBinding, as `name` of `GET .../grants` gives it.",
                                examples=["payments-deployer-edit"])]
SccName = Annotated[str, Path(description="The SCC of the grant, as `scc` of `GET .../scc` gives it.", examples=["anyuid"])]

READ_PROBLEMS = ["cluster-not-found", "environment-forbidden", "object-not-found", "git-unavailable", "folder-not-utf8",
                 "folder-not-yaml", "cluster-unreachable"]
# Every write: the shared ones of a namespace write, the namespace or ServiceAccount of the path, the files it renders.
ACCESS_WRITE = [*WRITE_PROBLEMS, "object-not-found", "no-change", "policy-violation", "validator-unavailable", "validator-busy"]
PRECONDITION = ["precondition-required", "precondition-failed"]
# The action of a request that takes a ServiceAccount or a grant out of the folder. Not "delete": in the lifecycle a delete is a
# namespace's, whose whole folder goes and whose namespace waits for a prune (jobs/pr_checks.py, merge.py, watch_sync.py). This
# one keeps the folder and the namespace, so it is delivered as a change: applied, the removed objects pruned, and read back
# absent (plan_read.removed_objects). The approval rules count it as a change (approvals.action_kind).
REMOVE = "remove"


# ---------------------------------------------------------------------------------------------------- reads


def _read(c: AppContext, who: Identity, cluster_id: str, ns: str) -> tuple[dict[str, str], AccessFolder]:
    """The namespace's folder in Git and its access objects, after objects:read where the cluster is (require_read, the
    namespace reads' rule): a cluster with no clusters.yaml entry is in no environment, so only a role that no environment
    limits reads it. Before, such a cluster skipped the check, and a role limited to dev read its access (#923)."""
    require_read(c, who, cluster_id)
    files, _ = c.pipeline.read_folder(cluster_id, ns)
    return files, AccessFolder.read(files, ns)


def _live(c: AppContext, cluster_id: str, kind: str, ns: str) -> list[dict[str, Any]]:
    """Every object of one kind in the namespace, listed live through the reader (list is the reader's grant on
    ServiceAccounts and RoleBindings; it gets neither, #748). A cluster that cannot be read is 503, never an empty list."""
    try:
        return list(c.registry.cache(cluster_id).client.list(kind, namespace=ns)["items"])
    except (ClusterUnreachable, KubeError, BadResponse) as exc:
        raise Problem(503, "cluster-unreachable", f"Cannot list the {kind}s of {ns} on {cluster_id}: {str(exc)[:200]}",
                      extra={"retryAfter": 30}) from exc


def _name(doc: dict[str, Any]) -> str:
    return str((doc.get("metadata") or {}).get("name") or "")


def _sa_view(cluster_id: str, ns: str, name: str, live: dict[str, Any] | None, git: dict[str, Any] | None, etag: str,
             folder_: AccessFolder, live_bindings: list[dict[str, Any]]) -> dict[str, Any]:
    meta = (live or {}).get("metadata") or {}
    gmeta = (git or {}).get("metadata") or {}
    managed = git is not None and is_managed(git)
    by = "cmapi" if managed else "platform" if name in PLATFORM_SERVICE_ACCOUNTS else "other"
    return {"clusterId": cluster_id, "namespace": ns, "name": name, "managed": managed, "managedBy": by,
            "onCluster": live is not None, "labels": dict(meta.get("labels") or {}),
            "annotations": dict(meta.get("annotations") or {}),
            "git": {"labels": dict(gmeta.get("labels") or {}), "annotations": dict(gmeta.get("annotations") or {})}
            if git is not None else None,
            "grants": _grant_items(_rows(folder_, live_bindings, ns, name, of_scc=False)),
            "sccs": _scc_items(_rows(folder_, live_bindings, ns, name, of_scc=True)), "etag": etag}


def _service_accounts(c: AppContext, who: Identity, cluster_id: str, ns: str
                      ) -> tuple[dict[str, str], AccessFolder, dict[str, dict[str, Any]]]:
    files, folder_ = _read(c, who, cluster_id, ns)
    if namespace_doc(files) is None:
        # Only a namespace that cmapi manages, as the writes take it (plan_access). The reader lists ServiceAccounts and
        # RoleBindings in every namespace of the cluster: without this, objects:read in the cluster's environment read the
        # access of kube-system, of the platform's namespaces and of other tenants' through it.
        raise Problem(404, "object-not-found", f"{ns} is not managed on {cluster_id}")
    live = {_name(o): o for o in _live(c, cluster_id, "ServiceAccount", ns)}
    return files, folder_, live


def _one(c: AppContext, who: Identity, cluster_id: str, ns: str, sa: str
         ) -> tuple[dict[str, str], AccessFolder, dict[str, Any] | None, dict[str, Any] | None]:
    files, folder_, live = _service_accounts(c, who, cluster_id, ns)
    git = folder_.service_account(sa)
    if git is None and sa not in live:
        raise Problem(404, "object-not-found", f"{sa} is not a ServiceAccount of {ns} on {cluster_id} or in Git")
    return files, folder_, live.get(sa), git


@serviceaccounts.read("/namespaces/{ns}/serviceaccounts", summary="List a namespace's ServiceAccounts",
                      returns="Each ServiceAccount of the namespace, live and in Git, with the namespace's ETag.",
                      permission="objects:read", response_model=ServiceAccountList, problems=READ_PROBLEMS)
def list_serviceaccounts(cluster_id: ClusterId, ns: NamespaceName, who: Identity = Depends(require("objects:read")),
                         c: AppContext = Depends(ctx)) -> dict:
    """The ServiceAccounts of the namespace: each one the cluster has, listed live through the reader, and each one that Git
    holds and the cluster does not have yet. `managed` says which cmapi manages: only those can be granted, changed or
    deleted here. A ServiceAccount that the platform makes (default, builder, deployer) is listed and is not managed.

    Each item carries its `grants` and `sccs`, as `GET .../grants` and `GET .../scc` give them, from one list of the
    namespace's RoleBindings, so a page shows the namespace's access with this one call (the owner's decision D1 on the
    portal's mockup, 2026-12-02)."""
    files, folder_, live = _service_accounts(c, who, cluster_id, ns)
    etag = folder_etag(files)
    bindings = _live(c, cluster_id, "RoleBinding", ns)          # one list for every item's grants (the portal's one call)
    names = sorted(set(live) | {_name(d) for d in folder_.service_accounts})
    return {"clusterId": cluster_id,
            "items": [_sa_view(cluster_id, ns, n, live.get(n), folder_.service_account(n), etag, folder_, bindings)
                      for n in names]}


@serviceaccounts.read("/namespaces/{ns}/serviceaccounts/{sa}", summary="Get a ServiceAccount and its namespace's ETag",
                      returns="The ServiceAccount, live and in Git, with the ETag that a delete or a change of its "
                              "metadata sends in If-Match.",
                      permission="objects:read", response_model=ServiceAccountView, problems=READ_PROBLEMS,
                      responses={"200": {"headers": NAMESPACE_ETAG_HEADER}})
def get_serviceaccount(cluster_id: ClusterId, ns: NamespaceName, sa: ServiceAccountName, response: Response,
                       who: Identity = Depends(require("objects:read")), c: AppContext = Depends(ctx)) -> dict:
    """The ServiceAccount as the cluster has it (`labels`, `annotations`, read live) and as Git holds it (`git`). `etag` is
    the namespace's: a ServiceAccount is a file of the namespace's folder. The `ETag` header has the same value."""
    files, folder_, live, git = _one(c, who, cluster_id, ns, sa)
    view = _sa_view(cluster_id, ns, sa, live, git, folder_etag(files), folder_, _live(c, cluster_id, "RoleBinding", ns))
    response.headers["ETag"] = f'"{view["etag"]}"'
    return view


def _rows(folder_: AccessFolder, live_bindings: list[dict[str, Any]], ns: str, sa: str, *, of_scc: bool) -> list[dict]:
    """The RoleBindings of the namespace that name the ServiceAccount, live or in Git: the SCC grants or the others. One row
    for each binding and the role it binds: a binding that the cluster holds with another role than Git does (deleted and
    made again by hand, since roleRef cannot change) is two rows, so `onCluster` is never said of a role the cluster lacks."""
    def by_grant(bindings: list[dict[str, Any]]) -> dict[tuple[str, str, str], dict[str, Any]]:
        return {(_name(b), str(ref.get("kind")), str(ref.get("name"))): b for b in bindings
                if names_subject(b, sa, ns) and is_scc_binding(b) == of_scc for ref in [b.get("roleRef") or {}]}

    live, git = by_grant(live_bindings), by_grant(folder_.bindings)
    rows = []
    for key in sorted(set(live) | set(git)):
        doc = git.get(key) or live[key]
        rows.append({"name": key[0], "ref": doc.get("roleRef") or {}, "onCluster": key in live, "inGit": key in git,
                     "managed": key in git and is_managed(git[key]) and sole_subject(git[key], ns) == sa})
    return rows


def _grant_items(rows: list[dict]) -> list[dict]:
    return [{"name": r["name"], "kind": r["ref"].get("kind"), "role": r["ref"].get("name"), "managed": r["managed"],
             "onCluster": r["onCluster"], "inGit": r["inGit"]} for r in rows if r["ref"].get("kind") in ("Role", "ClusterRole")]


def _scc_items(rows: list[dict]) -> list[dict]:
    return [{"name": r["name"], "scc": str(r["ref"].get("name")).removeprefix(SCC_ROLE_PREFIX), "managed": r["managed"],
             "onCluster": r["onCluster"], "inGit": r["inGit"]} for r in rows]


def _bindings(c: AppContext, who: Identity, cluster_id: str, ns: str, sa: str, *, of_scc: bool) -> tuple[str, list[dict]]:
    files, folder_, _, _ = _one(c, who, cluster_id, ns, sa)
    return folder_etag(files), _rows(folder_, _live(c, cluster_id, "RoleBinding", ns), ns, sa, of_scc=of_scc)


@grants.read("/namespaces/{ns}/serviceaccounts/{sa}/grants", summary="List a ServiceAccount's role grants",
             returns="Each RoleBinding of the namespace that gives the ServiceAccount a role, live and in Git.",
             permission="objects:read", response_model=GrantList, problems=READ_PROBLEMS)
def list_grants(cluster_id: ClusterId, ns: NamespaceName, sa: ServiceAccountName, who: Identity = Depends(require("objects:read")),
                c: AppContext = Depends(ctx)) -> dict:
    """The RoleBindings of the namespace that name the ServiceAccount as a subject, other than its SCC grants (`GET .../scc`),
    listed live through the reader and from Git. `managed` marks the grants that cmapi wrote: only those are removed through
    `DELETE .../grants/{grant}`. A ClusterRoleBinding is not read here."""
    etag, rows = _bindings(c, who, cluster_id, ns, sa, of_scc=False)
    items = _grant_items(rows)
    return {"clusterId": cluster_id, "namespace": ns, "serviceAccount": sa, "items": items, "etag": etag}


@scc_grants.read("/namespaces/{ns}/serviceaccounts/{sa}/scc", summary="List a ServiceAccount's SCC grants",
          returns="Each RoleBinding of the namespace that gives the ServiceAccount an SCC, live and in Git.",
          permission="objects:read", response_model=SccGrantList, problems=READ_PROBLEMS)
def list_scc_grants(cluster_id: ClusterId, ns: NamespaceName, sa: ServiceAccountName,
                    who: Identity = Depends(require("objects:read")), c: AppContext = Depends(ctx)) -> dict:
    """The RoleBindings of the namespace that bind a system:openshift:scc:<name> ClusterRole to the ServiceAccount, listed live
    and from Git. `managed` marks the ones that cmapi wrote: only those are removed through `DELETE .../scc/{scc}`."""
    etag, rows = _bindings(c, who, cluster_id, ns, sa, of_scc=True)
    items = _scc_items(rows)
    return {"clusterId": cluster_id, "namespace": ns, "serviceAccount": sa, "items": items, "etag": etag}


_OWNERS = {"system": "system", "operatorOnly": "operator", "governed": "governed", "team": "team", "reserved": "reserved",
           "disallowed": "disallowed"}


@metadata.read("/namespaces/{ns}/serviceaccounts/{sa}/metadata", summary="Get a ServiceAccount's labels and annotations",
               returns="Each key of the ServiceAccount with its value and its class, and the namespace's ETag.",
               permission="objects:read", response_model=ServiceAccountMetadataView, problems=READ_PROBLEMS,
               responses={"200": {"headers": NAMESPACE_ETAG_HEADER}})
def get_serviceaccount_metadata(cluster_id: ClusterId, ns: NamespaceName, sa: ServiceAccountName, response: Response,
                                who: Identity = Depends(require("objects:read")), c: AppContext = Depends(ctx)) -> dict:
    """Every key that Git holds on the ServiceAccount with its class (`owner`), and every key the live ServiceAccount carries
    that Git does not hold, as `unmanaged` (docs/02, "Endpoints" of Labels and annotations). `etag` is the namespace's, for
    `If-Match` on `PATCH` or `PUT`; the `ETag` header has the same value."""
    files, _, live, git = _one(c, who, cluster_id, ns, sa)
    keys = c.cfg.metadata
    out: dict[str, Any] = {"clusterId": cluster_id, "namespace": ns, "serviceAccount": sa, "etag": folder_etag(files)}
    for field_, kind in (("labels", "label"), ("annotations", "annotation")):
        held = dict(((git or {}).get("metadata") or {}).get(field_) or {})
        seen = dict(((live or {}).get("metadata") or {}).get(field_) or {})
        states = {k: {"value": v, "owner": _OWNERS[keys.classify(k, kind)]} for k, v in held.items()}
        states.update({k: {"value": v, "owner": "unmanaged"} for k, v in seen.items() if k not in held})
        out[field_] = dict(sorted(states.items()))
    response.headers["ETag"] = f'"{out["etag"]}"'
    return out


# ---------------------------------------------------------------------------------------------------- writes


def _write(c: AppContext, who: Identity, cluster_id: str, ns: str, raw: dict[str, Any], edit: Callable, *, plugin: str,
           action: str, permission: str, key: str | None, dry_run: bool, audit: str, target: str,
           justification: str | None = None, etag: str | None = None, precondition: str | None = None):
    """The one path of every write here, as the namespace writes take it: the Idempotency-Key (a replay checks the route's
    `permission` in the request's environment, as the plan checks a first call's, #923; and a replay of a write that needs
    If-Match still needs it, #495), the plan, the dry run, and the submit with its audit event."""
    key = _idem(key, dry_run)
    replay = _replay(c, who, key, raw, permission)
    if replay:
        if precondition:
            require_if_match(etag, precondition)
        return replay
    with refusals(c, who, cluster_id, ns, action, dry_run=dry_run, plugin=plugin):
        plan = plan_access(c.pipeline, who, cluster_id, ns, edit, plugin=plugin, action=action, permission=permission,
                           body=raw, if_match=etag, precondition=precondition)
    if dry_run:
        return JSONResponse(PlanView.model_validate(plan.view()).model_dump(by_alias=True), status_code=200)
    return _submit(c, who, plan, key, raw, justification, audit=(audit, target[:255]))


def _raw(body: Any, cluster_id: str, ns: str, route: str, **path: str) -> dict[str, Any]:
    """The body as the fingerprint of its Idempotency-Key holds it: with the cluster, the namespace, the path and the route,
    so one key sent to two routes or two objects is two requests, never a replay."""
    out = body.model_dump(by_alias=True, exclude_none=True) if body is not None else {}
    return {**out, "clusterId": cluster_id, "namespace": ns, "route": route, **path}


@serviceaccounts.write("/namespaces/{ns}/serviceaccounts", summary="Create a ServiceAccount", permission=SA_PERMISSION,
                       response_model=ChangeRequest, dry_run_model=PlanView,
                       problems=ACCESS_WRITE + ON_BEHALF_PROBLEMS + ["reserved-serviceaccount", "serviceaccount-exists",
                                                                     "serviceaccount-exists-unmanaged"])
def create_serviceaccount(cluster_id: ClusterId, ns: NamespaceName, body: ServiceAccountCreate, dry_run: DryRun = False,
                          key: str | None = Depends(idempotency_key), who: Identity = Depends(require(SA_PERMISSION)),
                          c: AppContext = Depends(ctx)):
    """Plans a ServiceAccount in serviceaccounts.yaml of a namespace that cmapi manages, and submits a change request; the bot
    opens a pull request once it is approved. Its labels and annotations follow the rules of a namespace's (docs/02, "Labels
    and annotations"): the governed required keys must be present, and cmapi fills in each key it derives. A name that the
    cluster already has outside cmapi is 409 `serviceaccount-exists-unmanaged`. It takes no If-Match: it adds an object, and
    one that Git holds is 409 `serviceaccount-exists`. `dryRun=true` answers 200 with the plan."""
    raw = _raw(body, cluster_id, ns, "serviceaccounts")
    return _write(c, who, cluster_id, ns, raw, edits.create_service_account(body.name, body.labels, body.annotations),
                  plugin=SERVICEACCOUNTS, action="create", permission=SA_PERMISSION, key=key, dry_run=dry_run,
                  audit="serviceaccount.create", target=f"{cluster_id}/{ns}/{body.name}", justification=body.justification)


@serviceaccounts.write("/namespaces/{ns}/serviceaccounts/{sa}", summary="Delete a ServiceAccount", method="DELETE",
                       permission=SA_PERMISSION, response_model=ChangeRequest, dry_run_model=PlanView,
                       problems=ACCESS_WRITE + PRECONDITION)
def delete_serviceaccount(cluster_id: ClusterId, ns: NamespaceName, sa: ServiceAccountName, dry_run: DryRun = False,
                          key: str | None = Depends(delete_idempotency_key), etag: str | None = Depends(if_match),
                          who: Identity = Depends(require(SA_PERMISSION)), c: AppContext = Depends(ctx)):
    """Opens a request that removes the ServiceAccount from Git and, with it, every grant that cmapi wrote for it: a grant
    left behind would give its role to a ServiceAccount of the same name made later. A RoleBinding written by hand that also
    names it is kept, and the plan says so (`binding-kept`). Only a ServiceAccount that cmapi manages is deleted here. Needs
    If-Match with the namespace's ETag. `dryRun=true` answers 200 with the plan."""
    raw = _raw(None, cluster_id, ns, "serviceaccounts:delete", serviceAccount=sa)
    return _write(c, who, cluster_id, ns, raw, edits.delete_service_account(sa), plugin=SERVICEACCOUNTS, action=REMOVE,
                  permission=SA_PERMISSION, key=key, dry_run=dry_run, audit="serviceaccount.delete",
                  target=f"{cluster_id}/{ns}/{sa}", etag=etag, precondition="delete")


@grants.write("/namespaces/{ns}/serviceaccounts/{sa}/grants", summary="Grant a ServiceAccount a role", permission=GRANT_PERMISSION,
              response_model=ChangeRequest, dry_run_model=PlanView,
              problems=ACCESS_WRITE + ON_BEHALF_PROBLEMS + ["grant-exists"])
def create_grant(cluster_id: ClusterId, ns: NamespaceName, sa: ServiceAccountName, body: GrantCreate,
                       dry_run: DryRun = False, key: str | None = Depends(idempotency_key),
                       who: Identity = Depends(require(GRANT_PERMISSION)), c: AppContext = Depends(ctx)):
    """Plans a RoleBinding in rolebindings.yaml that gives the ServiceAccount a role in its namespace, and submits a change
    request. **Scope:** a RoleBinding in the ServiceAccount's own namespace, never a ClusterRoleBinding, whatever the kind of
    the role (the owner, 2026-12-02).

    `kind` ClusterRole takes a ClusterRole that the environment's allowlist names (access.yaml; by default view, edit and
    admin), `kind` Role a Role of the namespace. Off the allowlist the answer is 422 `policy-violation` with the error
    `not_allowlisted`, whose detail names the allowed ClusterRoles; cluster-admin is never on it. The role is read live: one
    that would let the ServiceAccount write RBAC objects, escalate or bind a role, impersonate a user or a group, or use an
    SCC is refused (`role_unsafe`), except the allowlisted ClusterRole admin, whose Role and RoleBinding writes are what it is
    (the owner's decision of 2026-12-02); a role not on the cluster is `role_not_found`. The shipped rules add one approver of
    approver-platform for an admin grant.

    The subject is always this ServiceAccount, in this namespace: the body has no subject, so a grant to a user, a group or a
    ServiceAccount of another namespace cannot be sent (422 `validation-failed`). The approval rules read the facts
    `clusterRoles` (the ClusterRole, or empty for a Role), `roleKind` and `serviceAccount`. `dryRun=true` answers 200."""
    raw = _raw(body, cluster_id, ns, "grants", serviceAccount=sa)
    return _write(c, who, cluster_id, ns, raw, edits.create_grant(sa, body.kind, body.name), plugin=SA_GRANTS, action="create",
                  permission=GRANT_PERMISSION, key=key, dry_run=dry_run, audit="grant.create",
                  target=f"{cluster_id}/{ns}/{sa}/{body.kind}/{body.name}", justification=body.justification)


@grants.write("/namespaces/{ns}/serviceaccounts/{sa}/grants/{grant}", summary="Remove a ServiceAccount's role grant",
              method="DELETE", permission=GRANT_PERMISSION, response_model=ChangeRequest, dry_run_model=PlanView,
              problems=ACCESS_WRITE + PRECONDITION)
def delete_grant(cluster_id: ClusterId, ns: NamespaceName, sa: ServiceAccountName, grant: GrantName,
                       dry_run: DryRun = False, key: str | None = Depends(delete_idempotency_key),
                       etag: str | None = Depends(if_match), who: Identity = Depends(require(GRANT_PERMISSION)),
                       c: AppContext = Depends(ctx)):
    """Opens a request that removes a grant that cmapi wrote for the ServiceAccount (`managed` in `GET .../grants`). Needs
    If-Match with the namespace's ETag. `dryRun=true` answers 200 with the plan."""
    raw = _raw(None, cluster_id, ns, "grants:delete", serviceAccount=sa, grant=grant)
    return _write(c, who, cluster_id, ns, raw, edits.delete_grant(sa, grant), plugin=SA_GRANTS, action=REMOVE,
                  permission=GRANT_PERMISSION, key=key, dry_run=dry_run, audit="grant.delete",
                  target=f"{cluster_id}/{ns}/{sa}/{grant}", etag=etag, precondition="delete")


@scc_grants.write("/namespaces/{ns}/serviceaccounts/{sa}/scc", summary="Grant a ServiceAccount an SCC", permission=GRANT_PERMISSION,
           response_model=ChangeRequest, dry_run_model=PlanView, problems=ACCESS_WRITE + ON_BEHALF_PROBLEMS + ["grant-exists"])
def create_scc_grant(cluster_id: ClusterId, ns: NamespaceName, sa: ServiceAccountName, body: SccGrantCreate,
                           dry_run: DryRun = False, key: str | None = Depends(idempotency_key),
                           who: Identity = Depends(require(GRANT_PERMISSION)), c: AppContext = Depends(ctx)):
    """Plans a RoleBinding in rolebindings.yaml to the ClusterRole system:openshift:scc:<scc>, which lets the ServiceAccount
    use the SCC in its namespace, and submits a change request. The SCC must be on the environment's allowlist (access.yaml
    sccs; by default nonroot-v2 and anyuid; 422 `policy-violation`, `not_allowlisted`, whose detail names the allowed SCCs),
    and its ClusterRole must be on the cluster and grant only `use` on that SCC (`scc_role_unusable`). cmapi never creates or changes an SCC, and never writes its users or groups. The
    approval rules read the fact `scc`; the shipped rules add approver-platform for anyuid. `dryRun=true` answers 200."""
    raw = _raw(body, cluster_id, ns, "scc", serviceAccount=sa)
    return _write(c, who, cluster_id, ns, raw, edits.create_scc_grant(sa, body.scc), plugin=SCC_GRANTS, action="create",
                  permission=GRANT_PERMISSION, key=key, dry_run=dry_run, audit="scc-grant.create",
                  target=f"{cluster_id}/{ns}/{sa}/scc/{body.scc}", justification=body.justification)


@scc_grants.write("/namespaces/{ns}/serviceaccounts/{sa}/scc/{scc}", summary="Remove a ServiceAccount's SCC grant",
           method="DELETE", permission=GRANT_PERMISSION, response_model=ChangeRequest, dry_run_model=PlanView,
           problems=ACCESS_WRITE + PRECONDITION)
def delete_scc_grant(cluster_id: ClusterId, ns: NamespaceName, sa: ServiceAccountName, scc: SccName,
                           dry_run: DryRun = False, key: str | None = Depends(delete_idempotency_key),
                           etag: str | None = Depends(if_match), who: Identity = Depends(require(GRANT_PERMISSION)),
                           c: AppContext = Depends(ctx)):
    """Opens a request that removes an SCC grant that cmapi wrote for the ServiceAccount. Needs If-Match with the namespace's
    ETag. `dryRun=true` answers 200 with the plan."""
    raw = _raw(None, cluster_id, ns, "scc:delete", serviceAccount=sa, scc=scc)
    return _write(c, who, cluster_id, ns, raw, edits.delete_scc_grant(sa, scc), plugin=SCC_GRANTS, action=REMOVE,
                  permission=GRANT_PERMISSION, key=key, dry_run=dry_run, audit="scc-grant.delete",
                  target=f"{cluster_id}/{ns}/{sa}/scc/{scc}", etag=etag, precondition="delete")


def _metadata_write(c: AppContext, who: Identity, cluster_id: str, ns: str, sa: str, body: Any, *, replace_all: bool,
                    key: str | None, etag: str | None, dry_run: bool):
    raw = _raw(body, cluster_id, ns, "metadata:put" if replace_all else "metadata:patch", serviceAccount=sa)
    for field_ in ("labels", "annotations"):
        if getattr(body, field_) is not None:
            raw[field_] = getattr(body, field_)      # exclude_none drops a null of the merge patch, which removes a key
    action = "update" if replace_all else "patch"
    edit = edits.change_metadata(sa, body.labels or {}, body.annotations or {}, replace_all=replace_all)
    return _write(c, who, cluster_id, ns, raw, edit,
                  plugin=METADATA, action=action, permission=SA_PERMISSION, key=key, dry_run=dry_run,
                  audit=f"serviceaccount-metadata.{action}", target=f"{cluster_id}/{ns}/{sa}",
                  justification=body.justification, etag=etag, precondition="change")


@metadata.write("/namespaces/{ns}/serviceaccounts/{sa}/metadata", summary="Change a ServiceAccount's labels and annotations",
                method="PATCH", permission=SA_PERMISSION, response_model=ChangeRequest, dry_run_model=PlanView,
                problems=ACCESS_WRITE + ON_BEHALF_PROBLEMS + PRECONDITION)
def patch_serviceaccount_metadata(cluster_id: ClusterId, ns: NamespaceName, sa: ServiceAccountName,
                                  body: ServiceAccountMetadataPatch, dry_run: DryRun = False,
                                  key: str | None = Depends(idempotency_key), etag: str | None = Depends(if_match),
                                  who: Identity = Depends(require(SA_PERMISSION)), c: AppContext = Depends(ctx)):
    """A JSON merge patch (RFC 7396) of the ServiceAccount's labels and annotations: a value sets a key, `null` removes it,
    and a key left out keeps its value. Each key it sets or removes is checked as on a change of a namespace: a system or
    reserved key is refused (422 `policy-violation`), an operator-only key needs `namespaces:protect` (403 `forbidden`).
    `metadataDiff` of the dry run lists each effective change. Needs If-Match with the namespace's ETag. The approval rules
    read `keyClasses` and `sensitiveKeyChanged`, as for a namespace's keys."""
    return _metadata_write(c, who, cluster_id, ns, sa, body, replace_all=False, key=key, etag=etag, dry_run=dry_run)


@metadata.write("/namespaces/{ns}/serviceaccounts/{sa}/metadata", summary="Replace a ServiceAccount's labels and annotations",
                method="PUT", permission=SA_PERMISSION, response_model=ChangeRequest, dry_run_model=PlanView,
                problems=ACCESS_WRITE + ON_BEHALF_PROBLEMS + PRECONDITION)
def replace_serviceaccount_metadata(cluster_id: ClusterId, ns: NamespaceName, sa: ServiceAccountName,
                                    body: ServiceAccountMetadataPut, dry_run: DryRun = False,
                                    key: str | None = Depends(idempotency_key), etag: str | None = Depends(if_match),
                                    who: Identity = Depends(require(SA_PERMISSION)), c: AppContext = Depends(ctx)):
    """Replaces the governed and team keys of the ServiceAccount: each one that Git holds and the body leaves out is removed,
    and each one it sends is set. System keys stay, and so does every other key the body does not name, an operator-only
    or reserved one too (docs/02, MetadataPut). Checked as `PATCH` is. Needs If-Match with the namespace's ETag."""
    return _metadata_write(c, who, cluster_id, ns, sa, body, replace_all=True, key=key, etag=etag, dry_run=dry_run)
