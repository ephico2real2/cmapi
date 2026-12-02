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
    4.4 -> 5 cores is a raise, but the requests now (4) bind: max(0.5, 4) × 1.1 = 4.4 -> 5? The quota is 16 cores, so 5 is
    a decrease of 69%, capped at 50%: 8 cores. Memory: max(1.75, 6) × 1.1 = 6.6 -> 7 GiB, of 32 GiB: capped at 16 GiB."""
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
    """quota-tight: requests 7.8 of 8 cores. max(0.5, 7.8) × 1.1 = 8.58 -> 9 cores, a raise of 12.5%: under 20%, so kept;
    with requests at 8 of 8 × 1.25 (prod's buffer) it is 10, a raise of 25%."""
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
    p = propose("rnd", RND, WASTE, usage(), {"cpu": 4.0, "memory": 6 * GiB}, {"cpu": 16.0, "memory": 32 * GiB}, "50",
                quota_changed_recently=False, snap=lambda env, hard: "medium")
    assert isinstance(p, Proposal) and p.proposed["tier"] == "medium"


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
