"""The review of #832 (#809): the owners of a client count when its token names no person.

docs/01, "Approval of record": the approver is "not an owner of the svc client that asked". Keycloak writes
preferred_username from the `profile` client scope, so the client-credentials token of a client without that scope has only
`sub` (the service account's user ID) and `azp` (the client): cmapi reads it as kind user (Identity.from_claims, #811). Such
an account that holds a role of identity.automationRoles files for a person with onBehalfOf. Before the fix
`Pipeline.with_client_owners` took the owners of kind service only, so the request held no clientOwners, and an owner of the
client approved (200) and rejected (200) what it filed. The rule is now `sends_as_client` (core/identity/checks.py).
"""
from __future__ import annotations

import time
import uuid

import jwt
import pytest

from cmapi.core.identity.owners import ClientOwners
from conftest import AUDIENCE, ISSUER
from test_client_owners_789 import AMY, BOB, DECISIONS, KIM, TEAM, owned, owner_log, people, stored  # noqa: F401 - owner_log is a fixture
from test_flow import OLA, auth
from test_reject_decision_779_780 import BIG, pending, recorded, status
from test_review_c_authz import strict

SUB = "0b6f3a52-5f0e-4c2e-9d57-2f1f6f8f1c11"


def unnamed(keys) -> dict[str, str]:
    """A signed access token of svc-payments-ci's service account, without the `profile` scope: no preferred_username. The
    account holds the bot role cmapi-automation, as each pipeline client's does (#841), so it may file for a person."""
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": [AUDIENCE], "sub": SUB, "azp": "svc-payments-ci", "typ": "Bearer", "iat": now,
              "exp": now + 300, "resource_access": {AUDIENCE: {"roles": ["cmapi-requester", "cmapi-automation"]}}}
    token = jwt.encode(claims, keys.pem, algorithm="RS256", headers={"kid": keys.kid, "typ": "at+jwt"})
    return {"Authorization": f"Bearer {token}", "Idempotency-Key": str(uuid.uuid4())}


def for_jane(client, keys, namespace: str) -> str:
    r = client.post("/api/v1/clusters/CRC/namespaces", json={**BIG, "namespace": namespace, "onBehalfOf": "jane"},
                    headers=unnamed(keys))
    assert r.status_code == 202 and r.json()["status"] == "pending_approval", r.text
    return r.json()["requestId"]


@pytest.mark.parametrize("verb", list(DECISIONS))
@pytest.mark.parametrize("owner,name,who", [("kim", "kim", KIM), (TEAM, "bob", BOB)], ids=["by-username", "by-group"])
def test_an_owner_cannot_decide_what_its_client_filed_with_a_token_that_names_no_person(world, owner, name, who, verb):
    client, ctx, git, kube, validator, keys = world
    strict(ctx)
    people(ctx)
    owned(ctx, owner)
    rid = for_jane(client, keys, "payments-batch")
    body, decided = DECISIONS[verb]
    before = recorded(ctx, rid)
    r = client.post(f"/api/v1/requests/{rid}:{verb}", json=body, headers=auth(keys, name, **who))
    assert (r.status_code, r.json().get("code")) == (409, "self-approval"), r.text
    assert recorded(ctx, rid) == before and status(client, keys, rid) == "pending_approval"
    record = stored(ctx, rid)
    assert (record["requester"]["username"], record["submittedBySub"]) == ("jane", SUB)
    assert record["clientOwners"] == {"client": "svc-payments-ci", "subs": ["sub-kim"] if owner == "kim" else [],
                                      "groups": [TEAM] if owner == TEAM else []}
    r = client.post(f"/api/v1/requests/{rid}:{verb}", json=body, headers=auth(keys, "amy", **AMY))
    assert r.json()["status"] == decided, r.text


def test_such_a_client_without_an_entry_is_allowed_and_named_once(world, owner_log):  # noqa: F811
    """As a service client without an entry (#789): no owners, and one `client_without_owners` warning in each process."""
    client, ctx, git, kube, validator, keys = world
    strict(ctx)
    people(ctx)
    first, second = for_jane(client, keys, "payments-batch"), for_jane(client, keys, "payments-other")
    assert "clientOwners" not in stored(ctx, first) and "clientOwners" not in stored(ctx, second)
    assert [e["client_ids"] for e in owner_log if e["event"] == "client_without_owners"] == [["svc-payments-ci"]]


def test_a_named_person_s_request_takes_no_owners_from_the_client_it_signs_in_with(world, owner_log):  # noqa: F811
    """The rule reads a token that names no person, never a person's: ola signs in through cmapi-portal, which has an entry
    here, and the entry's owner decides ola's request, with no warning."""
    client, ctx, git, kube, validator, keys = world
    strict(ctx)
    people(ctx)
    ctx.cfg.client_owners, problems = ClientOwners.parse({"cmapi-portal": ["kim"]})
    assert problems == []
    rid = pending(client, keys, who=("ola", OLA))
    assert "clientOwners" not in stored(ctx, rid)
    r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, "kim", **KIM))
    assert (r.status_code, r.json()["status"]) == (200, "approved"), r.text
    assert [e for e in owner_log if e["event"] == "client_without_owners"] == []
