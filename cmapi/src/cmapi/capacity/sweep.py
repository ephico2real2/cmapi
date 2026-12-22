"""The daily usage sweep and the verdicts it stores (#310; docs/03, "Running the sweep", "Data model and API").

    "Off-peak in each cluster's region, one cluster at a time ... One evaluation instant per sweep, so all of a cluster's
    measures describe the same window ... A failed or warned query gives that cluster's namespaces insufficient-data for the
    day, never a zero ... Only the day's verdicts, with their numbers, and the recommendations are stored."

The worker runs it once a day (jobs/usage_sweep.py), in the embedded mode of docs/01. GET /api/v1/quotas reads the latest
sweep of each cluster in one query and joins it in memory (docs/01, Lists: "Rows come from the watch cache joined in memory
with the latest verdicts ... nothing calls Thanos and nothing queries the database per row"). A missed sweep leaves the
previous day's verdicts in place, with their day (docs/02, "When it is down").

The quota and the requests now come from the watch cache, not Thanos (docs/03: "Quota comes from the API, not Thanos"):
per namespace, the smallest hard of its unscoped ResourceQuotas ("the effective hard value is the minimum across them,
never the sum"), scoped quotas left out ("It is reported separately and left out of the effective value").
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Mapping, NamedTuple

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from cmapi.capacity.thanos import MetricsUnavailable
from cmapi.capacity.usage import QUOTA_KEYS, NamespaceUsage, UsageSource
from cmapi.capacity.verdicts import KINDS, AnalysisSettings, Headline, Verdict, headline, judge
from cmapi.core.capacity_ledger import read_quantity
from cmapi.core.db.models import AnalysisSweepRow, NamespaceVerdictRow
from cmapi.core.registry import ClusterState
from cmapi.core.tiers import qty

RETENTION_DAYS = 395                    # docs/03: namespace_verdicts "kept 13 months"
STEP = "5m"                             # docs/03: analysis.sweepStep, "5 minutes by default"
NO_SAMPLE = "Thanos has no running-pod sample of this namespace in the last 14 days."


def _unscoped(q: Mapping[str, Any]) -> bool:
    spec = q.get("spec") or {}
    return not spec.get("scopes") and not spec.get("scopeSelector")


class QuotaNow(NamedTuple):
    """One namespace's quota now, over its unscoped ResourceQuotas: CPU in cores, memory in bytes, and `pods` as the text that
    a recommendation keeps. A figure is None when no quota sets it, and also when cmapi cannot read it. `unread` tells the two
    apart, so a reader that judges by a figure looks there first (#1189)."""
    requests: dict[str, float | None]       # the largest status.used, by resource
    quotas: dict[str, float | None]         # the smallest spec.hard, by resource
    pods: str | None
    unread: dict[str, str]                  # cpu, memory or pods -> a sentence that names what cmapi cannot read


NO_QUOTA = QuotaNow({}, {}, None, {})


def _number(value: Any) -> float | None:
    """A quantity as a float, or None for one that cmapi cannot read. One that is read is at most 2**63-1 (read_quantity), so
    no sum or product of the analysis overflows a float."""
    parsed = read_quantity(value)
    return float(parsed) if parsed is not None else None


def _hard(q: Mapping[str, Any]) -> Mapping[str, Any]:
    return (q.get("spec") or {}).get("hard") or {}


def _used(q: Mapping[str, Any]) -> Mapping[str, Any]:
    return (q.get("status") or {}).get("used") or {}


def _unread(key: str, quotas: list[Mapping[str, Any]]) -> str:
    names = " or ".join(sorted(q["metadata"]["name"] for q in quotas))
    return f"cmapi cannot read the quantity of {key} in ResourceQuota {names}."


def _namespace_quota(quotas: list[Mapping[str, Any]]) -> QuotaNow:
    """The figures of one namespace's unscoped quotas. One value that cmapi cannot read may be the smallest hard or the
    largest use, so the values beside it decide nothing: the whole resource is unread, and the other resource is not. The
    sentence names the quotas that hold such a value, and no other."""
    requests: dict[str, float | None] = {}
    hards: dict[str, float | None] = {}
    unread: dict[str, str] = {}
    for r, key in QUOTA_KEYS.items():
        hard, used, bad = [], [], []
        for q in quotas:
            if key not in _hard(q):
                continue
            limit = _number(_hard(q)[key])
            reports = key in _used(q)
            use = _number(_used(q)[key]) if reports else None
            if limit is None or (reports and use is None):
                bad.append(q)
                continue
            hard.append(limit)
            if reports:
                used.append(use)
        if bad:
            unread[r] = _unread(key, bad)
            hard, used = [], []
        hards[r], requests[r] = min(hard, default=None), max(used, default=None)
    setting = [q for q in quotas if "pods" in _hard(q)]
    bad = [q for q in setting if read_quantity(_hard(q)["pods"]) is None]
    if bad:
        unread["pods"] = _unread("pods", bad)
        setting = []
    return QuotaNow(requests, hards, min((str(_hard(q)["pods"]) for q in setting), key=qty, default=None), unread)


def quota_now(cache: Any) -> dict[str, QuotaNow]:
    """The quota of each managed namespace, from the watch cache. Each namespace is read on its own, so a quantity that cmapi
    cannot read never touches another one (#1189)."""
    by_ns: dict[str, list[Mapping[str, Any]]] = {}
    for q in cache.all("ResourceQuota"):
        if _unscoped(q):
            by_ns.setdefault(q["metadata"]["namespace"], []).append(q)
    out: dict[str, QuotaNow] = {}
    for ns in cache.all("Namespace"):
        name = ns["metadata"]["name"]
        if (ns["metadata"].get("labels") or {}).get("cmapi.net/managed") != "true":
            continue
        out[name] = _namespace_quota(by_ns.get(name, []))
    return out


@dataclass(frozen=True)
class ClusterSweep:
    cluster_id: str
    day: date
    evaluated_at: datetime
    status: str                         # complete or failed
    detail: str | None
    verdicts: dict[str, list[Verdict]]  # namespace -> its verdicts
    environment: str = ""
    # What the verdicts were judged from, kept for the recommendations that follow them (capacity/recommend.py).
    usage: dict[str, NamespaceUsage] = field(default_factory=dict)
    inputs: dict[str, QuotaNow] = field(default_factory=dict)


def sweep_cluster(st: ClusterState, usage: UsageSource, analysis: AnalysisSettings, at: datetime) -> ClusterSweep | None:
    """One cluster's verdicts at the instant `at`. None when the cluster has no environment or no watch cache to name its
    namespaces: nothing is written, and its previous verdicts stay."""
    env = st.environment
    cache = st.cache                    # once: the registry clears it when the cluster drops (#402)
    if env is None or cache is None:
        return None
    t = analysis.of(env)
    namespaces = quota_now(cache)
    status, detail = "complete", None
    try:
        measured = usage.cluster(st.cluster_id, idle_days=t.idle_days, ceiling=t.quota_tight_at, at=at)
    except MetricsUnavailable as exc:
        status, detail = "failed", str(exc)[:500]
        failed = NamespaceUsage("insufficient-data", f"The usage sweep of {at:%Y-%m-%d} could not read Thanos: {detail}", None,
                                evaluated_at=at)
        measured = {ns: failed for ns in namespaces}
    verdicts, used = {}, {}
    for ns, quota in namespaces.items():
        u = measured.get(ns) or NamespaceUsage("insufficient-data", NO_SAMPLE, None, evaluated_at=at)
        verdicts[ns] = judge(env, t, u, quota.requests, quota.quotas, quota.unread)
        used[ns] = u
    return ClusterSweep(st.cluster_id, at.date(), at, status, detail, verdicts, env, used, namespaces)


class VerdictRepo:
    def __init__(self, session: Session):
        self.s = session

    def lock_cluster(self, cluster_id: str) -> None:
        """One sweep of a cluster at a time, until this transaction ends. The recurring job and a `sweeps:run` job are two
        jobs, so two workers can run them together: both would replace the day's verdicts and remake the recommendations.
        The second waits here, and then reads what the first stored. An advisory lock of its own name, as
        ReservationRepo.lock_cluster takes for the capacity check."""
        digest = hashlib.sha256(f"cmapi-usage-sweep:{cluster_id}".encode()).digest()
        self.s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": int.from_bytes(digest[:8], "big", signed=True)})

    def store(self, sweep: ClusterSweep) -> None:
        """The day's sweep of one cluster, replacing any earlier sweep of the same day (a rerun)."""
        self.s.execute(delete(NamespaceVerdictRow).where(NamespaceVerdictRow.cluster_id == sweep.cluster_id,
                                                         NamespaceVerdictRow.day == sweep.day))
        for ns, verdicts in sweep.verdicts.items():
            for v in verdicts:
                self.s.add(NamespaceVerdictRow(cluster_id=sweep.cluster_id, namespace=ns, day=sweep.day, resource=v.resource,
                                               verdict=v.verdict, kind=v.kind, evidence={**v.evidence, "reason": v.reason}))
        self.s.merge(AnalysisSweepRow(cluster_id=sweep.cluster_id, day=sweep.day, evaluated_at=sweep.evaluated_at,
                                      status=sweep.status, step=STEP, namespaces=len(sweep.verdicts), detail=sweep.detail))
        self.s.flush()

    def prune(self, today: date) -> int:
        """Deletes the verdicts and sweeps older than 13 months."""
        cutoff = today - timedelta(days=RETENTION_DAYS)
        removed = self.s.execute(delete(NamespaceVerdictRow).where(NamespaceVerdictRow.day < cutoff)).rowcount or 0
        self.s.execute(delete(AnalysisSweepRow).where(AnalysisSweepRow.day < cutoff))
        return removed

    def first_days(self) -> dict[str, date]:
        """Each cluster's first stored sweep day: the start of its shadow period."""
        return dict(self.s.execute(select(AnalysisSweepRow.cluster_id, func.min(AnalysisSweepRow.day))
                                   .group_by(AnalysisSweepRow.cluster_id)).all())

    def last_evaluated(self) -> dict[str, datetime]:
        """Each cluster's newest sweep instant, whatever its status: what `due` reads."""
        return dict(self.s.execute(select(AnalysisSweepRow.cluster_id, func.max(AnalysisSweepRow.evaluated_at))
                                   .group_by(AnalysisSweepRow.cluster_id)).all())

    def latest_sweep(self, cluster_id: str) -> AnalysisSweepRow | None:
        return self.s.scalars(select(AnalysisSweepRow).where(AnalysisSweepRow.cluster_id == cluster_id)
                              .order_by(AnalysisSweepRow.day.desc()).limit(1)).first()

    def of_day(self, cluster_id: str, day: date, namespace: str | None = None) -> dict[str, list[Verdict]]:
        """The verdicts of one cluster's sweep of `day`, by namespace."""
        q = select(NamespaceVerdictRow).where(NamespaceVerdictRow.cluster_id == cluster_id, NamespaceVerdictRow.day == day)
        if namespace is not None:
            q = q.where(NamespaceVerdictRow.namespace == namespace)
        out: dict[str, list[Verdict]] = {}
        for r in self.s.scalars(q.order_by(NamespaceVerdictRow.namespace, NamespaceVerdictRow.resource,
                                           NamespaceVerdictRow.verdict)):
            out.setdefault(r.namespace, []).append(_verdict(r))
        return out

    def latest(self) -> dict[tuple[str, str], tuple[date, list[Verdict]]]:
        """The verdicts of each cluster's latest sweep, by (cluster, namespace), with the sweep's day: one query."""
        last = (select(AnalysisSweepRow.cluster_id, func.max(AnalysisSweepRow.day).label("day"))
                .group_by(AnalysisSweepRow.cluster_id).subquery())
        rows = self.s.execute(select(NamespaceVerdictRow).join(
            last, (NamespaceVerdictRow.cluster_id == last.c.cluster_id) & (NamespaceVerdictRow.day == last.c.day))).scalars()
        out: dict[tuple[str, str], tuple[date, list[Verdict]]] = {}
        for r in rows:
            out.setdefault((r.cluster_id, r.namespace), (r.day, []))[1].append(_verdict(r))
        return out


def _verdict(r: NamespaceVerdictRow) -> Verdict:
    evidence = dict(r.evidence)
    reason = str(evidence.pop("reason", ""))
    kind = r.kind if r.kind in ("ok", "info", "waste", "risk") else KINDS.get(r.verdict, "info")
    return Verdict(r.resource, r.verdict, kind, reason, evidence)      # type: ignore[arg-type]


def run_sweep(clusters: Iterable[ClusterState], usage: UsageSource, analysis: AnalysisSettings, session: Session,
              now: datetime | None = None,
              after: Callable[[Session, ClusterSweep, ClusterState], None] | None = None) -> list[ClusterSweep]:
    """One sweep of every given cluster, one at a time, each at its own single instant. The retention is the job's
    (jobs/usage_sweep.py), so it runs with no usage source too. `after` runs on each stored sweep in the same transaction:
    the recommendations that follow its verdicts (capacity/advice.py)."""
    done = []
    for st in clusters:
        at = now or datetime.now(timezone.utc)
        sweep = sweep_cluster(st, usage, analysis, at)
        if sweep is None:
            continue
        VerdictRepo(session).store(sweep)
        if after is not None:
            after(session, sweep, st)
        done.append(sweep)
    return done


# --------------------------------------------------------------------------- when each cluster is swept, and who sees it

DUE_GAP = timedelta(hours=20)           # a cluster swept less than this long ago is not due again: one sweep a local day


def due(st: ClusterState, analysis: AnalysisSettings, last: datetime | None, now: datetime) -> bool:
    """Whether the recurring sweep takes this cluster now (docs/03, "Running the sweep": "Off-peak in each cluster's region").
    It is due in the hour of analysis.yaml `offPeak.hour` in its region's time zone, or at any hour when its last sweep is
    over a day and a half old: a worker that was down at the off-peak hour sweeps late rather than skip a day."""
    if last is not None and now - last < DUE_GAP:
        return False
    region = (st.policy.labels or {}).get("region") if st.policy else None   # a clusters.yaml label (#264)
    if now.astimezone(analysis.zone_of(region)).hour == analysis.off_peak_hour:
        return True
    return last is None or now - last >= timedelta(hours=36)


def shadow_until(first_day: date | None, shadow_days: int, today: date | None = None) -> date | None:
    """docs/03, "Proving it is accurate": "Shadow period: verdicts and recommendations run for 30 days before teams see
    them, and platform leads review the top 20 by freed capacity." The period starts at the cluster's first stored sweep;
    None when it is over, or when no sweep was stored yet (there is nothing to hide)."""
    if first_day is None or shadow_days == 0:
        return None
    end = first_day + timedelta(days=shadow_days)
    return end if (today or datetime.now(timezone.utc).date()) < end else None


LEAD_PERMISSION = "reports:read"        # the platform leads of docs/03's shadow period: cmapi-operator and cmapi-admin (docs/14)


def shadow_reason(until: date) -> str:
    return (f"This cluster's usage verdicts are in their shadow period until {until.isoformat()}: platform leads review "
            "them before teams see them (docs/03).")


def row_verdict(stored: tuple[date, list[Verdict]] | None, configured: bool,
                hidden_until: date | None = None) -> dict[str, Any]:
    """The verdict fields of one GET /api/v1/quotas row, from its stored verdicts: the headline, the resources it holds for,
    the sentence that says why, and the sweep's day. With none stored, or with no usage source (whatever an earlier source
    stored), insufficient-data that says why: docs/18, `usage.source` none, "every Quotas row says insufficient data".
    `hidden_until`: the cluster is in its shadow period and the caller is not a platform lead, so the verdict is not shown
    and `verdictShadowUntil` says until when."""
    if not configured or stored is None or hidden_until is not None:
        from cmapi.capacity.usage import NOT_CONFIGURED
        reason = (NOT_CONFIGURED if not configured else shadow_reason(hidden_until) if hidden_until is not None
                  else "No usage sweep has judged this namespace yet; the sweep runs once a day.")
        return {"verdict": "insufficient-data", "verdictKind": "info", "verdictResources": [], "verdictReason": reason,
                "verdictDay": None, "verdictShadowUntil": hidden_until.isoformat() if hidden_until and configured else None}
    day, verdicts = stored
    h: Headline = headline(verdicts)
    return {"verdict": h.verdict, "verdictKind": h.kind, "verdictResources": list(h.resources), "verdictReason": h.reason,
            "verdictDay": day.isoformat(), "verdictShadowUntil": None}
