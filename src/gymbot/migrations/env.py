"""Соединение создаёт команда приложения, а не конфигурация с секретным URL."""

from alembic import context

from gymbot.storage.schema import metadata

connection = context.config.attributes["connection"]
context.configure(connection=connection, target_metadata=metadata)
with context.begin_transaction():
    context.run_migrations()
