"""#851: `GET /api/v1/requests?approver=me` costs a fixed number of statements, plus the page, and not two per pending row.

Before the fix the list read each pending request's ledger one at a time before it cut the page (`_can_still_approve`): one
SELECT of the request's approvals and the lazy load of its `plan`, for the rebuilt requester's name (#762). With 300 pending
rows and a page of 50, an approver cost 701 statements (reviewer 2's measurement on PR #846). The list now reads the
approvals of every candidate in one SELECT and the rebuilt requesters' names in another (`RequestRepo.ledgers`), and builds
each ledger with `ApprovalLedger.for_request`, so it still asks `ApprovalLedger.can_approve`, the rule of `:approve`.

The rows are copies of one real pending request, as reviewer 2 seeded them: the simulated cluster admits only a few large
requests, and the cost under test is the list's, not the submit's. A third of the copies carry amy's approval and a third
name amy as the rebuilt requester, so the bulk path has to apply both refusals to be right. The decision and its sources:
docs/reviews/2026-12-02-issue-851/README.md.
"""
from __future__ import annotations

from sqlalchemy import event, inspect

from cmapi.core.db.models import ApprovalRow, ChangeRequestRow
from test_approver_me_840 import AMOS, URL, refused
from test_flow import AMY, auth
from test_reject_decision_779_780 import PLATFORM, pending

PAGE = 3                                   # fewer than the 4 rows amy can approve of the first 10


def copies(ctx, source: str, first: int, last: int) -> set[str]:
    """Copies first..last-1 of the pending request `source`. Copy i % 3 == 0 has amy's approval, i % 3 == 1 names amy as
    the requester of a rebuilt request, i % 3 == 2 is one amy can approve. Returns the IDs amy can approve."""
    names = [a.key for a in inspect(ChangeRequestRow).column_attrs]
    eligible = set()
    with ctx.db.session() as s:
        base = {k: getattr(s.get(ChangeRequestRow, source), k) for k in names}
        for i in range(first, last):
            rid = f"req-copy-{i:05d}"
            plan = {**base["plan"], "rebuilt": {"requester": "amy"}} if i % 3 == 1 else base["plan"]
            s.add(ChangeRequestRow(**{**base, "request_id": rid, "namespace": f"payments-c{i:05d}", "plan": plan,
                                      "idempotency_key": None, "idempotency_fingerprint": None, "idempotency_sub": None}))
            if i % 3 == 0:
                s.flush()
                s.add(ApprovalRow(request_id=rid, approver_sub="sub-amy", username="amy", decision="approve",
                                  groups=[PLATFORM], counted_for=PLATFORM, comment=""))
            elif i % 3 == 2:
                eligible.add(rid)
    return eligible


def measured(client, keys, ctx, name: str, who: dict) -> tuple[dict, list[str]]:
    """One page of the caller's list, and every statement it sent to PostgreSQL."""
    statements: list[str] = []

    def capture(conn, cursor, statement, params, context, executemany):
        statements.append(" ".join(statement.split()))

    event.listen(ctx.db.engine, "before_cursor_execute", capture)
    try:
        r = client.get(f"{URL}&limit={PAGE}", headers=auth(keys, name, **who))
    finally:
        event.remove(ctx.db.engine, "before_cursor_execute", capture)
    assert r.status_code == 200, r.text
    return r.json(), statements


def cost(statements: list[str]) -> dict[str, int]:
    return {"statements": len(statements),
            "approvals": sum("FROM approvals" in sql for sql in statements),
            "plans": sum(sql.startswith("SELECT change_requests.plan FROM") for sql in statements)}


def test_the_cost_does_not_grow_with_the_pending_rows(world):
    """10 pending rows, then 300: the same statements for a page of 3, one read of the approvals for the filter, and a
    single read of the page with its plans and events. Before the fix amy's count grew by two statements for each pending row."""
    client, ctx, git, kube, validator, keys = world
    source = pending(client, keys)
    eligible = {source} | copies(ctx, source, 0, 9)

    small, small_sql = measured(client, keys, ctx, "amy", AMY)
    assert small["page"]["total"] == len(eligible) == 4, small["page"]
    assert {x["requestId"] for x in small["items"]} <= eligible
    assert len(small["items"]) == PAGE

    eligible |= copies(ctx, source, 9, 299)
    large, large_sql = measured(client, keys, ctx, "amy", AMY)
    assert large["page"]["total"] == len(eligible) == 100, large["page"]
    assert {x["requestId"] for x in large["items"]} <= eligible
    assert len(large["items"]) == PAGE

    assert cost(large_sql) == cost(small_sql), (cost(small_sql), cost(large_sql))
    # Snapshot, candidate rows, rebuilt names, approvals, page counts, then the whole page including plans and events.
    assert cost(large_sql) == {"statements": 6, "approvals": 1, "plans": 0}, cost(large_sql)


def test_the_bulk_answer_is_the_answer_of_approve(world):
    """At 300 rows the list hides exactly what :approve refuses amy: a copy she approved (409 already-approved) and a copy
    whose Git commit names her (409 self-approval). amos sees each copy whose one approving seat is still open, the rebuilt
    ones too; the seat amy filled is not his to fill, and :approve answers him 403 not-eligible there."""
    client, ctx, git, kube, validator, keys = world
    source = pending(client, keys)
    eligible = {source} | copies(ctx, source, 0, 299)

    page, _ = measured(client, keys, ctx, "amy", AMY)
    assert page["page"]["total"] == len(eligible)
    assert refused(client, keys, ctx, "req-copy-00000", "amy", AMY) == (409, "already-approved")
    assert refused(client, keys, ctx, "req-copy-00001", "amy", AMY) == (409, "self-approval")
    page, _ = measured(client, keys, ctx, "amos", AMOS)
    assert page["page"]["total"] == 200
    assert refused(client, keys, ctx, "req-copy-00000", "amos", AMOS) == (403, "not-eligible")
