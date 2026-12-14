"""Истечение аренды и смена эпохи не дают старому отправителю новых прав."""

import sqlalchemy as sa

from gymbot.delivery.queue import (
    DELETE_KINDS,
    OUTBOX_METADATA,
    lock_context,
    one,
    settle,
)
from gymbot.storage.locks import mutation_guard
from gymbot.storage.schema import outbox, poll_cursor, work_timer


async def expire(c, bot_id, now, *, epoch):
    await mutation_guard(c)
    candidates = (
        (
            await c.execute(
                sa.select(*OUTBOX_METADATA)
                .where(
                    outbox.c.bot_id == bot_id,
                    outbox.c.delivery_epoch == epoch,
                    outbox.c.status == "sending",
                    outbox.c.lease_until <= now,
                )
                .order_by(outbox.c.id)
                .limit(100)
            )
        )
        .mappings()
        .all()
    )
    for candidate in candidates:
        ctx = await lock_context(c, candidate)
        job = await one(
            c,
            sa.select(*OUTBOX_METADATA)
            .where(outbox.c.id == candidate["id"])
            .with_for_update(),
        )
        if job is None or job["status"] != "sending" or job["lease_until"] > now:
            continue
        if not job["dispatch_admitted"]:
            await c.execute(
                outbox.update()
                .where(outbox.c.id == job["id"])
                .values(
                    status="queued" if job["attempts"] == 0 else "retry",
                    dispatch_admitted=True,
                    lease_token=None,
                    lease_until=None,
                    available_at=now,
                )
            )
            continue
        panel = ctx["panel"]
        if job["kind"] in DELETE_KINDS:
            if job["attempts"] < 5:
                await c.execute(
                    outbox.update()
                    .where(outbox.c.id == job["id"])
                    .values(
                        status="retry",
                        lease_token=None,
                        lease_until=None,
                        available_at=now,
                    )
                )
            else:
                await settle(c, job, "failed", now, "lease_expired")
        elif (
            job["target_message_id"]
            and job["attempts"] < 5
            and panel is not None
            and panel["message_id"] == job["target_message_id"]
            and (
                job["kind"] == "progress"
                or panel["generation"] == job["card_generation"]
            )
        ):
            await c.execute(
                outbox.update()
                .where(outbox.c.id == job["id"])
                .values(
                    status="retry",
                    lease_token=None,
                    lease_until=None,
                    force_text=True,
                    available_at=now,
                )
            )
        else:
            await settle(c, job, "uncertain", now, "lease_expired")
            if job["kind"] == "export":
                from gymbot.reports.export_data import delivery_notice

                await delivery_notice(c, job, now, "uncertain")
            if job["kind"] == "timer":
                await c.execute(
                    work_timer.update()
                    .where(
                        work_timer.c.workout_id == job["workout_id"],
                        work_timer.c.generation == job["timer_generation"],
                    )
                    .values(status="uncertain")
                )


async def fence(c, bot_id, now):
    await mutation_guard(c)
    epoch = await c.scalar(
        sa.select(poll_cursor.c.delivery_epoch).where(poll_cursor.c.bot_id == bot_id)
    )
    if epoch is None:
        return
    candidates = (
        (
            await c.execute(
                sa.select(*OUTBOX_METADATA).where(
                    outbox.c.bot_id == bot_id,
                    outbox.c.delivery_epoch < epoch,
                    outbox.c.status.in_(["queued", "retry", "sending"]),
                )
            )
        )
        .mappings()
        .all()
    )
    for candidate in candidates:
        await lock_context(c, candidate)
        job = await one(
            c,
            sa.select(*OUTBOX_METADATA)
            .where(outbox.c.id == candidate["id"])
            .with_for_update(),
        )
        if (
            job is not None
            and job["delivery_epoch"] < epoch
            and job["status"]
            in (
                "queued",
                "retry",
                "sending",
            )
        ):
            await settle(c, job, "suppressed_restore", now, "delivery_epoch")
    await c.execute(
        work_timer.update()
        .where(
            work_timer.c.bot_id == bot_id,
            work_timer.c.delivery_epoch < epoch,
            work_timer.c.status.in_(["pending", "queued"]),
        )
        .values(status="suppressed_restore")
    )
