"""The read that ends a request, in every delivery mode: the live cluster against the full approved plan (#751).

Pure: no client and no logging, so tests/core runs it with the reference venv. The jobs give it a Getter on the cluster's
reader (jobs/watch_sync.py `_live`), which reads every object live from the API server and never from the watch cache (#753
B4; the owner, 2026-12-01). The design and its primary sources: docs/reviews/2026-11-27-issue-751/README.md, D2.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_UP, Decimal, localcontext
from fnmatch import fnmatchcase
from typing import Any, Callable, Iterable, Iterator, Mapping

from cmapi.core import kube_yaml
from cmapi.core.access import acknowledged_digest, exception_of, grants_digest, is_platform_binding
from cmapi.core.adoption import DEFAULT_SKIP_PREFIXES, SYNC_OPTIONS_ANNOTATION
from cmapi.core.metadata import DEFAULT_LIVE_ONLY_KEYS
from cmapi.core.tiers import qty

# A read of one object: the live object, or None when it is not there. It raises Unreadable when this one object cannot be
# read, and anything else (ClusterUnreachable) when the cluster cannot be read at all, which every caller waits on.
Getter = Callable[[str, "str | None", str], "dict[str, Any] | None"]


class Unreadable(Exception):
    """One object that the reader could not read: an error answer, a body it cannot parse, a kind with no path. Never an
    absence."""


# Planned objects in this order, the Namespace first: every kind the renderer writes (core/render/manifests.py). A missing
# RoleBinding is a grant the request approved and the cluster lacks, so it is compared too (PR #752 review).
_ORDER = {"Namespace": 0, "ResourceQuota": 1, "LimitRange": 2, "ServiceAccount": 3, "RoleBinding": 4}
_LIMIT_MAPS = ("max", "min", "default", "defaultRequest", "maxLimitRequestRatio")


@dataclass(frozen=True)
class Difference:
    """One way the live cluster is not the plan. `plan` and `live` are the values, None for absent."""

    object: str                      # Namespace/payments-dev, LimitRange/payments-dev-cpu
    field: str                       # "label cmapi.net/team", "spec.limits[0].max.cpu", "" for the whole object
    plan: Any
    live: Any
    removal: bool = False            # an object the plan removes, still on the cluster (case 3)
    # Only for a Role or RoleBinding that Git does not hold (unheld_rbac), and only the drift read shows them; view() and the
    # reads that end a request leave them out. `exception`: the value of cmapi.net/unmanaged-exception, an exception someone
    # acknowledged on the object itself. `digest`: what the object grants now (access.grants_digest).
    exception: str | None = None
    digest: str | None = None

    @property
    def acknowledgement(self) -> str | None:
        """None when nobody acknowledged the object; `acknowledged` when the exception's digest is the object's digest now;
        `changed-since-acknowledged` when it is another; `no-digest` when the exception starts with none (#950, the owner's
        decision 26). Only `acknowledged` keeps the object from counting as drift."""
        if self.exception is None:
            return None
        acked = acknowledged_digest(self.exception)
        return "no-digest" if acked is None else "acknowledged" if acked == self.digest else "changed-since-acknowledged"

    def __str__(self) -> str:
        where = f"{self.object} {self.field}" if self.field else self.object
        return f"{where}: plan {_shown(self.plan)}, live {_shown(self.live)}"

    def view(self) -> dict[str, Any]:
        return {"object": self.object, "field": self.field, "plan": self.plan, "live": self.live, "removal": self.removal}


def _shown(value: Any) -> str:
    return "absent" if value is None else repr(value)


@dataclass(frozen=True)
class PlanRead:
    """What read_plan found: every difference, and what was compared, for the note of a confirmation."""

    differences: tuple[Difference, ...]
    compared: str                    # "1 Namespace, 1 ResourceQuota and 2 LimitRanges match the plan", for a confirmation

    @property
    def ok(self) -> bool:
        return not self.differences

    @property
    def only_removals(self) -> bool:
        """Every difference is a removed object still there: what a deliverer that does not prune leaves (D5)."""
        return bool(self.differences) and all(d.removal for d in self.differences)

    def summary(self, first: int = 3) -> str:
        if self.ok:
            return self.compared
        shown = "; ".join(str(d) for d in self.differences[:first])
        more = len(self.differences) - first
        return f"{len(self.differences)} difference(s) from the plan: {shown}" + (f"; and {more} more" if more > 0 else "")


def _docs(files: Mapping[str, str | None]) -> Iterator[dict[str, Any]]:
    """Each named object of a folder's .yaml files, as objects_of reads them (core/render/manifests.py)."""
    for path in sorted(files):
        text = files[path]
        if text and path.endswith(".yaml"):
            for d in kube_yaml.load_all(text):
                if d.get("kind") and (d.get("metadata") or {}).get("name"):
                    yield d


def _identity(doc: Mapping[str, Any], namespace: str) -> tuple[str, str | None, str]:
    """(kind, namespace, name), with the request's namespace for a namespaced object that names none. A Namespace has none."""
    meta = doc["metadata"]
    if doc["kind"] == "Namespace":
        return "Namespace", None, meta["name"]
    return doc["kind"], meta.get("namespace") or namespace, meta["name"]


def removed_objects(namespace: str, files: Mapping[str, str | None],
                    previous: Mapping[str, str | None] | None) -> list[tuple[str, str | None, str]]:
    """Each object the previous folder holds and the plan does not, by kind, namespace and name, in the previous folder's
    order. Per object, not per file (#754): an object dropped from a file that stays is removed, and one that moved to
    another file is not. The Namespace is left out: only a delete removes it, through its own prune.

    read_plan requires each of them absent, and apply mode's prune (core/sync.py ApplyDelivery.prune_objects) deletes
    each, so the deliverer removes exactly what the read then checks."""
    planned = {_identity(d, namespace) for d in _docs(files)}
    before = dict.fromkeys(_identity(d, namespace) for d in _docs(previous or {}))
    return [i for i in before if i not in planned and i[0] != "Namespace"]


def _elsewhere(ident: tuple[str, str | None, str], namespace: str) -> bool:
    """A namespaced object whose file names another namespace than the request's. The planner counts every object of a
    folder as its namespace's (core/render/manifests.py keeps a ResourceQuota "as Git holds it"), so a read of the namespace
    the file names would confirm an object that the request's namespace does not have. Apply mode's prune refuses the same
    object (core/sync.py PruneRefused): a request deletes in its own namespace only."""
    return ident[0] != "Namespace" and ident[1] != namespace


# The kinds that grant access in a namespace. A ServiceAccount bound to the ClusterRole admin may create both there (Kubernetes,
# RBAC, "User-facing roles": admin allows "the ability to create roles and role bindings within the namespace"), so the drift
# view lists each one that Git does not hold (#935).
RBAC_KINDS = ("Role", "RoleBinding")


def unheld_rbac(list_kind: Callable[[str], Iterable[Mapping[str, Any]]], namespace: str,
                files: Mapping[str, str | None]) -> list[Difference]:
    """Each Role and RoleBinding of the namespace on the cluster that its folder does not hold: a difference whose Git value is
    absent and whose live value is `present`, never a `removal`. Its labels prove nothing of Git: whoever may create the
    object in the namespace (the ClusterRole admin) writes them, cmapi.net/managed too, and no prune of cmapi or of Argo CD
    removes an object because of that label (review of #948). The RoleBindings that OpenShift makes in each namespace are
    left out (access.is_platform_binding), as Argo CD leaves out the objects that a namespace always has from its orphaned
    resources. `list_kind` lists one kind in the namespace, live; a list that raises Unreadable is a difference that names the
    kind, never an empty namespace. Its order: Roles, then RoleBindings, each by name.

    Each such difference carries the object's `digest` (access.grants_digest), and the value of
    cmapi.net/unmanaged-exception as its `exception` (access.exception_of): docs/02, "An exception is acknowledged by an
    annotation on the object itself (cmapi.net/unmanaged-exception), never by an allowlist inside cmapi" (the owner, decision
    25 of #950). An exception acknowledges what the object granted when it was written: its value starts with that digest
    (decision 26), and `Difference.acknowledgement` compares the two. The annotation is only as trusted as the object:
    whoever may write the object may write it too."""
    held = {_identity(d, namespace) for d in _docs(files)}
    out: list[Difference] = []
    for kind in RBAC_KINDS:
        try:
            items = list(list_kind(kind))
        except Unreadable as exc:
            out.append(Difference(f"{kind}/*", "", "readable", f"cannot read: {str(exc)[:160]}"))
            continue
        for obj in sorted(items, key=lambda o: str((o.get("metadata") or {}).get("name") or "")):
            meta = obj.get("metadata") or {}
            name = str(meta.get("name") or "")
            if not name or (kind, namespace, name) in held or (kind == "RoleBinding" and is_platform_binding(obj, namespace)):
                continue
            out.append(Difference(f"{kind}/{name}", "", None, "present", exception=exception_of(meta.get("annotations")),
                                  digest=grants_digest(kind, obj, namespace)))
    return out


_MILLI = Decimal("0.001")


def _stored(value: Any) -> Decimal:
    """A quantity of a ResourceList as the API server stores it: SetDefaults_ResourceList rounds each value up to milli scale
    ("val.RoundUp(milliScale)", kubernetes v1.31.0 pkg/apis/core/v1/defaults.go), for a quota's spec.hard and each map of a
    LimitRange item. So a planned 100u reads back as 1m."""
    amount = qty(value)
    with localcontext() as exact:
        exact.prec = max(28, amount.adjusted() + 10)
        return amount.quantize(_MILLI, rounding=ROUND_UP)


def _same(a: Any, b: Any) -> bool:
    """One amount: quantities by stored value (the API server canonicalises 5120Mi to 5Gi and rounds to milli), anything
    else by its text."""
    if a is None or b is None:
        return a is None and b is None
    try:
        return _stored(a) == _stored(b)
    except ValueError:
        return str(a) == str(b)


def _map_differences(obj: str, prefix: str, plan: Mapping[str, Any] | None, live: Mapping[str, Any] | None
                     ) -> list[Difference]:
    """Each key of either map whose value differs, by value, in both directions: a live key the plan lacks is a difference."""
    plan, live = plan or {}, live or {}
    return [Difference(obj, f"{prefix}.{k}", plan.get(k), live.get(k)) for k in sorted(set(plan) | set(live))
            if not _same(plan.get(k), live.get(k))]


def defaulted_limit(item: Mapping[str, Any]) -> dict[str, Any]:
    """A LimitRange item as the API server stores it. SetDefaults_LimitRangeItem (kubernetes pkg/apis/core/v1/defaults.go,
    read 2026-11-27), for a Container item only: an unset default limit takes the max; an unset default request takes the
    default limit, then the min. Applied to both sides, so it is a no-op on a live item and on a plan that sets them."""
    out: dict[str, Any] = {"type": item.get("type")}
    for k in _LIMIT_MAPS:
        out[k] = dict(item.get(k) or {})
    if out["type"] == "Container":
        for k, v in out["max"].items():
            out["default"].setdefault(k, v)
        for k, v in out["default"].items():
            out["defaultRequest"].setdefault(k, v)
        for k, v in out["min"].items():
            out["defaultRequest"].setdefault(k, v)
    return out


def _scope_requirements(spec: Mapping[str, Any]) -> list[tuple[str, str, list[str]]]:
    """A quota's scopeSelector as its requirements, in any order: the API server leaves out an empty `values` (omitempty,
    kubernetes/api v0.31.0 core/v1/types.go), so `values: []` and no values are one requirement."""
    expressions = (spec.get("scopeSelector") or {}).get("matchExpressions") or []
    return sorted((e.get("scopeName"), e.get("operator"), sorted(e.get("values") or [])) for e in expressions)


def _quota_differences(obj: str, plan: Mapping[str, Any], live: Mapping[str, Any]) -> list[Difference]:
    ps, ls = plan.get("spec") or {}, live.get("spec") or {}
    out = _map_differences(obj, "spec.hard", ps.get("hard"), ls.get("hard"))
    if sorted(ps.get("scopes") or []) != sorted(ls.get("scopes") or []):
        out.append(Difference(obj, "spec.scopes", ps.get("scopes"), ls.get("scopes")))
    if _scope_requirements(ps) != _scope_requirements(ls):
        out.append(Difference(obj, "spec.scopeSelector", ps.get("scopeSelector"), ls.get("scopeSelector")))
    return out


def _limit_differences(obj: str, plan: Mapping[str, Any], live: Mapping[str, Any]) -> list[Difference]:
    """spec.limits item by item, in order: the API server keeps the list as written."""
    want = [defaulted_limit(i) for i in (plan.get("spec") or {}).get("limits") or []]
    have = [defaulted_limit(i) for i in (live.get("spec") or {}).get("limits") or []]
    out: list[Difference] = []
    for n in range(max(len(want), len(have))):
        at = f"spec.limits[{n}]"
        if n >= len(want) or n >= len(have):
            out.append(Difference(obj, at, want[n] if n < len(want) else None, have[n] if n < len(have) else None))
            continue
        if want[n]["type"] != have[n]["type"]:
            out.append(Difference(obj, f"{at}.type", want[n]["type"], have[n]["type"]))
            continue
        for k in _LIMIT_MAPS:
            out += _map_differences(obj, f"{at}.{k}", want[n][k], have[n][k])
    return out


def _grant(binding: Mapping[str, Any]) -> tuple[Any, list[list[tuple[str, Any]]]]:
    """A RoleBinding's grant: its roleRef, and its subjects in any order. The renderer writes ServiceAccount subjects, whose
    apiGroup the API server leaves empty (SetDefaults_Subject, kubernetes v1.31.0 pkg/apis/rbac/v1/defaults.go)."""
    return binding.get("roleRef"), sorted(sorted(s.items()) for s in binding.get("subjects") or [])


def _metadata_differences(obj: str, plan: Mapping[str, Any], previous: Mapping[str, Any] | None, live: Mapping[str, Any],
                          skipped: Callable[[str], bool]) -> list[Difference]:
    """Each label and annotation the plan writes, with its value, and each one the previous folder held and the plan drops,
    absent. A live key that neither holds is not the plan's: the drift view (#481) covers it."""
    out: list[Difference] = []
    for field, word in (("labels", "label"), ("annotations", "annotation")):
        want = (plan.get("metadata") or {}).get(field) or {}
        had = ((previous or {}).get("metadata") or {}).get(field) or {}
        have = (live.get("metadata") or {}).get(field) or {}
        for k in sorted(want):
            if not skipped(k) and have.get(k) != want[k]:
                out.append(Difference(obj, f"{word} {k}", want[k], have.get(k)))
        for k in sorted(set(had) - set(want)):
            if not skipped(k) and k in have:
                out.append(Difference(obj, f"{word} {k}", None, have[k]))
    return out


def _count(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def read_plan(get: Getter, namespace: str, files: Mapping[str, str | None], previous: Mapping[str, str | None] | None = None,
              *, live_only: Iterable[str] = DEFAULT_LIVE_ONLY_KEYS, skip_prefixes: Iterable[str] = DEFAULT_SKIP_PREFIXES,
              child_metadata: bool = False) -> PlanRead:
    """The read that ends a request, in every mode (#751, D2): the live cluster against the full approved plan.

    - The Namespace: each label and annotation of the plan, and the absence of each one the plan drops from the previous
      folder. A key that matches liveOnlyKeys (`live_only`, fnmatch) or starts with a skip prefix of adoption.yaml
      (`skip_prefixes`) is the cluster's, and left out; argocd.argoproj.io/sync-options, cmapi's prune policy, is not.
    - Each ResourceQuota: spec.hard in both directions by value, spec.scopes and spec.scopeSelector.
    - Each LimitRange: spec.limits item by item, after the API server's defaults (defaulted_limit).
    - Each ServiceAccount: present, with each label and annotation of the plan, as the Namespace's (story #23). Each
      RoleBinding: its roleRef and subjects.
    - With `child_metadata` (read_unapplied, #813), the labels and annotations of every other object too, as the
      Namespace's are read. The read that ends a request leaves them out, as #751 decided.
    - A planned object marked for deletion (metadata.deletionTimestamp) is a difference, not a match.
    - A planned object of any other kind (a revert restores whatever Git held): present. One that cannot be read is a
      difference, as its removal is. Nothing is confirmed that was not read.
    - A namespaced object, planned or removed, that names another namespace than the request's is a difference: it is not
      this request's object, wherever the deliverer put it.
    - Each object the previous folder holds and the plan does not, by kind, namespace and name: absent. A file rename that
      keeps the object is no removal.

    A deliverer's report is never enough: it describes its own desired state, with its own ignore rules, and server-side
    apply keeps a field that another manager co-owns (Kubernetes, "Server-Side Apply"). A read of one object that raises
    Unreadable is a difference that names it, never an absence; anything else the Getter raises (a cluster that cannot be
    read) propagates."""
    live_only, prefixes = tuple(live_only), tuple(skip_prefixes)

    def skipped(key: str) -> bool:
        # The prune policy is cmapi's own key under Argo CD's prefix, which liveOnlyKeys leaves out for its tracking keys.
        if key == SYNC_OPTIONS_ANNOTATION:
            return False
        return any(fnmatchcase(key, g) for g in live_only) or any(key.startswith(p) for p in prefixes)

    def read(ident: tuple[str, str | None, str]) -> tuple[dict[str, Any] | None, Difference | None]:
        try:
            return get(*ident), None
        except Unreadable as exc:
            return None, Difference(f"{ident[0]}/{ident[2]}", "", "readable", f"cannot read: {str(exc)[:160]}")

    # The Namespace first: when it is missing, that is the difference a person needs to read first.
    planned = sorted(_docs(files), key=lambda d: (_ORDER.get(d["kind"], len(_ORDER)), d["metadata"]["name"]))
    before = {_identity(d, namespace): d for d in _docs(previous or {})}
    out: list[Difference] = []
    counts = dict.fromkeys(_ORDER, 0)
    others = 0
    for doc in planned:
        ident = _identity(doc, namespace)
        kind = ident[0]
        obj = f"{kind}/{ident[2]}"
        if _elsewhere(ident, namespace):
            out.append(Difference(obj, "metadata.namespace", ident[1], namespace))
            continue
        if kind in counts:
            counts[kind] += 1
        else:
            others += 1                  # a kind the renderer does not write: read, so present or a difference
        live, failed = read(ident)
        if failed:
            out.append(failed)
        elif live is None:
            out.append(Difference(obj, "", "present", None))
        elif (live.get("metadata") or {}).get("deletionTimestamp"):
            # Marked for deletion, a finalizer away from gone (Kubernetes, "Finalizers"): not the object the plan keeps.
            out.append(Difference(obj, "metadata.deletionTimestamp", None, live["metadata"]["deletionTimestamp"]))
        else:
            # A ServiceAccount's labels and annotations are a request's own since story #23 (PATCH .../metadata), so the read
            # confirms them as it confirms the Namespace's.
            if kind in ("Namespace", "ServiceAccount") or child_metadata:
                out += _metadata_differences(obj, doc, before.get(ident), live, skipped)
            if kind == "ResourceQuota":
                out += _quota_differences(obj, doc, live)
            elif kind == "LimitRange":
                out += _limit_differences(obj, doc, live)
            elif kind == "RoleBinding" and _grant(doc) != _grant(live):
                out.append(Difference(obj, "roleRef and subjects", {k: doc.get(k) for k in ("roleRef", "subjects")},
                                      {k: live.get(k) for k in ("roleRef", "subjects")}))
    removed = removed_objects(namespace, files, previous)
    for ident in removed:
        if _elsewhere(ident, namespace):
            out.append(Difference(f"{ident[0]}/{ident[2]}", "metadata.namespace", ident[1], namespace))
            continue
        live, failed = read(ident)
        if failed:
            out.append(failed)
        elif live is not None:
            out.append(Difference(f"{ident[0]}/{ident[2]}", "", None, "present", removal=True))
    parts = [_count(counts["Namespace"], "Namespace"), _count(counts["ResourceQuota"], "ResourceQuota"),
             _count(counts["LimitRange"], "LimitRange")]
    compared = ", ".join(parts[:-1]) + f" and {parts[-1]} match the plan"
    grants = [_count(counts[k], k) for k in ("ServiceAccount", "RoleBinding") if counts[k]]
    if grants:
        compared += f", as do {' and '.join(grants)}"
    if others:
        compared += f", and {_count(others, 'object')} of another kind {'is' if others == 1 else 'are'} present, not compared"
    if removed:
        compared += f", and {_count(len(removed), 'removed object')} absent"
    return PlanRead(tuple(out), compared)


def read_unapplied(get: Getter, namespace: str, files: Mapping[str, str | None], previous: Mapping[str, str | None] | None,
                   *, live_only: Iterable[str] = DEFAULT_LIVE_ONLY_KEYS,
                   skip_prefixes: Iterable[str] = DEFAULT_SKIP_PREFIXES) -> PlanRead:
    """The read that shows that the cluster holds none of a plan (#813): the live cluster against the folder before it,
    `previous`, which is what main holds while the plan is not merged. read_plan with the two folders swapped: each object
    and value of `previous` as it is there, and each object that `files` adds absent. So a plan applied in full or in part,
    and an object it removes that is gone, are each a difference, as any other way the cluster is not main is.

    The labels and annotations of every object are read, not the Namespace's alone (`child_metadata`). The renderer writes
    cmapi.net/request-id and cmapi.net/tier-hash on each ResourceQuota and LimitRange (core/tiers.py, render), so an apply
    that stopped after an object whose values did not change leaves only those on the cluster.

    A create's Namespace is read on its own: read_plan leaves a Namespace that its folder drops to a delete's prune
    (removed_objects), and the folder before a create holds none. A `difference.plan` here is main's value, not the plan's."""
    found = read_plan(get, namespace, previous or {}, files, live_only=live_only, skip_prefixes=skip_prefixes,
                      child_metadata=True)
    creates = (not any(d["kind"] == "Namespace" for d in _docs(previous or {}))
               and any(d["kind"] == "Namespace" for d in _docs(files)))
    if not creates:
        return found
    obj = f"Namespace/{namespace}"
    try:
        live = get("Namespace", None, namespace)
    except Unreadable as exc:
        extra: Difference | None = Difference(obj, "", "readable", f"cannot read: {str(exc)[:160]}")
    else:
        extra = Difference(obj, "", None, "present") if live is not None else None
    return PlanRead(((extra,) if extra else ()) + found.differences, found.compared)
