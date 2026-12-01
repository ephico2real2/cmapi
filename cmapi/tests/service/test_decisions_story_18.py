"""Story #18, "Approval decisions and protected Git delivery": the two criteria that had no test.

1. "request audit records the decision": each :approve and :reject that takes effect writes one audit event. The event holds who
   decided (sub, username, client), when, what (the action and the comment) and on which request, which gives the environment.
   Each decision also leaves its approvals row, with the approving group it counted or was decided for (#780). A refused
   decision writes nothing, and a reject is refused as an approve is (#779).
2. "Only approved requests create bot PRs": a request that is pending or rejected gets no request branch and no PR, even when
   a push_branch or open_pr job for it is queued by hand. Each job reads the request's state first (jobs/push_branch.py,
   jobs/open_pr.py). An approved request, the control, gets exactly one PR."""
from __future__ import annotations

from sqlalchemy import select, text

from cmapi.core.authz import RolePolicy
from cmapi.core.db.models import ApprovalRow, AuditEventRow, ChangeRequestRow, JobRow, RequestEventRow
from cmapi.core.db.repo import JobRepo, RequestRepo
from cmapi.core.git.workspace import request_branch
from cmapi.jobs.delivery import branch_request
from test_flow import AMY, NS, OLA, OPAL, auth, run_jobs

BIG = {**NS, "namespace": "payments-batch", "tier": "large"}       # dev create: 1 from approver-platform (approval-rules.yaml)
PLATFORM = "/cmapi/app-cmapi-rbac-approver-platform"


def pending(client, keys, namespace: str) -> str:
    r = client.post("/api/v1/clusters/CRC/namespaces", json={**BIG, "namespace": namespace}, headers=auth(keys, "ola", **OLA))
    assert r.status_code == 202 and r.json()["status"] == "pending_approval", r.text
    return r.json()["requestId"]


def db_clock(ctx):
    with ctx.db.session() as s:
        return s.execute(text("SELECT clock_timestamp()")).scalar_one()


def stored_rows(ctx, model):
    table = model.__table__
    with ctx.db.session() as s:
        return s.execute(select(table).order_by(*table.primary_key.columns)).all()


def decision_state(ctx):
    # A refusal must leave the request, both histories, the ledger and the queue as they were.
    return {model.__tablename__: stored_rows(ctx, model) for model in
            (ChangeRequestRow, RequestEventRow, ApprovalRow, AuditEventRow, JobRow)}


def next_audit_event(ctx, previous):
    current = stored_rows(ctx, AuditEventRow)
    assert len(current) == len(previous) + 1
    assert current[:-1] == previous
    return current[-1]


def status(client, keys, rid: str) -> str:
    return client.get(f"/api/v1/requests/{rid}", headers=auth(keys, "ola", **OLA)).json()["status"]


def test_each_decision_is_an_audit_event_with_who_when_and_what(world):
    client, ctx, git, kube, validator, keys = world
    approved, rejected = pending(client, keys, "payments-batch"), pending(client, keys, "payments-batch-2")

    # Refused decisions first: none of them may leave an audit event or change the request.
    initial = decision_state(ctx)
    no_role = client.post(f"/api/v1/requests/{approved}:approve", json={}, headers=auth(keys, "ola", **OLA))
    not_eligible = client.post(f"/api/v1/requests/{approved}:approve", json={}, headers=auth(keys, "opal", **OPAL))
    # #779: Opal holds requests:reject in dev and is in no approving group of the request, so she cannot veto it either.
    not_eligible_reject = client.post(f"/api/v1/requests/{rejected}:reject", json={"comment": "not my group"},
                                      headers=auth(keys, "opal", **OPAL))
    no_comment = client.post(f"/api/v1/requests/{rejected}:reject", json={"comment": " "}, headers=auth(keys, "amy", **AMY))
    stock = ctx.cfg.roles
    ctx.cfg.roles = RolePolicy({"roles": {"appr-rnd": {"inherits": ["cmapi-approver"], "environments": ["rnd"]}}}, {"rnd", "dev"})
    try:
        rnd = auth(keys, "rae", roles=["appr-rnd"], groups=[PLATFORM])
        other_env = [client.post(f"/api/v1/requests/{approved}:approve", json={}, headers=rnd),
                     client.post(f"/api/v1/requests/{rejected}:reject", json={"comment": "x"}, headers=rnd)]
    finally:
        ctx.cfg.roles = stock
    assert (no_role.status_code, not_eligible.status_code, not_eligible.json()["code"]) == (403, 403, "not-eligible"), \
        (no_role.text, not_eligible.text)
    assert (not_eligible_reject.status_code, not_eligible_reject.json()["code"]) == (403, "not-eligible"), not_eligible_reject.text
    assert no_comment.status_code == 422, no_comment.text
    assert [(r.status_code, r.json()["code"]) for r in other_env] == [(403, "environment-forbidden")] * 2, [r.text for r in other_env]
    assert decision_state(ctx) == initial
    assert (status(client, keys, approved), status(client, keys, rejected)) == ("pending_approval", "pending_approval")

    # The approval: one audit event, inside the call's time, and the approvals row with the group it counted for.
    before = db_clock(ctx)
    r = client.post(f"/api/v1/requests/{approved}:approve", json={"comment": "sizing reviewed"}, headers=auth(keys, "amy", **AMY))
    after = db_clock(ctx)
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    a = next_audit_event(ctx, initial["audit_events"])
    assert (a.actor_sub, a.actor_username, a.actor_client, a.action, a.target, a.detail) == \
        ("sub-amy", "amy", "cmapi-portal", "request.approve", approved, {"comment": "sizing reviewed"})
    assert before <= a.at <= after, (before, a.at, after)
    with ctx.db.session() as s:
        [row] = s.scalars(select(ApprovalRow).where(ApprovalRow.request_id == approved)).all()
        assert (row.approver_sub, row.username, row.counted_for, row.comment) == \
            ("sub-amy", "amy", "approver-platform", "sizing reviewed")
        assert PLATFORM in row.groups and before <= row.at <= after
        assert s.get(ChangeRequestRow, approved).env == "dev"

    # The rejection: one audit event with its comment, and the request event the requester reads.
    before = db_clock(ctx)
    r = client.post(f"/api/v1/requests/{rejected}:reject", json={"comment": "Use the medium tier"}, headers=auth(keys, "amy", **AMY))
    after = db_clock(ctx)
    assert r.status_code == 200 and r.json()["status"] == "rejected", r.text
    b = next_audit_event(ctx, [*initial["audit_events"], a])
    assert (b.actor_sub, b.actor_username, b.actor_client, b.action, b.target, b.detail) == \
        ("sub-amy", "amy", "cmapi-portal", "request.reject", rejected, {"comment": "Use the medium tier"})
    assert before <= b.at <= after, (before, b.at, after)
    with ctx.db.session() as s:
        assert s.get(ChangeRequestRow, rejected).env == "dev"
        # #780: the rejection is an approvals row, with the approving group it was decided for.
        [row] = s.scalars(select(ApprovalRow).where(ApprovalRow.request_id == rejected)).all()
        assert (row.approver_sub, row.username, row.decision, row.counted_for, row.comment) == \
            ("sub-amy", "amy", "reject", "approver-platform", "Use the medium tier")
        assert PLATFORM in row.groups and before <= row.at <= after
    events = client.get(f"/api/v1/requests/{rejected}/events", headers=auth(keys, "ola", **OLA)).json()["events"]
    assert [(e["event"], e["status"], e["by"], e["note"]) for e in events][-1] == \
        ("rejected", "rejected", "amy", "Use the medium tier"), events
    events = client.get(f"/api/v1/requests/{approved}/events", headers=auth(keys, "ola", **OLA)).json()["events"]
    assert [(e["event"], e["by"]) for e in events][1:3] == [("approval", "amy"), ("approved", "amy")], events

    # A decision on a request that is no longer pending is refused, and is not recorded either.
    decided = decision_state(ctx)
    again = [client.post(f"/api/v1/requests/{approved}:approve", json={}, headers=auth(keys, "amy", **AMY)),
             client.post(f"/api/v1/requests/{rejected}:reject", json={"comment": "again"}, headers=auth(keys, "amy", **AMY))]
    assert [(r.status_code, r.json()["code"]) for r in again] == [(409, "not-pending")] * 2, [r.text for r in again]
    assert decision_state(ctx) == decided


def test_an_approval_is_audited_while_another_approval_is_still_needed(world):
    client, ctx, _, _, _, keys = world
    rid = pending(client, keys, "critical-payments")
    previous = stored_rows(ctx, AuditEventRow)
    before = db_clock(ctx)
    r = client.post(f"/api/v1/requests/{rid}:approve", json={"comment": "first review"}, headers=auth(keys, "pat", **AMY))
    after = db_clock(ctx)
    assert r.status_code == 200 and r.json()["status"] == "pending_approval", r.text
    event = next_audit_event(ctx, previous)
    assert (event.actor_sub, event.actor_username, event.actor_client, event.action, event.target, event.detail) == (
        "sub-pat", "pat", "cmapi-portal", "request.approve", rid, {"comment": "first review"})
    assert before <= event.at <= after


def queue(ctx, kind: str, rid: str, payload: dict | None = None) -> None:
    with ctx.db.session() as s:
        assert JobRepo(s).enqueue(kind, request_id=rid, cluster_id="CRC", payload=payload) is not None


def push_by_hand(ctx, git, rid: str) -> dict:
    """The request branch on the host, as push_branch would put it there: open_pr's head check then passes, so only its state
    check stands between the request and a PR."""
    with ctx.db.session() as s:
        pushed = git.push_request_branch(branch_request(ctx, RequestRepo(s).get(rid)))
    return {"head": pushed.head, "base": pushed.base}


def test_only_an_approved_request_gets_a_bot_branch_and_pr(world):
    client, ctx, git, kube, validator, keys = world
    waiting, refused, control = (pending(client, keys, n) for n in ("payments-batch", "payments-batch-2", "payments-batch-3"))
    ran = run_jobs(ctx)
    assert "push_branch" not in ran and "open_pr" not in ran, ran
    assert (git.pushes, git.prs) == ([], {})

    # Jobs queued by hand for a pending request: push_branch pushes nothing, and open_pr opens nothing, even when the request
    # branch is already on the host at the head it names.
    queue(ctx, "push_branch", waiting)
    ran = run_jobs(ctx)
    assert (git.pushes, git.prs) == ([], {})
    assert ran == ["push_branch"], ran
    head = push_by_hand(ctx, git, waiting)
    queue(ctx, "open_pr", waiting, head)
    ran = run_jobs(ctx)
    assert git.prs == {} and status(client, keys, waiting) == "pending_approval"
    assert ran == ["open_pr"], ran

    # The same for a rejected request.
    r = client.post(f"/api/v1/requests/{refused}:reject", json={"comment": "no"}, headers=auth(keys, "amy", **AMY))
    assert r.status_code == 200, r.text
    ran = run_jobs(ctx)
    assert "push_branch" not in ran and "open_pr" not in ran, ran
    queue(ctx, "push_branch", refused)
    assert run_jobs(ctx) == ["push_branch"]
    assert git.pushes == [request_branch("CRC", waiting)]
    head = push_by_hand(ctx, git, refused)
    queue(ctx, "open_pr", refused, head)
    run_jobs(ctx)
    assert git.prs == {} and status(client, keys, refused) == "rejected"
    with ctx.db.session() as s:
        jobs = s.execute(text("SELECT kind, done_at IS NOT NULL FROM jobs WHERE request_id IN (:a, :b) "
                              "AND kind IN ('push_branch', 'open_pr')"), {"a": waiting, "b": refused}).all()
    assert sorted(jobs) == [("open_pr", True), ("open_pr", True), ("push_branch", True), ("push_branch", True)], jobs

    # The control: the approval is what opens the PR, once, on the request's own branch.
    pushes = list(git.pushes)
    r = client.post(f"/api/v1/requests/{control}:approve", json={}, headers=auth(keys, "amy", **AMY))
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    run_jobs(ctx)
    branch = request_branch("CRC", control)
    assert git.pushes == pushes + [branch]
    assert [(p["branch"], p["state"]) for p in git.prs.values()] == [(branch, "merged")], git.prs
    assert status(client, keys, control) == "synced"
