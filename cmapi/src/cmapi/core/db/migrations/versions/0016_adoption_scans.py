"""Freeze the selection of a keyed adoption scan before its first child commits."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "adoption_scans",
        sa.Column("caller", sa.String(100), primary_key=True),
        sa.Column("key", sa.String(100), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("candidates", JSONB, nullable=False),
        sa.Column("items", JSONB, nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_adoption_scans_created_at", "adoption_scans", ["created_at"])


def downgrade() -> None:
    op.execute("LOCK TABLE adoption_scans IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM adoption_scans WHERE created_at >= now() - interval '24 hours')")):
        raise RuntimeError("Wait until active adoption scan keys expire before downgrading")
    op.drop_table("adoption_scans")
