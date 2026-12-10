"""#1069: the heartbeat of each worker pod, cmapi_worker_last_loop_timestamp_seconds, which CmapiWorkerNotLooping reads per pod.

The worker computes it at each scrape (Worker.alive_at). Between jobs it is the start of the loop's newest pass or the end of its
last job. While a job runs it is the scrape's own time, for at most MAX_JOB_SECONDS from the job's start: the lease is renewed
that long, and a job still running past it is wedged. Each test runs Worker.loop in a thread on the suite's database, with one
job whose handler fences its row, as every delivery handler does before its side effect, and reads the gauge from the default
registry as a scrape does. deploy/tests/alert-rules/worker-not-looping.test.yaml holds the rule to the series this exports."""
from __future__ import annotations

import threading
import time

from prometheus_client import REGISTRY

import cmapi.worker as worker
from cmapi.core.db.repo import JobRepo
from cmapi.worker import Worker

GAUGE = "cmapi_worker_last_loop_timestamp_seconds"
KIND = "heartbeat_probe"


class Probe:
    """The handler of one job: it fences the job's row, so the row stays locked until the job's transaction ends, then waits
    until the test releases it."""

    def __init__(self) -> None:
        self.started, self.release = threading.Event(), threading.Event()
        self.started_at = 0.0

    def __call__(self, ctx, s, job) -> None:
        jobs = JobRepo(s)
        jobs.fence()
        self.started_at = time.time()
        self.started.set()
        assert self.release.wait(30), "the test never released the job"
        jobs.done(job)


def probe_worker(world, monkeypatch, probe: Probe) -> Worker:
    """A worker whose only job is the probe's. The recurring jobs, the sweep and the database gauges are left out: they are not
    under test, and the gauges would export the probe's kind to the tests that run after these."""
    _, ctx, *_ = world
    monkeypatch.setitem(worker.HANDLERS, KIND, probe)
    with ctx.db.session() as s:
        JobRepo(s).enqueue(KIND)
    w = Worker(ctx, "w1", poll_seconds=0.05)
    for step in ("ensure_recurring", "sweep", "gauges"):
        monkeypatch.setattr(w, step, lambda: None)
    return w


def scrape() -> float:
    value = REGISTRY.get_sample_value(GAUGE)
    assert value is not None, f"{GAUGE} is not exported"
    return value


def run(w: Worker, probe: Probe, check) -> None:
    """Run the loop in a thread, call check() once the probe's job has started, then let the job end and stop the loop."""
    loop = threading.Thread(target=w.loop, name="worker-loop", daemon=True)
    loop.start()
    try:
        assert probe.started.wait(10), "the loop did not start the probe's job"
        check()
    finally:
        probe.release.set()
        w.stop()
        loop.join(10)
    assert not loop.is_alive()


def test_the_heartbeat_keeps_pace_with_the_clock_while_a_job_holds_its_fence(world, monkeypatch):
    """A job that runs for longer than the alert's 120 s is alive. Before #1069 the gauge kept the start of the pass for the whole
    job, so a job past 120 s and the rule's 2 minutes fired the alert on a worker that was working."""
    probe = Probe()

    def check() -> None:
        time.sleep(2)
        assert time.time() - scrape() < 1

    run(probe_worker(world, monkeypatch, probe), probe, check)


def test_a_job_past_max_job_seconds_stops_the_heartbeat_where_its_time_ran_out(world, monkeypatch):
    """The lease thread stops renewing a job at MAX_JOB_SECONDS: past it the job is wedged, and the heartbeat stays at the job's
    start plus MAX_JOB_SECONDS, so the alert fires 120 s and 2 minutes later."""
    monkeypatch.setattr(worker, "MAX_JOB_SECONDS", 1)
    probe = Probe()

    def check() -> None:
        time.sleep(2.5)
        beat = scrape()
        # The job started a few milliseconds before its handler did: claimed, then its transaction opened and its row fenced.
        assert probe.started_at + 0.5 < beat <= probe.started_at + 1
        assert time.time() - beat > 1

    run(probe_worker(world, monkeypatch, probe), probe, check)


def test_a_loop_stuck_after_a_job_stops_the_heartbeat_at_the_end_of_that_job(world, monkeypatch):
    """The end of a job is the loop's last sign of life, not the start of the pass before the job. And a loop stuck between jobs,
    here in its Git sweep, does not move the heartbeat. Not in its database gauges: a pass reads them before its job (#1075), and
    the next read is 15 s later."""
    probe = Probe()
    w = probe_worker(world, monkeypatch, probe)
    stuck, unstick = threading.Event(), threading.Event()

    def sweep() -> None:
        stuck.set()
        assert unstick.wait(30), "the test never released the sweep"

    monkeypatch.setattr(w, "sweep", sweep)

    def check() -> None:
        try:
            time.sleep(1.5)
            ended = time.time()
            probe.release.set()
            assert stuck.wait(10), "the loop did not reach its sweep after the job"
            time.sleep(1.5)
            beat = scrape()
            assert beat >= ended
            assert time.time() - beat >= 1.4
        finally:
            unstick.set()

    run(w, probe, check)
