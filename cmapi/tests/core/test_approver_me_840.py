"""#840 part 1 (#829 item 3): `approver=me` asks the ledger's own question, `ApprovalLedger.can_approve`.

can_approve answers whether approve() would take the person's approval now, by running approve()'s checks (`_eligible`)
and writing nothing. The service's list (cmapi/src/cmapi/routers/requests.py) and the local reference app's list
(examples/local/app.py) both ask it, so neither lists a request that `:approve` refuses. The service tests are in
tests/service/test_approver_me_840.py.
"""
from __future__ import annotations

import copy

import pytest

from cmapi.core.approvals import ApprovalLedger, Requirement, Slot
from cmapi.core.errors import Problem
from conftest import person
from test_local_dry_run_613 import local  # noqa: F401 - a fixture
from test_local_person_decides_811 import AMY, PLATFORM, as_, pending  # noqa: F401 - pending is a fixture

TWO = Requirement("critical", (Slot("approver-platform", 2, "critical"),), False, 24, (), group_path="/cmapi/cmapi-{name}")
RECORD = {"submittedBySub": "sub-bot", "clientOwners": {"client": "svc-ci", "subs": ["sub-kim"], "groups": ["/cmapi/team-a"]}}

ELIGIBLE = person("amos", roles={"cmapi-approver"}, groups={PLATFORM})
CALLERS = {
    "eligible": ELIGIBLE,
    "requester": person("ola", roles={"cmapi-approver"}, groups={PLATFORM}),
    "submitter": person("bot", roles={"cmapi-approver"}, groups={PLATFORM}),
    "owner-by-sub": person("kim", roles={"cmapi-approver"}, groups={PLATFORM}),
    "owner-by-group": person("bob", roles={"cmapi-approver"}, groups={PLATFORM, "/cmapi/team-a"}),
    "already-approved": person("amy", roles={"cmapi-approver"}, groups={PLATFORM}),
    "other-group": person("opal", roles={"cmapi-approver"}, groups={"/cmapi/cmapi-approver-prod"}),
    "service": person("svc-reviewer", kind="service", client="svc-reviewer", roles={"cmapi-approver"}, groups={PLATFORM}),
    "automation": person("bot-user", roles={"cmapi-onboarding", "cmapi-approver"}, groups={PLATFORM}),
}


EXPECTED_PROBLEMS = {
    "eligible": None,
    "requester": "self-approval",
    "submitter": "self-approval",
    "owner-by-sub": "self-approval",
    "owner-by-group": "self-approval",
    "already-approved": "already-approved",
    "other-group": "not-eligible",
    "service": "person-required",
    "automation": "person-required",
}


def ledger() -> ApprovalLedger:
    """Two approvals of approver-platform, one of them amy's; ola asked, through bot, a client that kim and team-a own."""
    one = ApprovalLedger.for_request(TWO, "sub-ola", RECORD)
    one.approve(CALLERS["already-approved"])
    return one


def approve_answer(who, permitted: bool) -> str | None:
    """What approve() says to the person on a copy of the ledger: None when it takes the approval, else the problem's code."""
    try:
        copy.deepcopy(ledger()).approve(who, permitted=permitted)
    except Problem as p:
        return p.code
    return None


@pytest.mark.parametrize("permitted", [True, False], ids=["permitted", "not-permitted"])
@pytest.mark.parametrize("name", list(CALLERS))
def test_can_approve_is_approve_without_the_write(name, permitted):
    """One rule: can_approve is true exactly where approve() takes the approval, for each caller of each refusal."""
    one, who = ledger(), CALLERS[name]
    entries = copy.deepcopy(one.entries)
    expected = EXPECTED_PROBLEMS[name] if permitted else "forbidden"
    assert approve_answer(who, permitted) == expected
    assert one.can_approve(who, permitted=permitted) is (expected is None)
    assert one.entries == entries                     # nothing written


def test_only_the_eligible_approver_may_approve():
    one = ledger()
    assert [name for name, who in CALLERS.items() if one.can_approve(who, permitted=True)] == ["eligible"]
    assert not one.can_approve(ELIGIBLE, permitted=False)


def test_the_local_list_hides_what_the_local_approve_refuses(local, pending):  # noqa: F811 - the fixtures above
    """examples/local/app.py: ola asked (requester_sub sub-ola) where selfApproval is false. Before the fix ola, in the
    approving group, saw the request in `approver=me` and :approve answered 409 self-approval."""
    ola = person("ola", roles={"cmapi-approver"}, groups={PLATFORM})
    viewer = person("vic", roles={"cmapi-viewer"}, groups={PLATFORM})
    for who, code in ((ola, "self-approval"), (viewer, "forbidden")):
        assert as_(local, who).get("/api/v1/requests?approver=me").json()["items"] == [], who.username
        r = as_(local, who).post(f"/api/v1/requests/{pending.id}:approve", json={})
        assert r.json().get("code") == code, r.text
    assert [x["requestId"] for x in as_(local, AMY).get("/api/v1/requests?approver=me").json()["items"]] == [pending.id]
