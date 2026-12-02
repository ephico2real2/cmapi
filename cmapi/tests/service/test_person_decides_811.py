"""#811: a decision is a person's. `:approve` and `:reject` refuse a service client and an automation account.

docs/01, "Approval of record": ":approve and :reject ... take the approver's own token". docs/01, "Roles": the role
cmapi-approval-relay is "approvals:relay only; the named person must be eligible", and its channel table: the ServiceNow
integration "calls :approve as a svc client with approvals:relay, naming the person, who must be eligible". So a service
decides only as a relay that names a person. Before the fix, a `service-account-...` token that held cmapi-approver and the
approving group approved a pending request (200, an approvals row written), and rejected one.

The refusal is 403 `person-required`: RFC 9110, section 15.5.4, "the server understood the request but refuses to fulfill
it", and "The client SHOULD NOT automatically repeat the request with the same credentials". It writes no approvals row, no
audit event and no request event. No route takes a relayed decision yet (docs/14, "What is not built"); the ledger's relay is
tested in tests/core/test_approvals.py. The decision and its sources: docs/reviews/2026-12-01-issue-811/README.md.
"""
from __future__ import annotations

import time
import uuid

import jwt
import pytest

from conftest import AUDIENCE, ISSUER
from test_flow import AMY, auth
from test_reject_decision_779_780 import PLATFORM, pending, recorded, status

# Each holds the approver role and the approving group that the pending dev create needs (1 from approver-platform).
SERVICE = ("service-account-svc-reviewer", dict(roles=["cmapi-approver"], groups=[PLATFORM], sub="sub-svc-reviewer",
                                                employee_id=None, client="svc-reviewer"))
AUTOMATION = ("bot-user", dict(roles=["cmapi-automation", "cmapi-approver"], groups=[PLATFORM], sub="sub-bot",
                               employee_id=None, client="cmapi-automation"))


def decide(client, keys, rid: str, verb: str, who: tuple[str, dict]):
    body = {"comment": "decided by a tool"} if verb == "reject" else {}
    return client.post(f"/api/v1/requests/{rid}:{verb}", json=body, headers=auth(keys, who[0], **who[1]))


@pytest.mark.parametrize("who", [SERVICE, AUTOMATION], ids=["service-client", "automation-account"])
def test_a_service_or_an_automation_account_cannot_approve_or_reject(world, who):
    """#811's proof. Before the fix: :approve answered 200 and the request became approved, with the tool's approvals row."""
    client, ctx, git, kube, validator, keys = world
    rid = pending(client, keys)
    before = recorded(ctx, rid)
    for verb in ("approve", "reject"):
        r = decide(client, keys, rid, verb, who)
        assert (r.status_code, r.json().get("code")) == (403, "person-required"), (verb, r.text)
        assert r.headers["content-type"].startswith("application/problem+json")
        assert f"cannot {verb}" in r.json()["detail"], r.text
        assert recorded(ctx, rid) == before and status(client, keys, rid) == "pending_approval", verb
    # A person of the approving group still decides it.
    r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, "amy", **AMY))
    assert (r.status_code, r.json()["status"]) == (200, "approved"), r.text
    assert [row[:3] for row in recorded(ctx, rid)[2]] == [("sub-amy", "approve", "approver-platform")]


def test_a_person_still_rejects(world):
    client, ctx, git, kube, validator, keys = world
    rid = pending(client, keys)
    assert decide(client, keys, rid, "reject", SERVICE).status_code == 403
    r = client.post(f"/api/v1/requests/{rid}:reject", json={"comment": "too big"}, headers=auth(keys, "amy", **AMY))
    assert (r.status_code, r.json()["status"]) == (200, "rejected"), r.text
    assert recorded(ctx, rid)[2] == [("sub-amy", "reject", "approver-platform", "too big")]


def test_the_instance_names_its_automation_roles(world):
    """An automation account is one that holds a role of instance.yaml `identity.automationRoles` (docs/01, "Requester
    identity"). The decision reads the instance's list, as the requester check does: with cmapi-automation left out of it,
    bot-user is a person and decides; a service client never does."""
    client, ctx, git, kube, validator, keys = world
    ctx.cfg.raw_instance["instance"].setdefault("identity", {})["automationRoles"] = ["cmapi-agent"]
    rid = pending(client, keys)
    assert decide(client, keys, rid, "approve", SERVICE).json()["code"] == "person-required"
    r = decide(client, keys, rid, "approve", AUTOMATION)
    assert (r.status_code, r.json()["status"]) == (200, "approved"), r.text


def test_approver_me_lists_nothing_for_a_service(world):
    """`approver=me` lists what the caller can still decide (docs/01, "Approval of record"), so nothing for a service."""
    client, ctx, git, kube, validator, keys = world
    rid = pending(client, keys)
    url = "/api/v1/requests?status=pending_approval&approver=me"
    for who in (SERVICE, AUTOMATION):
        r = client.get(url, headers=auth(keys, who[0], **who[1]))
        assert r.status_code == 200 and r.json()["items"] == [], (who[0], r.text)
    assert [x["requestId"] for x in client.get(url, headers=auth(keys, "amy", **AMY)).json()["items"]] == [rid]


def unnamed(keys) -> dict[str, str]:
    """A signed access token with the claims that Keycloak 26.6.4 writes on the client-credentials grant for a client without
    the `profile` client scope, which holds the preferred_username mapper: `sub` is the service account's user ID, `azp` is
    the client (TokenManager.initToken), and the roles and groups are the service account's own. No claim names the account
    or says it is a service account, so cmapi reads it as kind user (docs/reviews/2026-12-01-issue-811/README.md)."""
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": [AUDIENCE], "sub": "0b6f3a52-5f0e-4c2e-9d57-2f1f6f8f1c11", "azp": "svc-reviewer",
              "typ": "Bearer", "iat": now, "exp": now + 300, "groups": [PLATFORM],
              "resource_access": {AUDIENCE: {"roles": ["cmapi-approver"]}}}
    token = jwt.encode(claims, keys.pem, algorithm="RS256", headers={"kid": keys.kid, "typ": "at+jwt"})
    return {"Authorization": f"Bearer {token}", "Idempotency-Key": str(uuid.uuid4())}


def test_a_token_that_names_no_person_cannot_approve_or_reject(world):
    """Reviewer 1's finding on #826. Before the fix `:approve` answered 200 for this token and wrote its approvals row. The
    token still signs in and reads, as before: only a decision asks for a named person."""
    client, ctx, git, kube, validator, keys = world
    rid = pending(client, keys)
    before = recorded(ctx, rid)
    me = client.get("/api/v1/me", headers=unnamed(keys))
    assert (me.status_code, me.json()["kind"], me.json()["username"]) == (200, "user", "0b6f3a52-5f0e-4c2e-9d57-2f1f6f8f1c11")
    for verb in ("approve", "reject"):
        r = client.post(f"/api/v1/requests/{rid}:{verb}", json={"comment": "decided by a tool"}, headers=unnamed(keys))
        assert (r.status_code, r.json().get("code")) == (403, "person-required"), (verb, r.text)
        assert f"cannot {verb}" in r.json()["detail"] and "preferred_username" in r.json()["detail"], r.text
        assert recorded(ctx, rid) == before and status(client, keys, rid) == "pending_approval", verb
    r = client.get("/api/v1/requests?status=pending_approval&approver=me", headers=unnamed(keys))
    assert r.status_code == 200 and r.json()["items"] == [], r.text
    r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, "amy", **AMY))
    assert (r.status_code, r.json()["status"]) == (200, "approved"), r.text
