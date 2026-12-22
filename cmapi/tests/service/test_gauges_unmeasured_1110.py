"""#1110: while the database cannot be read, no worker gauge keeps the value of an earlier read.

Worker.gauges reads six figures from the database every 15 s. When the read failed, the loop logged `gauges_failed` and each
gauge kept its last value for the whole outage, often 0: the panels showed it, and CmapiMergeFailed, CmapiAppliedNotMerged,
CmapiSyncStuck, CmapiPruneStuck, CmapiWorkerBacklog and CmapiAutoApprovalPaused fired, or stayed silent, on it. docs/17: "A value
that cannot be measured is null in the API and absent from `/metrics`. It is never 0."

Now a failed read puts each figure back where it is before a pod's first read: a gauge with labels has no series, which
Prometheus marks stale at the next scrape; a gauge with no labels, which always exports one sample, is NaN (#1075). The alerts'
side is deploy/tests/alert-rules/database-unmeasured.test.yaml. The decision and its sources: docs/reviews/2026-12-10-issue-1110.

The database is made unreachable for real: the worker's context is given an engine on a port where nothing listens, so the
session raises as psycopg does when PostgreSQL is down. The gauges are read from the registry by name, so this file also runs on
the code before the fix.
"""
from __future__ import annotations

import math
from contextlib import contextmanager
from datetime import date

import pytest
import structlog
import structlog.testing
from prometheus_client import REGISTRY
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

import conftest
from cmapi.capacity.reports import ReportRepo
from cmapi.core.db import Database
from cmapi.core.db.models import ChangeRequestRow
from cmapi.core.db.repo import JobRepo, SwitchRepo
from cmapi.jobs.git_reconcile import GIT_RECONCILE_EVERY
from cmapi.worker import Worker
from test_instance_gauges_1075 import backtest_report

LABELLED = ("cmapi_jobs_pending", "cmapi_open_change_requests_oldest_age_seconds", "cmapi_requests_in_state")
UNLABELLED = ("cmapi_auto_approval_paused", "cmapi_requests_stalled", "cmapi_placement_backtest_breaches")
# Port 1 on the loopback: nothing listens there, so each connection is refused at once, as by a database that is down.
UNREACHABLE = "postgresql://cmapi:cmapi@127.0.0.1:1/cmapi?connect_timeout=2"


def series(name: str) -> dict[tuple[tuple[str, str], ...], float]:
    """Every sample this process puts on /metrics for the gauge `name`, by its labels."""
    return {tuple(sorted(s.labels.items())): s.value
            for family in REGISTRY.collect() for s in family.samples if s.name == name}


def request(request_id: str, namespace: str, status: str) -> ChangeRequestRow:
    return ChangeRequestRow(request_id=request_id, instance="test", cluster_id="CRC", namespace=namespace, env="dev",
                            plugin="namespace", action="create", status=status, plan={}, plan_hash="a" * 64,
                            requester={}, requester_sub="test", requester_kind="user", requester_client="test",
                            requester_username="test")


def measured_world(ctx) -> None:
    """A value other than 0 for each of the six figures: a figure kept from before the outage cannot pass for unmeasured."""
    with ctx.db.session() as s:
        s.add_all([request("req-20991231-0001", "a-dev", "merge_failed"), request("req-20991231-0002", "b-dev", "applied"),
                   request("req-20991231-0003", "c-dev", "sync_failed")])
        SwitchRepo(s).set("auto-approval", {"paused": True, "reason": "#1110"}, "ola")
        ReportRepo(s).put("placement-backtest", date(2026, 11, 10), date(2026, 12, 10), backtest_report(4))
        JobRepo(s).enqueue("git_reconcile", delay=GIT_RECONCILE_EVERY, payload={"every": GIT_RECONCILE_EVERY, "stalled": 2})


@contextmanager
def database_down(ctx, monkeypatch):
    """Restore the app's database before its lifespan ends, even if the gauge read raises (#1218)."""
    down = Database(UNREACHABLE)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(ctx, "db", down)
            yield
    finally:
        down.dispose()


def test_failed_gauge_read_leaves_both_app_engines_for_shutdown(test_config, keys, monkeypatch):
    disposed = []
    pools = {}

    def watch(db):
        for engine in (db.engine, db.probe_engine):
            pools[engine] = engine.pool  # dispose replaces it with a new empty pool
            event.listen(engine, "engine_disposed", disposed.append)

    with conftest.build_world(test_config, keys, monkeypatch) as (_, ctx, *_):
        app = ctx.db
        watch(app)
        worker = Worker(ctx, "worker-1218")
        with pytest.raises(OperationalError), database_down(ctx, monkeypatch):
            assert ctx.db is not app
            watch(ctx.db)
            worker.gauges()
        assert ctx.db is app
        assert app.engine not in disposed and app.probe_engine not in disposed
    for engine, pool in pools.items():
        assert disposed.count(engine) == 1
        assert pool.checkedin() == pool.checkedout() == 0


def test_a_read_that_fails_leaves_no_figure_of_an_earlier_read(world, monkeypatch):
    """One good read, then a database that refuses every connection: each labelled gauge has no series and each gauge with no
    labels is NaN. The error still reaches the loop, which logs gauges_failed."""
    _, ctx, *_ = world
    measured_world(ctx)
    worker = Worker(ctx, "worker-1110")
    worker.gauges()
    assert series("cmapi_requests_in_state") == {(("state", "applied"),): 1, (("state", "merge_failed"),): 1,
                                                 (("state", "sync_failed"),): 1}
    assert series("cmapi_jobs_pending")[(("kind", "git_reconcile"),)] == 1
    assert {labels for labels in series("cmapi_open_change_requests_oldest_age_seconds")} == {
        (("environment", "dev"), ("status", state)) for state in ("applied", "merge_failed", "sync_failed")}
    assert [series(name)[()] for name in UNLABELLED] == [1, 2, 4]

    with database_down(ctx, monkeypatch), pytest.raises(OperationalError):
        worker.gauges()
    for name in LABELLED:
        assert series(name) == {}, f"{name} kept the values of the read before the outage"
    for name in UNLABELLED:
        assert math.isnan(series(name)[()]), f"{name} kept {series(name)[()]} from the read before the outage"


def test_the_figures_come_back_with_the_database(world, monkeypatch):
    """The outage ends: the next read exports every figure again, as the first read did."""
    _, ctx, *_ = world
    measured_world(ctx)
    worker = Worker(ctx, "worker-1110")
    with database_down(ctx, monkeypatch), pytest.raises(OperationalError):
        worker.gauges()
    worker.gauges()
    assert series("cmapi_requests_in_state")[(("state", "merge_failed"),)] == 1
    assert series("cmapi_jobs_pending")[(("kind", "git_reconcile"),)] == 1
    assert len(series("cmapi_open_change_requests_oldest_age_seconds")) == 3
    assert [series(name)[()] for name in UNLABELLED] == [1, 2, 4]


def test_the_loop_logs_the_failed_read_and_goes_on(world, monkeypatch):
    """Worker.loop: the failed read is logged as before, the figures are unmeasured, and the pass goes on to its job."""
    import cmapi.worker as worker_mod

    _, ctx, *_ = world
    measured_world(ctx)
    worker = Worker(ctx, "worker-1110", poll_seconds=0.01)
    worker.gauges()
    capture = structlog.testing.LogCapture()
    monkeypatch.setattr(worker_mod, "log", structlog.wrap_logger(structlog.ReturnLogger(), wrapper_class=structlog.BoundLogger,
                                                                 processors=[capture], cache_logger_on_first_use=False))
    passes: list[bool] = []
    monkeypatch.setattr(worker, "ensure_recurring", lambda: None)
    monkeypatch.setattr(worker, "run_one", lambda: passes.append(True) or worker.stop() or False)   # one pass, no job
    with database_down(ctx, monkeypatch):
        worker.loop()
    assert passes == [True], "the pass went on to its job after the failed read"
    assert [e["log_level"] for e in capture.entries if e["event"] == "gauges_failed"] == ["warning"], capture.entries
    assert series("cmapi_requests_in_state") == {} and math.isnan(series("cmapi_auto_approval_paused")[()])


def test_age_series_survive_a_successful_refresh(world, monkeypatch):
    """#1112: a scrape during the age query sees the measurement before it, not an empty family, and a label set that the
    completed query no longer returns is removed."""
    import cmapi.worker as worker_mod

    _, ctx, *_ = world
    measured_world(ctx)
    worker = Worker(ctx, "worker-1112")
    worker.gauges()

    name = "cmapi_open_change_requests_oldest_age_seconds"
    before = series(name)
    continuing = (("environment", "dev"), ("status", "sync_failed"))
    assert continuing in before
    assert len(before) == 3

    def read_ages(session):
        assert series(name) == before
        return [("sync_failed", "dev", 120.0)]

    monkeypatch.setattr(worker_mod, "oldest_open_ages", read_ages)
    worker.gauges()

    assert series(name) == {continuing: 120.0}
