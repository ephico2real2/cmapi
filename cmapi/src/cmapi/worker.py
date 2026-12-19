"""The worker (docs/02, worker.py): claims jobs from the jobs table with SKIP LOCKED and a lease,
runs them, and re-enqueues the recurring ones.

- A job that raises is retried with backoff (5, 15, 45, 135, 405 s); after five attempts a
  request-bound job marks its request failed and the job is done. Not when the cluster or main may
  already hold the change: after apply_started it is sync_failed, after an apply merge_failed, and
  after merge_started (#858) it stays pr_open and merge_recheck reads the PR after RECHECK_SECONDS.
- Idempotent by construction: each delivery job has one external effect and finds its own earlier
  work (push_branch adopts its branch, open_pr its PR, merge a merge the host already made; #286),
  watch_sync is a pure read. A lease that expires because a worker died makes the job claimable again.
- Between jobs, every GIT_SWEEP_SECONDS, the Git layer's sweeper cleans this pod's workdir (#286): the
  worker runs one job at a time, so that idle moment is "when no job is running". Every WATCH_SECONDS, also between
  jobs, the config files are read again and the rules reloaded when they changed (core/reload.py).
- cmapi_worker_last_loop_timestamp_seconds is the heartbeat the CmapiWorkerNotLooping alert
  watches, for each pod: a Running pod with a dead loop would otherwise look healthy. It is read at each scrape
  (Worker.alive_at), so a long job keeps it current for up to MAX_JOB_SECONDS (#1069).
- Every 15 s, also between jobs, Worker.gauges reads the instance's figures from the database: the job and request counts,
  and the kill switch, the newest backtest's breaches and the newest reconcile's stalled requests (#1075). Every worker pod
  reads the same rows, so the dashboards and the alerts take the highest pod's value. A read that fails keeps none of them:
  a gauge with labels has no series and one without is NaN until the next read (#1110).
- SIGTERM: the loop finishes the current job and exits.
- A heartbeat renews the lease while a job runs, so only a dead worker's job is claimed again.
"""
from __future__ import annotations

import math
import os
import signal
import socket
import threading
import time
import traceback
from datetime import timedelta
from typing import Any, Callable

from prometheus_client import Gauge
from sqlalchemy import func, select, update

from cmapi.capacity.reports import ReportRepo
from cmapi.core.context import AppContext, build_context
from cmapi.core.db.models import JobRow
from cmapi.core.db.models import OPEN_STATES, ChangeRequestRow
from cmapi.core.db.repo import JobRepo, LeaseLost, RequestRepo, oldest_open_ages, utcnow
from cmapi.core.git.oplog import git_context
from cmapi.core.component_samples import Sampler
from cmapi.core.kpi import cgroup_figures, register_collectors
from cmapi.core.lifecycle import Event as E, State as S
from cmapi.core.operations import STEP_JOB, job_gave_up
from cmapi.core.reload import WATCH_SECONDS
from cmapi.core.observability import (JOB_FAILURES, JOBS_PENDING, OPEN_REQUEST_AGE, REQUESTS_IN_STATE, configure_logging, log,
                                      start_metrics)
from cmapi.jobs import HANDLERS, RECURRING
from cmapi.jobs.delivery import APPLY_STARTED, merge_started
from cmapi.settings import Settings, settings

LAST_LOOP = Gauge("cmapi_worker_last_loop_timestamp_seconds",
                  "When the worker loop last showed it is alive: a pass, or now during a job within MAX_JOB_SECONDS")
# Three figures that the database holds, declared here so that only the worker exports them (#1075). Each process used to export
# its own last observation, and the API 0 from import, so no reader could tell the instance's state. NaN until this pod has read
# the figure, and while the database holds none: a figure nobody measured is not 0.
AUTO_PAUSED = Gauge("cmapi_auto_approval_paused", "1 when the stored kill switch is on; read from the database every 15 s")
REQUESTS_STALLED = Gauge("cmapi_requests_stalled",
                         "pr_open requests with no PR and no job, older than syncTimeout, in the newest git_reconcile; "
                         "read from the database every 15 s")
BREACHES = Gauge("cmapi_placement_backtest_breaches",
                 "Placements of the last 30 days whose cluster's committed quota passed its overcommit limit afterwards, "
                 "in the newest backtest; read from the database every 15 s")
STORED = (AUTO_PAUSED, REQUESTS_STALLED, BREACHES)
for _stored in STORED:
    _stored.set(math.nan)
BACKOFF = (5, 15, 45, 135, 405)
MAX_ATTEMPTS = 5
# A merge sent before any apply whose outcome no read could confirm in MAX_ATTEMPTS (#858): the next read of the PR comes after
# the longest step of the backoff, and the request waits in pr_open until one answers.
RECHECK_SECONDS = BACKOFF[-1]
# The jobs whose failure leaves a merge in doubt: the merge job, and the read that follows it. No other job sends a merge.
MERGE_JOBS = ("merge", "merge_recheck")
# The jobs whose handler locks its request before its own job row (jobs/watch_sync.py, jobs/open_pr.py open_revert). Their
# failure is recorded in the same order: a handler of the same job, resumed after its lease passed to another worker, holds the
# request and waits for the job, so a recording that held the job and waited for the request was a deadlock (#1040's review).
REQUEST_FIRST = frozenset({"watch_sync", "open_revert"})
LEASE_SECONDS = 300
MAX_JOB_SECONDS = 1800   # past every timeout a job can add up: a handler still running is wedged, so stop renewing its lease
GIT_SWEEP_SECONDS = 300  # Fable's git.sweepInterval
WATCHED_STATES = ("applied", "merge_failed", "sync_failed")


def _or_nan(figure: float | None) -> float:
    """A figure the database does not hold is NaN, never 0 (#1075)."""
    return math.nan if figure is None else figure


def _unmeasured() -> None:
    """The database could not be read, so no figure from it is known (#1110). Each goes back to what it is before a pod's first
    read: a gauge with labels has no series, which Prometheus marks stale at the next scrape, and a gauge with no labels, which
    always exports one sample, is NaN. Either way the alerts that read them return nothing, and no panel shows the last read."""
    for labelled in (JOBS_PENDING, OPEN_REQUEST_AGE, REQUESTS_IN_STATE):
        labelled.clear()
    for stored in STORED:
        stored.set(math.nan)


class Worker:
    def __init__(self, ctx: AppContext, worker_id: str, poll_seconds: float = 2.0):
        self.ctx, self.worker_id, self.poll = ctx, worker_id, poll_seconds
        self._stop = threading.Event()
        self._looped_at = 0.0                     # the start of the loop's newest pass, or the end of its last job
        self._job_started: float | None = None    # when the job that runs now started; None between jobs

    def alive_at(self) -> float:
        """cmapi_worker_last_loop_timestamp_seconds, computed at each scrape (#1069). Between jobs, the start of the loop's newest
        pass or the end of its last job. While a job runs, now: _heartbeat renews its lease for MAX_JOB_SECONDS, so it may run
        that long. Past that the job is wedged, and the time stops at its limit, which CmapiWorkerNotLooping then reports. No
        lock and no database: the lease renewal waits on the row a fenced job holds, so it could not keep this current."""
        job_started = self._job_started
        if job_started is None:
            return self._looped_at
        return min(time.time(), job_started + MAX_JOB_SECONDS)

    def stop(self, *_: Any) -> None:
        log.info("worker_stopping", worker=self.worker_id)
        self._stop.set()

    def ensure_recurring(self) -> None:
        with self.ctx.db.session() as s:
            jobs = JobRepo(s)
            for kind, every in RECURRING.items():
                pending = jobs.pending(kind)
                if pending is None or "every" not in (pending.payload or {}):
                    jobs.enqueue(kind, delay=0, payload={"every": every})

    def gauges(self) -> None:
        """The instance's figures, read from the database. A read that fails leaves none at the value of an earlier read
        (#1110): the error goes on to the loop, which logs it, and the next read exports them again."""
        try:
            self._read_gauges()
        except Exception:
            _unmeasured()
            raise

    def _read_gauges(self) -> None:
        with self.ctx.db.session() as s:
            jobs = JobRepo(s)
            counts = jobs.pending_counts()
            for kind in set(HANDLERS) | set(counts):
                JOBS_PENDING.labels(kind).set(counts.get(kind, 0))
            # Each age is set in place, and a state with no open request left is removed after the query, never cleared before
            # it: a scrape during the query would find no series, and CmapiSyncStuck's or CmapiPruneStuck's `for` start again (#1112).
            ages = oldest_open_ages(s)
            previous = {(sample.labels["status"], sample.labels["environment"])
                        for family in OPEN_REQUEST_AGE.collect() for sample in family.samples}
            for status, env, age in ages:
                OPEN_REQUEST_AGE.labels(status, env).set(age)
                previous.discard((status, env))
            for status, env in previous:
                OPEN_REQUEST_AGE.remove(status, env)
            counts = dict(s.execute(select(ChangeRequestRow.status, func.count()).where(ChangeRequestRow.status.in_(WATCHED_STATES))
                                    .group_by(ChangeRequestRow.status)).all())
            for state in WATCHED_STATES:
                REQUESTS_IN_STATE.labels(state).set(counts.get(state, 0))
            # Each read by an index: the switch by name, the newest report's summary by its primary key, and the one pending
            # git_reconcile, which carries the count of the run before it (jobs/git_reconcile.py), by uq_jobs_pending.
            AUTO_PAUSED.set(1 if self.ctx.auto_paused(s) else 0)
            summary = ReportRepo(s).latest_summary("placement-backtest")
            BREACHES.set(_or_nan(summary.get("breaches") if summary is not None else None))
            reconcile = jobs.pending("git_reconcile")
            REQUESTS_STALLED.set(_or_nan((reconcile.payload or {}).get("stalled") if reconcile is not None else None))

    def sweep(self) -> None:
        """The Git layer's sweeper for this pod, between jobs (#286; the arbitration, row 6). It keeps the worktree of every open
        request; the workspace takes its own lock without waiting."""
        with self.ctx.db.session() as s:
            open_ids = {(c, r) for c, r in s.execute(select(ChangeRequestRow.cluster_id, ChangeRequestRow.request_id)
                                                      .where(ChangeRequestRow.status.in_(OPEN_STATES))).all()}
        self.ctx.git.sweep(open_ids)

    def _heartbeat(self, job_id: int, finished: threading.Event) -> None:
        started = time.monotonic()
        while not finished.wait(LEASE_SECONDS / 3):
            if time.monotonic() - started > MAX_JOB_SECONDS:
                log.error("lease_abandoned", job=job_id, worker=self.worker_id, seconds=MAX_JOB_SECONDS)
                return
            try:
                with self.ctx.db.session() as s:
                    s.execute(update(JobRow).where(JobRow.job_id == job_id, JobRow.locked_by == self.worker_id,
                                                   JobRow.done_at.is_(None), JobRow.locked_until.is_not(None))
                              .values(locked_until=utcnow() + timedelta(seconds=LEASE_SECONDS)))
            except Exception as exc:                                  # noqa: BLE001 - the job's own commit reports a dead database
                log.warning("lease_renewal_failed", job=job_id, error=str(exc)[:200])

    def run_one(self) -> bool:
        """Claim and run one job; True when one was run."""
        with self.ctx.db.session() as s:
            job = JobRepo(s).claim(self.worker_id, LEASE_SECONDS)
            if job is None:
                return False
            job_id, kind, request_id, payload, attempts = job.job_id, job.kind, job.request_id, dict(job.payload or {}), job.attempts
            generation = job.lease_generation
        handler: Callable[..., Any] | None = HANDLERS.get(kind)
        log.info("job_start", job=job_id, kind=kind, request_id=request_id, attempt=attempts, worker=self.worker_id)
        finished = threading.Event()
        threading.Thread(target=self._heartbeat, args=(job_id, finished), name=f"lease-{job_id}", daemon=True).start()
        try:
            self._job_started = time.time()                         # until the finally below: alive_at reads the job
            if handler is None:
                raise RuntimeError(f"no handler for job kind {kind}")
            with self.ctx.db.session() as s, git_context(job_id=job_id, job_kind=kind, worker=self.worker_id,
                                                          lease_generation=generation, attempt=attempts, request_id=request_id):
                job = s.get(type(job), job_id)
                s.info["lease"] = (job_id, self.worker_id, generation)
                handler(self.ctx, s, job)
                # Every handler ends with jobs.done() or jobs.retry(); claim() set the lease, retry() cleared
                # it, so a lease still held after the handler means the job finished without saying so.
                if job.done_at is None and job.locked_until is not None:
                    JobRepo(s).done(job)
                # The fencing token: if the lease expired while this ran and another worker claimed the job, this
                # transaction (the request's events and state included) is rolled back, not committed on top.
                JobRepo(s).assert_lease(job_id, self.worker_id, generation)
        except LeaseLost as exc:
            log.warning("lease_lost", job=job_id, kind=kind, request_id=request_id, worker=self.worker_id, detail=str(exc)[:200])
        except Exception as exc:                                      # noqa: BLE001 - every failure is recorded
            JOB_FAILURES.labels(kind).inc()
            err = f"{type(exc).__name__}: {exc}"
            log.error("job_failed", job=job_id, kind=kind, request_id=request_id, attempt=attempts, error=err[:300],
                      trace=traceback.format_exc()[-1500:])
            try:
                self._record_failure(job_id, kind, request_id, attempts, generation, err)
            except LeaseLost as lost:                                 # a stale worker records no failure either
                log.warning("lease_lost", job=job_id, kind=kind, request_id=request_id, worker=self.worker_id, detail=str(lost)[:200])
            except Exception as record_error:
                detail = f"{type(record_error).__name__}: {record_error}"
                log.error("job_failure_recording_failed", job=job_id, kind=kind, error=detail[:300])
                delay = BACKOFF[min(attempts, len(BACKOFF)) - 1]
                # Recording rolled back. Release only this claim, even if another worker has since reclaimed it.
                with self.ctx.db.session() as s:
                    s.execute(update(JobRow).where(JobRow.job_id == job_id, JobRow.locked_by == self.worker_id,
                                                   JobRow.lease_generation == generation, JobRow.done_at.is_(None))
                              .values(locked_until=None, run_after=utcnow() + timedelta(seconds=delay),
                                      last_error=f"{err}; failure recording: {detail}"[:2000]))
        finally:
            finished.set()
            # The end of the job first: a scrape between the two lines reads the job, not the pass that started before it.
            self._looped_at = time.time()
            self._job_started = None
        return True

    def _record_failure(self, job_id: int, kind: str, request_id: str | None, attempts: int, generation: int, err: str) -> None:
        with self.ctx.db.session() as s:
            jobs, repo = JobRepo(s), RequestRepo(s)
            job = s.get(JobRow, job_id)
            if request_id and kind in REQUEST_FIRST:
                repo.get_for_update(request_id)                      # the request, then the job: as the handler locks them
            JobRepo(s).assert_lease(job_id, self.worker_id, generation)
            recurring = kind in RECURRING and "every" in (job.payload or {})
            if attempts >= MAX_ATTEMPTS or recurring:
                jobs.done(job)
                if kind == STEP_JOB:
                    job_gave_up(self.ctx, s, job.payload or {}, err)    # the step's row ends Error, and its run with it (#26)
                if request_id and not recurring:
                    row = repo.get_for_update(request_id)
                    repo.event(row, "error", "worker", err[:300])
                    why = f"{kind} failed after {attempts} attempts: {err[:120]}"
                    # Once an apply started, the cluster may be ahead of main; once a merge was sent, main may hold the change
                    # (#858). Either way never failed, which would release the lock and delete the branch (F1).
                    pr_open = row.status == S.PR_OPEN.value
                    applying = pr_open and APPLY_STARTED in {e.event for e in repo.events(row.request_id)}
                    sent = merge_started(repo, row) if pr_open and not applying else None
                    if row.status == S.APPROVED.value or (pr_open and not applying and not sent):
                        repo.move(row, E.PR_FAILED, "worker", why)
                        jobs.enqueue("git_cleanup", request_id=request_id, cluster_id=row.cluster_id)
                    elif applying:
                        repo.move(row, E.SYNC_TIMEOUT, "worker", why)
                    elif pr_open and kind in MERGE_JOBS:
                        # The merge may have happened and no read could say: wait in pr_open, lock and branch kept, until a
                        # read of the PR does (jobs/merge.py merge_recheck). Its own attempts spent, the next one is queued.
                        repo.event(row, "merge_unconfirmed", "worker", f"{why}; the PR is read again in {RECHECK_SECONDS} s")
                        jobs.enqueue("merge_recheck", request_id=request_id, cluster_id=row.cluster_id, delay=RECHECK_SECONDS,
                                     payload={"head": sent})
                    elif pr_open:
                        # Another job of the request (a notification) gave up while its merge is in doubt. The merge job, or the
                        # merge_recheck after it, is still queued and ends the request by a read: this failure decides nothing,
                        # and a merge_recheck queued here could close the PR under a merge job that has attempts left.
                        pass
                    elif row.status == S.APPLIED.value:
                        repo.move(row, E.MERGE_FAILED, "worker", why)          # the PR and the branch stay; :retry merges
                    elif row.status == S.MERGE_FAILED.value:
                        repo.event(row, "merge_retries_spent", "worker", f"{why}; waiting for :retry")
                    elif row.status in (S.MERGED.value, S.AWAITING_PRUNE.value):
                        repo.move(row, E.SYNC_TIMEOUT, "worker", why)
                if recurring:
                    jobs.enqueue(kind, delay=RECURRING[kind], payload={"every": RECURRING[kind]})
            else:
                jobs.retry(job, err, BACKOFF[min(attempts, len(BACKOFF)) - 1])
                if request_id:
                    repo.event(repo.get_for_update(request_id), "error", "worker", f"{kind}: {err[:200]}; retrying")

    def loop(self) -> None:
        LAST_LOOP.set_function(self.alive_at)
        last_gauges = 0.0
        last_sweep = 0.0
        last_config = time.time()
        recurring_ready = False
        while not self._stop.is_set():
            self._looped_at = time.time()
            # Before the job, not after it: a new pod exports NaN for the stored figures until its first read, and its first job
            # can run for minutes. Once the old pod's series are stale, NaN alone is not 1, and CmapiAutoApprovalPaused would
            # start its 24 hours again at each rollout (#1075).
            if time.time() - last_gauges > 15:
                try:
                    self.gauges()
                except Exception as exc:                              # noqa: BLE001
                    log.warning("gauges_failed", error=str(exc)[:200])
                last_gauges = time.time()
            try:
                # In the loop, not before it: this replica's own migrate initContainer may be behind another's
                # commit, and a database restart must not end the process.
                if not recurring_ready:
                    self.ensure_recurring()
                    recurring_ready = True
                ran = self.run_one()
            except Exception as exc:                                  # noqa: BLE001 - the loop itself must not die
                log.error("worker_loop_error", error=str(exc)[:300], trace=traceback.format_exc()[-1500:])
                ran = False
            if time.time() - last_sweep > GIT_SWEEP_SECONDS:
                try:
                    self.sweep()
                except Exception as exc:                              # noqa: BLE001 - a sweep that fails is logged and counted
                    log.warning("git_sweep_failed", error=str(exc)[:300])
                last_sweep = time.time()
            if time.time() - last_config > WATCH_SECONDS and self.ctx.reloader is not None:
                # Between jobs, as the sweep: a job plans with one whole set of rules (core/reload.py).
                try:
                    self.ctx.reloader.watch_once()
                except Exception as exc:                              # noqa: BLE001 - the watch is logged, the loop goes on
                    log.error("config_watch_failed", error=f"{type(exc).__name__}: {exc}"[:300])
                last_config = time.time()
            if not ran:
                self._stop.wait(self.poll)
        log.info("worker_stopped", worker=self.worker_id)


def run(s: Settings | None = None) -> None:
    s = s or settings()
    configure_logging(s.log_level)
    os.environ.setdefault("CMAPI_COMPONENT", "worker")
    ctx = build_context(s)
    register_collectors(ctx.registry, ctx.pipeline.reserved)
    if s.metrics_port:
        start_metrics(s.metrics_port, ctx.cfg.name, "worker")
    worker = Worker(ctx, s.worker_id or socket.gethostname(), s.worker_poll_seconds)
    signal.signal(signal.SIGTERM, worker.stop)
    signal.signal(signal.SIGINT, worker.stop)
    log.info("worker_start", instance=ctx.cfg.name, delivery=ctx.delivery.mode, clusters=ctx.registry.status_map())
    # The worker's own cgroup figures for GET /api/v1/admin/kpi (#147): a thread, so a long job does not delay a sample.
    sampler = Sampler(ctx.db, "worker", cgroup_figures, s.component_sample_seconds) if s.component_sample_seconds > 0 else None
    if sampler is not None:
        sampler.start()
    worker.loop()
    if sampler is not None:
        sampler.stop()
    ctx.shutdown()


if __name__ == "__main__":
    run()
