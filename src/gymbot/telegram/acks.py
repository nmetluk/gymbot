"""Ограниченная ACK-группа не задерживает следующую транзакцию ожиданием HTTP."""

import asyncio

from gymbot.safety import Code, Outcome, emit


class Acknowledgements:
    def __init__(self, transport):
        self.transport = transport
        self.tasks = set()
        self.semaphore = asyncio.Semaphore(4)

    @property
    def capacity(self):
        return 100 - len(self.tasks)

    def add(self, identifier, reason):
        async def answer():
            try:

                async def request():
                    async with self.semaphore:
                        await self.transport.answer_callback(identifier, reason)

                await asyncio.wait_for(request(), 2)
            except Exception:
                emit(Code.POLL, Outcome.ERROR)

        task = asyncio.create_task(answer())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def drain(self):
        if self.tasks:
            await asyncio.gather(*self.tasks)
