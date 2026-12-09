"""#1075: cmapi_auto_approval_paused, cmapi_requests_stalled and cmapi_placement_backtest_breaches follow the stored state.

Each held the last value that one process had observed, and every cmapi process exported it, as 0 from import. The readers take
the highest value across pods, so they could show a kill switch that is off as paused, an older backtest's or reconcile's count,
or a 0 for a figure nobody had measured. Now each worker pod reads the three from the database in Worker.gauges, as it reads the
job and request counts; the API process exports none of them; and a figure not read yet, or that the database does not hold, is
NaN, never 0.

The state is changed through the repositories, as another pod would change it, so a process that only keeps what it observed
itself fails. The symbols are read from the registry by name, so this file also runs on the code before the fix. The decision
and its sources: docs/reviews/2026-12-09-issue-1075/README.md.
"""
from __future__ import annotations

import math
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

from prometheus_client import REGISTRY
from sqlalchemy import text

from cmapi.capacity import backtest
from cmapi.capacity.reports import ReportRepo
from cmapi.core.db.models import ChangeRequestRow
from cmapi.core.db.repo import JobRepo, SwitchRepo
from cmapi.core.lifecycle import State as S
from cmapi.jobs.git_reconcile import GIT_RECONCILE_EVERY, git_reconcile
from cmapi.worker import Worker

PAUSED, STALLED, BREACHES = "cmapi_auto_approval_paused", "cmapi_requests_stalled", "cmapi_placement_backtest_breaches"
SRC = Path(__file__).resolve().parents[2] / "src"


def exported(name: str) -> float | None:
    """The sample this process puts on /metrics for a gauge with no labels."""
    return REGISTRY.get_sample_value(name)


def backtest_report(breached: int, unknown: int = 0) -> dict:
    """A stored backtest, as the job writes it: `breached` placements that breached, one that did not, `unknown` not observed."""
    rows = ([{"breached": True, "breaches": [{"resource": "cpu"}], "betterScored": None}] * breached
            + [{"breached": False, "breaches": [], "betterScored": None}]
            + [{"breached": None, "breaches": [], "betterScored": None}] * unknown)
    return {"summary": backtest.summary_of(rows), "placements": []}


def stalled_request(request_id: str, namespace: str) -> ChangeRequestRow:
    return ChangeRequestRow(request_id=request_id, instance="test", cluster_id="CRC", namespace=namespace, env="dev",
                            plugin="namespace", action="create", status=S.PR_OPEN.value, plan={}, plan_hash="a" * 64,
                            requester={}, requester_sub="test", requester_kind="user", requester_client="test",
                            requester_username="test")


# --------------------------------------------------------------------------- each gauge follows the stored state


def test_the_kill_switch_gauge_follows_the_stored_switch(world):
    """Paused through one pod and resumed through another: every worker pod reads the switch that is stored."""
    _, ctx, *_ = world
    worker = Worker(ctx, "worker-1075")
    worker.gauges()
    assert exported(PAUSED) == 0, "no switch stored: auto-approval runs, as AppContext.auto_paused decides"
    with ctx.db.session() as s:
        SwitchRepo(s).set("auto-approval", {"paused": True, "reason": "#1075"}, "ola")
    worker.gauges()
    assert exported(PAUSED) == 1
    with ctx.db.session() as s:
        SwitchRepo(s).set("auto-approval", {"paused": False, "reason": "#1075"}, "amy")
    worker.gauges()
    assert exported(PAUSED) == 0


def test_the_backtest_gauge_reads_the_newest_stored_report(world):
    """4 breaches yesterday, 0 today: the newest report's count. Before any report, nothing was measured: NaN, not 0."""
    _, ctx, *_ = world
    worker = Worker(ctx, "worker-1075")
    worker.gauges()
    assert math.isnan(exported(BREACHES)), "no backtest stored: not measured, so not 0"
    with ctx.db.session() as s:
        ReportRepo(s).put("placement-backtest", date(2026, 11, 8), date(2026, 12, 8), backtest_report(4))
    worker.gauges()
    assert exported(BREACHES) == 4
    with ctx.db.session() as s:
        ReportRepo(s).put("placement-backtest", date(2026, 11, 9), date(2026, 12, 9), backtest_report(0))
    worker.gauges()
    assert exported(BREACHES) == 0


def test_a_backtest_whose_target_is_not_known_yet_still_exports_its_breach_count(world):
    """`met` null (no breach, some placements not observed yet) keeps the count it had before #1075: the breaches found."""
    _, ctx, *_ = world
    with ctx.db.session() as s:
        ReportRepo(s).put("placement-backtest", date(2026, 11, 9), date(2026, 12, 9), backtest_report(0, unknown=2))
    Worker(ctx, "worker-1075").gauges()
    assert exported(BREACHES) == 0


def test_the_stalled_gauge_reads_the_reconcile_result_that_is_stored(world):
    """A reconcile that counted 2, then one that counted 0, as the pending git_reconcile job carries them. The pending job of a
    first start carries no count: nothing measured, NaN."""
    _, ctx, *_ = world
    worker = Worker(ctx, "worker-1075")
    worker.gauges()
    assert math.isnan(exported(STALLED)), "no git_reconcile job: not measured, so not 0"
    with ctx.db.session() as s:
        JobRepo(s).enqueue("git_reconcile", delay=GIT_RECONCILE_EVERY, payload={"every": GIT_RECONCILE_EVERY})
    worker.gauges()
    assert math.isnan(exported(STALLED)), "the job ensure_recurring queues has run no reconcile yet"
    for count in (2, 0):
        with ctx.db.session() as s:
            s.execute(text("delete from jobs where kind = 'git_reconcile'"))
            JobRepo(s).enqueue("git_reconcile", delay=GIT_RECONCILE_EVERY, payload={"every": GIT_RECONCILE_EVERY, "stalled": count})
        worker.gauges()
        assert exported(STALLED) == count


def test_git_reconcile_stores_its_count_with_the_next_run(world):
    """The write side: each run's count goes with the job it queues, where every worker pod reads it."""
    _, ctx, git, *_ = world
    with ctx.db.session() as s:
        s.add_all([stalled_request("req-20991231-0001", "a-dev"), stalled_request("req-20991231-0002", "b-dev")])
    with ctx.db.session() as s:
        # Past syncTimeout (30 s in the suite's integrations.yaml), with a branch, no open PR and no job: stalled.
        s.execute(text("update change_requests set updated_at = '2000-01-01T00:00:00Z'"))
    for rid in ("req-20991231-0001", "req-20991231-0002"):
        git.branches[f"cmapi/CRC/{rid}"] = {"README.md": rid}
        git.heads[f"cmapi/CRC/{rid}"] = rid.replace("-", "")[-8:] * 5
    with ctx.db.session() as s:
        git_reconcile(ctx, s, JobRepo(s).enqueue("git_reconcile"))
    with ctx.db.session() as s:
        assert JobRepo(s).pending("git_reconcile").payload == {"every": GIT_RECONCILE_EVERY, "stalled": 2}
    for rid in ("req-20991231-0001", "req-20991231-0002"):
        del git.branches[f"cmapi/CRC/{rid}"]
    with ctx.db.session() as s:
        git_reconcile(ctx, s, JobRepo(s).pending("git_reconcile"))
    with ctx.db.session() as s:
        assert JobRepo(s).pending("git_reconcile").payload == {"every": GIT_RECONCILE_EVERY, "stalled": 0}
    Worker(ctx, "worker-1075").gauges()
    assert exported(STALLED) == 0


# --------------------------------------------------------------------------- which process exports them


def exposition(code: str) -> str:
    """The /metrics text of a fresh process that runs `code`: what Prometheus scrapes from it before anything else happens."""
    done = subprocess.run([sys.executable, "-c", f"{code}\nfrom prometheus_client import REGISTRY, generate_latest\n"
                           "print(generate_latest(REGISTRY).decode())"],
                          env={**os.environ, "PYTHONPATH": str(SRC)}, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout


def samples(metrics: str, name: str) -> list[str]:
    return [line for line in metrics.splitlines() if line.split("{")[0].split(" ")[0] == name]


def test_the_api_process_exports_none_of_the_three():
    """The API's own import, and the drift route's lazy import of cmapi.jobs (plugins/sync, `from cmapi.jobs.watch_sync import
    _rules`), which used to bring cmapi_placement_backtest_breaches 0 with it."""
    metrics = exposition("import cmapi.main\nfrom cmapi.jobs.watch_sync import _rules")
    assert "cmapi_http_requests_total" in metrics, "the API's own metrics are there"
    for name in (PAUSED, STALLED, BREACHES):
        assert not samples(metrics, name) and f"# HELP {name} " not in metrics, name


def test_a_worker_that_has_read_nothing_exports_nan_not_0():
    metrics = exposition("import cmapi.worker")
    for name in (PAUSED, STALLED, BREACHES):
        assert samples(metrics, name) == [f"{name} NaN"], name
