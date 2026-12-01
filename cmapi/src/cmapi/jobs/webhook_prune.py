"""webhook_prune: daily. Deletes the Git webhook's delivery IDs older than core/webhooks.py DELIVERY_RETENTION (#783).

An ID is kept for as long as the host can send its delivery again: GitHub, "You can redeliver webhook deliveries that occurred
in the past 3 days" (docs.github.com, "Redelivering webhooks", read 2026-12-01)."""
from __future__ import annotations

from sqlalchemy.orm import Session

from cmapi.core.context import AppContext
from cmapi.core.db.models import JobRow
from cmapi.core.db.repo import JobRepo
from cmapi.core.observability import log
from cmapi.core.webhooks import DELIVERY_RETENTION, prune

WEBHOOK_PRUNE_EVERY = 86_400


def webhook_prune(ctx: AppContext, s: Session, job: JobRow) -> None:
    removed = prune(s)
    log.info("webhook_deliveries_pruned", removed=removed, retention_days=DELIVERY_RETENTION.days)
    jobs = JobRepo(s)
    jobs.done(job)
    jobs.enqueue("webhook_prune", delay=WEBHOOK_PRUNE_EVERY, payload={"every": WEBHOOK_PRUNE_EVERY})
