"""The concurrency review of 2026-12-04, finding 1: the weekly rightsizing loop (capacity/rightsizing.py, loop) ran every open
recommendation in one transaction. The first decrease it opened took the day's advisory lock (RequestRepo.next_id), which
every submit of every API pod takes first, and kept it, with each recommendation's row lock, to the end of the run: across the
Git read, the plan and the notice of every later recommendation.

1. A submit waited for the whole rest of the run.
2. A person's :apply takes its recommendation's row lock and then the day's lock (plugins/capacity/router.py); the loop held
   the day's lock and then asked for that row. PostgreSQL ends one of the two with "deadlock detected".
3. A refused submit (409 change-pending) rolls back the whole transaction (RequestRepo.insert), not the loop's SAVEPOINT, so
   every decrease the run had opened before it was undone while the run counted it as applied.

Each recommendation now has its own transaction."""
from __future__ import annotations

import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import text, update
from sqlalchemy.exc import OperationalError

sys.path.append(str(Path(__file__).resolve().parents[1] / "core"))

from cmapi.capacity import rightsizing                                    # noqa: E402
from cmapi.capacity.advice import RecommendationRepo                      # noqa: E402
from cmapi.capacity.usage import PromUsage                                # noqa: E402
from cmapi.capacity.verdicts import AnalysisSettings                      # noqa: E402
from cmapi.core.db.models import ChangeRequestRow, RecommendationRow      # noqa: E402
from cmapi.core.db.repo import JobRepo, RequestRepo, utcnow                # noqa: E402
from cmapi.worker import Worker                                           # noqa: E402
from test_capacity_analysis_27_29 import WASTEFUL, sweep_now              # noqa: E402
from test_flow import NS, OLA, auth, run_jobs                             # noqa: E402
from test_usage_verdicts_310 import relist                                # noqa: E402
from usage_fake import FakeMetrics                                        # noqa: E402

FIRST, SECOND = NS["namespace"], "payments-web-dev"      # the loop's order: cluster, then namespace (open_of_states)
ON = AnalysisSettings({"shadowDays": 0, "rightsizing": {"environments": ["dev"], "autoApplyDecreases": True}}, {"rnd", "dev"})


def two_recommendations(world) -> dict[str, object]:
    """Two opted-in dev namespaces, each with an open decrease that the loop applies itself; their recommendation IDs."""
    client, ctx, git, kube, validator, keys = world
    for name in (FIRST, SECOND):
        r = client.post("/api/v1/clusters/CRC/namespaces", json={**NS, "namespace": name}, headers=auth(keys, "ola", **OLA))
        assert r.status_code == 202 and r.json()["status"] == "approved", r.text
        run_jobs(ctx, limit=40)
    for name in (FIRST, SECOND):
        kube.objects[("ResourceQuota", name, f"{name}-quota")]["status"]["used"].update({"requests.cpu": "4", "requests.memory": "6Gi"})
        kube.objects[("Namespace", "", name)]["metadata"]["labels"]["cmapi.net/rightsizing"] = "auto"
    relist(ctx)
    with ctx.db.session() as s:
        s.execute(update(ChangeRequestRow).values(merged_at=datetime.now(timezone.utc) - timedelta(days=40)))
    ctx.usage = ctx.pipeline.usage = PromUsage(FakeMetrics({FIRST: WASTEFUL, SECOND: WASTEFUL}))
    ctx.analysis = ON
    sweep_now(world)
    with ctx.db.session() as s:
        recos = {r.namespace: r.recommendation_id for r in s.query(RecommendationRow).filter(RecommendationRow.state == "open")}
    assert set(recos) == {FIRST, SECOND}, recos
    return recos


def rightsizing_requests(ctx) -> list[str]:
    with ctx.db.session() as s:
        return sorted(r.namespace for r in s.query(ChangeRequestRow).filter(ChangeRequestRow.reason == "rightsizing"))


def test_the_loop_keeps_no_submit_lock_while_it_reads_git_for_the_next_recommendation(world, monkeypatch):
    two_recommendations(world)
    ctx = world[1]
    real, seen = ctx.pipeline.read_folder, {}

    def read_folder(cluster_id, ns):
        if ns == SECOND:
            # The Git read of the second recommendation, after the first one's request was opened. Another pod's submit
            # asks for the day's lock now (RequestRepo.next_id): free, or it waits for the rest of the run.
            with ctx.db.session() as other:
                seen["free"] = other.scalar(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": int(utcnow().strftime("%Y%m%d"))})
        return real(cluster_id, ns)

    monkeypatch.setattr(ctx.pipeline, "read_folder", read_folder)
    with ctx.db.session() as s:
        counts = rightsizing.loop(ctx, s)
    assert counts["applied"] == 2, counts
    assert seen == {"free": True}, "the loop held the day's advisory lock, which every submit takes, across a Git read"


def test_a_persons_apply_during_the_loop_is_no_deadlock(world, monkeypatch):
    recos = two_recommendations(world)
    ctx = world[1]
    held, go, errors = threading.Event(), threading.Event(), {}

    def person() -> None:
        """POST .../recommendations/{id}:apply at its last step: the row's lock, then the submit, whose first statement is
        the day's lock (plugins/capacity/router.py, apply_recommendation)."""
        try:
            with ctx.db.session() as s:
                RecommendationRepo(s).lock(recos[SECOND])
                held.set()
                assert go.wait(20)
                RequestRepo(s).next_id()
        except Exception as exc:                          # noqa: BLE001 - the thread's error is the test's evidence
            errors["person"] = exc

    real = rightsizing.risk_free

    def risk_free(r):
        if r.namespace == SECOND:
            go.set()                                      # the loop has opened the first decrease and comes to the second
        return real(r)

    monkeypatch.setattr(rightsizing, "risk_free", risk_free)
    thread = threading.Thread(target=person, daemon=True)
    thread.start()
    assert held.wait(20)
    try:
        with ctx.db.session() as s:
            rightsizing.loop(ctx, s)
    except OperationalError as exc:
        errors["loop"] = exc
    thread.join(20)
    assert not thread.is_alive()
    assert not errors, {who: str(exc).splitlines()[0] for who, exc in errors.items()}
    assert rightsizing_requests(ctx) == [FIRST, SECOND]


def test_a_refused_apply_keeps_the_decreases_the_run_opened_before_it(world):
    client, ctx, git, kube, validator, keys = world
    recos = two_recommendations(world)
    # The second namespace gets an open request after the sweep, so the loop's submit for it is refused: 409 change-pending.
    one = f"/api/v1/clusters/CRC/namespaces/{SECOND}"
    etag = client.get(one, headers=auth(keys, "ola", **OLA)).json()["etag"]
    held = client.patch(one, json={"labels": {"cmapi.net/cost-center": "cc-4411"}},
                        headers={**auth(keys, "ola", **OLA), "If-Match": etag})
    assert held.status_code == 202, held.text
    with ctx.db.session() as s:
        counts = rightsizing.loop(ctx, s)
    assert (counts["applied"], counts["failed"]) == (1, 1), counts
    assert rightsizing_requests(ctx) == [FIRST], "the run counted a decrease as applied, and its request is not recorded"
    with ctx.db.session() as s:
        assert s.get(RecommendationRow, recos[FIRST]).state == "applied"
        assert s.get(RecommendationRow, recos[SECOND]).state == "open"


def test_the_loop_commits_each_recommendation_while_its_job_stays_fenced(world, monkeypatch):
    """Through the worker: the first decrease is committed before the second's Git read, and the capacity_weekly row stays
    locked by the fence (jobs/capacity_weekly.py), so no other worker can claim the job (JobRepo.claim, SKIP LOCKED)."""
    two_recommendations(world)
    ctx = world[1]
    with ctx.db.session() as s:
        s.execute(text("update jobs set done_at = now() where done_at is null"))
        JobRepo(s).enqueue("capacity_weekly")
    real, seen = ctx.pipeline.read_folder, {}

    def read_folder(cluster_id, ns):
        if ns == SECOND:
            with ctx.db.session() as other:
                seen["claimable"] = other.execute(text(
                    "SELECT job_id FROM jobs WHERE kind = 'capacity_weekly' AND done_at IS NULL FOR UPDATE SKIP LOCKED")).all()
                seen["first"] = other.scalar(text(
                    "SELECT count(*) FROM change_requests WHERE reason = 'rightsizing' AND namespace = :n"), {"n": FIRST})
        return real(cluster_id, ns)

    monkeypatch.setattr(ctx.pipeline, "read_folder", read_folder)
    assert Worker(ctx, "w1").run_one()
    assert seen == {"claimable": [], "first": 1}, seen
    assert rightsizing_requests(ctx) == [FIRST, SECOND]


def test_a_refused_first_apply_leaves_the_later_recommendations_usable(world):
    """Session.rollback() expires every instance; the rows read before it load again, and the next decrease is opened."""
    client, ctx, git, kube, validator, keys = world
    recos = two_recommendations(world)
    one = f"/api/v1/clusters/CRC/namespaces/{FIRST}"
    etag = client.get(one, headers=auth(keys, "ola", **OLA)).json()["etag"]
    held = client.patch(one, json={"labels": {"cmapi.net/cost-center": "cc-4411"}},
                        headers={**auth(keys, "ola", **OLA), "If-Match": etag})
    assert held.status_code == 202, held.text
    with ctx.db.session() as s:
        counts = rightsizing.loop(ctx, s)
    assert (counts["applied"], counts["failed"]) == (1, 1), counts
    assert rightsizing_requests(ctx) == [SECOND]
    with ctx.db.session() as s:
        assert s.get(RecommendationRow, recos[FIRST]).state == "open"
        assert s.get(RecommendationRow, recos[SECOND]).state == "applied"
