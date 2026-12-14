"""Оператор открывает новую эпоху до допуска отправителя к восстановленной БД."""

import sqlalchemy as sa

from gymbot.delivery.recovery import fence as suppress
from gymbot.safety import Code, protected
from gymbot.storage.locks import mutation_guard
from gymbot.storage.schema import (
    action_key,
    card,
    notification_key,
    poll_cursor,
    program_share,
    work_card,
    work_key,
)


@protected(Code.RESTORE)
async def fence(engine, now):
    async with engine.begin() as c:
        return await fence_rows(c, now)


async def fence_rows(c, now):
    await mutation_guard(c, exclusive=True)
    bots = (
        (
            await c.execute(
                sa.select(poll_cursor).order_by(poll_cursor.c.bot_id).with_for_update()
            )
        )
        .mappings()
        .all()
    )
    epochs = {}
    for bot in bots:
        epoch = bot["delivery_epoch"] + 1
        await c.execute(
            poll_cursor.update()
            .where(poll_cursor.c.bot_id == bot["bot_id"])
            .values(delivery_epoch=epoch)
        )
        await suppress(c, bot["bot_id"], now)
        epochs[str(bot["bot_id"])] = epoch
    for table in (action_key, work_key, notification_key):
        await c.execute(table.delete())
    for table in (card, work_card):
        await c.execute(
            table.update().values(
                generation=table.c.generation + 1,
                message_id=None,
                sent_text=None,
                sent_entities=None,
                sent_version=None,
            )
        )
    # Старый архив не вправе воскресить ранее отозванную capability.
    await c.execute(program_share.update().values(revoked_at=now))
    return epochs
