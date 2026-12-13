"""Представления каталога: exercises."""

from gymbot.storage.schema import exercise
from gymbot.telegram.catalog_ui import Button, Screen, nav, page_links, prompt


async def render(self, state):
    view = state.get("view", "main")
    if view == "exercise_slots":
        entry = await self.repo.get(exercise, state["id"])
        positions, total, state["page"] = await self.repo.exercise_positions(
            entry["id"], state.get("page", 0)
        )
        rows = [
            [
                nav(
                    f"№{slot['number']} · позиция {slot['position']} · {slot['name']}",
                    {"view": "slot", "id": str(slot["id"]), "back": dict(state)},
                )
            ]
            for slot in positions
        ]
        rows.extend(page_links(state, total))
        rows.append([nav("Назад", state["back"])])
        return Screen(
            f"{entry['name']} · Выберите позицию программы. Найдено: {total}.", rows
        )
    if view == "exercise":
        entry = await self.repo.get(exercise, state["id"])
        rows = [
            [
                nav(
                    "Название",
                    {
                        "view": "shared",
                        "field": "name",
                        "id": str(entry["id"]),
                        "back": dict(state),
                    },
                ),
                nav(
                    "Описание",
                    {
                        "view": "shared",
                        "field": "description",
                        "id": str(entry["id"]),
                        "back": dict(state),
                    },
                ),
            ],
            [
                Button(
                    "Вернуть из архива" if entry["archived"] else "В архив",
                    "archive",
                    {
                        "exercise_id": str(entry["id"]),
                        "expected_exercise": entry["version"],
                        "archived": not entry["archived"],
                    },
                )
            ],
            [
                Button(
                    "Создать отдельную копию",
                    "separate",
                    {"exercise_id": str(entry["id"])},
                )
            ],
            [nav("Назад", state.get("back", {"view": "exercises"}))],
        ]
        count = await self.repo.affected_count(entry["id"])
        if count:
            rows.insert(
                0,
                [
                    nav(
                        "Редактировать подходы",
                        {
                            "view": "exercise_slots",
                            "id": state["id"],
                            "back": dict(state),
                        },
                    )
                ],
            )
        return Screen(
            f"№{entry['number']}. {entry['name']}\n{entry['description']}\n"
            f"Программ: {count}",
            rows,
        )
    if view == "shared":
        entry = await self.repo.get(exercise, state["id"])
        context = {
            "exercise_id": str(entry["id"]),
            "expected_exercise": entry["version"],
            "field": state["field"],
        }
        rows = [
            [
                prompt(
                    "Изменить во всех планах",
                    "exercise_edit",
                    state["back"],
                    **context,
                )
            ],
            [
                Button(
                    "Создать отдельную копию",
                    "separate",
                    dict(context, slot_id=state.get("slot_id")),
                )
            ],
            [nav("Назад", state["back"])],
        ]
        count = await self.repo.affected_count(entry["id"])
        return Screen(
            f"Изменение общей записи затронет {count} программ. Выберите действие.",
            rows,
        )
