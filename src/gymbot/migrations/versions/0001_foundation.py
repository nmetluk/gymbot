"""Первый срез F"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_foundation"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "account",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("telegram_user_id", sa.BigInteger(), nullable=False),
        sa.Column("private_chat_id", sa.BigInteger(), nullable=False),
        sa.Column("zone", sa.Text(), server_default="UTC", nullable=False),
        sa.Column("rest_seconds", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("rest_seconds BETWEEN 0 AND 3600", name="account_rest"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("private_chat_id"),
        sa.UniqueConstraint("telegram_user_id"),
    )
    op.create_table(
        "poll_cursor",
        sa.Column("bot_id", sa.BigInteger(), nullable=False),
        sa.Column("next_offset", sa.BigInteger(), nullable=True),
        sa.Column("last_received_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivery_epoch", sa.Integer(), server_default="1", nullable=False),
        sa.CheckConstraint("delivery_epoch > 0", name="cursor_epoch"),
        sa.PrimaryKeyConstraint("bot_id"),
    )
    op.create_table(
        "dialog",
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("step", sa.Text(), nullable=False),
        sa.Column(
            "draft",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.CheckConstraint("version > 0", name="dialog_version"),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["account.id"],
        ),
        sa.PrimaryKeyConstraint("owner_id"),
    )
    op.create_table(
        "event",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=True),
        sa.Column("bot_id", sa.BigInteger(), nullable=False),
        sa.Column("update_id", sa.BigInteger(), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.CheckConstraint("source IN ('telegram', 'worker')", name="event_source"),
        sa.CheckConstraint("schema_version = 1", name="event_schema_version"),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["account.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "processed_update",
        sa.Column("bot_id", sa.BigInteger(), nullable=False),
        sa.Column("update_id", sa.BigInteger(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["account.id"],
        ),
        sa.PrimaryKeyConstraint("bot_id", "update_id"),
    )
    op.create_table(
        "outbox",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("event_id", sa.UUID(), nullable=False),
        sa.Column("semantic_key", sa.Text(), nullable=False),
        sa.Column("bot_id", sa.BigInteger(), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("menu", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("delivery_epoch", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), server_default="queued", nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("lease_token", sa.UUID(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("message_id", sa.BigInteger(), nullable=True),
        sa.CheckConstraint(
            "(status = 'sending') = "
            "(lease_token IS NOT NULL AND lease_until IS NOT NULL)",
            name="outbox_lease",
        ),
        sa.CheckConstraint(
            "status != 'sent' OR message_id IS NOT NULL", name="outbox_sent"
        ),
        sa.CheckConstraint(
            "status IN ('queued','sending','retry','sent','failed','uncertain')",
            name="outbox_status",
        ),
        sa.CheckConstraint(
            "attempts >= 0 AND version > 0 AND delivery_epoch > 0",
            name="outbox_numbers",
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["event.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("semantic_key"),
    )
    op.create_index(
        "outbox_chat_order", "outbox", ["bot_id", "chat_id", "id"], unique=False
    )
    op.create_index(
        "outbox_ready",
        "outbox",
        ["bot_id", "available_at"],
        unique=False,
        postgresql_where=sa.text("status IN ('queued', 'retry')"),
    )


def downgrade():
    op.drop_index(
        "outbox_ready",
        table_name="outbox",
        postgresql_where=sa.text("status IN ('queued', 'retry')"),
    )
    op.drop_index("outbox_chat_order", table_name="outbox")
    op.drop_table("outbox")
    op.drop_table("processed_update")
    op.drop_table("event")
    op.drop_table("dialog")
    op.drop_table("poll_cursor")
    op.drop_table("account")
