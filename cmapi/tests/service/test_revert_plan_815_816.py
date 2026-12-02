"""#815 and #816: how the request that a :revert opens is planned.

#815 (security). `open_revert` decided the inverse request's approval rules with the worker's constant `automated: true` and
no `requesterClient`. A rule that adds approvers for a person who starts a change (`not automated`), or for a named client,
seated too few approvers when that person or client called `:revert`.

#816. The job ran the identity checks of a new submission on an identity it made for the worker (an automation account with
the placeholder employee ID `revert`). Under `identity.requireOnBehalfOf: true` that account "must name the person the request
is for", so the job failed at each attempt after `:revert` had answered 200, and the inverse never opened.

The decision (docs/reviews/2026-12-01-issue-815-816/README.md): the rules decide the inverse twice, as sent by the worker and
as the caller of `:revert` would be decided on its own revert (`starterApprovalFacts`, `ApprovalRules.decide`), and the
request must satisfy both. The caller's identity checks run at `:revert`, on the caller. The person the inverse is for is
the original requester, whom the reverted request names, so `requireOnBehalfOf` is met by construction. A job queued before
#807 carries only `by` and keeps the earlier reading.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select, text

from cmapi.core.db.models import ChangeRequestRow, JobRow
from cmapi.core.expression import Expression
from test_client_owners_789 import SVC_USER
from test_flow import auth
from test_revert_initiator_807 import AMY, SVC_OPERATOR, failed_sync, open_inverse, recorded, revert
from test_revert_inverse_policy import deleted

SVC_CLIENT = "svc-payments-ci"
# requests:retry, and a role of identity.automationRoles (the bot role cmapi-automation, #841): an automation account, no employee ID
BOT = dict(roles=["cmapi-operator", "cmapi-automation"], employee_id=None, sub="sub-bot")


def seats(ctx, rid: str) -> int:
    with ctx.db.session() as s:
        return sum(slot["count"] for slot in s.get(ChangeRequestRow, rid).requirement["slots"])


def add_seats(ctx, condition: str) -> None:
    """A threshold that adds 2 approver-platform seats when `condition` holds. The inverse of failed_sync's create is a
    delete, which needs 1 approver-platform in dev (approval-rules.yaml): 3 when the rule applies, 1 when it does not."""
    ctx.cfg.approvals.thresholds.append((Expression(condition), {"group": "approver-platform", "add": 2}))


def as_queued_before(ctx, rid: str, payload: dict) -> None:
    """The open_revert job as an earlier version of the API queued it."""
    with ctx.db.session() as s:
        s.scalars(select(JobRow).where(JobRow.kind == "open_revert", JobRow.request_id == rid)).one().payload = payload


def queued(ctx, rid: str) -> list[dict]:
    with ctx.db.session() as s:
        return [j.payload for j in s.scalars(select(JobRow).where(JobRow.kind == "open_revert", JobRow.request_id == rid))]


# ---- #815: the rules read the caller of :revert

@pytest.mark.parametrize("name,caller,condition", [("amy", AMY, "not automated"),
                                                   (SVC_USER, SVC_OPERATOR, f'requesterClient == "{SVC_CLIENT}"')],
                         ids=["a-person", "a-named-client"])
def test_a_rule_about_the_caller_of_revert_adds_its_seats(world, name, caller, condition):
    client, ctx, git, kube, validator, keys = world
    rid = failed_sync(world)
    add_seats(ctx, condition)
    revert(world, rid, name, caller)
    child = open_inverse(world, rid)
    assert seats(ctx, child) == 3
    with ctx.db.session() as s:
        facts = s.get(ChangeRequestRow, child).plan["facts"]
    # The facts as sent stay the worker's; the caller's are stored beside them, so submit decides the same again.
    assert (facts["automated"], facts.get("requesterClient")) == (True, None)
    assert facts["starterApprovalFacts"] == {"automated": caller is SVC_OPERATOR,
                                             "requesterClient": SVC_CLIENT if caller is SVC_OPERATOR else None}


def test_a_rule_about_automated_requests_still_adds_its_seats_for_a_person(world):
    """The worker sends the inverse: a rule that reads `automated` adds its approvers as it always did, whoever asked."""
    client, ctx, git, kube, validator, keys = world
    rid = failed_sync(world)
    add_seats(ctx, "automated")
    revert(world, rid, "amy", AMY)
    assert seats(ctx, open_inverse(world, rid)) == 3


def test_an_automation_account_is_decided_as_automated(world):
    """An account with a role of identity.automationRoles is automated on its own request (docs/01), so `not automated` adds
    nothing for it; it needs no employee ID at :revert either."""
    client, ctx, git, kube, validator, keys = world
    rid = failed_sync(world)
    add_seats(ctx, "not automated")
    ctx.pipeline.identity.pop("automationRoles", None)
    revert(world, rid, "bot", BOT)
    assert queued(ctx, rid)[0]["initiator"]["automated"] is True
    assert seats(ctx, open_inverse(world, rid)) == 1


def test_a_job_queued_before_807_keeps_the_earlier_reading(world):
    """It names no caller ({"by": ...} only): the worker's facts alone, as before."""
    client, ctx, git, kube, validator, keys = world
    rid = failed_sync(world)
    add_seats(ctx, "not automated")
    revert(world, rid, "amy", AMY)
    as_queued_before(ctx, rid, {"by": "amy"})
    child = open_inverse(world, rid)
    assert seats(ctx, child) == 1
    with ctx.db.session() as s:
        assert "starterApprovalFacts" not in s.get(ChangeRequestRow, child).plan["facts"]


@pytest.mark.parametrize("kind,client_id,expected", [("user", "cmapi-portal", 3), ("service", SVC_CLIENT, 1)],
                         ids=["a-person", "a-client"])
def test_a_job_queued_by_807_reads_automated_from_the_callers_kind(world, kind, client_id, expected):
    """#807's payload names the caller without `automated`: a service client is automated, anyone else is decided as a
    person, which never seats fewer approvers than the caller's own request would."""
    client, ctx, git, kube, validator, keys = world
    rid = failed_sync(world)
    add_seats(ctx, "not automated")
    revert(world, rid, "amy", AMY)
    as_queued_before(ctx, rid, {"by": "x", "initiator": {"sub": "sub-x", "username": "x", "kind": kind,
                                                         "clientId": client_id}})
    assert seats(ctx, open_inverse(world, rid)) == expected


def test_a_job_queued_by_807_keeps_a_rule_about_its_named_client(world):
    """#807's payload names the client, so a rule about that client seats its approvers for such a job too. The case above
    cannot tell: under `not automated` a client gets 1 seat whether the job reads the client or drops it (the review's Low)."""
    client, ctx, git, kube, validator, keys = world
    rid = failed_sync(world)
    add_seats(ctx, f'requesterClient == "{SVC_CLIENT}"')
    revert(world, rid, "amy", AMY)
    as_queued_before(ctx, rid, {"by": SVC_USER, "initiator": {"sub": "sub-svc-payments-ci", "username": SVC_USER,
                                                              "kind": "service", "clientId": SVC_CLIENT}})
    child = open_inverse(world, rid)
    assert seats(ctx, child) == 3
    with ctx.db.session() as s:
        assert s.get(ChangeRequestRow, child).plan["facts"]["starterApprovalFacts"] == {"automated": True,
                                                                                        "requesterClient": SVC_CLIENT}


@pytest.mark.parametrize("name,caller,auto,expected", [("amy", AMY, None, 2),
                                                       (SVC_USER, SVC_OPERATOR, "auto:baseline-rnd-namespace", 0)],
                         ids=["a-person", "a-client"])
def test_a_rule_about_a_person_keeps_a_restore_from_auto_approval(world, name, caller, auto, expected):
    """#815 at its worst: the revert of a delete is a create, which baseline-rnd-namespace approves with nobody
    (approval-rules.yaml). A rule that adds an approver for a person keeps that person's own create from the policy, so it
    keeps the restore that the person asks for from it too: dev create 1, plus 1. A client's restore is still auto-approved."""
    client, ctx, git, kube, validator, keys = world
    gone = deleted(world)
    ctx.cfg.approvals.thresholds.append((Expression("not automated"), {"group": "approver-platform", "add": 1}))
    with ctx.db.session() as s:
        s.execute(text("update change_requests set status='sync_failed' where request_id=:r"), {"r": gone})
    revert(world, gone, name, caller)
    child = open_inverse(world, gone)
    with ctx.db.session() as s:
        row = s.get(ChangeRequestRow, child)
        assert (row.action, row.requirement["auto"]) == ("create", auto), row.requirement
    assert seats(ctx, child) == expected


# ---- #816: the identity checks run at :revert, on the caller

@pytest.mark.parametrize("name,caller", [("amy", AMY), (SVC_USER, SVC_OPERATOR), ("bot", BOT)],
                         ids=["a-person", "a-client", "an-automation-account"])
def test_the_inverse_opens_under_require_on_behalf_of(world, name, caller):
    """The inverse is for the original requester, whom the reverted request names: the rule is met, whoever calls."""
    client, ctx, git, kube, validator, keys = world
    rid = failed_sync(world)
    ctx.pipeline.identity["requireOnBehalfOf"] = True
    revert(world, rid, name, caller)
    child = open_inverse(world, rid)
    with ctx.db.session() as s:
        row = s.get(ChangeRequestRow, child)
        assert row.requester_sub == "sub-jane" and row.status == "pending_approval", (row.requester, row.status)


def test_a_job_queued_before_807_opens_under_require_on_behalf_of(world):
    client, ctx, git, kube, validator, keys = world
    rid = failed_sync(world)
    ctx.pipeline.identity["requireOnBehalfOf"] = True
    revert(world, rid, "amy", AMY)
    as_queued_before(ctx, rid, {"by": "amy"})
    assert open_inverse(world, rid)


def test_a_person_without_an_employee_id_cannot_revert(world):
    """docs/01: "A person's token without employee_id is refused with 422 identity-incomplete". The caller becomes a party
    to the new request, so the rule is applied to it at :revert, before anything is queued."""
    client, ctx, git, kube, validator, keys = world
    rid = failed_sync(world)
    r = client.post(f"/api/v1/requests/{rid}:revert", headers=auth(keys, "amy", **{**AMY, "employee_id": None}))
    assert r.status_code == 422 and r.json()["code"] == "identity-incomplete", r.text
    assert queued(ctx, rid) == []
    assert recorded(ctx, rid) == ([], [])              # no revert_requested event and no audit row either
    with ctx.db.session() as s:
        assert s.get(ChangeRequestRow, rid).status == "sync_failed"


def test_without_require_employee_id_a_person_without_one_can_revert(world):
    client, ctx, git, kube, validator, keys = world
    rid = failed_sync(world)
    ctx.pipeline.identity["requireEmployeeId"] = False
    revert(world, rid, "amy", {**AMY, "employee_id": None})
    assert open_inverse(world, rid)
