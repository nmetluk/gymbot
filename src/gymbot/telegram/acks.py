"""Ограниченная ACK-группа не задерживает следующую транзакцию ожиданием HTTP."""

import asyncio
from time import perf_counter

from gymbot.safety import Code, Outcome, correlated, emit


class Acknowledgements:
    def __init__(self, transport):
        self.transport = transport
        self.tasks = set()
        self.semaphore = asyncio.Semaphore(4)
        self.peak = 0

    @property
    def capacity(self):
        return 100 - len(self.tasks)

    def add(self, identifier, reason, *, correlation=None):
        started = perf_counter()

        async def answer():
            with correlated(correlation):
                try:

                    async def request():
                        async with self.semaphore:
                            await self.transport.answer_callback(identifier, reason)

                    await asyncio.wait_for(request(), 2)
                    emit(
                        Code.POLL,
                        Outcome.OK,
                        phase="finish",
                        duration_ms=(perf_counter() - started) * 1000,
                    )
                except Exception:
                    emit(
                        Code.POLL,
                        Outcome.ERROR,
                        phase="error",
                        duration_ms=(perf_counter() - started) * 1000,
                    )

        task = asyncio.create_task(answer())
        self.tasks.add(task)
        self.peak = max(self.peak, len(self.tasks))
        task.add_done_callback(self.tasks.discard)

    async def drain(self):
        if self.tasks:
            await asyncio.gather(*self.tasks)
