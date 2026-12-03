"""placement_backtest: daily. Replays the last 30 days of placements against the stored snapshots (#29;
capacity/backtest.py; docs/02, "Measuring that it is right": "The target is zero overcommit breaches"), stores the day's
`placement-backtest` report (GET /api/v1/capacity/reports), and sets cmapi_placement_backtest_breaches (docs/02, "Metrics")."""
from __future__ import annotations

from datetime import datetime, timezone

from prometheus_client import Gauge
from sqlalchemy.orm import Session

from cmapi.capacity import backtest
from cmapi.capacity.reports import ReportRepo
from cmapi.core.context import AppContext
from cmapi.core.db.models import JobRow
from cmapi.core.db.repo import JobRepo
from cmapi.core.observability import log

PLACEMENT_BACKTEST_EVERY = 86_400
BREACHES = Gauge("cmapi_placement_backtest_breaches", "Placements of the last 30 days whose cluster's committed quota passed "
                                                      "its overcommit limit afterwards, in the newest backtest")


def placement_backtest(ctx: AppContext, s: Session, job: JobRow) -> None:
    now = datetime.now(timezone.utc)
    states = [st for st in ctx.registry.snapshots() if st.environment in ctx.cfg.allowed_environments]
    with ctx.db.session() as rs:
        found = backtest.replay(rs, states, ctx.capacity, ctx.placement, now)
        start, end = backtest.period(now)
        ReportRepo(rs).put("placement-backtest", start, end, found)
    BREACHES.set(found["summary"]["breaches"])
    log.info("placement_backtest", **found["summary"])
    jobs = JobRepo(s)
    jobs.done(job)
    if "every" in (job.payload or {}):
        jobs.enqueue("placement_backtest", delay=PLACEMENT_BACKTEST_EVERY, payload={"every": PLACEMENT_BACKTEST_EVERY})
