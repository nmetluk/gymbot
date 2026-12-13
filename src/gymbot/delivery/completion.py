"""Мягкая отмена ждёт окончания уже известного результата и освобождения допуска."""

import asyncio


async def complete(operation):
    task = asyncio.create_task(operation)
    cancelled = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as error:
            cancelled = error
    result = task.result()
    if cancelled is not None:
        raise cancelled
    return result
