"""#147 and #311: GET /api/v1/admin/kpi gives each component of the instance, not only the process that answered, and a CPU
rate between two samples instead of the CPU time since the container started (core/component_samples.py)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from cmapi.core.component_samples import Sampler, components, record
from test_flow import OPAL, auth

T0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)


def figures(usage: float, periods: int, throttled: int, memory: int = 200 * 2**20) -> dict:
    return {"memoryBytes": memory, "memoryLimitBytes": 512 * 2**20, "cpuUsageSeconds": usage, "cpuLimitCores": 0.5,
            "cpuPeriods": periods, "cpuThrottledPeriods": throttled, "cpuThrottledSeconds": 0.0}


def test_the_cpu_rate_and_throttled_share_are_taken_between_the_last_two_samples(world):
    client, ctx, git, kube, validator, keys = world
    with ctx.db.session() as s:
        record(s, "worker", "cmapi-worker-1", figures(100.0, 1000, 10), T0)
        record(s, "worker", "cmapi-worker-1", figures(106.0, 1300, 13), T0 + timedelta(seconds=30))
        comps, absent = components(s, T0 + timedelta(seconds=40))
    [w] = comps
    assert w["component"] == "worker" and w["pod"] == "cmapi-worker-1" and w["intervalSeconds"] == 30
    assert w["cpuCores"] == pytest.approx(0.2) and w["cpuRatio"] == pytest.approx(0.4)     # 6 s of CPU in 30 s, of 0.5 cores
    assert w["cpuThrottledRatio"] == pytest.approx(0.01)                                  # 3 of 300 periods
    assert w["memoryRatio"] == pytest.approx(200 / 512)
    assert [a["component"] for a in absent] == ["api", "capacity"] and "embedded" in absent[1]["reason"]


def test_a_reset_counter_gives_no_rate_and_a_stopped_process_is_not_shown(world):
    """A container restart starts a new cgroup, so usage goes down: no rate from that pair (rate() would adjust for the reset;
    two samples cannot). A process with no sample in 90 seconds is gone: it is not shown, and its component is absent."""
    client, ctx, git, kube, validator, keys = world
    with ctx.db.session() as s:
        record(s, "worker", "cmapi-worker-1", figures(500.0, 9000, 90), T0)
        record(s, "worker", "cmapi-worker-1", figures(2.0, 100, 1), T0 + timedelta(seconds=30))
        [w], _ = components(s, T0 + timedelta(seconds=31))
        assert w["cpuCores"] is None and w["cpuThrottledRatio"] is None and w["memoryBytes"] == 200 * 2**20
        comps, absent = components(s, T0 + timedelta(seconds=30 + 91))
    assert comps == [] and "worker" in {a["component"] for a in absent}


def test_a_row_is_kept_per_pod_and_a_pod_gone_for_an_hour_is_deleted(world):
    client, ctx, git, kube, validator, keys = world
    with ctx.db.session() as s:
        record(s, "api", "cmapi-api-old", figures(1.0, 10, 0), T0 - timedelta(hours=2))
        record(s, "api", "cmapi-api-a", figures(1.0, 10, 0), T0)
        record(s, "api", "cmapi-api-b", figures(1.0, 10, 0), T0)
        pods = s.execute(text("SELECT pod FROM component_samples ORDER BY pod")).scalars().all()
    assert pods == ["cmapi-api-a", "cmapi-api-b"]


def test_the_kpi_view_shows_every_sampled_process_and_cpu_saturation(world):
    client, ctx, git, kube, validator, keys = world
    now = datetime.now(timezone.utc)
    with ctx.db.session() as s:
        record(s, "worker", "cmapi-worker-1", figures(10.0, 1000, 0), now - timedelta(seconds=35))
        record(s, "worker", "cmapi-worker-1", figures(13.0, 1300, 6), now - timedelta(seconds=5))
    body = client.get("/api/v1/admin/kpi", headers=auth(keys, "opal", **OPAL)).json()
    assert [(c["component"], c["pod"]) for c in body["components"]][-1] == ("worker", "cmapi-worker-1")
    assert {c["component"] for c in body["components"]} == {"api", "worker"}
    assert [a["component"] for a in body["absentComponents"]] == ["capacity"]
    k = {r["id"]: r for r in body["kpis"]}
    assert k["cpu-saturation"]["value"] == pytest.approx(0.02) and k["cpu-saturation"]["result"] == "off-target"
    assert k["cpu-saturation"]["samples"] == 1


def test_the_sampler_writes_this_process_and_a_database_error_does_not_stop_it(world):
    client, ctx, git, kube, validator, keys = world
    reads = iter([figures(1.0, 10, 0), figures(2.0, 20, 0)])
    sampler = Sampler(ctx.db, "api", lambda: next(reads), every=3600, pod="cmapi-api-test")
    sampler.sample()
    sampler.sample()
    with ctx.db.session() as s:
        row = s.execute(text("SELECT figures->>'cpuUsageSeconds', previous->>'cpuUsageSeconds' FROM component_samples "
                             "WHERE pod = 'cmapi-api-test'")).one()
    assert row == ("2.0", "1.0")

    class Broken:
        def session(self):
            raise RuntimeError("database away")
    Sampler(Broken(), "api", lambda: figures(1.0, 1, 0), pod="x").sample()       # logged, not raised


def test_a_reset_invalidates_all_cpu_deltas_from_that_cgroup(world):
    """A container that restarts soon after it started: its usage is lower than before, and its periods are already higher.
    The pair spans two cgroups, so neither the CPU rate nor the throttled share is a figure of one of them."""
    _, ctx, *_ = world
    with ctx.db.session() as s:
        record(s, "worker", "a", figures(100, 1000, 5), T0)
        record(s, "worker", "a", figures(1, 1100, 8), T0 + timedelta(seconds=30))
        [worker], _ = components(s, T0 + timedelta(seconds=31))
    assert worker["cpuCores"] is None and worker["cpuThrottledRatio"] is None


def test_a_process_may_not_sample_less_often_than_a_reader_expects():
    """A reader takes a process with no sample in STALE_SECONDS, three samples, as stopped. A process set to sample less often
    than SAMPLE_SECONDS would be shown as absent between its samples, so the setting refuses it."""
    from pydantic import ValidationError
    from cmapi.core.component_samples import SAMPLE_SECONDS, STALE_SECONDS
    from cmapi.settings import Settings

    def refused(seconds: float) -> bool:
        try:
            Settings(component_sample_seconds=seconds)
        except ValidationError as exc:                                # other settings may be missing here: only this one is read
            return any(e["loc"] == ("component_sample_seconds",) for e in exc.errors())
        return False

    assert STALE_SECONDS == 3 * SAMPLE_SECONDS
    assert not refused(0) and not refused(5) and not refused(SAMPLE_SECONDS)
    assert refused(SAMPLE_SECONDS + 1) and refused(120)
