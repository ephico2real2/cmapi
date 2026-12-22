"""CapacityBackend adapters (core/ports.py).

SimulatedCapacity is the plan's capacity check. The cluster's size is clusters.yaml `simulatedCapacity` when set, else the
fresh allocatable of the nodes that count (`cluster_size`): the size placement ranks on, so a cluster placement ranks is one
the create's check finds room on (#21, decision D3; the owner kept simulatedCapacity as the only size until #21, 2026-11-18,
docs/reviews/2026-11-18-issue-302-capacity/design-capacity-arbitration.md). The commitment comes from the cluster's quota
ledger (core/capacity_ledger.py), which the watch cache keeps as each ResourceQuota arrives: per namespace the smallest
unscoped managed quota, scoped quotas left out (#302). It answers fresh=True only while the size and that quota list are
current: with no size, no cache, ResourceQuotas not listed yet, or a stale watch of either, the answer is unknown, never a
ratio over 0 (#393).

The check also counts the capacity that open requests hold (#62; docs/01, "Quota headroom = allocatable × overcommit −
committed − reserved"): each request with an increase holds it in capacity_reservations from its submit until it leaves the
lifecycle's holding states (RequestRepo.move), and a hold stops counting once the ledger shows the namespace's new quota, so
nothing is counted twice. The hold is taken in the transaction that checks it, under the cluster's lock (`reserve`), so two
requests cannot both take the last headroom.

The hold of a restore (a revert, a rebuild) is the one exception to a stored amount: its increase is over whatever quota is
live, so each read counts it from its target, `max(target - live, 0)` (`held`, #1221).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any, Iterable, Mapping

from sqlalchemy.orm import Session

from cmapi.core.capacity import RESOURCES, CapacitySettings, limit_of
from cmapi.core.capacity_ledger import CapacityLedger, LedgerTotals
from cmapi.core.clients.kube import WatchCache
from cmapi.core.db.models import CapacityReservationRow
from cmapi.core.db.repo import ReservationRepo, utcnow
from cmapi.core.errors import Problem
from cmapi.core.ports import CapacityResult
from cmapi.core.registry import ClusterRegistry, ClusterState
from cmapi.core.tiers import qty


@dataclass(frozen=True)
class QuotaRead:
    """What can be said of one cluster's committed quota: the plan's check and GET /api/v1/capacity read it here, so they agree
    on what is known."""
    state: str                                  # ok, loading, forbidden, stale or unreachable
    detail: str | None
    last_good: float | None                     # the ResourceQuota kind's last good read
    totals: LedgerTotals | None                 # with ok, and the last ones read with stale; None otherwise
    ledger: CapacityLedger | None = None        # with ok: what each namespace commits, to tell an observed hold


def read_quotas(registry: ClusterRegistry, cluster_id: str) -> QuotaRead:
    try:
        cache, ledger = registry.quota_watch(cluster_id)
    except Problem as exc:
        return QuotaRead("unreachable", f"no watch cache for this cluster: {exc.detail}", None, None)
    return _read_cached_quotas(cache, ledger)


def read_snapshot_quotas(st: ClusterState) -> QuotaRead:
    cache, ledger = st.cache, st.ledger
    if cache is None:
        detail = f"{st.cluster_id} is {st.status}: {'; '.join(st.findings)}"
        return QuotaRead("unreachable", f"no watch cache for this cluster: {detail}", None, None)
    return _read_cached_quotas(cache, ledger)


def uncounted_detail(count: int) -> str:
    """Why the commitment is not known while `count` quotas cannot be counted (LedgerTotals.uncounted, #1175). A quota whose
    CPU or memory cmapi cannot read counts at the namespace's live requests, and these have none that cmapi can read: no
    headroom is shown, ranked or approved over a guess."""
    return (f"{count} managed ResourceQuota(s) have a spec or spec.hard that is not a mapping, or a CPU or memory hard "
            "value that cmapi cannot read and no readable status.used for it: capacity is unknown until cmapi can count them")


def _read_cached_quotas(cache: WatchCache, ledger: CapacityLedger | None) -> QuotaRead:
    stale, last = cache.kind_stale("ResourceQuota")
    status, error = cache.kind_error("ResourceQuota")
    if status in (401, 403):
        # The API server refuses the reader (a revoked grant, a rotated token): no relist can succeed, so the items held from
        # before are not current, however recent their last good read. Transient errors stay bounded by the relist window
        # instead, so a dropped watch does not flap the answer.
        return QuotaRead("forbidden", f"the API server refuses the reader's ResourceQuota reads ({status}): {error}", last, None)
    if last is None:
        return QuotaRead("loading", "the cluster's ResourceQuotas have not listed yet" + (f": {error}" if error else ""), None,
                         None)
    if ledger is None:
        return QuotaRead("loading", "the cluster's quota ledger has not started", last, None)
    totals = ledger.totals()
    if totals.uncounted:
        return QuotaRead("loading", uncounted_detail(totals.uncounted), last, None)
    if stale:
        return QuotaRead("stale", f"the ResourceQuota watch is stale: no good read for over {cache.RELIST_SECONDS}s", last,
                         totals)
    return QuotaRead("ok", None, last, totals, ledger)


@dataclass(frozen=True)
class CapacityHold:
    """What a request holds on its cluster: the increase its plan was checked for (cores, bytes, pods) and the namespace's
    binding quota after it, which tells when the cluster's ledger shows the change (`observed`)."""
    namespace: str
    cpu: Decimal
    memory: Decimal
    pods: int
    target_cpu: Decimal | None
    target_memory: Decimal | None
    restore: bool = False

    @staticmethod
    def of(namespace: str, deltas: Mapping[str, Decimal], target: Mapping[str, Decimal | None], *,
           restore: bool = False) -> CapacityHold | None:
        """The hold of a plan, or None when it raises neither CPU nor memory: a decrease, a delete or a label change holds
        nothing. `deltas` are the ones the check was asked about, `target` the binding hard values after the change.

        `restore`: the hold of a restore (a revert, a rebuild), whose increase is over the live quota and not over Git's.
        The live quota can change at any watch event, so the increase is sized from `target` each time it is read: at
        submit (reserve_check, #1216), by every later check (`held`) and at approval (`confirm`, #1221). So a restore with a
        target keeps its hold even when the increase is 0 now."""
        cpu, memory = max(deltas.get("cpu", Decimal(0)), Decimal(0)), max(deltas.get("memory", Decimal(0)), Decimal(0))
        if cpu <= 0 and memory <= 0 and not (restore and any(target.values())):
            return None
        return CapacityHold(namespace, cpu, memory, max(int(deltas.get("pods", 0)), 0), target.get("cpu"), target.get("memory"),
                            restore)


def _ceil(value: Decimal, places: int) -> Decimal:
    """Rounded up to the column's scale, so a stored hold is never smaller than the increase it was checked for."""
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_CEILING)


def _floor(value: Decimal, places: int) -> Decimal:
    """Rounded down to the column's scale, so the exact quota, once live, reaches a stored target (1.1Gi is 1181116006.4
    bytes: rounded up, the ledger's exact figure would never reach it, and the hold would be counted beside the quota)."""
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_FLOOR)


def held(rows: Iterable[CapacityReservationRow], live: Mapping[str, Mapping[str, Decimal]]) -> dict[str, Decimal]:
    """What the holds add to the cluster's commitment, per resource. `live`: what each held namespace commits, read in the
    same ledger snapshot as the totals (CapacityLedger.snapshot). A hold whose namespace the ledger already shows at its
    target binds there now (docs/02: "Committed quota counts it from then on, so it is never counted twice"). Each reader
    decides this from its own watch, and nothing is written: another API pod or the worker, whose watch may be behind, still
    counts the hold until the lifecycle releases it (#725 review).

    The hold of a restore (`restore`) adds what the restore would raise now: its target less the live quota, never below 0.
    Its stored amount was right only at submit: when the live quota drops afterwards, the restore raises more (#1221)."""
    out = {"cpu": Decimal(0), "memory": Decimal(0)}
    for r in rows:
        shown = live.get(r.namespace) if r.namespace else None
        for res, amount, target in (("cpu", Decimal(r.cpu), r.target_cpu), ("memory", Decimal(r.memory), r.target_memory)):
            if shown is None or target is None:
                out[res] += amount                  # nothing to compare with: a placement, or a quota without this resource
            elif r.restore:
                out[res] += max(Decimal(target) - shown[res], Decimal(0))
            elif shown[res] < Decimal(target):
                out[res] += amount
    return out


def restore_target(hold: CapacityHold | CapacityReservationRow) -> dict[str, Decimal]:
    """What the namespace commits once a restore is live, for the check's `target`. A resource without a target commits 0."""
    return {"cpu": Decimal(hold.target_cpu or 0), "memory": Decimal(hold.target_memory or 0)}


def cluster_size(st: ClusterState) -> tuple[dict[str, Decimal] | None, str | None]:
    """The size that the plan's check and placement measure against, and its basis: simulatedCapacity, else the allocatable
    of the nodes that count while their watch is fresh. The Capacity tab (plugins/capacity/router.py, cluster_view) shows a
    stale node read too, marked stale; a check that may auto-approve does not decide on it."""
    p = st.policy
    if p and p.simulated_capacity:
        return {r: qty(p.simulated_capacity[r]) for r in RESOURCES}, "simulated"
    nodes = st.nodes
    snap = nodes.snapshot() if nodes is not None and st.status == "connected" else None
    if snap is not None and snap.state == "ok" and snap.counted and snap.cpu and snap.memory:
        return {"cpu": snap.cpu, "memory": snap.memory}, "allocatable"
    return None, None


class SimulatedCapacity:
    def __init__(self, registry: ClusterRegistry, settings: CapacitySettings, db: Any = None):
        # db: the cmapi database whose capacity_reservations the check counts. None only in a test that builds the backend
        # alone; such a backend counts no holds and cannot reserve.
        self.registry, self.settings, self.db = registry, settings, db

    def check(self, cluster_id: str, environment: str, cpu_delta: float, memory_delta: float, *,
              session: Session | None = None, exclude: str | None = None,
              exclude_placement: str | None = None, namespace: str | None = None,
              target: Mapping[str, Decimal] | None = None) -> CapacityResult:
        """Whether `cpu_delta` cores and `memory_delta` bytes more fit the cluster, after its committed quota and the active
        holds of open requests and placements. `session`: read the holds in the caller's transaction (submit, a job that holds
        a row lock), never a second pooled session there (#695, #696). `exclude`: leave out this request's own hold;
        `exclude_placement`: the unclaimed placement that a create claims, whose amount is the delta (#21).

        `namespace`: the namespace that the deltas change; a hold on it is not counted. Only the open request on that
        namespace can hold there (the Reservation states lie within the namespace lock's, core/lifecycle.py), and its hold
        and these deltas are both sized from the quota that Git holds (#710): two alternative increases of one namespace,
        never both. A submit for the namespace is refused 409 change-pending until that request ends, and its hold with it.
        Counted together, a plan of payments-dev to medium beside its open change to large weighed 40 cores where either
        outcome is 32 or 16 (#725, CI's recorded plan). A placement's hold has no namespace until a create claims it, so it
        always counts here.

        `target`: the cores and bytes that `namespace` would commit after the change (POST /capacity:check or a restore).
        The check adds the increase from what the namespace commits now to `target`, and returns
        it as `increase`. It reads what the namespace commits in the ledger snapshot that it sums: read by the caller
        beforehand, a quota event in between left an increase that did not match the total it was added to (#1180)."""
        if target is not None and namespace is None:
            raise ValueError("target is the size of `namespace`: a check with target needs the namespace")
        st = self.registry.get(cluster_id)
        size, basis = cluster_size(st)
        if not size:
            return CapacityResult("unknown", False, None,
                                  {"reason": "no simulatedCapacity, and no fresh allocatable of counted nodes, for this cluster"})
        read = read_quotas(self.registry, cluster_id)
        if read.state != "ok" or read.totals is None or read.ledger is None:
            return CapacityResult("unknown", False, None, {"reason": read.detail, "source": basis,
                                                           "clusterId": cluster_id})
        # The holds first, then the totals and the held namespaces in one ledger snapshot: a quota that lands meanwhile is
        # then either committed or held, never neither (#725 review).
        rows = [r for r in self._holds(cluster_id, session, exclude, exclude_placement)
                if namespace is None or r.namespace != namespace]
        names = {r.namespace for r in rows if r.namespace}
        if target is not None:
            names.add(namespace)
        totals, live = read.ledger.snapshot(names)
        if totals.uncounted:
            # These totals are the ones summed below, read after `read_quotas` looked: a watch event in between can leave a
            # quota uncounted, and the sum would then show headroom that is not there (review of PR #1177, F1).
            return CapacityResult("unknown", False, None, {"reason": uncounted_detail(totals.uncounted), "source": basis,
                                                           "clusterId": cluster_id})
        reserved = held(rows, live)
        env = self.settings.for_cluster(environment, st.policy.placement if st.policy else None)
        deltas = {"cpu": Decimal(str(cpu_delta)), "memory": Decimal(str(memory_delta))}
        increase = None
        if target is not None:
            increase = {r: max(target[r] - live[namespace][r], Decimal(0)) for r in RESOURCES}
            deltas = {r: deltas[r] + increase[r] for r in RESOURCES}
        ratios = {r: (totals.committed[r] + reserved[r] + deltas[r]) / limit_of(size[r], env.overcommit[r])
                  for r in deltas}
        worst = max(ratios, key=ratios.get)
        r = float(ratios[worst])                                   # compared as before #302, in floats
        status = "exceeded" if r > 1 else "warn" if r >= float(env.warn) else "fits"
        over = tuple(res for res in RESOURCES if float(ratios[res]) > 1)
        return CapacityResult(status, True, worst, {k: round(float(v), 3) for k, v in ratios.items()} |
                              # Reported rounded up: a restore's hold can be a fraction of a millicore or of a byte, and
                              # a hold that counts is never shown as 0 (the review of #1221, F2). The sum above is exact.
                              {"reserved": {"cpu": float(_ceil(reserved["cpu"], 3)),
                                            "memory": int(_ceil(reserved["memory"], 0))},
                               "source": basis, "clusterId": cluster_id}, increase, over)

    def _holds(self, cluster_id: str, session: Session | None, exclude: str | None,
               exclude_placement: str | None = None) -> list[CapacityReservationRow]:
        if session is not None:
            return ReservationRepo(session).active(cluster_id, exclude=exclude, exclude_placement=exclude_placement)
        if self.db is None:
            return []
        with self.db.session() as s:
            rows = ReservationRepo(s).active(cluster_id, exclude=exclude, exclude_placement=exclude_placement)
            s.expunge_all()                                        # read after the session closes
            return rows

    def placement(self, placement_id: str) -> CapacityReservationRow | None:
        """A placement's hold while it is active and unclaimed (#21): what a create with `placementId` turns into its own."""
        if self.db is None:
            return None
        with self.db.session() as s:
            row = ReservationRepo(s).placement(placement_id)
            s.expunge_all()
            return row

    def reserve_check(self, session: Session, cluster_id: str, environment: str, hold: CapacityHold, *,
                      placement_id: str | None = None) -> CapacityResult:
        """The check of a hold against the cluster as it is now, under the cluster's lock in the caller's transaction, which
        then takes the hold (`reserve`) before it commits: so a concurrent submit waits, and then counts it (docs/02,
        Placement, "Reservations"). Raises 422 capacity-exceeded when a resource it raises no longer fits (refuse_raised).
        Returns the check, which the plan takes as its own: other holds may have been taken since the plan."""
        ReservationRepo(session).lock_cluster(cluster_id)
        if hold.restore:
            # A restore is sized over the live quota in the very snapshot this check sums (#718, #1216).
            cap = self.check(cluster_id, environment, 0, 0, session=session, namespace=hold.namespace,
                             target=restore_target(hold))
            refuse_raised(cap, cap.increase)
        else:
            # A plan keeps its increase over Git (#710). A create claiming a placement replaces the placement's hold.
            cap = self.check(cluster_id, environment, float(hold.cpu), float(hold.memory), session=session,
                             exclude_placement=placement_id, namespace=hold.namespace)
            refuse_raised(cap, {"cpu": hold.cpu, "memory": hold.memory})
        return cap

    def reserve(self, session: Session, request_id: str, cluster_id: str, hold: CapacityHold, term: timedelta, *,
                placement_id: str | None = None) -> None:
        """Take the hold of a recorded request, after `reserve_check` in the same transaction. The hold's amounts are rounded up
        to the columns' scale (millicores, bytes), never down; its targets down, so that the live quota reaches them. A
        restore's targets are rounded up instead: its increase is read as target less live, and a target rounded down
        counted less than the restore raises (31.9995 cores stored as 31.999; the review of #1221, F1). With
        `placement_id`, the placement's hold becomes the request's (#21). The plan and the submit are one call, so a placement
        that another create claimed or that lapsed in between refuses this one with 422 placement-not-found, and the caller's
        transaction, the request's row with it, is undone: a placement serves one create."""
        repo = ReservationRepo(session)
        repo.reclaim(cluster_id)
        now = utcnow()
        round_target = _ceil if hold.restore else _floor
        row = CapacityReservationRow(
            request_id=request_id, cluster_id=cluster_id, namespace=hold.namespace, cpu=_ceil(hold.cpu, 3),
            memory=int(_ceil(hold.memory, 0)), pods=hold.pods,
            target_cpu=None if hold.target_cpu is None else round_target(hold.target_cpu, 3),
            target_memory=None if hold.target_memory is None else int(round_target(hold.target_memory, 0)),
            restore=hold.restore, created_at=now, expires_at=now + term)
        if placement_id is None:
            repo.hold(row)
        elif not repo.claim(placement_id, row):
            raise Problem.unprocessable("placement-not-found", f"No active placement {placement_id}: another create used it, "
                                                               "or it expired. Place again.")

    def confirm(self, session: Session, request_id: str, cluster_id: str, environment: str) -> CapacityResult | None:
        """The check again for a request that enters approved ("The count is met (auto or :approve) and capacity still
        fits", docs/01; "checked again when approved", docs/01, Quota changes): its own hold against the cluster as it is
        now. Raises 422 capacity-exceeded when a resource the request raises no longer fits (refuse_raised), and the caller's
        transaction, the approval or the :retry with it, is undone. None when the request holds nothing.

        A restore is sized again here, as at submit: its increase from the quota that is live now to its target (#1221).
        One that raises nothing now is not refused, as before #1221, when it held nothing: it adds nothing to the cluster."""
        repo = ReservationRepo(session)
        own = repo.of(request_id)
        if own is None:
            return None
        repo.lock_cluster(cluster_id)
        if read_quotas(self.registry, cluster_id).ledger is None:
            return None                       # not known: a person approved, and only auto-approval waits on a known answer
        if own.restore:
            # As reserve_check: the check leaves out the hold on this namespace and adds the increase to the target instead.
            cap = self.check(cluster_id, environment, 0, 0, session=session, namespace=own.namespace,
                             target=restore_target(own))
            refuse_raised(cap, cap.increase)
        else:
            # Its own hold is active (RequestRepo.move took it again if it had lapsed): counted with every other hold, in the
            # check's one snapshot, and not counted a second time as a delta.
            cap = self.check(cluster_id, environment, 0, 0, session=session)
            refuse_raised(cap, {"cpu": own.cpu, "memory": own.memory})
        return cap

    def release(self, session: Session, request_id: str, why: str) -> int:
        return ReservationRepo(session).release(request_id, why)


def refuse_raised(cap: CapacityResult, raised: Mapping[str, Decimal] | None) -> None:
    """422 capacity-exceeded when the change raises a resource that the cluster would commit over its limit. `raised`: what
    the change adds per resource (None: nothing sized). Each resource is judged on its own, as Kubernetes' quota admission
    does: it compares the new usage, masked to the resources that the request increases, with each one's own hard limit
    (apiserver, admission/plugin/resourcequota/controller.go, v1.35.0, L611-L617). So on a cluster over its limit, a change
    that raises nothing, or raises only resources that still fit, is not refused; its check still says exceeded (#1223)."""
    for res in cap.over:
        if (raised or {}).get(res, 0) > 0:
            raise Problem.unprocessable("capacity-exceeded", f"{res} would exceed the cluster", capacity=dict(cap.detail))
