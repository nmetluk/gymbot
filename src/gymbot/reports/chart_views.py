"""Выбор ряда и точные значения одного упражнения за календарный период."""

from datetime import datetime

from gymbot.reports.exercise_chart import METRICS, load_series
from gymbot.reports.metrics import number
from gymbot.reports.presentation import date
from gymbot.reports.ui import action
from gymbot.telegram.catalog_ui import Screen, nav
from gymbot.telegram.text_pages import caption


async def selected_series(repo, state):
    zone = repo.owner["zone"]
    start, end = (
        datetime.fromisoformat(state["start"]),
        datetime.fromisoformat(state["end"]),
    )
    return await load_series(repo, state["exercise_id"], start, end, zone)


async def render_chart(repo, state, series=None):
    if series is None:
        series = await selected_series(repo, state)
    zone = series.zone
    title = (
        f"{caption(series.name, 240)}\n{series.start:%d.%m.%Y} — {series.end:%d.%m.%Y}"
        f" (конец не включён) · {zone}"
    )
    if state["step"] == "chart":
        rows = [
            [action(f"{METRICS[m][0]} ({METRICS[m][1]})", "chart_send", metric=m)]
            for m in series.metrics
        ]
        rows.append([nav("Назад", state["back"])])
        explanation = (
            "Выберите показатель, чтобы получить график. Одна точка — одна завершённая "
            "тренировка. Учитываются выполненные подходы с распознанным значением."
            if series.metrics
            else (
                "За этот период нет распознанных значений в выполненных подходах "
                "завершённых тренировок."
            )
        )
        return Screen(f"{title}\n\n{explanation}", rows)
    metric = state["metric"]
    label, unit = METRICS[metric]
    values = series.values(metric)
    page = max(0, min(state.get("page", 0), (len(values) - 1) // 12))
    lines = [
        title,
        f"{label} ({unit}). Тренировок с показателем: "
        f"{len(values)} из {len(series.points)}.",
        "Учитываются завершённые тренировки с выполненным подходом этого упражнения.",
    ]
    if len(values) == 1:
        lines.append("Для этого показателя есть одна точка.")
    lines.append("На изображении до 80 точек. Точные значения:")
    lines.extend(
        f"{date(t, zone, precise=True)} — {number(v)} {unit}"
        for t, v in values[page * 12 : (page + 1) * 12]
    )
    rows = []
    if page:
        rows.append([nav("←", dict(state, page=page - 1))])
    if (page + 1) * 12 < len(values):
        rows.append([nav("→", dict(state, page=page + 1))])
    rows.append([nav("Назад", dict(state["back"]))])
    return Screen("\n".join(lines), rows)
