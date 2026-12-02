"""#779 and #780: a rejection is a decision like an approval.

#779: `:reject` takes the checks of `:approve` (docs/01, "Approval of record": "cmapi checks the approver role, the approving
group from the token, that one of the approver's roles grants requests:approve in the request's environment, and that the
approver is not the requester, ..."). Before the fix it checked only the permission in the environment, so an approver outside
every approving group of the request could veto it. Each refusal writes no audit event, no request event and no approvals row.

#780: "Each decision is an approvals row and an audit event" (docs/01). A rejection is an approvals row with `decision` reject
and `counted_for`, the approving group it was decided for. Migration 0014 adds the column; the rows from before it read as
approvals, and its downgrade refuses while a rejection is stored (the owner's rule on PR #601: refuse, never drop).
"""
from __future__ import annotations

import json
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import func, select

import conftest
from cmapi.core.approvals import ApprovalLedger, Requirement, Slot
from cmapi.core.db import REQUIRED_REVISION, Database
from cmapi.core.db.models import ApprovalRow, AuditEventRow, RequestEventRow
from cmapi.core.docs import problem_example
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity, Person
from cmapi.core.identity.directory import CachedDirectory, InMemoryDirectory
from test_flow import AMY, NS, OLA, OPAL, auth
from test_idempotency_caller_592 import _insert, _refused, _run
from test_review_c_authz import strict
from test_review_h_tools_migrate import empty_schema  # noqa: F401 - a fixture

BIG = {**NS, "namespace": "payments-batch", "tier": "large"}       # dev create: 1 from approver-platform (approval-rules.yaml)
PLATFORM = "/cmapi/app-cmapi-rbac-approver-platform"


def pending(client, keys, namespace="payments-batch", who=("ola", OLA), **extra) -> str:
    r = client.post("/api/v1/clusters/CRC/namespaces", json={**BIG, "namespace": namespace, **extra},
                    headers=auth(keys, who[0], **who[1]))
    assert r.status_code == 202 and r.json()["status"] == "pending_approval", r.text
    return r.json()["requestId"]


def recorded(ctx, rid: str) -> tuple[int, int, list[tuple]]:
    """What a decision leaves: the audit events on the request, its request events, and its approvals rows."""
    with ctx.db.session() as s:
        audits = s.scalar(select(func.count()).select_from(AuditEventRow).where(AuditEventRow.target == rid))
        events = s.scalar(select(func.count()).select_from(RequestEventRow).where(RequestEventRow.request_id == rid))
        rows = [(a.approver_sub, a.decision, a.counted_for, a.comment)
                for a in s.scalars(select(ApprovalRow).where(ApprovalRow.request_id == rid).order_by(ApprovalRow.id))]
    return audits, events, rows


def status(client, keys, rid: str) -> str:
    return client.get(f"/api/v1/requests/{rid}", headers=auth(keys, "ola", **OLA)).json()["status"]


def test_an_approver_outside_the_slots_group_cannot_reject(world):
    """#779's proof. OPAL holds cmapi-approver, so requests:reject in dev, and is in no approving group of the request.
    Before the fix: the reject answered 200 and the request became rejected."""
    client, ctx, git, kube, validator, keys = world
    rid = pending(client, keys)
    approve = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, "opal", **OPAL))
    assert (approve.status_code, approve.json()["code"]) == (403, "not-eligible")
    before = recorded(ctx, rid)
    reject = client.post(f"/api/v1/requests/{rid}:reject", json={"comment": "no"}, headers=auth(keys, "opal", **OPAL))
    assert (reject.status_code, reject.json()["code"]) == (403, "not-eligible"), reject.text
    assert "approver-platform" in reject.json()["detail"]
    assert status(client, keys, rid) == "pending_approval"
    assert recorded(ctx, rid) == before


def test_a_requester_cannot_reject_their_own_request_where_self_approval_is_forbidden(world):
    """selfApproval false: the requester gets 409 self-approval on :reject as on :approve, and withdraws with :cancel."""
    client, ctx, git, kube, validator, keys = world
    strict(ctx)
    jane = dict(roles=["cmapi-requester", "cmapi-approver"], groups=[PLATFORM], sub="sub-jane")
    rid = pending(client, keys, who=("jane", jane))
    before = recorded(ctx, rid)
    r = client.post(f"/api/v1/requests/{rid}:reject", json={"comment": "never mind"}, headers=auth(keys, "jane", **jane))
    assert (r.status_code, r.json()["code"]) == (409, "self-approval"), r.text
    assert ":cancel" in r.json()["detail"]
    assert recorded(ctx, rid) == before and status(client, keys, rid) == "pending_approval"
    assert client.post(f"/api/v1/requests/{rid}:cancel", headers=auth(keys, "jane", **jane)).status_code == 200


def test_the_submitter_on_behalf_of_someone_cannot_reject_what_it_filed(world):
    """The second identity of a request (submittedBySub) is refused on :reject as on :approve. Only a service client or an
    automation account files for another person, and since #811 neither decides any request: 403 person-required, before the
    submitter check. The person it names is refused as the requester."""
    client, ctx, git, kube, validator, keys = world
    strict(ctx)
    ctx.pipeline.directory = CachedDirectory(InMemoryDirectory([Person(username="jane", email="jane@ephico2real.com", sub="sub-jane")]))
    bot = dict(roles=["cmapi-onboarding", "cmapi-approver"], groups=[PLATFORM], sub="sub-bot")
    rid = pending(client, keys, who=("bot-user", bot), onBehalfOf="jane")
    before = recorded(ctx, rid)
    r = client.post(f"/api/v1/requests/{rid}:reject", json={"comment": "no"}, headers=auth(keys, "bot-user", **bot))
    assert (r.status_code, r.json()["code"]) == (403, "person-required"), r.text
    jane = dict(roles=["cmapi-approver"], groups=[PLATFORM], sub="sub-jane")
    r = client.post(f"/api/v1/requests/{rid}:reject", json={"comment": "no"}, headers=auth(keys, "jane", **jane))
    assert (r.status_code, r.json()["code"]) == (409, "self-approval"), r.text
    assert recorded(ctx, rid) == before and status(client, keys, rid) == "pending_approval"


def test_a_person_who_approved_cannot_then_reject(world):
    """One decision for each person on a request: an approval stands, and is not turned into a veto by its own author.
    Before the fix: 200, and the request became rejected with amy's approval still in its ledger."""
    client, ctx, git, kube, validator, keys = world
    ctx.cfg.approvals.patterns[0]["required"] = 2          # critical-*: 2 from approver-platform
    rid = pending(client, keys, namespace="critical-pay")
    assert client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, "amy", **AMY)).status_code == 200
    before = recorded(ctx, rid)
    r = client.post(f"/api/v1/requests/{rid}:reject", json={"comment": "changed my mind"}, headers=auth(keys, "amy", **AMY))
    assert (r.status_code, r.json()["code"]) == (409, "already-approved"), r.text
    assert recorded(ctx, rid) == before and status(client, keys, rid) == "pending_approval"
    # Another person of the group still needed rejects it.
    bob = dict(roles=["cmapi-approver"], groups=[PLATFORM], sub="sub-bob")
    r = client.post(f"/api/v1/requests/{rid}:reject", json={"comment": "too big"}, headers=auth(keys, "bob", **bob))
    assert r.status_code == 200 and r.json()["status"] == "rejected", r.text
    assert recorded(ctx, rid)[2] == [("sub-amy", "approve", "approver-platform", ""),
                                     ("sub-bob", "reject", "approver-platform", "too big")]
    # The view lists the approvals only: the rejection is in the events, with its comment.
    view = client.get(f"/api/v1/requests/{rid}", headers=auth(keys, "ola", **OLA)).json()
    assert [a["username"] for a in view["approval"]["approvals"]] == ["amy"]


def test_a_rejection_is_an_approvals_row_with_its_group_and_an_audit_event(world):
    """#780's proof: the rejection's record names the approving group it was decided for, as counted_for does for an
    approval. Before the fix: no approvals row."""
    client, ctx, git, kube, validator, keys = world
    rid = pending(client, keys)
    r = client.post(f"/api/v1/requests/{rid}:reject", json={"comment": "Use the medium tier"}, headers=auth(keys, "amy", **AMY))
    assert r.status_code == 200 and r.json()["status"] == "rejected", r.text
    assert r.json()["approval"]["approvals"] == []
    with ctx.db.session() as s:
        [row] = s.scalars(select(ApprovalRow).where(ApprovalRow.request_id == rid)).all()
        assert (row.approver_sub, row.username, row.decision, row.counted_for, row.comment, row.relayed_by) == \
            ("sub-amy", "amy", "reject", "approver-platform", "Use the medium tier", None)
        assert row.groups == [PLATFORM] and row.at is not None
        [audit] = s.scalars(select(AuditEventRow).where(AuditEventRow.target == rid)).all()
        assert (audit.actor_sub, audit.action, audit.detail) == ("sub-amy", "request.reject", {"comment": "Use the medium tier"})
    # The requester can ask again: the lock is released.
    assert client.post("/api/v1/clusters/CRC/namespaces", json=BIG, headers=auth(keys, "ola", **OLA)).status_code == 202


# ---------------------------------------------------------------- migration 0014

def _approval(c, rid, sub, decision=None):
    cols = "request_id, approver_sub, username, groups, comment" + (", decision" if decision else "")
    values = [rid, sub, sub, json.dumps([PLATFORM]), ""] + ([decision] if decision else [])
    c.execute(f"INSERT INTO approvals ({cols}) VALUES ({', '.join(['%s'] * len(values))})", values)


def _approvals(c):
    return c.execute("SELECT request_id, approver_sub, decision FROM approvals ORDER BY id").fetchall()


def test_0014_reads_each_earlier_row_as_an_approval_and_its_downgrade_refuses_while_a_rejection_is_stored(empty_schema):
    _run(empty_schema, "0013")
    with psycopg.connect(empty_schema, autocommit=True) as c:
        _insert(c, "req-1", requester_sub="sub-ola", key=None)
        _approval(c, "req-1", "sub-amy")                    # written by a 0013 pod: no decision column yet
    _run(empty_schema, "0014")
    with psycopg.connect(empty_schema, autocommit=True) as c:
        assert _approvals(c) == [("req-1", "sub-amy", "approve")]
        _approval(c, "req-1", "sub-old")                    # an insert that names no decision, as a 0013 pod's, still approves
        assert _approvals(c)[-1] == ("req-1", "sub-old", "approve")
        try:
            _approval(c, "req-1", "sub-bad", decision="abstain")
            raise AssertionError("ck_approvals_decision let 'abstain' in")
        except psycopg.errors.CheckViolation:
            pass
        _insert(c, "req-2", requester_sub="sub-ola", key=None)
        _approval(c, "req-2", "sub-bob", decision="reject")
        stored = _approvals(c)
    out = _refused(empty_schema, "0013", "--downgrade")
    assert "0014 downgrade refused, nothing changed" in out, out[-800:]
    with psycopg.connect(empty_schema, autocommit=True) as c:
        assert _approvals(c) == stored
        assert c.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0014"
        c.execute("DELETE FROM approvals WHERE decision = 'reject'")   # the operator's own choice, named in the refusal
    _run(empty_schema, "0013", "--downgrade")
    with psycopg.connect(empty_schema, autocommit=True) as c:
        assert c.execute("SELECT request_id, approver_sub FROM approvals ORDER BY id").fetchall() == \
            [("req-1", "sub-amy"), ("req-1", "sub-old")]
    _run(empty_schema, "head")


def test_a_database_at_0013_is_behind_this_code(monkeypatch):
    """:reject writes approvals.decision, so /readyz waits until the migrate initContainer has run 0014. Before: REQUIRED_REVISION
    was 0013, and a 0013 schema read ok."""
    db = Database(conftest.DB_URL)
    monkeypatch.setattr(db, "schema_version", lambda: "0013")
    try:
        assert db.schema_status() == f"behind: at 0013, needs {REQUIRED_REVISION}"   # 0015 since #783
    finally:
        db.engine.dispose()


def test_the_documented_refusals_of_a_rejection_are_the_ledgers_words():
    """The reject operation's 409 examples took :approve's details: a requester who looked up their refusal read "cannot
    approve", with no word of :cancel. Each example is now the detail that ApprovalLedger.reject raises."""
    who = Identity(sub="sub-ola", username="ola", kind="user", client_id="portal")
    amy = Identity(sub="sub-amy", username="amy", kind="user", client_id="portal", groups=frozenset({"/g/platform"}))
    rule = Requirement("review", (Slot("platform", 2, "review"),), False, 24, (), group_path="/g/{name}")
    ledger = ApprovalLedger(rule, requester_sub=who.sub)
    assert not ledger.approve(amy, permitted=True)
    spec = json.loads((Path(__file__).resolve().parents[2] / "contract/openapi.json").read_text())
    examples = spec["paths"]["/api/v1/requests/{request_id}:reject"]["post"]["responses"]["409"]["content"][
        "application/problem+json"]["examples"]
    for code, person in [("self-approval", who), ("already-approved", amy)]:
        with pytest.raises(Problem) as refused:
            ledger.reject(person, permitted=True)
        assert refused.value.code == code
        assert problem_example(code, "requests:reject")["detail"] == refused.value.detail, code
        assert examples[code]["value"]["detail"] == refused.value.detail, code
    # :approve keeps its own words.
    assert problem_example("self-approval", "requests:approve")["detail"] == "Requesters cannot approve their own request here"
