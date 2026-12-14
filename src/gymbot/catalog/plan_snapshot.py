"""Один ограниченный снимок сохранённого плана для файла и публикации."""

import json

import sqlalchemy as sa

from gymbot.catalog.repository import CatalogError, uid
from gymbot.storage.schema import exercise, plan_set, plan_slot, program

MAX_ITEMS = 10000
MAX_BYTES = 8 * 1024 * 1024


def encoded_size(value):
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def too_large():
    return CatalogError(
        "Программа слишком большая: до 10 000 позиций/подходов и 8 МиБ "
        "текста. Данные не обрезаны."
    )


async def snapshot(repo, program_id):
    c, owner = repo.connection, repo.owner_id
    size = await c.scalar(
        sa.select(sa.func.octet_length(program.c.name)).where(
            program.c.id == uid(program_id),
            program.c.owner_id == owner,
            ~program.c.deleted,
        )
    )
    if size is not None and size > MAX_BYTES:
        raise too_large()
    plan = await repo.get(program, program_id)
    result = dict(
        schema_version=1,
        program=dict(name=plan["name"], version=plan["version"]),
        exercises=[],
        slots=[],
    )
    used, refs, by_id = encoded_size(result), {}, {}
    if used > MAX_BYTES:
        raise too_large()

    def consume(value, has_items):
        nonlocal used
        # json.dumps default separators: запятая и пробел только между
        # элементами. Пустые [] и все ключи уже учтены в исходной оболочке.
        used += encoded_size(value) + (2 if has_items else 0)
        if used > MAX_BYTES:
            raise too_large()

    # Описание передаётся только один раз на упражнение, а не для каждого подхода.
    large = (
        sa.cast(sa.func.octet_length(exercise.c.name), sa.BigInteger)
        + sa.func.octet_length(exercise.c.description)
    ) > MAX_BYTES
    entries = (
        sa.select(
            exercise.c.id,
            large.label("large"),
            sa.case((large, None), else_=exercise.c.name).label("name"),
            sa.case((large, None), else_=exercise.c.description).label("description"),
        )
        .where(
            exercise.c.owner_id == owner,
            sa.exists(
                sa.select(plan_slot.c.id).where(
                    plan_slot.c.program_id == plan["id"],
                    plan_slot.c.owner_id == owner,
                    plan_slot.c.exercise_id == exercise.c.id,
                )
            ),
        )
        .order_by(exercise.c.number)
        .limit(MAX_ITEMS + 1)
    )
    async with c.stream(entries, execution_options={"yield_per": 8}) as stream:
        async for row in stream.mappings():
            if row["large"] or len(refs) >= MAX_ITEMS:
                raise too_large()
            key = f"e{len(refs) + 1}"
            refs[row["id"]] = key
            item = dict(key=key, name=row["name"], description=row["description"])
            consume(item, bool(result["exercises"]))
            result["exercises"].append(item)
    slots = (
        sa.select(
            plan_slot.c.id,
            plan_slot.c.position,
            plan_slot.c.exercise_id,
            plan_slot.c.rest,
        )
        .where(plan_slot.c.program_id == plan["id"], plan_slot.c.owner_id == owner)
        .order_by(plan_slot.c.position)
        .limit(MAX_ITEMS + 1)
    )
    async with c.stream(slots, execution_options={"yield_per": 8}) as stream:
        async for row in stream.mappings():
            if len(by_id) >= MAX_ITEMS:
                raise too_large()
            item = dict(
                position=row["position"],
                exercise=refs[row["exercise_id"]],
                rest=row["rest"],
                sets=[],
            )
            consume(item, bool(result["slots"]))
            by_id[row["id"]] = item
            result["slots"].append(item)
    large = sa.func.octet_length(plan_set.c.raw) > MAX_BYTES
    sets = (
        sa.select(
            plan_set.c.slot_id,
            large.label("large"),
            sa.case((large, None), else_=plan_set.c.raw).label("raw"),
        )
        .join(plan_slot, plan_slot.c.id == plan_set.c.slot_id)
        .where(
            plan_slot.c.program_id == plan["id"],
            plan_slot.c.owner_id == owner,
            plan_set.c.owner_id == owner,
        )
        .order_by(plan_slot.c.position, plan_set.c.position)
        .limit(MAX_ITEMS + 1)
    )
    count = 0
    async with c.stream(sets, execution_options={"yield_per": 8}) as stream:
        async for row in stream.mappings():
            count += 1
            if count > MAX_ITEMS or row["large"]:
                raise too_large()
            consume(row["raw"], bool(by_id[row["slot_id"]]["sets"]))
            by_id[row["slot_id"]]["sets"].append(row["raw"])
    return result
