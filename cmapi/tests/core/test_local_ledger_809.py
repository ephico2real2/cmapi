"""#809 in the local reference app (examples/local/app.py): its ledger and its sign-in take the service's rules.

M1. The local app built each ledger from the requester's sub alone, so the submitter of an onBehalfOf request
(`operation_starter_sub`) and the owners of the service client that filed it (identity.clientOwners, #789) could decide it.
The service builds its ledger from the request's stored record (RequestRepo.ledger); the local app now builds it with the same
code (ApprovalLedger.for_request), from the same record, and resolves the client's owners as the service does.

M2. The local `caller` took any signed token with the audience, so an ID token signed in. The service refuses every token that
is not an access token (core/auth.py; RFC 9068, section 4: the resource server "MUST verify that the "typ" header value is
"at+jwt" or "application/at+jwt" and reject tokens carrying any other value"); the local app now takes the same check.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from cmapi.core.approvals import Requirement, Slot
from cmapi.core.identity.claims import Identity, Person
from cmapi.core.identity.directory import InMemoryDirectory
from cmapi.core.identity.owners import ClientOwners
from conftest import person
from test_local_dry_run_613 import local  # noqa: F401 - a fixture

LEADS = "/cmapi/cmapi-platform-leads"           # examples/local/config/instance.yaml groupPath: /cmapi/cmapi-{name}
PAYMENTS = "/cmapi/team-payments"
REVIEW = Requirement("review", (Slot("platform-leads", 1, "review"),), False, 24, (), group_path="/cmapi/cmapi-{name}")
NS_YAML = "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: payments-dev\n  labels:\n    cmapi.net/team: payments\n"

SERVICE = person("svc-payments-ci", kind="service", client="svc-payments-ci", roles={"cmapi-requester"},
                 sub="sub-svc-payments-ci")
# bot-user files for ola as an automation account. Later the same account (the same sub) holds no automation role and is an
# approver: the ledger still knows it as the submitter.
BOT_FILING = person("bot-user", roles={"cmapi-automation", "cmapi-requester"}, client="cmapi-automation", employee_id=None)
BOT_DECIDING = person("bot-user", roles={"cmapi-approver"}, groups={LEADS}, client="cmapi-cli")
AMY = person("amy", roles={"cmapi-approver"}, groups={LEADS})                 # an owner of svc-payments-ci by username
KIM = person("kim", roles={"cmapi-approver"}, groups={LEADS, PAYMENTS})      # an owner of svc-payments-ci by group
LEE = person("lee", roles={"cmapi-approver"}, groups={LEADS})                 # owns nothing and filed nothing
PEOPLE = [Person(username=u, email=f"{u}@ephico2real.com", sub=f"sub-{u}", employee_id=e)
          for u, e in (("ola", "1001"), ("amy", "1002"), ("kim", "1004"), ("lee", "1005"))]


def as_(local, who):  # noqa: F811
    local.app.dependency_overrides[local.caller] = lambda: who
    return TestClient(local.app)


@pytest.fixture
def stack(local, monkeypatch):  # noqa: F811
    """The local app with a directory, svc-payments-ci owned by amy and by the group team-payments, and every new request
    under REVIEW (one platform lead, no self-approval: the local dev rules allow self-approval, under which neither check
    applies, in the service too)."""
    monkeypatch.setattr(local, "DIRECTORY", InMemoryDirectory(PEOPLE))
    monkeypatch.setattr(local.CFG, "client_owners", ClientOwners({"svc-payments-ci": ("amy", PAYMENTS)}))
    monkeypatch.setattr(local.CFG.approvals, "decide", lambda facts, **kw: REVIEW)
    local.GIT.read_folder.return_value = ({"clusters/OCP_LOCAL/namespaces/payments-dev/namespace.yaml": NS_YAML}, "sha")
    monkeypatch.setattr(local.RENDER, "render", lambda spec, previous: {"clusters/OCP_LOCAL/namespaces/x/a.yaml": "a"})
    before = set(local.REQS)
    yield local
    for rid in set(local.REQS) - before:
        r = local.REQS.pop(rid)
        local.LOCKS.pop((r.cluster_id, r.namespace), None)


def file_for_ola(local):  # noqa: F811
    """What `POST .../namespaces` with onBehalfOf files, past the plan: submit(), with the requester requester_for() gives."""
    p = {"spec": SimpleNamespace(namespace="payments-dev", request_id=None), "prev": {}, "requirement": REVIEW,
         "requester": local.requester_for(BOT_FILING, "ola"), "facts": {"team": "payments"}, "env": "dev"}
    return local.submit(BOT_FILING, "OCP_LOCAL", p, "create")


def refused(client, rid, verb):
    r = client.post(f"/api/v1/requests/{rid}:{verb}", json={} if verb == "approve" else {"comment": "no"})
    assert (r.status_code, r.json().get("code")) == (409, "self-approval"), (verb, r.text)


@pytest.mark.parametrize("verb", ["approve", "reject"])
def test_the_submitter_of_an_on_behalf_of_request_cannot_decide_it(stack, verb):
    r = file_for_ola(stack)
    assert r.state == stack.S.PENDING_APPROVAL and r.requester["requester"]["username"] == "ola"
    refused(as_(stack, BOT_DECIDING), r.id, verb)
    assert r.state == stack.S.PENDING_APPROVAL and r.ledger.entries == []
    # A lead who filed nothing decides it.
    assert as_(stack, LEE).post(f"/api/v1/requests/{r.id}:approve", json={}).json()["status"] == "approved"


@pytest.mark.parametrize("owner", [AMY, KIM], ids=["owner-by-username", "owner-by-group"])
@pytest.mark.parametrize("verb", ["approve", "reject"])
def test_an_owner_of_the_client_that_filed_it_cannot_decide_it(stack, owner, verb):
    """svc-payments-ci deletes in its own name (the local delete route); its owners are refused, as in the service (#789)."""
    out = as_(stack, SERVICE).delete("/api/v1/clusters/OCP_LOCAL/namespaces/payments-dev")
    assert out.status_code == 202, out.text
    r = stack.REQS[out.json()["requestId"]]
    assert r.state == stack.S.PENDING_APPROVAL
    refused(as_(stack, owner), r.id, verb)
    assert r.state == stack.S.PENDING_APPROVAL and r.ledger.entries == []
    assert as_(stack, LEE).post(f"/api/v1/requests/{r.id}:approve", json={}).json()["status"] == "approved"


@pytest.mark.parametrize("owner", [AMY, KIM], ids=["owner-by-username", "owner-by-group"])
def test_an_owner_cannot_decide_what_its_client_filed_with_a_token_that_names_no_person(stack, owner):
    """Keycloak's client-credentials token of a client without the `profile` scope has no preferred_username: it reads as kind
    user, and `azp` is still the client that sends (Identity.from_claims). Before the fix the request held no clientOwners,
    and each owner's :approve answered 200 (the review of #809)."""
    unnamed = Identity.from_claims({"sub": "0b6f3a52-5f0e-4c2e-9d57-2f1f6f8f1c11", "azp": SERVICE.client_id, "resource_access": {
        stack.AUDIENCE: {"roles": ["cmapi-automation", "cmapi-requester"]}}}, stack.AUDIENCE)
    assert (unnamed.kind, unnamed.named) == ("user", False)
    out = as_(stack, unnamed).delete("/api/v1/clusters/OCP_LOCAL/namespaces/payments-dev")
    assert out.status_code == 202, out.text
    r = stack.REQS[out.json()["requestId"]]
    refused(as_(stack, owner), r.id, "approve")
    assert r.state == stack.S.PENDING_APPROVAL and r.ledger.entries == []
    assert r.requester["clientOwners"] == {"client": SERVICE.client_id, "subs": [AMY.sub], "groups": [PAYMENTS]}
    assert as_(stack, LEE).post(f"/api/v1/requests/{r.id}:approve", json={}).json()["status"] == "approved"


def test_a_named_person_s_request_takes_no_owners_from_the_client_it_signs_in_with(stack, monkeypatch):
    """The owners are those of a client that sends for itself. A person who signs in through a client with an entry files
    their own request, and the entry's owner decides it."""
    monkeypatch.setattr(stack.CFG, "client_owners", ClientOwners({"cmapi-cli": ("amy",)}))
    ola = person("ola", roles={"cmapi-requester"}, client="cmapi-cli", employee_id="1001")
    out = as_(stack, ola).delete("/api/v1/clusters/OCP_LOCAL/namespaces/payments-dev")
    assert out.status_code == 202, out.text
    r = stack.REQS[out.json()["requestId"]]
    assert "clientOwners" not in r.requester
    assert as_(stack, AMY).post(f"/api/v1/requests/{r.id}:approve", json={}).json()["status"] == "approved"


def test_a_directory_that_is_down_refuses_the_client_s_request_and_files_nothing(stack):
    """The owners cannot be resolved, so nothing is filed without them: 503 idp-unavailable, as in the service
    (Pipeline.with_client_owners)."""
    stack.DIRECTORY.down = True
    before = set(stack.REQS)
    out = as_(stack, SERVICE).delete("/api/v1/clusters/OCP_LOCAL/namespaces/payments-dev")
    assert (out.status_code, out.json().get("code"), out.json().get("retryAfter")) == (503, "idp-unavailable", 30), out.text
    assert set(stack.REQS) == before


def test_an_owner_that_the_directory_does_not_know_refuses_the_client_s_request(stack, monkeypatch, caplog):
    """The entry is at fault, not the request: 500 internal-error, the cause in the log and not in the answer."""
    monkeypatch.setattr(stack.CFG, "client_owners", ClientOwners({"svc-payments-ci": ("amy", "kjm")}))
    before = set(stack.REQS)
    with caplog.at_level("ERROR", logger="cmapi.local"):
        out = as_(stack, SERVICE).delete("/api/v1/clusters/OCP_LOCAL/namespaces/payments-dev")
    assert (out.status_code, out.json().get("code")) == (500, "internal-error"), out.text
    assert "kjm" not in out.text and set(stack.REQS) == before
    assert any("client_owner_unknown" in r.getMessage() and "kjm" in r.getMessage() for r in caplog.records)


def test_the_views_keep_the_ledger_s_identifiers_out(stack):
    """The record now holds submittedBySub and clientOwners for the ledger; as in the service (public_record), no response
    shows them."""
    r = file_for_ola(stack)
    view = as_(stack, LEE).get(f"/api/v1/requests/{r.id}").json()["requester"]
    assert view["submittedBy"] == "bot-user" and "submittedBySub" not in view, view
    stack.LOCKS.clear()                     # the delete below is of the same namespace
    owned = as_(stack, SERVICE).delete("/api/v1/clusters/OCP_LOCAL/namespaces/payments-dev").json()["requester"]
    assert "clientOwners" not in owned, owned
    plan = {"changes": {}, "files": {}, "requester": stack.requester_for(BOT_FILING, "ola"), "requirement": REVIEW,
            "capacity": SimpleNamespace(status="fits", detail={})}
    assert "submittedBySub" not in stack.plan_view(plan)["requester"]


# ---------------------------------------------------------------------------------------------------- M2: the token's type

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(local, *, header_typ, claim_typ):  # noqa: F811
    now = int(time.time())
    claims = {"iss": local.ISSUER, "aud": [local.AUDIENCE], "sub": "sub-amy", "iat": now, "exp": now + 300, "azp": "cmapi-cli",
              "preferred_username": "amy", "resource_access": {local.AUDIENCE: {"roles": ["cmapi-viewer"]}}}
    if claim_typ is not None:
        claims["typ"] = claim_typ
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1", "typ": header_typ})


@pytest.fixture
def signed_in(local, monkeypatch):  # noqa: F811
    """The real `caller`, with the realm's signing key replaced by KEY."""
    local.app.dependency_overrides.clear()
    monkeypatch.setattr(local, "JWKS", SimpleNamespace(
        get_signing_key_from_jwt=lambda _t: SimpleNamespace(key=KEY.public_key())))
    return local


def me(local, bearer):  # noqa: F811
    return TestClient(local.app).get("/api/v1/me", headers={"Authorization": f"Bearer {bearer}"})


@pytest.mark.parametrize("header_typ,claim_typ", [("JWT", "ID"), ("JWT", None), ("JWT", "Refresh"), ("at+jwt", "ID")],
                         ids=["id-token", "no-type-claim", "refresh-type", "at+jwt-header-id-claim"])
def test_a_token_that_is_not_an_access_token_does_not_sign_in(signed_in, header_typ, claim_typ):
    r = me(signed_in, token(signed_in, header_typ=header_typ, claim_typ=claim_typ))
    assert (r.status_code, r.json().get("code"), r.json().get("detail")) == \
        (401, "unauthenticated", "Token is not an access token"), r.text


@pytest.mark.parametrize("header_typ,claim_typ", [("at+jwt", None), ("application/at+jwt", "Bearer"), ("JWT", "Bearer")],
                         ids=["rfc9068", "rfc9068-prefixed", "legacy"])
def test_an_access_token_signs_in(signed_in, header_typ, claim_typ):
    """The local Keycloak (26.0.7) writes the header JWT on every token, so the local instance.yaml accepts the legacy form."""
    r = me(signed_in, token(signed_in, header_typ=header_typ, claim_typ=claim_typ))
    assert (r.status_code, r.json()["username"]) == (200, "amy"), r.text


def test_the_legacy_form_follows_the_instance_setting(signed_in, monkeypatch):
    monkeypatch.setattr(signed_in, "LEGACY_TOKEN_TYPE", False)
    assert me(signed_in, token(signed_in, header_typ="JWT", claim_typ="Bearer")).status_code == 401
    assert me(signed_in, token(signed_in, header_typ="at+jwt", claim_typ=None)).status_code == 200
