"""recommendations and capacity_reports: rightsizing advice and the weekly and backtest reports (#27, #29; docs/03,
"Recommendations and rightsizing", "Data model and API"; docs/02, "Placement", "Measuring that it is right").

recommendations has docs/03's columns, with these differences:

- `dismissed_by_sub UUID` is `state_by_sub` and `state_by`, VARCHAR(100) like change_requests.requester_sub: who moved the
  recommendation to its state (applied, dismissed), or cmapi itself (`cmapi-rightsizing`). A Keycloak subject is a UUID in
  this realm, and a service account's need not be one, so it is text.
- Added for traceability (story #29: "recommendations ... are traceable"): `environment`, `direction` (decrease, increase or
  mixed), `evidence` (the verdicts, the window's figures, the thresholds and factors and the guardrails that shaped the
  proposal), `opted_in` (the namespace carried cmapi.net/rightsizing: auto when it was made), `state_at`, and `notified_on`
  (the weekly loop sent it to the team DL).
- Two checks: a dismissed row has its reason and its end date, and an applied row names its request.

capacity_reports holds one report of a kind per period end: `rebalance` (the weekly rebalance report, docs/02 "Across the
namespace's life") and `placement-backtest` (the 30-day replay, docs/02 "Measuring that it is right"). A rerun of the same
period replaces its row.

Both live in the cmapi schema, as 0010's and 0012's tables do: cmapi-capacity is not built, and the worker runs the jobs
(docs/01, "One interface, two modes": embedded).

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

STATES = ("open", "applied", "dismissed", "superseded", "expired")


def upgrade() -> None:
    op.create_table(
        "recommendations",
        sa.Column("recommendation_id", sa.Uuid, primary_key=True),
        sa.Column("cluster_id", sa.String(63), nullable=False),
        sa.Column("namespace", sa.String(63), nullable=False),
        sa.Column("environment", sa.String(20), nullable=False),
        sa.Column("created_on", sa.Date, nullable=False),
        sa.Column("state", sa.String(12), nullable=False, server_default="open"),
        sa.Column("direction", sa.String(10), nullable=False),
        sa.Column("current_size", JSONB, nullable=False),
        sa.Column("proposed_size", JSONB, nullable=False),
        sa.Column("freed", JSONB, nullable=False),
        sa.Column("evidence", JSONB, nullable=False),
        sa.Column("workloads", JSONB),
        sa.Column("opted_in", sa.Boolean, nullable=False),
        sa.Column("request_id", sa.String(40), sa.ForeignKey("change_requests.request_id")),
        sa.Column("state_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("state_by", sa.String(100)),
        sa.Column("state_by_sub", sa.String(100)),
        sa.Column("dismissed_reason", sa.Text),
        sa.Column("dismissed_until", sa.Date),
        sa.Column("notified_on", sa.Date),
        sa.CheckConstraint("state IN ('" + "', '".join(STATES) + "')", name="ck_reco_state"),
        sa.CheckConstraint("direction IN ('decrease', 'increase', 'mixed')", name="ck_reco_direction"),
        sa.CheckConstraint("state <> 'dismissed' OR (dismissed_reason IS NOT NULL AND dismissed_until IS NOT NULL)",
                           name="ck_reco_dismissed"),
        sa.CheckConstraint("state <> 'applied' OR request_id IS NOT NULL", name="ck_reco_applied"),
    )
    # docs/03: one open recommendation per namespace.
    op.create_index("uq_reco_open", "recommendations", ["cluster_id", "namespace"], unique=True,
                    postgresql_where=sa.text("state = 'open'"))
    # The cluster's list by state, and a namespace's history (the latest one, and a dismissal still in force).
    op.create_index("idx_reco_cluster_state", "recommendations", ["cluster_id", "state"])
    op.create_index("idx_reco_namespace", "recommendations", ["cluster_id", "namespace", "created_on"])
    op.create_table(
        "capacity_reports",
        sa.Column("kind", sa.String(20), primary_key=True),
        sa.Column("period_end", sa.Date, primary_key=True),
        sa.Column("period_start", sa.Date, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("summary", JSONB, nullable=False),
        sa.Column("body", JSONB, nullable=False),
        sa.CheckConstraint("kind IN ('rebalance', 'placement-backtest')", name="ck_report_kind"),
        sa.CheckConstraint("period_start <= period_end", name="ck_report_period"),
    )


def downgrade() -> None:
    # Only the worker writes these, and only recommendations refers to another table: dropping them loses the advice and the
    # stored reports, which the next sweep and the next weekly run make again from the snapshots and Thanos.
    op.drop_table("capacity_reports")
    op.drop_index("idx_reco_namespace", "recommendations")
    op.drop_index("idx_reco_cluster_state", "recommendations")
    op.drop_index("uq_reco_open", "recommendations")
    op.drop_table("recommendations")
