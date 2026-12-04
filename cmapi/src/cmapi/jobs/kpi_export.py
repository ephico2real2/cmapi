"""kpi_export: daily. Writes the monthly KPI export of the last complete month (UTC) when it has none yet (core/kpi_export.py;
docs/02, "Worker jobs": "kpi_export | Monthly | KPI rows for the 30-day KPIs"). Daily rather than on the first of the month,
so a month is exported on the worker's next run after it ends, whenever that is; an exported month is never written again."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from cmapi.core.context import AppContext
from cmapi.core.db.models import JobRow
from cmapi.core.db.repo import JobRepo
from cmapi.core.kpi_export import compute, exported, last_complete_month, store
from cmapi.core.observability import log

KPI_EXPORT_EVERY = 86_400


def kpi_export(ctx: AppContext, s: Session, job: JobRow) -> None:
    month = last_complete_month(datetime.now(timezone.utc))
    if not exported(s, month):
        rows = compute(s, month, ctx.cfg.approvals.defaults["group"],
                       {cid: st.environment for cid, st in ctx.registry.clusters.items()}, ctx.cfg.allowed_environments)
        log.info("kpi_export", month=month.isoformat(), rows=store(s, rows))
    jobs = JobRepo(s)
    jobs.done(job)
    jobs.enqueue("kpi_export", delay=KPI_EXPORT_EVERY, payload={"every": KPI_EXPORT_EVERY})
