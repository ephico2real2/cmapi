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


def test_a_refusal_records_automation_by_the_default_role(world):
    """The third reader of the setting, the refusal's audit row (core/rejections.py, _store_refusal), with no key in the
    instance: the bot role makes the caller automated there too, and cmapi-onboarding does not."""
    from sqlalchemy import select
    from cmapi.core.db.models import PolicyRejectionRow

    client, ctx, git, kube, validator, keys = world
    ctx.cfg.raw_instance["instance"].setdefault("identity", {}).pop("automationRoles", None)
    for who, namespace in ((KIM, "kube-person"), (BOT, "kube-bot")):
        r = file(client, keys, who, namespace)
        assert (r.status_code, r.json().get("code")) == (422, "reserved-namespace"), r.text
    with ctx.db.session() as s:
        rows = s.execute(select(PolicyRejectionRow.username, PolicyRejectionRow.automated)
                         .where(PolicyRejectionRow.namespace.in_(["kube-person", "kube-bot"]))).all()
    assert dict(rows) == {KIM[0]: False, BOT[0]: True}


def test_a_service_account_token_from_before_the_sync_is_still_a_bot(world):
    """The upgrade's order (docs/18, "Upgrading to the bot role"): the new API may serve a realm that the sync has not
    reached, or a token signed before it. The automation client's service account then holds cmapi-onboarding and no bot
    role. It is a service client by its name, so it files as automation, and with an approver's role and group it still
    decides nothing (#811). So the two clients' service accounts need no wait for a token's lifetime."""
    client, ctx, git, kube, validator, keys = world
    before_sync = (SERVICE_ACCOUNT[0], {**SERVICE_ACCOUNT[1], "roles": ["cmapi-onboarding"]})
    r = file(client, keys, before_sync, "bot-before-sync")
    assert r.status_code == 202 and r.json()["requester"]["automated"] is True, r.text
    rid = pending(client, keys)
    approver = (SERVICE_ACCOUNT[0], {**SERVICE_ACCOUNT[1], "roles": ["cmapi-onboarding", "cmapi-approver"], "groups": [PLATFORM]})
    r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, approver[0], **approver[1]))
    assert (r.status_code, r.json().get("code")) == (403, "person-required"), r.text


def upgrade_note() -> str:
    """docs/18, "Upgrading to the bot role": what an operator runs is tested as the document has it."""
    from pathlib import Path

    guide = Path(__file__).resolve().parents[3] / "docs/18-configuration.md"
    return guide.read_text().split("### Upgrading to the bot role", 1)[1].split("\n### ", 1)[0]


def test_the_upgrade_note_waits_for_the_realm_token_lifetime():
    """A bot's token from before its grant has no bot role, and the new API reads it as a person's until it expires. So
    the note has the operator wait for a token's lifetime, and names the number that the realm files set. Before the fix
    the note named no wait."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    lifespans = {re.search(r"accessTokenLifespan: (\d+)", (root / path).read_text()).group(1)
                 for path in ("deploy/helm/cmapi/templates/keycloak-realm.yaml",
                              "deploy/manifests/environments/crc/realm/10-realm-import.yaml")}
    assert len(lifespans) == 1, lifespans
    note = " ".join(upgrade_note().split())
    assert f"`accessTokenLifespan`, {lifespans.pop()} seconds in cmapi's realm" in note
    assert "wait for the lifetime of an access token, and only then roll out the new API" in note


def test_the_upgrade_inventory_reads_each_page_and_stops_on_an_error():
    """The note's shell block, run as it is written against a stub curl. Keycloak answers 100 holders at most for a call
    (Constants.DEFAULT_MAX_RESULTS, 26.6.4), so a bot past the first page was missed, and a 403 printed nothing and
    ended 0. Before the fix: one call for each role, no `first`, and `curl -s` with no check of the answer."""
    import shutil
    import subprocess
    from textwrap import dedent

    if not shutil.which("jq"):
        pytest.skip("the note's block needs jq")
    block = dedent(upgrade_note().split("```bash\n", 1)[1].split("```", 1)[0])
    # The last argument is the URL. Each page holds one entry; a page past the last is empty. No network, no credential.
    stub = dedent("""
        KC=https://keycloak.invalid CLIENT_UUID=aud ADMIN_TOKEN=stub
        curl() {
          case "${!#}" in
            */users\\?first=0\\&*) echo '[{"username":"first"}]' ;;
            */users\\?first=1\\&*) echo '[{"username":"second"}]' ;;
            */cmapi-onboarding/groups\\?first=0\\&*) echo '[{"path":"/cmapi/app-cmapi-rbac-onboarding"}]' ;;
            *) echo '[]' ;;
          esac
        }
        """)
    ok = subprocess.run(["bash", "-c", stub + block], capture_output=True, text=True)
    assert ok.returncode == 0, ok.stderr
    assert ok.stdout.splitlines() == ["cmapi-onboarding\tusers\tfirst", "cmapi-onboarding\tusers\tsecond",
                                      "cmapi-onboarding\tgroups\t/cmapi/app-cmapi-rbac-onboarding",
                                      "cmapi-automation\tusers\tfirst", "cmapi-automation\tusers\tsecond"]
    for label, broken in (("curl fails", "curl() { return 22; }\n"),
                          ("the answer is not a list", "curl() { echo '{\"error\":\"HTTP 403 Forbidden\"}'; }\n")):
        r = subprocess.run(["bash", "-c", stub + broken + block], capture_output=True, text=True)
        assert r.returncode != 0 and r.stdout == "", (label, r.stdout, r.stderr)


def test_the_upgrade_inventory_leaves_out_the_inverse_of_a_revert(world):
    """The note's SQL, run as it is written. The worker writes the inverse request of a revert as automated, for the
    person who called :revert (jobs/open_pr.py, open_revert): kind user, no submittedByClient. Before the fix the query
    listed that person as an account that a role had made automation."""
    client, ctx, git, kube, validator, keys = world
    query = upgrade_note().split("```sql\n", 1)[1].split("```", 1)[0]
    # A table of the same name for this one statement: a person's revert, a bot's own filing, a bot's filing for a person,
    # a service client's filing and a person's own.
    rows = """
        WITH change_requests(reason, requester, created_at) AS (VALUES
            ('revert', '{"automated":true,"requester":{"kind":"user","username":"ola"},"submittedBy":"opal"}'::jsonb, now()),
            (NULL, '{"automated":true,"requester":{"kind":"user","username":"bot-user"}}'::jsonb, now()),
            (NULL, '{"automated":true,"requester":{"kind":"user","username":"jane"},"submittedBy":"bot-user"}'::jsonb, now()),
            (NULL, '{"automated":true,"requester":{"kind":"user","username":"jane"},"submittedBy":"svc-payments-ci","submittedByClient":"svc-payments-ci"}'::jsonb, now()),
            (NULL, '{"automated":false,"requester":{"kind":"user","username":"kim"}}'::jsonb, now()))
    """
    with ctx.db.session() as s:
        found = s.connection().exec_driver_sql(rows + query).all()
    assert [(caller, requests) for caller, requests, _ in found] == [("bot-user", 2)]
