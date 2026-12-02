"""Who can do what on one cluster: its RBAC, its SecurityContextConstraints and its OpenShift users and groups, watched and
kept small (story #15; docs/02, "Reading users, groups and RBAC").

The rbac-read and identity-read plugins answer from this cache, never from the cluster at request time: docs/02 measured a
live answer that lists every binding of every namespace at about 154 paged requests on group-sync-dashboard. Each kind is a
list-then-watch (WatchCache), listed in pages of CHUNK with continue tokens, relisted every 30 minutes, and kept as a small
projection of what the reads show, never the raw object.

What is watched:

    rbac.authorization.k8s.io/v1   Role, RoleBinding, ClusterRole, ClusterRoleBinding    every cluster serves it (GA since 1.8)
    security.openshift.io/v1       SecurityContextConstraints                             OpenShift only
    user.openshift.io/v1           User, Group                                            OpenShift only

Whether an OpenShift group is served comes from API discovery, probed every PROBE_SECONDS, as for the policy reports
(core/clients/policyreports.py): discovery is open to every identity, while a list of a kind that is not served answers 403
to an identity without the grant. So a group that discovery does not serve is `not-served`, and a 403 on a list is
`forbidden`: docs/02's rule, "A 403 on an optional read is reported as unavailable, distinct from an empty list". Neither is
ever shown as no users or no groups.

The cache starts on the first read of the cluster's access (ClusterRegistry.access), in the API alone: a cluster whose access
nobody reads is never listed for it, and the worker, which serves no read, opens no watch.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from cmapi.core.clients.kube import ClusterUnreachable, KubeClient, KubeError, WatchCache
from cmapi.core.observability import log

CHUNK = 500                                     # docs/02: "the first list is paged at 500 with continue tokens"
RBAC_KINDS = ("Role", "RoleBinding", "ClusterRole", "ClusterRoleBinding")
# The OpenShift kinds, each with the group version that discovery must serve before it is listed.
OPENSHIFT_GROUPS: dict[str, tuple[str, ...]] = {
    "security.openshift.io/v1": ("SecurityContextConstraints",),
    "user.openshift.io/v1": ("User", "Group"),
}
KINDS = RBAC_KINDS + tuple(k for kinds in OPENSHIFT_GROUPS.values() for k in kinds)
GROUP_OF = {kind: gv for gv, kinds in OPENSHIFT_GROUPS.items() for kind in kinds}
AVAILABLE = ("ok", "stale")                     # the states whose items are served
MANAGED_LABEL = "cmapi.net/managed"
EXCEPTION_ANNOTATION = "cmapi.net/unmanaged-exception"
# The copy of the whole object that `kubectl apply` keeps: it doubles the size and shows nothing the fields do not.
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"


# --------------------------------------------------------------------------- projections, pure: a chunked list calls them page
# by page, so the raw objects of one page at most are held

def _strings(value: Any) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _map(value: Any) -> dict[str, str]:
    return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(value, Mapping) else {}


def _meta(obj: Mapping[str, Any]) -> dict[str, Any]:
    m = obj.get("metadata") if isinstance(obj.get("metadata"), Mapping) else {}
    annotations = _map(m.get("annotations"))
    annotations.pop(LAST_APPLIED, None)
    created = m.get("creationTimestamp")
    return {"name": m.get("name"), "namespace": m.get("namespace") or None, "labels": _map(m.get("labels")),
            "annotations": annotations, "createdAt": created if isinstance(created, str) else None}


def _rules(value: Any) -> list[dict[str, list[str]]]:
    out = []
    for r in value if isinstance(value, list) else []:
        if isinstance(r, Mapping):
            out.append({"apiGroups": _strings(r.get("apiGroups")), "resources": _strings(r.get("resources")),
                        "verbs": _strings(r.get("verbs")), "resourceNames": _strings(r.get("resourceNames")),
                        "nonResourceURLs": _strings(r.get("nonResourceURLs"))})
    return out


def subjects_of(value: Any, binding_namespace: str | None) -> list[dict[str, Any]]:
    """The subjects of a binding as the authorizer reads them, each once (docs/02: "A subject named twice (OLM does this) is
    one row"). A ServiceAccount subject without a namespace takes the RoleBinding's own: "default the namespace to namespace
    we're working in if its available" (kubernetes v1.31.0 pkg/registry/rbac/validation/rule.go, appliesToUser). A
    ClusterRoleBinding has no namespace to give it, so such a subject keeps none and matches no ServiceAccount."""
    out: dict[tuple[str, str | None, str], dict[str, Any]] = {}
    for s in value if isinstance(value, list) else []:
        if not isinstance(s, Mapping) or not isinstance(s.get("kind"), str) or not isinstance(s.get("name"), str):
            continue
        namespace = s.get("namespace") if isinstance(s.get("namespace"), str) and s.get("namespace") else None
        if s["kind"] == "ServiceAccount" and namespace is None:
            namespace = binding_namespace
        key = (s["kind"], namespace, s["name"])
        out.setdefault(key, {"kind": s["kind"], "name": s["name"], "namespace": namespace,
                             "apiGroup": s.get("apiGroup") if isinstance(s.get("apiGroup"), str) else None})
    return list(out.values())


def _role_ref(value: Any) -> dict[str, str | None]:
    v = value if isinstance(value, Mapping) else {}
    return {k: v.get(k) if isinstance(v.get(k), str) else None for k in ("apiGroup", "kind", "name")}


def _strategy(value: Any) -> str | None:
    t = value.get("type") if isinstance(value, Mapping) else None
    return t if isinstance(t, str) else None


def project(kind: str, obj: Mapping[str, Any]) -> dict[str, Any]:
    """What a read shows of one object of `kind`. The fields are the ones docs/02's table "Reading users, groups and RBAC"
    names for each object, and the metadata that tells who made it."""
    out = _meta(obj)
    if kind in ("Role", "ClusterRole"):
        out["rules"] = _rules(obj.get("rules"))
        if kind == "ClusterRole":
            agg = obj.get("aggregationRule")
            selectors = agg.get("clusterRoleSelectors") if isinstance(agg, Mapping) else None
            out["aggregated"] = isinstance(selectors, list) and bool(selectors)
    elif kind in ("RoleBinding", "ClusterRoleBinding"):
        out["roleRef"] = _role_ref(obj.get("roleRef"))
        out["subjects"] = subjects_of(obj.get("subjects"), out["namespace"] if kind == "RoleBinding" else None)
    elif kind == "SecurityContextConstraints":
        priority = obj.get("priority")
        out.update(priority=priority if isinstance(priority, int) and not isinstance(priority, bool) else None,
                   users=_strings(obj.get("users")), groups=_strings(obj.get("groups")),
                   allowPrivilegedContainer=obj.get("allowPrivilegedContainer") is True,
                   # "If unspecified, defaults to true" (openshift/api release-4.18 security/v1/types.go)
                   allowPrivilegeEscalation=obj.get("allowPrivilegeEscalation") is not False,
                   allowHostNetwork=obj.get("allowHostNetwork") is True, allowHostPID=obj.get("allowHostPID") is True,
                   readOnlyRootFilesystem=obj.get("readOnlyRootFilesystem") is True,
                   runAsUser=_strategy(obj.get("runAsUser")), seLinuxContext=_strategy(obj.get("seLinuxContext")),
                   volumes=_strings(obj.get("volumes")), allowedCapabilities=_strings(obj.get("allowedCapabilities")))
    elif kind == "User":
        full = obj.get("fullName")
        out.update(fullName=full if isinstance(full, str) and full else None, identities=_strings(obj.get("identities")))
    elif kind == "Group":
        # docs/02: "users is null when the group is empty and can repeat a name, so de-duplicate and sort it. Match members
        # byte-exact." openshift/api user/v1: "OptionalNames is an array that may also be left nil".
        out["users"] = sorted(set(_strings(obj.get("users"))))
    return out


# --------------------------------------------------------------------------- what a read sees

@dataclass(frozen=True)
class KindRead:
    """One kind of one cluster, as one read sees it. `items` is empty unless the state is ok or stale."""
    kind: str
    state: str                                  # ok, stale, loading, forbidden or not-served
    detail: str | None
    as_of: datetime | None                      # the last good read of the kind
    cache_age: float | None                     # seconds since then
    items: tuple[dict[str, Any], ...] = ()

    @property
    def available(self) -> bool:
        return self.state in AVAILABLE

    def coverage(self) -> dict[str, Any]:
        return {"kind": self.kind, "state": self.state, "detail": self.detail, "asOf": self.as_of,
                "cacheAgeSeconds": None if self.cache_age is None else round(self.cache_age, 1)}


class AccessCache:
    """The access of one cluster: one WatchCache for the RBAC kinds, and one for each OpenShift group that discovery serves."""

    PROBE_SECONDS = 300

    def __init__(self, client: KubeClient, *, clock: Callable[[], float] = time.time, chunk: int | None = CHUNK):
        self.client, self.clock, self.chunk = client, clock, chunk
        self._lock = threading.RLock()
        self.served: dict[str, bool | None] = dict.fromkeys(OPENSHIFT_GROUPS)       # None: discovery has not answered
        self.probe_error: str | None = None
        self.watches: dict[str, WatchCache] = {}                                     # "rbac" or a group version
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_at: float | None = None                                       # time.monotonic() of `start`

    def _watch(self, kinds: tuple[str, ...]) -> WatchCache:
        return WatchCache(self.client, kinds, self.clock, project=project, chunk=self.chunk)

    # ---- discovery, then the watches
    def probe(self) -> None:
        """One discovery pass over the OpenShift groups. A failed pass keeps what the last one found."""
        found, error = {}, None
        for gv in OPENSHIFT_GROUPS:
            try:
                found[gv] = self.client.served(gv)
            except (ClusterUnreachable, KubeError) as exc:
                if isinstance(exc, KubeError) and exc.status in (401, 403):
                    # A cluster that refuses discovery to the reader cannot say whether the group is served. The list of
                    # each kind then answers for itself: `forbidden`, or its objects. Left unknown, the kind would stay
                    # `loading` for good.
                    found[gv] = True
                error = str(exc)[:200]
                log.warning("access_cache_probe", cluster_id=self.client.cluster_id, group=gv, error=error)
        with self._lock:
            self.served.update(found)
            self.probe_error = error

    def _arrange(self, start: bool) -> None:
        """The watches that the last discovery calls for: RBAC always, each OpenShift group while it is served."""
        with self._lock:
            if self._stop.is_set():
                # A discovery pass that was under way when `stop` ran: `stop` has taken the watches it ends, so one made
                # now would list and watch on the replaced client for good.
                return
            wanted = {"rbac": RBAC_KINDS, **{gv: kinds for gv, kinds in OPENSHIFT_GROUPS.items() if self.served[gv]}}
            gone = [key for key in self.watches if key not in wanted]
            new = {key: self._watch(kinds) for key, kinds in wanted.items() if key not in self.watches}
            stopped = [self.watches.pop(key) for key in gone]
            self.watches.update(new)
        for w in stopped:
            w.stop()
        if start:
            # Each watch that has no thread yet: also one that `sync` made in the caller's thread before the loop came here.
            for w in list(self.watches.values()):
                if not w._threads:
                    w.start()

    def sync(self) -> None:
        """Discovery and one list of each kind, in the caller's thread: what the tests use, as ReportCache.sync."""
        self.probe()
        self._arrange(start=False)
        for w in list(self.watches.values()):
            for kind in w.kinds:
                try:
                    w._list(kind)
                except (ClusterUnreachable, KubeError, ValueError) as exc:
                    w._record_error(kind, exc, str(exc)[:200])

    def _loop(self) -> None:
        self._arrange(start=True)               # RBAC needs no discovery: its lists do not wait for a slow one
        while not self._stop.is_set():
            self.probe()
            self._arrange(start=True)
            self._stop.wait(self.PROBE_SECONDS)

    def start(self) -> None:
        with self._lock:
            if self._thread is not None:
                return
            self._started_at = time.monotonic()
            self._thread = threading.Thread(target=self._loop, name=f"access-{self.client.cluster_id}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            watches = list(self.watches.values())
        for w in watches:
            w.stop()

    def wait_answered(self, kinds: tuple[str, ...], timeout: float) -> None:
        """Until each kind has an answer to give: discovery says its group is not served, or its first list ended, well or
        not. A first read waits for it rather than answering `loading` for a cache that it has just started. A cache that was
        not started (a test's, which calls `sync`) has nothing to wait for.

        `timeout` runs from `start`, once for the cache: a kind that never answers (discovery that fails every pass) would
        otherwise hold each later read for the whole wait, and the reads share one thread pool."""
        if self._started_at is None:
            return
        deadline = self._started_at + timeout
        while time.monotonic() < deadline and not self._stop.is_set():
            if all(self._answered(kind) for kind in kinds):
                return
            time.sleep(0.05)

    def _answered(self, kind: str) -> bool:
        gv = GROUP_OF.get(kind)
        with self._lock:
            if gv is not None and self.served[gv] is None:
                return False
            if gv is not None and not self.served[gv]:
                return True
            w = self.watches.get(gv or "rbac")
        if w is None:
            return False
        st = w.state[kind]
        return st.last_good is not None or st.error is not None

    # ---- reads
    def read(self, kind: str) -> KindRead:
        """The kind's state and, when it is ok or stale, its items. A refused list (401, 403) holds nothing current: what was
        held before it is not served, as for the nodes (core/clients/nodes.py)."""
        gv = GROUP_OF.get(kind)
        with self._lock:
            served = self.served[gv] if gv is not None else True
            probe_error = self.probe_error
            w = self.watches.get(gv or "rbac")
        if served is False:
            return KindRead(kind, "not-served", f"the cluster does not serve {gv}: it is not OpenShift", None, None)
        if served is None or w is None:
            detail = "API discovery has not answered yet" + (f": {probe_error}" if probe_error else "")
            return KindRead(kind, "loading", detail, None, None)
        status, error = w.kind_error(kind)
        stale, last = w.kind_stale(kind)
        as_of = datetime.fromtimestamp(last, tz=timezone.utc) if last is not None else None
        age = self.clock() - last if last is not None else None
        if status in (401, 403):
            return KindRead(kind, "forbidden", f"cmapi-reader may not list {kind} ({status}): its ClusterRole needs list "
                                               "and watch on it", as_of, age)
        if last is None:
            return KindRead(kind, "loading", f"the {kind} objects are being listed" + (f": {error}" if error else ""),
                            None, None)
        items = tuple(w.all(kind))
        if stale:
            return KindRead(kind, "stale", f"no good read of {kind} for over {WatchCache.RELIST_SECONDS // 60} minutes: the "
                                           "objects are the last ones read", as_of, age, items)
        return KindRead(kind, "ok", None, as_of, age, items)
