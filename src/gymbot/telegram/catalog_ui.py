"""Представления каталога. Текст отправляется без parse_mode, данные не исполняются."""

from dataclasses import dataclass, field

from gymbot.storage.schema import exercise, plan_slot, program
from gymbot.telegram.button_labels import button_label
from gymbot.telegram.messages import NOT_READY


@dataclass
class Button:
    text: str
    action: str
    payload: dict = field(default_factory=dict)
    relaxed: bool = False
    disabled: bool = False
    entity: bool = False
    url: str | None = None

    @property
    def display_text(self):
        return (
            self.text
            if self.entity
            else button_label(self.text, self.action, self.payload)
        )


@dataclass
class Screen:
    text: str
    rows: list[list[Button]]
    editor: object = None
    share_id: object = None


def nav(label, state):
    semantic = {
        "Назад": "back",
        "Нет, назад": "back",
        "←": "page",
        "→": "page",
        "Текст ←": "text_page",
        "Далее": "text_page",
        "Назад по тексту": "text_page",
        "Позиции ←": "page",
        "Позиции →": "page",
        "Подходы ←": "page",
        "Подходы →": "page",
        "Назад по периоду": "page",
        "Вперёд": "page",
        "Сейчас": "filter",
        "Неделя": "filter",
        "Месяц": "filter",
        "Год": "filter",
        "Текст →": "text_page",
        "Поиск": "search_prompt",
        "Архив": "filter",
        "Действующие": "filter",
        "Продолжить черновик": "resume",
        "Отменить правки": "cancel_prompt",
    }.get(label, "open")
    return Button(label, "navigate", {"target": state, "_navigation": semantic})


def entity_link(label, target):
    return Button(
        label, "navigate", {"target": target, "_navigation": "open"}, entity=True
    )


def is_training_preview(state):
    return state.get("view") == "program" and state.get("back", {}).get(
        "train_picker", False
    )


def home_link():
    return Button(
        "На главную", "navigate", {"target": {"view": "main"}, "_navigation": "home"}
    )


def is_home_link(button):
    return (
        button.action == "navigate"
        and button.payload.get("target") == {"view": "main"}
        and button.payload.get("_navigation") == "home"
    )


def prompt(label, kind, back, **context):
    return nav(label, {"view": "input", "kind": kind, "back": back, **context})


def list_button(draft, back):
    identifier = str(draft["id"])
    if draft["return_state"].get("pending_preview"):
        return nav(
            "Продолжить список",
            {"view": "preview", "editor_id": identifier, "back": back},
        )
    return prompt("Вставить список", "set_list", back, editor_id=identifier)


def number_page(values, state):
    page = max(0, min(int(state.get("page", 0)), max(0, (len(values) - 1) // 8)))
    state["page"] = page
    rows = []
    if page:
        rows.append(nav("←", dict(state, page=page - 1)))
    if (page + 1) * 8 < len(values):
        rows.append(nav("→", dict(state, page=page + 1)))
    return values[page * 8 : page * 8 + 8], [rows] if rows else []


def page_links(state, total):
    row = []
    if state["page"]:
        row.append(nav("←", dict(state, page=state["page"] - 1)))
    if (state["page"] + 1) * 8 < total:
        row.append(nav("→", dict(state, page=state["page"] + 1)))
    return [row] if row else []


def format_exercise_heading(plan, entry, slot):
    label = f"Упражнение №{slot['position']}" if slot else "Новая позиция"
    return f"Программа: {plan['name']}\n{label}: {entry['name']}"


class Views:
    def __init__(self, repository, editor, owner):
        self.repo, self.editor, self.owner = repository, editor, owner

    async def exercise_heading(self, slot_id, context=None):
        slot = await self.repo.get(plan_slot, slot_id) if slot_id else None
        source = context if context is not None else slot
        plan = await self.repo.get(program, source["program_id"])
        entry = await self.repo.get(exercise, source["exercise_id"])
        return format_exercise_heading(plan, entry, slot)

    async def render(self, state):
        from gymbot.telegram import (
            views_editor,
            views_exercises,
            views_lists,
            views_main,
            views_plans,
            views_settings,
        )

        modules = {
            "main": views_main,
            "programs": views_lists,
            "exercises": views_lists,
            "program": views_plans,
            "program_export": views_plans,
            "add": views_plans,
            "slot": views_plans,
            "exercise": views_exercises,
            "shared": views_exercises,
            "editor": views_editor,
            "editor_busy": views_editor,
            "editor_conflict": views_editor,
            "exercise_slots": views_exercises,
            "set_actions": views_editor,
            "preview": views_editor,
        }
        view = state.get("view", "main")
        result = await modules.get(view, views_settings).render(self, state)
        if result is None:
            return Screen(NOT_READY, [[nav("Назад", {"view": "main"})]])
        if result.editor and view not in ("editor_busy", "editor_conflict"):
            title = await self.exercise_heading(result.editor["slot_id"], result.editor)
            result.text = title + "\n\n" + result.text
        return result
