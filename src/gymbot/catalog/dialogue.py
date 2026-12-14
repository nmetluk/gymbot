"""Переходы этапа P. Состояние ввода хранится в БД, не в памяти процесса."""

from copy import deepcopy
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from gymbot.catalog.editor import Editor, EditorConflict
from gymbot.catalog.rendering import clear_notices, finalize
from gymbot.catalog.repository import CatalogError, Repository
from gymbot.clock import SystemClock
from gymbot.domain import Field, validate_field
from gymbot.reports.dialogue import Reports
from gymbot.storage.schema import account, exercise, plan_slot, program
from gymbot.telegram.button_labels import menu_action
from gymbot.telegram.catalog_ui import (
    Button,
    Views,
    home_link,
    is_home_link,
    is_training_preview,
)
from gymbot.telegram.commands import KNOWN_COMMANDS
from gymbot.workouts.dialogue import WorkoutDialogue


class Catalogue:
    def __init__(self, connection, owner, state, now=None, *, bot_username=None):
        self.connection, self.owner = connection, owner
        self.repo = Repository(connection, owner["id"])
        self.editor = Editor(self.repo)
        self.state = deepcopy(state) if state else {"view": "main"}
        self.work = WorkoutDialogue(self, now or SystemClock().now())
        self.reports = Reports(self)
        self.program_export_job = None
        self.erase_requested = False
        self.bot_username = bot_username
        from gymbot.catalog.sharing import Sharing

        self.sharing = Sharing(self)

    @staticmethod
    def editor_screen(state):
        return state.get("view") == "editor" or bool(
            state.get("editor_id") or state.get("context", {}).get("editor_id")
        )

    async def check_context(self, context):
        for table, field, key in (
            (program, "program_id", "expected_program"),
            (exercise, "exercise_id", "expected_exercise"),
        ):
            if key in context:
                current = await self.repo.get(table, context[field])
                if current["version"] != context[key]:
                    raise CatalogError("Объект изменён. Откройте актуальную версию.")

    async def render(self):
        if self.state.get("view") in {
            "sharing",
            "publication",
            "shared_plan",
            "share_revoked",
        }:
            screen = await self.sharing.render()
            if self.state.get("view") in {"publication", "shared_plan"}:
                screen.share_id = self.state.get("id")
        elif self.state.get("view") == "reports":
            screen = await self.reports.render()
        elif self.state.get("view") == "workout":
            screen = await self.work.render()
        else:
            screen = await Views(self.repo, self.editor, self.owner).render(self.state)
            if self.state.get("view", "main") == "main":
                screen = await self.work.augment(screen)
        if self.state.get("view") == "workout" and self.state.get("step") in {
            "hub",
            "actions",
        }:
            slot_id = (
                self.state.get("slot_id") if self.state["step"] == "actions" else None
            )
            screen.rows.append(
                [
                    Button(
                        "Комментарий к упражнению"
                        if slot_id
                        else "Комментарий к тренировке",
                        "r_note",
                        dict(
                            workout_id=self.state["workout_id"],
                            slot_id=slot_id,
                            back=dict(self.state),
                        ),
                    )
                ]
            )
        if self.state.get("view", "main") != "main":
            if not any(is_home_link(b) for row in screen.rows for b in row):
                screen.rows.append([home_link()])
            entities = [b for row in screen.rows for b in row if b.entity]
            if entities:
                controls = {
                    b.display_text for row in screen.rows for b in row if not b.entity
                }
                for entity in entities:
                    if entity.text == "На главную" or entity.text in controls:
                        entity.text = f"Открыть: {entity.text}"
        return screen

    def finalize(self, screen):
        return finalize(screen, self.state)

    async def execute(self, action=None, payload=None, text=None):
        data = payload or {}
        if action == "summary_home":
            self.state = {"view": "main"}
            return "start"
        if self.state.get("view") == "preview" and self.state.get("values"):
            # В 0.7.14 открытый предпросмотр хранился только в dialog.
            draft = await self.editor.active()
            if draft and str(draft["id"]) == self.state.get("editor_id"):
                if not draft["return_state"].get("pending_preview"):
                    await self.editor.remember_preview(
                        draft["id"], self.state["values"]
                    )
            self.state.pop("values")
        if not (action == "navigate" and data.get("_navigation") == "text_page"):
            self.state = clear_notices(self.state)
            data = clear_notices(data)
        if (
            text is not None
            and text not in KNOWN_COMMANDS
            and self.state.get("view") == "editor"
        ):
            return await self.append_value(self.state["id"], text, self.state)
        reported = await self.reports.execute(action, data, text)
        if reported is not None:
            return reported
        handled = await self.work.execute(action, data, text)
        if handled is not None:
            return handled
        await self.check_context(data)
        shared = await self.sharing.execute(action, data)
        if shared is not None:
            return shared
        if text is not None:
            if text == "/start":
                self.state = {"view": "main"}
                return "start"
            menu = menu_action(text)
            roots = {
                "Мои программы": "programs",
                "Мои упражнения": "exercises",
                "Настройки": "settings",
            }
            if text == "/train":
                action = "train"
            elif self.state.get("view") == "input":
                return await self.input(text)
            elif menu in roots:
                self.state = {"view": roots[menu]}
                return "catalog.open"
            elif menu == "Начать тренировку":
                action = "train"
            elif self.state.get("view") == "add":
                return await self.add_by_name(text)
            elif self.state.get("view") in ("programs", "exercises"):
                self.state.pop("exact", None)
                self.state.update(query=text.strip(), page=0)
                return "catalog.search"
            else:
                self.state = {"view": "unavailable"}
                return "not_available"
        if action == "program_export_send":
            from gymbot.catalog.plan_snapshot import snapshot as plan_snapshot
            from gymbot.catalog.program_export import file_snapshot
            from gymbot.reports.export_data import pending

            if self.state.get("view") != "program_export":
                raise CatalogError("Откройте выгрузку из карточки программы.")
            program_id = self.state["program_id"]
            plan = await plan_snapshot(self.repo, program_id)
            snapshot = file_snapshot(plan, program_id, data["format"])
            if await pending(self.connection, self.owner["id"], snapshot):
                self.state["_notice"] = "Такой файл уже в очереди. Дождитесь доставки."
                return "catalog.program_export_pending"
            self.program_export_job = snapshot
            self.state["_notice"] = "Файл программы поставлен в очередь."
            return "catalog.program_export"
        if action == "delete_account_confirm":
            self.erase_requested = True
            return "account.deleted"
        if action == "navigate":
            if is_training_preview(self.state) and data.get("target", {}).get(
                "view"
            ) not in {"main", "programs", "program"}:
                # На доставленной до обновления клавиатуре ещё есть кнопки редактора.
                raise CatalogError("Для редактирования откройте «Мои программы».")
            if (
                self.state.get("view") == "editor_busy"
                and not self.state.get("proposed_add")
                and self.state.get("pending_add")
                and data.get("_navigation") == "back"
            ):
                await self.editor.remember_selection(self.state["editor_id"], None)
            self.state = dict(data.get("target", data))
        elif action == "train":
            plans, _, _ = await self.repo.listing(program, page=0)
            self.state = (
                {"view": "programs", "train_picker": True}
                if plans
                else {"view": "empty"}
            )
            return "catalog.open" if plans else "empty_plan"
        elif action == "start_program":
            await self.repo.get(program, data["program_id"])
            self.state = {"view": "unavailable"}
        elif action == "replace_selection":
            if self.state.get("view") != "editor_busy" or not self.state.get(
                "proposed_add"
            ):
                raise CatalogError("Откройте актуальный выбор упражнения.")
            selection = self.state.pop("proposed_add")
            await self.editor.remember_selection(self.state["editor_id"], selection)
            self.state["pending_add"] = selection
        elif action == "open_editor":
            await self.open_editor(data)
        elif action in (
            "add",
            "repeat",
            "pop",
            "save",
            "save_confirmed",
            "cancel_editor",
            "set_copy",
            "set_delete",
            "append_preview",
            "discard_preview",
            "continue_selection",
        ):
            draft = await self.editor.get(data["editor_id"])
            if action == "add":
                await self.editor.append(draft["id"], [data["value"]])
            elif action == "repeat":
                if not draft["items"]:
                    raise CatalogError("Пока нечего повторить.")
                await self.editor.append(draft["id"], [draft["items"][-1]["raw"]])
            elif action == "pop":
                await self.editor.operation(draft["id"], "delete", len(draft["items"]))
            elif action in ("save", "save_confirmed"):
                self.state = await self.editor.save(
                    draft["id"], confirmation=data.get("confirmation")
                )
                await self.open_selection(draft["return_state"].get("pending_add"))
                return "editor.saved"
            elif action == "continue_selection":
                selection = draft["return_state"].get("pending_add")
                if (
                    not selection
                    or draft["return_state"].get("pending_preview")
                    or await self.editor.changed(draft)
                ):
                    raise CatalogError(
                        "Сначала завершите изменения текущего черновика."
                    )
                self.state = await self.editor.cancel(draft["id"])
                await self.open_selection(selection)
                return "catalog.changed"
            elif action == "cancel_editor":
                back = await self.editor.cancel(draft["id"])
                self.state = data.get("after_cancel", back)
                await self.open_selection(draft["return_state"].get("pending_add"))
                return "editor.cancelled"
            elif action in ("set_copy", "set_delete"):
                await self.editor.operation(
                    draft["id"], action.removeprefix("set_"), data["number"]
                )
            else:
                if self.state.get("view") != "preview" or self.state.get(
                    "editor_id"
                ) != str(draft["id"]):
                    raise CatalogError("Откройте предварительный список заново.")
                values = draft["return_state"].get("pending_preview")
                if not values:
                    raise CatalogError("Предварительный список уже закрыт.")
                if action == "append_preview":
                    await self.editor.append(draft["id"], values)
                await self.editor.remember_preview(draft["id"], None)
                if action == "discard_preview" and draft["return_state"].get(
                    "pending_add"
                ):
                    if not await self.editor.changed(draft):
                        await self.editor.cancel(draft["id"])
                        await self.open_selection(draft["return_state"]["pending_add"])
                        return "catalog.changed"
            current = await self.editor.get(draft["id"])
            self.state = {
                "view": "editor",
                "id": str(draft["id"]),
                "page": max(0, (len(current["items"]) - 1) // 8),
            }
        elif action == "skip_description":
            return await self.input("")
        elif action == "clear_description":
            return await self.input("")
        elif action == "delete_program":
            await self.repo.update_program(data["program_id"], deleted=True)
            self.state = self.state["back"].get("back", {"view": "programs"})
        elif action == "delete_slot":
            slot = await self.repo.get(plan_slot, data["slot_id"])
            await self.repo.delete_slot(slot["id"])
            self.state = self.state["back"]["back"]
        elif action == "move_slot":
            await self.repo.move_slot(data["slot_id"], data["target"])
        elif action == "archive":
            await self.repo.change_exercise(
                data["exercise_id"], archived=data["archived"]
            )
        elif action == "separate":
            copied = await self.repo.separate_exercise(
                data["exercise_id"], data.get("slot_id")
            )
            if data.get("slot_id"):
                self.state = {
                    "view": "slot",
                    "id": data["slot_id"],
                    "back": self.state["back"]["back"],
                }
            else:
                self.state = {
                    "view": "exercise",
                    "id": str(copied["id"]),
                    "back": {"view": "exercises"},
                }
        elif action == "copy_slot":
            await self.repo.copy_slot(data["slot_id"], data["target_id"])
            self.state = {
                "view": "program",
                "id": data["target_id"],
                "back": {"view": "programs"},
            }
        elif action == "rest":
            await self.change_rest(data["seconds"], data)
            self.state = self.state["back"]
        else:
            raise CatalogError("Действие недоступно. Откройте меню заново.")
        return "catalog.changed"

    async def add_by_name(self, text):
        name = validate_field(Field.EXERCISE, text)
        program_id = self.state["program_id"]
        entries, total, _ = await self.repo.listing(exercise, name, page=0, exact=True)
        if total == 0:
            self.state = {
                "view": "input",
                "kind": "exercise_description",
                "name": name,
                "choose_program": program_id,
                "back": dict(self.state),
            }
        else:
            picker = {
                "view": "exercises",
                "choose_program": program_id,
                "query": name,
                "exact": True,
                "back": dict(self.state),
            }
            if total > 1:
                self.state = picker
            else:
                await self.open_editor(
                    {
                        "program_id": program_id,
                        "exercise_id": str(entries[0]["id"]),
                        "return_state": picker,
                    }
                )
        return "catalog.input"

    async def open_editor(self, data):
        try:
            draft = await self.editor.open(
                data["program_id"],
                data["exercise_id"],
                data["return_state"],
                data.get("slot_id"),
            )
        except EditorConflict as error:
            if (
                error.view != "editor_busy"
                or data.get("slot_id")
                or not data["return_state"].get("choose_program")
            ):
                raise
            await self.defer_selection(error.editor_id, data, data["return_state"])
        else:
            self.state = {"view": "editor", "id": str(draft["id"])}

    async def defer_selection(self, identifier, selection, back):
        draft = await self.editor.get(identifier)
        previous = draft["return_state"].get("pending_add")
        self.state = {"view": "editor_busy", "editor_id": str(identifier), "back": back}
        fields = ("program_id", "exercise_id", "create_name", "description")
        if previous and any(previous.get(k) != selection.get(k) for k in fields):
            self.state.update(pending_add=previous, proposed_add=selection)
        else:
            await self.editor.remember_selection(identifier, selection)
            self.state["pending_add"] = selection

    async def open_selection(self, selection):
        if selection is None:
            return
        try:
            await self.repo.get(program, selection["program_id"])
            if "create_name" in selection:
                entry = await self.repo.create(
                    exercise, selection["create_name"], selection["description"]
                )
            else:
                entry = await self.repo.get(exercise, selection["exercise_id"])
            if entry["archived"]:
                raise CatalogError("Выбранное упражнение в архиве.")
            draft = await self.editor.open(
                selection["program_id"], entry["id"], selection["return_state"]
            )
        except CatalogError:
            # Завершение прежнего черновика сохраняется и при потере цели.
            self.state = {
                "view": "main",
                "_notice": "Выбранная программа или упражнение больше недоступны.",
            }
        else:
            self.state = {"view": "editor", "id": str(draft["id"])}

    async def change_rest(self, seconds, context):
        if seconds is not None and (
            not isinstance(seconds, int) or not 0 <= seconds <= 3600
        ):
            raise CatalogError("Отдых: целое число 0–3600 секунд.")
        await self.check_context(context)
        if context.get("slot_id"):
            slot = await self.repo.get(plan_slot, context["slot_id"])
            await self.connection.execute(
                plan_slot.update()
                .where(plan_slot.c.id == slot["id"])
                .values(rest=seconds)
            )
            await self.repo.bump(slot["program_id"])
        else:
            await self.connection.execute(
                account.update()
                .where(account.c.id == self.owner["id"])
                .values(rest_seconds=seconds)
            )
            self.owner = dict(self.owner, rest_seconds=seconds)

    @staticmethod
    def integer(text):
        if not text.isascii() or not text.isdigit() or len(text) > 9:
            raise CatalogError("Введите целый номер в допустимых границах.")
        return int(text)

    async def append_value(self, editor_id, text, back):
        await self.editor.append(editor_id, [text])
        draft = await self.editor.get(editor_id)
        self.state = dict(back, page=(len(draft["items"]) - 1) // 8, text_page=0)
        return "catalog.input"

    async def input(self, text):
        state = self.state
        await self.check_context(state)
        kind = state["kind"]
        if kind == "program_name":
            plan = await self.repo.create(program, text)
            self.state = {
                "view": "program",
                "id": str(plan["id"]),
                "back": state["back"],
            }
        elif kind == "program_rename":
            await self.repo.update_program(state["program_id"], name=text)
            self.state = state["back"]
        elif kind == "program_copy":
            copied = await self.repo.copy_program(state["program_id"], text)
            self.state = {
                "view": "program",
                "id": str(copied["id"]),
                "back": state["back"].get("back", {"view": "programs"}),
            }
        elif kind == "exercise_name":
            name = validate_field(Field.EXERCISE, text)
            self.state = {
                "view": "input",
                "kind": "exercise_description",
                "name": name,
                "choose_program": state.get("choose_program"),
                "back": state["back"],
            }
        elif kind == "exercise_description":
            if state.get("choose_program") and (active := await self.editor.pending()):
                selection = {
                    "program_id": state["choose_program"],
                    "create_name": state["name"],
                    "description": validate_field(Field.DESCRIPTION, text),
                    "return_state": state["back"],
                }
                await self.defer_selection(active["id"], selection, state)
                return "catalog.input"
            entry = await self.repo.create(exercise, state["name"], text)
            if state.get("choose_program"):
                draft = await self.editor.open(
                    state["choose_program"], entry["id"], state["back"]
                )
                self.state = {"view": "editor", "id": str(draft["id"])}
            else:
                self.state = {
                    "view": "exercise",
                    "id": str(entry["id"]),
                    "back": state["back"],
                }
        elif kind == "exercise_edit":
            await self.repo.change_exercise(
                state["exercise_id"], **{state["field"]: text}
            )
            self.state = state["back"]
        elif kind == "search":
            self.state = dict(state["back"], query=text.strip(), page=0)
            self.state.pop("exact", None)
        elif kind == "zone":
            zone = text.strip()
            try:
                ZoneInfo(zone)
            except (ZoneInfoNotFoundError, ValueError):
                raise CatalogError("Неизвестный часовой пояс IANA.") from None
            await self.connection.execute(
                account.update()
                .where(account.c.id == self.owner["id"])
                .values(zone=zone)
            )
            self.owner = dict(self.owner, zone=zone)
            self.state = state["back"]
        elif kind == "rest":
            await self.change_rest(self.integer(text), state)
            self.state = state["back"]
        elif kind == "slot_move":
            await self.repo.move_slot(state["slot_id"], self.integer(text))
            self.state = state["back"]
        elif kind == "set_custom":
            return await self.append_value(state["editor_id"], text, state["back"])
        elif kind == "set_list":
            values = await self.editor.preview(text)
            await self.editor.remember_preview(state["editor_id"], values)
            self.state = {
                "view": "preview",
                "editor_id": state["editor_id"],
                "back": state["back"],
            }
        elif kind == "set_number":
            draft = await self.editor.get(state["editor_id"])
            number = self.integer(text)
            if not 1 <= number <= len(draft["items"]):
                raise CatalogError("Укажите существующий номер подхода.")
            self.state = {
                "view": "set_actions",
                "number": number,
                "editor_id": state["editor_id"],
                "back": state["back"],
            }
        elif kind in ("set_replace", "set_before", "set_after", "set_move"):
            await self.editor.operation(
                state["editor_id"],
                kind.removeprefix("set_"),
                state["number"],
                value=text,
                target=self.integer(text) if kind == "set_move" else None,
            )
            self.state = state.get("done", state["back"])
        else:
            raise CatalogError("Ввод уже закрыт. Откройте нужное действие заново.")
        return "catalog.input"
