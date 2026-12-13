"""Явный выбор отличий; снимок и факты не перезаписываются переносом."""

from uuid import uuid4

import sqlalchemy as sa

from gymbot.catalog.repository import CatalogError
from gymbot.storage.schema import (
    draft_session,
    plan_set,
    plan_slot,
    program,
    work_transfer,
)


async def differences(repo, work):
    changes = []
    for slot in await repo.slots(work):
        items = await repo.sets(slot["id"])
        if slot["origin"] == "extra":
            changes.append(
                dict(
                    id=str(slot["id"]),
                    kind="exercise",
                    slot=slot,
                    items=items,
                    label=(
                        f"Добавить упражнение {slot['position']}. {slot['name']}: "
                        + " / ".join(i["actual_raw"] or i["plan_raw"] for i in items)
                    ),
                )
            )
            continue
        for item in items:
            if item["origin"] == "extra":
                kind, label = (
                    "add",
                    f"Добавить: {item['actual_raw'] or item['plan_raw']}",
                )
            elif item["status"] == "skipped":
                kind, label = "remove", f"Исключить: {item['plan_raw']}"
            elif item["status"] == "done" and item["actual_raw"] != item["plan_raw"]:
                kind, label = "replace", f"{item['plan_raw']} → {item['actual_raw']}"
            else:
                continue
            changes.append(
                dict(
                    id=str(item["id"]),
                    kind=kind,
                    slot=slot,
                    item=item,
                    label=f"{slot['position']}.{item['position']}. {label}",
                )
            )
    return changes


async def apply(repo, work, selected, copy_name=None):
    if work["status"] == "active":
        raise CatalogError("Сначала завершите тренировку.")
    if await repo.c.scalar(
        sa.select(work_transfer.c.workout_id).where(
            work_transfer.c.workout_id == work["id"]
        )
    ):
        raise CatalogError("Перенос уже выполнен. Снимок тренировки сохранён.")
    changes = await differences(repo, work)
    selected = set(selected)
    if not selected or not selected <= {c["id"] for c in changes}:
        raise CatalogError("Выберите изменения для переноса.")
    plan = await repo.one(
        sa.select(program)
        .where(
            program.c.id == work["program_id"], program.c.owner_id == repo.owner["id"]
        )
        .with_for_update()
    )
    conflict = (
        plan is None or plan["deleted"] or plan["version"] != work["program_version"]
    )
    draft_open = await repo.c.scalar(
        sa.select(draft_session.c.id).where(
            draft_session.c.owner_id == repo.owner["id"],
            draft_session.c.program_id == work["program_id"],
            draft_session.c.status == "active",
        )
    )
    if (conflict or draft_open) and copy_name is None:
        repo.transfer_conflict = "draft" if draft_open else "version"
        return False
    if copy_name is not None:
        target = await repo.catalog.create(program, copy_name)
        position = 0
        for slot in await repo.slots(work):
            if slot["origin"] == "extra" and str(slot["id"]) not in selected:
                continue
            values = []
            for item in await repo.sets(slot["id"]):
                chosen = str(item["id"]) in selected
                if (
                    item["origin"] == "extra"
                    and slot["origin"] == "plan"
                    and not chosen
                ):
                    continue
                if item["origin"] == "plan" and chosen and item["status"] == "skipped":
                    continue
                values.append(
                    item["actual_raw"]
                    if (chosen or slot["origin"] == "extra")
                    and item["status"] == "done"
                    else item["plan_raw"]
                )
            if not values:
                continue
            position += 1
            newslot = uuid4()
            await repo.c.execute(
                plan_slot.insert().values(
                    id=newslot,
                    owner_id=repo.owner["id"],
                    program_id=target["id"],
                    exercise_id=slot["exercise_id"],
                    position=position,
                    rest=slot["source_rest"],
                )
            )
            await repo.c.execute(
                plan_set.insert(),
                [
                    dict(
                        id=uuid4(),
                        owner_id=repo.owner["id"],
                        slot_id=newslot,
                        position=i + 1,
                        raw=v,
                    )
                    for i, v in enumerate(values)
                ],
            )
    else:
        target = plan
        for change in changes:
            if change["id"] not in selected:
                continue
            slot = change["slot"]
            if change["kind"] == "exercise":
                newslot = uuid4()
                maximum = await repo.c.scalar(
                    sa.select(sa.func.max(plan_slot.c.position)).where(
                        plan_slot.c.program_id == plan["id"]
                    )
                )
                await repo.c.execute(
                    plan_slot.insert().values(
                        id=newslot,
                        owner_id=repo.owner["id"],
                        program_id=plan["id"],
                        exercise_id=slot["exercise_id"],
                        position=(maximum or 0) + 1,
                        rest=slot["source_rest"],
                    )
                )
                await repo.c.execute(
                    plan_set.insert(),
                    [
                        dict(
                            id=uuid4(),
                            owner_id=repo.owner["id"],
                            slot_id=newslot,
                            position=i + 1,
                            raw=item["actual_raw"]
                            if item["status"] == "done"
                            else item["plan_raw"],
                        )
                        for i, item in enumerate(change["items"])
                    ],
                )
            else:
                item = change["item"]
                if change["kind"] == "replace":
                    await repo.c.execute(
                        plan_set.update()
                        .where(
                            plan_set.c.id == item["source_set_id"],
                            plan_set.c.owner_id == repo.owner["id"],
                        )
                        .values(raw=item["actual_raw"])
                    )
                elif change["kind"] == "remove":
                    await repo.c.execute(
                        plan_set.delete().where(
                            plan_set.c.id == item["source_set_id"],
                            plan_set.c.owner_id == repo.owner["id"],
                        )
                    )
                else:
                    maximum = await repo.c.scalar(
                        sa.select(sa.func.max(plan_set.c.position)).where(
                            plan_set.c.slot_id == slot["source_slot_id"]
                        )
                    )
                    await repo.c.execute(
                        plan_set.insert().values(
                            id=uuid4(),
                            owner_id=repo.owner["id"],
                            slot_id=slot["source_slot_id"],
                            position=(maximum or 0) + 1,
                            raw=item["actual_raw"]
                            if item["status"] == "done"
                            else item["plan_raw"],
                        )
                    )
        # Исключение всех строк удаляет позицию, иначе следующий старт был бы пустым.
        for source in await repo.catalog.slots(plan["id"]):
            items = await repo.catalog.sets(source["id"])
            if not items:
                await repo.catalog.delete_slot(source["id"])
            else:
                for i, item in enumerate(items):
                    await repo.c.execute(
                        plan_set.update()
                        .where(plan_set.c.id == item["id"])
                        .values(position=i + 1)
                    )
        await repo.catalog.bump(plan["id"])
    await repo.c.execute(
        work_transfer.insert().values(
            workout_id=work["id"],
            program_id=target["id"],
            selected=sorted(selected),
            created_at=repo.now,
        )
    )
    await repo.record(work, "plan_transferred")
    return target["id"]
