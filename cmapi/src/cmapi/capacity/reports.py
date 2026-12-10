"""The stored capacity reports (#29, migration 0016): the weekly rebalance report (capacity/rebalance.py) and the 30-day
placement backtest (capacity/backtest.py). One row per kind and period end; a rerun of the same period replaces it. Kept 13
months, as the snapshots they are made from."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from cmapi.capacity import backtest, rebalance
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

    def latest_summary(self, kind: str) -> dict[str, Any] | None:
        """The newest report's summary, without its body: a backtest's body holds a row for each placement of 30 days, and the
        worker reads the summary every 15 s (worker.py, Worker.gauges; PR #1097's review)."""
        return self.s.scalar(select(CapacityReportRow.summary).where(CapacityReportRow.kind == kind)
                             .order_by(CapacityReportRow.period_end.desc()).limit(1))

    def prune(self, today: date) -> int:
        return self.s.execute(delete(CapacityReportRow).where(
            CapacityReportRow.period_end < today - timedelta(days=RETENTION_DAYS))).rowcount or 0


def scoped(row: CapacityReportRow, environments: set[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    """A stored report as a reader of these environments gets it: its body and its summary. Every list of the body that names
    clusters is cut to the reader's environments (a rebalance report's skipped clusters too), and the summary is counted
    again from what is left, so no figure tells of an environment the reader may not read. `hiddenRows` counts the rows
    left out."""
    body = dict(row.body)

    def visible(key: str) -> tuple[list[dict[str, Any]], int]:
        rows = body.get(key) or []
        kept = [r for r in rows if r.get("environment") in environments]
        body[key] = kept
        return kept, len(rows) - len(kept)

    if row.kind == "rebalance":
        (over, hidden), (skipped, hidden_skipped) = visible("clusters"), visible("skipped")
        measured = body.pop("measuredByEnvironment", None) or {}
        summary = rebalance.summary_of(sum(n for env, n in measured.items() if env in environments), over, skipped)
        return body, {**summary, "hiddenRows": hidden + hidden_skipped}
    placements, hidden = visible("placements")
    return body, {**backtest.summary_of(placements), "hiddenRows": hidden}
