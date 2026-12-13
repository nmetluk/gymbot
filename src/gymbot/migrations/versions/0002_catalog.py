"""catalog"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002_catalog"
down_revision = "0001_foundation"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "catalog_card",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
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
            ["owner_id"],
            ["account.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id"),
        sa.UniqueConstraint("owner_id", "id"),
    )
    op.create_table(
        "exercise",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("number", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("archived", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.CheckConstraint("number > 0 AND version > 0", name="exercise_numbers"),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["account.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "id"),
        sa.UniqueConstraint("owner_id", "number"),
    )
    op.create_table(
        "program",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("number", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("deleted", sa.Boolean(), server_default="false", nullable=False),
        sa.CheckConstraint("number > 0 AND version > 0", name="program_numbers"),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["account.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "id"),
        sa.UniqueConstraint("owner_id", "number"),
    )
    op.create_table(
        "plan_slot",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("program_id", sa.UUID(), nullable=False),
        sa.Column("exercise_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("rest", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "position > 0 AND (rest IS NULL OR rest BETWEEN 0 AND 3600)",
            name="slot_values",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "exercise_id"],
            ["exercise.owner_id", "exercise.id"],
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "program_id"],
            ["program.owner_id", "program.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "id"),
        sa.UniqueConstraint("program_id", "id"),
        sa.UniqueConstraint(
            "program_id", "position", deferrable=True, initially="DEFERRED"
        ),
    )
    op.create_index(
        "slot_exercise", "plan_slot", ["owner_id", "exercise_id"], unique=False
    )
    op.create_table(
        "draft_session",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("program_id", sa.UUID(), nullable=False),
        sa.Column("exercise_id", sa.UUID(), nullable=False),
        sa.Column("slot_id", sa.UUID(), nullable=True),
        sa.Column("base_version", sa.Integer(), nullable=False),
        sa.Column("exercise_version", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "items",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
        sa.Column(
            "return_state", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('active','closed','cancelled')", name="draft_status"
        ),
        sa.CheckConstraint("revision > 0 AND base_version > 0", name="draft_versions"),
        sa.ForeignKeyConstraint(
            ["owner_id", "exercise_id"],
            ["exercise.owner_id", "exercise.id"],
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "program_id"],
            ["program.owner_id", "program.id"],
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["account.id"],
        ),
        sa.ForeignKeyConstraint(
            ["program_id", "slot_id"],
            ["plan_slot.program_id", "plan_slot.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "id"),
    )
    op.create_index(
        "one_active_draft",
        "draft_session",
        ["owner_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_table(
        "plan_set",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("slot_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("raw", sa.Text(), nullable=False),
        sa.CheckConstraint("position > 0", name="set_position"),
        sa.ForeignKeyConstraint(
            ["owner_id", "slot_id"],
            ["plan_slot.owner_id", "plan_slot.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "slot_id", "position", deferrable=True, initially="DEFERRED"
        ),
    )
    op.create_table(
        "action_key",
        sa.Column("token", sa.Text(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("card_id", sa.UUID(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("editor_id", sa.UUID(), nullable=True),
        sa.Column("editor_revision", sa.Integer(), nullable=True),
        sa.Column("relaxed", sa.Boolean(), server_default="false", nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id", "card_id"],
            ["catalog_card.owner_id", "catalog_card.id"],
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "editor_id"],
            ["draft_session.owner_id", "draft_session.id"],
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["account.id"],
        ),
        sa.PrimaryKeyConstraint("token"),
    )
    op.add_column(
        "event",
        sa.Column("context", postgresql.JSONB(), nullable=False, server_default="{}"),
    )
    op.create_index("action_card", "action_key", ["card_id"])
    op.add_column(
        "dialog",
        sa.Column(
            "state",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
    )
    op.add_column("outbox", sa.Column("card_id", sa.UUID(), nullable=True))
    op.add_column(
        "outbox",
        sa.Column("keyboard", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column("outbox", sa.Column("card_generation", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "outbox_card_fk", "outbox", "catalog_card", ["card_id"], ["id"]
    )


def downgrade():
    op.drop_constraint("outbox_card_fk", "outbox", type_="foreignkey")
    op.drop_column("outbox", "card_generation")
    op.drop_column("outbox", "keyboard")
    op.drop_column("outbox", "card_id")
    op.drop_column("dialog", "state")
    op.drop_column("event", "context")
    op.drop_index("action_card", table_name="action_key")
    op.drop_table("action_key")
    op.drop_table("plan_set")
    op.drop_index(
        "one_active_draft",
        table_name="draft_session",
        postgresql_where=sa.text("status = 'active'"),
    )
    op.drop_table("draft_session")
    op.drop_index("slot_exercise", table_name="plan_slot")
    op.drop_table("plan_slot")
    op.drop_table("program")
    op.drop_table("exercise")
    op.drop_table("catalog_card")
