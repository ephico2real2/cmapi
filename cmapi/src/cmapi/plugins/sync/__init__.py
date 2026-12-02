"""The sync plugin, read side (story #15; docs/02, "Endpoint catalog": sync, "Read live + Git"): what the cluster's Argo CD
says of its delivery, and how one managed namespace on the cluster differs from Git.

GET /sync reads the Argo CD Application that cmapi reads for the cluster (integrations.yaml delivery.argocd): the root
Application, or one Application for each managed namespace when the name template holds {namespace}. Its fields are Argo CD's
own status (argo-cd v3.1.0 pkg/apis/application/v1alpha1/types.go: ApplicationStatus.sync, .health, .operationState,
.conditions, .resources, .reconciledAt). It is a signal for people, never proof: a request ends only on cmapi's own read of
the cluster (docs/02, "Delivery modes and the read that ends a request").

GET /namespaces/{ns}/drift is that same read, made now: the namespace's folder on Git's default branch against the live
cluster, every object read live from the API server and never from the watch cache (read_plan, core/plan_read.py; the Getter of
jobs/watch_sync.py), with the labels and annotations of every object compared, and the Namespace's keys compared in both
directions (MetadataKeys.drifted_keys, as GET .../namespaces/{ns} does).

The POST /webhooks/argocd receiver of the same plugin in docs/02 is not built here.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

from fastapi import Depends

from cmapi import __version__
from cmapi.core.clients.kube import BadResponse, ClusterUnreachable, KubeClient, KubeError
from cmapi.core.context import AppContext
from cmapi.core.db.repo import RequestRepo
from cmapi.core.docs import DocumentedRouter
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity
from cmapi.core.live_read import scoped
from cmapi.core.models import ClusterSync, NamespaceDrift
from cmapi.core.pipeline import metadata_of, namespace_doc
from cmapi.core.plan_read import Difference, Unreadable, read_plan
from cmapi.core.sync import application_name
from cmapi.routers import ClusterId, NamespaceName, ctx, require

router = DocumentedRouter("sync", prefix="/api/v1/clusters/{cluster_id}", version=__version__,
                          group="Namespaces and metadata",
                          description="How a cluster's delivery stands: the Argo CD Application that delivers it, and how one "
                                      "managed namespace on the cluster differs from its folder in Git, both read live.")

PERMISSION = "objects:read"
MESSAGE_MAX = 300
OUT_OF_SYNC_MAX = 100
ARGO_API = "/apis/argoproj.io/v1alpha1"


def _text(value: Any) -> str | None:
    return value[:MESSAGE_MAX] if isinstance(value, str) and value else None


def _application(namespace: str, name: str, app: Mapping[str, Any]) -> dict[str, Any]:
    """An Application's status as GET /sync shows it. A status of another shape reads as absent fields, never a 500."""
    st = app.get("status") if isinstance(app.get("status"), Mapping) else {}
    sync = st.get("sync") if isinstance(st.get("sync"), Mapping) else {}
    health = st.get("health") if isinstance(st.get("health"), Mapping) else {}
    op = st.get("operationState") if isinstance(st.get("operationState"), Mapping) else {}
    resources = [r for r in st.get("resources") or [] if isinstance(r, Mapping)] if isinstance(st.get("resources"), list) else []
    conditions = [{"type": str(c.get("type") or ""), "message": _text(c.get("message")) or ""}
                  for c in st.get("conditions") or [] if isinstance(c, Mapping)] if isinstance(st.get("conditions"), list) else []
    out_of_sync = [{"kind": str(r.get("kind") or ""), "namespace": r.get("namespace") or None, "name": str(r.get("name") or ""),
                    "status": str(r.get("status") or "Unknown"), "requiresPruning": r.get("requiresPruning") is True}
                   for r in resources if r.get("status") != "Synced" or r.get("requiresPruning") is True]
    return {"namespace": namespace, "name": name, "state": "found", "detail": None, "sync": _text(sync.get("status")),
            "revision": _text(sync.get("revision")), "health": _text(health.get("status")),
            "operationPhase": _text(op.get("phase")), "operationMessage": _text(op.get("message")),
            "reconciledAt": _text(st.get("reconciledAt")), "conditions": conditions, "resources": len(resources),
            "outOfSync": out_of_sync[:OUT_OF_SYNC_MAX]}


def _unread(namespace: str, name: str, state: str, detail: str) -> dict[str, Any]:
    return {"namespace": namespace, "name": name, "state": state, "detail": detail[:MESSAGE_MAX], "sync": None,
            "revision": None, "health": None, "operationPhase": None, "operationMessage": None, "reconciledAt": None,
            "conditions": [], "resources": None, "outOfSync": []}


def _refused(namespace: str, name: str, exc: Exception) -> dict[str, Any]:
    """What a read that failed for this Application says. A cluster that cannot be read at all is the caller's 503."""
    if isinstance(exc, KubeError) and exc.status == 403:
        return _unread(namespace, name, "forbidden", "the reader may not read argoproj.io applications: the baseline grants "
                                                     "get and list on them")
    if isinstance(exc, KubeError) and exc.status == 404:
        return _unread(namespace, name, "not-found", f"Application {namespace}/{name} does not exist")
    return _unread(namespace, name, "unreadable", str(exc))


def _root(client: KubeClient, namespace: str, name: str) -> dict[str, Any]:
    path = f"{ARGO_API}/namespaces/{namespace}/applications/{name}"
    try:
        app = client.get(path)
    except (KubeError, BadResponse) as exc:
        return _refused(namespace, name, exc)
    if app is None:
        return _unread(namespace, name, "not-found", f"Application {namespace}/{name} does not exist")
    return _application(namespace, name, app)


def _per_namespace(client: KubeClient, namespace: str, wanted: list[str]) -> list[dict[str, Any]]:
    """The Application of each managed namespace, from one paged list of the Argo CD namespace (a get for each would be one
    call per namespace)."""
    found: dict[str, Mapping[str, Any]] = {}
    token: str | None = None
    try:
        while True:
            out = client.list("Application", namespace=namespace, limit=500, continue_=token)
            for app in out["items"]:
                meta = app.get("metadata") if isinstance(app.get("metadata"), Mapping) else {}
                if isinstance(meta.get("name"), str):
                    found[meta["name"]] = app
            meta = out.get("metadata") if isinstance(out.get("metadata"), Mapping) else {}
            token = meta.get("continue") if isinstance(meta.get("continue"), str) and meta.get("continue") else None
            if token is None:
                break
    except (KubeError, BadResponse) as exc:
        return [_refused(namespace, name, exc) for name in wanted]
    return [_application(namespace, name, found[name]) if name in found
            else _unread(namespace, name, "not-found", f"Application {namespace}/{name} does not exist") for name in wanted]


@router.read("/sync", summary="Get how Argo CD delivers a cluster",
             returns="The cluster's delivery mode and the Argo CD Application or Applications that deliver it, each with its "
                     "sync status, health, last operation and the resources that are not in sync, read live.",
             permission=PERMISSION, response_model=ClusterSync,
             problems=["cluster-not-found", "environment-forbidden", "cluster-unreachable"])
def cluster_sync(cluster_id: ClusterId, who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """The Argo CD Application that cmapi reads for this cluster, read now through the cluster's reader: in `argocd` mode the
    one that cmapi waits on, in `gitops` mode with delivery.signal `argocd` the one whose status joins a request's notes. In
    `apply` mode, or `gitops` without that signal, no Application of cmapi's delivers the cluster: `state` is
    `not-applicable` and says why.

    The name comes from integrations.yaml `delivery.argocd.rootApplication`. A template with `{namespace}` names one
    Application for each namespace, so the answer has the Application of each managed namespace in the watch cache. Each
    Application is `found`, `not-found`, `forbidden` (the reader may not read it) or `unreadable`. This is Argo CD's view, a
    signal for people; `GET .../namespaces/{ns}/drift` is cmapi's own read of the cluster."""
    from cmapi.jobs.delivery import mode_of            # the jobs package imports the plugins' context: as ops/ does

    scoped(c, who, cluster_id, PERMISSION)
    mode, d = mode_of(c, cluster_id), c.delivery
    now = datetime.now(timezone.utc)
    out: dict[str, Any] = {"clusterId": cluster_id, "mode": mode, "state": "read", "detail": None, "applications": [],
                           "readAt": now}
    if mode == "apply":
        return {**out, "state": "not-applicable",
                "detail": f"delivery mode apply: the worker applies {cluster_id}'s folders, and no Argo CD Application does"}
    if mode == "gitops" and d.signal != "argocd":
        return {**out, "state": "not-applicable",
                "detail": f"delivery mode gitops with delivery.signal {d.signal}: cmapi reads no Argo CD Application"}
    cache = c.registry.cache(cluster_id)                 # 503 cluster-unreachable when the cluster is not connected
    template, ns = d.argocd_root_application, d.argocd_namespace
    try:
        if application_name(template, cluster_id, "a") == application_name(template, cluster_id, "b"):
            out["applications"] = [_root(cache.client, ns, application_name(template, cluster_id, ""))]
        else:
            managed = sorted(o["metadata"]["name"] for o in cache.all("Namespace")
                             if (o["metadata"].get("labels") or {}).get("cmapi.net/managed") == "true")
            out["applications"] = _per_namespace(cache.client, ns, [application_name(template, cluster_id, m) for m in managed])
    except ClusterUnreachable as exc:
        raise Problem(503, "cluster-unreachable", f"Cannot read the Argo CD Applications of {cluster_id}: {str(exc)[:200]}",
                      extra={"retryAfter": 30}) from exc
    return out


@router.read("/namespaces/{ns}/drift", summary="Get how a namespace on the cluster differs from Git",
             returns="How the live namespace and its objects differ from its folder on Git's default branch: each difference, "
                     "each Namespace key that differs, and the open request that holds the namespace.",
             permission=PERMISSION, response_model=NamespaceDrift,
             problems=["cluster-not-found", "environment-forbidden", "object-not-found", "git-unavailable",
                       "folder-not-utf8", "folder-not-yaml", "cluster-unreachable"])
def namespace_drift(cluster_id: ClusterId, ns: NamespaceName, who: Identity = Depends(require(PERMISSION)),
                    c: AppContext = Depends(ctx)) -> dict:
    """The namespace's folder on Git's default branch against the cluster, read now, object by object, live from the API server
    and never from the watch cache: the read that ends a request (read_plan), with the labels and annotations of every object.
    Each `differences` entry names the object, the field, Git's value and the live one. A namespace that Git no longer holds
    and that the cluster still has, labelled `cmapi.net/managed`, is one difference, a removal.

    `driftedKeys` compares the Namespace's governed, extra and operator-only keys in both directions, as `sync` of
    `GET .../namespaces/{ns}` does, so a key that someone added on the cluster shows too. The keys that only the cluster writes
    (liveOnlyKeys of metadata-keys.yaml) are left out. `state` is `pending` while a request holds the namespace, since a
    difference may then be its change on the way; else `drift` or `in-sync`. 404 `object-not-found` when neither Git nor the
    cluster has the namespace as cmapi's."""
    from cmapi.jobs.watch_sync import _live, _rules     # read_plan's Getter and rules: as core/rebuild.py and ops/ take them

    st = scoped(c, who, cluster_id, PERMISSION)
    files, sha = c.pipeline.read_folder(cluster_id, ns)
    client = c.registry.cache(cluster_id).client         # 503 cluster-unreachable when the cluster is not connected
    get = _live(client)
    try:
        try:
            live_ns = get("Namespace", None, ns)
        except Unreadable:
            live_ns = None                               # read_plan reads it again and names it as a difference
        found = read_plan(get, ns, files, None, child_metadata=True, **_rules(c))
    except ClusterUnreachable as exc:
        raise Problem(503, "cluster-unreachable", f"Cannot read {ns} on {cluster_id}: {str(exc)[:200]}",
                      extra={"retryAfter": 30}) from exc
    managed_live = live_ns is not None and ((live_ns.get("metadata") or {}).get("labels") or {}).get("cmapi.net/managed") == "true"
    differences = [d.view() for d in found.differences]
    if not files:
        if not managed_live:
            raise Problem(404, "object-not-found", f"{ns} is not in Git and not a namespace that cmapi manages on {cluster_id}")
        differences = [Difference(f"Namespace/{ns}", "", None, "present", removal=True).view()]
    git_doc = namespace_doc(files)
    drifted: list[dict[str, Any]] = []
    if git_doc is not None and live_ns is not None:
        drifted = c.cfg.metadata.drifted_keys(metadata_of(git_doc), metadata_of(live_ns))
    with c.db.session() as s:
        holder = RequestRepo(s).open_holders(cluster_id).get(ns)
    state = "pending" if holder else "drift" if differences or drifted else "in-sync"
    return {"clusterId": st.cluster_id, "namespace": ns, "state": state, "openRequest": holder,
            "compared": found.compared if files else f"{ns} has no folder in Git", "differences": [
                {"object": d["object"], "field": d["field"], "git": d["plan"], "live": d["live"], "removal": d["removal"]}
                for d in differences],
            "driftedKeys": drifted, "gitCommit": sha, "readAt": datetime.now(timezone.utc)}
