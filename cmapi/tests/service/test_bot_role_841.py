"""#841: the bot role. Only `cmapi-automation` makes an account an automation account; `cmapi-onboarding` is a person's role.

Before the fix `identity.automationRoles` defaulted to [cmapi-onboarding], and docs/01 gives that role to people (directly or
through /cmapi/app-cmapi-rbac-onboarding) as well as to bots. So a person with onboarding skipped the employee-ID check, could
send onBehalfOf, and since #811 got 403 `person-required` on `:approve` and `:reject` even in an approving group.

The owner's decision of 2026-12-02: a separate bot role, granted only to bot service accounts, is the default automationRoles,
and people keep cmapi-onboarding as an ordinary create-only role. The owner's rule on the same day: "The greater permission
should supersede." Permissions from roles only add up; holding a lesser role never takes one away. #811 stands: a bot decides
no request, since docs/01 has a decision take the approver's own token. The record: docs/reviews/2026-12-02-issue-841/README.md.
"""
from __future__ import annotations

import pytest

from cmapi.core.authz import ROLE_PERMISSIONS
from cmapi.core.identity.claims import Person
from cmapi.core.identity.directory import CachedDirectory, InMemoryDirectory
from test_flow import NS, auth
from test_reject_decision_779_780 import PLATFORM, pending, recorded, status

# A person who onboards and approves for the platform group: an employee ID, the portal, no bot role.
KIM = ("kim", dict(roles=["cmapi-onboarding", "cmapi-approver"], groups=[PLATFORM], sub="sub-kim"))
# A person holding three roles: what they may do is the union of the three.
LEE = ("lee", dict(roles=["cmapi-onboarding", "cmapi-approver", "cmapi-requester"], groups=[PLATFORM], sub="sub-lee"))
# A bot: a local account such as bot-user, signed in through the client cmapi-automation, with the bot role and no employee
# ID. It also holds the approver role and the approving group, so only its being a bot can refuse its decision.
BOT = ("bot-user", dict(roles=["cmapi-automation", "cmapi-approver"], groups=[PLATFORM], sub="sub-bot", employee_id=None,
                        client="cmapi-automation"))
# The automation client's own service account, as the realm import sets it up: the bot role and nothing else.
SERVICE_ACCOUNT = ("service-account-cmapi-automation", dict(roles=["cmapi-automation"], sub="sub-sa-automation",
                                                            employee_id=None, client="cmapi-automation"))


def file(client, keys, who, namespace: str, **extra):
    return client.post("/api/v1/clusters/CRC/namespaces", json={**NS, "namespace": namespace, **extra},
                       headers=auth(keys, who[0], **who[1]))


def with_jane(ctx) -> None:
    ctx.pipeline.directory = CachedDirectory(InMemoryDirectory([Person(username="jane", email="jane@ephico2real.com",
                                                                       sub="sub-jane")]))


def test_a_person_with_onboarding_and_an_approving_group_approves_and_rejects(world):
    """Before the fix: 403 person-required on both, because cmapi-onboarding made kim an automation account."""
    client, ctx, git, kube, validator, keys = world
    rid = pending(client, keys)
    r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, KIM[0], **KIM[1]))
    assert (r.status_code, r.json().get("status")) == (200, "approved"), r.text
    assert [row[:3] for row in recorded(ctx, rid)[2]] == [("sub-kim", "approve", "approver-platform")]
    rid = pending(client, keys, namespace="payments-batch2")
    r = client.post(f"/api/v1/requests/{rid}:reject", json={"comment": "too big"}, headers=auth(keys, KIM[0], **KIM[1]))
    assert (r.status_code, r.json().get("status")) == (200, "rejected"), r.text


def test_the_greater_permission_supersedes(world):
    """The owner's rule: a person holding onboarding, approver and requester has the union of the three roles' permissions,
    approves as an approver, and files as a person. Before the fix onboarding made lee automated: the filing recorded
    automated true and the approval answered 403 person-required."""
    client, ctx, git, kube, validator, keys = world
    me = client.get("/api/v1/me", headers=auth(keys, LEE[0], **LEE[1])).json()
    union = ROLE_PERMISSIONS["cmapi-onboarding"] | ROLE_PERMISSIONS["cmapi-approver"] | ROLE_PERMISSIONS["cmapi-requester"]
    assert set(me["access"]["permissions"]) == union, me["access"]
    r = file(client, keys, LEE, "lee-dev")
    assert r.status_code == 202 and r.json()["requester"]["automated"] is False, r.text
    rid = pending(client, keys)
    r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, LEE[0], **LEE[1]))
    assert (r.status_code, r.json().get("status")) == (200, "approved"), r.text


def test_a_person_with_onboarding_cannot_send_on_behalf_of(world):
    """A person calls as themselves (core/identity/checks.py). Before the fix: 202, filed by kim for jane as automation."""
    client, ctx, git, kube, validator, keys = world
    with_jane(ctx)
    r = file(client, keys, KIM, "kim-for-jane", onBehalfOf="jane")
    assert (r.status_code, r.json().get("code")) == (422, "on-behalf-of-not-allowed"), r.text


def test_a_person_with_onboarding_needs_an_employee_id(world):
    """The instance requires one (identity.requireEmployeeId). Before the fix: 202, onboarding exempted kim."""
    client, ctx, git, kube, validator, keys = world
    r = file(client, keys, (KIM[0], {**KIM[1], "employee_id": None}), "kim-no-id")
    assert (r.status_code, r.json().get("code")) == (422, "identity-incomplete"), r.text


@pytest.mark.parametrize("bot", [BOT, SERVICE_ACCOUNT], ids=["bot-account", "service-account"])
def test_the_bot_role_is_automated(world, bot):
    """The bot role creates as onboarding does, with no employee ID, may file for a person, and decides no request (#811).
    Before the fix the instance named no such role and no built-in role was called cmapi-automation: 403 forbidden."""
    client, ctx, git, kube, validator, keys = world
    with_jane(ctx)
    r = file(client, keys, bot, "bot-made")
    assert r.status_code == 202 and r.json()["requester"]["automated"] is True, r.text
    r = file(client, keys, bot, "bot-for-jane", onBehalfOf="jane")
    assert r.status_code == 202, r.text
    assert r.json()["requester"]["requester"]["username"] == "jane" and r.json()["requester"]["automated"] is True, r.text


def test_the_bot_role_decides_no_request(world):
    client, ctx, git, kube, validator, keys = world
    rid = pending(client, keys)
    before = recorded(ctx, rid)
    for verb in ("approve", "reject"):
        r = client.post(f"/api/v1/requests/{rid}:{verb}", json={"comment": "decided by a bot"},
                        headers=auth(keys, BOT[0], **BOT[1]))
        assert (r.status_code, r.json().get("code")) == (403, "person-required"), (verb, r.text)
        assert recorded(ctx, rid) == before and status(client, keys, rid) == "pending_approval", verb


def test_an_instance_that_names_no_automation_roles_reads_the_bot_role(world):
    """The default, DEFAULT_AUTOMATION_ROLES, through the one reading of the setting (automation_roles_of): the pipeline's
    requester check and the decision routes. Before the fix two of those readers named cmapi-onboarding themselves."""
    client, ctx, git, kube, validator, keys = world
    ctx.cfg.raw_instance["instance"].setdefault("identity", {}).pop("automationRoles", None)
    r = file(client, keys, BOT, "bot-default")
    assert r.status_code == 202 and r.json()["requester"]["automated"] is True, r.text
    r = file(client, keys, KIM, "kim-default")
    assert r.status_code == 202 and r.json()["requester"]["automated"] is False, r.text
    rid = pending(client, keys)
    assert client.post(f"/api/v1/requests/{rid}:approve", json={},
                       headers=auth(keys, BOT[0], **BOT[1])).json().get("code") == "person-required"
    r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, KIM[0], **KIM[1]))
    assert (r.status_code, r.json().get("status")) == (200, "approved"), r.text


def test_an_instance_that_set_automation_roles_keeps_its_value(world):
    """The upgrade does not rewrite an instance's own setting: one that still names cmapi-onboarding keeps reading its
    holders as automation until its operator changes it (docs/18, "Upgrading to the bot role")."""
    client, ctx, git, kube, validator, keys = world
    ctx.cfg.raw_instance["instance"].setdefault("identity", {})["automationRoles"] = ["cmapi-onboarding"]
    r = file(client, keys, KIM, "kim-kept")
    assert r.status_code == 202 and r.json()["requester"]["automated"] is True, r.text
    rid = pending(client, keys)
    r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, KIM[0], **KIM[1]))
    assert (r.status_code, r.json().get("code")) == (403, "person-required"), r.text
