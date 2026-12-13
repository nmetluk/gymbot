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
