"""The stored capacity reports (#29, migration 0016): the weekly rebalance report (capacity/rebalance.py) and the 30-day
placement backtest (capacity/backtest.py). One row per kind and period end; a rerun of the same period replaces it. Kept 13
months, as the snapshots they are made from."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from cmapi.core.db.models import CapacityReportRow

RETENTION_DAYS = 395


class ReportRepo:
    def __init__(self, session: Session):
        self.s = session

    def put(self, kind: str, start: date, end: date, report: dict[str, Any]) -> None:
        body = {k: v for k, v in report.items() if k != "summary"}
        stmt = insert(CapacityReportRow).values(kind=kind, period_start=start, period_end=end, summary=report["summary"],
                                                body=body)
        self.s.execute(stmt.on_conflict_do_update(index_elements=["kind", "period_end"],
                                                  set_={"period_start": start, "summary": report["summary"], "body": body,
                                                        "created_at": stmt.excluded.created_at}))

    def latest(self, kind: str, limit: int = 1) -> list[CapacityReportRow]:
        return list(self.s.scalars(select(CapacityReportRow).where(CapacityReportRow.kind == kind)
                                   .order_by(CapacityReportRow.period_end.desc()).limit(limit)))

    def prune(self, today: date) -> int:
        return self.s.execute(delete(CapacityReportRow).where(
            CapacityReportRow.period_end < today - timedelta(days=RETENTION_DAYS))).rowcount or 0
