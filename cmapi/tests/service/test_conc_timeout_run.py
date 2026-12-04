"""The concurrency review of 2026-12-04, finding 2: approval_timeout read the pending requests without a lock and moved each
one later. A request that a person decided or cancelled in between was no longer pending at the move, which raised 409
invalid-transition out of the job: its transaction was rolled back, so no request of that run timed out, and the next run is
an hour later (the job is recurring: the worker ends it and queues the next)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import text, update

from cmapi.core.db.models import ChangeRequestRow
from cmapi.core.db.repo import JobRepo, RequestRepo
from cmapi.jobs.approval_timeout import APPROVAL_TIMEOUT_EVERY
from cmapi.worker import Worker
from test_flow import NS, OLA, auth


def test_a_decision_during_the_timeout_run_does_not_undo_the_run(world, monkeypatch):
    client, ctx, git, kube, validator, keys = world
    rids = []
    for name in ("payments-batch", "payments-bulk"):
        r = client.post("/api/v1/clusters/CRC/namespaces", json={**NS, "namespace": name, "tier": "large"},
                        headers=auth(keys, "ola", **OLA))
        assert r.status_code == 202 and r.json()["status"] == "pending_approval", r.text
        rids.append(r.json()["requestId"])
    overdue, withdrawn = rids
    with ctx.db.session() as s:
        s.execute(update(ChangeRequestRow).values(created_at=datetime.now(timezone.utc) - timedelta(days=30)))
        s.execute(text("update jobs set done_at = now() where done_at is null"))
        JobRepo(s).enqueue("approval_timeout", payload={"every": APPROVAL_TIMEOUT_EVERY})
    real = RequestRepo.in_states

    def in_states(self, states):
        rows = real(self, states)
        # Between the job's read and its moves, the requester withdraws one request: committed by the API's own transaction.
        cancelled = client.post(f"/api/v1/requests/{withdrawn}:cancel", headers=auth(keys, "ola", **OLA))
        assert cancelled.status_code == 200, cancelled.text
        return rows

    monkeypatch.setattr(RequestRepo, "in_states", in_states)
    assert Worker(ctx, "w1").run_one()
    with ctx.db.session() as s:
        statuses = {rid: s.get(ChangeRequestRow, rid).status for rid in rids}
    assert statuses == {overdue: "timeout", withdrawn: "cancelled"}, statuses
