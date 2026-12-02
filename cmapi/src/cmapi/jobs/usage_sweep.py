"""usage_sweep: the daily usage sweep, off-peak in each cluster's region (#310, #27; capacity/sweep.py; docs/03, "Running the
sweep": "Off-peak in each cluster's region, one cluster at a time").

The recurring job (payload `every`) runs every hour, on the hour, and sweeps each connected cluster of a served environment
that is due (capacity/sweep.py, `due`): in the hour of analysis.yaml `offPeak.hour` in its region's time zone, once a day.
POST /api/v1/clusters/{clusterId}/analysis/sweeps:run enqueues a one-off job for one cluster (payload `clusterId`), which
sweeps it now. A job with neither sweeps every cluster now. Each stored sweep is followed, in its transaction, by the
recommendations its verdicts give (capacity/advice.py).

With capacity.yaml `usage.source: none` it reads nothing and writes no verdict: GET /api/v1/quotas then says, on each row,
that no usage source is configured. The retention runs either way, so verdicts and recommendations from before a source was
turned off still go after 13 months (docs/03: namespace_verdicts "kept 13 months")."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import partial

from sqlalchemy.orm import Session

from cmapi.capacity.advice import RecommendationRepo, recommend_cluster
from cmapi.capacity.sweep import VerdictRepo, due, run_sweep
from cmapi.core.context import AppContext
from cmapi.core.db.models import JobRow
from cmapi.core.db.repo import JobRepo
from cmapi.core.observability import log

USAGE_SWEEP_EVERY = 3_600       # the recurring job looks every hour for the clusters whose off-peak hour it is


def usage_sweep(ctx: AppContext, s: Session, job: JobRow) -> None:
    payload = dict(job.payload or {})
    only, recurring = payload.get("clusterId"), "every" in payload
    now = datetime.now(timezone.utc)
    if ctx.usage.configured:
        served = [st for st in ctx.registry.connected() if st.environment in ctx.cfg.allowed_environments
                  and (only is None or st.cluster_id == only)]
        for st in sorted(served, key=lambda st: st.cluster_id):      # one order, so two jobs never wait on each other
            VerdictRepo(s).lock_cluster(st.cluster_id)
        if recurring:
            last = VerdictRepo(s).last_evaluated()                   # read under the locks: a sweep that just ended counts
            served = [st for st in served if due(st, ctx.analysis, last.get(st.cluster_id), now)]
        after = partial(_recommend, ctx)
        for sweep in run_sweep(served, ctx.usage, ctx.analysis, s, after=after):
            log.info("usage_sweep", cluster_id=sweep.cluster_id, status=sweep.status, namespaces=len(sweep.verdicts),
                     detail=sweep.detail)
    if only is None:
        VerdictRepo(s).prune(now.date())
        RecommendationRepo(s).prune(now.date())
    jobs = JobRepo(s)
    jobs.done(job)
    if recurring:
        # On the next hour, from the clock now: each cluster's off-peak hour is met whatever this run took.
        nxt = (now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)) - datetime.now(timezone.utc)
        jobs.enqueue("usage_sweep", delay=max(nxt.total_seconds(), 1), payload={"every": USAGE_SWEEP_EVERY})


def _recommend(ctx: AppContext, session: Session, sweep, st) -> None:          # noqa: ANN001 - run_sweep's `after`
    counts = recommend_cluster(session, sweep, st, ctx.analysis, ctx.cfg.tiers)
    log.info("recommendations", cluster_id=sweep.cluster_id, **counts)
