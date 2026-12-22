"""The quota that cmapi's ResourceQuotas commit on one cluster, kept as the watch admits each quota (#302, design B, D2).

The watch cache of a cluster calls `admit` for each ResourceQuota that enters it (a list, an ADDED or MODIFIED event) and
`dropped` for each one that leaves (a DELETED event, or a relist that no longer holds it). The ledger keeps what each managed
quota bounds and the running totals, so the capacity check of a plan and GET /api/v1/capacity read the totals in constant time
instead of parsing every quota of the cluster on each call: `qty()` took 337 ms per 10,000 quotas (design B, M2). `admit`
keeps the raw fields and adds, for the quota list, the maximum usage fraction and the keys it could not read (#1159).

The rules (docs/16, "For each resource, the namespace-wide hard value is the smallest quantity among unscoped quotas"):
- Only quotas labelled `cmapi.net/managed=true` count, as the capacity check always did.
- A quota's `cpu` and `memory` are the same resources as `requests.cpu` and `requests.memory`; one that sets both lets its
  namespace commit the smaller (#393).
- Kubernetes enforces every quota of a namespace, so the tightest unscoped quota binds: a namespace commits the smallest
  bound among its unscoped quotas, never their sum. Its use (`status.used`) is the binding quota's.
- A scoped quota (`spec.scopes` or `spec.scopeSelector`) bounds only the pods its scope selects, not the namespace: it is left
  out of the totals and counted in `scoped_quotas`.
- An unscoped quota whose every hard name of a resource cmapi cannot read counts that resource at the namespace's live
  requests, its `status.used` (docs/02, "Accuracy controls"; #1175). While it has no use that cmapi can read, it is counted
  in `uncounted`, and the cluster's commitment is not known: never more headroom than exists. Each reader that sums the
  totals checks `uncounted` on the totals it sums, never on an earlier read.
- A quantity above LARGEST (2**63-1) is one that cmapi cannot read, for every reader (`read_quantity`, #1174).

`recount` computes the same totals from the quotas in one pass; the ledger's property test holds the incremental totals to it.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from decimal import Context, Decimal
from typing import Any, Iterable, Mapping

from cmapi.core.tiers import REQUEST_KEYS, binding_hard as binding_hard, qty

RESOURCES = ("cpu", "memory")
LIST_KEYS = ("requests.cpu", "requests.memory", "pods")          # the three keys that the quota list shows
MANAGED = "cmapi.net/managed"


NANO = 9                                    # qty() is exact to 1e-9 of the unit, so nano-units are exact integers
# The largest quantity that cmapi reads, of CPU, memory, pods or any other key (#1174). Kubernetes documents it as the
# largest quantity: "no quantity may represent a number greater than 2^63-1 in magnitude" (apimachinery v0.34.0,
# pkg/api/resource/quantity.go). Its parser caps only a quantity with a binary suffix there ("8Ei" is stored as
# 9223372036854775807) and keeps a larger decimal one ("1e400" is stored as "10e399"), so one can arrive. Kubernetes' own
# int64 readers do not hold it ("The int64 accessors round and may overflow", the same file on master), and nobody has
# 2**63 cores, bytes or pods. Each reader of cmapi once had its own idea of too large: a float failed at 1e400, the
# totals at 1e5000, the nano-units at 1e999991.
LARGEST = Decimal(2**63 - 1)


def read_quantity(value: Any) -> Decimal | None:
    """A quantity, or None for one that cmapi cannot read: not a quantity, or above LARGEST. Every reader of a quantity
    that a cluster or Git holds calls this, so they all agree on which values are read; each one handles None as it handles
    `12x`. The comparison costs nothing for a long value: qty does not write out its digits (#1174: 3.7 s for 1e200000)."""
    try:
        parsed = qty(value)
    except ValueError:
        return None
    return parsed if parsed <= LARGEST else None


def nano_units(value: Any) -> int | None:
    """A quantity in nano-units (nano-cores, nano-bytes), or None for a value that is not one (the API server validates `hard`,
    so only a malformed fake has one). Integers keep every sum exact: a Decimal sum is rounded past 28 digits."""
    parsed = read_quantity(value)
    return int(parsed.scaleb(NANO)) if parsed is not None else None


def amount(nano: int) -> Decimal:
    """Nano-units back to the unit (cores, bytes), exactly: the context holds every digit of the integer."""
    return Decimal(nano).scaleb(-NANO, context=Context(prec=max(28, len(str(abs(nano))))))


@dataclass(frozen=True, slots=True)
class Bound:
    """What one quota bounds of one resource: the smallest hard value of its names, and the use it reports for that name, in
    nano-units."""
    hard: int
    used: int | None                         # None: the quota's status has no `used` for the name yet


@dataclass(frozen=True, slots=True)
class QuotaFacts:
    """What the ledger keeps of one managed quota."""
    namespace: str
    scoped: bool
    list_usage: float                         # the largest used/hard of LIST_KEYS, over the keys that cmapi can read
    list_unread: tuple[str, ...]              # the keys of LIST_KEYS, and the cpu and memory aliases, that cmapi cannot read
    bounds: tuple[Bound | None, Bound | None]     # cpu, memory; None when the quota bounds neither name, or is `waiting`
    # Of an unscoped quota, the resources that it names and cmapi reads no hard name of:
    at_requests: tuple[str, ...] = ()             # those counted at the namespace's live requests
    waiting: tuple[str, ...] = ()                 # those with no live requests that cmapi can read: not counted yet

    @property
    def uncounted(self) -> bool:
        """Whether the quota cannot be counted yet: the commitment of its cluster is then not known."""
        return bool(self.waiting)


def is_scoped(spec: Mapping[str, Any]) -> bool:
    """Whether a quota bounds only the pods of a scope: `scopes`, or `scopeSelector` with an expression (docs/16: "Empty scopes
    and no selector expressions mean unscoped")."""
    return bool(spec.get("scopes")) or bool((spec.get("scopeSelector") or {}).get("matchExpressions"))


def _live_requests(used: Mapping[str, Decimal | None], keys: Iterable[str]) -> int | None:
    """The first use that `keys` report, in nano-units. Both names of a resource report the same sum of pod requests."""
    for k in keys:
        if (u := used.get(k)) is not None:
            return int(u.scaleb(NANO))
    return None


def _bound(hard: Mapping[str, Decimal | None], used: Mapping[str, Decimal | None],
           resource: str) -> tuple[Bound | None, bool]:
    """What the quota bounds of `resource`, and whether cmapi reads no hard name of it. `hard` holds each name that the quota
    sets, None for one cmapi cannot read. (None, True): no hard name and no live requests that cmapi can read."""
    names = [k for k in REQUEST_KEYS[resource] if k in hard]
    if not names:
        return None, False
    readable = [(int(b.scaleb(NANO)), k) for k in names if (b := hard[k]) is not None]
    if not readable:
        # docs/02: "a quota cmapi cannot parse counts at the namespace's live requests". Both names report the same sum of
        # pod requests; where they differ, the larger counts, so a name whose report lags hides nothing (F7).
        reported = [u for k in REQUEST_KEYS[resource] if (u := used.get(k)) is not None]
        if not reported:
            return None, True
        live = int(max(reported).scaleb(NANO))
        return Bound(live, live), True
    # A readable name binds even beside an unreadable one: Kubernetes enforces both, so the namespace commits no more than it.
    value, key = min(readable, key=lambda bk: bk[0])
    # The binding name's use; the other name stands in while the first is absent.
    return Bound(value, _live_requests(used, (key, *REQUEST_KEYS[resource]))), False


def _list_usage(hard: Mapping[str, Decimal | None], used: Mapping[str, Decimal | None], *,
                scoped: bool) -> tuple[float, tuple[str, ...]]:
    """The list's use, and the keys it could not read. The list uses the three literal keys, even when a CPU or memory alias
    binds the ledger more tightly; an alias that cmapi cannot read is named all the same.

    A key whose hard or used quantity cmapi cannot read (None) is left out of the use and named, so its row says so and the
    other rows are unchanged (#1159). docs/02, "Quotas and LimitRanges, free-form": "a key that cmapi does not interpret is
    shown raw, left out of the maths, and reported". The division is safe: a quantity that is read is at most LARGEST, and
    one that is not 0 is at least one nano-unit, so the ratio is below 1e28."""
    usage, unread = 0.0, []
    for k in LIST_KEYS:
        limit, consumed = hard.get(k, 0), used.get(k, 0)
        if limit is None or consumed is None:          # named even with no positive limit (review of PR #1172, F2)
            unread.append(k)
        elif limit:
            usage = max(usage, float(consumed / limit))
    # The aliases are not shown on the list, but capacity counts them, so one that cmapi cannot read is named too (#1175).
    # Capacity leaves a scoped quota out, so its aliases are not named: its row is as it was (review of PR #1177, F5).
    if not scoped:
        unread += [k for k in ("cpu", "memory") if (k in hard and hard[k] is None) or (k in used and used[k] is None)]
    return usage, tuple(unread)


def quota_facts(obj: Mapping[str, Any]) -> QuotaFacts | None:
    """The facts of a quota that cmapi manages, or None for any other quota."""
    meta = obj.get("metadata") or {}
    if (meta.get("labels") or {}).get(MANAGED) != "true":
        return None
    namespace = str(meta.get("namespace") or "")
    # A spec or spec.hard that is not a mapping is unknown, as an unread quantity is: the quota may still bind live, so the
    # cluster's commitment is not known until it can be read (#1211). A null is a field left out.
    spec = obj.get("spec")
    if spec is None:
        spec = {}
    if not isinstance(spec, Mapping):
        return QuotaFacts(namespace, False, 0.0, ("spec",), (None, None), waiting=RESOURCES)
    hard = spec.get("hard")
    if hard is None:
        hard = {}
    if not isinstance(hard, Mapping):
        scoped = is_scoped(spec)
        return QuotaFacts(namespace, scoped, 0.0, ("spec.hard",), (None, None), waiting=() if scoped else RESOURCES)
    used = (obj.get("status") or {}).get("used") or {}
    keys = ("requests.cpu", "cpu", "requests.memory", "memory", "pods")
    parsed_hard = {k: read_quantity(hard[k]) for k in keys if k in hard}
    parsed_used = {k: read_quantity(used[k]) for k in keys if k in used}
    scoped = is_scoped(spec)
    bounds: list[Bound | None] = []
    at_requests: list[str] = []
    waiting: list[str] = []
    for resource in RESOURCES:
        bound, no_hard = _bound(parsed_hard, parsed_used, resource)
        bounds.append(bound)
        if scoped or not no_hard:               # a scoped quota is left out of the totals: it counts and waits for nothing
            continue
        if bound is None:
            waiting.append(resource)
        else:
            at_requests.append(resource)
    return QuotaFacts(namespace, scoped, *_list_usage(parsed_hard, parsed_used, scoped=scoped),
                      (bounds[0], bounds[1]), tuple(at_requests), tuple(waiting))


@dataclass(frozen=True, slots=True)
class NamespaceFigures:
    """One namespace's share of the totals: per resource, the binding (smallest) unscoped bound."""
    bounds: tuple[Bound | None, Bound | None]
    uncounted: int = 0                            # its unscoped quotas that cannot be counted yet (QuotaFacts.uncounted)


def namespace_figures(quotas: Iterable[QuotaFacts]) -> NamespaceFigures | None:
    """The namespace's committed quota and its use, or None when it has no unscoped managed quota (it then commits nothing)."""
    unscoped = [q for q in quotas if not q.scoped]
    if not unscoped:
        return None
    out: list[Bound | None] = []
    for i in range(len(RESOURCES)):
        bounds = [q.bounds[i] for q in unscoped if q.bounds[i] is not None]
        # The smallest hard binds. Among equal ones: one that reports its use, so a quota whose status lags does not hide it,
        # then the larger use. Every unscoped quota charges the same pods, so their uses differ only while a status lags; the
        # larger is the conservative one, and the choice never depends on the order the quotas arrived in.
        out.append(min(bounds, key=lambda b: (b.hard, b.used is None, -(b.used or 0)), default=None))
    return NamespaceFigures((out[0], out[1]), sum(q.uncounted for q in unscoped))


@dataclass(frozen=True)
class LedgerTotals:
    """The totals of a cluster at one moment, in cores and bytes, exact."""
    committed: dict[str, Decimal]                 # resource -> the sum of each namespace's binding bound
    used: dict[str, Decimal]                      # resource -> the sum of the binding quotas' `status.used`, where reported
    used_missing: dict[str, int]                  # resource -> namespaces whose binding quota reports no use: `used` is partial
    namespaces: int                               # namespaces with an unscoped managed quota
    scoped_quotas: int                            # managed quotas left out because they are scoped
    uncounted: int = 0                            # unscoped managed quotas that cannot be counted yet: while it is not 0,
    #                                               `committed` is not the cluster's commitment, and no reader may sum it

    def quota_used(self, resource: str) -> Decimal | None:
        """The use within the managed quotas, or None when any binding quota has not reported its use: never a partial sum."""
        return None if self.used_missing[resource] else self.used[resource]


def totals_of(facts: Iterable[QuotaFacts]) -> LedgerTotals:
    """The totals of a set of quota facts in one pass: the definition that the ledger keeps incrementally."""
    by_ns: dict[str, list[QuotaFacts]] = {}
    scoped = 0
    for f in facts:
        by_ns.setdefault(f.namespace, []).append(f)
        scoped += f.scoped
    acc = _Acc()
    for quotas in by_ns.values():
        acc.add(namespace_figures(quotas), 1)
    return acc.totals(scoped)


def recount(quotas: Iterable[Mapping[str, Any]]) -> LedgerTotals:
    """The totals from the raw quotas of a cluster, recounted from scratch."""
    return totals_of(f for q in quotas if (f := quota_facts(q)) is not None)


@dataclass
class _Acc:
    committed: list[int] = field(default_factory=lambda: [0, 0])              # nano-units
    used: list[int] = field(default_factory=lambda: [0, 0])
    missing: list[int] = field(default_factory=lambda: [0, 0])
    namespaces: int = 0
    uncounted: int = 0

    def add(self, figures: NamespaceFigures | None, sign: int) -> None:
        if figures is None:
            return
        self.namespaces += sign
        self.uncounted += sign * figures.uncounted
        for i, b in enumerate(figures.bounds):
            if b is None:
                continue
            self.committed[i] += sign * b.hard
            if b.used is None:
                self.missing[i] += sign
            else:
                self.used[i] += sign * b.used

    def totals(self, scoped: int) -> LedgerTotals:
        return LedgerTotals({r: amount(n) for r, n in zip(RESOURCES, self.committed)},
                            {r: amount(n) for r, n in zip(RESOURCES, self.used)},
                            dict(zip(RESOURCES, self.missing)), self.namespaces, scoped, self.uncounted)


class CapacityLedger:
    """The running totals of one cluster's managed quotas, fed by its WatchCache's `admit` and `dropped` hooks.

    Both hooks run on the watch thread under the cache's lock; the ledger has its own lock, so a read never waits on a list.
    Each change recounts only the namespace of the quota (a handful of quotas), so an event costs O(1) in the cluster's size."""

    KIND = "ResourceQuota"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._quotas: dict[str, QuotaFacts] = {}                  # cache key -> facts, managed quotas only
        self._keys: dict[str, set[str]] = {}                      # namespace -> its managed quotas' keys
        self._figures: dict[str, NamespaceFigures] = {}           # namespace -> its share of the totals
        self._acc = _Acc()
        self._scoped = 0

    # ---- the cache's hooks
    def admit(self, kind: str, key: str, value: Any) -> Any:
        if kind == self.KIND:
            facts = quota_facts(value)
            self._put(key, facts)
            if facts is not None:
                return {**value, "_listUsage": facts.list_usage, "_listUnread": facts.list_unread,
                        "_atRequests": facts.at_requests, "_waiting": facts.waiting}
        return value

    def dropped(self, kind: str, key: str) -> None:
        if kind == self.KIND:
            self._put(key, None)

    def _put(self, key: str, facts: QuotaFacts | None) -> None:
        with self._lock:
            old = self._quotas.pop(key, None)
            touched: set[str] = set()
            if old is not None:
                self._keys[old.namespace].discard(key)
                self._scoped -= old.scoped
                touched.add(old.namespace)
            if facts is not None:
                self._quotas[key] = facts
                self._keys.setdefault(facts.namespace, set()).add(key)
                self._scoped += facts.scoped
                touched.add(facts.namespace)
            for ns in touched:
                self._acc.add(self._figures.pop(ns, None), -1)
                keys = self._keys.get(ns)
                if not keys:
                    self._keys.pop(ns, None)
                    continue
                figures = namespace_figures(self._quotas[k] for k in keys)
                if figures is not None:
                    self._figures[ns] = figures
                    self._acc.add(figures, 1)

    # ---- reads
    def namespace_committed(self, namespace: str) -> dict[str, Decimal]:
        """What one namespace adds to `committed` now, per resource, in cores and bytes: 0 for a resource it does not bound."""
        with self._lock:
            figures = self._figures.get(namespace)
        return _committed(figures)

    def totals(self) -> LedgerTotals:
        with self._lock:
            return self._acc.totals(self._scoped)

    def snapshot(self, namespaces: Iterable[str]) -> tuple[LedgerTotals, dict[str, dict[str, Decimal]]]:
        """The totals and what each of `namespaces` commits, at one watch event. The capacity check tells a hold that the
        ledger shows from these: read apart, a quota admitted between the two reads is in neither the totals nor the hold
        (#725 review)."""
        with self._lock:
            return self._acc.totals(self._scoped), {ns: _committed(self._figures.get(ns)) for ns in namespaces}


def _committed(figures: NamespaceFigures | None) -> dict[str, Decimal]:
    bounds = figures.bounds if figures else (None, None)
    return {r: amount(b.hard) if b else Decimal(0) for r, b in zip(RESOURCES, bounds)}
