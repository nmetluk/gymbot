"""Один получатель: пакет разбирается последовательно, offset только после commit."""

import asyncio

from sqlalchemy import text

from gymbot.safety import Code, Outcome, SafeError, emit, protected


class Poller:
    def __init__(self, application, transport):
        self.application, self.transport = application, transport

    @protected(Code.POLL)
    async def run_once(self):
        offset = await self.application.offset()
        updates = await self.transport.get_updates(offset)
        received_at = self.application.clock.now()
        for update in updates:
            await self.application.process_update(update, received_at=received_at)
        return len(updates)

    @protected(Code.POLL)
    async def run(self):
        # Session advisory lock удерживается весь срок poller.
        async with self.application.engine.connect() as connection:
            locked = await connection.scalar(
                text("SELECT pg_try_advisory_lock(:key)"),
                {"key": self.application.bot_id},
            )
            await connection.commit()
            if not locked:
                raise SafeError("Получатель этого бота уже запущен.")
            try:
                while True:
                    await connection.execute(text("SELECT 1"))
                    await connection.commit()
                    try:
                        await self.run_once()
                    except SafeError:
                        emit(Code.POLL, Outcome.RETRY)
                        await asyncio.sleep(1)
                    await asyncio.sleep(0.1)
            finally:
                await connection.execute(
                    text("SELECT pg_advisory_unlock(:key)"),
                    {"key": self.application.bot_id},
                )
                await connection.commit()
