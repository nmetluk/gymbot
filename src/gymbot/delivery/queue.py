"""Снимки заданий и привязок; никаких сетевых вызовов под блокировками БД."""

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from gymbot.storage.events import write_event
from gymbot.storage.locks import mutation_guard
from gymbot.storage.schema import (
    card,
    delivery_budget,
    delivery_progress,
    event,
    outbox,
    poll_cursor,
    program_share,
    work_card,
    work_set,
    work_slot,
    work_timer,
    workout,
)
from gymbot.telegram.messages import INTRODUCTION_PREFIXES, with_introduction

TERMINAL = {
    "sent",
    "failed",
    "uncertain",
    "superseded",
    "cancelled",
    "skipped_downtime",
    "suppressed_restore",
}
DELETE_KINDS = ("delete_input", "delete_bot")
READY = ("queued", "retry")
EPOCH_START = datetime(1970, 1, 1, tzinfo=UTC)
# Планирование/lease/finish не должны материализовать большие снимки медиа.
OUTBOX_METADATA = tuple(
    column
    for column in outbox.c
    if column.name not in {"export_payload", "chart_payload"}
)


async def one(c, statement):
    return (await c.execute(statement)).mappings().first()


async def record(c, job, now, status, reason="transport", details=None):
    original = await one(c, sa.select(event).where(event.c.id == job["event_id"]))
    return await write_event(
        c,
        bot_id=job["bot_id"],
        correlation=original["correlation_id"],
        kind="delivery." + status,
        source="worker",
        now=now,
        outcome=status,
        reason=reason,
        owner_id=original["owner_id"],
        update_id=original["update_id"],
        context={
            "job_id": job["id"],
            "job_kind": job["kind"],
            "version": job["version"],
            "delivery_epoch": job["delivery_epoch"],
            **(details or {}),
            **({"workout_id": str(job["workout_id"])} if job["workout_id"] else {}),
        },
    )


async def budget(c, bot_id, chat_id):
    current = await one(
        c,
        sa.select(delivery_budget)
        .where(delivery_budget.c.bot_id == bot_id, delivery_budget.c.chat_id == chat_id)
        .with_for_update(),
    )
    if current is not None:
        return current

    await c.execute(
        insert(delivery_budget)
        .values(
            bot_id=bot_id,
            chat_id=chat_id,
            next_at=EPOCH_START,
            paused_until=EPOCH_START,
        )
        .on_conflict_do_nothing()
    )
    return await one(
        c,
        sa.select(delivery_budget)
        .where(delivery_budget.c.bot_id == bot_id, delivery_budget.c.chat_id == chat_id)
        .with_for_update(),
    )


async def lock_context(c, job):
    """Первичный поиск только адресует строки. Затем общий порядок W → slot → card."""
    await mutation_guard(c)
    work = None
    slot = None
    panel = None
    panel_table = None
    if job["workout_id"]:
        work = await one(
            c,
            sa.select(workout)
            .where(workout.c.id == job["workout_id"])
            .with_for_update(),
        )
    if job["work_card_id"]:
        slot_id = await c.scalar(
            sa.select(work_card.c.slot_id).where(work_card.c.id == job["work_card_id"])
        )
        slot = await one(
            c, sa.select(work_slot).where(work_slot.c.id == slot_id).with_for_update()
        )
        panel_table = work_card
        panel = await one(
            c,
            sa.select(work_card)
            .where(work_card.c.id == job["work_card_id"])
            .with_for_update(),
        )
    elif job["card_id"]:
        panel_table = card
        panel = await one(
            c, sa.select(card).where(card.c.id == job["card_id"]).with_for_update()
        )
    elif job["progress_id"]:
        panel_table = delivery_progress
        panel = await one(
            c,
            sa.select(delivery_progress)
            .where(delivery_progress.c.workout_id == job["progress_id"])
            .with_for_update(),
        )
    timer = None
    if job["kind"] == "timer":
        timer = await one(
            c,
            sa.select(work_timer)
            .where(work_timer.c.workout_id == job["workout_id"])
            .with_for_update(),
        )
    return dict(work=work, slot=slot, panel=panel, table=panel_table, timer=timer)


async def invalid(c, job, ctx, now, *, current_epoch=None):
    if job["card_id"] and ctx["panel"] and ctx["panel"].get("share_id"):
        active = await c.scalar(
            sa.select(program_share.c.id).where(
                program_share.c.id == ctx["panel"]["share_id"],
                program_share.c.revoked_at.is_(None),
            )
        )
        if active is None:
            return "cancelled"
    epoch = current_epoch
    if epoch is None:
        epoch = await c.scalar(
            sa.select(poll_cursor.c.delivery_epoch).where(
                poll_cursor.c.bot_id == job["bot_id"]
            )
        )
    if epoch != job["delivery_epoch"]:
        return "suppressed_restore"
    if job["kind"] in DELETE_KINDS and job["delete_before"] <= now:
        return "cancelled"
    panel, work = ctx["panel"], ctx["work"]
    if panel is not None and job["kind"] != "progress":
        if panel["generation"] != job["card_generation"]:
            return "superseded"
    if (
        panel is not None
        and panel["message_id"] is None
        and job["kind"] in ("card", "progress")
    ):
        field = "work_card_id" if job["kind"] == "card" else "progress_id"
        uncertain = await c.scalar(
            sa.select(outbox.c.id)
            .where(
                getattr(outbox.c, field) == job[field],
                outbox.c.status == "uncertain",
                outbox.c.card_generation.is_not_distinct_from(job["card_generation"]),
            )
            .limit(1)
        )
        if uncertain:
            return "cancelled"
    if job["kind"] == "card":
        if work is None:
            return "cancelled"
        if panel["message_id"] is None and (
            work["status"] != "active"
            or (
                work["mode"] == "sequential"
                and work["current_slot_id"] != ctx["slot"]["id"]
            )
        ):
            return "cancelled"
    if (
        job["kind"] == "progress"
        and work["status"] != "active"
        and panel["message_id"] is None
    ):
        return "cancelled"
    if job["kind"] == "timer":
        timer = ctx["timer"]
        if (
            work is None
            or work["status"] != "active"
            or timer is None
            or timer["generation"] != job["timer_generation"]
            or timer["status"] != "queued"
            or timer["delivery_epoch"] != job["delivery_epoch"]
            or timer["due_at"] > now
        ):
            return "cancelled"
        status = await c.scalar(
            sa.select(work_set.c.status)
            .join(work_slot, work_set.c.slot_id == work_slot.c.id)
            .where(
                work_set.c.id == timer["source_set_id"],
                work_slot.c.workout_id == work["id"],
            )
        )
        if status != "done":
            return "cancelled"
    return None


async def settle(c, job, status, now, reason="transport"):
    await c.execute(
        outbox.update()
        .where(outbox.c.id == job["id"])
        .values(status=status, lease_token=None, lease_until=None)
    )
    await record(c, job, now, status, reason)


async def materialize(c, job, ctx):
    panel = ctx["panel"]
    if panel is None:
        return dict(job)
    progress = job["kind"] == "progress"
    text = panel["text"]
    if (
        not progress
        and not panel["message_id"]
        and job["card_id"]
        and (panel["intro_pending"] or job["text"].startswith(INTRODUCTION_PREFIXES))
    ):
        text = with_introduction(text)
    values = dict(
        text=text,
        keyboard=None if progress else panel["keyboard"],
        entities=None if progress or job["card_id"] else panel["entities"],
        version=panel["version"],
        target_message_id=panel["message_id"],
    )
    await c.execute(outbox.update().where(outbox.c.id == job["id"]).values(**values))
    return dict(
        job, **values, publication_id=panel.get("share_id") if job["card_id"] else None
    )


async def coalesce(c, job, now):
    field = (
        "progress_id"
        if job["progress_id"]
        else ("work_card_id" if job["work_card_id"] else "card_id")
    )
    if not job[field]:
        return job
    # Первое приветствие каталога остаётся отдельной отправкой; дальнейшие правки
    # известного сообщения сворачиваются. W не содержит одноразового введения.
    if field == "card_id" and job["target_message_id"] is None:
        return job
    must_force = await c.scalar(
        sa.select(sa.func.bool_or(outbox.c.force_text)).where(
            getattr(outbox.c, field) == job[field],
            outbox.c.status.in_(READY),
            outbox.c.delivery_epoch == job["delivery_epoch"],
        )
    )
    if must_force and not job["force_text"]:
        await c.execute(
            outbox.update().where(outbox.c.id == job["id"]).values(force_text=True)
        )
        job = dict(job, force_text=True)
    result = await c.execute(
        outbox.update()
        .where(
            getattr(outbox.c, field) == job[field],
            outbox.c.id != job["id"],
            outbox.c.status.in_(READY),
            outbox.c.delivery_epoch == job["delivery_epoch"],
        )
        .values(status="superseded", lease_token=None, lease_until=None)
    )
    if result.rowcount:
        await record(
            c,
            job,
            now,
            "coalesced",
            "newer_frame",
            details={"superseded_count": result.rowcount},
        )
    return job


async def repair(c, job, ctx, now, tag):
    panel = ctx["panel"]
    if panel is None or panel["message_id"] is None:
        return
    if job["kind"] != "progress" and panel["generation"] != job["card_generation"]:
        return
    values = {
        k: job[k]
        for k in (
            "event_id",
            "bot_id",
            "chat_id",
            "card_id",
            "work_card_id",
            "workout_id",
            "kind",
            "progress_id",
            "card_generation",
            "delivery_epoch",
        )
    }
    values.update(
        semantic_key=f"repaint:{job['id']}:{tag}",
        text=panel["text"],
        keyboard=None if job["kind"] == "progress" else panel["keyboard"],
        entities=panel.get("entities"),
        version=panel["version"],
        available_at=now,
        target_message_id=panel["message_id"],
        force_text=True,
    )
    await c.execute(
        insert(outbox)
        .values(**values)
        .on_conflict_do_nothing(index_elements=[outbox.c.semantic_key])
    )
