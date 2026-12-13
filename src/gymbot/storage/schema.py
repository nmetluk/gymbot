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
    sa.Column("lease_token", UUID(as_uuid=True)),
    sa.Column("lease_until", sa.DateTime(timezone=True)),
    sa.Column("message_id", sa.BigInteger),
    sa.CheckConstraint(
        "attempts >= 0 AND version > 0 AND delivery_epoch > 0", name="outbox_numbers"
    ),
    sa.CheckConstraint(
        "status IN ('queued','sending','retry','sent','failed','uncertain')",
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
