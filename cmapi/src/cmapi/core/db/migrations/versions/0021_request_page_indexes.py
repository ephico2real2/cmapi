"""Index the request list's two time orders (#1118, #1116).

The newest time comes first, then the request ID in Python string order. Only approval
decisions need the event index. Both builds run in the migrator's transaction. Writes
to the indexed tables wait until commit. Downgrade drops only these indexes.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-10
"""
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute('CREATE INDEX idx_cr_page ON change_requests (created_at DESC, request_id COLLATE "C")')
    op.execute("""CREATE INDEX idx_decision_page ON request_events (at DESC, request_id COLLATE "C")
                  WHERE event IN ('approved', 'plan_auto_approved', 'rejected')""")


def downgrade() -> None:
    op.drop_index("idx_decision_page", table_name="request_events")
    op.drop_index("idx_cr_page", table_name="change_requests")
