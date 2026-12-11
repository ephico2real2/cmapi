"""Small phase writes in the seed image. No database read supplies an expected KPI."""

import os
import sys
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import text

from plan import recovery_requests, run_plan
from seed import Database, SnapshotRepo, build_rows, history, node_facts, sweep


def apply(session, action, anchor, args):
    plan = run_plan()
    if action == "sweep":
        day = int(args[0])
        if day == 1:
            plan = replace(plan, peak_range=(0.1, 0.3))
        sweep(session, plan, anchor + timedelta(days=day))
    elif action == "history":
        history(session, recovery_requests(anchor), dict(zip(("auto", "people"), args)), plan.environment)
    elif action == "stale":
        # Remove only the new observations. Keep the original stale complete snapshot.
        session.execute(
            text("DELETE FROM capacity_snapshots WHERE cluster_id='SEED' AND taken_at >= :start"),
            {"start": anchor - timedelta(hours=1)},
        )
    elif action == "backtest":
        # One controlled observation after our real placement. Replace it at
        # the same timestamp for recovery so both runs replay the same hold.
        at = datetime.fromisoformat(args[0])
        committed = {"cpu": Decimal(args[1]), "memory": Decimal(0)}
        nodes = [node_facts(obj, ()) for obj in plan.objects("Node")]
        SnapshotRepo(session).put(build_rows("KIND", at, 1800, nodes, None, committed))
        updated = session.execute(
            text("""
            UPDATE jobs SET run_after=now() WHERE kind='placement_backtest'
              AND done_at IS NULL AND locked_until IS NULL AND payload ? 'every'
        """)
        )
        if updated.rowcount != 1:
            raise ValueError("Expected one waiting placement_backtest job")
    else:
        raise ValueError(action)


if __name__ == "__main__":
    with Database(os.environ["CMAPI_DATABASE_URL"]).session() as s:
        apply(s, sys.argv[1], datetime.fromisoformat(sys.argv[2]), sys.argv[3:])
