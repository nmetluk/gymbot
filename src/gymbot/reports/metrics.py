"""Чистые расчёты R: UTC-моменты, точные числа и хронология зачёта."""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from zoneinfo import ZoneInfo


def number(value):
    if value is None:
        return "нет данных"
    value = format(Decimal(value), "f")
    if "." in value:
        value = value.rstrip("0").rstrip(".")
    return value.replace(".", ",")


def measure(value, suffix):
    return "нет данных" if value is None else number(value) + suffix


def duration(seconds):
    seconds = int(Decimal(seconds).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return (
        " ".join(
            f"{v} {u}" for v, u in ((hours, "ч"), (minutes, "мин"), (seconds, "с")) if v
        )
        or "0 с"
    )


def seconds(delta):
    return (
        Decimal(delta.days * 86400 + delta.seconds)
        + Decimal(delta.microseconds) / 1000000
    )


def period(now, zone, kind="month", offset=0):
    local = now.astimezone(ZoneInfo(zone))
    day = local.date()
    if kind == "week":
        start = day - timedelta(days=day.weekday()) + timedelta(weeks=offset)
        end = start + timedelta(days=7)
    elif kind == "year":
        start = day.replace(year=day.year + offset, month=1, day=1)
        end = start.replace(year=start.year + 1)
    else:
        index = day.year * 12 + day.month - 1 + offset
        start = day.replace(year=index // 12, month=index % 12 + 1, day=1)
        end = start.replace(year=(index + 1) // 12, month=(index + 1) % 12 + 1)
    return tuple(
        datetime.combine(d, datetime.min.time(), ZoneInfo(zone)).astimezone(UTC)
        for d in (start, end)
    )


def totals(work, slots, items):
    done = sorted(
        (i for i in items if i["status"] == "done"),
        key=lambda i: (i["credited_seq"], str(i["id"])),
    )
    recognized = [i for i in done if i["reps"] is not None]
    weighted = [i for i in recognized if i["weight"] is not None]
    with localcontext() as context:
        context.prec = 160 + len(str(len(items)))
        volume = (
            sum((i["reps"] * i["weight"] for i in weighted), Decimal(0))
            if weighted
            else None
        )
        reps = sum((i["reps"] for i in recognized), Decimal(0)) if recognized else None
    within, between, negative = [], [], 0
    for previous, current in zip(done, done[1:], strict=False):
        gap = seconds(current["credited_at"] - previous["credited_at"])
        if gap < 0:
            negative += 1
            continue
        (within if previous["slot_id"] == current["slot_id"] else between).append(gap)
    planned = [i for i in items if i["origin"] == "plan"]
    planned_done = sum(i["status"] == "done" for i in planned)
    return dict(
        done=len(done),
        skipped=sum(i["status"] == "skipped" for i in items),
        waiting=sum(i["status"] == "waiting" for i in items),
        slots=len(slots),
        completed_slots=sum(
            not any(i["status"] != "done" for i in items if i["slot_id"] == s["id"])
            for s in slots
        ),
        planned_total=len(planned),
        planned_done=planned_done,
        extra_done=sum(i["origin"] == "extra" for i in done),
        recognized_sets=len(recognized),
        weighted_sets=len(weighted),
        repetitions=reps,
        volume_kg=volume,
        duration_s=seconds(work["ended_at"] - work["started_at"])
        if work["ended_at"]
        else None,
        within_intervals_s=within,
        between_intervals_s=between,
        negative_intervals=negative,
    )


def records(entries):
    """Первый кандидат задаёт базу; объём сравним только при полном охвате весом."""
    best_weight, best_reps, best_volume = {}, {}, {}
    result = {}
    for work, slots, items in sorted(
        entries, key=lambda e: (e[0]["started_at"], str(e[0]["id"]))
    ):
        improvements = []
        result[work["id"]] = improvements
        if work["status"] != "completed":
            continue
        by_exercise = defaultdict(list)
        names = {}
        slot_map = {s["id"]: s for s in slots}
        for item in items:
            if item["status"] == "done":
                slot = slot_map[item["slot_id"]]
                by_exercise[slot["exercise_id"]].append(item)
                names[slot["exercise_id"]] = slot["name"]
        for exercise_id, group in by_exercise.items():
            weighted = [
                i for i in group if i["reps"] is not None and i["weight"] is not None
            ]
            candidates = []
            if weighted:
                candidates.append(
                    (
                        best_weight,
                        exercise_id,
                        "weight",
                        max(i["weight"] for i in weighted),
                        None,
                    )
                )
                for weight in {i["weight"] for i in weighted}:
                    candidates.append(
                        (
                            best_reps,
                            (exercise_id, weight),
                            "reps",
                            max(i["reps"] for i in weighted if i["weight"] == weight),
                            weight,
                        )
                    )
                if len(weighted) == len(group):
                    with localcontext() as context:
                        context.prec = 160 + len(str(len(group)))
                        volume = sum(
                            (i["weight"] * i["reps"] for i in weighted), Decimal(0)
                        )
                    candidates.append(
                        (best_volume, exercise_id, "volume", volume, None)
                    )
            for storage, key, kind, value, weight in candidates:
                previous = storage.get(key)
                if previous is not None and value > previous:
                    improvements.append(
                        dict(
                            exercise_id=exercise_id,
                            name=names[exercise_id],
                            kind=kind,
                            value=value,
                            previous=previous,
                            weight=weight,
                            weighted_sets=len(weighted),
                        )
                    )
                storage[key] = max(previous, value) if previous is not None else value
    return result


def aggregate(entries, achievements):
    included = []
    interrupted = empty = 0
    for work, slots, items in entries:
        data = totals(work, slots, items)
        if work["status"] == "interrupted":
            interrupted += 1
        elif work["status"] == "completed" and not data["done"]:
            empty += 1
        elif work["status"] == "completed":
            included.append((work, data))
    with localcontext() as context:
        context.prec = 160 + len(str(sum(len(e[2]) for e in entries)))
        result = {
            key: sum((data[key] or 0 for _, data in included), Decimal(0))
            for key in (
                "done",
                "planned_done",
                "planned_total",
                "extra_done",
                "recognized_sets",
                "weighted_sets",
                "repetitions",
                "volume_kg",
                "duration_s",
            )
        }
        if not result["recognized_sets"]:
            result["repetitions"] = None
        if not result["weighted_sets"]:
            result["volume_kg"] = None
        result["percent"] = (
            (result["planned_done"] * 100 / result["planned_total"]).quantize(
                Decimal("0.1"), rounding=ROUND_HALF_UP
            )
            if result["planned_total"]
            else None
        )
    return dict(
        result,
        workouts=len(included),
        interrupted=interrupted,
        empty=empty,
        personal_records=sum(len(achievements.get(w["id"], [])) for w, _ in included),
    )
