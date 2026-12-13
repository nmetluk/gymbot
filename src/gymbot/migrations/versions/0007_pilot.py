"""Стабильная корреляция и неадресуемые квитанции удаления."""

import sqlalchemy as sa
from alembic import op

revision = "0007_pilot"
down_revision = "0006_reports_navigation"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "event",
        sa.Column(
            "correlation_id", sa.UUID(), server_default=sa.text("gen_random_uuid()")
        ),
    )
    op.execute("UPDATE event SET correlation_id=id")
    op.alter_column("event", "correlation_id", nullable=False)
    op.create_index("event_correlation", "event", ["correlation_id"])
    op.create_table(
        "erasure_receipt",
        sa.Column("operation_id", sa.UUID(), primary_key=True),
        sa.Column("subject_digest", sa.Text(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("erasure_receipt")
    op.drop_index("event_correlation", table_name="event")
    op.drop_column("event", "correlation_id")
