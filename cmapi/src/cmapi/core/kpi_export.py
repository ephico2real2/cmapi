"""The monthly KPI export (docs/02, "Worker jobs": "kpi_export | Monthly | KPI rows for the 30-day KPIs"; "KPIs": "a monthly
report from the database covers the rest by cluster and team"; docs/01: "7- and 30-day figures come from the monthly KPI
export"). Story #27's criterion: "Reports and monthly KPI export agree with stored records".

One export is one calendar month in UTC, [first day, first day of the next month). It holds the delivery KPIs of core/kpi.py
`database_kpis` for the instance, for each cluster and for each team that a request of the month names, and the quota
efficiency (core/reports.py) for the instance and each cluster from each cluster's latest usage sweep of the month. The same
functions give GET /api/v1/admin/kpi and the reports, so an export and a report of the same records agree.

An export is written once: the rows' primary key is the month, the KPI and the scope, and the insert does nothing on a
conflict. The job runs every day and exports the last complete month when it has no row yet, so a worker that was down at the
turn of the month exports it on its next run.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterable

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert

from cmapi.core.db.models import ChangeRequestRow, KpiExportRow
from cmapi.core.kpi import database_kpis
from cmapi.core.kpi_catalog import BY_ID
from cmapi.core.reports import quota_efficiency

EXPORTED = ("lead-time-auto-p90", "lead-time-approved-p90", "approval-turnaround-p50", "approval-turnaround-p90",
            "auto-approval-rate", "self-service-rate", "change-failure-rate", "quota-efficiency")


def month_bounds(month: date) -> tuple[datetime, datetime]:
    """[the first instant of the month, the first instant of the next one), in UTC."""
    first = month.replace(day=1)
    nxt = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return datetime.combine(first, time(), timezone.utc), datetime.combine(nxt, time(), timezone.utc)


def last_complete_month(now: datetime) -> date:
    first = now.astimezone(timezone.utc).date().replace(day=1)
    return date(first.year - (first.month == 1), (first.month - 2) % 12 + 1, 1)


def scopes(session: Any, since: datetime, until: datetime) -> tuple[list[str], list[str]]:
    """The clusters and teams that a request of the month names: submitted before its end and not finished before its start."""
    alive = (ChangeRequestRow.created_at < until) & or_(ChangeRequestRow.finished_at.is_(None),
                                                        ChangeRequestRow.finished_at >= since)
    clusters = sorted(session.scalars(select(ChangeRequestRow.cluster_id).where(alive).distinct()))
    teams = sorted(t for t in session.scalars(select(ChangeRequestRow.team).where(alive, ChangeRequestRow.team.is_not(None))
                                              .distinct()) if t)
    return clusters, teams


def compute(session: Any, month: date, platform_group: str, environment_of: dict[str, str | None],
            served: Iterable[str]) -> list[dict[str, Any]]:
    """The rows of one month's export, from the stored records."""
    since, until = month_bounds(month)
    clusters, teams = scopes(session, since, until)
    out: list[dict[str, Any]] = []

    def add(scope: str, value_of: str, rows: Iterable[dict[str, Any]]) -> None:
        for r in rows:
            out.append({"month": month, "kpi_id": r["id"], "scope": scope, "scope_value": value_of, "value": r["value"],
                        "unit": r["unit"], "samples": r["samples"] or 0})

    add("instance", "", database_kpis(session, platform_group, since, until))
    for cid in clusters:
        add("cluster", cid, database_kpis(session, platform_group, since, until, cluster_id=cid))
    for team in teams:
        add("team", team, database_kpis(session, platform_group, since, until, team=team))
    served = list(served)
    within = {"since": since.date(), "until": (until - timedelta(days=1)).date()}    # the sweeps of the month's days
    efficiency = quota_efficiency(session, environment_of, served, **within)
    unit = BY_ID["quota-efficiency"].unit
    out.append({"month": month, "kpi_id": "quota-efficiency", "scope": "instance", "scope_value": "",
                "value": efficiency.median, "unit": unit, "samples": len(efficiency.measured)})
    for cid in sorted({r["clusterId"] for r in efficiency.rows}):
        per = quota_efficiency(session, environment_of, served, cluster_id=cid, **within)
        out.append({"month": month, "kpi_id": "quota-efficiency", "scope": "cluster", "scope_value": cid,
                    "value": per.median, "unit": unit, "samples": len(per.measured)})
    return out


def exported(session: Any, month: date) -> bool:
    return bool(session.scalar(select(func.count()).select_from(KpiExportRow).where(KpiExportRow.month == month)))


def store(session: Any, rows: list[dict[str, Any]]) -> int:
    """Inserts the rows; a row that an earlier run wrote stays as it is. Returns how many were written."""
    if not rows:
        return 0
    result = session.execute(insert(KpiExportRow).values(rows).on_conflict_do_nothing(
        index_elements=[KpiExportRow.month, KpiExportRow.kpi_id, KpiExportRow.scope, KpiExportRow.scope_value]))
    return result.rowcount or 0
