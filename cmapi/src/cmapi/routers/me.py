"""Caller identity, namespace metadata rules, and cluster import diagnostics, including on-demand credential probes."""
from __future__ import annotations

import functools
import json
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, Request, Response

from cmapi.core.context import AppContext
from cmapi.core.docs import CONDITIONAL_READ, CORE, DocumentedRouter, metadata_keys_view
from cmapi.core.errors import Problem
from cmapi.core.etag import etag_of, not_modified
from cmapi.core.identity.claims import Identity
from cmapi.core.metadata import MetadataKeys
from cmapi.core.clients.kube import WatchCache
from cmapi.core.models import ClusterHealth, ClusterList, ClusterView, Me, MetadataKeysView
from cmapi.core.registry import ClusterPolicy, ClusterState
from cmapi.plugins.expiration.rules import ExpirationRules
from cmapi.routers import ClusterId, caller, ctx, require

router = DocumentedRouter("core", prefix="/api/v1", **CORE)


@router.read("/me", summary="Get the caller's identity and permissions",
             returns="The caller's identity, roles, groups and permissions, with the environments each role covers.",
             permission=None, response_model=Me, problems=["unauthenticated", "idp-unavailable"])
def me(who: Identity = Depends(caller), c: AppContext = Depends(ctx)) -> dict:
    """The caller's identity as cmapi records it, the roles and groups in the token, and the permissions
    each role grants with the environments it covers. The first thing to check when a call returns 403. `operator` says
    whether the caller may set the operator-only keys (namespaces:protect), and `operatorEnvironments` where (#366)."""
    roles = c.cfg.roles
    return {"username": who.username, "kind": who.kind, "client": who.client_id, "roles": sorted(who.roles),
            "groups": sorted(who.groups), "identity": who.record(), "access": roles.describe(who),
            "instance": c.cfg.name, "operator": roles.is_operator(who),
            "operatorEnvironments": roles.operator_environments(who)}


def _with_delivery(c: AppContext, view: dict[str, Any], policy: ClusterPolicy | None) -> dict[str, Any]:
    """A cluster's view with its delivery mode (#968). The mode is configuration, read by the rule the worker delivers by
    (DeliveryConfig.mode_for), so the list makes no call to a cluster or to Argo CD for it, and a cluster that does not answer
    still shows it. GET .../sync stays the live read of Argo CD's own state."""
    return {**view, "delivery": {"mode": c.delivery.mode_for(policy)}}


@router.read("/clusters", summary="List known clusters",
             returns="Every cluster with its environment, delivery mode, import status and the findings of its checks.",
             permission="clusters:read", response_model=ClusterList)
def clusters(who: Identity = Depends(require("clusters:read")), c: AppContext = Depends(ctx)) -> dict:
    """Every cluster from clusters.yaml and every imported one, with its import status and the findings
    of the six checks. A cluster with a policy entry but no import Secret shows not-imported. `delivery.mode` is the
    cluster's delivery mode from configuration (clusters.yaml `delivery`, else integrations.yaml `delivery.mode`): no call
    to the cluster or to Argo CD is made for it."""
    return {"items": [_with_delivery(c, st.view(), st.policy) for st in c.registry.snapshots()]}


@router.read("/clusters/{cluster_id:cluster_id}", summary="Get one cluster",
             returns="The cluster with its environment, delivery mode, import status and the findings of its checks.",
             permission="clusters:read", response_model=ClusterView, problems=["cluster-not-found"])
def get_cluster(cluster_id: ClusterId, who: Identity = Depends(require("clusters:read")), c: AppContext = Depends(ctx)) -> dict:
    """One cluster as `GET /api/v1/clusters` lists it: its clusters.yaml policy, its import status and the redacted findings of
    the six import checks, each with its fix. A cluster that neither clusters.yaml nor an import Secret names is 404
    `cluster-not-found`. Every holder of `clusters:read` sees it, as in the list."""
    st = c.registry.snapshot(cluster_id)
    return _with_delivery(c, st.view(), st.policy)


def _watch_health(cache: WatchCache, kind: str, now: float) -> dict[str, Any]:
    """One kind of the watch cache: its state as the reads judge it (WatchCache.kind_stale and kind_error)."""
    status, error = cache.kind_error(kind)
    stale, last = cache.kind_stale(kind)
    if status in (401, 403):
        state = "forbidden"
    elif last is None:
        state = "loading"
    elif error is not None:
        state = "failing"                   # listed before; the last list or watch failed, and its items are the last read
    else:
        state = "stale" if stale else "ok"
    return {"kind": kind, "state": state, "detail": error,
            "asOf": datetime.fromtimestamp(last, tz=timezone.utc) if last is not None else None,
            "cacheAgeSeconds": round(now - last, 1) if last is not None else None}


def _node_health(st: ClusterState) -> dict[str, Any]:
    nodes = st.nodes                        # once: the registry clears it when the cluster drops (#402)
    if nodes is None:
        return {"state": "not-watched", "detail": "this process keeps no node watch for the cluster", "asOf": None,
                "total": None, "notReady": None, "cordoned": None, "tainted": None}
    snap = nodes.snapshot()
    return {"state": snap.state, "detail": snap.detail, "asOf": snap.as_of, "total": snap.total, "notReady": snap.not_ready,
            "cordoned": snap.cordoned, "tainted": snap.tainted}


@router.read("/clusters/{cluster_id}/health", summary="Get one cluster's health",
             returns="The cluster's import status and findings, the state and age of each kind that cmapi watches on it, "
                     "and its nodes.",
             permission="clusters:read", response_model=ClusterHealth, problems=["cluster-not-found"])
def cluster_health(cluster_id: ClusterId, who: Identity = Depends(require("clusters:read")),
                   c: AppContext = Depends(ctx)) -> dict:
    """How cmapi sees one cluster now, from what it already holds: no call to the cluster is made. The import status and the
    findings of its checks; for each kind of the cluster's watch cache (namespaces, ResourceQuotas, LimitRanges) its state and
    the age of its last good read; and its nodes from the node watch: how many, not ready, cordoned and tainted, which is what
    the old `GET /cluster/{id}/nodes` answered (docs/05). `healthy` is true when all of it is well. A cluster that is not
    connected has no watch, so `watches` is empty and `healthy` false."""
    st = c.registry.snapshot(cluster_id)
    view = st.view()
    cache = st.cache                        # once: the relist may clear it while the answer is built (#402)
    now = cache.clock() if cache is not None else 0.0
    watches = [_watch_health(cache, kind, now) for kind in cache.kinds] if cache is not None else []
    nodes = _node_health(st)
    healthy = (st.status == "connected" and not st.findings and all(w["state"] == "ok" for w in watches)
               and nodes["state"] in ("ok", "not-watched") and not nodes["notReady"])
    return {"clusterId": st.cluster_id, "healthy": healthy, "status": st.status, "findings": view["findingDetails"],
            "serverVersion": st.server_version, "checkedAt": st.checked_at, "statusSince": st.status_since,
            "watches": watches, "nodes": nodes}


@functools.lru_cache(maxsize=4)
def metadata_keys_document(keys: MetadataKeys, expiration: ExpirationRules,
                           environments: tuple[str, ...]) -> tuple[bytes, str]:
    """The body of GET /api/v1/metadata-keys and its strong ETag, built once for each loaded configuration. The files are
    read at start and a change restarts the pods (checksum/config), so a process serves one answer; the cache is keyed by
    the loaded objects, so a test that loads another file gets its own answer. The body holds each environment's
    enabled, allowedAtCreate, maxLifetimeDays, notifyDaysBefore and graceDays of expiration.yaml (#479, D15), so a
    change of one of those alone changes the ETag. maxExtensionDays is not here: GET /api/v1/expirations serves it."""
    body = json.dumps(metadata_keys_view(keys, expiration, environments), separators=(",", ":"),
                      ensure_ascii=False).encode()
    return body, etag_of(body)


@router.read("/metadata-keys", summary="Get namespace label and annotation rules",
             returns="The JSON Schemas of a new namespace's labels and annotations, and the expiration rules of each "
                     "environment, with an ETag.",
             permission="objects:read",
             response_model=MetadataKeysView, **CONDITIONAL_READ)
def metadata_keys(request: Request, who: Identity = Depends(require("objects:read")),
                  c: AppContext = Depends(ctx)) -> Response:
    """This instance's metadata-keys.yaml as the JSON Schema 2020-12 of a new namespace's labels and annotations: each
    declared key with its rule, which keys are required, which cmapi fills in (x-cmapi-derived-from), and which only an
    operator (namespaces:protect) may set. The same schemas as NamespaceCreate in the API document, here also when
    docs.enabled is false. Each property carries x-cmapi-rule, the rule in the words of a refusal, and title when the file
    gives one. x-cmapi-expiration is expiresAt's: each served environment's expiration rules (expiration.yaml).

    Each property also carries x-cmapi-edit, how the key may change on an existing namespace (#481): `mode` fixed (part of
    the namespace's fixed name), automatic (filled in by cmapi), required or optional, the `reason` a person sees, and
    `sensitive` when a change of it adds one approval. One answer, the same for a create and a change.

    cmapi checks every request against the file itself: this answer describes the rules, it does not replace them. The
    answer is the instance's, the same for every caller; it has a strong ETag. If-None-Match answers 304, and an If-Match
    that does not list the ETag answers 412."""
    body, etag = metadata_keys_document(c.cfg.metadata, c.cfg.expiration,
                                        tuple(c.cfg.raw_instance["instance"]["allowedEnvironments"]))
    # private: the request carries Authorization (RFC 9111, 3.5); no-cache: revalidated before each reuse (5.2.2.4).
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if not_modified(request.headers, etag):
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


@router.read("/clusters/{id}:probe", method="POST", summary="Probe one cluster's held credential",
             returns="The cluster's diagnostics after the checks ran again: status, findings, server version and token"
                     " expiry.",
             permission="operations:run",
             problems=["cluster-not-found"], response_model=ClusterView)
def probe(id: ClusterId, who: Identity = Depends(require("operations:run")), c: AppContext = Depends(ctx)) -> dict:
    """Run the relist checks on this cluster's last discovered import and return its current diagnostics.
    No Secret or cluster resource is changed. A known cluster without an import returns its not-imported view."""
    # An import without a configured environment can only be probed by an unrestricted grant.
    st = c.registry.get(id)
    if not c.cfg.roles.allowed(who, "operations:run", st.environment or ""):
        raise Problem(404, "cluster-not-found", f"Unknown cluster {id}")
    return _with_delivery(c, c.registry.probe(id), st.policy)
