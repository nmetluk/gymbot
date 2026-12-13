"""Исторический факт обновляет видимый прошлый результат без новых прав зачёта."""

import sqlalchemy as sa

from gymbot.storage.schema import work_card, work_slot
from gymbot.workouts import cards


async def active_cards(repo, exercise_id):
    active = await repo.active()
    if active is None:
        return []
    slots = (
        (
            await repo.c.execute(
                sa.select(work_slot.c.id)
                .join(work_card, work_card.c.slot_id == work_slot.c.id)
                .where(
                    work_slot.c.workout_id == active["id"],
                    work_slot.c.exercise_id == exercise_id,
                    work_card.c.message_id.is_not(None),
                )
                .order_by(work_slot.c.position)
            )
        )
        .scalars()
        .all()
    )
    panels = []
    for identifier in slots:
        panels.append(await cards.prepare(repo, identifier, preserve_actions=True))
    return panels
