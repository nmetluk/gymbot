"""Устойчивый барьер восстановления вне восстанавливаемой схемы приложения."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from gymbot.safety import SafeError

restore_state = sa.Table(
    "restore_state",
    sa.MetaData(),
    sa.Column("schema_name", sa.Text, primary_key=True),
    sa.Column("backup_digest", sa.Text, nullable=False),
    sa.Column("stage", sa.Text, nullable=False),
    sa.Column("erased_profiles", sa.Integer, nullable=False, server_default="0"),
    sa.Column("epochs", JSONB, nullable=False, server_default="{}"),
    schema="gymbot_control",
)


async def exists(c):
    return await c.scalar(sa.text("SELECT to_regclass('gymbot_control.restore_state')"))


async def require_ready(c):
    if await exists(c):
        stage = await c.scalar(
            sa.select(restore_state.c.stage).where(
                restore_state.c.schema_name == sa.func.current_schema()
            )
        )
        if stage is not None and stage != "ready":
            raise SafeError("Восстановление не завершено. Приём и доставка закрыты.")


async def prepare(c):
    await c.execute(sa.text("CREATE SCHEMA IF NOT EXISTS gymbot_control"))
    await c.run_sync(lambda sync: restore_state.create(sync, checkfirst=True))


async def state(c, schema, *, lock=False):
    if not await exists(c):
        return None
    statement = sa.select(restore_state).where(restore_state.c.schema_name == schema)
    if lock:
        statement = statement.with_for_update()
    return (await c.execute(statement)).mappings().first()


async def update(c, schema, **values):
    await c.execute(
        restore_state.update()
        .where(restore_state.c.schema_name == schema)
        .values(**values)
    )
