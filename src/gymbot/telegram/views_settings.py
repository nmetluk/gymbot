"""Представления каталога: settings."""

from gymbot.storage.schema import program
from gymbot.telegram.catalog_ui import Button, Screen, list_button, nav, prompt
from gymbot.telegram.messages import EMPTY_PLAN


async def rest_heading(views, state):
    if state.get("slot_id"):
        return await views.exercise_heading(state["slot_id"])
    return "Общий отдых"


async def render(self, state):
    view = state.get("view", "main")
    if view == "settings":
        return Screen(
            f"Настройки\nЧасовой пояс: {self.owner['zone']}\n"
            f"Общий отдых: {self.owner['rest_seconds']} с",
            [
                [prompt("Часовой пояс IANA", "zone", dict(state))],
                [nav("Общий отдых", {"view": "rest", "back": dict(state)})],
                [
                    nav(
                        "Удалить мои данные",
                        {"view": "erase_confirmation", "back": dict(state)},
                    )
                ],
                [nav("Назад", {"view": "main"})],
            ],
        )
    if view == "erase_confirmation":
        return Screen(
            "Удалить все ваши программы, факты, историю и заметки? "
            "Действие необратимо. Доставка и таймеры остановятся. "
            "Восстановление копии не вернёт удалённый профиль.",
            [
                [Button("Да, удалить все мои данные", "delete_account_confirm")],
                [nav("Назад", state["back"])],
            ],
        )
    if view == "rest":
        context = {
            key: value for key, value in state.items() if key not in ("view", "back")
        }
        rows = [
            [Button(label, "rest", dict(context, seconds=seconds))]
            for label, seconds in (
                ("Выключен", 0),
                ("60 с", 60),
                ("90 с", 90),
                ("120 с", 120),
            )
        ]
        if state.get("slot_id"):
            rows.insert(
                0, [Button("По умолчанию", "rest", dict(context, seconds=None))]
            )
        rows += [
            [prompt("Другое число секунд", "rest", state["back"], **context)],
            [nav("Назад", state["back"])],
        ]
        heading = await rest_heading(self, state)
        return Screen(
            f"{heading}\n\nВыберите длительность отдыха или выключите его.", rows
        )
    if view == "confirm":
        draft = (
            await self.editor.get(state["context"]["editor_id"])
            if state["context"].get("editor_id")
            else None
        )
        if state["operation"] == "delete_program":
            plan = await self.repo.get(program, state["context"]["program_id"])
            label = plan["name"]
            warning = "\nНесохранённые правки этой программы будут отменены."
        else:
            label = state["label"]
            warning = ""
        return Screen(
            f"Подтвердите действие: {label}" + warning,
            [
                [Button("Да, подтвердить", state["operation"], state["context"])],
                [nav("Нет, назад", state["back"])],
            ],
            draft,
        )
    if view == "input":
        prompts = {
            "program_name": "Введите название программы.",
            "program_rename": "Введите новое название программы.",
            "program_copy": "Введите название копии программы.",
            "exercise_name": "Введите название упражнения.",
            "exercise_description": "Введите описание упражнения или пропустите.",
            "exercise_edit": "Введите новое значение поля.",
            "search": "Введите номер или часть названия.",
            "zone": "Введите часовой пояс IANA, например Europe/Moscow.",
            "rest": "Введите целое число секунд 0–3600 (0 — выключен).",
            "slot_move": "Введите новый номер позиции.",
            "set_custom": (
                "Введите один подход целиком. Для нескольких строк "
                "используйте «Вставить список»."
            ),
            "set_list": (
                "Вставьте список: числа через пробел или один подход на строку."
            ),
            "set_number": "Введите номер подхода.",
            "set_replace": "Введите новое значение подхода.",
            "set_before": "Введите подход для вставки до.",
            "set_after": "Введите подход для вставки после.",
            "set_move": "Введите новый номер подхода.",
        }
        rows = [[nav("Назад", state["back"])]]
        if state["kind"] == "exercise_description":
            rows.insert(0, [Button("Пропустить", "skip_description")])
        if state["kind"] == "exercise_edit" and state["field"] == "description":
            rows.insert(0, [Button("Очистить описание", "clear_description")])
        draft = (
            await self.editor.get(state["editor_id"])
            if state.get("editor_id")
            else None
        )
        text = prompts[state["kind"]]
        if state["kind"] == "set_custom":
            rows.insert(0, [list_button(draft, state["back"])])
            if draft["return_state"].get("pending_preview"):
                text = (
                    "Введите один подход целиком или продолжите предварительный список."
                )
        if state["kind"] == "rest":
            heading = await rest_heading(self, state)
            text = heading + "\n\n" + text
        return Screen(text, rows, draft)
    if view == "empty":
        return Screen(
            EMPTY_PLAN,
            [
                [nav("Мои программы", {"view": "programs"})],
                [nav("Назад", {"view": "main"})],
            ],
        )
