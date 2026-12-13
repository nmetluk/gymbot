"""Бюджеты, поколения и восстановление доставки T."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_delivery"
down_revision = "0003_workouts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "delivery_budget",
        sa.Column("bot_id", sa.BigInteger(), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("next_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("paused_until", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("bot_id", "chat_id"),
    )
    op.create_table(
        "delivery_progress",
        sa.Column("workout_id", sa.UUID(), nullable=False),
        sa.Column("bot_id", sa.BigInteger(), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("message_id", sa.BigInteger(), nullable=True),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("delivered", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total", sa.Integer(), nullable=False),
        sa.Column("last_report_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "version > 0 AND delivered >= 0 AND total > 0", name="progress_values"
        ),
        sa.ForeignKeyConstraint(
            ["workout_id"],
            ["workout.id"],
        ),
        sa.PrimaryKeyConstraint("workout_id"),
    )
    op.create_table(
        "notification_key",
        sa.Column("token", sa.Text(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("workout_id", sa.UUID(), nullable=False),
        sa.Column("outbox_id", sa.BigInteger(), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("message_id", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(
            ["outbox_id"],
            ["outbox.id"],
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "workout_id"],
            ["workout.owner_id", "workout.id"],
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["account.id"],
        ),
        sa.PrimaryKeyConstraint("token"),
    )
    op.add_column("catalog_card", sa.Column("sent_text", sa.Text(), nullable=True))
    op.add_column(
        "catalog_card",
        sa.Column(
            "sent_entities", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
    )
    op.add_column(
        "catalog_card", sa.Column("sent_version", sa.Integer(), nullable=True)
    )
    op.add_column(
        "outbox", sa.Column("kind", sa.Text(), server_default="message", nullable=False)
    )
    op.add_column("outbox", sa.Column("workout_id", sa.UUID(), nullable=True))
    op.add_column(
        "outbox", sa.Column("timer_generation", sa.BigInteger(), nullable=True)
    )
    op.add_column(
        "outbox", sa.Column("target_message_id", sa.BigInteger(), nullable=True)
    )
    op.add_column(
        "outbox",
        sa.Column("force_text", sa.Boolean(), server_default="false", nullable=False),
    )
    op.add_column("outbox", sa.Column("progress_id", sa.UUID(), nullable=True))
    op.create_index("outbox_workout", "outbox", ["workout_id", "status"], unique=False)
    op.create_foreign_key(
        "outbox_workout_fk", "outbox", "workout", ["workout_id"], ["id"]
    )
    op.create_foreign_key(
        "outbox_progress_fk",
        "outbox",
        "delivery_progress",
        ["progress_id"],
        ["workout_id"],
    )
    op.add_column("work_card", sa.Column("sent_text", sa.Text(), nullable=True))
    op.add_column(
        "work_card",
        sa.Column(
            "sent_entities", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
    )
    op.add_column("work_card", sa.Column("sent_version", sa.Integer(), nullable=True))
    op.add_column(
        "work_card",
        sa.Column("entities", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column("work_timer", sa.Column("bot_id", sa.BigInteger(), nullable=True))
    op.add_column(
        "work_timer",
        sa.Column("delivery_epoch", sa.Integer(), server_default="1", nullable=False),
    )
    op.create_index(
        "timer_due",
        "work_timer",
        ["bot_id", "due_at"],
        unique=False,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.drop_constraint("outbox_status", "outbox", type_="check")
    op.create_check_constraint(
        "outbox_status",
        "outbox",
        "status IN ('queued','sending','retry','sent','failed','uncertain',"
        "'superseded','cancelled','skipped_downtime','suppressed_restore')",
    )
    op.drop_constraint("work_timer_values", "work_timer", type_="check")
    op.create_check_constraint(
        "work_timer_values",
        "work_timer",
        "generation >= 0 AND status IN ('pending','queued','cancelled','sent',"
        "'expired',"
        "'uncertain','skipped_downtime','suppressed_restore')",
    )
    op.create_check_constraint(
        "outbox_kind",
        "outbox",
        "kind IN ('message','card','summary','timer','progress')",
    )
    # W уже имеет факты и отложенные кадры. Адресацию восстанавливаем из связей,
    # не из текста пользователя; уже принятый update не воспроизводится.
    op.execute("UPDATE outbox SET kind='card' WHERE work_card_id IS NOT NULL")
    op.execute(
        "UPDATE outbox o SET workout_id=s.workout_id FROM work_card c "
        "JOIN work_slot s ON s.id=c.slot_id WHERE o.work_card_id=c.id"
    )
    op.execute(
        "UPDATE outbox o SET kind='summary',workout_id=w.id FROM workout w "
        "WHERE o.semantic_key='summary:' || w.id::text"
    )
    op.execute(
        "UPDATE outbox o SET workout_id=e.workout_id FROM event e "
        "WHERE o.event_id=e.id AND o.workout_id IS NULL AND e.workout_id IS NOT NULL"
    )
    for table, field in (("catalog_card", "card_id"), ("work_card", "work_card_id")):
        op.execute(
            f"UPDATE outbox o SET target_message_id=c.message_id FROM {table} c "
            f"WHERE o.{field}=c.id AND o.card_generation=c.generation"
        )
        op.execute(
            f"UPDATE {table} c SET sent_text=o.text,"
            "sent_entities=o.entities,sent_version=o.version "
            f"FROM outbox o WHERE o.id=(SELECT x.id FROM outbox x WHERE x.{field}=c.id "
            "AND x.status='sent' AND x.message_id=c.message_id "
            "AND x.card_generation=c.generation "
            "ORDER BY x.id DESC LIMIT 1)"
        )
    op.execute(
        "UPDATE work_card c SET entities=o.entities FROM outbox o WHERE "
        "o.id=(SELECT x.id FROM outbox x WHERE x.work_card_id=c.id "
        "AND x.card_generation=c.generation ORDER BY x.version DESC,x.id DESC LIMIT 1)"
    )
    op.execute(
        "UPDATE work_timer t SET bot_id=(SELECT e.bot_id FROM event e "
        "WHERE e.workout_id=t.workout_id ORDER BY e.workout_seq DESC NULLS LAST,"
        "e.processed_at DESC LIMIT 1)"
    )
    op.execute(
        "UPDATE work_timer t SET delivery_epoch=p.delivery_epoch "
        "FROM poll_cursor p WHERE t.bot_id=p.bot_id"
    )

    for field in ("card_id", "work_card_id", "progress_id"):
        op.create_index(
            "outbox_pending_" + field,
            "outbox",
            [field],
            postgresql_where=sa.text(
                "status IN ('queued','retry') AND " + field + " IS NOT NULL"
            ),
        )

    for field in ("card_id", "work_card_id", "progress_id"):
        op.create_index(
            "outbox_binding_" + field,
            "outbox",
            [field, "card_generation", "status"],
            postgresql_where=sa.text(field + " IS NOT NULL"),
        )


def downgrade():
    for field in ("card_id", "work_card_id", "progress_id"):
        op.drop_index("outbox_binding_" + field, table_name="outbox")
    for field in ("card_id", "work_card_id", "progress_id"):
        op.drop_index("outbox_pending_" + field, table_name="outbox")
    op.drop_constraint("outbox_kind", "outbox", type_="check")
    op.drop_constraint("outbox_status", "outbox", type_="check")
    op.execute(
        "UPDATE outbox SET status='failed' WHERE status IN "
        "('superseded','cancelled','skipped_downtime','suppressed_restore')"
    )
    op.create_check_constraint(
        "outbox_status",
        "outbox",
        "status IN ('queued','sending','retry','sent','failed','uncertain')",
    )
    op.drop_constraint("work_timer_values", "work_timer", type_="check")
    op.execute(
        "UPDATE work_timer SET status='cancelled' "
        "WHERE status NOT IN ('pending','cancelled','sent','expired')"
    )
    op.create_check_constraint(
        "work_timer_values",
        "work_timer",
        "generation >= 0 AND status IN ('pending','cancelled','sent','expired')",
    )
    op.drop_index(
        "timer_due",
        table_name="work_timer",
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.drop_column("work_timer", "delivery_epoch")
    op.drop_column("work_timer", "bot_id")
    op.drop_column("work_card", "entities")
    op.drop_column("work_card", "sent_version")
    op.drop_column("work_card", "sent_entities")
    op.drop_column("work_card", "sent_text")
    op.drop_constraint("outbox_progress_fk", "outbox", type_="foreignkey")
    op.drop_constraint("outbox_workout_fk", "outbox", type_="foreignkey")
    op.drop_index("outbox_workout", table_name="outbox")
    op.drop_column("outbox", "progress_id")
    op.drop_column("outbox", "force_text")
    op.drop_column("outbox", "target_message_id")
    op.drop_column("outbox", "timer_generation")
    op.drop_column("outbox", "workout_id")
    op.drop_column("outbox", "kind")
    op.drop_column("catalog_card", "sent_version")
    op.drop_column("catalog_card", "sent_entities")
    op.drop_column("catalog_card", "sent_text")
    op.drop_table("notification_key")
    op.drop_table("delivery_progress")
    op.drop_table("delivery_budget")
