"""Программный Alembic с явным соединением; URL не проходит через ini/logging."""

from pathlib import Path

from alembic import command
from alembic.config import Config

from gymbot.safety import Code, protected
from gymbot.storage.database import check_database
from gymbot.storage.locks import mutation_guard


def alembic_config(connection):
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).parents[1] / "migrations")
    )
    config.attributes["connection"] = connection
    return config


@protected(Code.MIGRATION)
async def upgrade(engine):
    await check_database(engine, require_schema=False)
    async with engine.begin() as connection:
        await mutation_guard(connection, exclusive=True)
        await connection.run_sync(
            lambda conn: command.upgrade(alembic_config(conn), "head")
        )
