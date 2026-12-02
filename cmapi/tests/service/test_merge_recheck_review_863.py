"""The review of #858's fix (PR #863): three ways a request with merge_started could still be failed, or kept from a cancel,
on evidence that was not a read of its own PR's end.

1. merge_recheck read the PR open, failed the request and then closed the PR. A merge that landed between the read and the
   close (the host's own merge still in progress, #838, or a person's) left main holding the change under a failed request:
   the lock released and the branch deleted, which is #858. The close now comes first, and a read after it decides.
2. Any request-bound job out of attempts queued merge_recheck, also a notification while the merge job still had attempts.
   The recheck then closed the PR under the merge job. Only the merge job, and the merge_recheck after it, queue one now.
3. merge_started was read from the request's whole history. After a :retry from failed the request has a new PR, and the
   earlier PR's mark refused its :cancel and sent a failure of its checks into merge_recheck. The mark is the open PR's now.

On StubGitHub over a real bare repository with the real worker loop, as test_merge_unconfirmed_858.py."""
from __future__ import annotations

import httpx

from cmapi.core.db.models import JobRow
from cmapi.core.db.repo import JobRepo, utcnow
from cmapi.jobs import HANDLERS
from cmapi.worker import Worker
from gitserver import main_files
from test_flow import OLA, auth
from test_git_layer import FOLDER, drive, layer  # noqa: F401  (layer is the real Git layer's fixture)
from test_merge_readback_834_836 import PLAN, merge_verified, notes
from test_merge_unconfirmed_858 import lock_held, pending, to_merge


def busy_host(w, monkeypatch) -> dict:
    """The merge PUT answers 502 with nothing merged while host["busy"] is set. host["puts"] counts the PUTs, and host["real"]
    is the client's own request, for a merge the host makes by itself."""
    host = {"busy": True, "puts": 0, "real": w.ctx.git._client.request}

    def request(method, path, **kw):
        if method == "PUT" and path.endswith("/merge"):
            host["puts"] += 1
            if host["busy"]:
                return httpx.Response(502, json={"message": "busy"})
        return host["real"](method, path, **kw)

    monkeypatch.setattr(w.ctx.git._client, "request", request)
    return host


def events(w, rid: str) -> list[str]:
    return [e for e, _ in notes(w, rid)]


def cancel(w, rid: str) -> httpx.Response:
    return w.client.post(f"/api/v1/requests/{rid}:cancel", headers=auth(w.keys, "ola", **OLA))


def test_a_merge_that_lands_after_the_recheck_read_the_pr_open_is_adopted(layer, monkeypatch):
    """Five PUTs answer 502 and merge nothing, so merge_recheck reads the PR. The host finishes a merge right after that read
    answers open. Before the fix the request was failed and the branch deleted while main held the change."""
    w = layer
    rid = to_merge(w, "argocd", monkeypatch)
    head = w.host.head(f"cmapi/CRC/{rid}")
    host = busy_host(w, monkeypatch)
    assert drive(w.ctx, limit=5) == ["merge"] * 5 and pending(w, "merge_recheck", rid) is not None
    with_busy_host, landed = w.ctx.git._client.request, []

    def request(method, path, **kw):
        answer = with_busy_host(method, path, **kw)
        if method == "GET" and path.endswith("/pulls/1") and not landed:
            merged = host["real"]("PUT", f"{path}/merge", json={"sha": head, "merge_method": "merge"})
            landed.append((answer.json()["state"], merged.status_code, merged.json().get("sha")))
        return answer

    monkeypatch.setattr(w.ctx.git._client, "request", request)
    drive(w.ctx)
    v = w.view(rid)
    assert landed == [("open", 200, w.host.merges[0])], "the read answered open, and then the host merged"
    assert PLAN in main_files(w.bare, FOLDER), "main holds the change"
    assert v["status"] == "merged" and lock_held(w, rid), notes(w, rid)
    assert "adopted" in merge_verified(w, rid) and v["mergeSha"] and w.host.merges[0].startswith(v["mergeSha"])
    assert "pr_failed" not in events(w, rid) and host["puts"] == 5, "no failure, and no sixth PUT by cmapi"


def test_a_pr_still_open_at_the_recheck_is_closed_before_the_read_that_fails_the_request(layer, monkeypatch):
    """Nothing merges: the request fails as before, on a read made after the close. The close is the only write."""
    w = layer
    rid = to_merge(w, "argocd", monkeypatch)
    host = busy_host(w, monkeypatch)
    drive(w.ctx, limit=5)
    before = len(w.host.requests)
    assert drive(w.ctx, limit=1) == ["merge_recheck"]
    calls = [(m, p.rsplit("/pulls/", 1)[-1]) for m, p in w.host.requests[before:] if "/pulls/" in p]
    assert calls == [("GET", "1"), ("PATCH", "1"), ("GET", "1")], calls
    assert w.view(rid)["status"] == "failed" and w.host.prs[1]["state"] == "closed" and not w.host.merges
    assert host["puts"] == 5 and "pr_closed" in events(w, rid)


def test_a_host_that_still_reports_the_pr_open_after_the_close_fails_nothing(layer, monkeypatch):
    """A close the host did not keep decides nothing: the attempt fails and is retried, the request waits in pr_open."""
    w = layer
    rid = to_merge(w, "argocd", monkeypatch)
    busy_host(w, monkeypatch)
    drive(w.ctx, limit=5)
    with_busy_host = w.ctx.git._client.request

    def request(method, path, **kw):
        if method == "PATCH" and path.endswith("/pulls/1"):
            return httpx.Response(200, json=with_busy_host("GET", path).json())      # answered, and not kept
        return with_busy_host(method, path, **kw)

    monkeypatch.setattr(w.ctx.git._client, "request", request)
    assert drive(w.ctx, limit=1) == ["merge_recheck"]
    assert w.view(rid)["status"] == "pr_open" and lock_held(w, rid) and pending(w, "merge_recheck", rid) is not None
    assert "open after closing it" in notes(w, rid)[-1][1], notes(w, rid)


def test_another_job_out_of_attempts_queues_no_recheck_while_the_merge_job_has_attempts(layer, monkeypatch):
    """The first PUT fails with nothing merged, so merge_started is written and the merge job has four attempts left. A
    notification of the same request then runs out of attempts. Before the fix that queued merge_recheck, which found the PR
    open and closed it: failed, though the host was healthy again and the merge job would have merged."""
    w = layer
    rid = to_merge(w, "argocd", monkeypatch)
    host = busy_host(w, monkeypatch)
    assert drive(w.ctx, limit=1) == ["merge"] and "merge_started" in events(w, rid)
    host["busy"] = False                                  # the host is healthy from here on

    def no_channel(ctx, s, job):
        raise RuntimeError("the channel is down")

    monkeypatch.setitem(HANDLERS, "channel_notify", no_channel)
    with w.ctx.db.session() as s:
        merge_job = s.query(JobRow).filter(JobRow.kind == "merge", JobRow.done_at.is_(None)).one()
        merge_job.run_after = utcnow().replace(year=utcnow().year + 1)            # backing off: not due
        JobRepo(s).enqueue("channel_notify", request_id=rid, cluster_id="CRC").attempts = 4
    assert Worker(w.ctx, "test-worker").run_one(), "the notification's fifth attempt"
    assert pending(w, "channel_notify", rid) is None
    assert "merge_unconfirmed" not in events(w, rid) and pending(w, "merge_recheck", rid) is None, notes(w, rid)
    assert w.view(rid)["status"] == "pr_open" and pending(w, "merge", rid) is not None
    with w.ctx.db.session() as s:
        s.query(JobRow).filter(JobRow.kind == "merge", JobRow.done_at.is_(None)).one().run_after = utcnow()
    drive(w.ctx)
    assert w.view(rid)["status"] == "merged" and len(w.host.merges) == 1 and host["puts"] == 2, notes(w, rid)
    assert w.host.prs[1]["merged"] and "pr_failed" not in events(w, rid)


def failed_then_retried(w, monkeypatch, upto: int) -> tuple[str, dict]:
    """A request whose first PR's merge was sent five times and never happened: failed after merge_recheck, then :retry, which
    opens PR #2. `upto` jobs of the retry are run: 2 leaves pr_checks queued, 3 the merge job."""
    rid = to_merge(w, "argocd", monkeypatch)
    host = busy_host(w, monkeypatch)
    drive(w.ctx, limit=12)
    assert w.view(rid)["status"] == "failed" and events(w, rid).count("merge_started") == 1, notes(w, rid)
    assert w.retry(rid).status_code == 200
    assert drive(w.ctx, limit=upto) == ["push_branch", "open_pr", "pr_checks"][:upto]
    v = w.view(rid)
    assert v["status"] == "pr_open" and v["pr"]["number"] == 2 and w.host.prs[2]["state"] == "open"
    return rid, host


def test_after_a_retry_the_earlier_prs_merge_started_does_not_refuse_a_cancel(layer, monkeypatch):
    """No merge of PR #2 was sent, so main cannot hold it: the cancel is accepted, as before any merge. Before the fix 409."""
    w = layer
    rid, host = failed_then_retried(w, monkeypatch, upto=3)
    answer = cancel(w, rid)
    assert answer.status_code == 200 and w.view(rid)["status"] == "cancelled", answer.json()
    drive(w.ctx)
    assert host["puts"] == 5 and not w.host.merges and w.host.prs[2]["state"] == "closed"


def test_after_a_retry_a_host_down_before_any_merge_of_the_new_pr_fails_the_request(layer, monkeypatch):
    """PR #2's checks cannot read the PR five times. Nothing of PR #2 was sent, so the request fails as a request with no
    merge_started does. Before the fix the earlier PR's mark made it merge_unconfirmed, with a merge_recheck queued."""
    w = layer
    rid, host = failed_then_retried(w, monkeypatch, upto=2)
    w.host.fail["pr_state"] = "always"
    assert drive(w.ctx, limit=5) == ["pr_checks"] * 5
    assert w.view(rid)["status"] == "failed", notes(w, rid)
    assert events(w, rid).count("merge_unconfirmed") == 1 and pending(w, "merge_recheck", rid) is None, notes(w, rid)
    assert host["puts"] == 5


def test_after_a_retry_the_new_prs_merge_writes_its_own_merge_started(layer, monkeypatch):
    """The scope is the open PR, not "never again": PR #2's merge is marked before its PUT, and from then on a cancel is refused
    and the request waits for a read, as for the first PR."""
    w = layer
    rid, host = failed_then_retried(w, monkeypatch, upto=3)
    assert drive(w.ctx, limit=1) == ["merge"] and host["puts"] == 6
    assert events(w, rid).count("merge_started") == 2, notes(w, rid)
    assert cancel(w, rid).status_code == 409
    host["busy"] = False
    drive(w.ctx)
    assert w.view(rid)["status"] == "merged" and w.host.prs[2]["merged"] and len(w.host.merges) == 1, notes(w, rid)


def test_worker_job_table_includes_merge_recheck():
    from pathlib import Path

    guide = Path(__file__).resolve().parents[3] / "docs" / "02-technical-design-v2.md"
    table = guide.read_text().split("| Job | Trigger | Does | Phase |", 1)[1].split("\n\n", 1)[0]
    assert any(line.startswith(r"| merge\_recheck |") for line in table.splitlines())
