"""Неизменяемые снимки, очередь, факты и карточки W."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003_workouts"
down_revision = "0002_catalog"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workout",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("program_id", sa.UUID(), nullable=False),
        sa.Column("program_version", sa.Integer(), nullable=False),
        sa.Column("program_name", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pending_count", sa.Integer(), nullable=False),
        sa.Column("event_seq", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("current_slot_id", sa.UUID(), nullable=True),
        sa.CheckConstraint(
            "(status = 'active') = (ended_at IS NULL)", name="workout_end"
        ),
        sa.CheckConstraint("mode IN ('sequential','all_at_once')", name="workout_mode"),
        sa.CheckConstraint(
            "status IN ('active','completed','interrupted')", name="workout_status"
        ),
        sa.CheckConstraint(
            "pending_count >= 0 AND event_seq >= 0", name="workout_counts"
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "program_id"],
            ["program.owner_id", "program.id"],
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["account.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "id"),
    )
    op.create_index(
        "one_active_workout",
        "workout",
        ["owner_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index(
        "workout_history", "workout", ["owner_id", "started_at", "id"], unique=False
    )
    op.create_table(
        "work_change",
        sa.Column("workout_id", sa.UUID(), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["workout_id"],
            ["workout.id"],
        ),
        sa.PrimaryKeyConstraint("workout_id", "seq"),
    )
    op.create_table(
        "work_slot",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("workout_id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("source_slot_id", sa.UUID(), nullable=True),
        sa.Column("exercise_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("rest", sa.Integer(), nullable=False),
        sa.Column("source_rest", sa.Integer(), nullable=True),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("deferred", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("next_no", sa.Integer(), server_default="1", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.CheckConstraint("origin IN ('plan','extra')", name="work_slot_origin"),
        sa.CheckConstraint(
            "position > 0 AND next_no > 0 AND version > 0 AND rest BETWEEN 0 AND 3600",
            name="work_slot_values",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "exercise_id"],
            ["exercise.owner_id", "exercise.id"],
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "workout_id"],
            ["workout.owner_id", "workout.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "id"),
        sa.UniqueConstraint("workout_id", "id"),
        sa.UniqueConstraint("workout_id", "position"),
    )
    op.create_table(
        "work_transfer",
        sa.Column("workout_id", sa.UUID(), nullable=False),
        sa.Column("program_id", sa.UUID(), nullable=False),
        sa.Column("selected", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["program_id"],
            ["program.id"],
        ),
        sa.ForeignKeyConstraint(
            ["workout_id"],
            ["workout.id"],
        ),
        sa.PrimaryKeyConstraint("workout_id"),
    )
    op.create_table(
        "work_card",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("slot_id", sa.UUID(), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("message_id", sa.BigInteger(), nullable=True),
        sa.Column("generation", sa.Integer(), server_default="1", nullable=False),
        sa.Column("version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("text", sa.Text(), server_default="", nullable=False),
        sa.Column(
            "keyboard",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "slot_id"],
            ["work_slot.owner_id", "work_slot.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "id"),
        sa.UniqueConstraint("slot_id"),
    )
    op.create_table(
        "work_set",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("slot_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("source_set_id", sa.UUID(), nullable=True),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("plan_raw", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="waiting", nullable=False),
        sa.Column("actual_raw", sa.Text(), nullable=True),
        sa.Column("reps", sa.Numeric(precision=40, scale=0), nullable=True),
        sa.Column("weight", sa.Numeric(precision=80, scale=40), nullable=True),
        sa.Column("credited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("credited_seq", sa.BigInteger(), nullable=True),
        sa.Column("revision", sa.Integer(), server_default="0", nullable=False),
        sa.CheckConstraint(
            "(status = 'done') = (actual_raw IS NOT NULL "
            "AND credited_at IS NOT NULL AND credited_seq IS NOT NULL)",
            name="work_set_fact",
        ),
        sa.CheckConstraint("origin IN ('plan','extra')", name="work_set_origin"),
        sa.CheckConstraint(
            "status IN ('waiting','done','skipped')", name="work_set_status"
        ),
        sa.CheckConstraint("position > 0 AND revision >= 0", name="work_set_numbers"),
        sa.ForeignKeyConstraint(
            ["slot_id"],
            ["work_slot.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slot_id", "position"),
    )
    op.create_index(
        "work_set_next", "work_set", ["slot_id", "status", "position"], unique=False
    )
    op.create_table(
        "workout_queue",
        sa.Column("workout_id", sa.UUID(), nullable=False),
        sa.Column("slot_id", sa.UUID(), nullable=False),
        sa.Column("rank", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["workout_id", "slot_id"],
            ["work_slot.workout_id", "work_slot.id"],
        ),
        sa.ForeignKeyConstraint(
            ["workout_id"],
            ["workout.id"],
        ),
        sa.PrimaryKeyConstraint("workout_id", "slot_id"),
        sa.UniqueConstraint(
            "workout_id", "rank", deferrable=True, initially="DEFERRED"
        ),
    )
    op.create_table(
        "work_key",
        sa.Column("token", sa.Text(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("card_id", sa.UUID(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("slot_version", sa.Integer(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id", "card_id"],
            ["work_card.owner_id", "work_card.id"],
        ),
        sa.PrimaryKeyConstraint("token"),
    )
    op.create_index("work_key_card", "work_key", ["card_id"], unique=False)
    op.create_table(
        "work_revision",
        sa.Column("set_id", sa.UUID(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("previous_revision", sa.Integer(), nullable=True),
        sa.Column("author_id", sa.UUID(), nullable=False),
        sa.Column("before", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("after", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["author_id"],
            ["account.id"],
        ),
        sa.ForeignKeyConstraint(
            ["set_id"],
            ["work_set.id"],
        ),
        sa.PrimaryKeyConstraint("set_id", "revision"),
    )
    op.create_table(
        "work_timer",
        sa.Column("workout_id", sa.UUID(), nullable=False),
        sa.Column("generation", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("source_set_id", sa.UUID(), nullable=True),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.Text(), server_default="cancelled", nullable=False),
        sa.CheckConstraint(
            "generation >= 0 AND status IN ('pending','cancelled','sent','expired')",
            name="work_timer_values",
        ),
        sa.ForeignKeyConstraint(
            ["source_set_id"],
            ["work_set.id"],
        ),
        sa.ForeignKeyConstraint(
            ["workout_id"],
            ["workout.id"],
        ),
        sa.PrimaryKeyConstraint("workout_id"),
    )
    op.create_foreign_key(
        "workout_current_slot",
        "workout",
        "work_slot",
        ["id", "current_slot_id"],
        ["workout_id", "id"],
        deferrable=True,
        initially="DEFERRED",
    )
    op.add_column("outbox", sa.Column("entities", postgresql.JSONB(), nullable=True))
    op.add_column("event", sa.Column("workout_id", sa.UUID(), nullable=True))
    op.add_column("event", sa.Column("workout_seq", sa.BigInteger(), nullable=True))
    op.create_index(
        "event_workout_seq", "event", ["workout_id", "workout_seq"], unique=True
    )
    op.create_foreign_key(
        "event_workout_fk", "event", "workout", ["workout_id"], ["id"]
    )
    op.add_column("outbox", sa.Column("work_card_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "outbox_work_card_fk", "outbox", "work_card", ["work_card_id"], ["id"]
    )

    op.create_check_constraint(
        "completed_empty", "workout", "status != 'completed' OR pending_count = 0"
    )
    op.create_check_constraint(
        "terminal_no_current", "workout", "status = 'active' OR current_slot_id IS NULL"
    )
    op.create_check_constraint(
        "nonfact_empty",
        "work_set",
        "status = 'done' OR (actual_raw IS NULL AND reps IS NULL "
        "AND weight IS NULL AND credited_at IS NULL AND credited_seq IS NULL)",
    )
    op.create_check_constraint(
        "revision_chain",
        "work_revision",
        "revision > 0 AND (previous_revision IS NULL "
        "OR previous_revision = revision - 1)",
    )
    op.create_check_constraint(
        "event_workout_pair", "event", "(workout_id IS NULL) = (workout_seq IS NULL)"
    )
    op.create_check_constraint(
        "work_source_rest",
        "work_slot",
        "source_rest IS NULL OR source_rest BETWEEN 0 AND 3600",
    )


def downgrade():
    op.drop_constraint("event_workout_pair", "event", type_="check")
    op.drop_column("outbox", "entities")
    op.drop_constraint("workout_current_slot", "workout", type_="foreignkey")
    op.drop_constraint("outbox_work_card_fk", "outbox", type_="foreignkey")
    op.drop_column("outbox", "work_card_id")
    op.drop_constraint("event_workout_fk", "event", type_="foreignkey")
    op.drop_index("event_workout_seq", table_name="event")
    op.drop_column("event", "workout_seq")
    op.drop_column("event", "workout_id")
    op.drop_table("work_timer")
    op.drop_table("work_revision")
    op.drop_index("work_key_card", table_name="work_key")
    op.drop_table("work_key")
    op.drop_table("workout_queue")
    op.drop_index("work_set_next", table_name="work_set")
    op.drop_table("work_set")
    op.drop_table("work_card")
    op.drop_table("work_transfer")
    op.drop_table("work_slot")
    op.drop_table("work_change")
    op.drop_index("workout_history", table_name="workout")
    op.drop_index(
        "one_active_workout",
        table_name="workout",
        postgresql_where=sa.text("status = 'active'"),
    )
    op.drop_table("workout")
