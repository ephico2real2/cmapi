"""#789: an owner of a service client cannot approve or reject what that client filed.

docs/01, "Approval of record": the approver is "not an owner of the svc client that asked". instance.yaml
`identity.clientOwners` names the owners (the owner's decision on #789, 2026-12-01): a username, compared by the `sub` that the
directory gives when the client files, or a group of the approver's token. Before the fix `RequestRepo.ledger` gave the
ledger no owners, so an owner in an approving group approved (200) and rejected (200) what the client filed for jane.
"""
from __future__ import annotations

import shutil

import pytest
import structlog
from sqlalchemy import func, select

import cmapi.core.pipeline as pipeline_module
import cmapi.main as main_module
from cmapi.core.configfile import ConfigError
from cmapi.core.db.models import ChangeRequestRow
from cmapi.core.identity.claims import Person
from cmapi.core.identity.directory import CachedDirectory, InMemoryDirectory
from cmapi.core.identity.owners import ClientOwners
from cmapi.main import check_client_owners
from conftest import build_world
from test_flow import auth
from test_reject_decision_779_780 import BIG, PLATFORM, pending, recorded, status
from test_review_c_authz import strict

SVC_USER = "service-account-svc-payments-ci"
SVC = dict(roles=["cmapi-requester"], client="svc-payments-ci", employee_id=None)
TEAM = "/cmapi/team-payments"
KIM = dict(roles=["cmapi-approver"], groups=[PLATFORM], sub="sub-kim")            # an owner of svc-payments-ci by username
BOB = dict(roles=["cmapi-approver"], groups=[PLATFORM, TEAM], sub="sub-bob")      # an owner by the group TEAM
AMY = dict(roles=["cmapi-approver"], groups=[PLATFORM], sub="sub-amy")            # an approver who owns nothing


def people(ctx, *, down: bool = False) -> InMemoryDirectory:
    directory = InMemoryDirectory([Person(username="jane", email="jane@ephico2real.com", sub="sub-jane"),
                                   Person(username="kim", email="kim@ephico2real.com", sub="sub-kim")])
    directory.down = down
    ctx.directory = ctx.pipeline.directory = CachedDirectory(directory)
    return directory


def owned(ctx, *entries: str) -> None:
    ctx.cfg.client_owners, problems = ClientOwners.parse({"svc-payments-ci": list(entries)})
    assert problems == []


def for_jane(client, keys, namespace: str) -> str:
    """svc-payments-ci files a request for jane (onBehalfOf) that needs one approval of approver-platform."""
    return pending(client, keys, namespace=namespace, who=(SVC_USER, SVC), onBehalfOf="jane")


def stored(ctx, rid: str) -> dict:
    with ctx.db.session() as s:
        return s.scalars(select(ChangeRequestRow.requester).where(ChangeRequestRow.request_id == rid)).one()


@pytest.fixture
def owner_log(monkeypatch) -> list[dict]:
    """What pipeline.py and main.py log, on a logger of their own (the reason is test_jwks_skip_bad_key_656.auth_log's)."""
    capture = structlog.testing.LogCapture()
    logger = structlog.wrap_logger(structlog.ReturnLogger(), wrapper_class=structlog.BoundLogger, processors=[capture],
                                   cache_logger_on_first_use=False)
    monkeypatch.setattr(main_module, "log", logger)
    monkeypatch.setattr(pipeline_module, "log", logger)
    return capture.entries


@pytest.mark.parametrize("owner,name,who", [("kim", "kim", KIM), (TEAM, "bob", BOB)], ids=["by-username", "by-group"])
def test_an_owner_of_the_client_cannot_approve_or_reject_what_it_filed_for_someone(world, owner, name, who):
    """#789's proof. Before the fix: :approve answered 200 (the request became approved) and :reject 200 (rejected)."""
    client, ctx, git, kube, validator, keys = world
    strict(ctx)
    people(ctx)
    owned(ctx, owner)
    first, second = for_jane(client, keys, "payments-batch"), for_jane(client, keys, "payments-other")
    assert stored(ctx, first)["clientOwners"] == {"client": "svc-payments-ci", "subs": ["sub-kim"] if owner == "kim" else [],
                                                  "groups": [TEAM] if owner == TEAM else []}
    before = recorded(ctx, first)
    r = client.post(f"/api/v1/requests/{first}:approve", json={}, headers=auth(keys, name, **who))
    assert (r.status_code, r.json()["code"]) == (409, "self-approval"), r.text
    assert "client owner" in r.json()["detail"]
    assert recorded(ctx, first) == before and status(client, keys, first) == "pending_approval"
    before = recorded(ctx, second)
    r = client.post(f"/api/v1/requests/{second}:reject", json={"comment": "no"}, headers=auth(keys, name, **who))
    assert (r.status_code, r.json()["code"]) == (409, "self-approval"), r.text
    assert recorded(ctx, second) == before and status(client, keys, second) == "pending_approval"
    # The refusal is the owner's only: an approver of the same group who owns nothing decides both.
    assert client.post(f"/api/v1/requests/{first}:approve", json={}, headers=auth(keys, "amy", **AMY)).json()["status"] == "approved"
    r = client.post(f"/api/v1/requests/{second}:reject", json={"comment": "no"}, headers=auth(keys, "amy", **AMY))
    assert r.json()["status"] == "rejected", r.text


def test_the_owners_stay_out_of_every_response(world):
    """clientOwners is the ledger's, like submittedBySub: neither the plan's answer nor the request's view shows it."""
    client, ctx, git, kube, validator, keys = world
    people(ctx)
    owned(ctx, "kim", TEAM)
    r = client.post("/api/v1/clusters/CRC/namespaces", json={**BIG, "onBehalfOf": "jane"}, headers=auth(keys, SVC_USER, **SVC))
    assert r.status_code == 202, r.text
    rid = r.json()["requestId"]
    assert "clientOwners" in stored(ctx, rid) and "submittedBySub" in stored(ctx, rid)
    for body in (r.json(), client.get(f"/api/v1/requests/{rid}", headers=auth(keys, "amy", **AMY)).json()):
        assert set(body["requester"]) == {"requester", "automated", "submittedBy", "submittedByClient"}, body["requester"]


def test_an_owner_decides_where_the_rule_allows_self_approval(world):
    """selfApproval: true lets the requester and the submitter decide; it lets the client's owners decide too."""
    client, ctx, git, kube, validator, keys = world
    people(ctx)
    owned(ctx, "kim")
    rid = for_jane(client, keys, "payments-batch")
    r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, "kim", **KIM))
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text


def test_the_owners_are_those_of_the_time_it_was_filed(world):
    """A change of identity.clientOwners after a request was filed does not move who may decide it: the owners are stored."""
    client, ctx, git, kube, validator, keys = world
    strict(ctx)
    people(ctx)
    owned(ctx, "kim")
    rid = for_jane(client, keys, "payments-batch")
    owned(ctx)                                                   # the entry emptied after the filing
    r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, "kim", **KIM))
    assert (r.status_code, r.json()["code"]) == (409, "self-approval"), r.text


def test_a_username_the_directory_does_not_know_refuses_the_request(world, owner_log):
    """An owner that cannot be resolved is never dropped: 500 internal-error, nothing filed, and the log names it."""
    client, ctx, git, kube, validator, keys = world
    people(ctx)
    owned(ctx, "kim", "kjm")
    r = client.post("/api/v1/clusters/CRC/namespaces", json={**BIG, "onBehalfOf": "jane"}, headers=auth(keys, SVC_USER, **SVC))
    assert (r.status_code, r.json()["code"]) == (500, "internal-error"), r.text
    assert "kjm" not in r.text
    with ctx.db.session() as s:
        assert s.scalar(select(func.count()).select_from(ChangeRequestRow)) == 0
    assert [e for e in owner_log if e["event"] == "client_owner_unknown"] == [
        {"event": "client_owner_unknown", "log_level": "error", "client_id": "svc-payments-ci", "username": "kjm",
         "directory": True}]


def test_a_directory_that_cannot_be_reached_is_idp_unavailable(world):
    """Keycloak down and the name not cached: 503 idp-unavailable with retryAfter, for an owner and for onBehalfOf alike.
    Before the fix the onBehalfOf lookup's DirectoryUnavailable escaped every handler: 500 internal-error."""
    client, ctx, git, kube, validator, keys = world
    people(ctx, down=True)
    for entries in (("kim",), ()):
        owned(ctx, *entries)
        r = client.post("/api/v1/clusters/CRC/namespaces", json={**BIG, "onBehalfOf": "jane"}, headers=auth(keys, SVC_USER, **SVC))
        assert (r.status_code, r.json()["code"], r.json()["retryAfter"]) == (503, "idp-unavailable", 30), r.text


def test_a_client_without_an_entry_is_allowed_and_named_once(world, owner_log):
    """The owner's decision: a client that sends onBehalfOf with no entry keeps the rule from before (no owners) and is
    named in a warning, once in each process."""
    client, ctx, git, kube, validator, keys = world
    strict(ctx)
    people(ctx)
    first, second = for_jane(client, keys, "payments-batch"), for_jane(client, keys, "payments-other")
    assert "clientOwners" not in stored(ctx, first)
    assert client.post(f"/api/v1/requests/{first}:approve", json={}, headers=auth(keys, "kim", **KIM)).status_code == 200
    assert [e["client_ids"] for e in owner_log if e["event"] == "client_without_owners"] == [["svc-payments-ci"]]
    assert status(client, keys, second) == "pending_approval"


def test_the_start_names_each_known_client_without_an_entry_and_each_unknown_username(world, owner_log):
    """At the start cmapi knows the clients that the auto-approval policies name and those that filed for another person
    before; each without an entry is named. A username the directory does not know is named as an error."""
    client, ctx, git, kube, validator, keys = world
    people(ctx)
    svc_ops = dict(roles=["cmapi-requester"], client="svc-ops-bot", employee_id=None)
    pending(client, keys, who=("service-account-svc-ops-bot", svc_ops), onBehalfOf="jane")   # a client that filed before
    owner_log.clear()
    check_client_owners(ctx)
    assert [(e["event"], e["client_ids"]) for e in owner_log if e["event"] == "client_without_owners"] == [
        ("client_without_owners", ["svc-ops-bot", "svc-payments-ci"])]
    owner_log.clear()
    ctx.cfg.client_owners, _ = ClientOwners.parse({"svc-payments-ci": ["kim", "kjm"], "svc-ops-bot": [TEAM]})
    check_client_owners(ctx)
    assert [(e["event"], e.get("client_id"), e.get("username")) for e in owner_log] == [
        ("client_owner_unknown", "svc-payments-ci", "kjm")]


def test_usernames_without_a_directory_stop_the_start(test_config, keys, monkeypatch, tmp_path):
    """A username is compared by its sub, which only the directory gives: with no directory the start stops, naming it."""
    d = tmp_path / "config"
    shutil.copytree(test_config, d)
    lines = (d / "instance.yaml").read_text().splitlines(keepends=True)
    at = next(i for i, line in enumerate(lines) if line.startswith("    groupPath: "))
    lines.insert(at + 1, "    clientOwners: {svc-payments-ci: [kim, /cmapi/team-payments]}\n")
    (d / "instance.yaml").write_text("".join(lines))
    with pytest.raises(ConfigError, match=r"identity.clientOwners names usernames \(svc-payments-ci\)"):
        with build_world(d, keys, monkeypatch):
            pass
