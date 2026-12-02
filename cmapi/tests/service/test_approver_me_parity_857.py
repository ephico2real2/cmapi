"""#851, the review of PR #857: `approver=me` and `:approve` answer the same for every caller and every request of one
mixed queue, and each view of a list carries its own request's ledger.

`test_approver_me_840.py` shows each refusal on a queue of one request, and `test_approver_me_bulk_851.py` compares totals.
Neither can tell which request an answer belongs to: `RequestRepo.ledgers` builds every ledger of a list in one call and
keys them by request ID, so a ledger given to another request's row keeps every total and every one-row test passing. Here
one queue holds a request for each rule of `:approve` (docs/01, "Approval of record"), in two environments, and three
things are compared request by request:

- what the list shows a caller, against what `:approve` answers that caller on each request (`would_approve`);
- the approvals in each view, against the approvals rows of that request in PostgreSQL;
- each item of a list, against the single view of the same request.
"""
from __future__ import annotations

from contextlib import contextmanager

import pytest
from sqlalchemy import delete, inspect, select

from cmapi.core.authz import RolePolicy
from cmapi.core.db.models import ApprovalRow, CapacityReservationRow, ChangeRequestRow
from test_approver_me_840 import AMOS
from test_client_owners_789 import AMY, BOB, KIM, SVC, SVC_USER, TEAM, owned, people
from test_flow import NS, OLA, OPAL, auth
from test_person_decides_811 import AUTOMATION, SERVICE, unnamed
from test_reject_decision_779_780 import PLATFORM, pending, recorded
from test_review_c_authz import strict

JANE = dict(roles=["cmapi-requester", "cmapi-approver"], groups=[PLATFORM], sub="sub-jane")
# The callers. Each but ola, opal and vic holds cmapi-approver (or a role that inherits it) and the approving group, so
# only the rule under test refuses them.
CALLERS = {
    "amy": AMY, "amos": AMOS, "jane": JANE,
    "kim": KIM,                                                       # an owner of svc-payments-ci by username
    "bob": BOB,                                                       # an owner by a group of the token
    "opal": OPAL,                                                     # requests:approve, and in no approving group
    "ola": OLA,                                                       # reads requests, no requests:approve
    "vic": dict(roles=["cmapi-viewer"], groups=[PLATFORM], sub="sub-vic"),
    "rae": dict(roles=["cmapi-viewer", "appr-rnd"], groups=[PLATFORM], sub="sub-rae"),    # approves in rnd only
    "dee": dict(roles=["cmapi-viewer", "appr-dev"], groups=[PLATFORM], sub="sub-dee"),    # approves in dev only
    "ned": dict(roles=["appr-dev"], groups=[PLATFORM], sub="sub-ned"),                    # reads and approves in dev only
    SERVICE[0]: SERVICE[1],                                           # a service client
    AUTOMATION[0]: AUTOMATION[1],                                     # bot-user: the bot role cmapi-automation (#841)
    "robo": dict(roles=["cmapi-agent", "cmapi-approver"], groups=[PLATFORM], sub="sub-robo"),
    "unnamed": None,                                                  # a token with no preferred_username (#811)
}
BOT_ROLES = {"default": None, "custom": ["cmapi-agent"]}              # identity.automationRoles: unset, or the instance's own


def headers(keys, name: str) -> dict[str, str]:
    return unnamed(keys) if CALLERS[name] is None else auth(keys, name, **CALLERS[name])


def copy(ctx, source: str, name: str, *, approvers: tuple[str, ...] = (), **changes) -> str:
    """A copy of the request `source` as req-copy-<name>, with the changed columns, and an approvals row for each approver
    in turn. The simulated cluster admits only a few large requests, and a request in rnd has no cluster here."""
    names = [a.key for a in inspect(ChangeRequestRow).column_attrs]
    rid = f"req-copy-{name}"
    with ctx.db.session() as s:
        base = {k: getattr(s.get(ChangeRequestRow, source), k) for k in names}
        s.add(ChangeRequestRow(**{**base, "request_id": rid, "namespace": f"payments-{name}", "idempotency_key": None,
                                  "idempotency_fingerprint": None, "idempotency_sub": None, **changes}))
        s.flush()
        for person in approvers:
            s.add(ApprovalRow(request_id=rid, approver_sub=f"sub-{person}", username=person, decision="approve",
                              groups=[PLATFORM], counted_for="approver-platform", comment=f"by {person}"))
            s.flush()
    return rid


def room(ctx) -> None:
    """Drops every capacity hold, so the simulated cluster admits more large requests. A request without a hold is
    approved without the capacity check (SimulatedCapacity.confirm), which is not what these tests compare."""
    with ctx.db.session() as s:
        s.execute(delete(CapacityReservationRow))


def queue(client, ctx, keys, bot_roles: list[str] | None) -> dict[str, str]:
    """One queue with a request for each rule of :approve, by a short name. Every request but `approved` is pending. The
    simulated cluster admits four large namespaces at once, and only a large one waits for a person here, so the holds
    of the first four are dropped before the last two are filed (`room`)."""
    people(ctx)
    owned(ctx, "kim", TEAM)
    q = {"own-allowed": pending(client, keys, namespace="payments-own", who=("jane", JANE))}   # selfApproval true, stored
    strict(ctx)                                                       # the requests filed from here forbid self-approval
    q["own"] = pending(client, keys, namespace="payments-jane", who=("jane", JANE))
    q["by-bot"] = pending(client, keys, namespace="payments-bot", who=AUTOMATION, onBehalfOf="jane")
    q["by-client"] = pending(client, keys, namespace="payments-svc", who=(SVC_USER, SVC), onBehalfOf="jane")
    room(ctx)
    q["plain"] = pending(client, keys)
    q["two-seats"] = pending(client, keys, namespace="critical-batch")            # two of approver-platform; amy has approved
    r = client.post(f"/api/v1/requests/{q['two-seats']}:approve", json={}, headers=auth(keys, "amy", **AMY))
    assert (r.status_code, r.json()["status"]) == (200, "pending_approval"), r.text
    with ctx.db.session() as s:
        plan = s.get(ChangeRequestRow, q["plain"]).plan
    # Copies. Their approvals rows are written between each other's, so the rows of one request are not next to each other.
    q["rebuilt"] = copy(ctx, q["plain"], "rebuilt", plan={**plan, "rebuilt": {"requester": "amos"}})
    q["rnd"] = copy(ctx, q["plain"], "rnd", env="rnd")
    q["rnd-two-seats"] = copy(ctx, q["two-seats"], "rnd-two", env="rnd", approvers=("amos",))
    q["full"] = copy(ctx, q["two-seats"], "full", approvers=("amos",))            # both seats taken, still pending
    q["rnd-rebuilt"] = copy(ctx, q["plain"], "rnd-rebuilt", env="rnd", plan={**plan, "rebuilt": {"requester": "rae"}})
    with ctx.db.session() as s:
        s.add(ApprovalRow(request_id=q["full"], approver_sub="sub-kim", username="kim", decision="approve",
                          groups=[PLATFORM], counted_for="approver-platform", comment="by kim"))
    q["approved"] = copy(ctx, q["plain"], "approved", status="approved", approvers=("amos",))
    # After the filing: bot-user filed as an automation account. The policy adds roles for one environment each.
    ctx.cfg.roles = RolePolicy({"roles": {"appr-rnd": {"inherits": ["cmapi-approver"], "environments": ["rnd"]},
                                          "appr-dev": {"inherits": ["cmapi-approver"], "environments": ["dev"]}}},
                               {"rnd", "dev"})
    if bot_roles is not None:
        ctx.cfg.raw_instance["instance"].setdefault("identity", {})["automationRoles"] = bot_roles
    return q


@contextmanager
def nothing_kept(ctx, monkeypatch):
    """Every transaction of the service is rolled back where it would commit, so a route runs whole, answers, and leaves
    PostgreSQL as it was: :approve can be asked of every caller and every request of one queue."""
    @contextmanager
    def session():
        s = ctx.db._sessions()
        try:
            yield s
        finally:
            s.rollback()
            s.close()

    with monkeypatch.context() as m:
        m.setattr(ctx.db, "session", session)
        yield


def would_approve(client, ctx, keys, monkeypatch, rid: str, name: str) -> str:
    """What :approve answers the caller on the request now: `ok`, or the code of its refusal. Nothing is written."""
    before = recorded(ctx, rid)
    with nothing_kept(ctx, monkeypatch):
        r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=headers(keys, name))
    assert recorded(ctx, rid) == before, (name, rid, r.text)
    assert r.status_code == 200 or r.headers["content-type"].startswith("application/problem+json"), r.text
    return "ok" if r.status_code == 200 else r.json()["code"]


def every_page(client, keys, name: str, url: str, limit: int) -> list[dict]:
    """The items of every page of the list, walked by its cursor."""
    items, cursor = [], None
    while True:
        r = client.get(f"{url}{'&' if '?' in url else '?'}limit={limit}" + (f"&cursor={cursor}" if cursor else ""),
                       headers=headers(keys, name))
        assert r.status_code == 200, r.text
        items += r.json()["items"]
        cursor = r.json()["page"].get("nextCursor")
        if not cursor:
            assert len(items) == r.json()["page"]["total"], r.json()["page"]
            return items


APPROVER_ME = "/api/v1/requests?status=pending_approval&approver=me"


@pytest.mark.parametrize("bot_roles", list(BOT_ROLES))
def test_the_list_is_what_approve_accepts_for_each_caller_and_each_request(world, monkeypatch, bot_roles):
    """The whole table: for each caller, the requests of approver=me are exactly those where :approve answers 200. With the
    default identity.automationRoles bot-user is a bot (cmapi-automation, #841) and robo a person; with [cmapi-agent]
    bot-user is a person, the submitter of `by-bot`, and robo is the bot."""
    client, ctx, git, kube, validator, keys = world
    q = queue(client, ctx, keys, BOT_ROLES[bot_roles])
    short = {rid: name for name, rid in q.items()}
    answers = {name: {key: would_approve(client, ctx, keys, monkeypatch, rid, name) for key, rid in q.items()}
               for name in CALLERS}
    lists = {name: sorted(short[x["requestId"]] for x in every_page(client, keys, name, APPROVER_ME, 3)) for name in CALLERS}
    accepted = {name: sorted(key for key, answer in answers[name].items() if answer == "ok") for name in CALLERS}
    assert lists == accepted, {n: (lists[n], accepted[n], answers[n]) for n in CALLERS if lists[n] != accepted[n]}

    # The table is the one meant: each rule refuses someone, on the request that carries it, and only there.
    bot, person = ("bot-user", "robo") if bot_roles == "default" else ("robo", "bot-user")
    pending_dev = ["by-bot", "by-client", "own", "own-allowed", "plain", "rebuilt", "two-seats"]
    assert lists["amy"] == sorted(set(pending_dev + ["rnd", "rnd-rebuilt", "rnd-two-seats"]) - {"two-seats"})
    assert answers["amy"] | {"two-seats": "already-approved", "full": "not-eligible", "approved": "not-pending"} == answers["amy"]
    assert lists["amos"] == ["by-bot", "by-client", "own", "own-allowed", "plain", "rnd", "rnd-rebuilt", "two-seats"]
    assert (answers["amos"]["rebuilt"], answers["amos"]["rnd-two-seats"], answers["amos"]["full"]) == \
        ("self-approval", "already-approved", "already-approved")
    assert lists["jane"] == ["own-allowed", "plain", "rebuilt", "rnd", "rnd-rebuilt", "rnd-two-seats", "two-seats"]
    assert [answers["jane"][k] for k in ("own", "by-bot", "by-client")] == ["self-approval"] * 3
    for owner in ("kim", "bob"):
        assert answers[owner]["by-client"] == "self-approval" and "by-client" not in lists[owner]
        assert "by-bot" in lists[owner] and "own" in lists[owner]
    assert lists["rae"] == ["rnd", "rnd-two-seats"]
    assert answers["rae"]["rnd-rebuilt"] == "self-approval"
    assert {answers["rae"][k] for k in pending_dev} == {"environment-forbidden"}
    assert lists["dee"] == pending_dev
    assert {answers["dee"][k] for k in ("rnd", "rnd-two-seats", "rnd-rebuilt")} == {"environment-forbidden"}
    assert lists["ned"] == pending_dev
    assert lists[person] == sorted(set(pending_dev + ["rnd", "rnd-rebuilt", "rnd-two-seats"])
                                   - ({"by-bot"} if person == "bot-user" else set()))
    if person == "bot-user":
        assert answers["bot-user"]["by-bot"] == "self-approval"
    waiting = [key for key in q if key != "approved"]                 # `approved` answers 409 not-pending before the ledger
    for nobody in (bot, SERVICE[0], "unnamed"):
        assert lists[nobody] == [] and {answers[nobody][k] for k in waiting} == {"person-required"}, nobody
    for nobody in ("ola", "vic"):
        assert lists[nobody] == [] and set(answers[nobody].values()) == {"forbidden"}, nobody
    assert lists["opal"] == [] and {answers["opal"][k] for k in pending_dev} == {"not-eligible"}

    # The oracle answers as :approve does when it commits.
    r = client.post(f"/api/v1/requests/{q['plain']}:approve", json={}, headers=headers(keys, "amy"))
    assert (r.status_code, r.json()["status"]) == (200, "approved"), r.text
    assert "plain" not in [short[x["requestId"]] for x in every_page(client, keys, "amos", APPROVER_ME, 3)]


def test_each_view_of_a_list_carries_its_own_requests_ledger(world):
    """The approvals of each item, in the list with approver=me and without it, are the approvals rows of that request,
    oldest first, and the item is the single view of the request. A ledger given to another row fails all three."""
    client, ctx, git, kube, validator, keys = world
    q = queue(client, ctx, keys, None)
    r = client.post("/api/v1/clusters/CRC/namespaces", json={**NS, "namespace": "temp-scratch"}, headers=auth(keys, "ola", **OLA))
    assert r.status_code == 202, r.text
    q["no-slot"] = r.json()["requestId"]
    with ctx.db.session() as s:
        stored = {rid: [] for rid in q.values()}
        for a in s.scalars(select(ApprovalRow).where(ApprovalRow.decision == "approve").order_by(ApprovalRow.id)):
            stored[a.request_id].append((a.approver_sub, a.username, a.comment))
    assert stored[q["full"]] == [("sub-amos", "amos", "by amos"), ("sub-kim", "kim", "by kim")]
    assert sorted(len(v) for v in stored.values()) == [0] * 9 + [1] * 3 + [2]

    for name, url, limit, expected in (("amy", "/api/v1/requests", 4, set(q.values())),
                                      ("amy", "/api/v1/requests", 200, set(q.values())),
                                      ("amos", APPROVER_ME, 3, None), ("amy", APPROVER_ME, 200, None)):
        items = every_page(client, keys, name, url, limit)
        ids = [x["requestId"] for x in items]
        assert len(ids) == len(set(ids)) and (expected is None or set(ids) == expected), (name, url, ids)
        assert len({tuple(stored[rid]) for rid in ids}) >= 2, "the page must mix ledgers, or it shows nothing"
        for item in items:
            rid = item["requestId"]
            approval = item["approval"]
            assert [(a["sub"], a["username"], a["comment"]) for a in (approval or {}).get("approvals", [])] == stored[rid], rid
            single = client.get(item["links"]["self"], headers=headers(keys, name))
            assert single.status_code == 200 and single.json() == item, rid
    # What the ledger says is left to do is the request's own too.
    views = {x["requestId"]: x["approval"] for x in every_page(client, keys, "amy", "/api/v1/requests", 200)}
    assert views[q["two-seats"]]["remaining"] == [{"group": "approver-platform", "needed": 1}]
    assert views[q["full"]]["remaining"] == [] and views[q["plain"]]["remaining"] == [{"group": "approver-platform", "needed": 1}]
