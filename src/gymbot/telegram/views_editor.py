"""Представления каталога: editor."""

from gymbot.storage.schema import exercise, plan_slot, program
from gymbot.telegram.catalog_ui import (
    Button,
    Screen,
    nav,
    number_page,
    prompt,
)


async def render(self, state):
    view = state.get("view", "main")
    if view == "editor":
        draft = await self.editor.get(state["id"])
        entry = await self.repo.get(exercise, draft["exercise_id"])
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
            rows.append([Button("Повторить", "", disabled=True)])
        rows += [
            [
                prompt(
                    "Своё значение",
                    "set_custom",
                    dict(state),
                    editor_id=str(draft["id"]),
                ),
                prompt(
                    "Вставить список",
                    "set_list",
                    dict(state),
                    editor_id=str(draft["id"]),
                ),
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
        if values and await self.editor.changed(draft):
            rows.append([Button("Сохранить", "save", {"editor_id": str(draft["id"])})])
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
            f"{entry['name']}\nДобавлено {len(values)} подходов. "
            "Выберите значение для следующего или отправьте один подход текстом.\n"
        )
        text += "\n".join(f"{number}. {item['raw']}" for number, item in page)
        return Screen(text, rows, draft)
    if view in ("editor_busy", "editor_conflict"):
        draft = await self.editor.get(state["editor_id"])
        plan = await self.repo.get(program, draft["program_id"])
        entry = await self.repo.get(exercise, draft["exercise_id"])
        target = f"№{plan['number']}. {plan['name']} · {entry['name']}"
        if draft["slot_id"]:
            slot = await self.repo.get(plan_slot, draft["slot_id"])
            target += f" · позиция {slot['position']}"
        rows = []
        if view == "editor_busy":
            lines = ["Сначала завершите открытый черновик.", target]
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
                [
                    nav(
                        "Продолжить черновик",
                        {"view": "editor", "id": state["editor_id"]},
                    )
                ],
                [
                    nav(
                        "Отменить правки",
                        {
                            "view": "confirm",
                            "operation": "cancel_editor",
                            "label": "Отменить несохранённые правки?",
                            "context": {
                                "editor_id": state["editor_id"],
                                **(
                                    {"after_cancel": state["back"]}
                                    if view == "editor_busy"
                                    else {}
                                ),
                            },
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
        page, navigation = number_page(list(enumerate(state["values"], 1)), state)
        text = (
            f"Предварительный список: {len(state['values'])} подходов.\n"
            + "\n".join(f"{n}. {value}" for n, value in page)
        )
        return Screen(
            text,
            [
                [
                    Button(
                        f"Добавить {len(state['values'])}",
                        "append_preview",
                        {"editor_id": state["editor_id"]},
                    )
                ],
                [nav("Назад", state["back"])],
            ]
            + navigation,
            draft,
        )
