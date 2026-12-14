"""Числа, покрытие, ограничение размера и растеризация графика GYM-028."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from uuid import UUID

import pytest
from PIL import Image

from gymbot.reports.exercise_chart import (
    MAX_CHART_POINTS,
    _duration_seconds,
    _scale,
    _series_from_rows,
    chart_payload,
    render_png,
)

START = datetime(2026, 12, 1, tzinfo=UTC)
END = datetime(2027, 1, 1, tzinfo=UTC)


def row(work, stamp, raw, reps=None, weight=None, name="Жим"):
    return dict(
        workout_id=UUID(int=work),
        started_at=stamp,
        name=name,
        actual_raw=raw,
        reps=None if reps is None else Decimal(reps),
        weight=None if weight is None else Decimal(weight),
    )


def test_group_by_workout_and_use_effective_facts_and_local_start():
    start = datetime(2026, 12, 5, 23, 55, tzinfo=UTC)
    rows = [
        row(1, start, "10", 10),
        row(1, start, "13", 13),
        row(1, start, "18(8,5кг)", 18, "8.5"),
        row(1, start, "30 сек"),
        row(1, start, "2 минут"),
        row(2, start + timedelta(days=1), "до отказа"),
        row(3, start + timedelta(days=2), "8(12кг)", 8, 12, name="Новое имя"),
    ]
    series = _series_from_rows(rows, START, END, "Europe/Moscow")
    assert series.name == "Новое имя"
    assert series.metrics == ("reps", "weight", "duration")
    assert [p.done_sets for p in series.points] == [5, 1, 1]
    first, second, third = series.points
    assert first.started_at.isoformat() == "2026-12-06T02:55:00+03:00"
    assert series.values("reps") == ((first.started_at, 13),)
    assert series.values("duration") == ((first.started_at, 120),)
    assert series.values("weight") == (
        (first.started_at, Decimal("8.5")),
        (third.started_at, Decimal(12)),
    )
    assert (second.reps, second.weight, second.duration) == (None, None, None)
    snapshot = chart_payload(series, "weight")
    assert snapshot["total"] == 3 and snapshot["available"] == 2
    assert [p[2] for p in snapshot["points"]] == [0, 1]
    assert json.loads(json.dumps(snapshot, ensure_ascii=False)) == snapshot


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("30сек", "30"),
        ("5 СЕКУНД", "5"),
        ("1,5 МИН.", "90"),
        ("0.001 секунды", "0.001"),
        (
            "123456789012345678901234567890123 минут",
            "7407407340740740734074074073407380",
        ),
        ("0,0 минут", None),
        ("1 мин 30 сек", None),
        ("20–30 секунд", None),
        ("30 сек на сторону", None),
        ("до отказа", None),
    ],
)
def test_only_unambiguous_duration(raw, expected):
    result = _duration_seconds(raw)
    assert result == (Decimal(expected) if expected is not None else None)


def test_missing_data_has_no_series_or_image():
    for rows in ([], [row(1, START, "до отказа")]):
        series = _series_from_rows(rows, START, END, "UTC")
        assert series.metrics == ()
        assert series.values("duration") == ()
        with pytest.raises(ValueError, match="Нет значений"):
            chart_payload(series, "duration")


def test_skipped_only_workout_supplies_snapshot_name_but_no_point():
    rows = [row(1, START, None, name="Упражнение из снимка")]
    series = _series_from_rows(rows, START, END, "UTC")
    assert series.name == "Упражнение из снимка" and not series.points


def test_downsample_preserves_ends_extremes_gaps_and_all_exact_values():
    rows = []
    for i in range(500):
        at = START + timedelta(minutes=i)
        n = {22: 818, 260: 1}.get(i, 5)
        rows.append(row(i, at, "до отказа") if i == 98 else row(i, at, str(n), n))
    series = _series_from_rows(rows, START, END, "UTC")
    payload = chart_payload(series, "reps")
    points = payload["points"]
    assert len(series.values("reps")) == payload["available"] == 499
    assert len(points) <= MAX_CHART_POINTS
    assert len(points) < payload["available"]
    assert points[0][0] == rows[0]["started_at"].isoformat()
    assert points[-1][0] == rows[-1]["started_at"].isoformat()
    assert {p[1] for p in points} == {"5", "1", "818"}
    assert {p[2] for p in points} == {0, 1}


def test_fall_back_hour_remains_two_distinct_instants():
    early = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)
    late = early + timedelta(hours=1)
    series = _series_from_rows(
        [row(3, early, "10", 10), row(4, late, "12", 12)],
        early - timedelta(days=1),
        late + timedelta(days=1),
        "Europe/Berlin",
    )
    points = chart_payload(series, "reps")["points"]
    assert [p[0] for p in points] == [
        "2026-10-25T02:30:00+02:00",
        "2026-10-25T02:30:00+01:00",
    ]


def test_pixel_coordinates_distinguish_adjacent_large_decimal_values():
    offset = "9999999999999999999999999999999999."
    low, middle, high = (Decimal(offset + tail) for tail in ("1", "2", "3"))
    assert float(low) == float(high)
    coords, ticks, labels, relative = _scale([low, middle, high])
    assert coords == ticks == [0, 0.5, 1] and relative
    assert labels == ["0", "0,1", "0,2"]


def test_parallel_renders_produce_valid_phone_size_png_with_one_point():
    series = _series_from_rows(
        [row(1, START, "10", 10, name="$\\invalid$ 🏋️‍♀️ Жим " * 5)],
        START,
        END,
        "Europe/Moscow",
    )
    payload = chart_payload(series, "reps")
    with ThreadPoolExecutor(max_workers=2) as pool:
        outputs = list(pool.map(render_png, [payload, payload]))
    assert outputs[0] == outputs[1]
    with Image.open(BytesIO(outputs[0])) as img:
        assert img.format == "PNG" and img.width >= 900 and img.height >= 600
        img.load()
        assert img.convert("RGB").getextrema()[0][0] < 50
