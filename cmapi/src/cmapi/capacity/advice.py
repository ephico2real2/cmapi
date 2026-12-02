"""The stored recommendations (#29; docs/03, "Recommendations and rightsizing", "Data model and API"): made after each daily
sweep from its verdicts, kept one open per namespace, and moved through their states.

    "Recommendation states: open, applied (with its request ID), dismissed, superseded (newer data changed it) and expired
    (not acted on within 14 days and recomputed)." "A team can dismiss a recommendation with a reason and an end date. It
    comes back after that date if the verdict still holds." (docs/03)

After a complete sweep of a cluster, in the sweep's transaction (`recommend_cluster`):

1. an open recommendation older than 14 days expires;
2. each judged namespace gets `capacity/recommend.py`'s proposal, unless a request on it is open (one request holds a
   namespace), or a dismissal of it is still in force;
3. a proposal that says what the open one says (the same quota and tier) leaves it as it is; another proposal supersedes it;
   no proposal any more supersedes it too ("newer data changed it");
4. a namespace that the sweep no longer judges (deleted, or no longer managed) has its open recommendation superseded.

A failed sweep changes nothing: its namespaces are insufficient-data for the day, never a reason to drop advice.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Mapping
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from cmapi.capacity.recommend import (EXPIRES_AFTER_DAYS, QUIET_DAYS, QUOTA_KEYS, RESOURCES, TIER_TOLERANCE, Proposal,
                                      Skipped, propose, same_proposal)
from cmapi.capacity.sweep import ClusterSweep, quota_now
from cmapi.capacity.verdicts import AnalysisSettings
from cmapi.core.db.models import OPEN_STATES, ChangeRequestRow, RecommendationRow
from cmapi.core.registry import ClusterState
from cmapi.core.tiers import TierError, qty

OPT_IN_LABEL = "cmapi.net/rightsizing"      # docs/02, metadata-keys.yaml: "Opt-in to automatic rnd and qa decreases"
OPT_IN_VALUE = "auto"
RETENTION_DAYS = 395                        # kept 13 months, as the verdicts
QUOTA_TIER_CHANGES = frozenset({"up", "down", "to-custom", "from-custom"})


def quota_changed(plan: Mapping[str, Any], action: str) -> bool:
    """Whether a merged request changed the namespace's quota: a create sets its first one; a change moved the tier or a
    sizable value (the facts of core/tiers.py, QuotaChange.facts)."""
    if action in ("create", "adopt"):
        return True
    facts = (plan or {}).get("facts") or {}
    pct = facts.get("quotaIncreasePct") or {}
    return facts.get("tierChange") in QUOTA_TIER_CHANGES or any(v for v in pct.values() if isinstance(v, (int, float)))


def _pods_hard(cache: Any) -> dict[str, str]:
    """Each namespace's smallest unscoped `pods` hard, as Kubernetes quantity text, which a recommendation keeps as it is."""
    out: dict[str, str] = {}
    for q in cache.all("ResourceQuota"):
        spec = q.get("spec") or {}
        if spec.get("scopes") or spec.get("scopeSelector") or "pods" not in (spec.get("hard") or {}):
            continue
        ns, value = q["metadata"]["namespace"], str(spec["hard"]["pods"])
        if ns not in out or qty(value) < qty(out[ns]):
            out[ns] = value
    return out


def _opted_in(cache: Any) -> set[str]:
    return {ns["metadata"]["name"] for ns in cache.all("Namespace")
            if ((ns["metadata"].get("labels") or {}).get(OPT_IN_LABEL)) == OPT_IN_VALUE}


class RecommendationRepo:
    def __init__(self, session: Session):
        self.s = session

    def get(self, recommendation_id: UUID) -> RecommendationRow | None:
        return self.s.get(RecommendationRow, recommendation_id)

    def lock(self, recommendation_id: UUID) -> RecommendationRow | None:
        """The row under FOR UPDATE: :apply, :dismiss and the weekly loop move one recommendation at a time."""
        return self.s.scalars(select(RecommendationRow).where(RecommendationRow.recommendation_id == recommendation_id)
                              .with_for_update()).first()

    def of_cluster(self, cluster_id: str, states: Iterable[str] | None = None) -> list[RecommendationRow]:
        q = select(RecommendationRow).where(RecommendationRow.cluster_id == cluster_id)
        if states is not None:
            q = q.where(RecommendationRow.state.in_(list(states)))
        return list(self.s.scalars(q.order_by(RecommendationRow.namespace, RecommendationRow.created_on.desc())))

    def latest(self, cluster_id: str, namespace: str) -> RecommendationRow | None:
        """The open one, else the newest of any state."""
        rows = list(self.s.scalars(select(RecommendationRow).where(RecommendationRow.cluster_id == cluster_id,
                                                                   RecommendationRow.namespace == namespace)
                                   .order_by(RecommendationRow.created_on.desc(), RecommendationRow.state_at.desc())))
        return next((r for r in rows if r.state == "open"), rows[0] if rows else None)

    def open_of_states(self, states: Iterable[str]) -> list[RecommendationRow]:
        return list(self.s.scalars(select(RecommendationRow).where(RecommendationRow.state.in_(list(states)))))

    def move(self, row: RecommendationRow, state: str, *, by: str | None = None, by_sub: str | None = None,
             now: datetime | None = None) -> None:
        row.state, row.state_at = state, now or datetime.now(timezone.utc)
        row.state_by, row.state_by_sub = by, by_sub

    def recently_changed(self, cluster_id: str, since: datetime) -> set[str]:
        """The namespaces of the cluster whose quota a request changed and merged since `since` (docs/03: "A namespace whose
        quota changed in the last 30 days gets nothing")."""
        rows = self.s.execute(select(ChangeRequestRow.namespace, ChangeRequestRow.action, ChangeRequestRow.plan)
                              .where(ChangeRequestRow.cluster_id == cluster_id, ChangeRequestRow.merged_at >= since))
        return {ns for ns, action, plan in rows if quota_changed(plan, action)}

    def open_requests(self, cluster_id: str) -> set[str]:
        return set(self.s.scalars(select(ChangeRequestRow.namespace).where(ChangeRequestRow.cluster_id == cluster_id,
                                                                           ChangeRequestRow.status.in_(OPEN_STATES))))

    def dismissed_in_force(self, cluster_id: str, today: date) -> set[str]:
        return set(self.s.scalars(select(RecommendationRow.namespace).where(
            RecommendationRow.cluster_id == cluster_id, RecommendationRow.state == "dismissed",
            RecommendationRow.dismissed_until >= today)))

    def prune(self, today: date) -> int:
        """Deletes the recommendations past 13 months that are no longer open."""
        cutoff = today - timedelta(days=RETENTION_DAYS)
        old = list(self.s.scalars(select(RecommendationRow).where(RecommendationRow.created_on < cutoff,
                                                                  RecommendationRow.state != "open")))
        for r in old:
            self.s.delete(r)
        return len(old)


def recommend_cluster(session: Session, sweep: ClusterSweep, st: ClusterState, analysis: AnalysisSettings, tiers: Any,
                      now: datetime | None = None) -> dict[str, int]:
    """The recommendations that follow one stored sweep. Returns the counts by what happened, for the job's log line."""
    counts = {"created": 0, "kept": 0, "superseded": 0, "expired": 0}
    cache = st.cache
    if sweep.status != "complete" or cache is None:
        return counts
    now = now or datetime.now(timezone.utc)
    day = sweep.day
    repo = RecommendationRepo(session)
    env = sweep.environment
    sizing = analysis.sizing_of(env)
    opened = {r.namespace: r for r in repo.of_cluster(sweep.cluster_id, ["open"])}
    for ns, row in list(opened.items()):
        if row.created_on <= day - timedelta(days=EXPIRES_AFTER_DAYS):
            repo.move(row, "expired", now=now)
            counts["expired"] += 1
            del opened[ns]
    session.flush()
    held = repo.open_requests(sweep.cluster_id)
    dismissed = repo.dismissed_in_force(sweep.cluster_id, day)
    changed = repo.recently_changed(sweep.cluster_id, now - timedelta(days=QUIET_DAYS))
    pods, opted = _pods_hard(cache), _opted_in(cache)
    minimum, step = _custom_bounds(tiers, env)
    for ns, verdicts in sorted(sweep.verdicts.items()):
        if ns in held:
            continue                                # the open request decides first; its namespace's advice waits
        requests, quotas = sweep.inputs.get(ns) or quota_now(cache).get(ns, ({}, {}))
        usage = sweep.usage.get(ns)
        if usage is None:
            continue

        def snap(e: str, hard: Mapping[str, str], req: Mapping[str, float | None] = requests) -> str | None:
            """A named tier within 10% that is not below what the pods request now (docs/03: "never below current
            requests")."""
            name = tiers.match(e, hard, TIER_TOLERANCE)
            if name is None:
                return None
            quota = tiers.quota_for(e, name)
            fits = all(float(qty(quota.get(QUOTA_KEYS[r], "0"))) >= float(req.get(r) or 0) for r in RESOURCES)
            return name if fits else None

        p = propose(env, sizing, verdicts, usage, requests, quotas, pods.get(ns), snap=snap,
                    quota_changed_recently=ns in changed, minimum=minimum, step=step)
        old = opened.get(ns)
        if isinstance(p, Skipped) or ns in dismissed:
            if old is not None:
                repo.move(old, "superseded", now=now)
                counts["superseded"] += 1
            continue
        if old is not None and same_proposal(old.proposed_size, p.proposed):
            counts["kept"] += 1
            continue
        if old is not None:
            repo.move(old, "superseded", now=now)
            counts["superseded"] += 1
            session.flush()                         # the unique open index admits the new row only once the old one moved
        session.add(_row(sweep, ns, p, ns in opted, now))
        counts["created"] += 1
    for ns, row in opened.items():
        if ns not in sweep.verdicts and row.state == "open":
            repo.move(row, "superseded", now=now)
            counts["superseded"] += 1
    session.flush()
    return counts


def _custom_bounds(tiers: Any, env: str) -> tuple[dict[str, float], dict[str, float]]:
    """tiers.yaml's custom `min` and `step` of requests.cpu and requests.memory in the environment, in cores and bytes."""
    try:
        b = tiers.bounds(env)
    except TierError:                       # an environment the catalog does not hold has no bounds to meet
        return {}, {}
    pick = lambda m: {r: float(qty(m[QUOTA_KEYS[r]])) for r in RESOURCES if m.get(QUOTA_KEYS[r]) is not None}  # noqa: E731
    return pick(b.min), pick(b.step)


def _row(sweep: ClusterSweep, ns: str, p: Proposal, opted_in: bool, now: datetime) -> RecommendationRow:
    return RecommendationRow(cluster_id=sweep.cluster_id, namespace=ns, environment=sweep.environment, created_on=sweep.day,
                             state="open", direction=p.direction, current_size=p.current,
                             proposed_size={**p.proposed, "adviceOnly": p.advice_only}, freed=p.freed,
                             evidence=p.evidence, workloads=None, opted_in=opted_in, state_at=now)


# --------------------------------------------------------------------------- the API's view

def _cpu(v: Any) -> int | None:
    return None if v is None else int(round(float(v) * 1000))


def _bytes(v: Any) -> int | None:
    return None if v is None else int(round(float(v)))


def _unit(resource: str, v: Any) -> int | None:
    return _cpu(v) if resource == "cpu" else _bytes(v)


def recommendation_view(r: RecommendationRow) -> dict[str, Any]:
    """One recommendation as the API gives it: CPU in millicores and memory in bytes, whole numbers (core/capacity.py, UNITS)."""
    cur, prop = r.current_size or {}, r.proposed_size or {}
    amounts = prop.get("quotaAmounts") or {}
    return {
        "id": str(r.recommendation_id), "clusterId": r.cluster_id, "namespace": r.namespace, "environment": r.environment,
        "createdOn": r.created_on.isoformat(), "expiresOn": (r.created_on + timedelta(days=EXPIRES_AFTER_DAYS)).isoformat(),
        "state": r.state, "direction": r.direction, "adviceOnly": bool(prop.get("adviceOnly")), "optedIn": r.opted_in,
        "current": {res: {"quota": _unit(res, (cur.get("quota") or {}).get(QUOTA_KEYS[res])),
                          "requested": _unit(res, (cur.get("requests") or {}).get(res))} for res in RESOURCES}
        | {"pods": (cur.get("quota") or {}).get("pods")},
        "proposed": {"tier": prop.get("tier"), "quota": dict(prop.get("quota") or {}),
                     **{res: {"quota": _unit(res, amounts.get(QUOTA_KEYS[res])),
                              "requests": _unit(res, (prop.get("requests") or {}).get(res))} for res in RESOURCES}},
        "freed": {res: {k: _unit(res, v) for k, v in (r.freed.get(res) or {}).items()} for res in RESOURCES},
        "evidence": dict(r.evidence), "workloads": r.workloads, "requestId": r.request_id,
        "stateAt": r.state_at.isoformat() if r.state_at else None, "stateBy": r.state_by,
        "dismissedReason": r.dismissed_reason,
        "dismissedUntil": r.dismissed_until.isoformat() if r.dismissed_until else None,
        "notifiedOn": r.notified_on.isoformat() if r.notified_on else None,
    }


def freed_cores(r: RecommendationRow) -> float:
    """The cores of quota a recommendation frees: the order of docs/03's "top 20 by freed capacity"."""
    return float(((r.freed or {}).get("cpu") or {}).get("quota") or 0.0)

