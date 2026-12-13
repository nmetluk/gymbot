"""Русские отчёты без усечения фактов; разбиение выполняет экран диалога."""

from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from gymbot.reports.metrics import duration, measure, number, totals
from gymbot.telegram.text_pages import pages, units

STATUS = {"active": "Идёт", "completed": "Завершена", "interrupted": "Прервана"}
SET_STATUS = {"done": "Выполнен", "skipped": "Пропуск", "waiting": "Ожидает"}


def date(value, zone, precise=False):
    return value.astimezone(ZoneInfo(zone)).strftime(
        "%d.%m.%Y %H:%M:%S" if precise else "%d.%m.%Y %H:%M"
    )


def achievement_text(item):
    if item["kind"] == "weight":
        value = f"Вес: {number(item['previous'])} → {number(item['value'])} кг"
    elif item["kind"] == "volume":
        value = (
            f"Объём: {number(item['previous'])} → {number(item['value'])} кг. "
            f"Подходов с весом: {item['weighted_sets']}"
        )
    else:
        value = (
            f"Повторы с {number(item['weight'])} кг: "
            f"{number(item['previous'])} → {number(item['value'])}"
        )
    return item["name"] + ". " + value


def interval_text(values):
    if not values:
        return "нет данных"
    mean = (sum(values) / len(values)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return f"{duration(mean)} по {len(values)} интервалам"


async def summary(repo, work, congratulate=False):
    _, slots, items = await repo.data(work)
    data = totals(work, slots, items)
    if data["negative_intervals"]:
        repo.work.report_diagnostics[work["id"]] = data["negative_intervals"]
    heading = (
        "Тренировка прервана"
        if work["status"] == "interrupted"
        else "Тренировка идёт"
        if work["status"] == "active"
        else "Нет выполненных подходов"
        if not data["done"]
        else "Тренировка завершена с пропусками"
        if data["skipped"]
        else "Тренировка завершена"
    )
    if (
        congratulate
        and work["status"] == "completed"
        and data["done"]
        and not data["skipped"]
    ):
        heading = "Поздравляем! " + heading
    elapsed = (
        duration(data["duration_s"]) if data["duration_s"] is not None else "ещё идёт"
    )
    lines = [
        heading,
        f"Тренировка: {work['program_name']}",
        (
            f"Старт: {date(work['started_at'], repo.owner['zone'])} "
            f"({repo.owner['zone']})."
        ),
        (f"Длительность: {elapsed}."),
        (
            f"Упражнений: {data['completed_slots']} "
            f"из {data['slots']} полностью выполнены."
        ),
        (
            f"Выполнено: {data['done']}. Пропущено: "
            f"{data['skipped']}. Осталось: {data['waiting']}."
        ),
        (
            f"По плану: {data['planned_done']} из "
            f"{data['planned_total']}. Дополнительных "
            f"выполнено: {data['extra_done']}."
        ),
        (
            f"Учтено {number(data['repetitions'])} "
            f"повторений в {data['recognized_sets']} "
            f"из {data['done']} подходов."
        ),
        (
            f"Объём с весом: {measure(data['volume_kg'], ' кг')} "
            f"в {data['weighted_sets']} из {data['done']} "
            f"подходов."
        ),
        "Средние интервалы между отметками:",
        "В одном упражнении — " + interval_text(data["within_intervals_s"]),
        "При смене упражнения — " + interval_text(data["between_intervals_s"]),
    ]
    blocks = {4: "📊 Выполнение", 7: "🏋️ Нагрузка", 9: "⏱ Интервалы"}
    if data["negative_intervals"]:
        lines.append(
            f"Отрицательных интервалов исключено: {data['negative_intervals']}."
        )
    notes = {n["scope"]: n for n in await repo.notes(work) if n["text"] is not None}
    if "workout" in notes:
        blocks[len(lines)] = "📝 Заметка"
        lines.append("Заметка к тренировке: " + notes["workout"]["text"])
    if slots:
        blocks[len(lines)] = "📋 Упражнения и подходы"
    for slot in slots:
        lines.extend(
            [
                f"{slot['position']}. {slot['name']}"
                + (" — Дополнительное упражнение" if slot["origin"] == "extra" else ""),
                slot["description"],
            ]
        )
        slot_items = [i for i in items if i["slot_id"] == slot["id"]]
        slot_data = totals(work, [slot], slot_items)
        lines.append(
            f"Повторений: {number(slot_data['repetitions'])} "
            f"в {slot_data['recognized_sets']} из "
            f"{slot_data['done']} подходов; объём "
            f"{measure(slot_data['volume_kg'], ' кг')}. "
            f"С весом: {slot_data['weighted_sets']} из {slot_data['done']}."
        )
        for item in slot_items:
            lines.append(
                (
                    f"  {item['position']}. План: {item['plan_raw']}; "
                    f"факт: {item['actual_raw'] or '—'} — "
                    f"{SET_STATUS[item['status']]}"
                )
                + (" (Дополнительный)" if item["origin"] == "extra" else "")
                + f". Версия {item['revision']}."
            )
        if str(slot["id"]) in notes:
            lines.append("Заметка к упражнению: " + notes[str(slot["id"])]["text"])
    achievements = (await repo.achievements()).get(work["id"], [])
    if achievements:
        blocks[len(lines)] = "🏅 Рекорды"
        lines.append(f"Новые личные рекорды: {len(achievements)}")
        lines.extend(achievement_text(a) for a in achievements)
    if congratulate:
        return automatic_message(lines, blocks)
    return "\n".join(lines)


def automatic_message(lines, blocks):
    # Индексы помечены при построении отчёта, а не найдены в пользовательском тексте.
    parts = []
    entities = []
    offset = 0
    for i, line in enumerate(lines):
        if i in blocks:
            header = blocks[i]
            parts.append("\n" + header + "\n")
            entities.append(dict(type="bold", offset=offset + 1, length=units(header)))
            offset += units(header) + 2
        if i == 0:
            entities.append(dict(type="bold", offset=0, length=units(line)))
        parts.append(line + "\n")
        offset += units(line) + 1
    page = pages("".join(parts).rstrip("\n"))[0]
    end = units(page)
    return page + "\nПолный результат: /result", [
        entity for entity in entities if entity["offset"] + entity["length"] <= end
    ]


def previous_text(entry, zone):
    if not entry:
        return "Прошлого завершённого результата нет."
    work, slots, items = entry
    lines = [
        f"В прошлый раз, {date(work['started_at'], zone)} — {work['program_name']}"
    ]
    for slot in sorted(slots, key=lambda s: s["position"]):
        values = [
            i["actual_raw"]
            for i in sorted(items, key=lambda i: i["position"])
            if i["slot_id"] == slot["id"] and i["status"] == "done"
        ]
        if values:
            lines.append(
                f"Позиция {slot['position']}. {slot['name']}: " + " / ".join(values)
            )
    return "\n".join(lines)
