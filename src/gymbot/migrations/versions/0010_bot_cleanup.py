"""Адресная фоновая уборка известных отправок бота."""

import sqlalchemy as sa
from alembic import op

revision = "0010_bot_cleanup"
down_revision = "0009_dispatch_admission"
branch_labels = None
depends_on = None


def constraints(kinds):
    op.drop_constraint("outbox_delete_input", "outbox", type_="check")
    op.drop_constraint("outbox_kind", "outbox", type_="check")
    op.create_check_constraint(
        "outbox_kind",
        "outbox",
        f"kind IN ('message','card','summary','timer','progress',{kinds})",
    )
    op.create_check_constraint(
        "outbox_delete_input",
        "outbox",
        f"kind NOT IN ({kinds}) OR (target_message_id IS NOT NULL "
        "AND target_message_id > 0 AND chat_id > 0 AND delete_before IS NOT NULL "
        "AND card_id IS NULL AND work_card_id IS NULL AND progress_id IS NULL "
        "AND workout_id IS NULL AND timer_generation IS NULL "
        "AND text = '' AND NOT menu)",
    )


def upgrade():
    op.add_column(
        "catalog_card",
        sa.Column("intro_pending", sa.Boolean, nullable=False, server_default="false"),
    )
    constraints("'delete_input','delete_bot'")
    op.create_index(
        "outbox_bot_receipts",
        "outbox",
        ["bot_id", "chat_id", "delivery_epoch"],
        postgresql_where=sa.text(
            "target_message_id IS NULL AND message_id IS NOT NULL"
        ),
    )


def downgrade():
    op.drop_column("catalog_card", "intro_pending")
    op.execute("DELETE FROM outbox WHERE kind='delete_bot'")
    op.drop_index("outbox_bot_receipts", table_name="outbox")
    constraints("'delete_input'")
