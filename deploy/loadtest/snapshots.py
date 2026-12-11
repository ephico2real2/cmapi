"""Reserve a baseline window immediately before importing SEED."""
import os
import sys

from sqlalchemy import text

from cmapi.core.db import Database

with Database(os.environ["CMAPI_DATABASE_URL"]).session() as session:
    rows = session.execute(text("""
        SELECT cluster_id, max(taken_at), max(taken_at) > now() - interval '1 hour'
        FROM capacity_snapshots WHERE complete AND scope = 'cluster' GROUP BY cluster_id
    """)).all()
    if {cluster: fresh for cluster, _, fresh in rows} != {"KIND": True, "SEED": False}:
        raise RuntimeError(f"expected fresh KIND and stale SEED observations, found {rows}")
    if sys.argv[1:] == ["--reserve"]:
        counts = session.execute(text("""
            WITH seeded AS (SELECT request_id FROM change_requests WHERE cluster_id = 'SEED')
            SELECT (SELECT count(*) FROM seeded),
                   (SELECT count(*) FROM request_events JOIN seeded USING (request_id)),
                   (SELECT count(*) FROM approvals JOIN seeded USING (request_id))
        """)).one()
        if tuple(counts) != (15000, 89900, 7870):
            raise RuntimeError(f"unexpected SEED request/event/decision counts: {counts}")
        print("SEED requests, events and decisions:", *counts)
        moved = session.execute(text("""
            UPDATE jobs SET run_after = now() + interval '30 minutes'
            WHERE kind = 'capacity_snapshot' AND done_at IS NULL AND payload ? 'every'
              AND locked_until IS NULL
        """))
        if moved.rowcount != 1:
            raise RuntimeError("expected one waiting recurring snapshot job")
    for cluster, at, fresh in rows:
        print(cluster, at.isoformat(), "fresh" if fresh else "stale")
