"""Представления каталога: editor."""

from gymbot.storage.schema import exercise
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
            [Button("Сохранить", "save", {"editor_id": str(draft["id"])})],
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
