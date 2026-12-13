"""Выборки снимков и правки R в общей транзакции Telegram-входа."""

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from gymbot.catalog.repository import CatalogError
from gymbot.domain import recognize_result, validate_comment
from gymbot.reports.metrics import period, records
from gymbot.storage.schema import work_note, work_revision, work_set, work_slot, workout
from gymbot.workouts.repository import uid


class ReportsRepository:
    def __init__(self, work):
        self.work = work
        self.c, self.owner, self.now = work.c, work.owner, work.now

    async def data(self, work):
        slots = await self.work.slots(work)
        items = (
            (
                await self.c.execute(
                    sa.select(work_set)
                    .join(work_slot, work_set.c.slot_id == work_slot.c.id)
                    .where(work_slot.c.workout_id == work["id"])
                    .order_by(work_slot.c.position, work_set.c.position)
                )
            )
            .mappings()
            .all()
        )
        return work, slots, items

    def conditions(self, state):
        conditions = [
            workout.c.owner_id == self.owner["id"],
            workout.c.status != "active",
        ]
        if state.get("program_id"):
            conditions.append(workout.c.program_id == uid(state["program_id"]))
        if state.get("period"):
            start, end = period(
                self.now, self.owner["zone"], state["period"], state.get("offset", 0)
            )
            conditions.extend(
                [workout.c.started_at >= start, workout.c.started_at < end]
            )
        return conditions

    async def listing(self, state):
        conditions = self.conditions(state)
        scope = [
            state.get("program_id"),
            state.get("period"),
            state.get("offset", 0),
            self.owner["zone"],
        ]
        if state.get("history_scope") != scope:
            state.update(history_scope=scope, anchor=None, cursor=None, trail=[])
        state["page"] = len(state.get("trail", []))
        identity = sa.tuple_(workout.c.started_at, workout.c.id)
        for name, operation in (("anchor", "le"), ("cursor", "lt")):
            if state.get(name):
                stamp, identifier = state[name]
                boundary = (datetime.fromisoformat(stamp), uid(identifier))
                conditions.append(
                    identity <= boundary if operation == "le" else identity < boundary
                )
        done = (
            sa.select(sa.func.count())
            .select_from(work_set.join(work_slot, work_slot.c.id == work_set.c.slot_id))
            .where(work_slot.c.workout_id == workout.c.id, work_set.c.status == "done")
            .correlate(workout)
            .scalar_subquery()
        )
        entries = (
            (
                await self.c.execute(
                    sa.select(workout, done.label("done_count"))
                    .where(*conditions)
                    .order_by(workout.c.started_at.desc(), workout.c.id.desc())
                    .limit(9)
                )
            )
            .mappings()
            .all()
        )
        if entries and not state.get("anchor"):
            state["anchor"] = [
                entries[0]["started_at"].isoformat(),
                str(entries[0]["id"]),
            ]
        return entries[:8], len(entries) > 8

    async def entries(self):
        works = (
            (
                await self.c.execute(
                    sa.select(workout)
                    .where(
                        workout.c.owner_id == self.owner["id"],
                        workout.c.status != "active",
                    )
                    .order_by(workout.c.started_at, workout.c.id)
                )
            )
            .mappings()
            .all()
        )
        # Один пакет на таблицу; полная хронология нужна для базы рекордов.
        slots = (
            (
                await self.c.execute(
                    sa.select(work_slot)
                    .where(work_slot.c.owner_id == self.owner["id"])
                    .order_by(work_slot.c.workout_id, work_slot.c.position)
                )
            )
            .mappings()
            .all()
        )
        items = (
            (
                await self.c.execute(
                    sa.select(work_set)
                    .join(work_slot, work_set.c.slot_id == work_slot.c.id)
                    .where(work_slot.c.owner_id == self.owner["id"])
                    .order_by(
                        work_slot.c.workout_id,
                        work_slot.c.position,
                        work_set.c.position,
                    )
                )
            )
            .mappings()
            .all()
        )
        by_work, by_slot = {}, {}
        for slot in slots:
            by_work.setdefault(slot["workout_id"], []).append(slot)
        for item in items:
            by_slot.setdefault(item["slot_id"], []).append(item)
        return [
            (
                w,
                by_work.get(w["id"], []),
                [i for s in by_work.get(w["id"], []) for i in by_slot.get(s["id"], [])],
            )
            for w in works
        ]

    async def achievements(self):
        return records(await self.entries())

    async def previous(self, work, exercise_id):
        candidate = await self.work.one(
            sa.select(workout)
            .where(
                workout.c.owner_id == self.owner["id"],
                workout.c.status == "completed",
                workout.c.started_at < work["started_at"],
                workout.c.ended_at <= work["started_at"],
                sa.exists(
                    sa.select(work_set.c.id)
                    .select_from(
                        work_set.join(work_slot, work_set.c.slot_id == work_slot.c.id)
                    )
                    .where(
                        work_slot.c.workout_id == workout.c.id,
                        work_slot.c.exercise_id == exercise_id,
                        work_slot.c.owner_id == self.owner["id"],
                        work_set.c.status == "done",
                    )
                ),
            )
            .order_by(workout.c.started_at.desc(), workout.c.id)
            .limit(1)
        )
        if not candidate:
            return None
        _, slots, items = await self.data(candidate)
        return candidate, [s for s in slots if s["exercise_id"] == exercise_id], items

    async def correct(self, work, slot, set_id, version, value=None, skip=False):
        if work["status"] == "active":
            raise CatalogError("Активный факт исправляется через карточку тренировки.")
        item = await self.work.one(
            sa.select(work_set)
            .where(work_set.c.id == uid(set_id), work_set.c.slot_id == slot["id"])
            .with_for_update()
        )
        if not item or item["revision"] != version or item["credited_at"] is None:
            raise CatalogError(
                "Факт изменён или недоступен. Откройте актуальную версию."
            )
        fact = recognize_result(value) if not skip else None
        await self.work.revision(
            item,
            dict(
                status="skipped" if skip else "done",
                actual_raw=fact.text if fact else None,
                reps=fact.reps if fact else None,
                weight=fact.weight_kg if fact else None,
            ),
        )
        await self.work.touch(slot["id"])
        await self.work.record(work, "history_corrected")
        from gymbot.reports.refresh import active_cards

        self.work.report_panels.extend(
            await active_cards(self.work, slot["exercise_id"])
        )
        self.work.recomputed_records = sum(
            len(v) for v in (await self.achievements()).values()
        )

    async def notes(self, work):
        return (
            (
                await self.c.execute(
                    sa.select(work_note)
                    .where(
                        work_note.c.workout_id == work["id"],
                        work_note.c.owner_id == self.owner["id"],
                    )
                    .order_by(work_note.c.scope)
                )
            )
            .mappings()
            .all()
        )

    async def note(self, work, slot_id=None):
        scope = str(slot_id) if slot_id else "workout"
        return await self.work.one(
            sa.select(work_note).where(
                work_note.c.workout_id == work["id"], work_note.c.scope == scope
            )
        )

    async def save_note(self, work, slot_id, version, text):
        if slot_id:
            await self.work.slot(work, slot_id)
        text = validate_comment(text)
        old = await self.note(work, slot_id)
        if (old["version"] if old else 0) != version:
            raise CatalogError("Заметка изменена. Откройте актуальную версию.")
        scope = str(slot_id) if slot_id else "workout"
        await self.c.execute(
            insert(work_note)
            .values(
                workout_id=work["id"],
                owner_id=self.owner["id"],
                scope=scope,
                slot_id=uid(slot_id) if slot_id else None,
                text=text,
                version=version + 1,
                changed_at=self.now,
            )
            .on_conflict_do_update(
                index_elements=[work_note.c.workout_id, work_note.c.scope],
                set_=dict(text=text, version=version + 1, changed_at=self.now),
            )
        )
        await self.work.record(work, "note_deleted" if text is None else "note_saved")

    async def revisions(self, slot):
        return (
            (
                await self.c.execute(
                    sa.select(work_revision, work_set.c.position)
                    .join(work_set)
                    .where(work_set.c.slot_id == slot["id"])
                    .order_by(work_set.c.position, work_revision.c.revision)
                )
            )
            .mappings()
            .all()
        )
