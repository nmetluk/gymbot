"""Документ с сохранённым планом владельца."""

import json

from gymbot.catalog.repository import CatalogError
from gymbot.reports.export_data import MAX_ROWS, MAX_SNAPSHOT_BYTES
from gymbot.storage.schema import program
from gymbot.telegram.catalog_ui import Button, Screen, nav


async def screen(repo, state):
    plan = await repo.get(program, state["program_id"])
    return Screen(
        f"Выгрузить программу «{plan['name']}»\n"
        "Выберите формат. В файл войдут упражнения, описания, отдых и подходы "
        "из сохранённой программы на момент запроса.",
        [
            [
                Button("CSV", "program_export_send", {"format": "csv"}),
                Button("Excel (XLSX)", "program_export_send", {"format": "xlsx"}),
            ],
            [nav("Назад", state["back"])],
        ],
    )


def plan_rows(plan):
    title = [plan["program"]["name"], plan["program"]["version"]]
    if not plan["slots"]:
        yield [*title, None, None, None, None, None, None]
    exercises = {e["key"]: e for e in plan["exercises"]}
    for slot in plan["slots"]:
        exercise = exercises[slot["exercise"]]
        rest = slot["rest"]
        rest_text = (
            "По умолчанию" if rest is None else "Выключен" if rest == 0 else f"{rest} с"
        )
        prefix = [
            *title,
            slot["position"],
            exercise["name"],
            exercise["description"],
            rest_text,
        ]
        if not slot["sets"]:
            yield [*prefix, None, None]
        for position, raw in enumerate(slot["sets"], 1):
            yield [*prefix, position, raw]


def file_snapshot(plan, program_id, fmt):
    if fmt not in {"csv", "xlsx"}:
        raise CatalogError("Выберите формат CSV или Excel.")
    rows = []
    size = 1024
    for row in plan_rows(plan):
        if len(rows) >= MAX_ROWS:
            raise CatalogError("Выгрузка превышает 10 000 строк. Файл не создан.")
        if fmt == "xlsx" and any(
            isinstance(v, str) and len(v.encode("utf-16-le")) > 2 * 32767 for v in row
        ):
            raise CatalogError("Значение длиннее ячейки Excel. Выберите CSV.")
        size += len(json.dumps(row, ensure_ascii=False).encode()) + 2
        if size > MAX_SNAPSHOT_BYTES:
            raise CatalogError(
                "Объём текста программы превышает лимит выгрузки. Файл не создан."
            )
        rows.append(row)
    return {
        "document_type": "program",
        "program_id": str(program_id),
        "format": fmt,
        "rows": rows,
        "count": len(rows),
    }
