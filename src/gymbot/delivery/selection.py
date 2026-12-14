"""Доступная голова каждого чата до LIMIT; правки известного сообщения приоритетны."""

from datetime import timedelta

import sqlalchemy as sa

from gymbot.delivery.queue import DELETE_KINDS, OUTBOX_METADATA, READY
from gymbot.storage.schema import (
    card,
    delivery_budget,
    delivery_progress,
    outbox,
    work_card,
)


async def ready_heads(c, bot_id, now, epoch):
    known = sa.case(
        (outbox.c.kind.in_(DELETE_KINDS), None),
        else_=sa.func.coalesce(
            outbox.c.target_message_id,
            card.c.message_id,
            work_card.c.message_id,
            delivery_progress.c.message_id,
        ),
    )
    chat_budget = delivery_budget.alias("chat_budget")
    previous = outbox.alias("fifo_previous")
    pc, pw, pp = (
        card.alias("pc"),
        work_card.alias("pw"),
        delivery_progress.alias("pp"),
    )
    previous_known = sa.func.coalesce(
        previous.c.target_message_id,
        pc.c.message_id,
        pw.c.message_id,
        pp.c.message_id,
    )
    earlier_new = sa.exists(
        sa.select(previous.c.id)
        .outerjoin(pc, pc.c.id == previous.c.card_id)
        .outerjoin(pw, pw.c.id == previous.c.work_card_id)
        .outerjoin(pp, pp.c.workout_id == previous.c.progress_id)
        .where(
            previous.c.kind.not_in(DELETE_KINDS),
            previous.c.bot_id == outbox.c.bot_id,
            previous.c.chat_id == outbox.c.chat_id,
            previous.c.id < outbox.c.id,
            previous.c.status.in_(["queued", "retry", "sending"]),
            previous_known.is_(None),
        )
    )
    inflight = outbox.alias("inflight")
    busy = sa.exists(
        sa.select(inflight.c.id).where(
            inflight.c.bot_id == outbox.c.bot_id,
            inflight.c.chat_id == outbox.c.chat_id,
            inflight.c.status == "sending",
        )
    )
    # Лимит относится к доступным чатам, а не к первым N строкам одного чата.
    # Обновление рабочей кнопки не должно ждать всех кадров хаба: иначе при
    # допустимых 10 зачётах/с вспомогательная выдача задерживает следующий зачёт.
    urgency = sa.case(
        (
            sa.and_(
                outbox.c.available_at <= now - timedelta(seconds=30),
                sa.or_(
                    outbox.c.kind.not_in(DELETE_KINDS),
                    ~sa.func.coalesce(chat_budget.c.last_was_delete, False),
                ),
            ),
            0,
        ),
        (sa.and_(outbox.c.work_card_id.is_not(None), known.is_not(None)), 1),
        (known.is_not(None), 2),
        (outbox.c.kind.in_(DELETE_KINDS), 4),
        else_=3,
    )
    heads = (
        sa.select(
            outbox.c.id.label("job_id"),
            urgency.label("urgency"),
            sa.func.coalesce(chat_budget.c.next_at, outbox.c.available_at).label(
                "served_at"
            ),
            sa.func.row_number()
            .over(
                partition_by=outbox.c.chat_id,
                order_by=(
                    urgency,
                    outbox.c.available_at,
                    sa.case((known.is_not(None), 0), else_=1),
                    outbox.c.id,
                ),
            )
            .label("position"),
        )
        .outerjoin(card, card.c.id == outbox.c.card_id)
        .outerjoin(work_card, work_card.c.id == outbox.c.work_card_id)
        .outerjoin(
            delivery_progress,
            delivery_progress.c.workout_id == outbox.c.progress_id,
        )
        .outerjoin(
            chat_budget,
            sa.and_(
                chat_budget.c.bot_id == outbox.c.bot_id,
                chat_budget.c.chat_id == outbox.c.chat_id,
            ),
        )
        .where(
            outbox.c.bot_id == bot_id,
            outbox.c.delivery_epoch == epoch,
            outbox.c.status.in_(READY),
            outbox.c.available_at <= now,
            sa.or_(
                chat_budget.c.bot_id.is_(None),
                sa.and_(
                    chat_budget.c.next_at <= now,
                    chat_budget.c.paused_until <= now,
                ),
            ),
            ~busy,
            sa.or_(outbox.c.kind.in_(DELETE_KINDS), known.is_not(None), ~earlier_new),
        )
        .subquery()
    )
    candidates = (
        (
            await c.execute(
                sa.select(*OUTBOX_METADATA)
                .join(heads, heads.c.job_id == outbox.c.id)
                .where(heads.c.position == 1)
                # Сначала давнее обслуживание чата, затем локальный приоритет.
                # Даже >100 непрерывных edit не скрывают готовый другой чат.
                .order_by(heads.c.served_at.asc().nulls_first(), outbox.c.id)
                .limit(100)
            )
        )
        .mappings()
        .all()
    )
    return candidates
