"""Резерв до HTTP отделён от потенциально начатой внешней попытки."""

import sqlalchemy as sa
from alembic import op

revision = "0009_dispatch_admission"
down_revision = "0008_input_cleanup"
branch_labels = None
depends_on = None


def upgrade():
    # True — консервативный backfill старого sending: HTTP мог начаться.
    # Новый протокол явно ставит False только при выдаче нового резерва.
    op.add_column(
        "outbox",
        sa.Column(
            "dispatch_admitted", sa.Boolean, nullable=False, server_default="true"
        ),
    )
    op.create_index(
        "outbox_lease_deadline",
        "outbox",
        ["bot_id", "lease_until"],
        postgresql_where=sa.text("status = 'sending'"),
    )


def downgrade():
    # Старый бинарник не умеет безопасно восстанавливать unadmitted lease.
    op.execute(
        "UPDATE outbox SET status=CASE WHEN attempts=0 THEN 'queued' "
        "ELSE 'retry' END, lease_token=NULL, lease_until=NULL "
        "WHERE status='sending' AND NOT dispatch_admitted"
    )
    op.drop_index("outbox_lease_deadline", table_name="outbox")
    op.drop_column("outbox", "dispatch_admitted")
