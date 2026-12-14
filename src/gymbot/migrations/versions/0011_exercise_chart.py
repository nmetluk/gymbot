"""Снимок явно запрошенного графика упражнения в очереди."""

from alembic import op
from sqlalchemy import Column
from sqlalchemy.dialects.postgresql import JSONB

revision = "0011_exercise_chart"
down_revision = "0010_bot_cleanup"
branch_labels = None
depends_on = None

KINDS = "'message','card','summary','timer','progress','delete_input','delete_bot'"


def upgrade():
    op.add_column("outbox", Column("chart_payload", JSONB(none_as_null=True)))
    op.drop_constraint("outbox_kind", "outbox", type_="check")
    op.create_check_constraint("outbox_kind", "outbox", f"kind IN ({KINDS},'chart')")
    op.create_check_constraint(
        "outbox_chart",
        "outbox",
        "(kind='chart') = (chart_payload IS NOT NULL) AND "
        "(kind<>'chart' OR (jsonb_typeof(chart_payload)='object' AND chat_id>0 "
        "AND target_message_id IS NULL AND card_id IS NULL AND work_card_id IS NULL "
        "AND progress_id IS NULL AND workout_id IS NULL AND NOT menu))",
    )


def downgrade():
    op.execute("DELETE FROM outbox WHERE kind='chart'")
    op.drop_constraint("outbox_chart", "outbox", type_="check")
    op.drop_constraint("outbox_kind", "outbox", type_="check")
    op.create_check_constraint("outbox_kind", "outbox", f"kind IN ({KINDS})")
    op.drop_column("outbox", "chart_payload")
