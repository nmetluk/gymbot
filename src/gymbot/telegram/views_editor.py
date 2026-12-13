"""Представления каталога: editor."""

from gymbot.catalog.repository import CatalogError
from gymbot.storage.schema import exercise, plan_slot, program
from gymbot.telegram.catalog_ui import (
    Button,
    Screen,
    format_exercise_heading,
    list_button,
    nav,
    number_page,
    prompt,
)


async def selection_heading(views, selection):
    try:
        if "create_name" in selection:
            plan = await views.repo.get(program, selection["program_id"])
            heading = format_exercise_heading(
                plan, {"name": selection["create_name"]}, None
            )
            if selection["description"]:
                heading += "\nОписание: " + selection["description"]
            return heading
        return await views.exercise_heading(None, selection)
    except CatalogError:
        return "Цель больше недоступна."


async def render(self, state):
    view = state.get("view", "main")
    if view == "editor":
        draft = await self.editor.get(state["id"])
        values = list(enumerate(draft["items"], 1))
        page, navigation = number_page(values, state)
        rows = [
            [
                Button(
                    str(value),
                    "add",
                    {"editor_id": str(draft["id"]), "value": str(value)},
                    True,
                )
                for value in (5, 8, 10, 12, 15)
            ]
        ]
        if values:
            rows += [
                [Button("Повторить", "repeat", {"editor_id": str(draft["id"])})],
                [Button("Убрать последний", "pop", {"editor_id": str(draft["id"])})],
            ]
        else:
            rows.append([Button("Повторить", "repeat", disabled=True)])
        pending = draft["return_state"].get("pending_preview")
        rows += [
            [
                prompt(
                    "Своё значение",
                    "set_custom",
                    dict(state),
                    editor_id=str(draft["id"]),
                ),
                list_button(draft, dict(state)),
            ],
            [
                prompt(
                    "Изменить подход",
                    "set_number",
                    dict(state),
                    editor_id=str(draft["id"]),
                )
            ],
        ]
        if not pending:
            if await self.editor.changed(draft):
                if values:
                    rows.append(
                        [Button("Сохранить", "save", {"editor_id": str(draft["id"])})]
                    )
            elif draft["return_state"].get("pending_add"):
                rows.append(
                    [
                        Button(
                            "Продолжить добавление",
                            "continue_selection",
                            {"editor_id": str(draft["id"])},
                        )
                    ]
                )
        rows += [
            [
                nav(
                    "Отменить правки",
                    {
                        "view": "confirm",
                        "operation": "cancel_editor",
                        "label": "Отменить несохранённые правки?",
                        "context": {"editor_id": str(draft["id"])},
                        "back": dict(state),
                    },
                )
            ],
            [nav("Назад", self.editor.return_to(draft))],
        ] + navigation
        text = (
            f"Добавлено {len(values)} подходов. "
            "Выберите значение для следующего или отправьте один подход текстом.\n"
        )
        if pending:
            text += f"Есть предварительный список ({len(pending)}).\n"
        text += "\n".join(f"{number}. {item['raw']}" for number, item in page)
        return Screen(text, rows, draft)
    if view in ("editor_busy", "editor_conflict"):
        draft = await self.editor.get(state["editor_id"])
        plan = await self.repo.get(program, draft["program_id"])
        entry = await self.repo.get(exercise, draft["exercise_id"])
        slot = (
            await self.repo.get(plan_slot, draft["slot_id"])
            if draft["slot_id"]
            else None
        )
        target = format_exercise_heading(plan, entry, slot)
        rows = []
        resume = nav(
            "Продолжить черновик", {"view": "editor", "id": state["editor_id"]}
        )
        cancel_context = {"editor_id": state["editor_id"]}
        if view == "editor_busy":
            lines = ["Сначала завершите открытый черновик.", target]
            cancel_context["after_cancel"] = state["back"]
            if selection := state.get("pending_add"):
                lines.extend(
                    [
                        "Затем откроется набор подходов:",
                        await selection_heading(self, selection),
                    ]
                )
            if proposed := state.get("proposed_add"):
                lines.extend(
                    [
                        "Сохранён предыдущий выбор. Заменить его новым?",
                        await selection_heading(self, proposed),
                    ]
                )
                rows.append(
                    [
                        Button(
                            "Заменить отложенный выбор",
                            "replace_selection",
                            {"editor_id": state["editor_id"]},
                        )
                    ]
                )
        else:
            lines = ["Сравните изменения перед подтверждением.", target]
            current = []
            if draft["slot_id"]:
                current = await self.editor.saved_items(draft["slot_id"])
                lines.append("Сейчас в позиции:")
                lines.extend(f"{n}. {v['raw']}" for n, v in enumerate(current, 1))
            lines.append("Ваши подходы:")
            lines.extend(f"{n}. {v['raw']}" for n, v in enumerate(draft["items"], 1))
            if not draft["slot_id"] or slot["exercise_id"] == entry["id"]:
                rows.append(
                    [
                        Button(
                            "Заменить подходы в этой позиции"
                            if draft["slot_id"]
                            else "Подтвердить добавление позиции",
                            "save_confirmed",
                            {
                                "editor_id": state["editor_id"],
                                "confirmation": self.editor.confirmation(
                                    plan, entry, current
                                ),
                            },
                        )
                    ]
                )
        rows.extend(
            [
                [resume],
                [
                    nav(
                        "Отменить правки",
                        {
                            "view": "confirm",
                            "operation": "cancel_editor",
                            "label": "Отменить несохранённые правки?",
                            "context": cancel_context,
                            "back": dict(state),
                        },
                    )
                ],
                [nav("Назад", state["back"])],
            ]
        )
        return Screen("\n".join(lines), rows, draft)
    if view == "set_actions":
        draft = await self.editor.get(state["editor_id"])
        context = {"editor_id": state["editor_id"], "number": state["number"]}
        rows = [
            [
                prompt(
                    label,
                    "set_" + operation,
                    dict(state),
                    done=state["back"],
                    **context,
                )
            ]
            for label, operation in (
                ("Заменить", "replace"),
                ("Вставить до", "before"),
                ("Вставить после", "after"),
                ("Переместить", "move"),
            )
        ]
        rows += [
            [
                Button("Копировать", "set_copy", context),
                Button("Удалить", "set_delete", context),
            ],
            [nav("Назад", state["back"])],
        ]
        return Screen(
            f"Подход №{state['number']}: {draft['items'][state['number'] - 1]['raw']}",
            rows,
            draft,
        )
    if view == "preview":
        draft = await self.editor.get(state["editor_id"])
        values = draft["return_state"].get("pending_preview") or state.get("values", [])
        page, navigation = number_page(list(enumerate(values, 1)), state)
        text = f"Предварительный список: {len(values)} подходов.\n" + "\n".join(
            f"{n}. {value}" for n, value in page
        )
        return Screen(
            text,
            [
                [
                    Button(
                        f"Добавить {len(values)}",
                        "append_preview",
                        {"editor_id": state["editor_id"]},
                    )
                ],
                [
                    Button(
                        "Отказаться от списка",
                        "discard_preview",
                        {"editor_id": state["editor_id"]},
                    )
                ],
                [nav("Назад", state["back"])],
            ]
            + navigation,
            draft,
        )
