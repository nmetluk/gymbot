"""Один получатель: пакет разбирается последовательно, offset только после commit."""

import asyncio
from time import perf_counter
from uuid import uuid4

from sqlalchemy import text

from gymbot.safety import Code, Outcome, SafeError, emit, protected
from gymbot.telegram.acks import Acknowledgements


class Poller:
    def __init__(self, application, transport):
        self.application, self.transport = application, transport
        self.acks = Acknowledgements(transport)

    @protected(Code.POLL)
    async def run_once(self):
        offset = await self.application.offset()
        if not self.acks.capacity:
            emit(Code.POLL, Outcome.RETRY)
            await self.acks.drain()
        updates = await self.transport.get_updates(offset, limit=self.acks.capacity)
        received_at = self.application.clock.now()
        ingress = perf_counter()
        for update in updates:
            callback = (
                update.get("callback_query")
                if isinstance(update, dict)
                else update.callback_query
            )
            correlation = uuid4()
            try:
                reason = await self.application.process_update(
                    update,
                    received_at=received_at,
                    ingress_monotonic=ingress,
                    correlation=correlation,
                )
            except Exception:
                if callback:
                    self.acks.add(
                        callback["id"] if isinstance(callback, dict) else callback.id,
                        "error",
                        correlation=correlation,
                    )
                raise
            if callback:
                self.acks.add(
                    callback["id"] if isinstance(callback, dict) else callback.id,
                    reason,
                    correlation=correlation,
                )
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
                await self.acks.drain()
                await connection.execute(
                    text("SELECT pg_advisory_unlock(:key)"),
                    {"key": self.application.bot_id},
                )
                await connection.commit()
