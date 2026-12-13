"""Точное удаление нового принятого сообщения, без обхода истории."""

import sqlalchemy as sa
from alembic import op

revision = "0008_input_cleanup"
down_revision = "0007_pilot"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "delivery_budget",
        sa.Column(
            "last_was_delete", sa.Boolean, nullable=False, server_default="false"
        ),
    )
    op.add_column("outbox", sa.Column("delete_before", sa.DateTime(timezone=True)))
    op.drop_constraint("outbox_kind", "outbox", type_="check")
    op.create_check_constraint(
        "outbox_kind",
        "outbox",
        "kind IN ('message','card','summary','timer','progress','delete_input')",
    )
    op.create_check_constraint(
        "outbox_delete_input",
        "outbox",
        "kind != 'delete_input' OR (target_message_id IS NOT NULL "
        "AND target_message_id > 0 AND chat_id > 0 "
        "AND delete_before IS NOT NULL "
        "AND card_id IS NULL AND work_card_id IS NULL AND progress_id IS NULL "
        "AND workout_id IS NULL AND timer_generation IS NULL "
        "AND text = '' AND NOT menu)",
    )


def downgrade():
    # Не превращаем pending delete в обычную отправку при откате схемы.
    op.execute("DELETE FROM outbox WHERE kind='delete_input'")
    op.drop_constraint("outbox_delete_input", "outbox", type_="check")
    op.drop_constraint("outbox_kind", "outbox", type_="check")
    op.create_check_constraint(
        "outbox_kind",
        "outbox",
        "kind IN ('message','card','summary','timer','progress')",
    )
    op.drop_column("outbox", "delete_before")
    op.drop_column("delivery_budget", "last_was_delete")
