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
                )
                .order_by(work_slot.c.position)
            )
        )
        .scalars()
        .all()
    )
    panels = []
    for identifier in slots:
        panel = await cards.prepare(repo, identifier, preserve_actions=True)
        # Первая отправка уже стоит в очереди и материализует этот кадр сама.
        # Uncertain без message_id тоже не получает нового sendMessage.
        if panel["message_id"] is not None:
            panels.append(panel)
    return panels
