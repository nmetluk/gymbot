"""Личные заметки к снимкам занятий и позиций."""

import sqlalchemy as sa
from alembic import op

revision = "0005_reports"
down_revision = "0004_delivery"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint("nonfact_empty", "work_set", type_="check")
    op.create_check_constraint(
        "nonfact_empty",
        "work_set",
        "status = 'done' OR (actual_raw IS NULL AND reps IS NULL "
        "AND weight IS NULL AND (status = 'skipped' OR "
        "(credited_at IS NULL AND credited_seq IS NULL)))",
    )
    op.create_table(
        "work_note",
        sa.Column("workout_id", sa.UUID(), primary_key=True),
        sa.Column("scope", sa.Text(), primary_key=True),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("slot_id", sa.UUID()),
        sa.Column("text", sa.Text()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id", "workout_id"], ["workout.owner_id", "workout.id"]
        ),
        sa.ForeignKeyConstraint(
            ["workout_id", "slot_id"], ["work_slot.workout_id", "work_slot.id"]
        ),
        sa.CheckConstraint("version > 0", name="work_note_version"),
    )


def downgrade():
    # Исходное время остаётся в цепочке ревизий даже при возврате к схеме W/T.
    op.execute(
        "UPDATE work_set SET credited_at=NULL, credited_seq=NULL WHERE status='skipped'"
    )
    op.drop_constraint("nonfact_empty", "work_set", type_="check")
    op.create_check_constraint(
        "nonfact_empty",
        "work_set",
        "status = 'done' OR (actual_raw IS NULL AND reps IS NULL "
        "AND weight IS NULL AND credited_at IS NULL AND credited_seq IS NULL)",
    )
    op.drop_table("work_note")
