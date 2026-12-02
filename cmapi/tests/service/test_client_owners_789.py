"""#789: an owner of a service client cannot approve or reject what that client filed.

docs/01, "Approval of record": the approver is "not an owner of the svc client that asked". instance.yaml
`identity.clientOwners` names the owners (the owner's decision on #789, 2026-12-01): a username, compared by the `sub` that the
directory gives when the client files, or a group of the approver's token. Before the fix `RequestRepo.ledger` gave the
ledger no owners, so an owner in an approving group approved (200) and rejected (200) what the client filed for jane.
"""
from __future__ import annotations

import shutil

import httpx
import pytest
import structlog
from sqlalchemy import func, select

import cmapi.core.pipeline as pipeline_module
import cmapi.main as main_module
from cmapi.core.configfile import ConfigError
from cmapi.core.db.models import ChangeRequestRow
from cmapi.core.context import _http_for_directory
from cmapi.core.db.repo import JobRepo, RequestRepo
from cmapi.core.identity.claims import Identity, Person
from cmapi.core.identity.directory import CachedDirectory, InMemoryDirectory
from cmapi.core.identity.keycloak_admin import KeycloakAdminDirectory
from cmapi.core.identity.owners import ClientOwners
from cmapi.core.operations import WORKFLOWS_CLIENT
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


DECISIONS = {"approve": ({}, "approved"), "reject": ({"comment": "no"}, "rejected")}


@pytest.mark.parametrize("verb", list(DECISIONS))
@pytest.mark.parametrize("owner,name,who", [("kim", "kim", KIM), (TEAM, "bob", BOB)], ids=["by-username", "by-group"])
def test_an_owner_of_the_client_cannot_approve_or_reject_what_it_filed_for_someone(world, owner, name, who, verb):
    """#789's proof. Before the fix: :approve answered 200 (the request became approved), and :reject 200 (rejected)."""
    client, ctx, git, kube, validator, keys = world
    strict(ctx)
    people(ctx)
    owned(ctx, owner)
    rid = for_jane(client, keys, "payments-batch")
    assert stored(ctx, rid)["clientOwners"] == {"client": "svc-payments-ci", "subs": ["sub-kim"] if owner == "kim" else [],
                                                "groups": [TEAM] if owner == TEAM else []}
    body, decided = DECISIONS[verb]
    before = recorded(ctx, rid)
    r = client.post(f"/api/v1/requests/{rid}:{verb}", json=body, headers=auth(keys, name, **who))
    assert (r.status_code, r.json().get("code")) == (409, "self-approval"), r.text
    assert "client owner" in r.json()["detail"]
    assert recorded(ctx, rid) == before and status(client, keys, rid) == "pending_approval"
    # The refusal is the owner's only: an approver of the same group who owns nothing decides it.
    r = client.post(f"/api/v1/requests/{rid}:{verb}", json=body, headers=auth(keys, "amy", **AMY))
    assert r.json()["status"] == decided, r.text


def test_the_owners_stay_out_of_every_response(world):
    """clientOwners is the ledger's, like submittedBySub: neither the plan's answer nor the request's view shows it."""
    client, ctx, git, kube, validator, keys = world
    people(ctx)
    owned(ctx, "kim", TEAM)
    r = client.post("/api/v1/clusters/CRC/namespaces", json={**BIG, "onBehalfOf": "jane"}, headers=auth(keys, SVC_USER, **SVC))
    assert r.status_code == 202, r.text
    rid = r.json()["requestId"]
    assert "clientOwners" in stored(ctx, rid) and "submittedBySub" in stored(ctx, rid)
    preview = client.post("/api/v1/clusters/CRC/namespaces?dryRun=true",
                          json={**BIG, "namespace": "payments-preview", "onBehalfOf": "jane"},
                          headers=auth(keys, SVC_USER, **SVC))
    assert preview.status_code == 200, preview.text
    for body in (preview.json(), r.json(), client.get(f"/api/v1/requests/{rid}", headers=auth(keys, "amy", **AMY)).json()):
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
    assert (r.status_code, r.json().get("code")) == (409, "self-approval"), r.text


def test_a_username_the_directory_does_not_know_refuses_the_request(world, owner_log):
    """An owner that cannot be resolved is never dropped: 500 internal-error, nothing filed, and the log names it."""
    client, ctx, git, kube, validator, keys = world
    people(ctx)
    owned(ctx, "kim", "kjm")
    r = client.post("/api/v1/clusters/CRC/namespaces", json={**BIG, "onBehalfOf": "jane"}, headers=auth(keys, SVC_USER, **SVC))
    assert (r.status_code, r.json().get("code")) == (500, "internal-error"), r.text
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
    for entries, delegation in ((("kim",), {}), ((), {"onBehalfOf": "jane"})):
        owned(ctx, *entries)
        r = client.post("/api/v1/clusters/CRC/namespaces", json={**BIG, **delegation}, headers=auth(keys, SVC_USER, **SVC))
        assert (r.status_code, r.json().get("code"), r.json().get("retryAfter")) == (503, "idp-unavailable", 30), r.text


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


@pytest.mark.parametrize("failure", ["connect", "gateway", "rate-limit", "empty"])
def test_a_keycloak_that_is_down_is_idp_unavailable_through_the_real_http_call(world, monkeypatch, owner_log, failure):
    """#798 through the directory that the API pods use (KeycloakAdminDirectory over httpx), where the tests above use
    InMemoryDirectory: a refused connection (httpx.ConnectError, which is not an OSError), a gateway's 502 page, a 429 and
    an empty 200. The start goes on with `client_owners_unchecked`, and a filing answers 503 idp-unavailable with
    Retry-After, for the owner lookup and for onBehalfOf. Before the fix the connection error and the 502 page's JSON error
    left the start (the API did not start) and answered 500; the 429 was read as "no such user" (500 and 422)."""
    client, ctx, *_, keys = world
    owned(ctx, "kim")

    def keycloak(method, url, **kwargs):
        if method == "POST":                                    # the token: the outage starts after it
            return httpx.Response(200, json={"access_token": "test-token"})
        if failure == "connect":
            raise httpx.ConnectError("fixture offline")
        if failure == "empty":
            return httpx.Response(200, content=b"")
        return httpx.Response(429 if failure == "rate-limit" else 502, text="<html>unavailable</html>")

    monkeypatch.setattr(httpx, "request", keycloak)
    ctx.pipeline.directory = ctx.directory = CachedDirectory(
        KeycloakAdminDirectory("https://directory.invalid", "test", "reader", "", _http_for_directory(True)))
    check_client_owners(ctx)
    events = [e["event"] for e in owner_log]
    assert "client_owners_unchecked" in events and "client_owner_unknown" not in events, owner_log
    for delegation in ({}, {"onBehalfOf": "jane"}):
        r = client.post("/api/v1/clusters/CRC/namespaces", json={**BIG, **delegation}, headers=auth(keys, SVC_USER, **SVC))
        assert (r.status_code, r.json()["code"], r.json()["retryAfter"], r.headers["Retry-After"]) == (
            503, "idp-unavailable", 30, "30"), r.text


@pytest.mark.parametrize("workflow_owners", [[], [TEAM]], ids=["workflow-client-no-owners", "workflow-client-owned"])
def test_an_owner_of_the_client_that_started_an_operation_cannot_decide_its_requests(world, workflow_owners):
    """An operation's step is sent by svc-cmapi-workflows for whoever started the run (Pipeline.plan_namespace,
    submitted_by). When a service client started it, the request holds that client's owners beside the workflow client's,
    and the ledger refuses both: the client's own request would refuse kim, so the operation's request does too.
    Before the fix the starter's owners were dropped for the sender's: kim approved (200) and rejected (200)."""
    client, ctx, *_, keys = world
    people(ctx)
    strict(ctx)
    ctx.cfg.client_owners, problems = ClientOwners.parse({"svc-payments-ci": ["kim"], WORKFLOWS_CLIENT: workflow_owners})
    assert problems == []
    starter = Identity("sub-svc-payments-ci", "svc-payments-ci", "service", "svc-payments-ci",
                       roles=frozenset({"cmapi-requester"}))
    sender = Identity(WORKFLOWS_CLIENT, WORKFLOWS_CLIENT, "service", WORKFLOWS_CLIENT, roles=starter.roles)
    plan = ctx.pipeline.plan_namespace(starter, "CRC", BIG, action="create", submitted_by=sender)
    assert set(plan.view()["requester"]) == {"requester", "automated", "submittedBy", "submittedByClient"}
    with ctx.db.session() as s:
        row = ctx.pipeline.submit(sender, plan, RequestRepo(s), JobRepo(s), idempotency_key=None,
                                  body_fingerprint="test", justification="an operation's step")
        rid, filed_as = row.request_id, row.status
    assert filed_as == "pending_approval"
    before = recorded(ctx, rid)
    deciders = [("kim", KIM)] + ([("bob", BOB)] if workflow_owners else [])
    for name, who in deciders:
        for verb, (body, _) in DECISIONS.items():
            r = client.post(f"/api/v1/requests/{rid}:{verb}", json=body, headers=auth(keys, name, **who))
            assert (r.status_code, r.json().get("code")) == (409, "self-approval"), r.text
    assert recorded(ctx, rid) == before
    record = stored(ctx, rid)
    assert record["starterClientOwners"] == {"client": "svc-payments-ci", "subs": ["sub-kim"], "groups": []}
    assert record["clientOwners"] == {"client": WORKFLOWS_CLIENT, "subs": [], "groups": workflow_owners}
    r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, "amy", **AMY))
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    assert set(r.json()["requester"]) == {"requester", "automated", "submittedBy", "submittedByClient"}
