"""#789: instance.yaml identity.clientOwners, read at the start, and the ledger's refusal of a client's owners."""
import shutil

import pytest

from cmapi.core.approvals import ApprovalLedger, Requirement, Slot
from cmapi.core.config import ConfigError, load_instance
from cmapi.core.errors import Problem
from cmapi.core.identity.checks import Requester, public_record, resolve_requester
from cmapi.core.identity.claims import Person
from cmapi.core.identity.directory import DirectoryUnavailable, InMemoryDirectory
from cmapi.core.identity.keycloak_admin import KeycloakAdminDirectory
from cmapi.core.identity.owners import ClientOwners, OwnerSnapshot, OwnerUnknown, check_at_start
from conftest import EX, person

PLATFORM = "/cmapi/app-cmapi-rbac-approver-platform"
APPROVER = dict(roles={"cmapi-approver"})


def ledger(**owners) -> ApprovalLedger:
    requirement = Requirement(rule="dev/create", slots=(Slot("approver-platform", 1, "create"),), self_approval=False,
                              timeout_hours=24, reasons=())
    return ApprovalLedger(requirement, requester_sub="sub-jane", **owners)


@pytest.mark.parametrize("raw,problem", [
    ("svc-ci", "must be a mapping"),
    ({"svc-ci": "jane"}, "svc-ci must be a list"),
    ({"svc-ci": [""]}, "'' is not a username or a group path"),
    ({"svc-ci": [7]}, "7 is not a username or a group path"),
    ({"svc-ci": ["jane doe"]}, "'jane doe' is not a username"),
    ({"svc-ci": ["/"]}, "'/' is not a Keycloak group path"),
    ({"svc-ci": ["/team\x00"]}, "is not a Keycloak group path"),
    ({" svc-ci": ["jane"]}, "' svc-ci' is not a client ID"),
])
def test_a_value_that_names_no_owner_stops_the_start(raw, problem):
    _, problems = ClientOwners.parse(raw)
    assert len(problems) == 1 and problem in problems[0], problems


def test_usernames_groups_and_an_empty_entry_are_read():
    owners, problems = ClientOwners.parse({"svc-ci": ["jane", "/cmapi/Team Payments"], "svc-none": []})
    assert problems == []
    assert owners.configured("svc-none") and not owners.configured("svc-other")
    assert owners.usernames() == {"svc-ci": ["jane"]}
    assert ClientOwners.parse(None) == (ClientOwners(), [])


def test_resolve_gives_each_username_as_its_sub_and_keeps_the_groups():
    owners, _ = ClientOwners.parse({"svc-ci": ["jane", "jane", "/g"]})
    directory = InMemoryDirectory([Person("jane", "jane@ephico2real.com", sub="sub-jane")])
    assert owners.resolve("svc-ci", directory) == OwnerSnapshot("svc-ci", ("sub-jane",), ("/g",))
    assert owners.resolve("svc-other", directory) is None


def test_an_unknown_username_or_no_directory_is_refused_never_dropped():
    owners, _ = ClientOwners.parse({"svc-ci": ["jane"]})
    for directory in (InMemoryDirectory([]), None):
        with pytest.raises(OwnerUnknown) as e:
            owners.resolve("svc-ci", directory)
        assert (e.value.client_id, e.value.username, e.value.directory) == ("svc-ci", "jane", directory is not None)
    down = InMemoryDirectory([])
    down.down = True
    with pytest.raises(DirectoryUnavailable):
        owners.resolve("svc-ci", down)


def test_the_start_check_names_unowned_clients_and_unknown_usernames():
    owners, _ = ClientOwners.parse({"svc-ci": ["jane", "jnae", "/g"], "svc-none": []})
    directory = InMemoryDirectory([Person("jane", "jane@ephico2real.com", sub="sub-jane")])
    found = check_at_start(owners, directory, {"svc-ci", "svc-none", "svc-bot"})
    assert found.unowned == ["svc-bot"] and [u.username for u in found.unknown] == ["jnae"] and found.unchecked is None
    directory.down = True
    assert check_at_start(owners, directory, set()).unchecked == "directory down"


def test_the_instance_file_is_read_and_a_bad_value_stops_the_start(tmp_path):
    d = tmp_path / "nonprod"
    shutil.copytree(EX / "instances" / "nonprod", d)
    keys = EX / "cluster-configs/policies/metadata-keys.yaml"
    lines = (d / "instance.yaml").read_text().splitlines(keepends=True)
    at = next(i for i, line in enumerate(lines) if line.startswith("    groupPath: "))
    good = lines[:at + 1] + ["    clientOwners: {svc-payments-ci: [jane, /cmapi/team-payments]}\n"] + lines[at + 1:]
    (d / "instance.yaml").write_text("".join(good))
    assert load_instance(d, keys).client_owners.by_client == {"svc-payments-ci": ("jane", "/cmapi/team-payments")}
    bad = lines[:at + 1] + ["    clientOwners: {svc-payments-ci: [jane doe]}\n"] + lines[at + 1:]
    (d / "instance.yaml").write_text("".join(bad))
    with pytest.raises(ConfigError, match="identity.clientOwners.svc-payments-ci: 'jane doe' is not a username"):
        load_instance(d, keys)


def test_the_ledger_refuses_an_owner_by_sub_or_by_a_group_of_the_token():
    by_group = person("bob", groups={PLATFORM, "/cmapi/team-payments"}, **APPROVER)
    by_sub = person("kim", groups={PLATFORM}, **APPROVER)
    led = ledger(client_owner_subs=frozenset({"sub-kim"}), client_owner_groups=frozenset({"/cmapi/team-payments"}))
    for who in (by_group, by_sub):
        for decide in (led.approve, lambda w: led.reject(w)):
            with pytest.raises(Problem) as e:
                decide(who)
            assert e.value.code == "self-approval"
    assert led.approve(person("amy", groups={PLATFORM}, **APPROVER))


def test_the_record_stores_the_owners_and_the_response_leaves_them_out():
    directory = InMemoryDirectory([Person("jane", "jane@ephico2real.com", sub="sub-jane")])
    svc = person("svc-ci", kind="service", client="svc-ci")
    requester = resolve_requester(svc, "jane", directory)
    owned = type(requester)(requester.person, requester.caller, requester.automated,
                            OwnerSnapshot("svc-ci", ("sub-kim",), ("/g",)))
    record = owned.record()
    assert record["clientOwners"] == {"client": "svc-ci", "subs": ["sub-kim"], "groups": ["/g"]}
    assert "clientOwners" not in requester.record()
    assert set(public_record(record)) == {"requester", "automated", "submittedBy", "submittedByClient"}


def test_an_operations_step_records_its_starters_owners_and_the_response_leaves_them_out():
    """A step of an operation that a service client started: the record holds the owners of both clients (#789)."""
    starter = person("svc-ci", kind="service", client="svc-ci")
    workflows = person("svc-cmapi-workflows", kind="service", client="svc-cmapi-workflows")
    record = Requester(starter, workflows, True, OwnerSnapshot("svc-cmapi-workflows", (), ("/ops",)),
                       OwnerSnapshot("svc-ci", ("sub-kim",), ())).record()
    assert record["clientOwners"] == {"client": "svc-cmapi-workflows", "subs": [], "groups": ["/ops"]}
    assert record["starterClientOwners"] == {"client": "svc-ci", "subs": ["sub-kim"], "groups": []}
    assert set(public_record(record)) == {"requester", "automated", "submittedBy", "submittedByClient"}


@pytest.mark.parametrize("status", [302, 400, 404, 429, 502])
def test_an_answer_that_is_not_200_is_never_read_as_no_such_user(status):
    """Keycloak answers a search that finds nobody with 200 and []. Before the fix a 302, 400, 404 or 429 was read as an
    empty list: the owner was `client_owner_unknown` (500) and an onBehalfOf name `unknown-user` (422), with Keycloak
    having said nothing about either."""
    def http(method, url, headers, form):
        return (200, {"access_token": "t", "expires_in": 300}) if url.endswith("/token") else (status, None)
    keycloak = KeycloakAdminDirectory("https://sso.ephico2real.com", "ephico2real", "cmapi-directory", "s", http)
    owners, _ = ClientOwners.parse({"svc-ci": ["kim"]})
    with pytest.raises(DirectoryUnavailable, match=str(status)):
        owners.resolve("svc-ci", keycloak)
    assert check_at_start(owners, keycloak, set()).unchecked == f"admin API answered {status}"
