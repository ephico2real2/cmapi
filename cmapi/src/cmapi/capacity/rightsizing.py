"""The weekly rightsizing loop (#29; docs/03, "From recommendation to change", step 3), and applying one recommendation.

    "The weekly rightsizing loop applies open rnd and qa decreases for namespaces whose team opted in with the governed label
    cmapi.net/rightsizing: auto. For everyone else it sends the recommendation to the cmapi.net/team-dl contact." (docs/03)
    "Automatic decreases require the outstanding product decision before activation" (story #29, third criterion)

So the loop has a switch, analysis.yaml `rightsizing.autoApplyDecreases`, **false by default**. Owner decision 30 (#29,
2026-12-05) turned it on: "automatic quota decreases are opt-in for rnd and qa only", so the analysis.yaml that ships with each
instance serving rnd or qa sets it true for those environments (examples/instances/nonprod and staging, and the plain manifests
of kind and CRC). While it is false the loop opens no request: every open recommendation of the week goes to its team DL
instead, the opted-in decreases too, and each says that its namespace opted in. When it is true, an open recommendation is
applied by the loop only when all of these hold, else it goes to the team DL:

- its cluster's environment is in analysis.yaml `rightsizing.environments` (rnd and qa by default; never uat or prod);
- its namespace carries cmapi.net/rightsizing: auto now, in the cluster's watch;
- it lowers quota and raises none, and is not advice-only (docs/03: "An increase always goes to the owning team, never
  auto-applied"; "prod and uat recommendations are advice only");
- it was made with no risk verdict (docs/03: "its guards are no risk verdict and at most 50%"; the 50% cap is applied when
  the recommendation is made, capacity/recommend.py);
- the cluster is past its shadow period, so teams can see the advice the request carries.

Applied, it is an ordinary quota change request (Pipeline.plan_rightsizing), with the evidence in its justification; the
approval rules decide it like any other. The approval-rules.yaml of those instances ships the rightsizing-decrease policy
(match.reason rightsizing, rnd or qa, guards decreaseOnly, noRiskVerdict and decreaseAtMost50Pct, core/approvals.py), which
approves it with no approver; a decrease below what the pods request (quotaBelowRequested) gets approver-platform from the
rules, and no policy covers it whatever the rules say (ApprovalRules._auto, below-requested). Nothing here changes a cluster.
"""
from __future__ import annotations

import smtplib
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Mapping

from sqlalchemy.orm import Session

from cmapi.capacity.advice import OPT_IN_LABEL, OPT_IN_VALUE, RecommendationRepo
from cmapi.capacity.recommend import EXPIRES_AFTER_DAYS, QUOTA_KEYS, RESOURCES, decrease_only
from cmapi.capacity.sweep import VerdictRepo, shadow_until
from cmapi.core.capacity_ledger import read_quantity
from cmapi.core.channels import notifier_for
from cmapi.core.db.models import RecommendationRow
from cmapi.core.db.repo import AuditRepo, JobRepo, RequestRepo, fingerprint
from cmapi.core.errors import Problem
from cmapi.core.observability import log
from cmapi.core.pipeline import RIGHTSIZING_REQUESTER, folder_etag, namespace_doc
from cmapi.core.render.manifests import objects_of, own_quota
from cmapi.core.tiers import TierError, binding_hard, qty

TEAM_DL = "cmapi.net/team-dl"
NOTIFY_EVERY_DAYS = 7


def body_of(r: RecommendationRow) -> dict[str, Any]:
    """The namespace change that applies a recommendation: the named tier it snapped to, else the custom quota."""
    prop = r.proposed_size or {}
    if prop.get("tier"):
        return {"tier": prop["tier"]}
    return {"tier": "custom", "quota": dict(prop.get("quota") or {})}


def justification(r: RecommendationRow) -> str:
    """docs/03: "opens an ordinary quota PATCH through the pipeline, with the evidence (verdict, window, p95, peak,
    thresholds) in the PR body"."""
    ev = r.evidence or {}
    verdicts = "; ".join(f"{v['resource']} {v['verdict']}: {v['reason']}" for v in ev.get("verdicts") or [])
    figures = ", ".join(f"{res} p95 {f.get('p95')} peak {f.get('peak')}" for res, f in (ev.get("figures") or {}).items())
    return (f"Rightsizing recommendation {r.recommendation_id} of {r.created_on.isoformat()} ({ev.get('window', '14d')} "
            f"window, coverage {ev.get('coverage')}): {verdicts}. Figures: {figures}. Headroom factor "
            f"{ev.get('headroomFactor')}, quota buffer {ev.get('quotaBuffer')}. Guardrails: "
            f"{'; '.join(ev.get('guardrails') or []) or 'none applied'}.")[:2000]


def git_quota(files: Mapping[str, str], ns: str) -> dict[str, Decimal] | None:
    """The binding requests.cpu and requests.memory of the namespace's own ResourceQuota in Git, in cores and bytes."""
    hard = ((own_quota(objects_of(files, "ResourceQuota"), ns) or {}).get("spec") or {}).get("hard")
    if not hard:
        return None
    b = binding_hard(hard)
    return {r: qty(b[QUOTA_KEYS[r]]) for r in RESOURCES if QUOTA_KEYS[r] in b}


def expired(r: RecommendationRow, today: date) -> bool:
    """docs/03: "expired (not acted on within 14 days and recomputed)". The sweep moves the state, and only a complete one
    does; so :apply and the weekly loop ask this too, and advice past its day is not applied while sweeps fail or stop."""
    return r.created_on + timedelta(days=EXPIRES_AFTER_DAYS) <= today


def stale_reason(r: RecommendationRow, files: Mapping[str, str], tiers: Any, env: str) -> str | None:
    """Why the recommendation no longer fits: the quota in Git that it was made from moved (requests.cpu, requests.memory or
    the pods it keeps) or holds a quantity that cmapi cannot read, the namespace is gone, or the named tier it snapped to no
    longer renders the proposed values (tiers.yaml changed since the sweep, so the change would not be the one the guardrails
    were checked on)."""
    if namespace_doc(files) is None:
        return f"{r.namespace} is no longer managed in Git"
    hard = ((own_quota(objects_of(files, "ResourceQuota"), r.namespace) or {}).get("spec") or {}).get("hard") or {}
    # Every key, not only the three compared below: the plan of the change reads them all (#1196).
    unread = sorted(k for k, v in hard.items() if read_quantity(v, nano=False) is None)
    if unread:
        return f"cmapi cannot read the quantity of {', '.join(unread)} in the quota that Git holds for {r.namespace}"
    now = git_quota(files, r.namespace)
    made = (r.current_size or {}).get("quota") or {}
    for res in RESOURCES:
        was = made.get(QUOTA_KEYS[res])
        if now is None or res not in now or was is None or abs(float(now[res]) - float(was)) > 1e-6:
            return (f"the quota in Git is not the one the recommendation was made from: {QUOTA_KEYS[res]} "
                    f"{'none' if now is None or res not in now else now[res]} now, {was} then")
    pods_now, pods_then = hard.get("pods"), made.get("pods")
    if (pods_now is None) != (pods_then is None) or (pods_now is not None and qty(str(pods_now)) != qty(str(pods_then))):
        return f"the quota in Git is not the one the recommendation was made from: pods {pods_now} now, {pods_then} then"
    prop = r.proposed_size or {}
    if prop.get("tier"):
        try:
            rendered = tiers.quota_for(env, prop["tier"])
        except TierError as exc:
            return f"tier {prop['tier']} can no longer be applied in {env}: {exc}"
        moved = sorted(k for k, v in (prop.get("quota") or {}).items() if k not in rendered or qty(rendered[k]) != qty(str(v)))
        if moved:
            return f"tier {prop['tier']} no longer has the proposed {', '.join(moved)}: tiers.yaml changed since the sweep"
    return None


def raised_bounds(prev: Mapping[str, str | None], files: Mapping[str, str | None], ns: str) -> list[str]:
    """The ResourceQuota keys that a planned change raises or stops bounding. A named tier brings its other values with it
    (persistentvolumeclaims, requests.storage), and the weekly loop opens decreases only (docs/03: "An increase always goes
    to the owning team, never auto-applied")."""
    def hard(folder: Mapping[str, str | None]) -> dict[str, Decimal]:
        quota = own_quota(objects_of(folder, "ResourceQuota"), ns) or {}
        return {k: qty(str(v)) for k, v in binding_hard((quota.get("spec") or {}).get("hard") or {}).items()}
    before, after = hard(prev), hard(files)
    return sorted(k for k, v in before.items() if k not in after or after[k] > v)


def risk_free(r: RecommendationRow) -> bool:
    """Made from waste verdicts alone: a recommendation always names the verdicts it came from (capacity/recommend.py,
    propose), so evidence with none, or a verdict of another kind, is no proof of "no risk verdict" (the review of #1000)."""
    verdicts = r.evidence.get("verdicts") if isinstance(r.evidence, Mapping) else None
    return (isinstance(verdicts, list) and bool(verdicts)
            and all(isinstance(v, Mapping) and v.get("kind") == "waste" for v in verdicts))


def facts_of(r: RecommendationRow) -> dict[str, Any]:
    """What the approval rules can read of a rightsizing request, beside the plan's own facts (docs/03: "A
    rightsizing-decrease auto-approval policy covers rnd and qa decreases only; its guards are no risk verdict and at most
    50%")."""
    return {"rightsizing": True, "rightsizingDirection": r.direction, "rightsizingRiskVerdict": not risk_free(r),
            "recommendationId": str(r.recommendation_id)}


def loop(ctx: Any, session: Session, today: date | None = None) -> dict[str, int]:
    """One weekly run over the open recommendations of this instance's connected clusters. Returns its counts.

    Each recommendation is one transaction, committed before the next is read. A decrease that the run opens takes the day's
    advisory lock, which every submit of the instance takes first (RequestRepo.next_id), and its recommendation's row lock.
    PostgreSQL releases both "at the end of the transaction" (PostgreSQL 16, 13.3.5), so one transaction for the run kept them
    across the Git read, the plan and the notice of every later recommendation: each submit waited for the rest of the run,
    and a person's :apply, which takes its row and then the day's lock, met the run holding the day's lock and asking for
    that row (deadlock detected). A refused submit also rolls back the whole transaction, never a SAVEPOINT
    (RequestRepo.insert; Session.rollback "always rolls back the topmost database transaction"), so it undid every decrease
    opened before it. `session` is the run's own (jobs/capacity_weekly.py): nothing else is committed with it."""
    today = today or datetime.now(timezone.utc).date()
    counts = {"applied": 0, "superseded": 0, "notified": 0, "skipped": 0, "failed": 0}
    first = VerdictRepo(session).first_days()
    notifier = notifier_for(ctx)
    repo = RecommendationRepo(session)
    states = {st.cluster_id: st for st in ctx.registry.connected() if st.environment in ctx.cfg.allowed_environments}
    rows = repo.open_of_states(["open"])
    session.commit()
    for r in rows:
        outcome = _act(ctx, session, repo, r, states.get(r.cluster_id), first, notifier, today)
        if outcome is not None:
            counts[outcome] += 1
        session.commit()
    return counts


def _act(ctx: Any, session: Session, repo: RecommendationRepo, r: RecommendationRow, st: Any, first: Mapping[str, date],
         notifier: Any, today: date) -> str | None:
    """What the run does with one open recommendation, in the transaction that `loop` commits after it: the count it adds
    to, or None for one whose team was told less than NOTIFY_EVERY_DAYS ago."""
    # Skipped too: a recommendation made when its cluster was in another environment, sized by that one's rules; the
    # cluster's next sweep makes it again.
    if st is None or st.cache is None or r.environment != st.environment:
        return "skipped"
    if expired(r, today):
        repo.close(r, "expired")
        return "skipped"
    if shadow_until(first.get(r.cluster_id), ctx.analysis.shadow_days, today) is not None:
        return "skipped"                             # teams do not see it yet: nothing is sent, nothing is opened
    ns = st.cache.namespace(r.namespace)
    labels = ((ns or {}).get("metadata") or {}).get("labels") or {}
    annotations = ((ns or {}).get("metadata") or {}).get("annotations") or {}
    opted = labels.get(OPT_IN_LABEL) == OPT_IN_VALUE
    eligible = (ctx.analysis.auto_apply_decreases and opted
                and st.environment in ctx.analysis.rightsizing_environments
                and decrease_only(r.proposed_size, r.current_size)
                and not (r.proposed_size or {}).get("adviceOnly") and risk_free(r))
    if eligible:
        try:
            return apply_by_loop(ctx, session, r)
        except Problem as exc:
            log.warning("rightsizing_apply_refused", cluster_id=r.cluster_id, namespace=r.namespace,
                        recommendation_id=str(r.recommendation_id), code=exc.code, detail=exc.detail)
            session.rollback()                       # a refused apply leaves nothing of itself, and only of itself
            return "failed"
    if r.notified_on is not None and today - r.notified_on < timedelta(days=NOTIFY_EVERY_DAYS):
        return None
    dl = annotations.get(TEAM_DL)
    if notifier is not None and dl:
        try:
            notifier.send([dl], f"cmapi rightsizing advice for {r.namespace} on {r.cluster_id}", notice(r, opted, ctx))
        except (smtplib.SMTPException, OSError) as exc:
            # One address that the relay refuses must not stop the run. Not stamped, so the next run tries this one again.
            log.warning("rightsizing_notice_failed", cluster_id=r.cluster_id, namespace=r.namespace,
                        recommendation_id=str(r.recommendation_id), error=str(exc)[:200])
            return "failed"
    r.notified_on = today
    return "notified"


def notice(r: RecommendationRow, opted: bool, ctx: Any) -> str:
    prop = r.proposed_size or {}
    lines = [f"Namespace {r.namespace} on cluster {r.cluster_id} ({r.environment}) has a rightsizing recommendation "
             f"({r.direction}) of {r.created_on.isoformat()}.",
             f"Proposed quota: {prop.get('tier') or 'custom'} {dict(prop.get('quota') or {})}.",
             justification(r)]
    if opted and not ctx.analysis.auto_apply_decreases:
        lines.append("The namespace opted in (cmapi.net/rightsizing: auto); automatic decreases are off on this instance "
                     "until the owner turns them on, so apply it yourself if you agree.")
    lines.append(f"Apply: POST /api/v1/clusters/{r.cluster_id}/namespaces/{r.namespace}/recommendations/"
                 f"{r.recommendation_id}:apply. Dismiss with a reason and an end date: the same path with :dismiss.")
    return "\n".join(lines)


def apply_by_loop(ctx: Any, session: Session, r: RecommendationRow) -> str:
    """Opens the decrease as cmapi's own request, in this transaction, and marks the recommendation applied: `applied`. A
    recommendation whose quota moved in Git since it was made is superseded instead: `superseded`. One that a person applied
    or dismissed since the run read it is left as they put it: `skipped`. A refused plan or submit raises its Problem."""
    session.refresh(r, with_for_update=True)             # the row's lock, and its state now (RecommendationRepo.close)
    if r.state != "open":
        return "skipped"
    files, _ = ctx.pipeline.read_folder(r.cluster_id, r.namespace)
    why = stale_reason(r, files, ctx.cfg.tiers, r.environment)
    if why is not None:
        log.info("rightsizing_superseded", cluster_id=r.cluster_id, namespace=r.namespace,
                 recommendation_id=str(r.recommendation_id), detail=why)
        RecommendationRepo(session).move(r, "superseded", by=RIGHTSIZING_REQUESTER.username)
        return "superseded"
    body = body_of(r)
    plan = ctx.pipeline.plan_rightsizing(r.cluster_id, r.namespace, body, if_match=folder_etag(files), facts=facts_of(r))
    raised = raised_bounds(plan.prev, plan.files, r.namespace)
    if raised:
        raise Problem.conflict("recommendation-stale", f"The change would raise or remove the quota's {', '.join(raised)}; "
                                                       "the weekly loop opens decreases only")
    row = ctx.pipeline.submit(RIGHTSIZING_REQUESTER, plan, RequestRepo(session), JobRepo(session), idempotency_key=None,
                              body_fingerprint=fingerprint({**body, "recommendationId": str(r.recommendation_id)}),
                              justification=justification(r))
    r.request_id = row.request_id
    RecommendationRepo(session).move(r, "applied", by=RIGHTSIZING_REQUESTER.username, by_sub=RIGHTSIZING_REQUESTER.sub)
    AuditRepo(session).record(RIGHTSIZING_REQUESTER, "recommendation.apply", f"{r.cluster_id}/{r.namespace}",
                              {"recommendationId": str(r.recommendation_id), "requestId": row.request_id})
    return "applied"
