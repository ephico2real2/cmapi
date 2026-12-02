"""#304: GET /api/v1/requests?decidedSince= lists the requests decided in the window, newest decision first, for the Approvals
tab's "Recently decided" card: approved by people, approved by a policy at the submit, or rejected."""
from __future__ import annotations

import uuid

from sqlalchemy import text

from test_flow import AMY, NS, OLA, OPAL, auth, run_jobs


def create(client, keys, name: str, tier: str = "small") -> dict:
    r = client.post("/api/v1/clusters/CRC/namespaces", json={**NS, "namespace": name, "tier": tier},
                    headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}", "Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 202, r.text
    return r.json()


def decided(client, keys, query: str = "decidedSince=7d") -> list[str]:
    r = client.get(f"/api/v1/requests?{query}", headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 200, r.text
    return [i["requestId"] for i in r.json()["items"]]


def test_the_decided_requests_of_the_window_newest_decision_first(world):
    client, ctx, git, kube, validator, keys = world
    auto = create(client, keys, "payments-dev")                       # a policy approves it at the submit
    run_jobs(ctx)
    approved = create(client, keys, "ledger-dev", tier="large")
    rejected = create(client, keys, "orders-dev", tier="large")
    pending = create(client, keys, "billing-dev", tier="large")       # not decided
    assert client.post(f"/api/v1/requests/{approved['requestId']}:approve", json={},
                       headers=auth(keys, "amy", **AMY)).status_code == 200
    assert client.post(f"/api/v1/requests/{rejected['requestId']}:reject", json={"comment": "too large"},
                       headers=auth(keys, "amy", **AMY)).status_code == 200
    with ctx.db.session() as s:                                       # the decisions, at known times
        for rid, ago in ((auto["requestId"], "3 days"), (approved["requestId"], "1 hour"), (rejected["requestId"], "2 days")):
            s.execute(text(f"UPDATE request_events SET at = now() - interval '{ago}' WHERE request_id = :r "
                           "AND event IN ('approved', 'rejected', 'plan_auto_approved')"), {"r": rid})
        # The submit order is not the decision order: the approved request was submitted first.
        s.execute(text("UPDATE change_requests SET created_at = now() - interval '10 days' WHERE request_id = :r"),
                  {"r": approved["requestId"]})
    assert decided(client, keys) == [approved["requestId"], rejected["requestId"], auto["requestId"]]
    assert decided(client, keys, "decidedSince=2d") == [approved["requestId"]]
    assert pending["requestId"] not in decided(client, keys, "decidedSince=30d")
    one = client.get("/api/v1/requests?decidedSince=7d", headers=auth(keys, "opal", **OPAL)).json()["items"][0]
    assert [e["by"] for e in one["events"] if e["event"] == "approved"] == ["amy"], "who decided is the decision's event"
    page = client.get("/api/v1/requests?decidedSince=7d&limit=1", headers=auth(keys, "opal", **OPAL)).json()
    nxt = client.get(f"/api/v1/requests?decidedSince=7d&limit=1&cursor={page['page']['nextCursor']}",
                     headers=auth(keys, "opal", **OPAL)).json()
    assert [i["requestId"] for i in nxt["items"]] == [rejected["requestId"]]


def test_a_retry_is_not_a_decision_and_a_bad_window_is_refused(world):
    client, ctx, git, kube, validator, keys = world
    req = create(client, keys, "payments-dev")
    run_jobs(ctx)
    with ctx.db.session() as s:
        s.execute(text("UPDATE request_events SET at = now() - interval '20 days' WHERE request_id = :r"), {"r": req["requestId"]})
        s.execute(text("INSERT INTO request_events (request_id, event, status, by, note) VALUES (:r, 'retry', 'approved', 'opal', '')"),
                  {"r": req["requestId"]})
    assert decided(client, keys) == []
    for query in ("decidedSince=7", "decidedSince=0d", "decidedSince=7d&approver=me"):
        r = client.get(f"/api/v1/requests?{query}", headers=auth(keys, "opal", **OPAL))
        assert r.status_code == 422 and r.json()["code"] == "validation-failed", query


def test_the_cap_keeps_the_newest_decisions_not_the_newest_submissions(world, monkeypatch):
    """A request that waited long and was decided now is the newest decision, and the oldest submission. The list's cap (5000
    rows, here 1) must cut after the decision order, or "Recently decided" loses the newest decisions of a busy instance."""
    import inspect
    from cmapi.core.db.repo import RequestRepo
    client, ctx, _, _, _, keys = world
    waited = create(client, keys, "payments-dev")
    quick = create(client, keys, "orders-dev")
    with ctx.db.session() as s:
        for rid, ago in ((waited["requestId"], "1 hour"), (quick["requestId"], "2 hours")):
            s.execute(text(f"UPDATE request_events SET at = now() - interval '{ago}' WHERE request_id = :r "
                           "AND event = 'plan_auto_approved'"), {"r": rid})
    assert decided(client, keys) == [waited["requestId"], quick["requestId"]]
    for name in ("list", "decisions_since"):
        read = getattr(RequestRepo, name)
        if "limit" in inspect.signature(read).parameters:
            monkeypatch.setattr(RequestRepo, name, lambda self, *a, _read=read, **kw: _read(self, *a, **{**kw, "limit": 1}))
    assert decided(client, keys) == [waited["requestId"]]
