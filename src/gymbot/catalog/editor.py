"""Устойчивые черновики и атомарное сохранение по версии программы."""

import hashlib
import json
from uuid import uuid4

import sqlalchemy as sa

from gymbot.catalog.repository import CatalogError, uid
from gymbot.domain import Field, preview_sets, validate_field
from gymbot.storage.schema import draft_session, exercise, plan_set, plan_slot, program


class EditorConflict(CatalogError):
    def __init__(self, view, draft, message):
        super().__init__(message)
        self.view, self.editor_id = view, str(draft["id"])


class Editor:
    def __init__(self, repository):
        self.repo = repository
        self.connection, self.owner_id = repository.connection, repository.owner_id

    async def active(self):
        return (
            (
                await self.connection.execute(
                    sa.select(draft_session)
                    .where(
                        draft_session.c.owner_id == self.owner_id,
                        draft_session.c.status == "active",
                    )
                    .with_for_update()
                )
            )
            .mappings()
            .first()
        )

    async def saved_items(self, slot_id):
        return [
            {"id": str(row["id"]), "raw": row["raw"]}
            for row in await self.repo.sets(slot_id)
        ]

    async def changed(self, draft):
        baseline = draft["return_state"].get("base_items")
        if baseline is None:
            # Старые редакторы не содержат снимка. Ничего отличающееся
            # от текущей позиции автоматически не отбрасываем.
            baseline = (
                await self.saved_items(draft["slot_id"]) if draft["slot_id"] else []
            )
        return draft["items"] != baseline

    async def pending(self):
        draft = await self.active()
        if (
            draft
            and not draft["return_state"].get("pending_add")
            and not draft["return_state"].get("pending_preview")
            and not await self.changed(draft)
        ):
            await self.cancel(draft["id"])
            return None
        return draft

    async def get(self, identifier):
        row = await self.repo.get(draft_session, identifier)
        if row["status"] != "active":
            raise CatalogError("Черновик закрыт. Откройте редактор снова.")
        return row

    @staticmethod
    def program_return(state, program_id):
        candidate = state
        while isinstance(candidate, dict):
            if candidate.get("view") == "program" and candidate.get("id") == str(
                program_id
            ):
                return candidate
            candidate = candidate.get("back")
        return {"view": "program", "id": str(program_id), "back": {"view": "programs"}}

    @classmethod
    def return_to(cls, draft, *, saved=False):
        stored = draft["return_state"]
        back = stored.get("back_state", stored)
        if saved:
            return stored.get("save_state") or (
                back
                if draft["slot_id"]
                else cls.program_return(back, draft["program_id"])
            )
        return back

    async def open(self, program_id, exercise_id, return_state, slot_id=None):
        active = await self.pending()
        if active:
            if (
                active["program_id"] == uid(program_id)
                and active["exercise_id"] == uid(exercise_id)
                and active["slot_id"] == (uid(slot_id) if slot_id else None)
            ):
                stored = dict(
                    active["return_state"],
                    back_state=return_state,
                    save_state=return_state
                    if slot_id
                    else self.program_return(return_state, program_id),
                )
                await self.connection.execute(
                    draft_session.update()
                    .where(draft_session.c.id == active["id"])
                    .values(return_state=stored)
                )
                return active
            raise EditorConflict(
                "editor_busy", active, "Есть несохранённые подходы другой позиции."
            )
        plan = await self.repo.get(program, program_id)
        entry = await self.repo.get(exercise, exercise_id)
        items = []
        if slot_id:
            slot = await self.repo.get(plan_slot, slot_id)
            if slot["program_id"] != plan["id"] or slot["exercise_id"] != entry["id"]:
                raise CatalogError("Позиция недоступна.")
            items = await self.saved_items(slot_id)
        identifier = uuid4()
        await self.connection.execute(
            draft_session.insert().values(
                id=identifier,
                owner_id=self.owner_id,
                program_id=plan["id"],
                exercise_id=entry["id"],
                slot_id=uid(slot_id) if slot_id else None,
                base_version=plan["version"],
                exercise_version=entry["version"],
                items=items,
                return_state={
                    "base_items": items,
                    "back_state": return_state,
                    "save_state": return_state
                    if slot_id
                    else self.program_return(return_state, plan["id"]),
                },
            )
        )
        return await self.get(identifier)

    async def remember_selection(self, identifier, selection):
        await self.store_pending(identifier, "pending_add", selection)

    async def remember_preview(self, identifier, values):
        if values is not None:
            values = [validate_field(Field.SET, value) for value in values]
        await self.store_pending(identifier, "pending_preview", values)

    async def store_pending(self, identifier, key, selection):
        draft = await self.get(identifier)
        stored = dict(draft["return_state"])
        if "view" in stored and "back_state" not in stored:
            stored = {"back_state": stored}
        if key == "pending_preview" and selection is not None and stored.get(key):
            raise CatalogError(
                "Сначала добавьте предварительный список или откажитесь от него."
            )
        if selection is None:
            stored.pop(key, None)
        else:
            stored[key] = selection
        await self.connection.execute(
            draft_session.update()
            .where(draft_session.c.id == draft["id"])
            .values(return_state=stored)
        )

    async def replace(self, identifier, items):
        await self.get(identifier)
        await self.connection.execute(
            draft_session.update()
            .where(draft_session.c.id == uid(identifier))
            .values(items=items, revision=draft_session.c.revision + 1)
        )

    async def append(self, identifier, values):
        draft = await self.get(identifier)
        items = list(draft["items"])
        items.extend(
            {"id": str(uuid4()), "raw": validate_field(Field.SET, value)}
            for value in values
        )
        await self.replace(identifier, items)

    async def operation(self, identifier, operation, number, value=None, target=None):
        draft = await self.get(identifier)
        items = list(draft["items"])
        if not 1 <= number <= len(items):
            raise CatalogError("Укажите существующий номер подхода.")
        if operation == "delete":
            items.pop(number - 1)
        elif operation == "copy":
            items.insert(number, {"id": str(uuid4()), "raw": items[number - 1]["raw"]})
        elif operation == "replace":
            items[number - 1] = dict(
                items[number - 1], raw=validate_field(Field.SET, value)
            )
        elif operation in ("before", "after"):
            items.insert(
                number - 1 + (operation == "after"),
                {"id": str(uuid4()), "raw": validate_field(Field.SET, value)},
            )
        elif operation == "move":
            if target is None or not 1 <= target <= len(items):
                raise CatalogError("Укажите существующий номер назначения.")
            items.insert(target - 1, items.pop(number - 1))
        await self.replace(identifier, items)

    async def preview(self, value):
        return list(preview_sets(value))

    async def cancel(self, identifier):
        draft = await self.get(identifier)
        await self.connection.execute(
            draft_session.update()
            .where(draft_session.c.id == draft["id"])
            .values(status="cancelled")
        )
        return self.return_to(draft)

    @staticmethod
    def confirmation(plan, entry, current):
        # Кнопка подтверждает ровно показанные владельцу подходы.
        digest = hashlib.sha256(
            json.dumps(current, sort_keys=True).encode()
        ).hexdigest()
        return [plan["version"], entry["version"], digest]

    async def save(self, identifier, *, confirmation=None):
        draft = await self.get(identifier)
        plan = await self.repo.get(program, draft["program_id"])
        entry = await self.repo.get(exercise, draft["exercise_id"])
        if draft["return_state"].get("pending_preview"):
            raise CatalogError(
                "Сначала добавьте предварительный список или откажитесь от него."
            )
        if not draft["items"]:
            raise CatalogError("Добавьте хотя бы один подход перед сохранением.")
        if not await self.changed(draft):
            raise CatalogError("Подходы не изменились.")
        slot_id = draft["slot_id"]
        current = await self.saved_items(slot_id) if slot_id else []
        stale = plan["version"] != draft["base_version"]
        if slot_id:
            slot = await self.repo.get(plan_slot, slot_id)
            if slot["exercise_id"] != entry["id"] or slot["program_id"] != plan["id"]:
                raise EditorConflict(
                    "editor_conflict",
                    draft,
                    "Позиция теперь относится к другому упражнению.",
                )
            baseline = draft["return_state"].get("base_items")
            if baseline is not None:
                stale = current != baseline
        if confirmation is not None:
            stale = confirmation != self.confirmation(plan, entry, current)
        else:
            stale = stale or entry["version"] != draft["exercise_version"]
        if stale:
            raise EditorConflict(
                "editor_conflict",
                draft,
                "План изменён. Сверьте актуальный состав с вашими правками.",
            )
        if not slot_id:
            slot_id = uuid4()
            await self.connection.execute(
                plan_slot.insert().values(
                    id=slot_id,
                    owner_id=self.owner_id,
                    program_id=plan["id"],
                    exercise_id=entry["id"],
                    position=(await self.repo.count_slots(plan["id"])) + 1,
                )
            )
        else:
            await self.connection.execute(
                plan_set.delete().where(
                    plan_set.c.slot_id == slot_id, plan_set.c.owner_id == self.owner_id
                )
            )
        for position, item in enumerate(draft["items"], 1):
            await self.connection.execute(
                plan_set.insert().values(
                    id=uid(item["id"]),
                    owner_id=self.owner_id,
                    slot_id=slot_id,
                    position=position,
                    raw=validate_field(Field.SET, item["raw"]),
                )
            )
        await self.repo.bump(plan["id"])
        await self.connection.execute(
            draft_session.update()
            .where(draft_session.c.id == draft["id"])
            .values(status="closed")
        )
        return self.return_to(draft, saved=True)
