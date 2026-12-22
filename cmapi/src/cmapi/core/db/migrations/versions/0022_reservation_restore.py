"""capacity_reservations.restore: the hold of a restore is counted from its target at each read (#1221).

A restore (a revert, a request rebuilt from its branch) raises the namespace's quota to its target from whatever quota is
live, so its increase changes when the live quota changes. Its row says so with `restore`, and the capacity check then
counts `max(target - live, 0)` for it at each read (`held`, core/capacity_backend.py) in place of the stored amount. A
plan's row, and a placement's, keep `restore` false and count their stored amount as before.

The column is NOT NULL with the constant default false, so the upgrade only expands the schema: "When a column is added
with ADD COLUMN and a non-volatile DEFAULT is specified, the default is evaluated at the time of the statement and the
result stored in the table's metadata. That value will be used for the column for all existing rows. [...] In neither case
is a rewrite of the table required" (ALTER TABLE, Notes, https://www.postgresql.org/docs/16/sql-altertable.html, fetched
2026-12-21). A pod of the release before, which does not name the column, still inserts its rows: they take the default.
The rows already held keep false and count as they did: nothing says which of them a restore took.

The downgrade drops the column. The holds of restores then count their stored amount again.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-21
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("capacity_reservations", sa.Column("restore", sa.Boolean, nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("capacity_reservations", "restore")
