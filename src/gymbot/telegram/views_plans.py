"""Представления каталога: plans."""

from gymbot.storage.schema import exercise, plan_slot, program
from gymbot.telegram.catalog_ui import (
    Button,
    Screen,
    format_exercise_heading,
    nav,
    page_links,
    prompt,
)


def slot_label(slot):
    values = slot["set_values"]
    count = len(values)
    word = "подходов"
    if not 11 <= count % 100 <= 14:
        if count % 10 == 1:
            word = "подход"
        elif 2 <= count % 10 <= 4:
            word = "подхода"
    summary = f"{count} {word}"
    if values:
        summary += ": " + ", ".join(values)
    return f"{slot['position']}. {slot['name']} ({summary})"


async def render(self, state):
    view = state.get("view", "main")
    if view == "program":
        plan = await self.repo.get(program, state["id"])
        page, total, state["page"] = await self.repo.page_slots(
            plan["id"], state.get("page", 0)
        )
        navigation = page_links(state, total)
        lines = [
            f"№{plan['number']}. {plan['name']}",
            f"Упражнений: {total}. Версия {plan['version']}",
        ]
        rows = []
        for slot in page:
            label = slot_label(slot)
            lines.append(label)
            rows.append(
                [
                    nav(
                        label,
                        {
                            "view": "slot",
                            "id": str(slot["id"]),
                            "back": dict(state),
                        },
                    )
                ]
            )
        context = {
            "program_id": str(plan["id"]),
            "expected_program": plan["version"],
        }
        rows += navigation + [
            [
                nav(
                    "Добавить упражнение",
                    {
                        "view": "add",
                        "program_id": str(plan["id"]),
                        "back": dict(state),
                    },
                )
            ]
        ]
        rows += [
            [Button("Начать тренировку", "start_program", context)],
            [
                prompt("Переименовать", "program_rename", dict(state), **context),
                prompt("Копировать программу", "program_copy", dict(state), **context),
            ],
            [
                nav(
                    "Удалить программу",
                    {
                        "view": "confirm",
                        "operation": "delete_program",
                        "context": context,
                        "label": f"№{plan['number']}. {plan['name']}",
                        "back": dict(state),
                    },
                )
            ],
            [nav("Назад", state.get("back", {"view": "programs"}))],
        ]
        draft = await self.editor.pending()
        if draft and draft["program_id"] == plan["id"]:
            rows.insert(
                0,
                [
                    nav(
                        "Продолжить черновик",
                        {"view": "editor", "id": str(draft["id"])},
                    )
                ],
            )
        return Screen("\n".join(lines), rows)
    if view == "add":
        return Screen(
            "Добавить упражнение. Введите название или выберите действие ниже.",
            [
                [
                    prompt(
                        "Создать новое",
                        "exercise_name",
                        state["back"],
                        choose_program=state["program_id"],
                    )
                ],
                [
                    nav(
                        "Выбрать из моих упражнений",
                        {
                            "view": "exercises",
                            "choose_program": state["program_id"],
                            "back": state["back"],
                        },
                    )
                ],
                [nav("Назад", state["back"])],
            ],
        )
    if view == "slot":
        slot = await self.repo.get(plan_slot, state["id"])
        entry = await self.repo.get(exercise, slot["exercise_id"])
        plan = await self.repo.get(program, slot["program_id"])
        page, total, state["page"] = await self.repo.page_sets(
            slot["id"], state.get("page", 0)
        )
        navigation = page_links(state, total)
        lines = [format_exercise_heading(plan, entry, slot)]
        if entry["description"]:
            lines.append(entry["description"])
        rest = "По умолчанию" if slot["rest"] is None else f"{slot['rest']} с"
        lines += [f"Отдых: {rest}"] + [
            f"{item['position']}. {item['raw']}" for item in page
        ]
        context = {
            "slot_id": str(slot["id"]),
            "program_id": str(plan["id"]),
            "expected_program": plan["version"],
        }
        rows = navigation + [
            [
                Button(
                    "Редактировать подходы",
                    "open_editor",
                    {
                        "program_id": str(plan["id"]),
                        "exercise_id": str(entry["id"]),
                        "slot_id": str(slot["id"]),
                        "return_state": dict(state),
                    },
                )
            ],
            [
                nav(
                    f"Отдых упражнения №{slot['position']}",
                    {"view": "rest", "back": dict(state), **context},
                )
            ],
            [
                nav(
                    "Название",
                    {
                        "view": "shared",
                        "field": "name",
                        "id": str(entry["id"]),
                        "slot_id": str(slot["id"]),
                        "back": dict(state),
                    },
                ),
                nav(
                    "Описание",
                    {
                        "view": "shared",
                        "field": "description",
                        "id": str(entry["id"]),
                        "slot_id": str(slot["id"]),
                        "back": dict(state),
                    },
                ),
            ],
            [
                nav(
                    "Копировать в программу",
                    {
                        "view": "programs",
                        "copy_slot": str(slot["id"]),
                        "back": dict(state),
                    },
                )
            ],
            [prompt("Переместить по номеру", "slot_move", dict(state), **context)],
            [
                nav(
                    "Удалить позицию",
                    {
                        "view": "confirm",
                        "operation": "delete_slot",
                        "label": f"{slot['position']}. {entry['name']}",
                        "context": context,
                        "back": dict(state),
                    },
                )
            ],
        ]
        arrows = []
        if slot["position"] > 1:
            arrows.append(
                Button("Вверх", "move_slot", dict(context, target=slot["position"] - 1))
            )
        if slot["position"] < await self.repo.count_slots(plan["id"]):
            arrows.append(
                Button("Вниз", "move_slot", dict(context, target=slot["position"] + 1))
            )
        if arrows:
            rows.append(arrows)
        rows.append([nav("Назад", state["back"])])
        return Screen("\n".join(lines), rows)
