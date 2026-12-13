"""Представления каталога: lists."""

from gymbot.storage.schema import exercise, program
from gymbot.telegram.catalog_ui import (
    Button,
    Screen,
    entity_link,
    nav,
    page_links,
    prompt,
)


async def render(self, state):
    view = state.get("view", "main")
    if view in ("programs", "exercises"):
        table = program if view == "programs" else exercise
        page, total, state["page"] = await self.repo.listing(
            table,
            state.get("query", ""),
            state.get("archived", False),
            page=state.get("page", 0),
            exact=state.get("exact", False),
        )
        navigation = page_links(state, total)
        title = "Мои программы" if table is program else "Мои упражнения"
        lines = [f"{title}. Найдено: {total}. Страница {state['page'] + 1}"]
        rows = []
        for entry in page:
            label = (
                f"{entry['name']} · {entry['slot_count']} упр."
                if table is program
                else entry["name"]
            )
            if table is program:
                target = {
                    "view": "program",
                    "id": str(entry["id"]),
                    "back": dict(state),
                }
                button = (
                    Button(
                        label,
                        "copy_slot",
                        {
                            "slot_id": state["copy_slot"],
                            "target_id": str(entry["id"]),
                        },
                    )
                    if state.get("copy_slot")
                    else nav(label, target)
                )
            elif state.get("choose_program"):
                button = Button(
                    label,
                    "open_editor",
                    {
                        "program_id": state["choose_program"],
                        "exercise_id": str(entry["id"]),
                        "return_state": dict(state),
                    },
                    entity=True,
                )
            else:
                button = entity_link(
                    label,
                    {
                        "view": "exercise",
                        "id": str(entry["id"]),
                        "back": dict(state),
                    },
                )
            lines.append(label)
            rows.append([button])
        rows += navigation
        if not state.get("copy_slot") and not state.get("train_picker"):
            rows.append(
                [
                    prompt(
                        "Создать",
                        "program_name" if table is program else "exercise_name",
                        dict(state),
                        choose_program=state.get("choose_program"),
                    )
                ]
            )
        rows.append([prompt("Поиск", "search", dict(state))])
        if table is exercise and not state.get("choose_program"):
            rows.append(
                [
                    nav(
                        "Архив" if not state.get("archived") else "Действующие",
                        dict(state, archived=not state.get("archived"), page=0),
                    )
                ]
            )
        rows.append([nav("Назад", state.get("back", {"view": "main"}))])
        return Screen("\n".join(lines), rows)
