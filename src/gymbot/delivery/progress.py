"""Отдельное сообщение прогресса не меняет версии выданных рабочих кнопок."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from gymbot.delivery.queue import one
from gymbot.storage.schema import (
    delivery_progress,
    outbox,
    work_card,
    work_slot,
    workout,
)


async def enqueue(c, row, event_id, epoch, now):
    await c.execute(
        insert(outbox)
        .values(
            event_id=event_id,
            bot_id=row["bot_id"],
            chat_id=row["chat_id"],
            semantic_key=f"progress:{row['workout_id']}:{row['version']}",
            kind="progress",
            workout_id=row["workout_id"],
            progress_id=row["workout_id"],
            text=row["text"],
            version=row["version"],
            available_at=now,
            delivery_epoch=epoch,
        )
        .on_conflict_do_nothing(index_elements=[outbox.c.semantic_key])
    )


async def refresh(c, work_id, bot_id, chat_id, event_id, epoch, now, *, initial=False):
    work = await one(
        c, sa.select(workout).where(workout.c.id == work_id).with_for_update()
    )
    total = await c.scalar(
        sa.select(sa.func.count())
        .select_from(work_slot)
        .where(work_slot.c.workout_id == work_id)
    )
    if total < 9 or work["mode"] != "all_at_once":
        return
    delivered = await c.scalar(
        sa.select(sa.func.count())
        .select_from(work_card.join(work_slot, work_card.c.slot_id == work_slot.c.id))
        .where(work_slot.c.workout_id == work_id, work_card.c.message_id.is_not(None))
    )
    row = await one(
        c,
        sa.select(delivery_progress)
        .where(delivery_progress.c.workout_id == work_id)
        .with_for_update(),
    )
    if row is None:
        text = (
            f"Выдаём карточки: {delivered} из {total}. "
            "Первая доступна сразу после получения."
        )
        await c.execute(
            delivery_progress.insert().values(
                workout_id=work_id,
                bot_id=bot_id,
                chat_id=chat_id,
                delivered=delivered,
                total=total,
                last_report_at=now,
                text=text,
            )
        )
        row = await one(
            c,
            sa.select(delivery_progress).where(
                delivery_progress.c.workout_id == work_id
            ),
        )
        await enqueue(c, row, event_id, epoch, now)
        return
    terminal = work["status"] != "active"
    text = (
        f"Выдача остановлена: {delivered} из {total}."
        if terminal
        else f"Карточки: выдано {delivered} из {total}."
    )
    if row["text"] == text:
        return
    if (
        not terminal
        and delivered != total
        and not initial
        and (now - row["last_report_at"]).total_seconds() < 5
    ):
        return
    version = row["version"] + 1
    await c.execute(
        delivery_progress.update()
        .where(delivery_progress.c.workout_id == work_id)
        .values(
            version=version,
            delivered=delivered,
            total=total,
            last_report_at=now,
            text=text,
        )
    )
    if terminal and row["message_id"] is None:
        return
    await enqueue(c, dict(row, version=version, text=text), event_id, epoch, now)
