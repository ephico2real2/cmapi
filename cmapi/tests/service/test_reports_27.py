"""Story #27, criterion 2: "Reports and monthly KPI export agree with stored records". The reports of docs/02's endpoint catalog
(GET /api/v1/reports/namespaces?createdSince=, /reports/quota-efficiency, /reports/unmanaged-namespaces) and the monthly KPI
export of the worker job kpi_export (GET /api/v1/reports/kpis), each checked against the rows that the database holds."""
from __future__ import annotations

import statistics
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import text

from cmapi.core.db.models import AnalysisSweepRow, KpiExportRow, NamespaceVerdictRow
from cmapi.core.db.repo import JobRepo
from cmapi.core.kpi import database_kpis
from cmapi.core.kpi_export import compute, last_complete_month, month_bounds
from conftest import build_world
from test_flow import AMY, NS, OLA, OPAL, auth, run_jobs

VIEWER = dict(roles=["cmapi-viewer"], groups=[])


def create(client, keys, name: str, tier: str = "small", team: str = "payments") -> dict:
    body = {**NS, "namespace": name, "tier": tier, "labels": {**NS["labels"], "cmapi.net/team": team}}
    r = client.post("/api/v1/clusters/CRC/namespaces", json=body,
                    headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}", "Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 202, r.text
    return r.json()


def get(client, keys, path: str, who: str = "opal", role: dict = OPAL):
    return client.get(path, headers=auth(keys, who, **role))


# ------------------------------------------------------------------------------------------------- namespaces created

def test_the_namespaces_report_counts_the_synced_creates_of_the_window(world):
    client, ctx, git, kube, validator, keys = world
    first = create(client, keys, "payments-dev")
    second = create(client, keys, "ledger-dev", team="ledger")
    run_jobs(ctx)
    pending = create(client, keys, "orders-dev", tier="large")        # waits for approvers: not created
    assert pending["status"] == "pending_approval"
    with ctx.db.session() as s:                                      # the first namespace was made 40 days ago
        s.execute(text("UPDATE change_requests SET created_at = now() - interval '40 days 3 minutes', "
                       "finished_at = now() - interval '40 days' WHERE request_id = :r"), {"r": first["requestId"]})
    body = get(client, keys, "/api/v1/reports/namespaces?createdSince=30d").json()
    assert [i["namespace"] for i in body["items"]] == ["ledger-dev"] and body["total"] == 1
    item = body["items"][0]
    assert item["requestId"] == second["requestId"] and item["team"] == "ledger" and item["tier"] == "small"
    assert item["approval"].startswith("auto:") and item["requestedBy"] == "ola" and item["leadTimeSeconds"] >= 0
    assert body["byCluster"] == {"CRC": 1} and body["byEnvironment"] == {"dev": 1} and body["byTeam"] == {"ledger": 1}
    wide = get(client, keys, "/api/v1/reports/namespaces?createdSince=60d").json()
    # The report agrees with the stored records: every synced create of the window, and nothing else.
    with ctx.db.session() as s:
        stored = set(s.execute(text("SELECT request_id FROM change_requests WHERE plugin = 'namespaces' AND action = 'create' "
                                    "AND status = 'synced' AND finished_at >= now() - interval '60 days'")).scalars())
    assert {i["requestId"] for i in wide["items"]} == stored == {first["requestId"], second["requestId"]}
    assert wide["byTeam"] == {"ledger": 1, "payments": 1}


def test_the_namespaces_report_pages_and_refuses_a_bad_window(world):
    client, ctx, git, kube, validator, keys = world
    for name in ("a-dev", "b-dev", "c-dev"):
        create(client, keys, name)
        run_jobs(ctx)
    page = get(client, keys, "/api/v1/reports/namespaces?limit=2").json()
    assert len(page["items"]) == 2 and page["total"] == 3 and page["page"]["nextCursor"]
    rest = get(client, keys, f"/api/v1/reports/namespaces?limit=2&cursor={page['page']['nextCursor']}").json()
    assert len(rest["items"]) == 1
    assert {i["namespace"] for i in page["items"] + rest["items"]} == {"a-dev", "b-dev", "c-dev"}
    for bad in ("0d", "30", "396d", "1w"):
        r = get(client, keys, f"/api/v1/reports/namespaces?createdSince={bad}")
        assert r.status_code == 422 and r.json()["code"] == "validation-failed", bad


def test_each_report_needs_reports_read(world):
    client, ctx, git, kube, validator, keys = world
    for path in ("/api/v1/reports/namespaces", "/api/v1/reports/quota-efficiency", "/api/v1/reports/unmanaged-namespaces",
                 "/api/v1/reports/kpis"):
        r = get(client, keys, path, "vi", VIEWER)
        assert r.status_code == 403 and r.json()["code"] == "forbidden", path
        assert client.get(path).status_code == 401, path


def test_a_report_lists_only_the_environments_of_the_callers_permission(test_config: Path, fresh_db, keys, monkeypatch,
                                                                       tmp_path):
    """A role that holds reports:read in rnd only reads no dev namespace (docs/14, the environment limit)."""
    config = tmp_path / "config"
    config.mkdir()
    for f in test_config.iterdir():
        (config / f.name).write_text(f.read_text())
    (config / "authz-roles.yaml").write_text((config / "authz-roles.yaml").read_text().replace(
        "roles:\n", "roles:\n  cmapi-reports-rnd:\n    permissions: [reports:read]\n    environments: [rnd]\n", 1))
    with build_world(config, keys, monkeypatch) as (client, ctx, git, kube, validator, keys):
        create(client, keys, "payments-dev")
        run_jobs(ctx)
        rnd_only = dict(roles=["cmapi-reports-rnd"], groups=[])
        assert get(client, keys, "/api/v1/reports/namespaces", "rina", rnd_only).json()["total"] == 0
        assert get(client, keys, "/api/v1/reports/namespaces").json()["total"] == 1
        assert get(client, keys, "/api/v1/reports/unmanaged-namespaces", "rina", rnd_only).json()["clusters"] == []


# ------------------------------------------------------------------------------------------------- quota efficiency

def seed_sweep(ctx, day: date, figures: dict[str, dict[str, tuple[float | None, float | None]]], cluster: str = "CRC") -> None:
    """One usage sweep: namespace -> resource -> (14-day usage peak, quota), stored as capacity/sweep.py stores verdicts."""
    with ctx.db.session() as s:
        s.add(AnalysisSweepRow(cluster_id=cluster, day=day, evaluated_at=datetime.combine(day, datetime.min.time(), timezone.utc),
                               status="complete", step="5m", namespaces=len(figures)))
        for ns, per in figures.items():
            for resource, (peak, quota) in per.items():
                evidence = {"environment": "dev", "window": "14d", "coverage": 1.0, "reason": "seeded"}
                if peak is not None:
                    evidence |= {"p95": peak, "peak": peak, "mean": peak, "requested": quota, "quota": quota}
                verdict = "right-sized" if peak is not None else "insufficient-data"
                s.add(NamespaceVerdictRow(cluster_id=cluster, namespace=ns, day=day, resource=resource, verdict=verdict,
                                          kind="ok" if peak is not None else "info", evidence=evidence))


def test_quota_efficiency_is_the_median_of_each_namespaces_peak_over_its_quota(world):
    client, ctx, git, kube, validator, keys = world
    today = datetime.now(timezone.utc).date()
    seed_sweep(ctx, today - timedelta(days=1), {"old-dev": {"cpu": (9.0, 10.0), "memory": (1.0, 10.0)}})   # an earlier sweep
    seed_sweep(ctx, today, {
        "a-dev": {"cpu": (1.0, 10.0), "memory": (2 * 2**30, 4 * 2**30)},     # CPU 10%, memory 50%: 0.5
        "b-dev": {"cpu": (3.0, 10.0), "memory": (2**30, 10 * 2**30)},        # 0.3
        "c-dev": {"cpu": (8.0, 10.0), "memory": (None, None)},               # 0.8: memory not measured
        "d-dev": {"cpu": (None, None), "memory": (None, None)},              # not measured, never 0
    })
    body = get(client, keys, "/api/v1/reports/quota-efficiency").json()
    assert body["median"] == pytest.approx(0.5) and body["measured"] == 3 and body["notMeasured"] == 1
    assert body["byEnvironment"] == {"dev": pytest.approx(0.5)} and body["byCluster"] == {"CRC": pytest.approx(0.5)}
    assert [i["namespace"] for i in body["items"]] == ["b-dev", "a-dev", "c-dev", "d-dev"], "the least efficient first"
    a = next(i for i in body["items"] if i["namespace"] == "a-dev")
    assert a["cpu"]["ratio"] == pytest.approx(0.1) and a["memory"]["ratio"] == pytest.approx(0.5) and a["efficiency"] == pytest.approx(0.5)
    assert body["items"][-1]["efficiency"] is None and body["items"][-1]["cpu"]["ratio"] is None
    # The KPI is the report's median, from the same stored verdicts.
    k = {r["id"]: r for r in get(client, keys, "/api/v1/admin/kpi").json()["kpis"]}
    assert k["quota-efficiency"]["value"] == pytest.approx(0.5) and k["quota-efficiency"]["samples"] == 3
    assert k["quota-efficiency"]["result"] == "on-target"
    with ctx.db.session() as s:                                      # recomputed from the stored rows
        stored = s.execute(text("SELECT namespace, resource, (evidence->>'peak')::float / (evidence->>'quota')::float "
                                "FROM namespace_verdicts WHERE day = :d AND evidence ? 'peak'"), {"d": today}).all()
    best: dict[str, float] = {}
    for ns, _, ratio in stored:
        best[ns] = max(best.get(ns, 0.0), ratio)
    assert statistics.median(best.values()) == pytest.approx(body["median"])
    by_name = get(client, keys, "/api/v1/reports/quota-efficiency?sort=name").json()
    assert [i["namespace"] for i in by_name["items"]] == ["a-dev", "b-dev", "c-dev", "d-dev"]
    assert get(client, keys, "/api/v1/reports/quota-efficiency?sort=used2").json()["code"] == "invalid-sort"


def test_no_sweep_means_quota_efficiency_is_not_measured(world):
    client, ctx, git, kube, validator, keys = world
    body = get(client, keys, "/api/v1/reports/quota-efficiency").json()
    assert body["median"] is None and body["items"] == [] and body["measured"] == 0
    k = {r["id"]: r for r in get(client, keys, "/api/v1/admin/kpi").json()["kpis"]}
    assert k["quota-efficiency"]["value"] is None and k["quota-efficiency"]["unavailableReason"]


# ------------------------------------------------------------------------------------------------- unmanaged namespaces

def test_the_unmanaged_namespaces_report_counts_each_standing(world):
    client, ctx, git, kube, validator, keys = world
    create(client, keys, "payments-dev")
    run_jobs(ctx)                                                    # managed
    kube.add_unmanaged_namespace("legacy-app")                       # unlabelled
    kube.add_unmanaged_namespace("openshift-monitoring")             # excluded: a built-in name
    kube.add_unmanaged_namespace("abc-dev")
    kube.objects[("Namespace", "", "abc-dev")]["metadata"]["labels"] = {"cmapi.net/adopt": "true",
                                                                        "company.net/provisioner": "cluster-configs"}
    ctx.registry.cache("CRC")._list("Namespace")
    body = get(client, keys, "/api/v1/reports/unmanaged-namespaces").json()
    [crc] = body["clusters"]
    assert crc["measured"] and crc["environment"] == "dev"
    assert crc["counts"]["managed"] == 1 and crc["counts"]["candidate"] == 1 and crc["counts"]["unlabelled"] >= 1
    assert crc["counts"]["excluded"] >= 1 and crc["recognised"] == 1
    names = {n["name"]: n for n in crc["namespaces"]}
    assert names["abc-dev"]["state"] == "candidate" and names["abc-dev"]["recognised"] == ["company.net/provisioner=cluster-configs"]
    assert names["legacy-app"]["state"] == "unlabelled" and names["legacy-app"]["rule"] == "not-labelled"
    assert "payments-dev" not in names and "openshift-monitoring" not in names
    # The candidates agree with GET .../adoption/candidates, which reads the cluster itself.
    candidates = get(client, keys, "/api/v1/clusters/CRC/adoption/candidates").json()
    assert {i["name"] for i in candidates["items"]} == {n for n, v in names.items() if v["state"] == "candidate"}
    assert get(client, keys, "/api/v1/reports/unmanaged-namespaces?clusterId=NOPE").json()["code"] == "cluster-not-found"


def test_a_cluster_whose_namespaces_are_not_listed_is_not_measured(world):
    client, ctx, git, kube, validator, keys = world
    state = ctx.registry.cache("CRC").state["Namespace"]
    listed, state.last_good = state.last_good, None
    try:
        [crc] = get(client, keys, "/api/v1/reports/unmanaged-namespaces").json()["clusters"]
    finally:
        state.last_good = listed
    assert crc["measured"] is False and crc["counts"] is None and crc["reason"]


# ------------------------------------------------------------------------------------------------- the monthly KPI export

def test_the_monthly_export_agrees_with_the_stored_records_and_is_written_once(world):
    client, ctx, git, kube, validator, keys = world
    month = last_complete_month(datetime.now(timezone.utc))
    since, until = month_bounds(month)
    auto = create(client, keys, "payments-dev")
    run_jobs(ctx)
    human = create(client, keys, "ledger-dev", tier="large", team="ledger")
    assert client.post(f"/api/v1/requests/{human['requestId']}:approve", json={}, headers=auth(keys, "amy", **AMY)).status_code == 200
    run_jobs(ctx)
    this_month = create(client, keys, "orders-dev")                  # this month: not in last month's export
    run_jobs(ctx)
    mid = since + timedelta(days=10)
    with ctx.db.session() as s:                                      # the first two happened in the middle of last month
        for rid, minutes in ((auto["requestId"], 5), (human["requestId"], 600)):
            s.execute(text("UPDATE change_requests SET created_at = :c, finished_at = :f, merged_at = :f, approved_at = :c "
                           "WHERE request_id = :r"), {"c": mid, "f": mid + timedelta(minutes=minutes), "r": rid})
            s.execute(text("UPDATE request_events SET at = :a WHERE request_id = :r AND event IN ('approved', 'plan_auto_approved')"),
                      {"a": mid + timedelta(minutes=1), "r": rid})
    seed_sweep(ctx, (until - timedelta(days=2)).date(), {"a-dev": {"cpu": (2.0, 10.0), "memory": (1.0, 10.0)}})
    seed_sweep(ctx, (until + timedelta(days=0)).date(), {"a-dev": {"cpu": (9.0, 10.0), "memory": (1.0, 10.0)}})  # next month's
    assert run_jobs_of(ctx, "kpi_export") == 1
    with ctx.db.session() as s:
        stored = {(r.kpi_id, r.scope, r.scope_value): r for r in s.query(KpiExportRow).filter(KpiExportRow.month == month)}
        group = ctx.cfg.approvals.defaults["group"]
        # Each row is the KPI recomputed from the stored requests of the month, for its scope.
        for scope, value_of, kw in (("instance", "", {}), ("cluster", "CRC", {"cluster_id": "CRC"}),
                                    ("team", "payments", {"team": "payments"}), ("team", "ledger", {"team": "ledger"})):
            for row in database_kpis(s, group, since, until, **kw):
                got = stored[(row["id"], scope, value_of)]
                assert got.value == row["value"] and got.samples == row["samples"], (row["id"], scope, value_of)
    assert stored[("lead-time-auto-p90", "instance", "")].value == pytest.approx(300)
    assert stored[("lead-time-auto-p90", "instance", "")].samples == 1, f"{this_month['requestId']} is this month's"
    assert stored[("lead-time-approved-p90", "team", "ledger")].value == pytest.approx(36000)
    assert stored[("approval-turnaround-p50", "instance", "")].value == pytest.approx(60)
    assert stored[("quota-efficiency", "instance", "")].value == pytest.approx(0.2), "the month's last sweep, not the next month's"
    assert stored[("quota-efficiency", "cluster", "CRC")].samples == 1
    # Written once: a second run changes nothing.
    with ctx.db.session() as s:
        s.execute(text("UPDATE change_requests SET status = 'sync_failed'"))
    assert run_jobs_of(ctx, "kpi_export") == 1
    with ctx.db.session() as s:
        again = {(r.kpi_id, r.scope, r.scope_value): (r.value, r.samples) for r in s.query(KpiExportRow)}
    assert again == {k: (r.value, r.samples) for k, r in stored.items()}
    # GET /api/v1/reports/kpis serves the stored rows.
    body = get(client, keys, "/api/v1/reports/kpis").json()
    assert body["month"] == month.strftime("%Y-%m") and body["months"] == [body["month"]]
    served = {(i["kpiId"], i["scope"], i["scopeValue"]): (i["value"], i["samples"]) for i in body["items"]}
    assert served == again
    assert body["items"][0]["scope"] == "instance" and body["items"][-1]["scope"] == "team"
    assert get(client, keys, "/api/v1/reports/kpis?month=1999-01").json()["code"] == "object-not-found"
    assert get(client, keys, "/api/v1/reports/kpis?month=2026-13").json()["code"] == "validation-failed"


def test_the_export_of_a_month_with_no_request_is_null_never_zero(world):
    client, ctx, git, kube, validator, keys = world
    month = date(2026, 1, 1)
    with ctx.db.session() as s:
        rows = compute(s, month, ctx.cfg.approvals.defaults["group"], {"CRC": "dev"}, ctx.cfg.allowed_environments)
    assert {r["scope"] for r in rows} == {"instance"}
    assert all(r["value"] is None and r["samples"] == 0 for r in rows)
    body = get(client, keys, "/api/v1/reports/kpis").json()
    assert body["month"] is None and body["items"] == [] and body["months"] == []


def run_jobs_of(ctx, kind: str) -> int:
    """Makes the recurring job of `kind` due now (queued when there is none) and runs the queue; how many times it ran."""
    with ctx.db.session() as s:
        due = s.execute(text("UPDATE jobs SET run_after = now() - interval '1 second' WHERE kind = :k AND done_at IS NULL"),
                        {"k": kind}).rowcount
        if not due:
            JobRepo(s).enqueue(kind, delay=0, payload={"every": 86400})
    return run_jobs(ctx).count(kind)
