"""webhook_deliveries: each delivery of the Git host's webhook, once, by its delivery ID (#783).

POST /api/v1/webhooks/git inserts the row in the transaction that moves the request's waiting PR check to now. The primary key
is the host and its delivery ID, so a second delivery with the same ID (GitHub's redelivery keeps it) finds the row and changes
nothing. The rows are deleted after core/webhooks.py DELIVERY_RETENTION by the worker's daily webhook_prune;
`idx_webhook_received` serves that delete.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-01
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "webhook_deliveries",
        sa.Column("provider", sa.String(20), primary_key=True),
        sa.Column("delivery_id", sa.String(100), primary_key=True),
        sa.Column("event", sa.String(60), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("outcome", sa.String(10), nullable=False),
        sa.Column("request_id", sa.String(40), sa.ForeignKey("change_requests.request_id")),
        sa.Column("reason", sa.Text, nullable=False),
        sa.CheckConstraint("outcome IN ('queued', 'ignored')", name="ck_webhook_outcome"),
        sa.CheckConstraint("outcome = 'ignored' OR request_id IS NOT NULL", name="ck_webhook_queued_request"),
    )
    op.create_index("idx_webhook_received", "webhook_deliveries", ["received_at"])


def downgrade() -> None:
    # Only this table holds the IDs: after the downgrade a redelivery of an earlier delivery moves a waiting check once more,
    # which the worker's read of the host makes harmless.
    op.drop_table("webhook_deliveries")
