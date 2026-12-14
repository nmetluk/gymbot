"""Поколения таймера и восстановление: один исход, без повтора неизвестной отправки."""

import secrets

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from gymbot.catalog.repository import CatalogError
from gymbot.delivery.queue import OUTBOX_METADATA, one, settle
from gymbot.storage.events import write_event
from gymbot.storage.locks import mutation_guard
from gymbot.storage.schema import (
    account,
    notification_key,
    outbox,
    poll_cursor,
    work_set,
    work_slot,
    work_timer,
    workout,
)
from gymbot.telegram.button_labels import button_label


async def resolve(connection, callback, owner_id):
    key = await one(
        connection,
        sa.select(notification_key).where(
            notification_key.c.token == callback.data,
            notification_key.c.owner_id == owner_id,
        ),
    )
    if (
        key is None
        or callback.message is None
        or key["chat_id"] != callback.message.chat.id
        or key["message_id"] != callback.message.message_id
        or callback.message.chat.type != "private"
    ):
        raise CatalogError("Кнопка недоступна. Откройте /resume.")
    kind = await connection.scalar(
        sa.select(outbox.c.kind).where(outbox.c.id == key["outbox_id"])
    )
    if kind == "summary" and key["token"].startswith("v1.t.h."):
        return dict(action="summary_home", payload={})
    return dict(
        action="r_result" if kind == "summary" else "w_hub",
        payload={"workout_id": str(key["workout_id"])},
    )


async def scan(c, bot_id, now, *, restart=False, expected_epoch=None):
    await mutation_guard(c)
    rows = (
        (
            await c.execute(
                sa.select(work_timer.c.workout_id)
                .where(
                    work_timer.c.bot_id == bot_id,
                    (
                        work_timer.c.delivery_epoch == expected_epoch
                        if expected_epoch is not None
                        else sa.true()
                    ),
                    (
                        work_timer.c.status.in_(["pending", "queued"])
                        if restart
                        else work_timer.c.status == "pending"
                    ),
                    (
                        work_timer.c.due_at < now
                        if restart
                        else work_timer.c.due_at <= now
                    ),
                )
                .order_by(work_timer.c.due_at)
                .limit(100)
            )
        )
        .scalars()
        .all()
    )
    for identifier in rows:
        work = await one(
            c, sa.select(workout).where(workout.c.id == identifier).with_for_update()
        )
        timer = await one(
            c,
            sa.select(work_timer)
            .where(work_timer.c.workout_id == identifier)
            .with_for_update(),
        )
        if (
            work is None
            or timer is None
            or timer["status"] not in ("pending", "queued")
            or timer["bot_id"] != bot_id
            or timer["due_at"] is None
            or timer["due_at"] > now
        ):
            continue
        epoch = await c.scalar(
            sa.select(poll_cursor.c.delivery_epoch).where(
                poll_cursor.c.bot_id == bot_id
            )
        )
        source = await c.scalar(
            sa.select(work_set.c.status)
            .join(work_slot, work_set.c.slot_id == work_slot.c.id)
            .where(
                work_set.c.id == timer["source_set_id"],
                work_slot.c.workout_id == identifier,
            )
        )
        status = (
            "suppressed_restore"
            if timer["delivery_epoch"] != epoch
            else (
                "cancelled"
                if work["status"] != "active" or source != "done"
                else ("skipped_downtime" if restart and timer["due_at"] < now else None)
            )
        )
        if status:
            await c.execute(
                work_timer.update()
                .where(work_timer.c.workout_id == identifier)
                .values(status=status)
            )
            jobs = (
                (
                    await c.execute(
                        sa.select(*OUTBOX_METADATA).where(
                            outbox.c.workout_id == identifier,
                            outbox.c.kind == "timer",
                            outbox.c.timer_generation == timer["generation"],
                            outbox.c.status.in_(["queued", "retry"]),
                        )
                    )
                )
                .mappings()
                .all()
            )
            for job in jobs:
                await settle(c, job, status, now, "timer_recovery")
            await write_event(
                c,
                bot_id=bot_id,
                kind="timer." + status,
                source="worker",
                now=now,
                owner_id=work["owner_id"],
                outcome=status,
                reason="restart" if restart else "generation",
                context={
                    "workout_id": str(identifier),
                    "generation": timer["generation"],
                },
            )
            continue
        if timer["status"] == "queued":
            continue
        event_id = await write_event(
            c,
            bot_id=bot_id,
            kind="timer.queued",
            source="worker",
            now=now,
            owner_id=work["owner_id"],
            outcome="queued",
            reason="due",
            context={"workout_id": str(identifier), "generation": timer["generation"]},
        )
        token = "v1.t." + secrets.token_urlsafe(16)
        job_id = await c.scalar(
            insert(outbox)
            .values(
                event_id=event_id,
                bot_id=bot_id,
                chat_id=await c.scalar(
                    sa.select(account.c.private_chat_id).where(
                        account.c.id == work["owner_id"]
                    )
                ),
                semantic_key=f"timer:{identifier}:{timer['generation']}",
                kind="timer",
                workout_id=identifier,
                timer_generation=timer["generation"],
                text="Время отдыха истекло",
                keyboard={
                    "inline_keyboard": [
                        [
                            {
                                "text": button_label("К тренировке", "w_hub"),
                                "callback_data": token,
                            }
                        ]
                    ]
                },
                available_at=now,
                delivery_epoch=epoch,
            )
            .on_conflict_do_nothing(index_elements=[outbox.c.semantic_key])
            .returning(outbox.c.id)
        )
        if job_id:
            chat_id = await c.scalar(
                sa.select(outbox.c.chat_id).where(outbox.c.id == job_id)
            )
            await c.execute(
                notification_key.insert().values(
                    token=token,
                    owner_id=work["owner_id"],
                    workout_id=identifier,
                    outbox_id=job_id,
                    chat_id=chat_id,
                )
            )
        await c.execute(
            work_timer.update()
            .where(work_timer.c.workout_id == identifier)
            .values(status="queued")
        )
    return len(rows)
