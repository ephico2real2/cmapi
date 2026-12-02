"""Stories #27 and #29: the rules of the usage analysis as pure functions, no database and no app.

- docs/03's sizing and guardrails of a recommendation (capacity/recommend.py);
- the off-peak sweep and the shadow period (capacity/sweep.py, `due` and `shadow_until`);
- analysis.yaml's new keys (capacity/verdicts.py, AnalysisSettings);
- the buckets, the group rules and the forecast of the capacity history (capacity/history.py)."""
from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))

from cmapi.capacity import history                                       # noqa: E402
from cmapi.capacity.recommend import Proposal, Skipped, decrease_only, propose, same_proposal   # noqa: E402
from cmapi.capacity.sweep import due, shadow_until                       # noqa: E402
from cmapi.capacity.usage import Figures, NamespaceUsage                  # noqa: E402
from cmapi.capacity.verdicts import AnalysisSettings, Sizing, Verdict     # noqa: E402
from cmapi.core.registry import ClusterPolicy, ClusterState               # noqa: E402

GiB = 2**30
AT = datetime(2026, 11, 27, 2, 0, tzinfo=timezone.utc)
RND = Sizing(1.10, 1.10)


def usage(cpu=(1.0, 1.0, 0.3, 0.5), memory=(GiB, GiB, GiB, 1.5 * GiB)) -> NamespaceUsage:
    return NamespaceUsage("ok", None, 0.99, Figures(*cpu), Figures(*memory), evaluated_at=AT)


WASTE = [Verdict("cpu", "requests-oversized", "waste", "requests far above use")]
RISK = [Verdict("cpu", "quota-tight", "risk", "tight")]


# --------------------------------------------------------------------------- docs/03 sizing and guardrails

def test_the_sizing_is_docs03s_p95_and_peak_times_the_headroom_then_the_buffer():
    """CPU requests: p95 0.3 × 1.10 = 0.33, up to 0.25 cores: 0.5. Memory requests: peak 1.5 GiB × 1.10 = 1.65 GiB, up to
    256 MiB: 1.75 GiB. Quota: the larger of those and the requests now (4 cores, 6 GiB) × 1.10, up to whole cores and GiB:
    5 cores and 7 GiB. Against a quota of 16 cores and 32 GiB both are decreases over 50%, so each is capped at half: 8 cores
    and 16 GiB."""
    p = propose("rnd", RND, WASTE, usage(), {"cpu": 4.0, "memory": 6 * GiB}, {"cpu": 16.0, "memory": 32 * GiB}, "50",
                quota_changed_recently=False)
    assert isinstance(p, Proposal), p
    assert p.proposed["requests"] == {"cpu": 0.5, "memory": 1.75 * GiB}
    assert p.proposed["quotaAmounts"] == {"requests.cpu": 8.0, "requests.memory": 16.0 * GiB}
    assert p.proposed["quota"] == {"requests.cpu": "8", "requests.memory": "16Gi", "pods": "50"}
    assert p.direction == "decrease" and not p.advice_only
    assert p.freed == {"cpu": {"quota": 8.0, "nodes": 3.5}, "memory": {"quota": 16.0 * GiB, "nodes": 6 * GiB - 1.75 * GiB}}
    assert any("capped at 50%" in g for g in p.evidence["guardrails"])


def test_a_quota_is_never_recommended_below_the_requests_now():
    p = propose("rnd", RND, WASTE, usage(), {"cpu": 9.5, "memory": 6 * GiB}, {"cpu": 16.0, "memory": 32 * GiB}, None,
                quota_changed_recently=False)
    assert isinstance(p, Proposal)
    assert p.proposed["quotaAmounts"]["requests.cpu"] >= 9.5


def test_a_change_under_20_percent_is_not_recommended():
    """CPU: max(0.5, 7) × 1.1 = 7.7 -> 8 of 9 cores is 11% down: kept at 9. Memory is the only change."""
    p = propose("rnd", RND, WASTE, usage(), {"cpu": 7.0, "memory": 6 * GiB}, {"cpu": 9.0, "memory": 32 * GiB}, None,
                quota_changed_recently=False)
    assert isinstance(p, Proposal)
    assert p.proposed["quotaAmounts"]["requests.cpu"] == 9.0
    assert any("under 20%" in g for g in p.evidence["guardrails"])
    both = propose("rnd", RND, WASTE, usage(), {"cpu": 7.0, "memory": 6 * GiB}, {"cpu": 9.0, "memory": 7 * GiB}, None,
                   quota_changed_recently=False)
    assert isinstance(both, Skipped) and "churn" in both.reason


def test_a_risk_verdict_stops_every_decrease_and_a_recent_quota_change_stops_everything():
    p = propose("rnd", RND, WASTE + RISK, usage(), {"cpu": 4.0, "memory": 6 * GiB}, {"cpu": 16.0, "memory": 32 * GiB}, None,
                quota_changed_recently=False)
    assert isinstance(p, Skipped)
    recent = propose("rnd", RND, WASTE, usage(), {"cpu": 4.0, "memory": 6 * GiB}, {"cpu": 16.0, "memory": 32 * GiB}, None,
                     quota_changed_recently=True)
    assert isinstance(recent, Skipped) and "30 days" in recent.reason


def test_an_increase_and_anything_in_uat_or_prod_is_advice_only():
    """quota-tight on CPU, a risk: requests at 8 of 8 cores, × prod's buffer 1.25 = 10 cores, a raise of 25%. Memory may not
    fall while a risk stands, so it stays. A raise always goes to the team: advice only. A decrease in uat is advice only too."""
    p = propose("prod", Sizing(1.30, 1.25), RISK, usage(), {"cpu": 8.0, "memory": 6 * GiB}, {"cpu": 8.0, "memory": 8 * GiB},
                None, quota_changed_recently=False)
    assert isinstance(p, Proposal) and p.direction == "increase" and p.advice_only
    down = propose("uat", Sizing(1.25, 1.15), WASTE, usage(), {"cpu": 4.0, "memory": 6 * GiB},
                   {"cpu": 16.0, "memory": 32 * GiB}, None, quota_changed_recently=False)
    assert isinstance(down, Proposal) and down.direction == "decrease" and down.advice_only


def test_no_recommendation_without_waste_or_risk_or_without_enough_data():
    ok = [Verdict("cpu", "right-sized", "ok", "fine")]
    assert isinstance(propose("rnd", RND, ok, usage(), {"cpu": 1.0, "memory": GiB}, {"cpu": 2.0, "memory": 2 * GiB}, None,
                              quota_changed_recently=False), Skipped)
    thin = NamespaceUsage("insufficient-data", "too few steps", 0.3)
    assert isinstance(propose("rnd", RND, WASTE, thin, {"cpu": 1.0, "memory": GiB}, {"cpu": 2.0, "memory": 2 * GiB}, None,
                              quota_changed_recently=False), Skipped)


def test_the_quota_snaps_to_a_named_tier_only_through_the_snap_function():
    small = {"requests.cpu": "8", "requests.memory": "16Gi", "pods": "50"}
    p = propose("rnd", RND, WASTE, usage(), {"cpu": 4.0, "memory": 6 * GiB}, {"cpu": 16.0, "memory": 32 * GiB}, "50",
                quota_changed_recently=False, snap=lambda env, hard: ("small", small))
    assert isinstance(p, Proposal) and p.proposed["tier"] == "small" and p.proposed["quota"] == small


def test_a_tier_is_snapped_to_only_when_its_own_values_keep_the_guardrails():
    """The review's case (PR #910): half of 33 cores is 16.5, up to 17. A 16-core tier is within 10% of 17, and applying a
    tier applies its values: 33 to 16 is a decrease of more than docs/03's 50% a step. So the quota stays custom, at 17.
    One that keeps the guardrails is taken, and the recommendation then says the tier's values, the ones it applies."""
    medium = {"requests.cpu": "16", "requests.memory": "32Gi", "pods": "100"}
    args = ("rnd", RND, WASTE, usage(), {"cpu": 4.0, "memory": GiB})
    over = propose(*args, {"cpu": 33.0, "memory": 64 * GiB}, "100", quota_changed_recently=False,
                   snap=lambda env, hard: ("medium", medium))
    assert over.proposed["tier"] is None and over.proposed["quota"]["requests.cpu"] == "17"
    within = propose(*args, {"cpu": 30.0, "memory": 64 * GiB}, "100", quota_changed_recently=False,
                     snap=lambda env, hard: ("medium", medium))
    assert within.proposed["tier"] == "medium" and within.proposed["quota"] == medium
    assert within.proposed["quotaAmounts"] == {"requests.cpu": 16.0, "requests.memory": 32.0 * GiB}
    assert within.freed["cpu"]["quota"] == 14.0
    # A tier with another pods value would change the pods quota that a recommendation keeps: custom.
    pods = propose(*args, {"cpu": 30.0, "memory": 64 * GiB}, "90", quota_changed_recently=False,
                   snap=lambda env, hard: ("medium", medium))
    assert pods.proposed["tier"] is None and pods.proposed["quota"]["pods"] == "90"
    # Below what the pods request now: custom, at the requests.
    busy = propose("rnd", RND, WASTE, usage(), {"cpu": 16.5, "memory": GiB}, {"cpu": 30.0, "memory": 64 * GiB}, "100",
                   quota_changed_recently=False, snap=lambda env, hard: ("medium", medium))
    assert busy.proposed["tier"] is None and busy.proposed["quotaAmounts"]["requests.cpu"] >= 16.5


def test_a_resource_with_insufficient_data_holds_the_whole_recommendation():
    """Missing is not zero (docs/03): CPU is judged waste while Thanos has no quota history of memory, so memory's risk
    verdict (quota-tight) could not be made, and "a namespace with any risk verdict gets no decrease"."""
    unknown = Verdict("memory", "insufficient-data", "info", "Thanos has no kube_resourcequota history of requests.memory")
    p = propose("rnd", RND, WASTE + [unknown], usage(), {"cpu": 4.0, "memory": GiB}, {"cpu": 16.0, "memory": 64 * GiB}, "100",
                quota_changed_recently=False)
    assert isinstance(p, Skipped) and "insufficient data" in p.reason


def test_the_quiet_period_reads_the_quota_a_merged_request_wrote():
    """docs/03: "A namespace whose quota changed in the last 30 days gets nothing". quotaIncreasePct is one number (the
    largest change of any key), so reading it as a mapping stopped the sweep on any custom-to-custom change, and a decrease
    that leaves one key as it was has 0."""
    from cmapi.capacity.advice import quota_changed

    def files(cpu: str, memory: str = "16Gi") -> dict[str, str]:
        return {"resourcequota.yaml": "apiVersion: v1\nkind: ResourceQuota\nmetadata: {name: q}\n"
                                      f"spec: {{hard: {{requests.cpu: '{cpu}', requests.memory: {memory}}}}}\n"}

    grown = {"facts": {"tierChange": "custom", "quotaIncreasePct": 25.0}, "prev": files("8"), "files": files("10")}
    lowered = {"facts": {"tierChange": "custom", "quotaIncreasePct": 0.0}, "prev": files("8"), "files": files("4")}
    labels = {"facts": {"tierChange": "custom", "quotaIncreasePct": 0.0}, "prev": files("8"), "files": files("8000m")}
    assert quota_changed(grown, "update") and quota_changed(lowered, "update")
    assert not quota_changed(labels, "update")
    assert quota_changed({}, "create")


def test_decrease_only_and_same_proposal():
    cur = {"quota": {"requests.cpu": 16.0, "requests.memory": 32.0}}
    assert decrease_only({"quotaAmounts": {"requests.cpu": 8.0, "requests.memory": 32.0}}, cur)
    assert not decrease_only({"quotaAmounts": {"requests.cpu": 8.0, "requests.memory": 40.0}}, cur)
    assert not decrease_only({"quotaAmounts": {"requests.cpu": 16.0, "requests.memory": 32.0}}, cur)
    assert same_proposal({"quota": {"a": "1"}, "tier": None, "requests": {"cpu": 1}},
                         {"quota": {"a": "1"}, "tier": None, "requests": {"cpu": 2}})


# --------------------------------------------------------------------------- off-peak, shadow, analysis.yaml

def state(region: str | None = None) -> ClusterState:
    return ClusterState("CRC", ClusterPolicy("CRC", "dev", "clusters/CRC", labels={"region": region} if region else {}))


def test_a_cluster_is_due_at_its_regions_off_peak_hour_once_a_day():
    s = AnalysisSettings({"offPeak": {"hour": 2, "regions": {"us-central": "America/Chicago"}}}, {"dev"})
    utc = lambda h, d=27: datetime(2026, 11, d, h, 0, tzinfo=timezone.utc)      # noqa: E731
    chicago = state("us-central")
    assert due(chicago, s, utc(7, 26), utc(8))                 # 02:00 in Chicago (CST) is 08:00 UTC; last sweep 25 h ago
    assert not due(chicago, s, utc(7, 26), utc(9))             # 03:00 in Chicago, and swept 26 h ago: not yet late
    assert not due(chicago, s, utc(7), utc(8))                 # swept an hour ago: one sweep a day
    assert due(state(), s, utc(23, 25), utc(2))                # no region: offPeak.timezone (UTC), 02:00
    assert not due(state(), s, utc(23, 26), utc(2))            # swept 3 h ago
    assert due(chicago, s, utc(7, 26), utc(20))                # 37 h since the last: late, at any hour
    assert due(chicago, s, None, utc(15))                      # never swept: the first sweep starts at once


def test_the_shadow_period_runs_shadow_days_from_the_first_sweep():
    assert shadow_until(date(2026, 11, 1), 30, date(2026, 11, 20)) == date(2026, 12, 1)
    assert shadow_until(date(2026, 11, 1), 30, date(2026, 12, 1)) is None
    assert shadow_until(None, 30, date(2026, 11, 20)) is None
    assert shadow_until(date(2026, 11, 1), 0, date(2026, 11, 1)) is None


def test_analysis_yaml_takes_the_shadow_off_peak_sizing_and_rightsizing_keys_and_refuses_bad_ones():
    s = AnalysisSettings(None, {"rnd", "dev", "qa"})
    assert (s.shadow_days, s.off_peak_hour, s.auto_apply_decreases) == (30, 2, False)
    assert s.rightsizing_environments == {"rnd", "qa"}
    assert s.sizing_of("qa") == Sizing(1.20, 1.15)
    t = AnalysisSettings({"environments": {"dev": {"headroomFactor": 1.5, "quotaBuffer": 1.2}},
                          "rightsizing": {"environments": ["dev"], "autoApplyDecreases": True}, "shadowDays": 14}, {"dev"})
    assert (t.sizing_of("dev"), t.rightsizing_environments, t.auto_apply_decreases, t.shadow_days) == \
        (Sizing(1.5, 1.2), {"dev"}, True, 14)
    for raw, words in [({"shadowDays": 120}, "0 to 90"), ({"offPeak": {"hour": 24}}, "0 to 23"),
                       ({"offPeak": {"timezone": "Mars/Base"}}, "no time zone"),
                       ({"rightsizing": {"environments": ["prod"]}}, "may not name"),
                       ({"rightsizing": {"autoApplyDecreases": "yes"}}, "true or false"),
                       ({"environments": {"dev": {"headroomFactor": 0.5}}}, "a factor from 1"),
                       ({"rightsizing": {"environments": ["qa"]}}, "not served")]:
        with pytest.raises(ValueError, match=words):
            AnalysisSettings(raw, {"rnd", "dev"})


# --------------------------------------------------------------------------- the history

@dataclass
class Row:
    taken_at: datetime
    complete: bool = True
    detail: str | None = None
    interval_seconds: int = 1800
    cpu: dict[str, Any] | None = None
    memory: dict[str, Any] | None = None
    pods: dict[str, Any] | None = None
    nodes: dict[str, Any] | None = None


def row(at: datetime, committed: float, alloc: float = 10.0, peak: float | None = None, complete: bool = True) -> Row:
    r = {"capacity": alloc, "allocatable": alloc, "requested": None, "limits": None, "quotaCommitted": committed,
         "usedAvg": None, "usedPeak": peak}
    return Row(at, complete, None if complete else "data-mismatch", cpu=dict(r), memory={**r, "allocatable": alloc * GiB,
                                                                                         "capacity": alloc * GiB,
                                                                                         "quotaCommitted": committed * GiB},
               pods={"allocatable": 250, "running": None}, nodes={"total": 1, "schedulable": 1, "notReady": 0})


SIZE = history.Size(None, {"cpu": Decimal("2.0"), "memory": Decimal("1.25")})


def test_a_bucket_is_the_mean_of_its_complete_rows_and_says_what_is_missing():
    rows = [row(AT, 4.0), row(AT + timedelta(minutes=30), 6.0), row(AT + timedelta(hours=1), 8.0, complete=False)]
    points = history.bucket(rows, "1h", SIZE)
    assert [p["samples"] for p in points] == [2, 0]
    assert points[0]["cpu"]["quotaCommitted"] == 5.0 and points[0]["cpu"]["limit"] == 20.0
    assert points[0]["cpu"]["commitment"] == 0.25 and points[0]["complete"] is True
    assert points[1]["cpu"] is None and points[1]["detail"] == "data-mismatch"
    assert history.api_point(points[0])["cpu"]["quotaCommitted"] == 5000


def test_a_group_sums_floors_headroom_per_cluster_and_leaves_out_a_cluster_without_data():
    a = history.bucket([row(AT, 25.0)], "1h", SIZE)          # over its limit of 20: headroom floored at 0
    b = history.bucket([row(AT, 5.0)], "1h", SIZE)
    series = history.group_series({"A": a, "B": b, "C": []})
    p = series[0]
    assert (p["matching"], p["included"], p["excluded"]) == (3, 2, ["C"])
    assert p["cpu"]["quotaCommitted"] == 30.0 and p["cpu"]["limit"] == 40.0 and p["cpu"]["commitment"] == 0.75
    assert p["cpu"]["headroom"] == 15.0                       # 0 + 15, never 20 - 25 + 15


def test_the_forecast_fits_a_line_and_says_insufficient_history_before_30_days():
    days = [AT.replace(hour=0) - timedelta(days=d) for d in range(40, 0, -1)]
    pts = history.group_series({"A": history.bucket([row(t, 4.0 + 0.1 * i) for i, t in enumerate(days)], "1d", SIZE)})
    f = history.forecast(pts, AT.date(), {"warn": 0.85, "critical": 0.95})
    assert f["state"] == "ok" and f["historyDays"] == 40
    # commitment rises 0.1 cores a day over a limit of 20: 0.005 a day; today it is (4 + 0.1 × 40) / 20 = 0.4.
    assert f["cpu"]["commitmentSlopePerDay"] == pytest.approx(0.005, abs=1e-6)
    assert f["cpu"]["commitmentNow"] == pytest.approx(0.4, abs=1e-3)
    assert f["cpu"]["daysToWarn"] == pytest.approx(90.0, abs=0.5)
    short = history.forecast(pts[:10], AT.date(), {"warn": 0.85, "critical": 0.95})
    assert short["state"] == "insufficient-history" and short["cpu"]["daysToWarn"] is None
    assert history.days_to(0.9, 0.0, 0.85) == 0.0 and history.days_to(0.5, -0.01, 0.85) is None


# --------------------------------------------------------------------------- the review of PR #910

def test_a_forecast_day_counts_only_when_every_member_was_included():
    """`coverage` is rounded for display (4 places), so 24,999 of 25,000 clusters reads 1.0; the counts decide."""
    pts = [{"at": AT + timedelta(days=i), "coverage": 1.0, "included": 24999, "matching": 25000,
            "cpu": {"commitment": .5}, "memory": {"commitment": .5}} for i in range(30)]
    assert history.forecast(pts, AT.date(), {"warn": .85, "critical": .95})["state"] == "insufficient-history"


def test_a_stored_report_is_cut_to_the_readers_environments_with_its_summary():
    """GET /api/v1/capacity/reports: a reader of qa gets no cluster ID, reason or count of prod's (PR #910 review)."""
    from types import SimpleNamespace
    from cmapi.capacity.reports import scoped

    over = [{"environment": env, "clusterId": cid, "candidates": [{"namespace": "a", "to": to}]}
            for env, cid, to in (("qa", "Q1", "Q2"), ("prod", "P1", None))]
    skipped = [{"environment": "prod", "clusterId": "P9", "reason": "no complete snapshot"},
               {"environment": "qa", "clusterId": "Q9", "reason": "no complete snapshot"}]
    stored = SimpleNamespace(kind="rebalance", body={"clusters": over, "skipped": skipped, "basis": "commitment",
                                                     "measuredByEnvironment": {"qa": 3, "prod": 4}})
    body, summary = scoped(stored, {"qa"})
    assert body == {"clusters": over[:1], "skipped": skipped[1:], "basis": "commitment"}
    assert summary == {"clusters": 3, "aboveTarget": 1, "skipped": 1, "candidates": 1, "withDestination": 1, "hiddenRows": 2}
    assert stored.body["clusters"] == over, "the stored row is not changed"

    rows = [{"environment": env, "breaches": hits, "breached": bool(hits), "observations": 1, "betterScored": None}
            for env, hits in (("qa", []), ("prod", [{"resource": "cpu"}, {"resource": "memory"}]))]
    body, summary = scoped(SimpleNamespace(kind="placement-backtest", body={"placements": rows}), {"qa"})
    assert body["placements"] == rows[:1]
    assert (summary["placements"], summary["breaches"], summary["breachRows"], summary["met"], summary["hiddenRows"]) == \
        (1, 0, 0, True, 1)
    _, whole = scoped(SimpleNamespace(kind="placement-backtest", body={"placements": rows}), {"qa", "prod"})
    assert (whole["placements"], whole["breaches"], whole["breachRows"], whole["met"]) == (2, 1, 2, False)


def test_a_placement_with_no_snapshot_since_is_unknown_and_the_target_is_not_met_by_silence():
    from cmapi.capacity.backtest import summary_of

    seen = {"breaches": [], "breached": False, "observations": 4, "betterScored": None}
    unseen = {"breaches": [], "breached": None, "observations": 0, "betterScored": None}
    assert summary_of([seen])["met"] is True and summary_of([])["met"] is True
    assert (summary_of([seen, unseen])["met"], summary_of([seen, unseen])["unknown"]) == (None, 1)
    assert summary_of([unseen, {**seen, "breached": True, "breaches": [{"resource": "cpu"}]}])["met"] is False


def test_a_tie_in_the_replayed_ranking_is_not_a_better_scored_cluster(monkeypatch):
    """`rank` orders equal scores by name, so the first of a tie is not better than the cluster that was chosen."""
    from types import SimpleNamespace
    from cmapi.capacity import backtest
    from cmapi.core.placement import PlacementSettings

    placed = backtest.Placed("pl-1", "B", "dev", "payments", Decimal(1), Decimal(GiB), 1, AT)
    monkeypatch.setattr(backtest, "placements", lambda session, since: [placed])
    monkeypatch.setattr(backtest, "breaches", lambda *a: ([], 1))
    scores = {"A": 70, "B": 70}
    monkeypatch.setattr(backtest, "rank", lambda *a, **kw: (
        sorted((SimpleNamespace(cluster_id=c, score=n) for c, n in scores.items()), key=lambda x: (-x.score, x.cluster_id)), []))
    settings = SimpleNamespace(stale_after_seconds=3600)
    tied = backtest.replay(None, [], settings, PlacementSettings(None), AT)["placements"][0]
    assert (tied["replayedFirst"], tied["betterScored"]) == ("A", None)
    scores["A"] = 71
    assert backtest.replay(None, [], settings, PlacementSettings(None), AT)["placements"][0]["betterScored"] == "A"


def _reco(**proposed: Any) -> Any:
    from types import SimpleNamespace
    return SimpleNamespace(namespace="payments-dev", environment="dev",
                           current_size={"quota": {"requests.cpu": 8.0, "requests.memory": 16.0 * GiB, "pods": "50"}},
                           proposed_size={"tier": None, "quota": {"requests.cpu": "5", "requests.memory": "8Gi", "pods": "50"},
                                          **proposed})


def _folder(pods: str | None = "50", **more: str) -> dict[str, str]:
    hard = {"requests.cpu": "8", "requests.memory": "16Gi", **({"pods": pods} if pods else {}), **more}
    return {"clusters/CRC/payments-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata: {name: payments-dev}\n",
            "clusters/CRC/payments-dev/resourcequota.yaml": "apiVersion: v1\nkind: ResourceQuota\nmetadata: {name: payments-dev-quota}\n"
                                  "spec:\n  hard:\n" + "".join(f"    {k}: '{v}'\n" for k, v in hard.items())}


class _Tiers:
    """tiers.yaml's medium as the catalog renders it now."""
    def __init__(self, cpu: str = "16"):
        self.medium = {"requests.cpu": cpu, "requests.memory": "32Gi", "pods": "100", "persistentvolumeclaims": "30"}

    def quota_for(self, env: str, tier: str) -> dict[str, str]:
        return dict(self.medium)


def test_a_recommendation_is_stale_when_the_pods_quota_or_its_tier_moved():
    """D11: "The recommendation records the quota it was made from; when Git's quota has moved since, :apply is 409". The
    pods value is part of that quota, and the custom change would write the old one back. A named tier is applied with the
    catalog's values now, so a tier that tiers.yaml changed since the sweep is not the one the guardrails were checked on."""
    from cmapi.capacity.rightsizing import stale_reason

    assert stale_reason(_reco(), _folder(), _Tiers(), "dev") is None
    assert "pods 60 now, 50 then" in stale_reason(_reco(), _folder(pods="60"), _Tiers(), "dev")
    assert "pods None now" in stale_reason(_reco(), _folder(pods=None), _Tiers(), "dev")
    snapped = _reco(tier="medium", quota={"requests.cpu": "16", "requests.memory": "32Gi", "pods": "100"})
    snapped.current_size["quota"]["pods"] = "100"
    assert stale_reason(snapped, _folder(pods="100"), _Tiers(), "dev") is None
    assert "tier medium no longer has the proposed requests.cpu" in stale_reason(snapped, _folder(pods="100"), _Tiers("12"),
                                                                                 "dev")


def test_the_weekly_loop_sees_a_quota_key_that_its_change_would_raise_or_stop_bounding():
    """docs/03: "An increase always goes to the owning team, never auto-applied". A named tier brings its other values."""
    from cmapi.capacity.rightsizing import raised_bounds

    now = _folder(persistentvolumeclaims="20", **{"requests.storage": "100Gi"})
    lower = _folder(persistentvolumeclaims="20", **{"requests.storage": "50Gi"})
    assert raised_bounds(now, lower, "payments-dev") == []
    assert raised_bounds(now, _folder(persistentvolumeclaims="30"), "payments-dev") == ["persistentvolumeclaims",
                                                                                         "requests.storage"]
