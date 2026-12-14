"""Снимок CSV/XLSX в очереди, без файлов на диске."""

from alembic import op
from sqlalchemy import Column
from sqlalchemy.dialects.postgresql import JSONB

revision = "0012_results_export"
down_revision = "0011_exercise_chart"
branch_labels = None
depends_on = None

KINDS = (
    "'message','card','summary','timer','progress','delete_input','delete_bot','chart'"
)
CHECK = (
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
    "AND progress_id IS NULL AND workout_id IS NULL AND NOT menu))"
)


def upgrade():
    op.add_column("outbox", Column("export_payload", JSONB(none_as_null=True)))
    op.drop_constraint("outbox_kind", "outbox", type_="check")
    op.create_check_constraint("outbox_kind", "outbox", f"kind IN ({KINDS},'export')")
    op.create_check_constraint("outbox_export", "outbox", CHECK)
    op.execute("""
        CREATE FUNCTION compact_results_export() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF NEW.kind='export' AND NEW.status NOT IN ('queued','retry','sending') THEN
            NEW.export_payload := NEW.export_payload - 'rows';
          END IF;
          RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER compact_results_export BEFORE INSERT OR UPDATE ON outbox
        FOR EACH ROW WHEN (NEW.kind='export' AND
          NEW.status NOT IN ('queued','retry','sending'))
        EXECUTE FUNCTION compact_results_export()
    """)


def downgrade():
    op.execute("DROP TRIGGER compact_results_export ON outbox")
    op.execute("DROP FUNCTION compact_results_export()")
    op.execute("DELETE FROM outbox WHERE kind='export'")
    op.drop_constraint("outbox_export", "outbox", type_="check")
    op.drop_constraint("outbox_kind", "outbox", type_="check")
    op.create_check_constraint("outbox_kind", "outbox", f"kind IN ({KINDS})")
    op.drop_column("outbox", "export_payload")
