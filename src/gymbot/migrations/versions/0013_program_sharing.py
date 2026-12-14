"""Неизменяемые публикации и квитанции импорта программ."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

from gymbot.storage.schema import program_import, program_share

revision = "0013_program_sharing"
down_revision = "0012_results_export"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    program_share.create(bind)
    program_import.create(bind)
    op.add_column("catalog_card", sa.Column("share_id", UUID(as_uuid=True)))


def downgrade():
    bind = op.get_bind()
    op.drop_column("catalog_card", "share_id")
    program_import.drop(bind)
    program_share.drop(bind)
