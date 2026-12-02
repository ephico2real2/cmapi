"""#840 part 1 (#829 item 3): `GET /api/v1/requests?approver=me` lists only what the caller can still decide.

docs/01, "Approval of record": "GET /api/v1/requests?status=pending_approval&approver=me lists what a person can approve".
Before the fix the list asked one question of `:approve`'s seven, whether the caller is in an approving group the request
still needs (with #811's person check), so it listed rows that `:approve` then refused: to the requester and to the
submitter or a client owner (409 `self-approval`), to a person who already approved (409 `already-approved`), and to a
caller without `requests:approve` in the request's environment (403). The list now asks the ledger's own question
(`ApprovalLedger.can_approve`, the checks of `_eligible`) and writes nothing. Each test shows the row hidden from the caller
that `:approve` refuses, the refusal itself, and the row still listed for an eligible approver. The decision and its sources:
docs/reviews/2026-12-02-issue-840/README.md.
"""
from __future__ import annotations

from sqlalchemy import event

from cmapi.core.authz import RolePolicy
from cmapi.core.db.repo import RequestRepo
from cmapi.core.identity.claims import Person
from cmapi.core.identity.directory import CachedDirectory, InMemoryDirectory
from test_client_owners_789 import KIM, for_jane, owned, people
from test_flow import AMY, auth
from test_reject_decision_779_780 import PLATFORM, pending, recorded, status
from test_review_c_authz import strict

URL = "/api/v1/requests?status=pending_approval&approver=me"
AMOS = dict(roles=["cmapi-approver"], groups=[PLATFORM], sub="sub-amos")          # a second approver of approver-platform


def listed(client, keys, name: str, who: dict) -> list[str]:
    r = client.get(URL, headers=auth(keys, name, **who))
    assert r.status_code == 200, r.text
    return [x["requestId"] for x in r.json()["items"]]


def refused(client, keys, ctx, rid: str, name: str, who: dict) -> tuple[int, str]:
    """The answer of `:approve` to the caller, which must be a refusal that leaves the request as it was."""
    before = recorded(ctx, rid)
    r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, name, **who))
    assert recorded(ctx, rid) == before and status(client, keys, rid) == "pending_approval", r.text
    return r.status_code, r.json().get("code")


def test_the_requester_does_not_see_their_own_request(world):
    """selfApproval false: :approve answers the requester 409 self-approval, so the list does not offer it to them."""
    client, ctx, git, kube, validator, keys = world
    strict(ctx)
    jane = dict(roles=["cmapi-requester", "cmapi-approver"], groups=[PLATFORM], sub="sub-jane")
    rid = pending(client, keys, who=("jane", jane))
    assert listed(client, keys, "jane", jane) == []
    assert refused(client, keys, ctx, rid, "jane", jane) == (409, "self-approval")
    assert listed(client, keys, "amy", AMY) == [rid]


def test_the_requester_sees_it_where_the_rule_allows_self_approval(world):
    """The same rule both ways: under selfApproval true :approve takes the requester's approval, so the list shows it."""
    client, ctx, git, kube, validator, keys = world
    jane = dict(roles=["cmapi-requester", "cmapi-approver"], groups=[PLATFORM], sub="sub-jane")
    rid = pending(client, keys, who=("jane", jane))
    assert listed(client, keys, "jane", jane) == [rid]
    r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, "jane", **jane))
    assert (r.status_code, r.json()["status"]) == (200, "approved"), r.text


def test_the_submitter_does_not_see_what_it_filed_for_someone(world):
    """bot-user files for jane as an automation account. Once the instance no longer counts its bot role (cmapi-automation, #841) as automation,
    bot-user is a person, and :approve refuses it as the submitter: 409 self-approval."""
    client, ctx, git, kube, validator, keys = world
    strict(ctx)
    ctx.pipeline.directory = CachedDirectory(InMemoryDirectory([Person(username="jane", email="jane@ephico2real.com",
                                                                       sub="sub-jane")]))
    bot = dict(roles=["cmapi-automation", "cmapi-approver"], groups=[PLATFORM], sub="sub-bot", employee_id=None,
               client="cmapi-automation")
    rid = pending(client, keys, who=("bot-user", bot), onBehalfOf="jane")
    ctx.cfg.raw_instance["instance"].setdefault("identity", {})["automationRoles"] = ["cmapi-agent"]
    assert listed(client, keys, "bot-user", bot) == []
    assert refused(client, keys, ctx, rid, "bot-user", bot) == (409, "self-approval")
    assert listed(client, keys, "amy", AMY) == [rid]


def test_a_client_owner_does_not_see_what_the_client_filed(world):
    """kim owns svc-payments-ci (identity.clientOwners, #789): :approve refuses her 409 self-approval on its request."""
    client, ctx, git, kube, validator, keys = world
    strict(ctx)
    people(ctx)
    owned(ctx, "kim")
    rid = for_jane(client, keys, "payments-batch")
    assert listed(client, keys, "kim", KIM) == []
    assert refused(client, keys, ctx, rid, "kim", KIM) == (409, "self-approval")
    assert listed(client, keys, "amy", AMY) == [rid]


def test_one_who_approved_does_not_see_it_again(world):
    """A critical-* namespace needs two approvals of approver-platform. After amy's, the request still waits, and
    :approve answers her 409 already-approved; amos, who has not approved, still sees it."""
    client, ctx, git, kube, validator, keys = world
    rid = pending(client, keys, namespace="critical-batch")
    assert listed(client, keys, "amy", AMY) == [rid]
    r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, "amy", **AMY))
    assert (r.status_code, r.json()["status"]) == (200, "pending_approval"), r.text
    assert listed(client, keys, "amy", AMY) == []
    assert refused(client, keys, ctx, rid, "amy", AMY) == (409, "already-approved")
    assert listed(client, keys, "amos", AMOS) == [rid]


def test_a_caller_without_requests_approve_does_not_see_it(world):
    """A viewer in the approving group reads requests but holds no requests:approve: :approve answers 403."""
    client, ctx, git, kube, validator, keys = world
    rid = pending(client, keys)
    viewer = dict(roles=["cmapi-viewer"], groups=[PLATFORM], sub="sub-vic")
    assert listed(client, keys, "vic", viewer) == []
    assert refused(client, keys, ctx, rid, "vic", viewer) == (403, "forbidden")
    assert listed(client, keys, "amy", AMY) == [rid]


def test_a_caller_whose_approve_role_is_for_another_environment_does_not_see_it(world):
    """rae reads requests everywhere (cmapi-viewer), and appr-rnd grants requests:approve in rnd only. The request is in dev:
    :approve answers 403 environment-forbidden."""
    client, ctx, git, kube, validator, keys = world
    rid = pending(client, keys)
    ctx.cfg.roles = RolePolicy({"roles": {"appr-rnd": {"inherits": ["cmapi-approver"], "environments": ["rnd"]}}},
                               {"rnd", "dev"})
    rae = dict(roles=["cmapi-viewer", "appr-rnd"], groups=[PLATFORM], sub="sub-rae")
    assert listed(client, keys, "rae", rae) == []
    assert refused(client, keys, ctx, rid, "rae", rae) == (403, "environment-forbidden")
    assert listed(client, keys, "amy", AMY) == [rid]


def test_list_honors_instance_automation_roles_for_an_otherwise_eligible_caller(world):
    """The list reads the instance's identity.automationRoles, as :approve does (#811), and not the default roles. sam
    holds cmapi-approver, the approving group and custom-bot, and is neither requester nor submitter, so only that setting
    decides: while custom-bot is an automation role, :approve answers 403 person-required and the list is empty; once it
    is not, the list shows the request and :approve takes the approval."""
    client, ctx, git, kube, validator, keys = world
    rid = pending(client, keys)
    sam = dict(roles=["cmapi-approver", "custom-bot"], groups=[PLATFORM], sub="sub-sam")
    identity = ctx.cfg.raw_instance["instance"].setdefault("identity", {})
    identity["automationRoles"] = ["custom-bot"]
    assert listed(client, keys, "sam", sam) == []
    assert refused(client, keys, ctx, rid, "sam", sam) == (403, "person-required")
    identity["automationRoles"] = []
    assert listed(client, keys, "sam", sam) == [rid]
    r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, "sam", **sam))
    assert r.status_code == 200, r.text


def test_rebuilt_requester_is_hidden_even_when_self_approval_is_allowed(world):
    """A rebuilt request (#762) names its requester in plan.rebuilt.requester, by username. :approve answers that person
    409 self-approval whatever the rule's selfApproval says, so the list does not offer it to them; amos still sees it."""
    client, ctx, git, kube, validator, keys = world
    rid = pending(client, keys)
    with ctx.db.session() as s:
        row = RequestRepo(s).get(rid)
        row.plan = {**row.plan, "rebuilt": {"requester": "amy"}}
    assert listed(client, keys, "amy", AMY) == []
    assert refused(client, keys, ctx, rid, "amy", AMY) == (409, "self-approval")
    assert listed(client, keys, "amos", AMOS) == [rid]


def test_what_the_list_reads(world):
    """The cost of the answer, measured: approver=me reads the ledgers of its candidates at once, one SELECT of their
    approvals, and the page's views use the same ledgers (#851). A caller that no request could take a decision from, a
    service or a caller without requests:approve, reads no ledger. test_approver_me_bulk_851.py shows the count does not
    grow with the pending rows."""
    client, ctx, git, kube, validator, keys = world
    for namespace in ("payments-batch", "payments-batch-2", "payments-batch-3"):
        pending(client, keys, namespace=namespace)
    service = dict(roles=["cmapi-approver"], groups=[PLATFORM], sub="sub-svc-reviewer", employee_id=None,
                   client="svc-reviewer")
    viewer = dict(roles=["cmapi-viewer"], groups=[PLATFORM], sub="sub-vic")
    reads = {}
    for name, who in (("amy", AMY), ("service-account-svc-reviewer", service), ("vic", viewer)):
        statements: list[str] = []

        def capture(conn, cursor, statement, params, context, executemany):
            statements.append(statement)

        event.listen(ctx.db.engine, "before_cursor_execute", capture)
        try:
            count = len(listed(client, keys, name, who))
        finally:
            event.remove(ctx.db.engine, "before_cursor_execute", capture)
        reads[name] = (count, sum("FROM approvals" in s for s in statements))
    assert reads == {"amy": (3, 1), "service-account-svc-reviewer": (0, 0), "vic": (0, 0)}, reads
