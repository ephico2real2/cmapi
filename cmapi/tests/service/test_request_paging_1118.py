"""Request paging counts and transfers on PostgreSQL (#1116, #1118)."""
from __future__ import annotations

import psycopg
import pytest
from sqlalchemy import event, text

from test_flow import AMY, OPAL, auth
from test_recently_decided_304 import create
from test_reject_decision_779_780 import pending
from test_review_h_tools_migrate import empty_schema, migrate  # noqa: F401 (fixture)

URL = "/api/v1/requests"


def seed(world, copies, *, pending_queue=False):
    """Keep one actual request as the oldest. Pairs of copies share their timestamp."""
    client, ctx, _, _, _, keys = world
    oldest = pending(client, keys) if pending_queue else create(client, keys, "payments-dev")["requestId"]
    with ctx.db.session() as s:
        s.execute(text("""
            INSERT INTO change_requests
                (request_id, instance, cluster_id, namespace, env, plugin, action, status, plan, plan_hash,
                 requirement, requester, requester_sub, requester_kind, requester_client, requester_username, created_at)
            SELECT 'req-page-' || lpad(i::text, 5, '0'), instance, cluster_id, 'copy-' || i, env, plugin, action,
                   :status, '{}', plan_hash, requirement, requester, requester_sub, requester_kind, requester_client,
                   requester_username, now() - interval '1 day' + ((i-1)/2) * interval '1 second'
            FROM change_requests CROSS JOIN generate_series(1, :copies) i WHERE request_id = :oldest
        """), {"copies": copies, "oldest": oldest, "status": "pending_approval" if pending_queue else "synced"})
        s.execute(text("UPDATE change_requests SET created_at = now() - interval '2 days' WHERE request_id = :rid"),
                  {"rid": oldest})
        s.execute(text("UPDATE request_events SET at = now() - interval '2 days' WHERE request_id = :rid"), {"rid": oldest})
        if pending_queue:
            # All newer candidates name amy as the rebuilt requester. Only the oldest is eligible.
            s.execute(text("""UPDATE change_requests SET plan = '{"rebuilt":{"requester":"amy"}}'
                              WHERE request_id <> :rid"""), {"rid": oldest})
        else:
            s.execute(text("""
                INSERT INTO request_events (request_id, event, at, by, note)
                SELECT request_id, 'approved', created_at, 'amy', '' FROM change_requests WHERE request_id <> :rid
            """), {"rid": oldest})
    return oldest


def get_page(client, headers, **params):
    response = client.get(URL, params=params, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("filters", [{}, {"decidedSince": "7d"}], ids=["submitted", "decided"])
def test_all_5001_are_reachable(world, filters):
    client, _, _, _, _, keys = world
    oldest = seed(world, 5000)
    headers = auth(keys, "opal", **OPAL)
    expected = [f"req-page-{i:05d}" for pair in range(4999, 0, -2) for i in (pair, pair + 1)] + [oldest]
    params = {"limit": 199, **filters}  # cut through ties
    for start in range(0, 5001, 199):
        body = get_page(client, headers, **params)
        page = body["page"]
        assert page["total"] == 5001 and body["letters"] == {"R": 5001}
        assert (page["from"], page["to"]) == (start + 1, min(start + 199, 5001))
        assert [item["requestId"] for item in body["items"]] == expected[start:start + 199]
        assert bool(page["prevCursor"]) == bool(start)
        assert bool(page["nextCursor"]) == (page["to"] < 5001)
        params["cursor"] = page["nextCursor"]
    back = get_page(client, headers, limit=199, cursor=page["prevCursor"], **filters)
    assert [item["requestId"] for item in back["items"]] == expected[start - 199:start]


@pytest.mark.parametrize("filters", [{}, {"decidedSince": "7d"}], ids=["submitted", "decided"])
def test_page_cost_includes_plans_events_and_metadata(world, filters):
    client, ctx, _, _, _, keys = world
    seed(world, 201)
    headers = auth(keys, "opal", **OPAL)
    for limit in (1, 50, 200):
        statements, rowcounts = [], []

        def before(conn, cursor, sql, params, context, many):
            statements.append(sql)

        def after(conn, cursor, sql, params, context, many):
            if cursor.description is not None:
                rowcounts.append(cursor.rowcount)  # psycopg client-side cursor, after execution
        event.listen(ctx.db.engine, "before_cursor_execute", before)
        event.listen(ctx.db.engine, "after_cursor_execute", after)
        try:
            body = get_page(client, headers, limit=limit, **filters)
        finally:
            event.remove(ctx.db.engine, "after_cursor_execute", after)
            event.remove(ctx.db.engine, "before_cursor_execute", before)
        assert len(body["items"]) == limit and all(item["events"] for item in body["items"])
        assert len(statements) <= 3, statements
        assert all(n >= 0 for n in rowcounts) and sum(rowcounts) <= limit + 1, rowcounts


def test_first_decision_inside_the_window_once_per_request(world):
    client, ctx, _, _, _, keys = world
    oldest = seed(world, 2)
    with ctx.db.session() as s:
        # A decision outside the window, another at the same instant, and one more recent than either copy.
        s.execute(text("""
            INSERT INTO request_events (request_id, event, at, by, note)
            SELECT request_id, 'approved', at + delta, 'amy', '' FROM request_events
            CROSS JOIN unnest(ARRAY[interval '-10 days', interval '0', interval '2 days']) delta
            WHERE request_id = :rid AND event = 'plan_auto_approved'
        """), {"rid": oldest})
    body = get_page(client, auth(keys, "opal", **OPAL), decidedSince="7d")
    assert body["page"]["total"] == 3
    assert [item["requestId"] for item in body["items"]] == ["req-page-00001", "req-page-00002", oldest]


def test_legacy_cursor_with_a_deleted_anchor_and_literal_search(world):
    from cmapi.core.listquery import ListQuery

    client, ctx, _, _, _, keys = world
    seed(world, 4)
    headers = auth(keys, "opal", **OPAL)
    filters = {"status": "synced", "state": "closed", "approver": "", "clusterId": "CRC", "requestedBy": "ola", "q": "CoPy-"}
    with ctx.db.session() as s:
        rows = [{"name": rid, "clusterId": "CRC", "_created": when.timestamp()}
                for rid, when in s.execute(text("SELECT request_id, created_at FROM change_requests WHERE status = 'synced'"))]
    reference = ctx.lister.page(rows, ListQuery(sort="newest", limit=1, context=filters))
    first = get_page(client, headers, **filters, limit=1)
    assert (first["page"], first["letters"]) == (reference["page"], reference["letters"])
    anchor = reference["items"][0]["name"]
    with ctx.db.session() as s:
        s.execute(text("DELETE FROM request_events WHERE request_id = :rid"), {"rid": anchor})
        s.execute(text("DELETE FROM change_requests WHERE request_id = :rid"), {"rid": anchor})
    next_page = get_page(client, headers, **filters, limit=2, cursor=reference["page"]["nextCursor"])
    assert [i["requestId"] for i in next_page["items"]] == ["req-page-00004", "req-page-00001"]
    assert next_page["page"]["from"] == 1 and next_page["page"]["prevCursor"] is None
    for needle in ("%", "_", "\\"):
        assert get_page(client, headers, q=needle)["page"]["total"] == 0
    # NUL is refused before any search, as for every value of a request (the API's own input rule), never matched literally.
    refused = client.get("/api/v1/requests", params={"q": "\x00"}, headers=headers)
    assert (refused.status_code, refused.json()["code"]) == (422, "validation-failed")


def test_approver_can_reach_the_only_eligible_request_beyond_5000_candidates(world):
    client, _, _, _, _, keys = world
    oldest = seed(world, 5000, pending_queue=True)
    body = get_page(client, auth(keys, "amy", **AMY), approver="me", limit=1)
    assert body["page"] == {"limit": 1, "total": 1, "from": 1, "to": 1, "nextCursor": None, "prevCursor": None}
    assert [item["requestId"] for item in body["items"]] == [oldest]


def test_0021_installs_and_removes_both_paging_indexes(empty_schema):  # noqa: F811
    for revision, args, expected in (("0020", [], set()), ("0021", [], {"idx_cr_page", "idx_decision_page"}),
                                     ("0020", ["--downgrade"], set())):
        proc = migrate(empty_schema, revision, *args)
        output = proc.communicate()[0]
        assert proc.returncode == 0, output[-1500:]
        with psycopg.connect(empty_schema) as conn:
            indexes = conn.execute("SELECT indexname FROM pg_indexes WHERE schemaname = 'mig' "
                                   "AND indexname IN ('idx_cr_page', 'idx_decision_page')")
            assert {name for name, in indexes} == expected


@pytest.mark.parametrize("bad", ["limit", "cursor"])
def test_invalid_approver_page_does_not_read_candidates(world, bad):
    client, ctx, _, _, _, keys = world
    seed(world, 2, pending_queue=True)
    headers = auth(keys, "amy", **AMY)
    params = {"approver": "me"}
    if bad == "limit":
        params["limit"] = 0
        expected = "invalid-limit"
    else:
        page = get_page(client, headers, limit=1)
        params["cursor"] = page["page"]["nextCursor"]
        assert params["cursor"]
        expected = "invalid-cursor"
    reads = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if "change_requests" in statement.lower():
            reads.append(statement)

    event.listen(ctx.db.engine, "before_cursor_execute", capture)
    try:
        response = client.get(URL, params=params, headers=headers)
    finally:
        event.remove(ctx.db.engine, "before_cursor_execute", capture)
    assert (response.status_code, response.json()["code"]) == (400, expected)
    assert reads == []
