"""SQL-операции каталога. Вызовы выполняются под блокировкой владельца в команде."""

from uuid import UUID, uuid4

import sqlalchemy as sa

from gymbot.domain import Field, validate_field
from gymbot.storage.schema import exercise, plan_set, plan_slot, program


class CatalogError(Exception):
    """Только безопасные пользовательские сообщения, без введённых значений."""


def uid(value):
    return value if isinstance(value, UUID) else UUID(value)


class Repository:
    def __init__(self, connection, owner_id):
        self.connection, self.owner_id = connection, owner_id

    async def all(self, query):
        return (await self.connection.execute(query)).mappings().all()

    async def get(self, table, identifier):
        row = (
            (
                await self.connection.execute(
                    sa.select(table)
                    .where(
                        table.c.id == uid(identifier),
                        table.c.owner_id == self.owner_id,
                    )
                    .with_for_update()
                )
            )
            .mappings()
            .first()
        )
        if row is None or (table is program and row["deleted"]):
            raise CatalogError("Объект недоступен. Откройте актуальный список.")
        return row

    async def create(self, table, name, description=""):
        name = validate_field(
            Field.PROGRAM if table is program else Field.EXERCISE, name
        )
        number = await self.connection.scalar(
            sa.select(sa.func.coalesce(sa.func.max(table.c.number), 0) + 1).where(
                table.c.owner_id == self.owner_id
            )
        )
        values = {
            "id": uuid4(),
            "owner_id": self.owner_id,
            "number": number,
            "name": name,
        }
        if table is exercise:
            values["description"] = validate_field(Field.DESCRIPTION, description)
        await self.connection.execute(table.insert().values(**values))
        return await self.get(table, values["id"])

    async def listing(
        self, table, query="", include_archived=False, page=None, *, exact=False
    ):
        condition = [table.c.owner_id == self.owner_id]
        if table is program:
            condition.append(~table.c.deleted)
        else:
            condition.append(
                table.c.archived if include_archived else ~table.c.archived
            )
        if exact:
            # Встроенная Unicode-локаль PostgreSQL 17 одинакова на всех ОС.
            condition.append(
                sa.func.lower(table.c.name.collate("pg_c_utf8"))
                == sa.func.lower(sa.literal(query).collate("pg_c_utf8"))
            )
        elif query:
            canonical = query.lstrip("0") or "0"
            numeric = (
                query.isascii()
                and query.isdigit()
                and (
                    len(canonical) < 19
                    or (len(canonical) == 19 and canonical <= "9223372036854775807")
                )
            )
            condition.append(
                sa.or_(
                    table.c.number == int(canonical) if numeric else sa.false(),
                    table.c.name.icontains(query, autoescape=True),
                )
            )
        statement = sa.select(table)
        if table is program:
            count = (
                sa.select(sa.func.count())
                .select_from(plan_slot)
                .where(
                    plan_slot.c.program_id == program.c.id,
                    plan_slot.c.owner_id == self.owner_id,
                )
                .correlate(program)
                .scalar_subquery()
            )
            statement = statement.add_columns(count.label("slot_count"))
        statement = statement.where(*condition).order_by(table.c.number)
        if page is None:
            return await self.all(statement)
        total = await self.connection.scalar(
            sa.select(sa.func.count()).select_from(table).where(*condition)
        )
        page = max(0, min(page, max(0, (total - 1) // 8)))
        return await self.all(statement.limit(8).offset(page * 8)), total, page

    async def count_slots(self, program_id):
        await self.get(program, program_id)
        return await self.connection.scalar(
            sa.select(sa.func.count())
            .select_from(plan_slot)
            .where(
                plan_slot.c.program_id == uid(program_id),
                plan_slot.c.owner_id == self.owner_id,
            )
        )

    async def page_slots(self, program_id, page):
        total = await self.count_slots(program_id)
        page = max(0, min(page, max(0, (total - 1) // 8)))
        statement = self.slot_query(program_id).limit(8).offset(page * 8)
        slots = {
            row["id"]: dict(row, set_values=[]) for row in await self.all(statement)
        }
        if slots:
            values = await self.connection.execute(
                sa.select(plan_set.c.slot_id, plan_set.c.raw)
                .where(
                    plan_set.c.owner_id == self.owner_id,
                    plan_set.c.slot_id.in_(slots.keys()),
                )
                .order_by(plan_set.c.slot_id, plan_set.c.position)
            )
            for slot_id, raw in values:
                slots[slot_id]["set_values"].append(raw)
        return list(slots.values()), total, page

    def slot_query(self, program_id):
        return (
            sa.select(
                plan_slot,
                exercise.c.name,
                exercise.c.description,
            )
            .join(exercise, plan_slot.c.exercise_id == exercise.c.id)
            .where(
                plan_slot.c.program_id == uid(program_id),
                plan_slot.c.owner_id == self.owner_id,
            )
            .order_by(plan_slot.c.position)
        )

    async def page_sets(self, slot_id, page):
        await self.get(plan_slot, slot_id)
        condition = (
            plan_set.c.slot_id == uid(slot_id),
            plan_set.c.owner_id == self.owner_id,
        )
        total = await self.connection.scalar(
            sa.select(sa.func.count()).select_from(plan_set).where(*condition)
        )
        page = max(0, min(page, max(0, (total - 1) // 8)))
        return (
            await self.all(
                sa.select(plan_set)
                .where(*condition)
                .order_by(plan_set.c.position)
                .limit(8)
                .offset(page * 8)
            ),
            total,
            page,
        )

    async def exercise_positions(self, exercise_id, page):
        positions = (
            sa.select(
                plan_slot.c.id, plan_slot.c.position, program.c.name, program.c.number
            )
            .join(program, plan_slot.c.program_id == program.c.id)
            .where(
                plan_slot.c.owner_id == self.owner_id,
                plan_slot.c.exercise_id == uid(exercise_id),
                ~program.c.deleted,
            )
        )
        total = await self.connection.scalar(
            sa.select(sa.func.count()).select_from(positions.subquery())
        )
        page = max(0, min(page, max(0, (total - 1) // 8)))
        return (
            await self.all(
                positions.order_by(program.c.number, plan_slot.c.position)
                .offset(page * 8)
                .limit(8)
            ),
            total,
            page,
        )

    async def affected_count(self, exercise_id):
        await self.get(exercise, exercise_id)
        return await self.connection.scalar(
            sa.select(sa.func.count(sa.distinct(program.c.id)))
            .join_from(program, plan_slot, plan_slot.c.program_id == program.c.id)
            .where(
                plan_slot.c.owner_id == self.owner_id,
                plan_slot.c.exercise_id == uid(exercise_id),
                ~program.c.deleted,
            )
        )

    async def slots(self, program_id):
        await self.get(program, program_id)
        return await self.all(self.slot_query(program_id))

    async def sets(self, slot_id):
        await self.get(plan_slot, slot_id)
        return await self.all(
            sa.select(plan_set)
            .where(
                plan_set.c.slot_id == uid(slot_id), plan_set.c.owner_id == self.owner_id
            )
            .order_by(plan_set.c.position)
        )

    async def bump(self, program_id):
        await self.get(program, program_id)
        await self.connection.execute(
            program.update()
            .where(program.c.id == uid(program_id), program.c.owner_id == self.owner_id)
            .values(version=program.c.version + 1)
        )

    async def update_program(self, program_id, **values):
        await self.get(program, program_id)
        if values.get("deleted"):
            from gymbot.storage.schema import program_share

            await self.connection.execute(
                program_share.update()
                .where(
                    program_share.c.owner_id == self.owner_id,
                    program_share.c.program_id == uid(program_id),
                )
                .values(revoked_at=sa.func.now())
            )
            from gymbot.storage.schema import draft_session

            await self.connection.execute(
                draft_session.update()
                .where(
                    draft_session.c.program_id == uid(program_id),
                    draft_session.c.owner_id == self.owner_id,
                    draft_session.c.status == "active",
                )
                .values(status="cancelled")
            )
        if "name" in values:
            values["name"] = validate_field(Field.PROGRAM, values["name"])
        await self.connection.execute(
            program.update()
            .where(program.c.id == uid(program_id), program.c.owner_id == self.owner_id)
            .values(**values, version=program.c.version + 1)
        )

    async def affected(self, exercise_id):
        await self.get(exercise, exercise_id)
        return await self.all(
            sa.select(program.c.id)
            .join(plan_slot, plan_slot.c.program_id == program.c.id)
            .where(
                plan_slot.c.owner_id == self.owner_id,
                plan_slot.c.exercise_id == uid(exercise_id),
                ~program.c.deleted,
            )
            .distinct()
        )

    async def change_exercise(self, exercise_id, **values):
        await self.get(exercise, exercise_id)
        if "name" in values:
            values["name"] = validate_field(Field.EXERCISE, values["name"])
        if "description" in values:
            values["description"] = validate_field(
                Field.DESCRIPTION, values["description"]
            )
        await self.connection.execute(
            exercise.update()
            .where(
                exercise.c.id == uid(exercise_id), exercise.c.owner_id == self.owner_id
            )
            .values(**values, version=exercise.c.version + 1)
        )
        for row in await self.affected(exercise_id):
            await self.bump(row["id"])

    async def separate_exercise(self, exercise_id, slot_id=None):
        original = await self.get(exercise, exercise_id)
        copied = await self.create(exercise, original["name"], original["description"])
        if slot_id:
            slot = await self.get(plan_slot, slot_id)
            if slot["exercise_id"] != original["id"]:
                raise CatalogError("Позиция уже изменена. Откройте её снова.")
            await self.connection.execute(
                plan_slot.update()
                .where(plan_slot.c.id == slot["id"])
                .values(exercise_id=copied["id"])
            )
            await self.bump(slot["program_id"])
        return copied

    async def copy_slot(self, slot_id, target_id):
        slot = await self.get(plan_slot, slot_id)
        await self.get(program, target_id)
        position = (await self.count_slots(target_id)) + 1
        identifier = uuid4()
        await self.connection.execute(
            plan_slot.insert().values(
                id=identifier,
                owner_id=self.owner_id,
                program_id=uid(target_id),
                exercise_id=slot["exercise_id"],
                position=position,
                rest=slot["rest"],
            )
        )
        for item in await self.sets(slot_id):
            await self.connection.execute(
                plan_set.insert().values(
                    id=uuid4(),
                    owner_id=self.owner_id,
                    slot_id=identifier,
                    position=item["position"],
                    raw=item["raw"],
                )
            )
        await self.bump(target_id)
        return identifier

    async def copy_program(self, program_id, name):
        source = await self.get(program, program_id)
        copied = await self.create(program, name)
        for slot in await self.slots(source["id"]):
            await self.copy_slot(slot["id"], copied["id"])
        return copied

    async def move_slot(self, slot_id, position):
        slot = await self.get(plan_slot, slot_id)
        slots = list(await self.slots(slot["program_id"]))
        if not 1 <= position <= len(slots):
            raise CatalogError("Укажите существующий номер позиции.")
        slots.insert(position - 1, slots.pop(slot["position"] - 1))
        for index, row in enumerate(slots, 1):
            await self.connection.execute(
                plan_slot.update()
                .where(plan_slot.c.id == row["id"])
                .values(position=index)
            )
        await self.bump(slot["program_id"])

    async def delete_slot(self, slot_id):
        slot = await self.get(plan_slot, slot_id)
        # Черновики сохраняют ссылку на позицию: удалённая позиция скрывается
        # физически только после закрытия её черновиков контроллером.
        from gymbot.storage.schema import draft_session

        await self.connection.execute(
            draft_session.update()
            .where(draft_session.c.slot_id == slot["id"])
            .values(slot_id=None, status="cancelled")
        )
        await self.connection.execute(
            plan_set.delete().where(plan_set.c.slot_id == slot["id"])
        )
        await self.connection.execute(
            plan_slot.delete().where(plan_slot.c.id == slot["id"])
        )
        for index, row in enumerate(await self.slots(slot["program_id"]), 1):
            await self.connection.execute(
                plan_slot.update()
                .where(plan_slot.c.id == row["id"])
                .values(position=index)
            )
        await self.bump(slot["program_id"])
