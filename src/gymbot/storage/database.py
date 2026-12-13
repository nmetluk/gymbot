from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from gymbot.safety import Code, SafeError, protected
from gymbot.version import DATABASE_REVISION

REVISION = DATABASE_REVISION


def make_engine(url: str, *, options=None):
    return create_async_engine(
        url,
        hide_parameters=True,
        pool_pre_ping=True,
        connect_args={
            "connect_timeout": 5,
            **({"options": options} if options else {}),
        },
    )


@protected(Code.STARTUP)
async def check_database(engine, *, require_schema=True):
    async with engine.connect() as connection:
        version = int(await connection.scalar(text("SHOW server_version_num")))
        if version // 10000 != 17:
            raise SafeError("Для Gymbot требуется PostgreSQL 17.")
        if require_schema:
            from gymbot.operations.gate import require_ready

            await require_ready(connection)
            revision = await connection.scalar(
                text("SELECT version_num FROM alembic_version")
            )
            if revision != REVISION:
                raise SafeError("Примените миграции Gymbot перед запуском.")
