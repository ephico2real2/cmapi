"""Stories #27 and #29 on the running app: the usage, analysis and recommendation routes, the shadow period, the off-peak
sweep, the opted-in rightsizing loop behind its switch, the capacity history and forecast, the capacity check, and the stored
rebalance report and placement backtest.

#27, criterion 1: "Daily off-peak usage sweep produces documented verdicts with a 30-day shadow period; missing data is
explicit". #29, criteria 1 to 3: "Only opted-in rnd/qa namespaces enter rightsizing; recommendations and weekly rebalance
reports are traceable", "First approved rightsizing PRs merge through the normal pipeline; 30-day placement backtest reports
zero overcommit breaches", "Automatic decreases require the outstanding product decision before activation".

Thanos is usage_fake.FakeMetrics (tests/core), which answers the real PromQL from figures; the sweep, the storage, the
pipeline and the routes are the real ones."""
from __future__ import annotations

import sys
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import update

sys.path.append(str(Path(__file__).resolve().parents[1] / "core"))     # usage_fake; after tests/service, whose test_usage_verdicts_310 is the one meant

from cmapi.capacity.snapshots import SnapshotRepo                         # noqa: E402
from cmapi.capacity.usage import PromUsage                                # noqa: E402
from cmapi.capacity.verdicts import AnalysisSettings                      # noqa: E402
from cmapi.core.db.models import (AnalysisSweepRow, CapacityReservationRow, ChangeRequestRow, JobRow,   # noqa: E402
                                  RecommendationRow)
from cmapi.core.db.repo import JobRepo                                    # noqa: E402
from test_flow import AMY, NS, OLA, OPAL, auth, run_jobs                  # noqa: E402
from test_usage_verdicts_310 import ONE, relist, synced_namespace         # noqa: E402
from usage_fake import GiB, Fake, FakeMetrics                             # noqa: E402

RECOS = "/api/v1/clusters/CRC/analysis/recommendations"
ANALYSIS = ONE + "/analysis"
NAME = NS["namespace"]
# payments-dev's 14 days: CPU p95 0.3 of 4 cores requested, memory peak 1.5 GiB of 6 GiB requested: requests-oversized on
# both, and its requests at half of its quota (8 cores, 16 GiB), above dev's quota-oversized floor of 30%.
WASTEFUL = Fake(cpu=(0.3, 0.3, 0.3, 0.5, None), memory=(GiB, GiB, GiB, 1.5 * GiB, None),
                quota={"cpu": (0.5, 0.0, 0.6), "memory": (0.4, 0.0, 0.5)},
                pods={"cpu": (4.0, 8.0), "memory": (6 * GiB, 12 * GiB)})


def headers(world, who=OLA, user="ola", **extra):
    client, ctx, git, kube, validator, keys = world
    return {**auth(keys, user, **who), **extra}


def judged(world, fake: Fake = WASTEFUL, *, analysis: AnalysisSettings | None = None) -> FakeMetrics:
    """payments-dev created and synced 40 days ago (so its first quota is older than docs/03's 30 quiet days), its pods
    requesting 4 cores and 6 GiB of its 8 and 16, and Thanos answering `fake` for it."""
    client, ctx, git, kube, validator, keys = world
    synced_namespace(world)
    quota = kube.objects[("ResourceQuota", NAME, f"{NAME}-quota")]
    quota["status"]["used"].update({"requests.cpu": "4", "requests.memory": "6Gi"})
    relist(ctx)
    with ctx.db.session() as s:
        s.execute(update(ChangeRequestRow).values(merged_at=datetime.now(timezone.utc) - timedelta(days=40)))
    metrics = FakeMetrics({NAME: fake})
    ctx.usage = ctx.pipeline.usage = PromUsage(metrics)
    if analysis is not None:
        ctx.analysis = analysis
    return metrics


def sweep_now(world, payload: dict | None = None) -> list[str]:
    client, ctx, git, kube, validator, keys = world
    with ctx.db.session() as s:
        JobRepo(s).enqueue("usage_sweep", payload=payload)
    return run_jobs(ctx)


def open_reco(world, who=OLA, user="ola") -> dict:
    client = world[0]
    r = client.get(RECOS, headers=headers(world, who, user))
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert len(items) == 1, items
    return items[0]


# --------------------------------------------------------------------------- #29: traceable recommendations

def test_the_sweep_makes_a_traceable_recommendation_with_docs03s_sizing(world):
    judged(world)
    assert sweep_now(world) == ["usage_sweep"]
    reco = open_reco(world)
    # CPU: requests 0.3 × 1.10 up to 0.25 = 0.5 core; quota max(0.5, 4) × 1.10 = 4.4, up to 5 cores (8 - 37.5%).
    # Memory: 1.5 GiB × 1.10 up to 256 MiB = 1.75 GiB; quota max(1.75, 6) × 1.10 = 6.6 -> 7 GiB, capped at 50% of 16: 8 GiB.
    assert (reco["namespace"], reco["state"], reco["direction"], reco["adviceOnly"]) == (NAME, "open", "decrease", False)
    assert reco["proposed"]["quota"] == {"requests.cpu": "5", "requests.memory": "8Gi", "pods": "50"}
    assert reco["proposed"]["tier"] is None
    assert reco["proposed"]["cpu"] == {"quota": 5000, "requests": 500}
    assert reco["current"]["cpu"] == {"quota": 8000, "requested": 4000}
    assert reco["freed"]["cpu"] == {"quota": 3000, "nodes": 3500}
    ev = reco["evidence"]
    assert {v["verdict"] for v in ev["verdicts"]} == {"requests-oversized"}
    assert ev["figures"]["cpu"]["p95"] == 0.3 and ev["headroomFactor"] == 1.1 and ev["quotaBuffer"] == 1.1
    assert any("capped at 50%" in g for g in ev["guardrails"])
    # The analysis of the namespace names it beside its verdicts and their evidence.
    a = world[0].get(ANALYSIS, headers=headers(world)).json()
    assert a["state"] == "ok" and a["recommendation"]["id"] == reco["id"]
    assert a["headline"]["verdict"] == "requests-oversized" and len(a["verdicts"]) == 2
    assert "workloads" in a["notMeasured"]
    # A second sweep with the same data keeps it. Once memory is quota-tight, a risk, no decrease is recommended: "newer data
    # changed it", so it is superseded and none is open.
    sweep_now(world)
    assert open_reco(world)["id"] == reco["id"]
    world[1].usage.metrics.namespaces[NAME] = Fake(cpu=WASTEFUL.cpu, memory=WASTEFUL.memory,
                                                   quota={"cpu": (0.5, 0.0, 0.6), "memory": (0.4, 0.5, 0.5)})
    sweep_now(world)
    with world[1].db.session() as s:
        assert [r.state for r in s.query(RecommendationRow)] == ["superseded"]


def test_the_list_of_namespaces_is_worst_first_and_filters(world):
    judged(world)
    sweep_now(world)
    client = world[0]
    page = client.get("/api/v1/clusters/CRC/analysis/namespaces", headers=headers(world)).json()
    assert page["state"] == "ok" and page["counts"] == {"risk": 0, "waste": 1, "info": 0, "ok": 0}
    row = page["items"][0]
    assert (row["name"], row["verdict"], row["kind"], row["team"]) == (NAME, "requests-oversized", "waste", "payments")
    assert row["recommendationId"] and row["freedCpu"] == 3000
    none = client.get("/api/v1/clusters/CRC/analysis/namespaces?verdict=quota-tight", headers=headers(world)).json()
    assert none["items"] == [] and none["page"]["total"] == 0
    bad = client.get("/api/v1/clusters/CRC/analysis/namespaces?verdict=fine", headers=headers(world))
    assert bad.status_code == 422 and bad.json()["code"] == "validation-failed"
    assert client.get("/api/v1/clusters/NOPE/analysis/namespaces", headers=headers(world)).status_code == 404


def test_the_counts_are_each_kinds_over_the_other_filters(world):
    """#971: `counts` are the numbers of the four kinds' chips, faceted as Solr's excluded tagged filter and Elasticsearch's
    post_filter count: `kind` narrows the rows and not the counts, while `team` and `verdict` narrow both. payments-dev, of
    team payments, is the cluster's one namespace, judged requests-oversized, a waste."""
    judged(world)
    sweep_now(world)

    def listed(params: str) -> dict:
        r = world[0].get(f"/api/v1/clusters/CRC/analysis/namespaces?{params}", headers=headers(world))
        assert r.status_code == 200, r.text
        return r.json()

    waste, none = {"risk": 0, "waste": 1, "info": 0, "ok": 0}, {"risk": 0, "waste": 0, "info": 0, "ok": 0}
    risk = listed("kind=risk")
    assert (risk["items"], risk["page"]["total"], risk["counts"]) == ([], 0, waste)
    wasted = listed("kind=waste")
    assert ([r["name"] for r in wasted["items"]], wasted["page"]["total"], wasted["counts"]) == ([NAME], 1, waste)
    assert listed("kind=risk&team=payments")["counts"] == waste
    assert listed("kind=risk&team=billing")["counts"] == none
    assert listed("kind=risk&verdict=requests-oversized")["counts"] == waste
    assert listed("kind=waste&verdict=quota-tight")["counts"] == none


# --------------------------------------------------------------------------- #29: apply through the normal pipeline

def test_apply_opens_an_ordinary_change_request_and_records_it(world):
    judged(world)
    sweep_now(world)
    client, ctx = world[0], world[1]
    reco = open_reco(world)
    etag = client.get(ONE, headers=headers(world)).json()["etag"]
    path = f"{ONE}/recommendations/{reco['id']}:apply"
    assert client.post(path, headers=headers(world)).status_code == 428, "If-Match, as a PATCH of the namespace"
    plan = client.post(path + "?dryRun=true", headers={**headers(world), "If-Match": f'"{etag}"'})
    assert plan.status_code == 200, plan.text
    assert "clusters/CRC/namespaces/payments-dev/resourcequota-payments-dev-quota.yaml" in plan.json()["changes"]
    no_key = {k: v for k, v in headers(world, **{"If-Match": f'"{etag}"'}).items() if k != "Idempotency-Key"}
    assert client.post(path, headers=no_key).json()["code"] == "idempotency-key-required"
    key = str(uuid.uuid4())
    r = client.post(path, headers={**headers(world), "If-Match": f'"{etag}"', "Idempotency-Key": key})
    assert r.status_code == 202, r.text
    request_id = r.json()["requestId"]
    with ctx.db.session() as s:
        row = s.get(ChangeRequestRow, request_id)
        assert reco["id"] in row.justification and "requests-oversized" in row.justification
        assert row.plan["facts"]["quotaIncreasePct"] <= 0, "a decrease: no key rises"
    again = client.post(path, headers={**headers(world), "If-Match": f'"{etag}"', "Idempotency-Key": key})
    assert again.status_code == 202 and again.json()["requestId"] == request_id, "a retry with the key is a replay"
    other = client.post(path, headers={**headers(world), "If-Match": f'"{etag}"'})
    assert other.status_code == 409 and other.json()["code"] == "recommendation-not-open"
    applied = client.get(RECOS + "?state=applied", headers=headers(world)).json()["items"][0]
    assert (applied["state"], applied["requestId"], applied["stateBy"]) == ("applied", request_id, "ola")
    # The request runs the normal pipeline to synced; the new quota is live.
    run_jobs(ctx)
    with ctx.db.session() as s:
        assert s.get(ChangeRequestRow, request_id).status == "synced"
    live = world[3].objects[("ResourceQuota", NAME, f"{NAME}-quota")]["spec"]["hard"]
    assert (live["requests.cpu"], live["requests.memory"]) == ("5", "8Gi")


def test_a_recommendation_whose_quota_moved_is_stale_and_superseded(world):
    judged(world)
    sweep_now(world)
    client, ctx = world[0], world[1]
    reco = open_reco(world)
    with ctx.db.session() as s:
        row = s.get(RecommendationRow, uuid.UUID(reco["id"]))
        row.current_size = {**row.current_size, "quota": {**row.current_size["quota"], "requests.cpu": 12.0}}
    etag = client.get(ONE, headers=headers(world)).json()["etag"]
    r = client.post(f"{ONE}/recommendations/{reco['id']}:apply", headers={**headers(world), "If-Match": f'"{etag}"'})
    assert r.status_code == 409 and r.json()["code"] == "recommendation-stale", r.text
    assert "requests.cpu" in r.json()["detail"]
    assert client.get(RECOS + "?state=superseded", headers=headers(world)).json()["items"][0]["id"] == reco["id"]


def test_dismiss_takes_a_reason_and_an_end_date_and_holds_the_namespace_until_it(world):
    judged(world)
    sweep_now(world)
    client, ctx = world[0], world[1]
    reco = open_reco(world)
    path = f"{ONE}/recommendations/{reco['id']}:dismiss"
    today = datetime.now(timezone.utc).date()
    late = client.post(path, json={"reason": "batch", "until": (today + timedelta(days=400)).isoformat()}, headers=headers(world))
    assert late.status_code == 422 and late.json()["code"] == "validation-failed"
    assert client.post(path + "?dryRun=true", json={"reason": "x", "until": (today + timedelta(days=5)).isoformat()},
                       headers=headers(world)).json()["code"] == "dry-run-not-supported"
    ok = client.post(path, json={"reason": "Month-end batch", "until": (today + timedelta(days=30)).isoformat()},
                     headers=headers(world))
    assert ok.status_code == 200, ok.text
    assert (ok.json()["state"], ok.json()["dismissedReason"], ok.json()["stateBy"]) == ("dismissed", "Month-end batch", "ola")
    sweep_now(world)
    assert client.get(RECOS, headers=headers(world)).json()["items"] == [], "no new one while the dismissal holds"
    again = client.post(path, json={"reason": "x", "until": (today + timedelta(days=5)).isoformat()}, headers=headers(world))
    assert again.status_code == 409 and again.json()["code"] == "recommendation-not-open"
    unknown = client.post(f"{ONE}/recommendations/not-a-uuid:dismiss",
                          json={"reason": "x", "until": (today + timedelta(days=5)).isoformat()}, headers=headers(world))
    assert unknown.status_code == 404 and unknown.json()["code"] == "recommendation-not-found"


# --------------------------------------------------------------------------- #29: the loop behind its switch

def opted_in(world) -> None:
    client, ctx, git, kube, validator, keys = world
    kube.objects[("Namespace", "", NAME)]["metadata"]["labels"]["cmapi.net/rightsizing"] = "auto"
    ctx.registry.cache("CRC")._list("Namespace")


def weekly(world) -> list[str]:
    ctx = world[1]
    with ctx.db.session() as s:
        JobRepo(s).enqueue("capacity_weekly")
    return run_jobs(ctx, limit=1)


def test_automatic_decreases_are_off_by_default_so_the_loop_opens_no_request(world):
    """#29, criterion 3: "Automatic decreases require the outstanding product decision before activation". The instance's
    analysis.yaml names no rightsizing block: the switch is off, and an opted-in decrease goes to the team instead."""
    judged(world, analysis=AnalysisSettings({"shadowDays": 0, "rightsizing": {"environments": ["dev"]}}, {"rnd", "dev"}))
    opted_in(world)
    sweep_now(world)
    assert world[1].analysis.auto_apply_decreases is False
    assert weekly(world) == ["capacity_weekly"]
    reco = open_reco(world)
    assert reco["state"] == "open" and reco["optedIn"] is True and reco["notifiedOn"] is not None
    with world[1].db.session() as s:
        assert s.query(ChangeRequestRow).filter(ChangeRequestRow.reason == "rightsizing").count() == 0


def test_with_the_switch_on_only_an_opted_in_decrease_of_a_rightsizing_environment_is_applied(world):
    """#29, criteria 1 and 2: only opted-in namespaces of the rightsizing environments enter; the decrease is an ordinary
    request, cmapi's own, decided by the approval rules and delivered through the pipeline."""
    on = AnalysisSettings({"shadowDays": 0, "rightsizing": {"environments": ["dev"], "autoApplyDecreases": True}},
                          {"rnd", "dev"})
    judged(world, analysis=on)
    sweep_now(world)
    weekly(world)
    assert open_reco(world)["state"] == "open", "not opted in: told, never applied"
    opted_in(world)
    off_env = AnalysisSettings({"shadowDays": 0, "rightsizing": {"environments": ["rnd"], "autoApplyDecreases": True}},
                               {"rnd", "dev"})
    world[1].analysis = off_env
    weekly(world)
    assert open_reco(world)["state"] == "open", "dev is not a rightsizing environment here"
    world[1].analysis = on
    weekly(world)
    applied = world[0].get(RECOS + "?state=applied", headers=headers(world)).json()["items"]
    assert len(applied) == 1 and applied[0]["stateBy"] == "cmapi-rightsizing"
    with world[1].db.session() as s:
        row = s.get(ChangeRequestRow, applied[0]["requestId"])
        assert (row.reason, row.requester_username, row.requester_kind) == ("rightsizing", "cmapi-rightsizing", "service")
        assert row.plan["facts"]["rightsizing"] is True and row.plan["facts"]["rightsizingRiskVerdict"] is False
        # dev's rule asks no approver for a change, and no rightsizing policy is shipped: a person decides cmapi's decrease
        # (docs/03: "Rightsizing decreases may auto-approve: Yes, by policy"). Nothing is delivered before that.
        assert row.status == "pending_approval"
    run_jobs(world[1])
    with world[1].db.session() as s:
        assert s.get(ChangeRequestRow, applied[0]["requestId"]).status == "pending_approval"
    approved = world[0].post(f"/api/v1/requests/{applied[0]['requestId']}:approve", json={},
                             headers=headers(world, AMY, "amy"))
    assert approved.status_code == 200, approved.text
    run_jobs(world[1])
    with world[1].db.session() as s:
        assert s.get(ChangeRequestRow, applied[0]["requestId"]).status == "synced"


def test_no_token_may_carry_the_rightsizing_identity(world):
    client, ctx, git, kube, validator, keys = world
    r = client.get("/api/v1/me", headers={"Authorization": f"Bearer {keys.token('cmapi-rightsizing', roles=['cmapi-admin'])}"})
    assert r.status_code == 401 and "cmapi-rightsizing" in r.json()["detail"]


# --------------------------------------------------------------------------- #27: shadow period, off-peak, missing data

def test_in_the_shadow_period_only_platform_leads_see_verdicts_and_recommendations(world):
    judged(world, analysis=AnalysisSettings({"shadowDays": 30}, {"rnd", "dev"}))
    sweep_now(world)
    client = world[0]
    row = client.get("/api/v1/quotas", headers=headers(world)).json()["items"][0]
    until = (datetime.now(timezone.utc).date() + timedelta(days=30)).isoformat()
    assert (row["verdict"], row["verdictShadowUntil"]) == ("insufficient-data", until)
    assert "shadow period" in row["verdictReason"]
    a = client.get(ANALYSIS, headers=headers(world)).json()
    assert (a["state"], a["shadowUntil"], a["verdicts"], a["recommendation"]) == ("shadow", until, [], None)
    assert client.get(RECOS, headers=headers(world)).json()["items"] == []
    assert client.get("/api/v1/clusters/CRC/analysis/namespaces", headers=headers(world)).json()["state"] == "shadow"
    # A platform lead (reports:read: cmapi-operator) sees them all from the first day.
    lead = headers(world, OPAL, "opal")
    assert client.get("/api/v1/quotas", headers=lead).json()["items"][0]["verdict"] == "requests-oversized"
    assert client.get(ANALYSIS, headers=lead).json()["state"] == "ok"
    reco = client.get(RECOS, headers=lead).json()["items"][0]
    etag = client.get(ONE, headers=lead).json()["etag"]
    hidden = client.post(f"{ONE}/recommendations/{reco['id']}:apply", headers={**headers(world), "If-Match": f'"{etag}"'})
    assert hidden.status_code == 404 and hidden.json()["code"] == "recommendation-not-found"


def test_the_recurring_sweep_takes_each_cluster_once_at_its_off_peak_hour(world):
    judged(world)
    ctx = world[1]
    sweep_now(world, {"every": 3600})                  # never swept: due at once
    with ctx.db.session() as s:
        assert s.query(AnalysisSweepRow).count() == 1
        next_run = s.query(JobRow).filter(JobRow.kind == "usage_sweep", JobRow.done_at.is_(None)).one()
        assert next_run.payload == {"every": 3600}
        first = s.query(AnalysisSweepRow).one().evaluated_at
        s.delete(next_run)
    sweep_now(world, {"every": 3600})                  # swept a moment ago: not due again
    with ctx.db.session() as s:
        assert s.query(AnalysisSweepRow).one().evaluated_at == first


def test_sweeps_run_needs_operations_run_and_sweeps_that_cluster_now(world):
    judged(world)
    client, ctx = world[0], world[1]
    path = "/api/v1/clusters/CRC/analysis/sweeps:run"
    assert client.post(path, headers=headers(world)).status_code == 403
    r = client.post(path, headers=headers(world, OPAL, "opal"))
    assert r.status_code == 202 and r.json() == {"clusterId": "CRC", "queued": True}
    assert run_jobs(ctx) == ["usage_sweep"]
    with ctx.db.session() as s:
        assert s.query(AnalysisSweepRow).one().status == "complete"


def test_missing_usage_is_explicit_on_the_usage_and_analysis_reads(world):
    metrics = judged(world)
    client = world[0]
    u = client.get(ONE + "/usage?window=7d", headers=headers(world)).json()
    assert u["state"] == "ok" and u["window"] == "7d"
    assert u["cpu"]["p95"] == 300 and u["cpu"]["requested"] == 4000 and u["cpu"]["limits"] == 8000
    assert u["cpu"]["quota"] == 8000 and u["memory"]["quotaUsed"] == 6 * GiB
    metrics.fail = "the Thanos Querier warned: store gateway unavailable"
    down = client.get(ONE + "/usage?window=1d", headers=headers(world)).json()
    assert down["state"] == "unavailable" and down["cpu"]["p95"] is None and "store gateway" in down["reason"]
    assert client.get(ONE + "/usage?window=30d", headers=headers(world)).status_code == 422
    assert client.get("/api/v1/clusters/CRC/namespaces/nope/usage", headers=headers(world)).json()["code"] == "object-not-found"
    a = client.get(ANALYSIS, headers=headers(world)).json()
    assert a["state"] == "not-swept" and a["verdicts"] == []
    live = client.get(ANALYSIS + "?live=true", headers=headers(world)).json()
    assert live["state"] == "live" and {v["verdict"] for v in live["verdicts"]} == {"insufficient-data"}


def test_with_no_usage_source_the_reads_say_so(world):
    client = world[0]
    synced_namespace(world)
    relist(world[1])
    u = client.get(ONE + "/usage", headers=headers(world)).json()
    assert u["state"] == "insufficient-data" and u["reason"].startswith("No usage source is configured")
    assert client.get(ANALYSIS, headers=headers(world)).json()["state"] == "not-configured"


# --------------------------------------------------------------------------- #27: capacity history, forecast and check

def snapshot(at: datetime, committed: float, alloc: float = 100.0, scope: str = "cluster", complete: bool = True) -> dict:
    res = {"capacity": alloc, "allocatable": alloc, "requested": None, "limits": None, "usedAvg": None, "usedPeak": None,
           "nodeUsedAvg": None, "quotaCommitted": committed if scope == "cluster" else None}
    return {"cluster_id": "CRC", "taken_at": at, "interval_seconds": 1800, "source": "api", "storage": None,
            "complete": complete, "detail": None if complete else "data-mismatch", "scope": scope, "cpu": res,
            "memory": {**res, "allocatable": alloc * GiB, "capacity": alloc * GiB,
                       "quotaCommitted": committed * GiB if scope == "cluster" else None},
            "pods": {"allocatable": 250, "running": None},
            "nodes": {"total": 1, "schedulable": 1, "notReady": 0, "memoryPressure": 0, "diskPressure": 0}}


def store(ctx, rows: list[dict]) -> None:
    with ctx.db.session() as s:
        repo = SnapshotRepo(s)
        for r in rows:
            repo.put([r])


def test_a_clusters_history_buckets_its_snapshots_and_shows_the_gaps(world):
    client, ctx = world[0], world[1]
    t0 = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(hours=3)
    store(ctx, [snapshot(t0, 32.0), snapshot(t0 + timedelta(minutes=30), 64.0),
                snapshot(t0 + timedelta(hours=1), 0.0, complete=False)])
    q = f"?resolution=1h&from={(t0 - timedelta(hours=1)).isoformat()}&to={datetime.now(timezone.utc).isoformat()}"
    h = client.get("/api/v1/clusters/CRC/capacity/history" + q.replace("+00:00", "Z"), headers=headers(world))
    assert h.status_code == 200, h.text
    pts = h.json()["points"]
    assert [p["samples"] for p in pts] == [2, 0]
    # CRC is simulatedCapacity 64 cores × dev's CPU overcommit 2.0 = 128: (32 + 64) / 2 = 48 committed, 0.375.
    assert pts[0]["cpu"]["quotaCommitted"] == 48000 and pts[0]["cpu"]["limit"] == 128000 and pts[0]["cpu"]["commitment"] == 0.375
    assert pts[1]["cpu"] is None and pts[1]["detail"] == "data-mismatch"
    assert client.get("/api/v1/clusters/CRC/capacity/history?scope=rack:1", headers=headers(world)).status_code == 422
    long = client.get("/api/v1/clusters/CRC/capacity/history?resolution=interval&from=2026-01-01T00:00:00Z"
                      "&to=2026-06-01T00:00:00Z", headers=headers(world))
    assert long.status_code == 422 and "31 days" in long.json()["detail"]
    fleet = client.get("/api/v1/capacity/history?groupBy=environment&resolution=1h" + q[q.index("&from"):].replace("+00:00", "Z"),
                       headers=headers(world)).json()
    group = fleet["groups"][0]
    assert group["name"] == "dev" and group["points"][0]["cpu"]["commitment"] == 0.375
    assert group["points"][1]["excluded"] == ["CRC"] and group["points"][1]["coverage"] == 0.0


def test_the_forecast_needs_30_days_and_then_gives_the_days_to_each_target(world):
    client, ctx = world[0], world[1]
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    store(ctx, [snapshot(today - timedelta(days=d), 40.0 + (40 - d)) for d in range(10, 0, -1)])
    short = client.get("/api/v1/capacity/forecast?groupBy=environment", headers=headers(world)).json()
    assert short["groups"][0]["state"] == "insufficient-history" and short["groups"][0]["cpu"]["daysToWarn"] is None
    store(ctx, [snapshot(today - timedelta(days=d), 40.0 + (40 - d)) for d in range(40, 10, -1)])
    f = client.get("/api/v1/capacity/forecast?groupBy=environment", headers=headers(world)).json()["groups"][0]
    assert f["state"] == "ok" and f["historyDays"] == 40
    # +1 core a day over a limit of 128: commitment rises 0.0078 a day; it is (40 + 40) / 128 = 0.625 today.
    assert f["cpu"]["commitmentSlopePerDay"] == pytest.approx(1 / 128, abs=1e-5)
    assert f["cpu"]["daysToWarn"] == pytest.approx((0.85 - 0.625) * 128, abs=0.5)
    assert f["cpu"]["target"] == {"warn": 0.85, "critical": 0.95}
    bad = client.get("/api/v1/capacity/forecast?clusterSelector=region", headers=headers(world))
    assert bad.status_code == 422
    assert client.get("/api/v1/capacity/forecast?clusterSelector=region=eu-west", headers=headers(world)).json()["groups"] == []


def test_the_capacity_check_is_the_plans_own_check_and_changes_nothing(world):
    client, ctx = world[0], world[1]
    synced_namespace(world)
    relist(ctx)
    with ctx.db.session() as s:
        holds = s.query(CapacityReservationRow).count()          # the create's own hold, until its quota is observed
    r = client.post("/api/v1/capacity:check", json={"clusterId": "CRC", "tier": "medium"}, headers=headers(world))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "fits" and body["asked"] == {"cpu": 16000, "memory": 32 * GiB}
    # payments-dev holds small (8 cores, 16 GiB): to medium is 8 cores and 16 GiB more.
    ns = client.post("/api/v1/capacity:check", json={"clusterId": "CRC", "tier": "medium", "namespace": NAME},
                     headers=headers(world)).json()
    assert ns["asked"] == {"cpu": 8000, "memory": 16 * GiB}
    with ctx.db.session() as s:
        assert s.query(CapacityReservationRow).count() == holds, "a check holds nothing"
    assert client.post("/api/v1/capacity:check", json={"clusterId": "CRC", "namespace": "nope"},
                       headers=headers(world)).json()["code"] == "object-not-found"
    assert client.post("/api/v1/capacity:check?dryRun=true", json={"clusterId": "CRC"},
                       headers=headers(world)).json()["code"] == "dry-run-not-supported"
    assert client.post("/api/v1/capacity:check", json={"clusterId": "CRC", "tier": "huge"},
                       headers=headers(world)).json()["code"] == "validation-failed"


# --------------------------------------------------------------------------- #29: the stored reports

def test_the_placement_backtest_finds_a_breach_and_reports_zero_without_one(world):
    client, ctx = world[0], world[1]
    now = datetime.now(timezone.utc).replace(microsecond=0)
    placed = now - timedelta(days=3)
    store(ctx, [snapshot(placed - timedelta(minutes=10), 40.0), snapshot(placed + timedelta(hours=1), 60.0)])
    with ctx.db.session() as s:
        s.add(CapacityReservationRow(placement_id="pl-20261129-0001", cluster_id="CRC", env="dev", team="payments",
                                     cpu=Decimal("8"), memory=16 * GiB, pods=50, created_at=placed,
                                     expires_at=placed + timedelta(minutes=15)))
    with ctx.db.session() as s:
        JobRepo(s).enqueue("placement_backtest")
    assert run_jobs(ctx) == ["placement_backtest"]
    lead = headers(world, OPAL, "opal")
    report = client.get("/api/v1/capacity/reports?kind=placement-backtest", headers=lead).json()["items"][0]
    assert report["summary"]["placements"] == 1 and report["summary"]["breaches"] == 0 and report["summary"]["met"] is True
    row = report["body"]["placements"][0]
    assert (row["placementId"], row["replayedFirst"], row["betterScored"]) == ("pl-20261129-0001", "CRC", None)
    # 140 cores committed against a limit of 128 after the placement: a breach.
    store(ctx, [snapshot(placed + timedelta(hours=2), 140.0)])
    with ctx.db.session() as s:
        JobRepo(s).enqueue("placement_backtest")
    run_jobs(ctx)
    report = client.get("/api/v1/capacity/reports?kind=placement-backtest", headers=lead).json()["items"][0]
    assert report["summary"]["breaches"] == 1 and report["summary"]["met"] is False
    assert report["body"]["placements"][0]["breaches"][0]["resource"] == "cpu"
    assert client.get("/api/v1/capacity/reports?kind=placement-backtest", headers=headers(world)).status_code == 403


def test_the_weekly_rebalance_report_names_the_cluster_above_target_and_its_candidates(world):
    client, ctx = world[0], world[1]
    synced_namespace(world)
    relist(ctx)
    store(ctx, [snapshot(datetime.now(timezone.utc) - timedelta(minutes=5), 120.0)])    # 120 / 128 = 0.94, above 0.85
    assert weekly(world) == ["capacity_weekly"]
    report = client.get("/api/v1/capacity/reports?kind=rebalance", headers=headers(world, OPAL, "opal")).json()["items"][0]
    assert report["summary"]["aboveTarget"] == 1
    cluster = report["body"]["clusters"][0]
    assert (cluster["clusterId"], cluster["above"], cluster["target"]) == ("CRC", ["cpu"], 0.85)
    assert cluster["candidates"][0]["namespace"] == NAME and cluster["candidates"][0]["cpu"] == 8000
    assert cluster["candidates"][0]["to"] is None and "no cluster" in cluster["candidates"][0]["why"]


# --------------------------------------------------------------------------- the review of PR #910

def apply_headers(world, **extra) -> dict:
    return headers(world, **{"If-Match": world[0].get(ONE, headers=headers(world)).json()["etag"], **extra})


def change(world, reco_id: str, **values) -> None:
    with world[1].db.session() as s:
        row = s.get(RecommendationRow, uuid.UUID(reco_id))
        for name, value in values.items():
            setattr(row, name, value(getattr(row, name)) if callable(value) else value)


def test_live_analysis_is_hidden_from_teams_before_the_first_sweep_too(world):
    """The shadow period starts with the cluster's first stored sweep. Before it, a verdict judged live would reach a team
    before any platform lead saw one."""
    judged(world, analysis=AnalysisSettings({"shadowDays": 30}, {"rnd", "dev"}))
    a = world[0].get(ANALYSIS + "?live=true", headers=headers(world)).json()
    until = (datetime.now(timezone.utc).date() + timedelta(days=30)).isoformat()
    assert (a["state"], a["shadowUntil"], a["verdicts"], a["headline"]) == ("shadow", until, [], None)
    assert world[0].get(ANALYSIS + "?live=true", headers=headers(world, OPAL, "opal")).json()["state"] == "live"


@pytest.mark.parametrize("header, status", [(None, 428), ('"0123456789abcdef"', 412)])
def test_a_stale_recommendation_is_superseded_only_after_the_precondition(world, header, status):
    """RFC 9110 section 13.1.1: If-Match is evaluated "prior to performing the method", and superseding is a change."""
    judged(world)
    sweep_now(world)
    reco = open_reco(world)
    change(world, reco["id"], current_size=lambda c: {**c, "quota": {**c["quota"], "requests.cpu": 12}})
    r = world[0].post(f"{ONE}/recommendations/{reco['id']}:apply",
                      headers=headers(world, **({"If-Match": header} if header else {})))
    assert r.status_code == status, r.text
    assert open_reco(world)["id"] == reco["id"], "still open"
    r = world[0].post(f"{ONE}/recommendations/{reco['id']}:apply", headers=apply_headers(world))
    assert r.status_code == 409 and r.json()["code"] == "recommendation-stale"
    assert world[0].get(RECOS, headers=headers(world)).json()["items"] == []


def test_apply_asks_namespaces_write_before_it_supersedes_a_stale_recommendation(world, monkeypatch):
    judged(world)
    sweep_now(world)
    reco = open_reco(world)
    h = apply_headers(world)
    change(world, reco["id"], current_size=lambda c: {**c, "quota": {**c["quota"], "requests.cpu": 12}})
    roles = world[1].cfg.roles
    allowed = roles.allowed
    monkeypatch.setattr(roles, "allowed", lambda who, permission, env=None:
                        permission != "namespaces:write" and allowed(who, permission, env))
    r = world[0].post(f"{ONE}/recommendations/{reco['id']}:apply", headers=h)
    assert r.status_code == 403, r.text
    assert open_reco(world)["id"] == reco["id"], "still open"


def test_a_recommendation_past_its_14_days_is_not_applied_when_no_sweep_expired_it(world):
    """docs/03: "expired (not acted on within 14 days and recomputed)". Only a complete sweep moves the state, so :apply and
    the weekly loop ask the date too."""
    judged(world)
    sweep_now(world)
    reco = open_reco(world)
    change(world, reco["id"], created_on=lambda day: day - timedelta(days=14))
    r = world[0].post(f"{ONE}/recommendations/{reco['id']}:apply", headers=apply_headers(world))
    assert r.status_code == 409 and r.json()["code"] == "recommendation-not-open", r.text
    weekly(world)
    with world[1].db.session() as s:
        row = s.get(RecommendationRow, uuid.UUID(reco["id"]))
        assert (row.state, row.notified_on, row.request_id) == ("expired", None, None)


def test_a_recommendation_whose_tier_changed_in_the_catalog_is_stale(world):
    """A named tier is applied with the catalog's values now. One that no longer renders the proposed quota is not the
    change the guardrails were checked on: 409, superseded, and the next sweep makes it again."""
    judged(world)
    sweep_now(world)
    reco = open_reco(world)
    change(world, reco["id"], proposed_size=lambda p: {**p, "tier": "medium"})     # medium renders 16 cores, not the 5 proposed
    r = world[0].post(f"{ONE}/recommendations/{reco['id']}:apply", headers=apply_headers(world))
    assert r.status_code == 409 and r.json()["code"] == "recommendation-stale", r.text
    assert "tier medium no longer has the proposed" in r.json()["detail"]
    assert world[0].get(RECOS + "?state=superseded", headers=headers(world)).json()["items"][0]["id"] == reco["id"]


def test_a_recommendation_of_the_clusters_former_environment_is_not_acted_on_and_is_made_again(world):
    """clusters.yaml can move a cluster to another environment. The stored advice was sized by the former one's rules, and
    the permission asked is the environment's now."""
    judged(world)
    sweep_now(world)
    reco = open_reco(world)
    change(world, reco["id"], environment="prod")
    r = world[0].post(f"{ONE}/recommendations/{reco['id']}:apply", headers=apply_headers(world))
    assert r.status_code == 404 and r.json()["code"] == "recommendation-not-found", r.text
    until = (datetime.now(timezone.utc).date() + timedelta(days=5)).isoformat()
    r = world[0].post(f"{ONE}/recommendations/{reco['id']}:dismiss", json={"reason": "x", "until": until},
                      headers=headers(world))
    assert r.status_code == 404, r.text
    weekly(world)
    with world[1].db.session() as s:
        assert s.get(RecommendationRow, uuid.UUID(reco["id"])).notified_on is None, "the loop leaves it"
    sweep_now(world)
    again = open_reco(world)
    assert again["id"] != reco["id"] and again["environment"] == "dev"


def dismiss_elsewhere(ctx, reco_id: str) -> None:
    """A person's :dismiss, committed in its own transaction while a job's transaction is under way."""
    from cmapi.capacity.advice import RecommendationRepo
    with ctx.db.session() as s:
        row = RecommendationRepo(s).lock(uuid.UUID(reco_id))
        row.dismissed_reason, row.dismissed_until = "batch month", datetime.now(timezone.utc).date() + timedelta(days=30)
        RecommendationRepo(s).move(row, "dismissed", by="ola", by_sub="ola")


def test_a_dismissal_during_the_sweep_stands(world, monkeypatch):
    """The sweep reads the open recommendations and moves them later in the job's transaction. A :dismiss committed in
    between was overwritten with `superseded`, and the namespace got a new recommendation the next day."""
    from cmapi.capacity import advice

    judged(world)
    sweep_now(world)
    reco = open_reco(world)

    def propose_after_a_dismissal(*args, **kwargs):
        dismiss_elsewhere(world[1], reco["id"])
        return advice.Skipped("no waste or risk verdict")

    monkeypatch.setattr(advice, "propose", propose_after_a_dismissal)
    sweep_now(world)
    with world[1].db.session() as s:
        row = s.get(RecommendationRow, uuid.UUID(reco["id"]))
        assert (row.state, row.state_by, row.dismissed_reason) == ("dismissed", "ola", "batch month")


def test_a_dismissal_during_the_weekly_loop_stands_and_no_request_is_opened(world, monkeypatch):
    from cmapi.capacity import rightsizing

    on = AnalysisSettings({"shadowDays": 0, "rightsizing": {"environments": ["dev"], "autoApplyDecreases": True}},
                          {"rnd", "dev"})
    judged(world, analysis=on)
    opted_in(world)
    sweep_now(world)
    reco = open_reco(world)

    def risk_free_after_a_dismissal(r):
        dismiss_elsewhere(world[1], reco["id"])
        return True

    monkeypatch.setattr(rightsizing, "risk_free", risk_free_after_a_dismissal)
    weekly(world)
    with world[1].db.session() as s:
        row = s.get(RecommendationRow, uuid.UUID(reco["id"]))
        assert (row.state, row.request_id) == ("dismissed", None)
        assert s.query(ChangeRequestRow).filter(ChangeRequestRow.reason == "rightsizing").count() == 0


def test_a_notice_the_relay_refuses_does_not_stop_the_weekly_loop(world, monkeypatch):
    """One refused address raised out of the loop: its transaction was undone, the job was retried, and no later
    recommendation was ever told or applied."""
    import smtplib
    from types import SimpleNamespace
    from cmapi.capacity import rightsizing

    judged(world)
    sweep_now(world)
    sent = []

    def send(to, subject, body):
        sent.append(to)
        raise smtplib.SMTPRecipientsRefused({to[0]: (550, b"no such user")})

    monkeypatch.setattr(rightsizing, "notifier_for", lambda ctx: SimpleNamespace(send=send))
    with world[1].db.session() as s:
        counts = rightsizing.loop(world[1], s)
    assert sent == [[NS["annotations"]["cmapi.net/team-dl"]]]
    assert (counts["failed"], counts["notified"]) == (1, 0)
    assert open_reco(world)["notifiedOn"] is None, "not stamped: the next run tries again"


def test_one_sweep_of_a_cluster_at_a_time(world):
    """The recurring job and a sweeps:run job are two jobs, so two workers can run them together. The second waits for the
    first's lock before it reads which clusters are due."""
    from types import SimpleNamespace
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError
    from cmapi.capacity.sweep import VerdictRepo
    from cmapi.jobs.usage_sweep import usage_sweep

    ctx = world[1]
    judged(world)
    with ctx.db.session() as first:
        VerdictRepo(first).lock_cluster("CRC")
        with pytest.raises(OperationalError, match="lock timeout"):
            with ctx.db.session() as second:
                second.execute(text("SET LOCAL lock_timeout = '200ms'"))
                usage_sweep(ctx, second, SimpleNamespace(payload={"clusterId": "CRC"}))
    with ctx.db.session() as s:
        assert s.query(AnalysisSweepRow).count() == 0


def test_a_placement_with_no_snapshot_since_is_not_reported_as_no_breach(world):
    """Missing is not zero: with nothing measured after a placement, the target (zero breaches) is not known to be met."""
    client, ctx = world[0], world[1]
    placed = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=2)
    store(ctx, [snapshot(placed - timedelta(minutes=10), 40.0)])
    with ctx.db.session() as s:
        s.add(CapacityReservationRow(placement_id="pl-20261202-0001", cluster_id="CRC", env="dev", team="payments",
                                     cpu=Decimal("8"), memory=16 * GiB, pods=50, created_at=placed,
                                     expires_at=placed + timedelta(minutes=15)))
    with ctx.db.session() as s:
        JobRepo(s).enqueue("placement_backtest")
    assert run_jobs(ctx) == ["placement_backtest"]
    report = client.get("/api/v1/capacity/reports?kind=placement-backtest", headers=headers(world, OPAL, "opal")).json()["items"][0]
    assert (report["summary"]["breaches"], report["summary"]["unknown"], report["summary"]["met"]) == (0, 1, None)
    row = report["body"]["placements"][0]
    assert (row["breached"], row["observations"]) == (None, 0)


def test_the_replay_counts_no_hold_that_had_lapsed(world):
    """A lapsed hold is marked released only when the next check reclaims it. Between its expiry and that, the live check
    did not count it (ReservationRepo._active), so the replay of that moment does not either."""
    from cmapi.capacity.backtest import _held_at

    at = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=1)
    with world[1].db.session() as s:
        s.add(CapacityReservationRow(placement_id="pl-20261201-0009", cluster_id="CRC", env="dev", team="payments",
                                     cpu=Decimal("8"), memory=16 * GiB, pods=50, created_at=at - timedelta(hours=2),
                                     expires_at=at - timedelta(minutes=1), released_at=at + timedelta(minutes=5),
                                     released_why="expired"))
        s.add(CapacityReservationRow(placement_id="pl-20261201-0010", cluster_id="CRC", env="dev", team="payments",
                                     cpu=Decimal("2"), memory=4 * GiB, pods=10, created_at=at - timedelta(minutes=5),
                                     expires_at=at + timedelta(minutes=10), released_at=at + timedelta(minutes=20),
                                     released_why="expired"))
    with world[1].db.session() as s:
        assert _held_at(s, "CRC", at, "pl-another") == {"cpu": Decimal("2"), "memory": Decimal(4 * GiB)}


def test_a_report_reader_gets_no_cluster_or_count_of_another_environment(world, monkeypatch):
    """GET /api/v1/capacity/reports cut the rows above target to the reader's environments, and gave every skipped
    cluster's ID and the whole fleet's counts beside them."""
    from cmapi.capacity import rebalance
    from cmapi.capacity.reports import ReportRepo

    client, ctx = world[0], world[1]
    today = datetime.now(timezone.utc).date()
    over = [{"environment": "rnd", "clusterId": "RND-1", "candidates": [{"namespace": "a", "to": None}]}]
    skipped = [{"environment": "rnd", "clusterId": "RND-2", "reason": "no complete snapshot"}]
    with ctx.db.session() as s:
        ReportRepo(s).put("rebalance", today - timedelta(days=7), today, {
            "summary": rebalance.summary_of(4, over, skipped), "clusters": over, "skipped": skipped,
            "measuredByEnvironment": {"rnd": 4}})
    roles = ctx.cfg.roles
    allowed = roles.allowed
    monkeypatch.setattr(roles, "allowed", lambda who, permission, env=None: env != "rnd" and allowed(who, permission, env))
    r = client.get("/api/v1/capacity/reports?kind=rebalance", headers=headers(world, OPAL, "opal"))
    assert r.status_code == 200, r.text
    report = r.json()["items"][0]
    assert "RND" not in r.text
    assert report["body"]["clusters"] == [] and report["body"]["skipped"] == []
    assert report["summary"] == {"clusters": 0, "aboveTarget": 0, "skipped": 0, "candidates": 0, "withDestination": 0,
                                 "hiddenRows": 2}


def test_the_weekly_report_names_a_skipped_clusters_environment(world):
    """What the scoping reads: a skipped cluster carries its environment, and the measured clusters are counted by it."""
    weekly(world)                                                 # CRC has no snapshot: skipped
    with world[1].db.session() as s:
        from cmapi.capacity.reports import ReportRepo
        body = ReportRepo(s).latest("rebalance")[0].body
    assert [(c["clusterId"], c["environment"]) for c in body["skipped"]] == [("CRC", "dev")]
    assert body["measuredByEnvironment"] == {}
