"""#811 in the local reference app (examples/local/app.py): a decision is a person's, as in the service.

Before the fix the local `:approve` took a service client's approval (the ledger had no such check), and the local `:reject`
checked the permission only, so a service, or an approver in no approving group of the request, ended any pending request.
The local `:reject` now takes the ledger's checks of an approval, as the service's has since #779.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from cmapi.core.approvals import ApprovalLedger, Requirement, Slot
from cmapi.core.identity.claims import Identity
from conftest import person
from test_local_dry_run_613 import local  # noqa: F401 - a fixture

PLATFORM = "/cmapi/cmapi-approver-platform"            # examples/local/config/instance.yaml groupPath: /cmapi/cmapi-{name}
SERVICE = person("svc-reviewer", kind="service", client="svc-reviewer", roles={"cmapi-approver"}, groups={PLATFORM})
AUTOMATION = person("bot-user", roles={"cmapi-automation", "cmapi-approver"}, groups={PLATFORM}, client="cmapi-automation")
AMY = person("amy", roles={"cmapi-approver"}, groups={PLATFORM})
OPAL = person("opal", roles={"cmapi-approver"}, groups={"/cmapi/cmapi-approver-prod"})


@pytest.fixture
def pending(local):  # noqa: F811 - the fixture above
    rule = Requirement("review", (Slot("approver-platform", 1, "review"),), False, 24, (), group_path="/cmapi/cmapi-{name}")
    r = local.Req(id="req-811", cluster_id="OCP_LOCAL", namespace="payments-dev", env="dev", action="create",
                  plugin="namespaces", state=local.S.PENDING_APPROVAL, spec=None, files={}, hash="h", requirement=rule,
                  ledger=ApprovalLedger(rule, requester_sub="sub-ola"), requester={"requester": {"username": "ola"}}, team=None)
    local.REQS[r.id] = r
    local.LOCKS[(r.cluster_id, r.namespace)] = r.id
    yield r
    local.REQS.pop(r.id, None)
    local.LOCKS.pop((r.cluster_id, r.namespace), None)


def as_(local, who):  # noqa: F811
    local.app.dependency_overrides[local.caller] = lambda: who
    return TestClient(local.app)


@pytest.mark.parametrize("who", [SERVICE, AUTOMATION], ids=["service-client", "automation-account"])
def test_a_service_or_an_automation_account_cannot_approve_or_reject(local, pending, who):  # noqa: F811
    client = as_(local, who)
    for verb, body in (("approve", {}), ("reject", {"comment": "no"})):
        r = client.post(f"/api/v1/requests/{pending.id}:{verb}", json=body)
        assert (r.status_code, r.json().get("code")) == (403, "person-required"), (verb, r.text)
    assert pending.state == local.S.PENDING_APPROVAL and pending.ledger.entries == [] and pending.events == []
    assert as_(local, who).get("/api/v1/requests?approver=me").json()["items"] == []
    assert [x["requestId"] for x in as_(local, AMY).get("/api/v1/requests?approver=me").json()["items"]] == [pending.id]
    r = as_(local, AMY).post(f"/api/v1/requests/{pending.id}:approve", json={})
    assert (r.status_code, r.json()["status"]) == (200, "approved"), r.text


def test_a_person_with_onboarding_decides_locally(local, pending):  # noqa: F811
    """#841: examples/local/config/instance.yaml names the bot role, not cmapi-onboarding, as its automation role."""
    kim = person("kim", roles={"cmapi-onboarding", "cmapi-approver"}, groups={PLATFORM})
    r = as_(local, kim).post(f"/api/v1/requests/{pending.id}:approve", json={})
    assert (r.status_code, r.json().get("status")) == (200, "approved"), r.text


def test_the_local_reject_takes_the_checks_of_an_approval(local, pending):  # noqa: F811
    """An approver in no approving group of the request cannot veto it (#779), and a person of the group still rejects."""
    r = as_(local, OPAL).post(f"/api/v1/requests/{pending.id}:reject", json={"comment": "no"})
    assert (r.status_code, r.json().get("code")) == (403, "not-eligible"), r.text
    assert pending.state == local.S.PENDING_APPROVAL
    r = as_(local, AMY).post(f"/api/v1/requests/{pending.id}:reject", json={"comment": "too big"})
    assert (r.status_code, r.json()["status"]) == (200, "rejected"), r.text


def test_a_token_that_names_no_person_decides_nothing(local, pending):  # noqa: F811
    """A client-credentials token of a client without Keycloak's `profile` scope has no preferred_username: it reads as kind
    user, with the service account's roles and groups. Before the review fix of #826 it approved here."""
    unnamed = Identity.from_claims({"sub": "0b6f3a52-5f0e-4c2e-9d57-2f1f6f8f1c11", "azp": "svc-reviewer", "groups": [PLATFORM],
                                    "resource_access": {"cmapi-nonprod": {"roles": ["cmapi-approver"]}}}, "cmapi-nonprod")
    assert unnamed.kind == "user"
    client = as_(local, unnamed)
    for verb, body in (("approve", {}), ("reject", {"comment": "no"})):
        r = client.post(f"/api/v1/requests/{pending.id}:{verb}", json=body)
        assert (r.status_code, r.json().get("code")) == (403, "person-required"), (verb, r.text)
    assert pending.state == local.S.PENDING_APPROVAL and pending.ledger.entries == [] and pending.events == []
    assert client.get("/api/v1/requests?approver=me").json()["items"] == []
