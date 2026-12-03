"""The read of one namespace that its sub-resources share: GET .../namespaces/{ns}/quota, /limitrange, /metadata and
/expiration (docs/02, the endpoint catalog: "Read live; write Git").

Each answers from two sources, as GET .../namespaces/{ns} does: the namespace's folder in Git, whose ETag (`folder_etag`) is
the one that every write of the namespace sends as If-Match, and the cluster's watch cache, the live objects. A cluster that is
not connected has no cache: the read still answers from Git, with no live values. A namespace that is neither in Git nor on
the cluster is 404 object-not-found.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import Response

from cmapi.core.clients.kube import WatchCache
from cmapi.core.context import AppContext
from cmapi.core.db.repo import RequestRepo
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity
from cmapi.core.pipeline import folder_etag, metadata_of, namespace_doc


@dataclass(frozen=True)
class NamespaceRead:
    cluster_id: str
    namespace: str
    env: str | None                       # the cluster's environment; None for a cluster with no clusters.yaml entry
    files: dict[str, str]                 # the namespace's folder on the default branch
    etag: str                             # folder_etag(files): what a write sends as If-Match
    git: dict[str, Any] | None            # the Namespace in Git; None when Git holds no folder for it
    live: dict[str, Any] | None           # the Namespace on the cluster, from the watch cache
    cache: WatchCache | None              # the cluster's watch cache; None when the cluster is not connected
    open_request: str | None              # the request that holds the namespace

    def labels(self) -> dict[str, str]:
        """The labels of the Namespace: Git's, the desired ones, or the live ones of a namespace that Git does not hold."""
        if self.git is not None:
            return metadata_of(self.git)["label"]
        return dict(((self.live or {}).get("metadata") or {}).get("labels") or {})

    def fresh(self, kind: str) -> bool:
        """Whether the cluster's watch of `kind` is fresh, so its live values are current."""
        return self.cache is not None and not self.cache.kind_stale(kind)[0]


def require_read(c: AppContext, who: Identity, cluster_id: str) -> None:
    """objects:read where the cluster is: in its environment. A cluster that is imported with no clusters.yaml entry has no
    environment, so no role that is limited to environments covers it, and only an unlimited one reads its namespaces, as
    POST /api/v1/clusters/{id}:probe decides for it (routers/me.py). Before, such a cluster skipped the check, and a role
    limited to dev read its live objects and its folder in Git (review of #908, H1)."""
    env = c.registry.get(cluster_id).environment
    if env is not None:
        c.cfg.roles.require(who, "objects:read", env)
    elif not c.cfg.roles.allowed(who, "objects:read", ""):
        raise Problem.forbidden(f"{cluster_id} has no clusters.yaml entry, so it is in no environment: your roles grant "
                                "objects:read only in some environments, and only a role that is not limited reads it",
                                code="environment-forbidden")


def read_namespace(c: AppContext, who: Identity, cluster_id: str, ns: str) -> NamespaceRead:
    """The namespace from Git and the cluster, after the caller's objects:read in the cluster's environment (the route's
    permission, checked there as GET .../namespaces/{ns} checks it). Git answers 502 git-unavailable, or 409 folder-not-utf8 or
    folder-not-yaml for a folder that no plan could read either (Pipeline.read_folder)."""
    st = c.registry.get(cluster_id)
    env = st.policy.environment if st.policy else None
    require_read(c, who, cluster_id)
    files, _ = c.pipeline.read_folder(cluster_id, ns)
    try:
        cache: WatchCache | None = c.registry.cache(cluster_id)
    except Problem:
        cache = None                      # not connected: answer from Git alone
    live = cache.namespace(ns) if cache is not None else None
    if not files and live is None:
        raise Problem(404, "object-not-found", f"{ns} is not on {cluster_id} and not in Git")
    with c.db.session() as s:
        holder = RequestRepo(s).open_holders(cluster_id).get(ns)
    return NamespaceRead(cluster_id=cluster_id, namespace=ns, env=env, files=files, etag=folder_etag(files),
                         git=namespace_doc(files), live=live, cache=cache,
                         open_request=holder["requestId"] if holder else None)


def send_etag(response: Response, etag: str) -> None:
    """The namespace's ETag in the `ETag` header, quoted (RFC 9110, section 8.8.3), as GET .../namespaces/{ns} sends it."""
    response.headers["ETag"] = f'"{etag}"'


# The problems of each read of a sub-resource: the cluster, the caller's environment, the namespace, and Git.
READ_PROBLEMS = ["cluster-not-found", "object-not-found", "git-unavailable", "folder-not-utf8", "folder-not-yaml",
                 "environment-forbidden"]
