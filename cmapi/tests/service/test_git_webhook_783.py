"""POST /api/v1/webhooks/git (#783), and story #19's second criterion: "Worker restart and duplicate webhook delivery do not
duplicate side effects".

The host is GitHub as the worker reads it (git.external_ci: the CI of the config repository's Actions), on the suite's fake Git
host. A delivery is posted as GitHub sends one: the raw JSON body, X-GitHub-Delivery, X-GitHub-Event and X-Hub-Signature-256, the
HMAC-SHA256 of those bytes with the webhook's secret (docs.github.com, "Validating webhook deliveries", read 2026-12-01).

The duplicate test fails on a receiver that does not record delivery IDs: a redelivery of the same ID, after the worker ran the
check and it went back to waiting, would move the check again and write a second request event."""
from __future__ import annotations

import base64
import dataclasses
import hashlib
import hmac
import json
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from queue import Queue

import pytest
import yaml
from sqlalchemy import func, select, text

from cmapi.core.db.models import JobRow, RequestEventRow, WebhookDeliveryRow
from cmapi.core.db.repo import JobRepo, RequestRepo, utcnow
from cmapi.core.lifecycle import Event as E
from cmapi.core.webhooks import DELIVERY_RETENTION, Delivery, receive, signature_matches
from cmapi.jobs import HANDLERS, RECURRING
from test_flow import NS, OLA, auth, run_jobs

SECRET = "test-webhook-secret"
URL = "/api/v1/webhooks/git"
CI = ("ci/kubeconform", "ci/kyverno")


def body_of(git, event: str, branch: str, action: str) -> bytes:
    repo = {"full_name": git.repository}
    if event == "pull_request":
        payload = {"action": action, "number": 1, "repository": repo,
                   "pull_request": {"number": 1, "head": {"ref": branch, "repo": repo}}}
    elif event == "workflow_run":
        payload = {"action": action, "repository": repo,
                   "workflow_run": {"event": "pull_request", "head_branch": branch, "head_repository": repo}}
    else:
        payload = {"zen": "Keep it logically awesome.", "hook_id": 1, "repository": repo}
    return json.dumps(payload).encode()


def post(client, body: bytes, event: str, delivery: str, secret: str = SECRET, signature: str | None = None):
    sig = signature if signature is not None else "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    headers = {"Content-Type": "application/json", "X-GitHub-Event": event, "X-GitHub-Delivery": delivery,
               "User-Agent": "GitHub-Hookshot/test"}
    if sig:
        headers["X-Hub-Signature-256"] = sig
    return client.post(URL, content=body, headers=headers)


def run_due(ctx, limit: int = 20) -> list[str]:
    """Run each job that is due, as the worker does, without moving a waiting job forward (test_flow.run_jobs does)."""
    ran = []
    for _ in range(limit):
        with ctx.db.session() as s:
            job = JobRepo(s).claim("test")
            if job is None:
                break
            kind, jid = job.kind, job.job_id
        with ctx.db.session() as s:
            job = s.get(JobRow, jid)
            HANDLERS[kind](ctx, s, job)
        ran.append(kind)
    return ran


def pr_checks_jobs(ctx, rid: str) -> list[JobRow]:
    with ctx.db.session() as s:
        rows = list(s.scalars(select(JobRow).where(JobRow.kind == "pr_checks", JobRow.request_id == rid).order_by(JobRow.job_id)))
        s.expunge_all()
        return rows


def events(ctx, rid: str, name: str | None = None) -> list[RequestEventRow]:
    with ctx.db.session() as s:
        q = select(RequestEventRow).where(RequestEventRow.request_id == rid).order_by(RequestEventRow.id)
        rows = [e for e in s.scalars(q) if name is None or e.event == name]
        s.expunge_all()
        return rows


def deliveries(ctx) -> int:
    with ctx.db.session() as s:
        return s.scalar(select(func.count()).select_from(WebhookDeliveryRow))


@pytest.fixture
def hooked(world, monkeypatch):
    """The world with the webhook's secret, GitHub's CI, and a poll interval long enough that a waiting check is still waiting
    when the test posts (the suite's integrations.yaml polls every second)."""
    client, ctx, git, kube, validator, keys = world
    monkeypatch.setattr(ctx.settings, "git_webhook_secret", SECRET)
    monkeypatch.setattr(ctx, "delivery", dataclasses.replace(ctx.delivery, poll_seconds=300, sync_timeout_seconds=3600))
    git.external_ci = True
    return world


def waiting_request(client, ctx, git, keys, namespace: str = "payments-dev") -> tuple[str, str]:
    """A request in pr_open whose PR check waits for the host's CI: (request ID, branch)."""
    r = client.post("/api/v1/clusters/CRC/namespaces", json={**NS, "namespace": namespace}, headers=auth(keys, "ola", **OLA))
    assert r.status_code == 202, r.text
    rid = r.json()["requestId"]
    assert run_due(ctx) == ["push_branch", "open_pr", "pr_checks"]
    view = client.get(f"/api/v1/requests/{rid}", headers=auth(keys, "ola", **OLA)).json()
    assert view["status"] == "pr_open", view["events"]
    [job] = pr_checks_jobs(ctx, rid)
    assert job.done_at is None and job.run_after > utcnow() + timedelta(seconds=200), "the check waits a poll interval"
    return rid, view["pr"]["branch"]


def status(client, keys, rid: str) -> str:
    return client.get(f"/api/v1/requests/{rid}", headers=auth(keys, "ola", **OLA)).json()["status"]


# ---------------------------------------------------------------- story #19, criterion 2: a duplicate delivery


def test_the_same_delivery_twice_makes_one_job_one_event_and_one_state_change(hooked):
    client, ctx, git, kube, validator, keys = hooked
    rid, branch = waiting_request(client, ctx, git, keys)

    # A workflow run completes; one of the two jobs is still pending. The check runs now, and waits again.
    run = body_of(git, "workflow_run", branch, "completed")
    first = post(client, run, "workflow_run", "d-1")
    assert first.status_code == 200 and first.json() == {
        "deliveryId": "d-1", "event": "workflow_run", "outcome": "queued", "requestId": rid,
        "reason": f"workflow_run completed: the PR check of {rid} runs now"}, first.text
    [job] = pr_checks_jobs(ctx, rid)
    assert job.run_after <= utcnow(), "the waiting check is due now"
    head = git.heads[branch]
    git.statuses.setdefault(head, {})[CI[0]] = "success"
    assert run_due(ctx) == ["pr_checks"]
    [job] = pr_checks_jobs(ctx, rid)
    assert job.done_at is None and job.run_after > utcnow() + timedelta(seconds=200), "waiting again for ci/kyverno"

    # The host sends the same delivery again (a redelivery keeps X-GitHub-Delivery): nothing moves.
    again = post(client, run, "workflow_run", "d-1")
    # The side effects first, so that a receiver which does not record IDs fails on what it did, not on its answer's word.
    [job_after] = pr_checks_jobs(ctx, rid)
    assert job_after.run_after == job.run_after, "a duplicate does not move the waiting check"
    assert len(events(ctx, rid, "git_webhook")) == 1, "a duplicate writes no request event"
    assert run_due(ctx) == [], "no job is due after a duplicate"
    assert again.status_code == 200 and again.json()["outcome"] == "duplicate" and again.json()["requestId"] == rid, again.text

    # The PR is closed on the host: one new delivery, then the same one twice more, before and after the worker runs.
    git.prs[1]["state"] = "closed"
    closed = body_of(git, "pull_request", branch, "closed")
    assert post(client, closed, "pull_request", "d-2").json()["outcome"] == "queued"
    assert post(client, closed, "pull_request", "d-2").json()["outcome"] == "duplicate"
    assert run_due(ctx) == ["pr_checks", "git_cleanup"]
    assert post(client, closed, "pull_request", "d-2").json()["outcome"] == "duplicate"

    assert len(pr_checks_jobs(ctx, rid)) == 1, "a delivery moves the request's one check; it never adds a job"
    assert [(e.event, e.note) for e in events(ctx, rid, "git_webhook")] == [
        ("git_webhook", "workflow_run completed from the Git host: the PR check runs now"),
        ("git_webhook", "pull_request closed from the Git host: the PR check runs now")], "one event per delivery ID"
    assert [e.event for e in events(ctx, rid, "pr_failed")] == ["pr_failed"], "one state change"
    assert status(client, keys, rid) == "failed"
    assert deliveries(ctx) == 2


def test_a_delivery_for_a_request_past_pr_open_does_not_move_it_back(hooked):
    client, ctx, git, kube, validator, keys = hooked
    rid, branch = waiting_request(client, ctx, git, keys)
    for context in CI:
        git.statuses.setdefault(git.heads[branch], {})[context] = "success"
    assert post(client, body_of(git, "workflow_run", branch, "completed"), "workflow_run", "ci-done").json()["outcome"] == "queued"
    run_jobs(ctx)
    assert status(client, keys, rid) == "synced", "the delivery took the request through its checks, the apply and the merge"
    before = [(e.event, e.status) for e in events(ctx, rid)]
    for n, (event, action) in enumerate((("pull_request", "closed"), ("workflow_run", "completed"), ("pull_request", "reopened"))):
        r = post(client, body_of(git, event, branch, action), event, f"late-{n}")
        assert r.status_code == 200 and r.json()["outcome"] == "ignored", r.text
        assert r.json()["reason"] == f"no request with an open pull request has the branch {branch}"
    assert run_due(ctx) == []
    assert status(client, keys, rid) == "synced"
    assert [(e.event, e.status) for e in events(ctx, rid)] == before, "no event, no state change"
    assert len(pr_checks_jobs(ctx, rid)) == 1


def test_cancellation_wins_before_the_receiver_matches_the_request(hooked):
    client, ctx, git, kube, validator, keys = hooked
    rid, branch = waiting_request(client, ctx, git, keys)
    original_due = pr_checks_jobs(ctx, rid)[0].run_after
    d = Delivery("github", "during-cancel", "pull_request", json.loads(body_of(git, "pull_request", branch, "closed")))
    receiver_pid = Queue()

    def deliver():
        with ctx.db.session() as session:
            receiver_pid.put(session.scalar(select(func.pg_backend_pid())))
            return receive(session, d, git.repository)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with ctx.db.session() as cancelling:
            repo = RequestRepo(cancelling)
            row = repo.get_for_update(rid)
            repo.move(row, E.CANCEL, row.requester_username, actor_is_requester=True)
            cancelling.flush()
            receipt = pool.submit(deliver)
            pid = receiver_pid.get(timeout=5)
            deadline = time.monotonic() + 5
            while not cancelling.scalar(text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"), {"pid": pid}):
                assert time.monotonic() < deadline, "receiver did not reach the in-flight cancellation"
                time.sleep(0.02)
        assert receipt.result(timeout=5).outcome == "ignored"
    assert pr_checks_jobs(ctx, rid)[0].run_after == original_due
    assert events(ctx, rid, "git_webhook") == []


def test_a_delivery_does_not_hurry_a_check_that_backs_off_after_an_error(hooked, monkeypatch):
    """A check that failed on a Git host outage waits its backoff, and each run spends one of the worker's five attempts. A
    delivery that moved it to now would spend them as fast as the host delivers, and fail a request (its pull request closed)
    that the backoff would have carried past the outage. The check that waits for CI has spent no attempt (pr_checks,
    _wait_for_ci), and that one alone is moved."""
    import cmapi.worker as worker_mod

    client, ctx, git, kube, validator, keys = hooked
    monkeypatch.setattr(worker_mod, "BACKOFF", (300, 300, 300, 300, 300))   # not due again while the test posts
    rid, branch = waiting_request(client, ctx, git, keys)
    run = body_of(git, "workflow_run", branch, "completed")
    assert post(client, run, "workflow_run", "backoff-0").json()["outcome"] == "queued", "the check that waits for CI is moved"
    git.down = True
    w = worker_mod.Worker(ctx, "w1", poll_seconds=0)
    assert w.run_one()
    [job] = pr_checks_jobs(ctx, rid)
    assert job.attempts == 1 and job.done_at is None and job.run_after > utcnow() + timedelta(seconds=200), "it backs off"
    answers = []
    for n in range(1, worker_mod.MAX_ATTEMPTS):
        answers.append(post(client, run, "workflow_run", f"backoff-{n}").json())
        w.run_one()                     # the worker, between two deliveries: nothing is due while the check backs off
    git.down = False
    assert status(client, keys, rid) == "pr_open", "the deliveries did not spend the attempts of a check that backs off"
    [after] = pr_checks_jobs(ctx, rid)
    assert (after.attempts, after.run_after, after.done_at) == (1, job.run_after, None)
    assert {a["outcome"] for a in answers} == {"ignored"}, answers
    assert all("retries after an error" in a["reason"] for a in answers), answers
    assert len(events(ctx, rid, "git_webhook")) == 1, "the one delivery that moved the waiting check"


def test_two_deliveries_of_one_id_at_the_same_moment_move_the_check_once(hooked):
    """The insert takes the delivery's key in the transaction that moves the check: the second transaction waits on the first's
    uncommitted row, then finds it."""
    client, ctx, git, kube, validator, keys = hooked
    rid, branch = waiting_request(client, ctx, git, keys)
    d = Delivery("github", "d-same", "workflow_run", json.loads(body_of(git, "workflow_run", branch, "completed")))
    second: list = []
    with ctx.db.session() as s1:
        assert receive(s1, d, git.repository).outcome == "queued"
        t = threading.Thread(target=lambda: second.append(_receive_in_own_session(ctx, d, git.repository)))
        t.start()
        time.sleep(0.5)
        assert t.is_alive() and not second, "the second insert waits for the first transaction"
    t.join(10)
    assert [r.outcome for r in second] == ["duplicate"]
    assert len(events(ctx, rid, "git_webhook")) == 1 and deliveries(ctx) == 1


def _receive_in_own_session(ctx, d, repository):
    with ctx.db.session() as s:
        return receive(s, d, repository)


# ---------------------------------------------------------------- the signature, the secret and the events


def test_githubs_own_test_vector_verifies():
    """docs.github.com, "Validating webhook deliveries" (read 2026-12-01): secret "It's a Secret to Everybody", payload
    "Hello, World!", signature 757107ea...e17."""
    sig = "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"
    assert signature_matches("It's a Secret to Everybody", b"Hello, World!", sig)
    assert not signature_matches("It's a Secret to Everybody", b"Hello, World!!", sig)
    assert not signature_matches("It's a Secret to Everybody", b"Hello, World!", sig.replace("sha256=", "sha1="))
    assert not signature_matches("It's a Secret to Everybody", b"Hello, World!", "sha256=é" + sig[8:])
    assert not signature_matches("It's a Secret to Everybody", b"Hello, World!", None)


@pytest.mark.parametrize("signature", ["", "sha256=" + "0" * 64, "WRONG_SECRET", "TAMPERED"])
def test_a_missing_or_wrong_signature_is_403_and_records_nothing(hooked, signature):
    client, ctx, git, kube, validator, keys = hooked
    rid, branch = waiting_request(client, ctx, git, keys)
    run = body_of(git, "workflow_run", branch, "completed")
    if signature == "WRONG_SECRET":
        r = post(client, run, "workflow_run", "d-bad", secret="another-secret")
    elif signature == "TAMPERED":
        sig = "sha256=" + hmac.new(SECRET.encode(), run, hashlib.sha256).hexdigest()
        r = post(client, run.replace(b"completed", b"requested"), "workflow_run", "d-bad", signature=sig)
    else:
        r = post(client, run, "workflow_run", "d-bad", signature=signature)
    assert r.status_code == 403 and r.headers["content-type"] == "application/problem+json", r.text
    assert r.json()["code"] == "webhook-signature-invalid" and "www-authenticate" not in r.headers
    assert deliveries(ctx) == 0 and events(ctx, rid, "git_webhook") == []
    [job] = pr_checks_jobs(ctx, rid)
    assert job.run_after > utcnow() + timedelta(seconds=200), "a refused delivery moves nothing"
    # The same ID with a good signature is then received: a refusal recorded no ID.
    assert post(client, run, "workflow_run", "d-bad").json()["outcome"] == "queued"


def test_with_no_secret_the_receiver_is_off(world):
    client, ctx, git, kube, validator, keys = world
    assert ctx.settings.git_webhook_secret == ""
    r = post(client, body_of(git, "ping", "", ""), "ping", "d-off")
    assert r.status_code == 404 and r.json()["code"] == "webhook-not-configured", r.text
    assert deliveries(ctx) == 0


def test_a_delivery_needs_its_id_and_event_and_a_json_object(hooked):
    client, ctx, git, kube, validator, keys = hooked
    body = body_of(git, "ping", "", "")
    sig = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    no_id = client.post(URL, content=body, headers={"X-GitHub-Event": "ping", "X-Hub-Signature-256": sig})
    assert no_id.status_code == 400 and no_id.json()["code"] == "bad-request" and "X-GitHub-Delivery" in no_id.json()["detail"]
    no_event = client.post(URL, content=body, headers={"X-GitHub-Delivery": "d-1", "X-Hub-Signature-256": sig})
    assert no_event.status_code == 400 and "X-GitHub-Event" in no_event.json()["detail"]
    too_long = client.post(URL, content=body, headers={"X-GitHub-Delivery": "x" * 101, "X-GitHub-Event": "ping",
                                                       "X-Hub-Signature-256": sig})
    assert too_long.status_code == 400
    form = b"payload=%7B%7D"
    r = post(client, form, "ping", "d-form")
    assert r.status_code == 422 and r.json()["code"] == "validation-failed" and "application/json" in r.json()["detail"], r.text
    # Nested past the JSON parser's limit: json.loads raises RecursionError, which is not a ValueError, and it was a 500.
    deep = post(client, b"[" * 100_000 + b"]" * 100_000, "ping", "d-deep")
    assert deep.status_code == 422 and deep.json()["code"] == "validation-failed", deep.text
    assert deliveries(ctx) == 0


def test_a_delivery_over_the_body_limit_is_413_and_its_signature_is_never_computed(hooked, monkeypatch):
    """The receiver is inside the limit of every route (core/bodylimit.py, 1 MiB by default), so the HMAC is over at most that
    many bytes. GitHub's own cap is higher, "Payloads are capped at 25 MB" (docs.github.com, "Webhook events and payloads", read
    2026-12-01): a delivery between the two is refused, and the worker's poll reads the pull request instead."""
    import cmapi.routers.webhooks as route

    client, ctx, git, kube, validator, keys = hooked
    verified = []
    monkeypatch.setitem(route.RECEIVERS, ctx.settings.git_provider, lambda *a: verified.append(a))
    body = json.dumps({"zen": "x" * ctx.cfg.max_request_body_bytes}).encode()
    r = post(client, body, "ping", "d-large")
    assert r.status_code == 413 and r.json()["code"] == "content-too-large", r.text
    assert verified == [] and deliveries(ctx) == 0


def test_an_event_cmapi_does_not_read_is_200_and_moves_nothing(hooked):
    client, ctx, git, kube, validator, keys = hooked
    rid, branch = waiting_request(client, ctx, git, keys)
    other = json.loads(body_of(git, "workflow_run", branch, "completed"))
    other["repository"] = other["workflow_run"]["head_repository"] = {"full_name": "someone/else"}
    fork = json.loads(body_of(git, "pull_request", branch, "synchronize"))
    fork["pull_request"]["head"]["repo"] = {"full_name": "someone/fork"}
    push_run = json.loads(body_of(git, "workflow_run", branch, "completed"))
    push_run["workflow_run"]["event"] = "push"
    cases = [("ping", body_of(git, "ping", "", ""), "cmapi does not read ping events"),
             ("check_run", body_of(git, "check_run", branch, "completed"), "cmapi does not read check_run events"),
             ("pull_request", body_of(git, "pull_request", branch, "labeled"),
              "pull_request labeled does not change what the PR check reads"),
             ("workflow_run", body_of(git, "workflow_run", branch, "in_progress"), None),
             ("workflow_run", json.dumps(push_run).encode(), None),
             ("workflow_run", json.dumps(other).encode(), f"the delivery is about someone/else, not {git.repository}"),
             ("pull_request", json.dumps(fork).encode(), "the pull request's head is in another repository"),
             # A signed payload of another shape is read as one about nothing, never a 500.
             ("pull_request", json.dumps({"action": "closed", "repository": {"full_name": git.repository},
                                          "pull_request": "not an object"}).encode(),
              "the pull request's head is in another repository"),
             ("workflow_run", body_of(git, "workflow_run", "cmapi/CRC/req-20991231-9999", "completed"),
              "no request with an open pull request has the branch cmapi/CRC/req-20991231-9999")]
    for n, (event, body, reason) in enumerate(cases):
        r = post(client, body, event, f"ignored-{n}")
        assert r.status_code == 200 and r.json()["outcome"] == "ignored", r.text
        if reason:
            assert r.json()["reason"] == reason
    assert run_due(ctx) == [] and events(ctx, rid, "git_webhook") == []
    [job] = pr_checks_jobs(ctx, rid)
    assert job.run_after > utcnow() + timedelta(seconds=200)
    assert deliveries(ctx) == len(cases), "each verified delivery is recorded once, read or not"
    assert post(client, body_of(git, "ping", "", ""), "ping", "ignored-0").json()["outcome"] == "duplicate"


@pytest.mark.parametrize("bad", ["\x00", "\ud800"], ids=["U+0000", "a lone surrogate"])
def test_signed_text_that_postgresql_cannot_store_is_ignored_and_never_a_500(hooked, bad):
    """PostgreSQL stores neither U+0000 nor a surrogate code point (#653, #353), and the receipt is UTF-8. The members that the
    receiver reads go into a query, the delivery's reason and the request event: one that holds such text is read as absent."""
    client, ctx, git, kube, validator, keys = hooked
    rid, branch = waiting_request(client, ctx, git, keys)
    repo = {"full_name": git.repository}
    cases = [{"action": "closed" + bad, "repository": repo, "pull_request": {"head": {"ref": branch, "repo": repo}}},
             {"action": "closed", "repository": {"full_name": git.repository + bad}},
             {"action": "closed", "repository": repo, "pull_request": {"head": {"ref": branch + bad, "repo": repo}}},
             {"action": "closed", "repository": repo,
              "pull_request": {"head": {"ref": branch, "repo": {"full_name": "a/b" + bad}}}},
             {"action": "completed", "repository": repo, "workflow_run": {"event": "push" + bad}},
             {"action": "completed", "repository": repo,
              "workflow_run": {"event": "pull_request", "head_branch": branch + bad, "head_repository": repo}}]
    for n, payload in enumerate(cases):
        event = "workflow_run" if "workflow_run" in payload else "pull_request"
        r = post(client, json.dumps(payload).encode(), event, f"bad-text-{n}")
        assert r.status_code == 200 and r.json()["outcome"] == "ignored", (n, r.status_code, r.text)
    assert deliveries(ctx) == len(cases) and events(ctx, rid, "git_webhook") == []
    [job] = pr_checks_jobs(ctx, rid)
    assert job.run_after > utcnow() + timedelta(seconds=200)
    # Such text in a member that the receiver does not read changes nothing: the delivery is read as any other.
    unread = {"action": "completed", "repository": repo, "sender": {"login": "x" + bad},
              "workflow_run": {"event": "pull_request", "head_branch": branch, "head_repository": repo, "name": bad}}
    assert post(client, json.dumps(unread).encode(), "workflow_run", "bad-text-unread").json()["outcome"] == "queued"


def test_the_webhook_takes_no_token_and_is_documented_as_such(hooked):
    client, ctx, git, kube, validator, keys = hooked
    op = client.get("/openapi.json").json()["paths"][URL]["post"]
    assert "security" not in op and op.get("x-cmapi-permission") is None and "x-cmapi-rate-limit" not in op
    assert {"403", "404", "400", "422", "413"} <= set(op["responses"]), sorted(op["responses"])
    assert set(op["responses"]["403"]["content"]["application/problem+json"]["examples"]) == {"webhook-signature-invalid"}
    # A token is not what it reads: a signed delivery with a bearer token is still judged by its signature alone.
    r = client.post(URL, content=b"{}", headers={**auth(keys, "ola", **OLA), "X-GitHub-Delivery": "d", "X-GitHub-Event": "ping"})
    assert r.status_code == 403


# ---------------------------------------------------------------- retention


def test_webhook_prune_deletes_the_ids_past_their_retention(world):
    client, ctx, git, kube, validator, keys = world
    old, recent = utcnow() - DELIVERY_RETENTION - timedelta(minutes=1), utcnow() - DELIVERY_RETENTION + timedelta(hours=1)
    with ctx.db.session() as s:
        for delivery_id, at in (("old", old), ("recent", recent)):
            s.add(WebhookDeliveryRow(provider="github", delivery_id=delivery_id, event="ping", received_at=at, outcome="ignored",
                                     reason=""))
        first = JobRepo(s).enqueue("webhook_prune").job_id
    assert RECURRING["webhook_prune"] == 86_400
    assert run_due(ctx) == ["webhook_prune"]
    with ctx.db.session() as s:
        assert set(s.scalars(select(WebhookDeliveryRow.delivery_id))) == {"recent"}
        nxt = JobRepo(s).pending("webhook_prune")
        assert nxt is not None and nxt.job_id != first and nxt.run_after > utcnow() + timedelta(hours=23)
    assert DELIVERY_RETENTION >= timedelta(days=3), "GitHub redelivers deliveries of the past 3 days"



# ---------------------------------------------------------------- the secret, as the deployments mount it

REPO = Path(__file__).resolve().parents[3]
HOOK_ENV = {"name": "CMAPI_GIT_WEBHOOK_SECRET",
            "valueFrom": {"secretKeyRef": {"name": "cmapi-git-webhook", "key": "secret", "optional": True}}}


def _env(doc: dict, container: str) -> list[dict]:
    return next(c for c in doc["spec"]["template"]["spec"]["containers"] if c["name"] == container).get("env", [])


def _helm(tmp_path: Path, *sets: str) -> list[dict]:
    """`helm template` against CRC's values, as test_body_limit_683.py renders it."""
    (tmp_path / "ca.crt").write_text("-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n")
    args = ["helm", "template", "cmapi", str(REPO / "deploy/helm/cmapi"), "-n", "cmapi", "-f",
            str(REPO / "deploy/environments/crc.yaml"), "--set", "cmapi.digest=sha256:" + "a" * 64,
            "--set", "cmapi_portal.digest=sha256:" + "b" * 64, "--set-file", f"trustedCA.certificates={tmp_path / 'ca.crt'}"]
    for s in sets:
        args += ["--set", s]
    r = subprocess.run(args, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return [d for d in yaml.safe_load_all(r.stdout) if d]


def test_the_plain_manifests_give_the_secret_to_the_api_alone_and_optional():
    docs = list(yaml.safe_load_all((REPO / "deploy/manifests/components/cmapi/30-worker.yaml").read_text()))
    worker = next(d for d in docs if d and d["kind"] == "Deployment")
    api = next(d for d in yaml.safe_load_all((REPO / "deploy/manifests/components/cmapi/20-api.yaml").read_text())
               if d and d["kind"] == "Deployment")
    assert HOOK_ENV in _env(api, "api"), "the receiver is in the API"
    assert not any(e["name"] == "CMAPI_GIT_WEBHOOK_SECRET" for e in _env(worker, "worker")), "the worker never needs it"


def test_the_chart_mounts_the_secret_optional_and_writes_it_only_when_asked(tmp_path):
    off = _helm(tmp_path)
    api = next(d for d in off if d["kind"] == "Deployment" and d["metadata"]["name"] == "cmapi-api")
    worker = next(d for d in off if d["kind"] == "Deployment" and d["metadata"]["name"] == "cmapi-worker")
    assert HOOK_ENV in _env(api, "api")
    assert not any(e["name"] == "CMAPI_GIT_WEBHOOK_SECRET" for e in _env(worker, "worker"))
    assert not any(d["kind"] == "Secret" and d["metadata"]["name"] == "cmapi-git-webhook" for d in off)
    [secret] = [d for d in _helm(tmp_path, "git.webhook.generate=true")
                if d["kind"] == "Secret" and d["metadata"]["name"] == "cmapi-git-webhook"]
    assert secret["metadata"]["annotations"]["helm.sh/resource-policy"] == "keep", "an uninstall keeps what the host holds"
    assert len(base64.b64decode(secret["data"]["secret"])) == 48


def test_pull_request_delivery_hastens_a_waiting_merge_recheck(hooked):
    client, ctx, git, kube, validator, keys = hooked
    rid, branch = waiting_request(client, ctx, git, keys)
    with ctx.db.session() as s:
        jobs = JobRepo(s)
        jobs.done(jobs.pending("pr_checks", rid))
        jid = jobs.enqueue("merge_recheck", request_id=rid, delay=405).job_id
    body = body_of(git, "pull_request", branch, "closed")
    assert post(client, body, "pull_request", "merge-read").json()["outcome"] == "queued"
    with ctx.db.session() as s:
        assert s.get(JobRow, jid).run_after <= utcnow()
    assert "merge recheck" in events(ctx, rid, "git_webhook")[0].note
    assert post(client, body, "pull_request", "merge-read").json()["outcome"] == "duplicate"
