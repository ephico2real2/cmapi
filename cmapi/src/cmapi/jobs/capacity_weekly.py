"""capacity_weekly: weekly. The rebalance report and the rightsizing loop (#29; docs/02, "Weekly rebalance report"; docs/03,
"The weekly rightsizing loop"), and the reports' retention.

1. The rebalance report of the instance's connected clusters (capacity/rebalance.py) is stored as the week's
   `rebalance` report (capacity_reports), read by GET /api/v1/capacity/reports.
2. The rightsizing loop (capacity/rightsizing.py) applies the opted-in rnd and qa decreases when analysis.yaml
   `rightsizing.autoApplyDecreases` is true (false by default: the owner's product decision, #29), and sends every other
   open recommendation to its team DL.

Each part has its own transaction, so a failed loop keeps the stored report. The loop commits once per recommendation
(capacity/rightsizing.py, loop) on its own session; those commits are fenced by the job row that fence() locks in the job's
transaction and keeps "until the current transaction ends" (PostgreSQL 16, 13.3.2): claim() skips a locked row, so no other
worker takes this job while the loop commits."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from cmapi.capacity import rebalance
from cmapi.capacity.reports import ReportRepo
from cmapi.capacity.rightsizing import loop
from cmapi.core.context import AppContext
from cmapi.core.db.models import JobRow
from cmapi.core.db.repo import JobRepo
from cmapi.core.observability import log

CAPACITY_WEEKLY_EVERY = 7 * 86_400


def capacity_weekly(ctx: AppContext, s: Session, job: JobRow) -> None:
    now = datetime.now(timezone.utc)
    served = [st for st in ctx.registry.connected() if st.environment in ctx.cfg.allowed_environments]
    with ctx.db.session() as rs:
        found = rebalance.report(rs, served, ctx.capacity, now)
        ReportRepo(rs).put("rebalance", (now - timedelta(days=rebalance.PERIOD_DAYS)).date(), now.date(), found)
        ReportRepo(rs).prune(now.date())
    log.info("rebalance_report", **found["summary"])
    if ctx.usage.configured:
        JobRepo(s).fence()                       # keeps the job row locked while the loop commits each recommendation
        with ctx.db.session() as ls:
            counts = loop(ctx, ls, now.date())
        log.info("rightsizing_loop", auto_apply=ctx.analysis.auto_apply_decreases, **counts)
    jobs = JobRepo(s)
    jobs.done(job)
    if "every" in (job.payload or {}):
        jobs.enqueue("capacity_weekly", delay=CAPACITY_WEEKLY_EVERY, payload={"every": CAPACITY_WEEKLY_EVERY})
