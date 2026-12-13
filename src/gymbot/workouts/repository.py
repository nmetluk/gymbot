"""Транзакционные переходы W. Порядок блокировок: запуск → позиция → карточка.

Владелец уже заблокирован общим обработчиком. Строка запуска сериализует
последнюю отметку, добавление, перенос и прерывание независимо от Telegram.
"""

from datetime import timedelta
from uuid import UUID, uuid4

import sqlalchemy as sa

from gymbot.catalog.repository import CatalogError, Repository
from gymbot.domain import Field, recognize_result, validate_field
from gymbot.storage.schema import (
    exercise,
    outbox,
    program,
    work_change,
    work_revision,
    work_set,
    work_slot,
    work_timer,
    workout,
    workout_queue,
)


def uid(value):
    return value if isinstance(value, UUID) else UUID(value)


class Workouts:
    def __init__(self, connection, owner, now):
        self.c, self.owner, self.now = connection, owner, now
        self.catalog = Repository(connection, owner["id"])
        self.dirty = set()
        self.closed = None
        self.changed = None
        self.timer_events = []
        self.report_diagnostics = {}
        self.report_panels = []
        self.recomputed_records = None

    async def one(self, statement):
        return (await self.c.execute(statement)).mappings().first()

    async def active(self):
        return await self.one(
            sa.select(workout)
            .where(workout.c.owner_id == self.owner["id"], workout.c.status == "active")
            .with_for_update()
        )

    async def get(self, identifier, *, active=False):
        row = await self.one(
            sa.select(workout)
            .where(
                workout.c.id == uid(identifier), workout.c.owner_id == self.owner["id"]
            )
            .with_for_update()
        )
        if row is None or (active and row["status"] != "active"):
            raise CatalogError("Тренировка недоступна. Откройте /resume или /result.")
        return row

    async def slot(self, work, identifier):
        row = await self.one(
            sa.select(work_slot)
            .where(
                work_slot.c.id == uid(identifier), work_slot.c.workout_id == work["id"]
            )
            .with_for_update()
        )
        if row is None:
            raise CatalogError("Позиция недоступна.")
        return row

    async def sets(self, slot_id):
        return (
            (
                await self.c.execute(
                    sa.select(work_set)
                    .where(work_set.c.slot_id == slot_id)
                    .order_by(work_set.c.position)
                )
            )
            .mappings()
            .all()
        )

    async def slots(self, work):
        return (
            (
                await self.c.execute(
                    sa.select(work_slot)
                    .where(work_slot.c.workout_id == work["id"])
                    .order_by(work_slot.c.position)
                )
            )
            .mappings()
            .all()
        )

    async def last(self):
        return await self.one(
            sa.select(workout)
            .where(workout.c.owner_id == self.owner["id"])
            .order_by(workout.c.started_at.desc(), workout.c.id)
            .limit(1)
        )

    async def start(self, program_id, version, mode):
        if await self.active():
            raise CatalogError("Уже идёт тренировка. Продолжите или прервите её.")
        plan = await self.catalog.get(program, program_id)
        if plan["version"] != version:
            raise CatalogError("Программа изменилась. Снова выберите режим.")
        if mode not in ("sequential", "all_at_once"):
            raise CatalogError("Выберите режим.")
        slots = await self.catalog.slots(plan["id"])
        prepared = []
        for source in slots:
            items = await self.catalog.sets(source["id"])
            entry = await self.catalog.get(exercise, source["exercise_id"])
            if not items:
                raise CatalogError("У каждой позиции должен быть хотя бы один подход.")
            prepared.append((source, entry, items))
        if not prepared:
            raise CatalogError("Добавьте в программу упражнение и подходы.")
        identifier = uuid4()
        await self.c.execute(
            workout.insert().values(
                id=identifier,
                owner_id=self.owner["id"],
                program_id=plan["id"],
                program_version=version,
                program_name=plan["name"],
                mode=mode,
                started_at=self.now,
                pending_count=sum(len(p[2]) for p in prepared),
            )
        )
        first = None
        for source, entry, items in prepared:
            slot_id = uuid4()
            first = first or slot_id
            await self.c.execute(
                work_slot.insert().values(
                    id=slot_id,
                    workout_id=identifier,
                    owner_id=self.owner["id"],
                    source_slot_id=source["id"],
                    exercise_id=entry["id"],
                    position=source["position"],
                    name=entry["name"],
                    description=entry["description"],
                    rest=self.owner["rest_seconds"]
                    if source["rest"] is None
                    else source["rest"],
                    origin="plan",
                    source_rest=source["rest"],
                )
            )
            await self.c.execute(
                work_set.insert(),
                [
                    dict(
                        id=uuid4(),
                        slot_id=slot_id,
                        position=item["position"],
                        source_set_id=item["id"],
                        plan_raw=item["raw"],
                        origin="plan",
                    )
                    for item in items
                ],
            )
            if mode == "all_at_once" or slot_id == first:
                self.dirty.add(slot_id)
            else:
                await self.c.execute(
                    workout_queue.insert().values(
                        workout_id=identifier, slot_id=slot_id, rank=source["position"]
                    )
                )
        if mode == "sequential":
            await self.c.execute(
                workout.update()
                .where(workout.c.id == identifier)
                .values(current_slot_id=first)
            )
        await self.c.execute(work_timer.insert().values(workout_id=identifier))
        work = await self.get(identifier)
        await self.record(work, "started")
        return await self.get(identifier)

    async def record(self, work, kind):
        seq = await self.c.scalar(
            workout.update()
            .where(workout.c.id == work["id"])
            .values(event_seq=workout.c.event_seq + 1)
            .returning(workout.c.event_seq)
        )
        await self.c.execute(
            work_change.insert().values(
                workout_id=work["id"], seq=seq, kind=kind, changed_at=self.now
            )
        )
        self.changed = (work["id"], seq)
        return seq

    async def touch(self, slot_id):
        await self.c.execute(
            work_slot.update()
            .where(work_slot.c.id == slot_id)
            .values(version=work_slot.c.version + 1)
        )
        self.dirty.add(slot_id)

    async def next_set(self, slot):
        return await self.one(
            sa.select(work_set)
            .where(work_set.c.slot_id == slot["id"], work_set.c.status == "waiting")
            .order_by(work_set.c.position)
            .limit(1)
        )

    def playable(self, work, slot):
        if slot["deferred"] or (
            work["mode"] == "sequential" and work["current_slot_id"] != slot["id"]
        ):
            raise CatalogError("Сначала вернитесь к этому упражнению.")

    async def timer(self, work, source=None, rest=0, reason="credited"):
        previous = await self.one(
            sa.select(work_timer)
            .where(work_timer.c.workout_id == work["id"])
            .with_for_update()
        )
        await self.c.execute(
            outbox.update()
            .where(
                outbox.c.workout_id == work["id"],
                outbox.c.kind == "timer",
                outbox.c.status.in_(["queued", "retry"]),
            )
            .values(status="cancelled")
        )
        generation = await self.c.scalar(
            work_timer.update()
            .where(work_timer.c.workout_id == work["id"])
            .values(
                generation=work_timer.c.generation + 1,
                source_set_id=source,
                status="pending" if rest else "cancelled",
                due_at=self.now + timedelta(seconds=rest) if rest else None,
            )
            .returning(work_timer.c.generation)
        )
        self.timer_events.append(
            dict(
                kind="cancelled"
                if not rest
                else (
                    "replaced"
                    if previous["status"] in ("pending", "queued")
                    else "assigned"
                ),
                generation=generation,
                due_at=(self.now + timedelta(seconds=rest)).isoformat()
                if rest
                else None,
                source_set_id=str(source) if source else None,
                reason=reason,
            )
        )

    async def revision(self, item, after):
        def snapshot(row):
            return {
                k: (str(v) if v is not None else None)
                for k, v in row.items()
                if k
                in (
                    "status",
                    "actual_raw",
                    "reps",
                    "weight",
                    "credited_at",
                    "credited_seq",
                )
            }

        await self.c.execute(
            work_revision.insert().values(
                set_id=item["id"],
                revision=item["revision"] + 1,
                previous_revision=item["revision"] or None,
                author_id=self.owner["id"],
                before=snapshot(item),
                after=snapshot(dict(item, **after)),
                changed_at=self.now,
            )
        )
        await self.c.execute(
            work_set.update()
            .where(work_set.c.id == item["id"])
            .values(**after, revision=item["revision"] + 1)
        )

    async def credit(self, work, slot, set_id, value=None, skip=False):
        self.playable(work, slot)
        item = await self.next_set(slot)
        if (
            item is None
            or str(item["id"]) != str(set_id)
            or item["position"] != slot["next_no"]
        ):
            raise CatalogError("Доступен только следующий подход.")
        seq = await self.record(work, "skipped" if skip else "credited")
        if skip:
            after = dict(status="skipped")
        else:
            fact = recognize_result(item["plan_raw"] if value is None else value)
            after = dict(
                status="done",
                actual_raw=fact.text,
                reps=fact.reps,
                weight=fact.weight_kg,
                credited_at=self.now,
                credited_seq=seq,
            )
        await self.revision(item, after)
        await self.c.execute(
            workout.update()
            .where(workout.c.id == work["id"])
            .values(pending_count=workout.c.pending_count - 1)
        )
        if not skip and work["pending_count"] > 1:
            await self.timer(work, item["id"], slot["rest"])
        await self.advance(work, slot)

    async def advance(self, work, slot):
        following = await self.next_set(slot)
        next_no = (
            following["position"]
            if following
            else 1
            + await self.c.scalar(
                sa.select(sa.func.max(work_set.c.position)).where(
                    work_set.c.slot_id == slot["id"]
                )
            )
        )
        await self.c.execute(
            work_slot.update()
            .where(work_slot.c.id == slot["id"])
            .values(next_no=next_no)
        )
        await self.touch(slot["id"])
        if (
            following is None
            and work["mode"] == "sequential"
            and work["current_slot_id"] == slot["id"]
        ):
            await self.choose_next(work)
        current = await self.get(work["id"])
        if current["pending_count"] == 0:
            await self.finish(current, "completed")

    async def choose_next(self, work):
        queued = await self.one(
            sa.select(workout_queue)
            .where(workout_queue.c.workout_id == work["id"])
            .order_by(workout_queue.c.rank)
            .limit(1)
        )
        next_id = queued["slot_id"] if queued else None
        if queued:
            await self.c.execute(
                workout_queue.delete().where(
                    workout_queue.c.workout_id == work["id"],
                    workout_queue.c.slot_id == next_id,
                )
            )
            await self.touch(next_id)
        await self.c.execute(
            workout.update()
            .where(workout.c.id == work["id"])
            .values(current_slot_id=next_id)
        )

    async def stop_timer(self, work):
        await self.timer(work, reason="manual_stop")
        await self.record(work, "timer_stopped")

    async def finish(self, work, status):
        await self.c.execute(
            outbox.update()
            .where(
                outbox.c.workout_id == work["id"],
                outbox.c.kind.in_(["card", "timer", "progress"]),
                outbox.c.status.in_(["queued", "retry"]),
            )
            .values(status="cancelled")
        )
        if status == "interrupted":
            await self.record(work, "interrupted")
        await self.c.execute(
            workout.update()
            .where(workout.c.id == work["id"])
            .values(status=status, ended_at=self.now, current_slot_id=None)
        )
        await self.timer(work, reason="workout_closed")
        for slot in await self.slots(work):
            await self.touch(slot["id"])
        self.closed = work["id"]

    async def skip_remaining(self, work, slot):
        self.playable(work, slot)
        await self.record(work, "slot_skipped")
        items = [
            item for item in await self.sets(slot["id"]) if item["status"] == "waiting"
        ]
        if not items:
            raise CatalogError("Нет ожидающих подходов.")
        for item in items:
            await self.revision(item, dict(status="skipped"))
        await self.c.execute(
            workout.update()
            .where(workout.c.id == work["id"])
            .values(pending_count=workout.c.pending_count - len(items))
        )
        await self.advance(work, slot)

    async def defer(self, work, slot):
        self.playable(work, slot)
        if not await self.next_set(slot):
            raise CatalogError("Все подходы уже закрыты.")
        await self.record(work, "deferred")
        await self.c.execute(
            work_slot.update().where(work_slot.c.id == slot["id"]).values(deferred=True)
        )
        await self.touch(slot["id"])
        if work["mode"] == "sequential":
            await self.choose_next(work)

    async def return_slot(self, work, slot):
        if not slot["deferred"]:
            raise CatalogError("Упражнение не отложено.")
        await self.record(work, "returned")
        await self.c.execute(
            work_slot.update()
            .where(work_slot.c.id == slot["id"])
            .values(deferred=False)
        )
        if work["mode"] == "sequential":
            if work["current_slot_id"]:
                await self.queue(work, work["current_slot_id"], front=True)
                await self.touch(work["current_slot_id"])
            await self.c.execute(
                workout.update()
                .where(workout.c.id == work["id"])
                .values(current_slot_id=slot["id"])
            )
        await self.touch(slot["id"])

    async def queue(self, work, slot_id, front=False):
        exists = await self.c.scalar(
            sa.select(workout_queue.c.slot_id).where(
                workout_queue.c.workout_id == work["id"],
                workout_queue.c.slot_id == slot_id,
            )
        )
        if exists:
            return
        value = await self.c.scalar(
            sa.select(
                sa.func.min(workout_queue.c.rank)
                if front
                else sa.func.max(workout_queue.c.rank)
            ).where(workout_queue.c.workout_id == work["id"])
        )
        rank = (value or 0) + (-1 if front else 1)
        await self.c.execute(
            workout_queue.insert().values(
                workout_id=work["id"], slot_id=slot_id, rank=rank
            )
        )

    async def add_set(self, work, slot, value):
        value = validate_field(Field.SET, value)
        last = await self.c.scalar(
            sa.select(sa.func.max(work_set.c.position)).where(
                work_set.c.slot_id == slot["id"]
            )
        )
        was_closed = await self.next_set(slot) is None
        await self.c.execute(
            work_set.insert().values(
                id=uuid4(),
                slot_id=slot["id"],
                position=(last or 0) + 1,
                origin="extra",
                plan_raw=value,
            )
        )
        await self.c.execute(
            workout.update()
            .where(workout.c.id == work["id"])
            .values(pending_count=workout.c.pending_count + 1)
        )
        if was_closed:
            await self.c.execute(
                work_slot.update()
                .where(work_slot.c.id == slot["id"])
                .values(next_no=(last or 0) + 1)
            )
            if work["mode"] == "sequential":
                if work["current_slot_id"]:
                    await self.queue(work, slot["id"], front=True)
                else:
                    await self.c.execute(
                        workout.update()
                        .where(workout.c.id == work["id"])
                        .values(current_slot_id=slot["id"])
                    )
        await self.record(work, "set_added")
        await self.touch(slot["id"])

    async def add_exercise(self, work, exercise_id, values):
        entry = await self.catalog.get(exercise, exercise_id)
        if entry["archived"]:
            raise CatalogError("Упражнение в архиве.")
        values = [validate_field(Field.SET, v) for v in values]
        if not values:
            raise CatalogError("Добавьте хотя бы один подход.")
        position = await self.c.scalar(
            sa.select(sa.func.max(work_slot.c.position)).where(
                work_slot.c.workout_id == work["id"]
            )
        )
        identifier = uuid4()
        await self.c.execute(
            work_slot.insert().values(
                id=identifier,
                workout_id=work["id"],
                owner_id=self.owner["id"],
                exercise_id=entry["id"],
                position=(position or 0) + 1,
                name=entry["name"],
                description=entry["description"],
                origin="extra",
                rest=self.owner["rest_seconds"],
            )
        )
        await self.c.execute(
            work_set.insert(),
            [
                dict(
                    id=uuid4(),
                    slot_id=identifier,
                    position=i + 1,
                    origin="extra",
                    plan_raw=v,
                )
                for i, v in enumerate(values)
            ],
        )
        await self.c.execute(
            workout.update()
            .where(workout.c.id == work["id"])
            .values(pending_count=workout.c.pending_count + len(values))
        )
        if work["mode"] == "sequential":
            if work["current_slot_id"]:
                await self.queue(work, identifier)
            else:
                await self.c.execute(
                    workout.update()
                    .where(workout.c.id == work["id"])
                    .values(current_slot_id=identifier)
                )
                self.dirty.add(identifier)
        else:
            self.dirty.add(identifier)
        await self.record(work, "exercise_added")
        return identifier

    async def correct(self, work, slot, set_id, value):
        item = await self.one(
            sa.select(work_set).where(
                work_set.c.id == uid(set_id), work_set.c.slot_id == slot["id"]
            )
        )
        if item is None or item["status"] != "done":
            raise CatalogError("Выберите выполненный подход.")
        fact = recognize_result(value)
        await self.revision(
            item, dict(actual_raw=fact.text, reps=fact.reps, weight=fact.weight_kg)
        )
        await self.record(work, "corrected")
        await self.touch(slot["id"])

    async def undo(self, work, slot):
        items = await self.sets(slot["id"])
        closed = [item for item in items if item["status"] != "waiting"]
        if not closed:
            raise CatalogError("Нет отметки для снятия.")
        item = closed[-1]
        if slot["deferred"] or (
            work["mode"] == "sequential" and work["current_slot_id"] != slot["id"]
        ):
            raise CatalogError("Снять отметку можно в текущем упражнении.")
        await self.revision(
            item,
            dict(
                status="waiting",
                actual_raw=None,
                reps=None,
                weight=None,
                credited_at=None,
                credited_seq=None,
            ),
        )
        await self.c.execute(
            work_slot.update()
            .where(work_slot.c.id == slot["id"])
            .values(next_no=item["position"])
        )
        await self.c.execute(
            workout.update()
            .where(workout.c.id == work["id"])
            .values(pending_count=workout.c.pending_count + 1)
        )
        source = await self.c.scalar(
            sa.select(work_timer.c.source_set_id).where(
                work_timer.c.workout_id == work["id"]
            )
        )
        if source == item["id"]:
            await self.timer(work, reason="source_unmarked")
        await self.record(work, "unmarked")
        await self.touch(slot["id"])
