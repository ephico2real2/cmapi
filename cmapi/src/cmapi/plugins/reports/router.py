"""The reports plugin (docs/02, "Endpoint catalog": `reports | GET /api/v1/reports/namespaces?createdSince=30d,
/api/v1/reports/quota-efficiency | Database + capacity schema`; "Module catalog": `plugins/reports | Unmanaged namespaces,
creations, drift`), story #27.

Each report reads stored records and the watch caches (core/reports.py), never a cluster per row, and each needs
`reports:read` (docs/14). A report of rows that belong to an environment lists only the caller's environments of that
permission. GET /reports/kpis serves the monthly KPI export (core/kpi_export.py); like GET /admin/kpi, its figures are the
instance's.

Not here: the drift report (no code sees an OutOfSync state with no open request yet, docs/17 `drift-events`) and showback,
which docs/01 and docs/02 put in the Backlog ("Roadmap plugins": "Showback | New plugin, showback | ... | Backlog").
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, Query
from pydantic import Field
from sqlalchemy import func, select

from cmapi import __version__
from cmapi.core.context import AppContext
from cmapi.core.db.models import KpiExportRow
from cmapi.core.docs import DocumentedRouter
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity
from cmapi.core.kpi_catalog import BY_ID
from cmapi.core.kpi_export import month_bounds
from cmapi.core.listquery import ListQuery, Lister, Sorts
from cmapi.core.models import Api, PageInfo
from cmapi.core.reports import (counts_by, created_namespaces, medians_by, quota_efficiency, unmanaged_namespaces,
                                window_days)
from cmapi.routers import Cursor, Limit, ctx, require

PERMISSION = "reports:read"
LIST_PROBLEMS = ["invalid-cursor", "invalid-limit", "invalid-sort", "validation-failed"]

router = DocumentedRouter("reports", prefix="/api/v1/reports", version=__version__, group="Admin",
                          description="Reports of the instance for the platform team: the namespaces created in a window, "
                                      "the quota efficiency of each namespace from the usage sweep, the namespaces that "
                                      "cmapi does not manage on each cluster, and the monthly KPI export.")


def _envs(c: AppContext, who: Identity) -> set[str]:
    envs = c.cfg.roles.environments(who, PERMISSION)
    return set(c.cfg.allowed_environments) if envs is None else envs


ClusterFilter = Query(default=None, alias="clusterId", examples=["CRC"], description="Only this cluster.")


# ---------------------------------------------------------------------------------------------------- namespaces created

class CreatedNamespace(Api):
    request_id: str = Field(description="The create request", examples=["req-20261105-0001"])
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    namespace: str = Field(description="The namespace", examples=["payments-dev"])
    environment: str = Field(description="Its environment", examples=["dev"])
    team: str | None = Field(description="The team the request named", examples=["payments"])
    tier: str | None = Field(description="The tier it was created with", examples=["small"])
    requested_by: str = Field(description="The username that asked", examples=["ola"])
    approval: str = Field(description="`auto:<policy>` when a policy approved it, `none-required` when its rule asks for no "
                                      "approval, else `people`", examples=["auto:baseline-dev"])
    submitted_at: datetime = Field(description="When the request was submitted", examples=["2026-11-05T10:00:00Z"])
    created_at: datetime = Field(description="When the request reached `synced`: the namespace exists from then",
                                 examples=["2026-11-05T10:04:12Z"])
    lead_time_seconds: float = Field(description="From the submit to `synced`", examples=[252.0])


class NamespacesReport(Api):
    created_since: str = Field(description="The window asked for", examples=["30d"])
    from_: datetime = Field(alias="from", description="The start of the window", examples=["2026-11-02T10:00:00Z"])
    to: datetime = Field(description="The end of the window: the time of the call", examples=["2026-12-02T10:00:00Z"])
    total: int = Field(description="Namespaces created in the window, in the caller's environments", examples=[12])
    by_cluster: dict[str, int] = Field(description="The same, per cluster", examples=[{"CRC": 12}])
    by_environment: dict[str, int] = Field(description="The same, per environment", examples=[{"dev": 9, "rnd": 3}])
    by_team: dict[str, int] = Field(description="The same, per team; `\"\"` for a request with no team",
                                    examples=[{"payments": 7, "ledger": 5}])
    by_approval: dict[str, int] = Field(description="The same, per approval: each policy, `none-required`, and `people`",
                                        examples=[{"auto:baseline-dev": 9, "people": 3}])
    items: list[CreatedNamespace] = Field(description="One page of the namespaces, newest first")
    page: PageInfo = Field(description="Paging")


NEWEST = Sorts({"newest": lambda r: r["_at"]})


@router.read("/namespaces", summary="List the namespaces created in a window",
             returns="The namespaces that create requests made in the window, counted per cluster, environment, team and "
                     "approval, with one page of them, newest first.",
             permission=PERMISSION, response_model=NamespacesReport, problems=LIST_PROBLEMS)
def namespaces(created_since: str = Query(default="30d", alias="createdSince", examples=["30d"],
                                          description="The window: the days before now, `1d` to `395d`. Another value "
                                                      "returns 422 `validation-failed`."),
               cluster_id: str | None = ClusterFilter, limit: Limit = 50, cursor: Cursor = None,
               who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """Each namespace that a create request made in the window: the request reached `synced`, so the namespace exists on its
    cluster. Read from the stored requests of the caller's environments where it holds `reports:read`. The counts cover every
    namespace of the window; `items` is one page of them."""
    days = window_days(created_since, "createdSince")
    until = datetime.now(timezone.utc)
    since = until - timedelta(days=days)
    with c.db.session() as s:
        rows = created_namespaces(s, since, until, _envs(c, who), cluster_id)
    paging = [{**r, "name": r["namespace"], "_at": r["createdAt"].timestamp()} for r in rows]
    page = Lister(c.lister.secret, NEWEST).page(paging, ListQuery(sort="newest", limit=limit, cursor=cursor, context={
        "createdSince": created_since, "clusterId": cluster_id or ""}))
    for item in page["items"]:
        item.pop("name", None)
        item.pop("_at", None)
    page.pop("letters", None)
    return {"createdSince": created_since, "from": since, "to": until, "total": len(rows),
            "byCluster": counts_by(rows, "clusterId"), "byEnvironment": counts_by(rows, "environment"),
            "byTeam": counts_by(rows, "team"), "byApproval": counts_by(rows, "approval"), **page}


# ---------------------------------------------------------------------------------------------------- quota efficiency

class ResourceEfficiency(Api):
    peak: float | None = Field(description="The 14-day usage peak: cores for CPU, bytes for memory. Null when not measured",
                               examples=[3.4])
    quota: float | None = Field(description="The quota's hard value in the same unit. Null for no quota, and for one that "
                                            "cmapi cannot read", examples=[16.0])
    ratio: float | None = Field(description="`peak` over `quota`, 0 and up. Null without both", examples=[0.21])


class NamespaceEfficiency(Api):
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    namespace: str = Field(description="The namespace", examples=["payments-dev"])
    environment: str | None = Field(description="Its environment", examples=["dev"])
    day: date = Field(description="The day of the usage sweep that measured it", examples=["2026-12-01"])
    cpu: ResourceEfficiency = Field(description="CPU")
    memory: ResourceEfficiency = Field(description="Memory")
    efficiency: float | None = Field(description="The higher of the CPU and memory ratios: how much of its quota the namespace "
                                                 "uses at its peak. Null when neither is measured, and when cmapi "
                                                 "cannot read the CPU or the memory quota, which may be the higher one: "
                                                 "the namespace's row of GET /api/v1/quotas names the quantity",
                                     examples=[0.31])


class QuotaEfficiencyReport(Api):
    median: float | None = Field(description="The median efficiency over the measured namespaces: docs/17's `quota-efficiency`. "
                                             "Null when none is measured", examples=[0.31])
    target: str = Field(description="docs/17's proposed target", examples=["over 40%"])
    measured: int = Field(description="Namespaces with an efficiency", examples=[40])
    not_measured: int = Field(description="Namespaces of the sweeps with no efficiency: no quota, no usage figure, or a "
                                          "CPU or memory quota that cmapi cannot read", examples=[3])
    by_environment: dict[str, float] = Field(description="The median per environment", examples=[{"dev": 0.28, "rnd": 0.35}])
    by_cluster: dict[str, float] = Field(description="The median per cluster", examples=[{"CRC": 0.31}])
    items: list[NamespaceEfficiency] = Field(description="One page of the namespaces")
    page: PageInfo = Field(description="Paging")


# The least efficient first, so the namespaces that hold the most unused quota lead; not measured last.
EFFICIENCY = Sorts({"efficiency": lambda r: -r["efficiency"] if r["efficiency"] is not None else -1e18})


@router.read("/quota-efficiency", summary="Get the quota efficiency of each namespace",
             returns="The median of the namespaces' usage peak over their quota, per environment and cluster, with one page "
                     "of the namespaces.",
             permission=PERMISSION, response_model=QuotaEfficiencyReport, problems=LIST_PROBLEMS)
def quota_efficiency_report(cluster_id: str | None = ClusterFilter,
                            sort: str = Query(default="efficiency", examples=["efficiency"],
                                              description="`efficiency`: the least efficient first, the namespaces not "
                                                          "measured last; `name`: by namespace. Another value returns 400 "
                                                          "`invalid-sort`."),
                            limit: Limit = 50, cursor: Cursor = None,
                            who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """docs/17's quota efficiency, namespace by namespace, from each cluster's latest daily usage sweep (#310): the 14-day usage
    peak of CPU and of memory divided by the quota's hard value, and the higher of the two. A namespace with no quota or no
    usage figure is listed with a null efficiency, never 0. So is one whose CPU or memory quota cmapi cannot read, even when
    the other resource has a ratio: the unread one may be the higher. The median is over every measured namespace of the
    caller's environments where it holds `reports:read`, as the KPI is."""
    environment_of = {cid: st.environment for cid, st in c.registry.clusters.items()}
    with c.db.session() as s:
        eff = quota_efficiency(s, environment_of, _envs(c, who), cluster_id)
    paging = [{**r, "name": r["namespace"]} for r in eff.rows]
    page = Lister(c.lister.secret, EFFICIENCY).page(paging, ListQuery(sort=sort, limit=limit, cursor=cursor, context={
        "clusterId": cluster_id or ""}))
    for item in page["items"]:
        item.pop("name", None)
    page.pop("letters", None)
    return {"median": eff.median, "target": BY_ID["quota-efficiency"].target, "measured": len(eff.measured),
            "notMeasured": len(eff.rows) - len(eff.measured), "byEnvironment": medians_by(eff.rows, "environment"),
            "byCluster": medians_by(eff.rows, "clusterId"), **page}


# ---------------------------------------------------------------------------------------------------- unmanaged namespaces

class StandingCounts(Api):
    managed: int = Field(description="Namespaces that cmapi manages: the managed label, or a folder in Git", examples=[12])
    candidate: int = Field(description="Labelled for adoption, and nothing stops it", examples=[1])
    skipped: int = Field(description="Labelled for adoption, and a rule stops it (GET .../adoption/skipped)", examples=[0])
    unlabelled: int = Field(description="Not managed, not excluded and not labelled: reported, never adopted", examples=[4])
    excluded: int = Field(description="Built-in, reserved, configured or terminating: never managed", examples=[63])


class UnmanagedNamespace(Api):
    name: str = Field(description="The namespace", examples=["legacy-app"])
    state: str = Field(description="`candidate`, `skipped` or `unlabelled`", examples=["unlabelled"])
    rule: str | None = Field(description="Why it is not a candidate: `not-labelled`, `tracked-elsewhere`, `managed`, "
                                         "`excluded` or `terminating`. Null for a candidate", examples=["not-labelled"])
    recognised: list[str] = Field(description="The adoption labels of metadata-keys.yaml that it carries: made by another "
                                              "tool", examples=[["company.net/provisioner=cluster-configs"]])
    application: str | None = Field(description="The Argo CD Application that tracks it, when another one does",
                                    examples=[None])


class UnmanagedCluster(Api):
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    environment: str = Field(description="Its environment", examples=["dev"])
    measured: bool = Field(description="False when its namespaces are not listed or Git cannot list its folders", examples=[True])
    reason: str | None = Field(description="Why it is not measured", examples=[None])
    counts: StandingCounts | None = Field(description="Its namespaces by standing. Null when not measured")
    recognised: int | None = Field(description="Namespaces not managed that carry an adoption label", examples=[1])
    namespaces: list[UnmanagedNamespace] = Field(description="Each namespace that cmapi does not manage and that is not "
                                                             "excluded, by name")


class UnmanagedReport(Api):
    clusters: list[UnmanagedCluster] = Field(description="Each cluster of the caller's environments, by ID")


@router.read("/unmanaged-namespaces", summary="List the namespaces that cmapi does not manage",
             returns="Per cluster: its namespaces counted as managed, candidate, skipped, unlabelled and excluded, and each "
                     "one that cmapi does not manage.",
             permission=PERMISSION, response_model=UnmanagedReport, problems=["cluster-not-found"])
def unmanaged(cluster_id: str | None = ClusterFilter, who: Identity = Depends(require(PERMISSION)),
              c: AppContext = Depends(ctx)) -> dict:
    """docs/02, Adoption plugin: "Per cluster: managed, candidates, recognised, unlabelled unmanaged, excluded. Unlabelled
    namespaces are reported, never adopted." Each namespace stands as GET .../adoption/candidates decides (the adoption
    design's D1, with adoption.yaml's exclusions and the folders of Git), read from the cluster's watch cache rather than a
    list call per cluster. A cluster whose namespaces are not listed is reported with `measured` false and why, never as a
    cluster with no namespace."""
    envs = _envs(c, who)
    # A cluster outside the caller's environments answers as an unknown one does, as the capacity routes do (docs/14).
    if cluster_id is not None and c.registry.get(cluster_id).environment not in envs:        # get: 404 cluster-not-found
        raise Problem(404, "cluster-not-found", f"Unknown cluster {cluster_id}")
    rows = unmanaged_namespaces(c, envs)
    return {"clusters": [r for r in rows if cluster_id is None or r["clusterId"] == cluster_id]}


# ---------------------------------------------------------------------------------------------------- KPI export

MONTH = re.compile(r"^([0-9]{4})-(0[1-9]|1[0-2])$")


class KpiExportItem(Api):
    kpi_id: str = Field(description="The KPI's ID in docs/17", examples=["change-failure-rate"])
    name: str = Field(description="Its name", examples=["Change failure rate"])
    scope: str = Field(description="`instance`, `cluster` or `team`", examples=["cluster"])
    scope_value: str = Field(description="The cluster or the team; `\"\"` for the instance", examples=["CRC"])
    value: float | None = Field(description="The value over the month. Null when nothing was measured, never zero",
                                examples=[0.021])
    unit: str = Field(description="`seconds` or `ratio`", examples=["ratio"])
    samples: int = Field(description="How many records gave the value", examples=[48])


class KpiExport(Api):
    month: str | None = Field(description="The month, `YYYY-MM` in UTC. Null when no month is exported yet", examples=["2026-11"])
    from_: datetime | None = Field(alias="from", description="The month's first instant", examples=["2026-11-01T00:00:00Z"])
    to: datetime | None = Field(description="The next month's first instant, not included", examples=["2026-12-01T00:00:00Z"])
    exported_at: datetime | None = Field(description="When the worker wrote the export", examples=["2026-12-01T00:04:00Z"])
    months: list[str] = Field(description="Every exported month, newest first", examples=[["2026-11", "2026-10"]])
    items: list[KpiExportItem] = Field(description="The export's rows: the instance, then each cluster, then each team")


@router.read("/kpis", summary="Get a monthly KPI export",
             returns="The KPI rows of one exported month, for the instance, each cluster and each team, with the months "
                     "exported.",
             permission=PERMISSION, response_model=KpiExport, problems=["object-not-found", "validation-failed"])
def kpi_export(month: str | None = Query(default=None, examples=["2026-11"],
                                         description="The month, `YYYY-MM`. Without it, the newest exported month. A month "
                                                     "with no export returns 404 `object-not-found`."),
               who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """The monthly KPI export that the worker's daily job kpi_export writes once for each complete calendar month (UTC): the
    delivery KPIs of docs/17 for the instance, each cluster and each team that a request of the month names, and the quota
    efficiency for the instance and each cluster from the month's latest usage sweeps. The figures are the instance's, as GET
    /api/v1/admin/kpi's are. A value that was not measured is null, never zero."""
    wanted: date | None = None
    if month is not None:
        m = MONTH.fullmatch(month)
        if m is None or int(m[1]) == 0:                      # date() has no year 0
            raise Problem.unprocessable("validation-failed", f"month is YYYY-MM, not {month!r}")
        wanted = date(int(m[1]), int(m[2]), 1)
    with c.db.session() as s:
        months = list(s.scalars(select(KpiExportRow.month).distinct().order_by(KpiExportRow.month.desc())))
        if wanted is None and months:
            wanted = months[0]
        if wanted is not None and wanted not in months:
            raise Problem(404, "object-not-found", f"No KPI export for {month}: the worker exports a month after it ends")
        rows = list(s.scalars(select(KpiExportRow).where(KpiExportRow.month == wanted))) if wanted else []
        exported_at = s.scalar(select(func.min(KpiExportRow.exported_at)).where(KpiExportRow.month == wanted)) if wanted else None
    order = {"instance": 0, "cluster": 1, "team": 2}
    rows.sort(key=lambda r: (order[r.scope], r.scope_value, list(BY_ID).index(r.kpi_id) if r.kpi_id in BY_ID else len(BY_ID)))
    since, until = month_bounds(wanted) if wanted else (None, None)
    return {"month": wanted.strftime("%Y-%m") if wanted else None, "from": since, "to": until, "exportedAt": exported_at,
            "months": [m.strftime("%Y-%m") for m in months],
            "items": [{"kpiId": r.kpi_id, "name": BY_ID[r.kpi_id].name if r.kpi_id in BY_ID else r.kpi_id, "scope": r.scope,
                       "scopeValue": r.scope_value, "value": r.value, "unit": r.unit, "samples": r.samples} for r in rows]}
