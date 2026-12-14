"""Только таблицы работающего среза F. Каталог и тренировки добавляются миграциями."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

metadata = sa.MetaData()
account = sa.Table(
    "account",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("telegram_user_id", sa.BigInteger, nullable=False, unique=True),
    sa.Column("private_chat_id", sa.BigInteger, nullable=False, unique=True),
    sa.Column("zone", sa.Text, nullable=False, server_default="UTC"),
    sa.Column("rest_seconds", sa.Integer, nullable=False, server_default="0"),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("rest_seconds BETWEEN 0 AND 3600", name="account_rest"),
)
dialog = sa.Table(
    "dialog",
    metadata,
    sa.Column(
        "owner_id", UUID(as_uuid=True), sa.ForeignKey("account.id"), primary_key=True
    ),
    sa.Column("chat_id", sa.BigInteger, nullable=False),
    sa.Column("step", sa.Text, nullable=False),
    sa.Column("draft", JSONB, nullable=False, server_default="{}"),
    sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    sa.CheckConstraint("version > 0", name="dialog_version"),
)
processed_update = sa.Table(
    "processed_update",
    metadata,
    sa.Column("bot_id", sa.BigInteger, primary_key=True),
    sa.Column("update_id", sa.BigInteger, primary_key=True),
    sa.Column("owner_id", UUID(as_uuid=True), sa.ForeignKey("account.id")),
    sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False),
)
event = sa.Table(
    "event",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("schema_version", sa.Integer, nullable=False),
    sa.Column("type", sa.Text, nullable=False),
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("owner_id", UUID(as_uuid=True), sa.ForeignKey("account.id")),
    sa.Column("bot_id", sa.BigInteger, nullable=False),
    sa.Column("update_id", sa.BigInteger),
    sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("reason", sa.Text, nullable=False),
    sa.CheckConstraint("schema_version = 1", name="event_schema_version"),
    sa.CheckConstraint("source IN ('telegram', 'worker')", name="event_source"),
)
poll_cursor = sa.Table(
    "poll_cursor",
    metadata,
    sa.Column("bot_id", sa.BigInteger, primary_key=True),
    sa.Column("next_offset", sa.BigInteger),
    sa.Column("last_received_at", sa.DateTime(timezone=True)),
    sa.Column("delivery_epoch", sa.Integer, nullable=False, server_default="1"),
    sa.CheckConstraint("delivery_epoch > 0", name="cursor_epoch"),
)
outbox = sa.Table(
    "outbox",
    metadata,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    sa.Column(
        "event_id", UUID(as_uuid=True), sa.ForeignKey("event.id"), nullable=False
    ),
    sa.Column("semantic_key", sa.Text, nullable=False, unique=True),
    sa.Column("bot_id", sa.BigInteger, nullable=False),
    sa.Column("chat_id", sa.BigInteger, nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("menu", sa.Boolean, nullable=False, server_default="false"),
    sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    sa.Column("delivery_epoch", sa.Integer, nullable=False),
    sa.Column("status", sa.Text, nullable=False, server_default="queued"),
    sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
    sa.Column("dispatch_admitted", sa.Boolean, nullable=False, server_default="true"),
    sa.Column("lease_token", UUID(as_uuid=True)),
    sa.Column("lease_until", sa.DateTime(timezone=True)),
    sa.Column("message_id", sa.BigInteger),
    sa.CheckConstraint(
        "attempts >= 0 AND version > 0 AND delivery_epoch > 0", name="outbox_numbers"
    ),
    sa.CheckConstraint(
        "status IN ('queued','sending','retry','sent','failed','uncertain',"
        "'superseded','cancelled','skipped_downtime','suppressed_restore')",
        name="outbox_status",
    ),
    sa.CheckConstraint(
        "(status = 'sending') = (lease_token IS NOT NULL AND lease_until IS NOT NULL)",
        name="outbox_lease",
    ),
    sa.CheckConstraint(
        "status != 'sent' OR message_id IS NOT NULL", name="outbox_sent"
    ),
)
sa.Index(
    "outbox_ready",
    outbox.c.bot_id,
    outbox.c.available_at,
    postgresql_where=outbox.c.status.in_(["queued", "retry"]),
)
sa.Index(
    "outbox_lease_deadline",
    outbox.c.bot_id,
    outbox.c.lease_until,
    postgresql_where=outbox.c.status == "sending",
)
sa.Index("outbox_chat_order", outbox.c.bot_id, outbox.c.chat_id, outbox.c.id)

# P: владение межтабличными связями выражено составными FK.
exercise = sa.Table(
    "exercise",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "owner_id", UUID(as_uuid=True), sa.ForeignKey("account.id"), nullable=False
    ),
    sa.Column("number", sa.BigInteger, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("description", sa.Text, nullable=False, server_default=""),
    sa.Column("archived", sa.Boolean, nullable=False, server_default="false"),
    sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    sa.UniqueConstraint("owner_id", "number"),
    sa.UniqueConstraint("owner_id", "id"),
    sa.CheckConstraint("number > 0 AND version > 0", name="exercise_numbers"),
)
program = sa.Table(
    "program",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "owner_id", UUID(as_uuid=True), sa.ForeignKey("account.id"), nullable=False
    ),
    sa.Column("number", sa.BigInteger, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    sa.Column("deleted", sa.Boolean, nullable=False, server_default="false"),
    sa.UniqueConstraint("owner_id", "number"),
    sa.UniqueConstraint("owner_id", "id"),
    sa.CheckConstraint("number > 0 AND version > 0", name="program_numbers"),
)
plan_slot = sa.Table(
    "plan_slot",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("owner_id", UUID(as_uuid=True), nullable=False),
    sa.Column("program_id", UUID(as_uuid=True), nullable=False),
    sa.Column("exercise_id", UUID(as_uuid=True), nullable=False),
    sa.Column("position", sa.Integer, nullable=False),
    sa.Column("rest", sa.Integer, nullable=True),  # None=inherit, 0=off
    sa.ForeignKeyConstraint(
        ["owner_id", "program_id"], ["program.owner_id", "program.id"]
    ),
    sa.ForeignKeyConstraint(
        ["owner_id", "exercise_id"], ["exercise.owner_id", "exercise.id"]
    ),
    sa.UniqueConstraint("owner_id", "id"),
    sa.UniqueConstraint("program_id", "id"),
    sa.UniqueConstraint(
        "program_id", "position", deferrable=True, initially="DEFERRED"
    ),
    sa.CheckConstraint(
        "position > 0 AND (rest IS NULL OR rest BETWEEN 0 AND 3600)", name="slot_values"
    ),
)
plan_set = sa.Table(
    "plan_set",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("owner_id", UUID(as_uuid=True), nullable=False),
    sa.Column("slot_id", UUID(as_uuid=True), nullable=False),
    sa.Column("position", sa.Integer, nullable=False),
    sa.Column("raw", sa.Text, nullable=False),
    sa.ForeignKeyConstraint(
        ["owner_id", "slot_id"], ["plan_slot.owner_id", "plan_slot.id"]
    ),
    sa.UniqueConstraint("slot_id", "position", deferrable=True, initially="DEFERRED"),
    sa.CheckConstraint("position > 0", name="set_position"),
)
draft_session = sa.Table(
    "draft_session",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "owner_id", UUID(as_uuid=True), sa.ForeignKey("account.id"), nullable=False
    ),
    sa.Column("program_id", UUID(as_uuid=True), nullable=False),
    sa.Column("exercise_id", UUID(as_uuid=True), nullable=False),
    sa.Column("slot_id", UUID(as_uuid=True)),
    sa.Column("base_version", sa.Integer, nullable=False),
    sa.Column("exercise_version", sa.Integer, nullable=False),
    sa.Column("revision", sa.Integer, nullable=False, server_default="1"),
    sa.Column("items", JSONB, nullable=False, server_default="[]"),
    sa.Column("status", sa.Text, nullable=False, server_default="active"),
    sa.Column("return_state", JSONB, nullable=False),
    sa.ForeignKeyConstraint(
        ["owner_id", "program_id"], ["program.owner_id", "program.id"]
    ),
    sa.ForeignKeyConstraint(
        ["owner_id", "exercise_id"], ["exercise.owner_id", "exercise.id"]
    ),
    sa.ForeignKeyConstraint(
        ["program_id", "slot_id"], ["plan_slot.program_id", "plan_slot.id"]
    ),
    sa.UniqueConstraint("owner_id", "id"),
    sa.CheckConstraint(
        "status IN ('active','closed','cancelled')", name="draft_status"
    ),
    sa.CheckConstraint("revision > 0 AND base_version > 0", name="draft_versions"),
)
sa.Index(
    "one_active_draft",
    draft_session.c.owner_id,
    unique=True,
    postgresql_where=draft_session.c.status == "active",
)
card = sa.Table(
    "catalog_card",
    metadata,
    sa.Column("share_id", UUID(as_uuid=True)),
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "owner_id",
        UUID(as_uuid=True),
        sa.ForeignKey("account.id"),
        nullable=False,
        unique=True,
    ),
    sa.Column("chat_id", sa.BigInteger, nullable=False),
    sa.Column("message_id", sa.BigInteger),
    sa.Column("generation", sa.Integer, nullable=False, server_default="1"),
    sa.Column("version", sa.Integer, nullable=False, server_default="0"),
    sa.Column("text", sa.Text, nullable=False, server_default=""),
    sa.Column("keyboard", JSONB, nullable=False, server_default="{}"),
    sa.UniqueConstraint("owner_id", "id"),
)
action_key = sa.Table(
    "action_key",
    metadata,
    sa.Column("token", sa.Text, primary_key=True),
    sa.Column(
        "owner_id", UUID(as_uuid=True), sa.ForeignKey("account.id"), nullable=False
    ),
    sa.Column(
        "card_id",
        UUID(as_uuid=True),
        nullable=False,
    ),
    sa.Column("generation", sa.Integer, nullable=False),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("action", sa.Text, nullable=False),
    sa.Column("payload", JSONB, nullable=False),
    sa.Column(
        "editor_id",
        UUID(as_uuid=True),
    ),
    sa.Column("editor_revision", sa.Integer),
    sa.ForeignKeyConstraint(
        ["owner_id", "card_id"], ["catalog_card.owner_id", "catalog_card.id"]
    ),
    sa.ForeignKeyConstraint(
        ["owner_id", "editor_id"], ["draft_session.owner_id", "draft_session.id"]
    ),
    sa.Column("relaxed", sa.Boolean, nullable=False, server_default="false"),
)
# Добавления к F имеют defaults, чтобы сохранить существующие диалоги/очередь.
dialog.append_column(sa.Column("state", JSONB, nullable=False, server_default="{}"))
outbox.append_column(
    sa.Column(
        "card_id",
        UUID(as_uuid=True),
        sa.ForeignKey("catalog_card.id", name="outbox_card_fk"),
    )
)
outbox.append_column(sa.Column("keyboard", JSONB))
sa.Index("slot_exercise", plan_slot.c.owner_id, plan_slot.c.exercise_id)

outbox.append_column(sa.Column("card_generation", sa.Integer))

sa.Index("action_card", action_key.c.card_id)

event.append_column(sa.Column("context", JSONB, nullable=False, server_default="{}"))

# W: снимок не зависит от дальнейшего изменения/удаления строк плана.
workout = sa.Table(
    "workout",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "owner_id", UUID(as_uuid=True), sa.ForeignKey("account.id"), nullable=False
    ),
    sa.Column("program_id", UUID(as_uuid=True), nullable=False),
    sa.Column("program_version", sa.Integer, nullable=False),
    sa.Column("program_name", sa.Text, nullable=False),
    sa.Column("mode", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False, server_default="active"),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("ended_at", sa.DateTime(timezone=True)),
    sa.Column("pending_count", sa.Integer, nullable=False),
    sa.Column("event_seq", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("current_slot_id", UUID(as_uuid=True)),
    sa.UniqueConstraint("owner_id", "id"),
    sa.ForeignKeyConstraint(
        ["owner_id", "program_id"], ["program.owner_id", "program.id"]
    ),
    sa.CheckConstraint("mode IN ('sequential','all_at_once')", name="workout_mode"),
    sa.CheckConstraint(
        "status IN ('active','completed','interrupted')", name="workout_status"
    ),
    sa.CheckConstraint("pending_count >= 0 AND event_seq >= 0", name="workout_counts"),
    sa.CheckConstraint("(status = 'active') = (ended_at IS NULL)", name="workout_end"),
)
sa.Index(
    "one_active_workout",
    workout.c.owner_id,
    unique=True,
    postgresql_where=workout.c.status == "active",
)
sa.Index("workout_history", workout.c.owner_id, workout.c.started_at, workout.c.id)
work_slot = sa.Table(
    "work_slot",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("workout_id", UUID(as_uuid=True), nullable=False),
    sa.Column("owner_id", UUID(as_uuid=True), nullable=False),
    sa.Column("source_slot_id", UUID(as_uuid=True)),
    sa.Column("exercise_id", UUID(as_uuid=True), nullable=False),
    sa.Column("position", sa.Integer, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("description", sa.Text, nullable=False),
    sa.Column("rest", sa.Integer, nullable=False),
    sa.Column("source_rest", sa.Integer),  # None=inherit, 0=off, >0=custom
    sa.Column("origin", sa.Text, nullable=False),
    sa.Column("deferred", sa.Boolean, nullable=False, server_default="false"),
    sa.Column("next_no", sa.Integer, nullable=False, server_default="1"),
    sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    sa.ForeignKeyConstraint(
        ["owner_id", "workout_id"], ["workout.owner_id", "workout.id"]
    ),
    sa.ForeignKeyConstraint(
        ["owner_id", "exercise_id"], ["exercise.owner_id", "exercise.id"]
    ),
    sa.UniqueConstraint("workout_id", "id"),
    sa.UniqueConstraint("owner_id", "id"),
    sa.UniqueConstraint("workout_id", "position"),
    sa.CheckConstraint(
        "position > 0 AND next_no > 0 AND version > 0 AND rest BETWEEN 0 AND 3600",
        name="work_slot_values",
    ),
    sa.CheckConstraint("origin IN ('plan','extra')", name="work_slot_origin"),
)
# Цикл workout/current_slot — добавляется после создания обеих таблиц.
workout.append_constraint(
    sa.ForeignKeyConstraint(
        ["id", "current_slot_id"],
        ["work_slot.workout_id", "work_slot.id"],
        name="workout_current_slot",
        use_alter=True,
        deferrable=True,
        initially="DEFERRED",
    )
)
work_set = sa.Table(
    "work_set",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "slot_id", UUID(as_uuid=True), sa.ForeignKey("work_slot.id"), nullable=False
    ),
    sa.Column("position", sa.Integer, nullable=False),
    sa.Column("source_set_id", UUID(as_uuid=True)),
    sa.Column("origin", sa.Text, nullable=False),
    sa.Column("plan_raw", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False, server_default="waiting"),
    sa.Column("actual_raw", sa.Text),
    sa.Column("reps", sa.Numeric(40, 0)),
    sa.Column("weight", sa.Numeric(80, 40)),
    sa.Column("credited_at", sa.DateTime(timezone=True)),
    sa.Column("credited_seq", sa.BigInteger),
    sa.Column("revision", sa.Integer, nullable=False, server_default="0"),
    sa.UniqueConstraint("slot_id", "position"),
    sa.CheckConstraint("position > 0 AND revision >= 0", name="work_set_numbers"),
    sa.CheckConstraint(
        "status IN ('waiting','done','skipped')", name="work_set_status"
    ),
    sa.CheckConstraint("origin IN ('plan','extra')", name="work_set_origin"),
    sa.CheckConstraint(
        "(status = 'done') = (actual_raw IS NOT NULL "
        "AND credited_at IS NOT NULL AND credited_seq IS NOT NULL)",
        name="work_set_fact",
    ),
)
sa.Index("work_set_next", work_set.c.slot_id, work_set.c.status, work_set.c.position)
workout_queue = sa.Table(
    "workout_queue",
    metadata,
    sa.Column(
        "workout_id", UUID(as_uuid=True), sa.ForeignKey("workout.id"), primary_key=True
    ),
    sa.Column("slot_id", UUID(as_uuid=True), primary_key=True),
    sa.Column("rank", sa.BigInteger, nullable=False),
    sa.ForeignKeyConstraint(
        ["workout_id", "slot_id"], ["work_slot.workout_id", "work_slot.id"]
    ),
    sa.UniqueConstraint("workout_id", "rank", deferrable=True, initially="DEFERRED"),
)
work_revision = sa.Table(
    "work_revision",
    metadata,
    sa.Column(
        "set_id", UUID(as_uuid=True), sa.ForeignKey("work_set.id"), primary_key=True
    ),
    sa.Column("revision", sa.Integer, primary_key=True),
    sa.Column("previous_revision", sa.Integer),
    sa.Column(
        "author_id", UUID(as_uuid=True), sa.ForeignKey("account.id"), nullable=False
    ),
    sa.Column("before", JSONB, nullable=False),
    sa.Column("after", JSONB, nullable=False),
    sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
)
work_timer = sa.Table(
    "work_timer",
    metadata,
    sa.Column(
        "workout_id", UUID(as_uuid=True), sa.ForeignKey("workout.id"), primary_key=True
    ),
    sa.Column("generation", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("source_set_id", UUID(as_uuid=True), sa.ForeignKey("work_set.id")),
    sa.Column("due_at", sa.DateTime(timezone=True)),
    sa.Column("status", sa.Text, nullable=False, server_default="cancelled"),
    sa.CheckConstraint(
        "generation >= 0 AND status IN ('pending','queued','cancelled','sent',"
        "'expired',"
        "'uncertain','skipped_downtime','suppressed_restore')",
        name="work_timer_values",
    ),
)
work_card = sa.Table(
    "work_card",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("owner_id", UUID(as_uuid=True), nullable=False),
    sa.Column("slot_id", UUID(as_uuid=True), nullable=False, unique=True),
    sa.Column("chat_id", sa.BigInteger, nullable=False),
    sa.Column("message_id", sa.BigInteger),
    sa.Column("generation", sa.Integer, nullable=False, server_default="1"),
    sa.Column("version", sa.Integer, nullable=False, server_default="0"),
    sa.Column("text", sa.Text, nullable=False, server_default=""),
    sa.Column("keyboard", JSONB, nullable=False, server_default="{}"),
    sa.ForeignKeyConstraint(
        ["owner_id", "slot_id"], ["work_slot.owner_id", "work_slot.id"]
    ),
    sa.UniqueConstraint("owner_id", "id"),
)
work_key = sa.Table(
    "work_key",
    metadata,
    sa.Column("token", sa.Text, primary_key=True),
    sa.Column("owner_id", UUID(as_uuid=True), nullable=False),
    sa.Column("card_id", UUID(as_uuid=True), nullable=False),
    sa.Column("generation", sa.Integer, nullable=False),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("slot_version", sa.Integer, nullable=False),
    sa.Column("action", sa.Text, nullable=False),
    sa.Column("payload", JSONB, nullable=False),
    sa.ForeignKeyConstraint(
        ["owner_id", "card_id"], ["work_card.owner_id", "work_card.id"]
    ),
)
sa.Index("work_key_card", work_key.c.card_id)
work_change = sa.Table(
    "work_change",
    metadata,
    sa.Column(
        "workout_id", UUID(as_uuid=True), sa.ForeignKey("workout.id"), primary_key=True
    ),
    sa.Column("seq", sa.BigInteger, primary_key=True),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
)
outbox.append_column(
    sa.Column(
        "work_card_id",
        UUID(as_uuid=True),
        sa.ForeignKey("work_card.id", name="outbox_work_card_fk"),
    )
)
event.append_column(
    sa.Column(
        "workout_id",
        UUID(as_uuid=True),
        sa.ForeignKey("workout.id", name="event_workout_fk"),
    )
)
event.append_column(sa.Column("workout_seq", sa.BigInteger))
sa.Index("event_workout_seq", event.c.workout_id, event.c.workout_seq, unique=True)
work_transfer = sa.Table(
    "work_transfer",
    metadata,
    sa.Column(
        "workout_id", UUID(as_uuid=True), sa.ForeignKey("workout.id"), primary_key=True
    ),
    sa.Column(
        "program_id", UUID(as_uuid=True), sa.ForeignKey("program.id"), nullable=False
    ),
    sa.Column("selected", JSONB, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

outbox.append_column(sa.Column("entities", JSONB))

workout.append_constraint(
    sa.CheckConstraint(
        "status != 'completed' OR pending_count = 0", name="completed_empty"
    )
)
workout.append_constraint(
    sa.CheckConstraint(
        "status = 'active' OR current_slot_id IS NULL", name="terminal_no_current"
    )
)
work_set.append_constraint(
    sa.CheckConstraint(
        "status = 'done' OR (actual_raw IS NULL AND reps IS NULL "
        "AND weight IS NULL AND (status = 'skipped' OR "
        "(credited_at IS NULL AND credited_seq IS NULL)))",
        name="nonfact_empty",
    )
)
work_revision.append_constraint(
    sa.CheckConstraint(
        "revision > 0 AND (previous_revision IS NULL "
        "OR previous_revision = revision - 1)",
        name="revision_chain",
    )
)
event.append_constraint(
    sa.CheckConstraint(
        "(workout_id IS NULL) = (workout_seq IS NULL)", name="event_workout_pair"
    )
)

work_slot.append_constraint(
    sa.CheckConstraint(
        "source_rest IS NULL OR source_rest BETWEEN 0 AND 3600", name="work_source_rest"
    )
)

# T: lease остаётся у outbox, бюджет общий для процессов одного бота.
delivery_budget = sa.Table(
    "delivery_budget",
    metadata,
    sa.Column("bot_id", sa.BigInteger, primary_key=True),
    sa.Column("chat_id", sa.BigInteger, primary_key=True),  # 0 = общий бюджет бота
    sa.Column("last_was_delete", sa.Boolean, nullable=False, server_default="false"),
    sa.Column("next_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("paused_until", sa.DateTime(timezone=True), nullable=False),
)
delivery_progress = sa.Table(
    "delivery_progress",
    metadata,
    sa.Column(
        "workout_id", UUID(as_uuid=True), sa.ForeignKey("workout.id"), primary_key=True
    ),
    sa.Column("bot_id", sa.BigInteger, nullable=False),
    sa.Column("chat_id", sa.BigInteger, nullable=False),
    sa.Column("message_id", sa.BigInteger),
    sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    sa.Column("delivered", sa.Integer, nullable=False, server_default="0"),
    sa.Column("total", sa.Integer, nullable=False),
    sa.Column("last_report_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    sa.CheckConstraint(
        "version > 0 AND delivered >= 0 AND total > 0", name="progress_values"
    ),
)
notification_key = sa.Table(
    "notification_key",
    metadata,
    sa.Column("token", sa.Text, primary_key=True),
    sa.Column(
        "owner_id", UUID(as_uuid=True), sa.ForeignKey("account.id"), nullable=False
    ),
    sa.Column("workout_id", UUID(as_uuid=True), nullable=False),
    sa.Column("outbox_id", sa.BigInteger, sa.ForeignKey("outbox.id"), nullable=False),
    sa.Column("chat_id", sa.BigInteger, nullable=False),
    sa.Column("message_id", sa.BigInteger),
    sa.ForeignKeyConstraint(
        ["owner_id", "workout_id"], ["workout.owner_id", "workout.id"]
    ),
)
card.append_column(
    sa.Column("intro_pending", sa.Boolean, nullable=False, server_default="false")
)
for table in (card, work_card):
    table.append_column(sa.Column("sent_text", sa.Text))
    table.append_column(sa.Column("sent_entities", JSONB))
    table.append_column(sa.Column("sent_version", sa.Integer))
work_card.append_column(sa.Column("entities", JSONB))
outbox.append_column(
    sa.Column("kind", sa.Text, nullable=False, server_default="message")
)
outbox.append_column(
    sa.Column(
        "workout_id",
        UUID(as_uuid=True),
        sa.ForeignKey("workout.id", name="outbox_workout_fk"),
    )
)
outbox.append_column(sa.Column("timer_generation", sa.BigInteger))
outbox.append_column(sa.Column("target_message_id", sa.BigInteger))
outbox.append_column(sa.Column("export_payload", JSONB(none_as_null=True)))
outbox.append_constraint(
    sa.CheckConstraint(
        "(kind='export') = (export_payload IS NOT NULL) AND "
        "(kind<>'export' OR (jsonb_typeof(export_payload)='object' AND "
        "export_payload ?& ARRAY['format','count'] AND "
        "export_payload->>'format' IS NOT NULL AND "
        "export_payload->>'format' IN ('csv','xlsx') AND "
        "jsonb_typeof(export_payload->'count')='number' AND "
        "((status IN ('queued','retry','sending') AND export_payload ? 'rows' AND "
        "jsonb_typeof(export_payload->'rows')='array') OR "
        "(status NOT IN ('queued','retry','sending') AND NOT export_payload ? 'rows')) "
        "AND chat_id>0 "
        "AND target_message_id IS NULL AND card_id IS NULL AND work_card_id IS NULL "
        "AND progress_id IS NULL AND workout_id IS NULL AND NOT menu))",
        name="outbox_export",
    )
)
outbox.append_column(sa.Column("chart_payload", JSONB(none_as_null=True)))
outbox.append_constraint(
    sa.CheckConstraint(
        "(kind='chart') = (chart_payload IS NOT NULL) AND "
        "(kind<>'chart' OR (jsonb_typeof(chart_payload)='object' AND chat_id>0 "
        "AND target_message_id IS NULL AND card_id IS NULL AND work_card_id IS NULL "
        "AND progress_id IS NULL AND workout_id IS NULL AND NOT menu))",
        name="outbox_chart",
    )
)
outbox.append_column(sa.Column("delete_before", sa.DateTime(timezone=True)))
outbox.append_column(
    sa.Column("force_text", sa.Boolean, nullable=False, server_default="false")
)
outbox.append_column(
    sa.Column(
        "progress_id",
        UUID(as_uuid=True),
        sa.ForeignKey("delivery_progress.workout_id", name="outbox_progress_fk"),
    )
)
outbox.append_constraint(
    sa.CheckConstraint(
        "kind IN ('message','card','summary','timer','progress',"
        "'delete_input','delete_bot','chart','export')",
        name="outbox_kind",
    )
)
outbox.append_constraint(
    sa.CheckConstraint(
        "kind NOT IN ('delete_input','delete_bot') OR (target_message_id IS NOT NULL "
        "AND target_message_id > 0 AND chat_id > 0 "
        "AND delete_before IS NOT NULL "
        "AND card_id IS NULL AND work_card_id IS NULL AND progress_id IS NULL "
        "AND workout_id IS NULL AND timer_generation IS NULL "
        "AND text = '' AND NOT menu)",
        name="outbox_delete_input",
    )
)
sa.Index(
    "outbox_bot_receipts",
    outbox.c.bot_id,
    outbox.c.chat_id,
    outbox.c.delivery_epoch,
    postgresql_where=sa.text("target_message_id IS NULL AND message_id IS NOT NULL"),
)
sa.Index("outbox_workout", outbox.c.workout_id, outbox.c.status)
work_timer.append_column(sa.Column("bot_id", sa.BigInteger))
work_timer.append_column(
    sa.Column("delivery_epoch", sa.Integer, nullable=False, server_default="1")
)
sa.Index(
    "timer_due",
    work_timer.c.bot_id,
    work_timer.c.due_at,
    postgresql_where=work_timer.c.status == "pending",
)

for field in ("card_id", "work_card_id", "progress_id"):
    sa.Index(
        "outbox_pending_" + field,
        getattr(outbox.c, field),
        postgresql_where=sa.and_(
            outbox.c.status.in_(["queued", "retry"]),
            getattr(outbox.c, field).is_not(None),
        ),
    )

for field in ("card_id", "work_card_id", "progress_id"):
    sa.Index(
        "outbox_binding_" + field,
        getattr(outbox.c, field),
        outbox.c.card_generation,
        outbox.c.status,
        postgresql_where=getattr(outbox.c, field).is_not(None),
    )

# Заметка сохраняет версию даже после явного удаления текста.
work_note = sa.Table(
    "work_note",
    metadata,
    sa.Column("workout_id", UUID(as_uuid=True), primary_key=True),
    sa.Column("scope", sa.Text, primary_key=True),
    sa.Column("owner_id", UUID(as_uuid=True), nullable=False),
    sa.Column("slot_id", UUID(as_uuid=True)),
    sa.Column("text", sa.Text),
    sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(
        ["owner_id", "workout_id"], ["workout.owner_id", "workout.id"]
    ),
    sa.ForeignKeyConstraint(
        ["workout_id", "slot_id"], ["work_slot.workout_id", "work_slot.id"]
    ),
    sa.CheckConstraint("version > 0", name="work_note_version"),
)


sa.Index(
    "work_slot_exercise_workout",
    work_slot.c.owner_id,
    work_slot.c.exercise_id,
    work_slot.c.workout_id,
)
sa.Index(
    "workout_program_history",
    workout.c.owner_id,
    workout.c.program_id,
    workout.c.started_at,
    workout.c.id,
)


# Сквозная техническая корреляция не содержит адресации Telegram.
event.append_column(
    sa.Column(
        "correlation_id",
        UUID(as_uuid=True),
        nullable=False,
        server_default=sa.text("gen_random_uuid()"),
    )
)
sa.Index("event_correlation", event.c.correlation_id)

erasure_receipt = sa.Table(
    "erasure_receipt",
    metadata,
    sa.Column("operation_id", UUID(as_uuid=True), primary_key=True),
    sa.Column("subject_digest", sa.Text, nullable=False),
    sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
)


# GYM-030: опубликованный неизменяемый план; импортированная копия не зависит от автора.
program_share = sa.Table(
    "program_share",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("owner_id", UUID(as_uuid=True), nullable=False),
    sa.Column("program_id", UUID(as_uuid=True), nullable=False),
    sa.Column("token", sa.Text, nullable=False, unique=True),
    sa.Column("snapshot", JSONB, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("revoked_at", sa.DateTime(timezone=True)),
    sa.ForeignKeyConstraint(
        ["owner_id", "program_id"], ["program.owner_id", "program.id"]
    ),
    sa.CheckConstraint(
        "length(token)=34 AND jsonb_typeof(snapshot)='object'",
        name="program_share_value",
    ),
)
sa.Index(
    "program_share_owner_plan", program_share.c.owner_id, program_share.c.program_id
)
program_import = sa.Table(
    "program_import",
    metadata,
    sa.Column(
        "owner_id", UUID(as_uuid=True), sa.ForeignKey("account.id"), primary_key=True
    ),
    # Без FK к публикации: отзыв/стирание автора не затрагивает независимую копию.
    sa.Column("share_id", UUID(as_uuid=True), primary_key=True),
    sa.Column("program_id", UUID(as_uuid=True), nullable=False),
    sa.ForeignKeyConstraint(
        ["owner_id", "program_id"], ["program.owner_id", "program.id"]
    ),
)
