"""component_samples and kpi_exports: the KPIs tab's figures of every component, and the monthly KPI export (story #27, #147,
#311).

component_samples: one row per process (component and pod) with its last two cgroup samples. Each api and worker process
writes its own row every 30 seconds (core/component_samples.py), moving the sample before it to `previous_*`, so
GET /api/v1/admin/kpi reads every component's figures from one table and a CPU rate is the change between two samples
(docs/01, "System metrics, self-reported": "rate(usage) / limit is utilisation"). A pod that stops writing is deleted by the
next writer after an hour. `ck_sample_previous` keeps the two previous columns set or unset together.

kpi_exports: the monthly KPI export of the worker job kpi_export (docs/02, "Worker jobs": "kpi_export | Monthly | KPI rows
for the 30-day KPIs"; "a monthly report from the database covers the rest by cluster and team"). One row per calendar month
(UTC), KPI and scope: the instance (scope_value ''), a cluster or a team. `samples` is the number of records the value was
computed from. A value that could not be measured is NULL, never 0. The primary key makes a second run of the same month a
no-op (the job inserts with ON CONFLICT DO NOTHING).

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-02
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "component_samples",
        sa.Column("component", sa.String(20), primary_key=True),
        sa.Column("pod", sa.String(253), primary_key=True),
        sa.Column("sampled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("figures", JSONB, nullable=False),
        sa.Column("previous_at", sa.DateTime(timezone=True)),
        sa.Column("previous", JSONB),
        sa.CheckConstraint("(previous_at IS NULL) = (previous IS NULL)", name="ck_sample_previous"),
    )
    op.create_table(
        "kpi_exports",
        sa.Column("month", sa.Date, primary_key=True),
        sa.Column("kpi_id", sa.String(40), primary_key=True),
        sa.Column("scope", sa.String(10), primary_key=True),
        sa.Column("scope_value", sa.String(100), primary_key=True),
        sa.Column("value", sa.Float),
        sa.Column("unit", sa.String(10), nullable=False),
        sa.Column("samples", sa.Integer, nullable=False),
        sa.Column("exported_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("scope IN ('instance', 'cluster', 'team')", name="ck_kpi_export_scope"),
        sa.CheckConstraint("(scope = 'instance') = (scope_value = '')", name="ck_kpi_export_scope_value"),
        sa.CheckConstraint("samples >= 0", name="ck_kpi_export_samples"),
    )


def downgrade() -> None:
    # The samples are rewritten within 30 seconds of the upgrade; the exports are lost with the table, and the job writes the
    # last complete month again on its next run.
    op.drop_table("kpi_exports")
    op.drop_table("component_samples")
