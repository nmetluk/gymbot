"""Ограниченный снимок истории владельца для обоих форматов экспорта."""

import json
from datetime import datetime
from decimal import Decimal, localcontext
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from gymbot.catalog.repository import CatalogError
from gymbot.reports.exercise_chart import _duration_seconds
from gymbot.reports.metrics import period
from gymbot.reports.presentation import SET_STATUS
from gymbot.reports.ui import action, link
from gymbot.storage.schema import event, outbox, work_set, work_slot, workout
from gymbot.telegram.catalog_ui import Screen

MAX_ROWS = 10000
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
MAX_FILE_BYTES = 20 * 1024 * 1024


def bounds(repo, state):
    if not state.get("export_bounds"):
        start, end = period(
            repo.now,
            repo.owner["zone"],
            state.get("period") or "month",
            state.get("offset", 0),
        )
        state["export_bounds"] = [start.isoformat(), end.isoformat()]
        state["export_zone"] = repo.owner["zone"]
    return tuple(datetime.fromisoformat(v) for v in state["export_bounds"])


def compact(value):
    whole, dot, fraction = format(value, "f").partition(".")
    fraction = fraction.rstrip("0")
    return whole + ("." + fraction if dot and fraction else "")


def export_screen(repo, state):
    start, end = bounds(repo, state)
    zone = state["export_zone"]
    tz = ZoneInfo(zone)
    text = (
        f"Экспорт результатов: {start.astimezone(tz).date()} — "
        f"{end.astimezone(tz).date()} (конец не включён). {zone}.\n"
        "Все подходы завершённых и прерванных тренировок по дате их начала. "
        "Активное занятие и каталог планов не входят. Учтены последние правки.\n"
        "CSV для Excel или XLSX: одна строка на подход, повторы, кг, объём в кг "
        "и длительность в секундах. Нераспознанные числа пустые.\n"
        "До 10 000 подходов и 20 МБ; большой период попросим сузить, без обрезки. "
        "Очень точные числа Excel сохраняются текстом.\n"
        "При неизвестной доставке запросите файл заново; возможна копия."
    )
    if state.get("export_notice"):
        text += "\n" + state["export_notice"]
    return Screen(
        text,
        [
            [
                action("CSV", "export_send", fmt="csv"),
                action("Excel (XLSX)", "export_send", fmt="xlsx"),
            ],
            [
                link(
                    "Назад к статистике",
                    "stats",
                    period=state.get("period") or "month",
                    offset=state.get("offset", 0),
                )
            ],
        ],
    )


async def snapshot(repo, state, fmt):
    if fmt not in {"csv", "xlsx"}:
        raise CatalogError("Выберите CSV или Excel.")
    start, end = bounds(repo, state)
    owner, zone = repo.owner["id"], state["export_zone"]
    text_columns = (
        workout.c.program_name,
        work_slot.c.name,
        work_set.c.plan_raw,
        work_set.c.actual_raw,
    )
    row_bytes = sum(
        sa.cast(sa.func.octet_length(sa.func.coalesce(col, "")), sa.BigInteger)
        for col in text_columns
    )
    # Не передавать в Python даже одну строку с огромным TOAST-текстом.
    oversized = row_bytes > MAX_SNAPSHOT_BYTES
    statement = (
        sa.select(
            workout.c.started_at,
            workout.c.status.label("workout_status"),
            work_slot.c.position.label("slot_position"),
            work_set.c.position,
            work_set.c.origin,
            work_set.c.status,
            work_set.c.reps,
            work_set.c.weight,
            oversized.label("oversized"),
            *(
                sa.case((oversized, None), else_=col).label(col.name)
                for col in text_columns
            ),
        )
        .select_from(
            workout.join(work_slot, work_slot.c.workout_id == workout.c.id).join(
                work_set, work_set.c.slot_id == work_slot.c.id
            )
        )
        .where(
            workout.c.owner_id == owner,
            work_slot.c.owner_id == owner,
            workout.c.status != "active",
            workout.c.started_at >= start,
            workout.c.started_at < end,
        )
        .order_by(
            workout.c.started_at,
            workout.c.id,
            work_slot.c.position,
            work_set.c.position,
        )
        .limit(MAX_ROWS + 1)
    )
    rows = []
    byte_count = 1024
    async with repo.c.stream(statement, execution_options={"yield_per": 8}) as result:
        async for item in result.mappings():
            if len(rows) >= MAX_ROWS:
                raise CatalogError(
                    "В периоде больше 10 000 подходов. Выберите меньший период."
                )
            if item["oversized"]:
                raise CatalogError(
                    "Слишком большой объём текста. Выберите меньший период."
                )
            done = item["status"] == "done"
            reps, weight = (item["reps"], item["weight"]) if done else (None, None)
            with localcontext() as ctx:
                ctx.prec = 200
                volume = (
                    reps * weight if reps is not None and weight is not None else None
                )
            duration = _duration_seconds(item["actual_raw"]) if done else None
            status = (
                SET_STATUS[item["status"]]
                if item["status"] != "waiting"
                else "Не выполнен"
            )
            if item["origin"] == "extra":
                status += " (дополнительно)"
            if item["workout_status"] == "interrupted":
                status += " (тренировка прервана)"
            row = [
                item["started_at"].astimezone(ZoneInfo(zone)).isoformat(),
                zone,
                item["program_name"],
                item["name"],
                item["slot_position"],
                item["position"],
                item["plan_raw"],
                item["actual_raw"],
                status,
                reps,
                weight,
                volume,
                duration,
            ]
            row = [compact(v) if isinstance(v, Decimal) else v for v in row]
            if fmt == "xlsx" and any(
                isinstance(v, str) and len(v.encode("utf-16-le")) > 65534 for v in row
            ):
                raise CatalogError(
                    "Значение длиннее ячейки Excel (32 767 единиц UTF-16). "
                    "Выберите CSV. Данные не обрезаны."
                )
            byte_count += len(json.dumps(row, ensure_ascii=False).encode()) + 2
            if byte_count > MAX_SNAPSHOT_BYTES:
                raise CatalogError(
                    "Слишком большой объём текста. Выберите меньший период."
                )
            rows.append(row)
    if not rows:
        raise CatalogError(
            "За выбранный период нет подходов в истории. Файл не создан."
        )
    payload = dict(
        format=fmt,
        rows=rows,
        count=len(rows),
        zone=zone,
        start=start.isoformat(),
        end=end.isoformat(),
    )
    return payload


async def pending(connection, owner_id, payload):
    return await connection.scalar(
        sa.select(outbox.c.id)
        .join(event, event.c.id == outbox.c.event_id)
        .where(
            event.c.owner_id == owner_id,
            outbox.c.kind == "export",
            outbox.c.status.in_(["queued", "retry", "sending"]),
            outbox.c.export_payload == payload,
        )
        .limit(1)
    )


def render_document(payload):
    from gymbot.reports.export_files import PROGRAM, RESULTS, render_export

    layout = PROGRAM if payload.get("document_type") == "program" else RESULTS
    data = render_export(payload["format"], payload["rows"], layout=layout)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("Файл слишком большой")
    return data


async def delivery_notice(c, job, now, status):
    if status not in {"failed", "uncertain"}:
        return
    text = (
        "Неизвестно, доставлен ли файл. Проверьте чат. "
        "При новом запросе возможна копия."
        if status == "uncertain"
        else "Не удалось подготовить или доставить файл. "
        "Попробуйте выбрать другой формат и запросить файл снова."
    )
    await c.execute(
        insert(outbox)
        .values(
            event_id=job["event_id"],
            bot_id=job["bot_id"],
            chat_id=job["chat_id"],
            semantic_key=f"export-notice:{job['id']}",
            text=text,
            available_at=now,
            delivery_epoch=job["delivery_epoch"],
        )
        .on_conflict_do_nothing(index_elements=[outbox.c.semantic_key])
    )
