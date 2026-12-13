"""Индексы общего упражнения и отфильтрованной курсорной истории."""

from alembic import op

revision = "0006_reports_navigation"
down_revision = "0005_reports"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index(
        "work_slot_exercise_workout",
        "work_slot",
        ["owner_id", "exercise_id", "workout_id"],
    )
    op.create_index(
        "workout_program_history",
        "workout",
        ["owner_id", "program_id", "started_at", "id"],
    )


def downgrade():
    op.drop_index("workout_program_history", table_name="workout")
    op.drop_index("work_slot_exercise_workout", table_name="work_slot")
