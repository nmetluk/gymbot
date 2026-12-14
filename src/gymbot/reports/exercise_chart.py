"""Ряд фактов по упражнению и локальная отрисовка ограниченного снимка."""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from io import BytesIO
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from threading import Lock
from uuid import UUID
from zoneinfo import ZoneInfo

import sqlalchemy as sa

from gymbot.reports.metrics import number
from gymbot.storage.schema import work_set, work_slot, workout
from gymbot.workouts.repository import uid

METRICS = {
    "reps": ("Лучший подход без веса", "повт."),
    "weight": ("Максимальный рабочий вес", "кг"),
    "duration": ("Максимальная длительность", "с"),
}
MAX_CHART_POINTS = 80
_DURATION = re.compile(
    r"([0-9]+(?:[.,][0-9]+)?)\s*(с|сек\.?|секунда|секунды|секунду|секунд|"
    r"мин\.?|минута|минуты|минуту|минут)",
    re.IGNORECASE,
)
_RENDER_LOCK = Lock()


@dataclass(frozen=True)
class ExercisePoint:
    workout_id: UUID
    started_at: datetime
    done_sets: int
    reps: Decimal | None
    weight: Decimal | None
    duration: Decimal | None


@dataclass(frozen=True)
class ExerciseSeries:
    name: str
    zone: str
    start: datetime
    end: datetime
    points: tuple[ExercisePoint, ...]

    @property
    def metrics(self):
        return tuple(
            key for key in METRICS if any(getattr(p, key) for p in self.points)
        )

    def values(self, metric):
        if metric not in METRICS:
            raise ValueError("Неизвестный показатель графика")
        return tuple(
            (p.started_at, value)
            for p in self.points
            if (value := getattr(p, metric)) is not None
        )


def _duration_seconds(raw):
    match = _DURATION.fullmatch(raw.strip())
    if match is None:
        return None
    value = Decimal(match[1].replace(",", "."))
    if value <= 0:
        return None
    if match[2].lower().startswith("мин"):
        # Вход до 40 видимых символов. Сохранить все разряды при переводе.
        with localcontext() as ctx:
            ctx.prec = len(value.as_tuple().digits) + 2
            return value * 60
    return value


def _series_from_rows(rows, start, end, zone):
    timezone = ZoneInfo(zone)
    points = []
    name = "Упражнение"
    for identifier, group in groupby(rows, key=itemgetter("workout_id")):
        best = {}
        count = 0
        for row in group:
            if row["actual_raw"] is None:
                continue
            count += 1
            if row["reps"] is not None:
                metric = "reps" if row["weight"] is None else "weight"
                value = row[metric]
            else:
                metric = "duration"
                value = _duration_seconds(row["actual_raw"])
            if value is not None and (metric not in best or value > best[metric]):
                best[metric] = value
        name = row["name"]
        if count == 0:
            continue
        points.append(
            ExercisePoint(
                identifier,
                row["started_at"].astimezone(timezone),
                count,
                best.get("reps"),
                best.get("weight"),
                best.get("duration"),
            )
        )
    return ExerciseSeries(
        name, zone, start.astimezone(timezone), end.astimezone(timezone), tuple(points)
    )


async def load_series(repo, exercise_id, start, end, zone):
    """Один снимок актуальных выполненных подходов за полуоткрытый период."""
    owner = repo.owner["id"]
    statement = (
        sa.select(
            workout.c.id.label("workout_id"),
            workout.c.started_at,
            work_slot.c.name,
            work_set.c.actual_raw,
            work_set.c.reps,
            work_set.c.weight,
        )
        .select_from(
            workout.join(work_slot, work_slot.c.workout_id == workout.c.id).outerjoin(
                work_set,
                (work_set.c.slot_id == work_slot.c.id) & (work_set.c.status == "done"),
            )
        )
        .where(
            workout.c.owner_id == owner,
            work_slot.c.owner_id == owner,
            work_slot.c.exercise_id == uid(exercise_id),
            workout.c.status == "completed",
            workout.c.started_at >= start,
            workout.c.started_at < end,
        )
        .order_by(
            workout.c.started_at,
            workout.c.id,
            work_slot.c.position,
            work_set.c.position,
        )
    )
    result = await repo.c.execute(statement)
    return _series_from_rows(result.mappings(), start, end, zone)


def _sample(points):
    """Оставить концы и экстремумы в последовательных группах наблюдений."""
    if len(points) <= MAX_CHART_POINTS:
        return points
    result = [points[0]]
    groups = (MAX_CHART_POINTS - 2) // 2
    for group in range(groups):
        start = 1 + (len(points) - 2) * group // groups
        end = 1 + (len(points) - 2) * (group + 1) // groups
        indices = range(start, end)
        extrema = {
            min(indices, key=lambda i: points[i][1]),
            max(indices, key=lambda i: points[i][1]),
        }
        result.extend(points[i] for i in sorted(extrema))
    return [*result, points[-1]]


def chart_payload(series, metric):
    if metric not in METRICS:
        raise ValueError("Неизвестный показатель графика")
    points = []
    segment = 0
    for point in series.points:
        value = getattr(point, metric)
        if value is None:
            segment += 1
        else:
            points.append((point.started_at, value, segment))
    if not points:
        raise ValueError("Нет значений для графика")
    return {
        "name": series.name,
        "metric": metric,
        "zone": series.zone,
        "start": series.start.isoformat(),
        "end": series.end.isoformat(),
        "available": len(points),
        "total": len(series.points),
        "points": [[t.isoformat(), str(v), s] for t, v, s in _sample(points)],
    }


def _compact(value):
    exact = number(value)
    if len(exact) <= 8:
        return exact
    return format(value, ".3E").replace(".", ",")


def _scale(values):
    # NUMERIC(80,40) может хранить соседние значения, неразличимые в float.
    # Переходим к координатам картинки лишь после точного вычитания минимума.
    low, high = min(values), max(values)
    if low == high:
        return [0.5] * len(values), [0.5], [_compact(low)], False
    with localcontext() as ctx:
        ctx.prec = 100
        span = high - low
        coords = [float((v - low) / span) for v in values]
        markers = [low, low + span / 2, high]
        labels = [_compact(v) for v in markers]
        relative = len(set(labels)) < len(labels)
        if relative:
            labels = [_compact(v - low) for v in markers]
        return coords, [0.0, 0.5, 1.0], labels, relative


def render_png(payload):
    """Отрисовка синхронна. Worker вызывает её в отдельном потоке вне транзакции."""
    # У Matplotlib есть общие кеши шрифтов. Ограничиваем их использование
    # одним рендером в процессе и не меняем общий backend или rcParams.
    with _RENDER_LOCK:
        return _render_png(payload)


def _render_png(payload):
    from matplotlib import get_data_path
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.font_manager import FontProperties, get_font
    from matplotlib.ticker import FixedLocator

    title, unit = METRICS[payload["metric"]]
    timezone = ZoneInfo(payload["zone"])
    points = payload["points"]
    dates = [datetime.fromisoformat(p[0]).timestamp() for p in points]
    values = [Decimal(p[1]) for p in points]
    coords, yticks, labels, relative = _scale(values)

    figure = Figure(figsize=(7.4, 5.1), dpi=144, facecolor="#ffffff")
    canvas = FigureCanvasAgg(figure)
    font_dir = Path(get_data_path()) / "fonts" / "ttf"
    regular = FontProperties(fname=font_dir / "DejaVuSans.ttf")
    bold = FontProperties(fname=font_dir / "DejaVuSans-Bold.ttf")
    ink, muted, accent = "#172b39", "#465c68", "#097366"
    figure.text(0.06, 0.9, title, size=20, fontproperties=bold, color=ink)
    # Имена вводит пользователь. Отключаем математическую разметку и
    # подбираем длину в пикселях по шрифту, доступному также в Linux-контейнере.
    regular.set_size(14)
    cmap = get_font(regular.get_file()).get_charmap()
    name = "".join(c if ord(c) in cmap else "·" for c in payload["name"][:160])
    renderer = canvas.get_renderer()
    max_width = figure.bbox.width * 0.86
    while (
        name
        and renderer.get_text_width_height_descent(name, regular, False)[0] > max_width
    ):
        name = name[:-2] + "…"
    figure.text(
        0.06, 0.826, name, fontproperties=regular, color=muted, parse_math=False
    )
    axes = figure.add_axes((0.20, 0.27, 0.72, 0.45))
    for _, group in groupby(enumerate(points), key=lambda p: p[1][2]):
        indices = [index for index, _ in group]
        axes.plot(
            [dates[i] for i in indices],
            [coords[i] for i in indices],
            color=accent,
            linewidth=2,
            marker="o",
            markersize=5,
            zorder=3,
        )
    axes.set_ylim(-0.09, 1.09)
    axes.set_yticks(yticks, labels)
    if dates[-1] == dates[0]:
        xticks = [dates[0]]
        axes.set_xlim(dates[0] - 3600, dates[0] + 3600)
    else:
        span = dates[-1] - dates[0]
        axes.set_xlim(dates[0] - span * 0.05, dates[-1] + span * 0.05)
        xticks = [dates[0], dates[0] + span / 2, dates[-1]]
    fmt = "%d.%m"
    if dates[-1] - dates[0] < 2 * 86400:
        fmt = "%d.%m\n%H:%M"
    if 0 < dates[-1] - dates[0] < 120:
        fmt = "%H:%M:%S"
    axes.xaxis.set_major_locator(FixedLocator(xticks))
    local_ticks = [datetime.fromtimestamp(t, timezone) for t in xticks]
    if "%H" in fmt and len({t.utcoffset() for t in local_ticks}) > 1:
        fmt += " %z"
    axes.set_xticklabels([t.strftime(fmt) for t in local_ticks])
    regular.set_size(11)
    for label in [*axes.get_xticklabels(), *axes.get_yticklabels()]:
        label.set_fontproperties(regular)
    for spine in axes.spines.values():
        spine.set_visible(False)
    axes.tick_params(axis="both", length=0, pad=6, colors=muted)
    axes.grid(axis="y", color="#dce4e8", linewidth=0.9)
    scale_label = f"Прибавка к минимуму, {unit}" if relative else unit
    axes.set_title(scale_label, loc="left", pad=6, fontproperties=regular, color=muted)
    shown, available = len(points), payload["available"]
    coverage = f"Тренировок с показателем: {available} из {payload['total']}"
    if shown < available:
        coverage += f"  ·  На графике: {shown}"
    figure.text(0.06, 0.1, coverage, fontproperties=regular, color=ink)
    begin = datetime.fromisoformat(payload["start"])
    end = datetime.fromisoformat(payload["end"])
    # end — исключающая граница локального календарного периода.
    last = end.date() - timedelta(days=1)
    footer = f"{begin:%d.%m.%Y} – {last:%d.%m.%Y}  ·  {timezone.key}"
    figure.text(0.06, 0.045, footer, fontproperties=regular, color=muted)
    output = BytesIO()
    canvas.print_png(output)
    return output.getvalue()
