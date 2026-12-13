"""Чистые правила R: рекорды, Decimal, часовые пояса и интервалы."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from gymbot.domain import recognize_result
from gymbot.reports.metrics import aggregate, measure, period, records, totals


def entry(values, *, day=1, exercise_id="shared", groups=None, status="completed"):
    start = datetime(2026, 12, day, 10, tzinfo=UTC)
    work = dict(
        id=uuid4(),
        status=status,
        started_at=start,
        ended_at=start + timedelta(minutes=10),
    )
    groups = groups or [values]
    slots, items = [], []
    for position, group in enumerate(groups, 1):
        slot = dict(id=uuid4(), exercise_id=exercise_id, name="Жим", position=position)
        slots.append(slot)
        for value in group:
            fact = recognize_result(value)
            items.append(
                dict(
                    id=uuid4(),
                    slot_id=slot["id"],
                    status="done",
                    actual_raw=value,
                    reps=fact.reps,
                    weight=fact.weight_kg,
                    origin="plan",
                    credited_seq=len(items) + 1,
                    credited_at=start + timedelta(seconds=len(items) * 60),
                )
            )
    return work, slots, items


def test_acceptance_42_equality_weight_and_new_weight_baseline():
    a, b, c = [
        entry(v, day=d)
        for d, v in enumerate([["8(80кг)"], ["8(80,0кг)"], ["7(90кг)"]], 1)
    ]
    achievements = records([a, b, c])
    assert achievements[a[0]["id"]] == achievements[b[0]["id"]] == []
    assert [
        (r["kind"], r["previous"], r["value"]) for r in achievements[c[0]["id"]]
    ] == [("weight", Decimal(80), Decimal(90))]


def test_records_group_positions_and_full_weighted_volume_only():
    a = entry([], groups=[["8(80кг)"], ["5(60кг)"]])
    b = entry([], groups=[["10(80кг)"], ["5(60кг)"]], day=2)
    assert {r["kind"] for r in records([a, b])[b[0]["id"]]} == {"reps", "volume"}
    partial = entry(["20(80кг)", "до отказа"], day=3)
    assert {r["kind"] for r in records([a, b, partial])[partial[0]["id"]]} == {"reps"}
    independent = entry(["40(80кг)"], day=4, exercise_id="copy")
    assert not records([a, b, partial, independent])[independent[0]["id"]]


def test_earlier_correction_recomputes_all_later_records():
    a, b, c = [
        entry([v], day=d) for d, v in enumerate(["8(80кг)", "10(80кг)", "11(80кг)"], 1)
    ]
    assert len(records([a, b, c])[c[0]["id"]]) == 2
    corrected = entry(["12(80кг)"])
    result = records([corrected, b, c])
    assert result[b[0]["id"]] == result[c[0]["id"]] == []


def test_negative_interval_excluded_and_same_time_order_uses_sequence():
    work, slots, items = entry(["10", "12", "15"])
    items[1]["credited_at"] = items[0]["credited_at"] - timedelta(seconds=1)
    data = totals(work, slots, items)
    assert data["negative_intervals"] == 1 and data["within_intervals_s"] == [121]
    items[1]["credited_at"] = items[0]["credited_at"]
    assert totals(work, slots, items)["within_intervals_s"] == [0, 120]


def test_exact_decimal_volume_and_empty_units():
    data = totals(*entry(["12×2,5 кг", "10", "30 сек", "до отказа"]))
    assert data["volume_kg"] == 30 and data["repetitions"] == 22
    empty = aggregate([], {})
    assert empty["percent"] is empty["volume_kg"] is empty["repetitions"] is None
    assert measure(None, "%") == measure(None, " кг") == "нет данных"
    assert measure(Decimal("87.5"), "%") == "87,5%"


@pytest.mark.parametrize(
    "kind,offset,start,end",
    [
        ("week", 0, "2026-12-06T21:00:00+00:00", "2026-12-13T21:00:00+00:00"),
        ("month", 1, "2026-12-31T21:00:00+00:00", "2027-01-31T21:00:00+00:00"),
        ("year", -1, "2024-12-31T21:00:00+00:00", "2025-12-31T21:00:00+00:00"),
    ],
)
def test_calendar_periods_in_owner_zone(kind, offset, start, end):
    assert period(
        datetime(2026, 12, 10, tzinfo=UTC), "Europe/Moscow", kind, offset
    ) == (datetime.fromisoformat(start), datetime.fromisoformat(end))


def test_dst_week_uses_calendar_midnight_instead_of_fixed_168_hours():
    start, end = period(datetime(2026, 3, 5, tzinfo=UTC), "America/New_York", "week")
    assert (end - start).total_seconds() == 167 * 3600
