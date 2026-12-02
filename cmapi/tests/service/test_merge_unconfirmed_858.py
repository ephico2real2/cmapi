"""#858: a merge the host made, whose answer was lost and whose PR no read could reach, never releases the lock.

The merge job PUTs the merge; the host merges and the reply is lost; every read of the PR then fails until the job's five
attempts run out (an outage that starts during the merge and outlasts the job). Before the fix the worker ended the request
as for any job out of attempts: in argocd mode, before any apply, failed, the lock released and the branch deleted while main
held the change, and a :retry then found main ahead of the plan (superseded). A :cancel in the same window did the same.

The fix: before an apply, merge_started commits before the PUT. From then on the request is never cancelled, and when the
attempts run out it stays pr_open, its lock and branch kept, and merge_recheck reads the PR after RECHECK_SECONDS; the
read adopts the merge. After an apply the request is merge_failed, as before, and :retry adopts it. Reviewer 2's probe f3 of
PR #844 (review-844/r2-probes), as tests, on StubGitHub over a real bare repository with the real worker loop. The decision
and its sources: docs/reviews/2026-12-02-issue-858/README.md."""
from __future__ import annotations

import httpx
import pytest

from cmapi.core.db.models import JobRow
from cmapi.core.lifecycle import State, holds_lock
from cmapi.jobs import HANDLERS
from gitserver import main_files
from test_flow import OLA, auth
from test_git_layer import FOLDER, argocd, drive, layer  # noqa: F401  (layer is the real Git layer's fixture)
from test_merge_readback_834_836 import PLAN, merge_verified, notes


def lost_merge(w, monkeypatch, on: int, read: str) -> list[str]:
    """The merge PUTs: those before attempt `on` fail with nothing merged and their read back answers; attempt `on` merges on
    the host and its reply is lost, and from then on the PR reads fail as `read` says ("once", or "always" until the test
    clears it). Returns the PUTs made."""
    calls, real = [], w.ctx.git._client.request

    def request(method, path, **kw):
        if method == "PUT" and path.endswith("/merge"):
            calls.append(path)
            if len(calls) < on:
                return httpx.Response(502, json={"message": "busy"})
            if len(calls) == on:
                assert real(method, path, **kw).status_code == 200
                w.host.fail["pr_state"] = read
                return httpx.Response(502, json={"message": "lost reply"})
        return real(method, path, **kw)

    monkeypatch.setattr(w.ctx.git._client, "request", request)
    return calls


def to_merge(w, mode: str, monkeypatch) -> str:
    """A request whose next job is its merge: pr_open in argocd mode, applied in apply mode."""
    if mode == "argocd":
        argocd(w)
        no_argocd(monkeypatch)
    rid = w.create()
    ran = drive(w.ctx, limit=3 if mode == "argocd" else 4)
    assert ran[-1] == ("pr_checks" if mode == "argocd" else "apply"), ran
    assert w.view(rid)["status"] == ("pr_open" if mode == "argocd" else "applied")
    return rid


def lock_held(w, rid: str) -> bool:
    """The namespace's lock is the request's state (core/lifecycle.py, _LOCK; the partial unique index of migration 0005). A
    second request cannot show it here: main holds the plan, so the plan of a new one already differs."""
    return holds_lock(State(w.view(rid)["status"]))


def no_argocd(monkeypatch) -> None:
    """Argo CD is not in this world: watch_sync, which waits on it after a merge in argocd mode, ends at once."""
    monkeypatch.setitem(HANDLERS, "watch_sync", lambda ctx, s, job: None)


def pending(w, kind: str, rid: str) -> JobRow | None:
    with w.ctx.db.session() as s:
        job = s.query(JobRow).filter(JobRow.kind == kind, JobRow.request_id == rid, JobRow.done_at.is_(None)).one_or_none()
        if job is not None:
            s.expunge(job)
        return job


@pytest.mark.parametrize("mode", ["apply", "argocd"])
@pytest.mark.parametrize("on", [5, 1])
def test_a_merge_whose_reads_fail_past_the_last_attempt_keeps_the_lock_and_the_branch_and_a_later_read_adopts_it(
        layer, monkeypatch, mode, on):
    """Reviewer 2's f3, (5, always) and (1, always). Before the fix, argocd: failed, the branch deleted, the lock released."""
    w = layer
    rid = to_merge(w, mode, monkeypatch)
    head = w.view(rid)["pr"]["head"]
    calls = lost_merge(w, monkeypatch, on, "always")
    drive(w.ctx, limit=12)
    v = w.view(rid)
    assert len(w.host.merges) == 1 and PLAN in main_files(w.bare, FOLDER), "the host merged: main holds the change"
    assert len(calls) == on, "no PUT after the one that merged: every later attempt failed at its first read"
    assert v["status"] == ("merge_failed" if mode == "apply" else "pr_open"), notes(w, rid)
    assert w.host.head(f"cmapi/CRC/{rid}").startswith(head), "the branch is kept"
    assert w.host.prs[1]["merged"] and lock_held(w, rid), "the lock is held while main holds the change"
    cancel = w.client.post(f"/api/v1/requests/{rid}:cancel", headers=auth(w.keys, "ola", **OLA))
    assert cancel.status_code == 409, "never cancelled while the merge may have happened"
    if mode == "argocd":
        events = [e for e, _ in notes(w, rid)]
        assert "merge_started" in events and "merge_unconfirmed" in events and "pr_failed" not in events, events
        recheck = pending(w, "merge_recheck", rid)
        assert recheck is not None and (recheck.payload or {}).get("head", "").startswith(head), "a merge_recheck reads the PR"
        assert pending(w, "merge", rid) is None and pending(w, "git_cleanup", rid) is None, "no merge, no cleanup: only a read"
        from cmapi.worker import RECHECK_SECONDS       # imported here, so the file also runs on the code before the fix
        assert any(e == "merge_unconfirmed" and f"read again in {RECHECK_SECONDS} s" in n for e, n in notes(w, rid))

    w.host.fail.pop("pr_state", None)                    # the host answers again
    if mode == "apply":
        assert w.retry(rid).status_code == 200            # merge_failed: :retry merges, and its first read adopts
    drive(w.ctx)
    v = w.view(rid)
    assert len(w.host.merges) == 1 and len(calls) == on, "the read adopted the merge: no second PUT"
    assert "adopted" in merge_verified(w, rid), notes(w, rid)
    assert v["mergeSha"] and w.host.merges[0].startswith(v["mergeSha"])
    # argocd mode then waits on Argo CD, which this world does not run; apply mode confirmed the cluster before the merge.
    assert v["status"] == ("synced" if mode == "apply" else "merged"), notes(w, rid)
    assert lock_held(w, rid) == (mode == "argocd"), "argocd: merged holds the lock until the sync is read"


@pytest.mark.parametrize("mode", ["apply", "argocd"])
def test_a_read_back_that_fails_only_on_the_last_attempt_is_settled_by_the_next_read(layer, monkeypatch, mode):
    """Reviewer 2's f3, (5, once): the last attempt merges, its reply is lost, and its read back fails once. Before the fix,
    argocd: failed and the branch deleted. In argocd mode the next read needs no :retry."""
    w = layer
    rid = to_merge(w, mode, monkeypatch)
    lost_merge(w, monkeypatch, 5, "once")
    drive(w.ctx, limit=12)
    if mode == "apply":
        assert w.view(rid)["status"] == "merge_failed", notes(w, rid)
        assert w.retry(rid).status_code == 200
        drive(w.ctx)
    v = w.view(rid)
    assert v["status"] == ("synced" if mode == "apply" else "merged"), notes(w, rid)
    assert "adopted" in merge_verified(w, rid) and len(w.host.merges) == 1 and len(w.host.prs) == 1
    assert "pr_failed" not in [e for e, _ in notes(w, rid)]


def test_a_merge_that_never_happened_fails_the_request_once_a_read_finds_the_pr_open(layer, monkeypatch):
    """The merge PUT fails five times with nothing merged, as a host answering "Merge already in progress" for good would
    (#838). The read after the last attempt finds the PR open: nothing merged, so the request fails as before, with the
    reason on the PR, after one read and no sixth PUT."""
    w = layer
    rid = to_merge(w, "argocd", monkeypatch)
    calls = lost_merge(w, monkeypatch, 6, "always")    # never reached: no attempt merges
    ran = drive(w.ctx, limit=12)
    assert ran.count("merge") == 5 and ran.count("merge_recheck") == 1, ran
    assert len(calls) == 5 and not w.host.merges
    v = w.view(rid)
    events = [e for e, _ in notes(w, rid)]
    assert v["status"] == "failed" and "merge_unconfirmed" in events and "pr_closed" in events, notes(w, rid)
    assert w.host.prs[1]["state"] == "closed" and not w.host.head(f"cmapi/CRC/{rid}"), "closed, and the branch deleted"


def test_a_cancel_after_a_merge_whose_answer_was_lost_is_refused(layer, monkeypatch):
    """The same window, reached by a person: the attempt that merged rolled back, so the request still reads pr_open. Before
    the fix the cancel was accepted, and its cleanup deleted the branch of a merged PR, the lock released."""
    w = layer
    rid = to_merge(w, "argocd", monkeypatch)
    lost_merge(w, monkeypatch, 1, "always")
    assert drive(w.ctx, limit=1) == ["merge"]
    assert w.view(rid)["status"] == "pr_open" and w.host.prs[1]["merged"]
    cancel = w.client.post(f"/api/v1/requests/{rid}:cancel", headers=auth(w.keys, "ola", **OLA))
    assert cancel.status_code == 409 and "merge was sent" in cancel.json()["detail"], cancel.json()
    assert w.view(rid)["status"] == "pr_open" and w.host.head(f"cmapi/CRC/{rid}") and lock_held(w, rid)


def test_a_host_down_before_any_merge_was_sent_still_fails_the_request(layer, monkeypatch):
    """What stays: with no merge sent, nothing can be on main, so five failed reads of the PR end the request as before."""
    w = layer
    rid = to_merge(w, "argocd", monkeypatch)
    w.host.fail["pr_state"] = "always"
    drive(w.ctx, limit=6)
    v = w.view(rid)
    assert v["status"] == "failed" and not w.host.merges, notes(w, rid)
    assert "merge_started" not in [e for e, _ in notes(w, rid)]


def test_a_cancel_before_the_merge_job_runs_still_cancels(layer, monkeypatch):
    """What stays: a request whose merge was never sent is cancelled as before."""
    w = layer
    rid = to_merge(w, "argocd", monkeypatch)
    cancel = w.client.post(f"/api/v1/requests/{rid}:cancel", headers=auth(w.keys, "ola", **OLA))
    assert cancel.status_code == 200 and w.view(rid)["status"] == "cancelled"
    drive(w.ctx)
    assert not w.host.merges, "the merge job saw the cancel and merged nothing"


def test_the_merge_job_marks_one_merge_started_per_head(layer, monkeypatch):
    """Five attempts at the same head write merge_started once: the timeline names the merge, not each retry."""
    w = layer
    rid = to_merge(w, "argocd", monkeypatch)
    lost_merge(w, monkeypatch, 5, "once")
    drive(w.ctx, limit=12)
    assert [e for e, _ in notes(w, rid)].count("merge_started") == 1


def test_the_recheck_waits_for_the_longest_step_of_the_backoff():
    from cmapi.worker import BACKOFF, RECHECK_SECONDS
    assert RECHECK_SECONDS == BACKOFF[-1] == max(BACKOFF)
