"""#807: the inverse request of a :revert records who asked for the revert, so that person may not approve it.

`POST /api/v1/requests/{id}:revert` queues `open_revert`, which opens a new request that restores the folder. Before the fix
the job received the caller's display name only (`payload={"by": ...}`), and the new request's requester was the original
requester alone. Under a rule with `selfApproval: false`, a person with `requests:retry` and a seat in the approving group
reverted and then approved the inverse alone (200), and a service client's owners (#789) were lost the same way.

The decision (docs/reviews/2026-12-01-issue-807/README.md): the initiator is the submitter of the inverse (`submittedBy`,
`submittedBySub`, `submittedByClient`), the original requester stays its requester, and a service client's owners are
snapshot when it asks for the revert (`clientOwners`). A job queued before this version carries only `by` and keeps the
earlier reading.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select, text

from cmapi.core.db.models import AuditEventRow, ChangeRequestRow, JobRow, RequestEventRow
from cmapi.worker import Worker
from test_client_owners_789 import SVC_USER, TEAM, owned, people
from test_flow import NS, auth, run_jobs
from test_reject_decision_779_780 import PLATFORM
from test_review_c_authz import strict

JANE = dict(roles=["cmapi-requester"], sub="sub-jane")
AMY = dict(roles=["cmapi-operator", "cmapi-approver"], groups=[PLATFORM], sub="sub-amy")   # requests:retry and a seat
LEE = dict(roles=["cmapi-approver"], groups=[PLATFORM], sub="sub-lee")                      # an approver who did nothing else
KIM = dict(roles=["cmapi-approver"], groups=[PLATFORM], sub="sub-kim")                      # an owner of svc-payments-ci by username
BOB = dict(roles=["cmapi-approver"], groups=[PLATFORM, TEAM], sub="sub-bob")                # an owner by the group TEAM
SVC_OPERATOR = dict(roles=["cmapi-operator"], client="svc-payments-ci", employee_id=None, sub="sub-svc-payments-ci")


def failed_sync(world, namespace: str = NS["namespace"]) -> str:
    """jane's create of the namespace, synced, then sync_failed: a request that :revert accepts. Its revert is a delete,
    which needs 1 approver-platform in dev (approval-rules.yaml)."""
    client, ctx, git, kube, validator, keys = world
    body = {**NS, "namespace": namespace}
    rid = client.post("/api/v1/clusters/CRC/namespaces", json=body, headers=auth(keys, "jane", **JANE)).json()["requestId"]
    run_jobs(ctx)
    with ctx.db.session() as s:
        row = s.get(ChangeRequestRow, rid)
        assert row.merge_sha and row.requester_sub == "sub-jane", (row.status, row.requester)
        s.execute(text("update change_requests set status='sync_failed' where request_id=:r"), {"r": rid})
    return rid


def revert(world, rid: str, name: str, who: dict) -> None:
    client, ctx, git, kube, validator, keys = world
    r = client.post(f"/api/v1/requests/{rid}:revert", headers=auth(keys, name, **who))
    assert r.status_code == 200, r.text


def open_inverse(world, rid: str) -> str:
    """The worker runs open_revert; returns the inverse request's ID."""
    client, ctx, git, kube, validator, keys = world
    assert Worker(ctx, "w").run_one()
    with ctx.db.session() as s:
        notes = s.scalars(select(RequestEventRow.note).where(RequestEventRow.request_id == rid,
                                                             RequestEventRow.event == "revert_opened")).all()
    assert len(notes) == 1, notes
    return notes[0]


def stored(ctx, rid: str) -> dict:
    with ctx.db.session() as s:
        return s.scalars(select(ChangeRequestRow.requester).where(ChangeRequestRow.request_id == rid)).one()


def approve(world, rid: str, name: str, who: dict):
    client, ctx, git, kube, validator, keys = world
    return client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, name, **who))


def recorded(ctx, rid: str) -> tuple[list[str], list[str]]:
    """Who the request's events and the audit trail say asked for its revert."""
    with ctx.db.session() as s:
        return (s.scalars(select(RequestEventRow.by).where(RequestEventRow.request_id == rid,
                                                           RequestEventRow.event == "revert_requested")).all(),
                s.scalars(select(AuditEventRow.actor_sub).where(AuditEventRow.action == "request.revert",
                                                                AuditEventRow.target == rid)).all())


def test_the_person_who_reverts_cannot_approve_the_inverse(world):
    """#807's proof. Before the fix amy's :approve answered 200 and the inverse became approved."""
    client, ctx, git, kube, validator, keys = world
    rid = failed_sync(world)
    strict(ctx)
    revert(world, rid, "amy", AMY)
    child = open_inverse(world, rid)
    r = approve(world, child, "amy", AMY)
    assert (r.status_code, r.json().get("code")) == (409, "self-approval"), r.text
    assert "submitter" in r.json()["detail"], r.text
    record = stored(ctx, child)
    assert record["requester"]["sub"] == "sub-jane", record                    # jane stays the requester
    assert (record["submittedBy"], record["submittedBySub"]) == ("amy", "sub-amy"), record
    assert "submittedByClient" not in record and "clientOwners" not in record, record
    view = client.get(f"/api/v1/requests/{child}", headers=auth(keys, "lee", **LEE)).json()
    assert view["requester"]["submittedBy"] == "amy" and "submittedBySub" not in view["requester"], view["requester"]
    # The refusal is the initiator's only: another approver of the group approves it.
    r = approve(world, child, "lee", LEE)
    assert (r.status_code, r.json()["status"]) == (200, "approved"), r.text


def test_a_requester_who_reverts_their_own_request_is_the_requester_only(world):
    """jane, an operator, reverts her own request: no second party is recorded, and the requester's own check refuses her."""
    client, ctx, git, kube, validator, keys = world
    rid = failed_sync(world)
    strict(ctx)
    jane = dict(roles=["cmapi-operator", "cmapi-approver"], groups=[PLATFORM], sub="sub-jane")
    revert(world, rid, "jane", jane)
    child = open_inverse(world, rid)
    record = stored(ctx, child)
    assert set(record) == {"requester", "automated"} and record["requester"]["sub"] == "sub-jane", record
    r = approve(world, child, "jane", jane)
    assert (r.status_code, r.json().get("code")) == (409, "self-approval"), r.text
    assert r.json()["detail"].startswith("Requesters cannot approve"), r.text


@pytest.mark.parametrize("owner,name,who", [("kim", "kim", KIM), (TEAM, "bob", BOB)], ids=["by-username", "by-group"])
def test_an_owner_of_the_client_that_reverts_cannot_approve_the_inverse(world, owner, name, who):
    """Before the fix the owner's :approve answered 200: the inverse held neither the client nor its owners."""
    client, ctx, git, kube, validator, keys = world
    people(ctx)
    rid = failed_sync(world)
    strict(ctx)
    owned(ctx, owner)
    revert(world, rid, SVC_USER, SVC_OPERATOR)
    owned(ctx)          # the owners are the client's when it asked for the revert: a later change of the setting moves none
    child = open_inverse(world, rid)
    r = approve(world, child, name, who)
    assert (r.status_code, r.json().get("code")) == (409, "self-approval"), r.text
    record = stored(ctx, child)
    assert (record["submittedBy"], record["submittedBySub"], record["submittedByClient"]) == (
        "svc-payments-ci", "sub-svc-payments-ci", "svc-payments-ci"), record
    assert record["clientOwners"] == {"client": "svc-payments-ci", "subs": ["sub-kim"] if owner == "kim" else [],
                                      "groups": [TEAM] if owner == TEAM else []}, record
    r = approve(world, child, "lee", LEE)
    assert (r.status_code, r.json()["status"]) == (200, "approved"), r.text


def test_a_client_whose_owners_cannot_be_read_cannot_revert(world):
    """An owner is never dropped (#789): a client with an entry asks for a revert while the directory is down, and the answer
    is 503 idp-unavailable with nothing queued, as when it files a request."""
    client, ctx, git, kube, validator, keys = world
    rid = failed_sync(world)
    people(ctx, down=True)
    owned(ctx, "kim")
    r = client.post(f"/api/v1/requests/{rid}:revert", headers=auth(keys, SVC_USER, **SVC_OPERATOR))
    assert (r.status_code, r.json().get("code")) == (503, "idp-unavailable"), r.text
    with ctx.db.session() as s:
        assert s.scalars(select(JobRow).where(JobRow.kind == "open_revert")).all() == []
        assert s.get(ChangeRequestRow, rid).status == "sync_failed"
    assert recorded(ctx, rid) == ([], [])           # refused before anything is recorded: no event, no audit row


def test_self_approval_true_still_lets_the_initiator_approve(world):
    """dev has selfApproval: true (approval-rules.yaml): the ledger clears the submitter and the owners there, as before."""
    client, ctx, git, kube, validator, keys = world
    people(ctx)
    rid = failed_sync(world)
    revert(world, rid, "amy", AMY)
    child = open_inverse(world, rid)
    assert stored(ctx, child)["submittedBySub"] == "sub-amy"
    r = approve(world, child, "amy", AMY)
    assert (r.status_code, r.json()["status"]) == (200, "approved"), r.text
    # A client owner is cleared there too.
    other = failed_sync(world, "payments-qa")
    owned(ctx, "kim")
    revert(world, other, SVC_USER, SVC_OPERATOR)
    child = open_inverse(world, other)
    assert stored(ctx, child)["clientOwners"]["subs"] == ["sub-kim"]
    r = approve(world, child, "kim", KIM)
    assert (r.status_code, r.json()["status"]) == (200, "approved"), r.text


def test_a_job_queued_before_this_version_still_runs_as_before(world):
    """A job from an earlier version carries only `by`, the initiator's display name: it opens the inverse with the original
    requester alone, the earlier reading, and does not fail. Its actor is still `by`."""
    client, ctx, git, kube, validator, keys = world
    rid = failed_sync(world)
    strict(ctx)
    revert(world, rid, "amy", AMY)
    with ctx.db.session() as s:
        job = s.scalars(select(JobRow).where(JobRow.kind == "open_revert", JobRow.request_id == rid)).one()
        job.payload = {"by": "amy"}
    child = open_inverse(world, rid)
    record = stored(ctx, child)
    assert set(record) == {"requester", "automated"} and record["requester"]["sub"] == "sub-jane", record
    with ctx.db.session() as s:
        actors = s.scalars(select(RequestEventRow.by).where(RequestEventRow.request_id == rid,
                                                            RequestEventRow.event == "revert")).all()
    assert actors == ["amy"], actors
    # The earlier reading: only jane is refused, so amy's approval counts. New jobs close this (the tests above).
    r = approve(world, child, "amy", AMY)
    assert (r.status_code, r.json()["status"]) == (200, "approved"), r.text


def test_a_second_caller_is_refused_while_a_revert_is_queued(world):
    """One revert is queued at a time, and its job names one submitter. Before the fix a second caller got 200 with an event
    and an audit row of their own, while the inverse held the first caller alone: the records named a party it did not have."""
    client, ctx, git, kube, validator, keys = world
    rid = failed_sync(world)
    strict(ctx)
    revert(world, rid, "amy", AMY)
    r = client.post(f"/api/v1/requests/{rid}:revert", headers=auth(keys, "lee", **{**AMY, "sub": "sub-lee"}))
    assert (r.status_code, r.json().get("code")) == (409, "invalid-transition"), r.text
    assert "already queued" in r.json()["detail"], r.text
    # The same caller asking again gets the first call's answer, and is recorded once.
    revert(world, rid, "amy", AMY)
    assert recorded(ctx, rid) == (["amy"], ["sub-amy"])
    child = open_inverse(world, rid)
    assert stored(ctx, child)["submittedBySub"] == "sub-amy"
    # lee is no party to the inverse, and may approve it; amy may not.
    r = approve(world, child, "amy", AMY)
    assert (r.status_code, r.json().get("code")) == (409, "self-approval"), r.text
    r = approve(world, child, "lee", LEE)
    assert (r.status_code, r.json()["status"]) == (200, "approved"), r.text


def test_a_caller_is_refused_while_a_job_from_before_this_version_is_queued(world):
    """A queued job that names no initiator (an earlier version's) is nobody's to repeat: every further caller is refused,
    so none is answered 200 for a revert that will not hold them as its submitter."""
    client, ctx, git, kube, validator, keys = world
    rid = failed_sync(world)
    revert(world, rid, "amy", AMY)
    with ctx.db.session() as s:
        s.scalars(select(JobRow).where(JobRow.kind == "open_revert", JobRow.request_id == rid)).one().payload = {"by": "amy"}
    r = client.post(f"/api/v1/requests/{rid}:revert", headers=auth(keys, "amy", **AMY))
    assert (r.status_code, r.json().get("code")) == (409, "invalid-transition"), r.text
    assert recorded(ctx, rid) == (["amy"], ["sub-amy"])
