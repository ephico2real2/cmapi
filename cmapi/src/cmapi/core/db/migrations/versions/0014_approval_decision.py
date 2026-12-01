"""A rejection is an approvals row: `approvals.decision`, approve or reject (#780).

docs/01, "Approval of record": "Each decision is an approvals row and an audit event." Until this revision the table could
hold only approvals, so a rejection left no row and nothing recorded the approving group it was decided for. A rejection's
row has `decision` reject and the group in `counted_for`, as an approval has its slot's group there.

The column is NOT NULL with the constant default 'approve'. PostgreSQL stores a non-volatile default in the table's metadata
and uses it "for all existing rows", and "In neither case is a rewrite of the table required" (ALTER TABLE, Notes,
https://www.postgresql.org/docs/16/sql-altertable.html, fetched 2026-12-01). So each row from before reads as an approval,
and a pod of the earlier release that inserts an approval during a rolling update, naming no decision, still writes one.
The check `ck_approvals_decision` holds the two values.

This revision depends on nothing in 0013 (the operations tables, #26). It was written beside 0013 and revised 0012 until
0013 merged first; it now revises 0013, so the chain stays one line (docs/reviews/2026-12-01-issue-779-780/design.md).

The downgrade refuses, and changes nothing, while a rejection is stored: 0013's schema cannot tell it from an approval, so
the row would count as an approval there. This is the owner's rule from PR #601 for 0009: refuse, never drop.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-01
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("approvals", sa.Column("decision", sa.String(10), nullable=False, server_default="approve"))
    op.create_check_constraint("ck_approvals_decision", "approvals", "decision IN ('approve', 'reject')")


def downgrade() -> None:
    # First, so that no rejection is written between the count and the drop; DROP COLUMN takes the same lock.
    op.execute("LOCK TABLE approvals IN ACCESS EXCLUSIVE MODE")
    stored = op.get_bind().execute(sa.text("SELECT count(*) FROM approvals WHERE decision = 'reject'")).scalar()
    if stored:
        raise RuntimeError(f"0014 downgrade refused, nothing changed: {stored} rejection(s) are approvals rows, and 0013's "
                           "schema would read each one as an approval. Each also has its request.reject audit event and its "
                           "rejected request event. To give up the approving group of each rejection, run DELETE FROM "
                           "approvals WHERE decision = 'reject', then the downgrade again (#780).")
    op.drop_constraint("ck_approvals_decision", "approvals", type_="check")
    op.drop_column("approvals", "decision")
