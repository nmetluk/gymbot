"""Представления каталога: exercises."""

from gymbot.storage.schema import exercise
from gymbot.telegram.catalog_ui import Button, Screen, nav, prompt


async def render(self, state):
    view = state.get("view", "main")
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
        return Screen(
            f"№{entry['number']}. {entry['name']}\n{entry['description']}\n"
            f"Программ: {await self.repo.affected_count(entry['id'])}",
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
