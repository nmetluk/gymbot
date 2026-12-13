"""Приёмка R через сообщения, выданные кнопки, PG17 и управляемую доставку."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import sqlalchemy as sa

from gymbot.reports.metrics import aggregate, records, totals
from gymbot.reports.repository import ReportsRepository
from gymbot.storage.schema import (
    account,
    event,
    outbox,
    program,
    work_card,
    work_note,
    work_revision,
    work_set,
    work_slot,
    work_timer,
    workout,
)
from gymbot.workouts.repository import Workouts
from tests.integration.test_delivery import DeliveryClient, rows

pytestmark = pytest.mark.asyncio
FIXTURE = json.loads(Path("tests/fixtures/spec_v1_1.json").read_text(encoding="utf-8"))


async def entries(client):
    async with client.engine.begin() as conn:
        owner = (
            (
                await conn.execute(
                    sa.select(account).where(account.c.telegram_user_id == 101)
                )
            )
            .mappings()
            .one()
        )
        return await ReportsRepository(
            Workouts(conn, owner, client.clock.now())
        ).entries()


async def text(client):
    return (await client.current())[0].text


async def previous_run(client):
    await client.send("/start")
    await client.click("Повторить:")


async def actual(client, position, value):
    await client.press(position, "Другой результат")
    await client.send(value)
    await client.click("Подтвердить")


async def test_acceptance_10_circuit_report_intervals_and_snapshot(database):
    c = DeliveryClient(database)
    fixture = FIXTURE["circuit"]
    await c.build(tuple(tuple(s["plan"]) for s in fixture["slots"]))
    await c.launch()
    started = (await rows(database, workout))[0]["started_at"]
    for name, number, elapsed in fixture["sequence"]:
        c.clock.value = started + timedelta(seconds=elapsed)
        await c.press(ord(name) - ord("A") + 1, f"→ {number}.")
    work, slots, items = (await entries(c))[0]
    result = totals(work, slots, items)
    for key in (
        "duration_s",
        "done",
        "recognized_sets",
        "repetitions",
        "within_intervals_s",
        "between_intervals_s",
    ):
        assert result[key] == fixture["expected"][key]
    assert result["volume_kg"] == Decimal(fixture["expected"]["volume_kg"])
    assert sum(i["reps"] for i in items if i["slot_id"] == slots[0]["id"]) == 57
    await c.send("/result")
    report = await text(c)
    assert "8 мин 10 с" in report and "72 повторений в 6 из 7" in report
    assert "1 мин 30 с по 3" in report and "1 мин по 3" in report
    assert "57 в 5 из 5" in report and "30 сек" in report
    async with database.begin() as conn:
        await conn.execute(
            program.update().values(name="Изменённый план", deleted=True)
        )
    await c.restart()
    await c.send("История тренировок")
    assert "Круговая" in await text(c) and "Изменённый план" not in await text(c)
    await c.click("Фильтр программы")
    await c.click("Круговая")
    assert "Круговая" in await text(c)


@pytest.mark.parametrize(
    "values,expected_reps,weighted",
    [
        (("до отказа",), None, None),
        (("12×2,5 кг", "10", "30 сек", "до отказа"), 22, Decimal(30)),
    ],
)
async def test_acceptance_11_38_unknown_values_and_coverage(
    database, values, expected_reps, weighted
):
    c = DeliveryClient(database)
    await c.build((values,))
    await c.launch()
    for number in range(1, len(values) + 1):
        await c.press(1, f"→ {number}.")
    data = totals(*(await entries(c))[0])
    assert data["repetitions"] == expected_reps and data["volume_kg"] == weighted
    await c.send("/result")
    report = await text(c)
    for value in values:
        assert value in report
    assert (
        "В одном упражнении — нет данных" in report
        if len(values) == 1
        else "22 повторений в 2 из 4" in report
    )
    if len(values) == 1:
        assert "При смене упражнения — нет данных" in report
        assert "Учтено нет данных" in report


async def december(client):
    c = client
    c.clock.value = datetime(2026, 12, 1, 10, tzinfo=UTC)
    await c.build((("8(80кг)", "5(60кг)"), ("10", "30 сек")))
    c.clock.value = datetime(2026, 12, 4, 10, tzinfo=UTC)
    await c.launch()
    first = (await rows(c.engine, workout))[0]
    for slot, number in ((1, 1), (1, 2), (2, 1)):
        await c.press(slot, f"→ {number}.")
    c.clock.value = first["started_at"] + timedelta(seconds=2400)
    await c.press(2, "→ 2.")
    c.clock.value = datetime(2026, 12, 11, 10, tzinfo=UTC)
    await previous_run(c)
    second = max(await rows(c.engine, workout), key=lambda w: w["started_at"])
    await actual(c, 1, "10(80кг)")
    await c.press(1, "→ 2.")
    await c.press(2, "+ Подход")
    await c.click("Своё значение")
    await c.send("20")
    await actual(c, 2, "12")
    await c.press(2, "Пропустить")
    await c.click("Да, пропустить")
    c.clock.value = second["started_at"] + timedelta(seconds=3000)
    await c.press(2, "→ 3.")
    return first, second


async def test_acceptance_37_41_december_late_correction_recomputes_records(database):
    c = DeliveryClient(database)
    first, second = await december(c)
    data = await entries(c)
    result = aggregate(data, records(data))
    for key, value in FIXTURE["december"]["expected"].items():
        assert result[key] == (Decimal(value) if key == "volume_kg" else value)
    await c.send("Моя статистика")
    report = await text(c)
    assert "87,5%" in report and "2040 кг" in report and "рекордов — 2" in report
    assert "1 ч 30 мин" in report and "45 мин" in report
    await c.click("Рекорды")
    assert "940 → 1100" in await text(c) and "8 → 10" in await text(c)
    await c.send("/result")
    await c.click("1. A")
    await c.click("Исправить №1")
    slot_id = next(
        s["id"]
        for s in await rows(database, work_slot)
        if s["workout_id"] == second["id"] and s["position"] == 1
    )
    before = next(
        i
        for i in await rows(database, work_set)
        if i["slot_id"] == slot_id and i["position"] == 1
    )
    old_jobs = len(
        [j for j in await rows(database, outbox) if j["kind"] in {"summary", "timer"}]
    )
    timers = await rows(database, work_timer)
    revision_count = len(await rows(database, work_revision))
    await c.send("7(80кг)")
    await c.restart()
    await c.click("Подтвердить правку")
    after = next(i for i in await rows(database, work_set) if i["id"] == before["id"])
    assert (
        after["actual_raw"] == "7(80кг)" and after["revision"] == before["revision"] + 1
    )
    for key in ("plan_raw", "credited_at", "credited_seq", "origin"):
        assert after[key] == before[key]
    assert next(w for w in await rows(database, workout) if w["id"] == second["id"])[
        "ended_at"
    ] == second["started_at"] + timedelta(seconds=3000)
    data = await entries(c)
    assert not records(data)[second["id"]]
    assert (
        totals(*next(e for e in data if e[0]["id"] == second["id"]))["volume_kg"] == 860
    )
    await c.send("Моя статистика")
    assert "рекордов — 0" in await text(c)
    assert (
        len(
            [
                j
                for j in await rows(database, outbox)
                if j["kind"] in {"summary", "timer"}
            ]
        )
        == old_jobs
    )
    assert await rows(database, work_timer) == timers
    assert len(await rows(database, work_revision)) == revision_count + 1
    assert any(
        e["reason"] == "reports.corrected_recomputed"
        for e in await rows(database, event)
    )


async def test_acceptance_36_skip_late_fact_changes_intervals_not_duration(database):
    c = DeliveryClient(database)
    await c.build((("15", "12"), ("10",)))
    await c.launch()
    start = (await rows(database, workout))[0]["started_at"]
    for position, number, elapsed in ((1, 1, 40), (2, 1, 100), (1, 2, 190)):
        c.clock.value = start + timedelta(seconds=elapsed)
        await c.press(position, f"→ {number}.")
    await c.send("/result")
    await c.click("2. B")
    await c.click("Исправить №1")
    await c.click("Пометить пропущенным")
    await c.click("Да, пометить пропущенным")
    work, slots, items = (await entries(c))[0]
    data = totals(work, slots, items)
    assert data["duration_s"] == 190 and data["within_intervals_s"] == [150]
    assert data["between_intervals_s"] == [] and data["done"] == 2
    await c.send("/result")
    assert "Тренировка завершена с пропусками" in await text(c)


@pytest.mark.parametrize("scope", ["workout", "slot"])
async def test_comments_create_edit_cancel_delete_and_isolation(database, scope):
    c = DeliveryClient(database)
    await c.build((("15",),))
    await c.launch()
    original = (await rows(database, workout))[0]
    original_slots, original_sets = (
        await rows(database, work_slot),
        await rows(database, work_set),
    )
    if scope == "slot":
        await c.press(1, "Ещё действия")
    label = (
        "Комментарий к упражнению" if scope == "slot" else "Комментарий к тренировке"
    )
    await c.click(label)
    await c.send("Личная заметка\nВторая строка")
    await c.click("Сохранить комментарий")
    assert (await rows(database, work_note))[0][
        "text"
    ] == "Личная заметка\nВторая строка"
    await c.click(label)
    await c.send("Другая заметка")
    await c.click("Назад")
    assert (await rows(database, work_note))[0]["version"] == 1
    await c.click(label)
    await c.send("Изменено")
    await c.click("Сохранить комментарий")
    await c.click(label)
    await c.click("Удалить комментарий")
    await c.click("Да, удалить комментарий")
    note = (await rows(database, work_note))[0]
    assert note["text"] is None and note["version"] == 3
    journal = [
        e
        for e in await rows(database, event)
        if e["reason"] in {"reports.note_save", "reports.note_delete"}
    ]
    assert [
        (e["context"]["expected_revision"], e["context"]["result_revision"])
        for e in journal
    ] == [(0, 1), (1, 2), (2, 3)]
    current = (await rows(database, workout))[0]
    for key in ("started_at", "ended_at", "pending_count", "status"):
        assert current[key] == original[key]
    assert await rows(database, work_slot) == original_slots
    assert await rows(database, work_set) == original_sets
    assert any(
        e["reason"] == "reports.cancelled" and e["outcome"] == "cancelled"
        for e in await rows(database, event)
    )
    assert (await rows(database, workout))[0]["status"] == "active"
    assert all(
        "Личная заметка" not in json.dumps(e["context"], ensure_ascii=False)
        for e in await rows(database, event)
    )
    await c.send("История тренировок", user=202)
    assert "Круговая" not in (await c.current(202))[0].text


@pytest.mark.parametrize(
    "kind,label,started",
    [
        ("month", "Месяц", datetime(2026, 11, 30, 20, 55, tzinfo=UTC)),
        ("year", "Год", datetime(2026, 12, 31, 20, 55, tzinfo=UTC)),
        ("week", "Неделя", datetime(2026, 12, 6, 20, 55, tzinfo=UTC)),
    ],
)
async def test_acceptance_39_calendar_start_zone_and_period_buttons(
    database, kind, label, started
):
    c = DeliveryClient(database)
    c.clock.value = started - timedelta(days=1)
    await c.build((("10",),))
    await c.click("Начать тренировку")
    c.clock.value = started
    await c.click("Все сразу")
    c.clock.value = started + timedelta(minutes=15)
    await c.press(1, "→ 1.")
    await c.send("Настройки")
    await c.click("Часовой пояс IANA")
    await c.send("Europe/Moscow")
    await c.send("Моя статистика")
    await c.click(label)
    assert "Завершено 0 тренировок" in await text(c)
    await c.click("Назад по периоду")
    assert "Завершено 1 тренировок за 15 мин" in await text(c)
    await c.click("Вперёд")
    assert "Завершено 0 тренировок" in await text(c)
    await c.click("Сейчас")
    await c.send("Настройки")
    await c.click("Часовой пояс IANA")
    await c.send("UTC")
    await c.send("Моя статистика")
    await c.click(label)
    assert "Завершено 1 тренировок за 15 мин" in await text(c)


async def test_acceptance_40_interrupted_and_empty_are_separate_from_completed(
    database,
):
    c = DeliveryClient(database)
    await c.build((("10", "5"),))
    await c.launch()
    await c.press(1, "→ 1.")
    await c.click("Прервать")
    await c.click("Да, прервать")
    await previous_run(c)
    for _ in range(2):
        await c.press(1, "Пропустить")
        await c.click("Да, пропустить")
    await c.send("Моя статистика")
    assert "Завершено 0 тренировок" in await text(c)
    assert "Прервано: 1. Без выполненных подходов: 1" in await text(c)
    assert "рекордов — 0" in await text(c)
    await c.send("История тренировок")
    assert "Прервана" in await text(c) and "Нет выполненных подходов" in await text(c)
    summaries = [j for j in await rows(database, outbox) if j["kind"] == "summary"]
    assert len(summaries) == 2 and not any(
        "Поздравляем" in j["text"] for j in summaries
    )


async def test_previous_result_groups_shared_exercise_and_excludes_interrupted(
    database,
):
    c = DeliveryClient(database)
    await c.build((("10",),))
    await c.click("Добавить упражнение")
    await c.click("Выбрать из моих упражнений")
    await c.click("№1. A")
    await c.click("12")
    await c.click("Сохранить")
    await c.launch()
    await c.press(1, "→ 1.")
    await c.press(2, "→ 1.")
    first = (await rows(database, workout))[0]
    await previous_run(c)
    await actual(c, 1, "99")
    await c.click("Прервать")
    await c.click("Да, прервать")
    await c.new_program("Другая программа")
    await c.click("Добавить упражнение")
    await c.click("Выбрать из моих упражнений")
    await c.click("№1. A")
    await c.click("15")
    await c.click("Сохранить")
    await c.new_exercise("A")
    await c.click("10")
    await c.click("Сохранить")
    await c.launch()
    assert "В прошлый раз" not in (await c.position(2))[0].text
    card_text = (await c.position(1))[0].text
    assert "Позиция 1. A: 10" in card_text and "Позиция 2. A: 12" in card_text
    assert "99" not in card_text
    await c.press(1, "Весь результат")
    assert "Позиция 2. A: 12" in await text(c)
    active = next(w for w in await rows(database, workout) if w["status"] == "active")
    async with database.begin() as conn:
        owner = (await conn.execute(sa.select(account))).mappings().one()
        entry = await ReportsRepository(Workouts(conn, owner, c.clock.now())).previous(
            active, (await rows(database, work_slot))[0]["exercise_id"]
        )
        assert entry[0]["id"] == first["id"]


async def test_history_full_text_pages_and_statistics_exercise_buttons(database):
    c = DeliveryClient(database)
    values = tuple(f"{n} на каждую ногу, полный исходный текст" for n in range(1, 41))
    await c.build((values,))
    await c.launch()
    for number in range(1, 41):
        await c.press(1, f"→ {number}.")
    await c.send("/result")
    content = []
    for _ in range(20):
        message, _ = await c.current()
        assert len(message.text.encode("utf-16-le")) // 2 <= 4096
        content.append(message.text)
        labels = [b["text"] for row in message.keyboard["inline_keyboard"] for b in row]
        if "➡️ Далее" not in labels:
            break
        await c.click("Далее")
    else:
        pytest.fail("Навигация итога должна закончиться")
    assert len(content) > 1
    summary = next(j for j in await rows(database, outbox) if j["kind"] == "summary")
    message_id = next(
        identifier
        for (chat, identifier), message in c.transport.messages.items()
        if chat == 101 and message.keyboard == summary["keyboard"]
    )
    token = summary["keyboard"]["inline_keyboard"][0][0]["callback_data"]
    await c.update(c.callback(token, message_id))
    assert "Тренировка завершена" in await text(c)

    for value in values:
        assert any(value in page for page in content)
    await c.send("Моя статистика")
    await c.click("По упражнениям")
    await c.click("A")
    assert "Лучший вес: нет данных" in await text(c)
    await c.send("История тренировок", user=202)
    assert "Круговая" not in (await c.current(202))[0].text
    token, message_id = await c.button("Назад к статистике")
    await c.update(c.callback(token, message_id, user=202))
    assert "Круговая" not in (await c.current(202))[0].text


async def test_empty_period_units_and_input_validation_preserve_note(database):
    c = DeliveryClient(database)
    await c.send("Моя статистика")
    empty = await text(c)
    assert "Выполнение плана — нет данных." in empty
    assert "Объём с весом — нет данных в" in empty
    assert "нет данных%" not in empty and "нет данных кг" not in empty
    await c.build((("10",),))
    await c.launch()
    await c.click("Комментарий к тренировке")
    for value in ("", "а" * 501):
        await c.send(value)
        assert not await rows(database, work_note)
    await c.send("Начать тренировку")
    await c.click("Сохранить комментарий")
    assert (await rows(database, work_note))[0]["text"] == "Начать тренировку"
    await c.click("Комментарий к тренировке")
    payload = {
        "update_id": next(c.updates),
        "message": {
            "message_id": 303,
            "date": 1800000000,
            "from": {"id": 101, "is_bot": False, "first_name": "Синтетика"},
            "chat": {"id": 101, "type": "private"},
            "photo": [
                {
                    "file_id": "synthetic",
                    "file_unique_id": "synthetic",
                    "width": 1,
                    "height": 1,
                }
            ],
        },
    }
    await c.update(payload)
    assert (await rows(database, work_note))[0]["text"] == "Начать тренировку"
    await c.send("Мои программы")
    await c.click("Сохранить комментарий")
    assert (await rows(database, work_note))[0]["text"] == "Мои программы"


async def test_migration_t_to_r_preserves_facts_and_repeated_upgrade(database):
    from alembic import command

    from gymbot.storage.migrate import alembic_config, upgrade

    c = DeliveryClient(database)
    await c.build((("15",),))
    await c.launch()
    await c.press(1, "→ 1.")
    before = await rows(database, work_set)
    async with database.begin() as conn:
        await conn.run_sync(
            lambda sync: command.downgrade(alembic_config(sync), "0004_delivery")
        )
    await upgrade(database)
    await upgrade(database)
    assert await rows(database, work_set) == before
    await c.send("/result")
    await c.click("Комментарий к тренировке")
    await c.send("После обновления")
    await c.click("Сохранить комментарий")
    await upgrade(database)
    async with database.begin() as conn:
        await conn.run_sync(
            lambda sync: command.downgrade(alembic_config(sync), "0005_reports")
        )
    await upgrade(database)
    await upgrade(database)
    assert (await rows(database, work_note))[0]["text"] == "После обновления"
    assert await rows(database, work_set) == before


async def test_negative_interval_diagnostic_and_record_recompute_events(database):
    c = DeliveryClient(database)
    await c.build((("10", "12"),))
    await c.launch()
    await c.press(1, "→ 1.")
    await c.press(1, "→ 2.")
    items = sorted(await rows(database, work_set), key=lambda i: i["position"])
    async with database.begin() as conn:
        await conn.execute(
            work_set.update()
            .where(work_set.c.id == items[1]["id"])
            .values(credited_at=items[0]["credited_at"] - timedelta(seconds=1))
        )
    await c.send("/result")
    assert "Отрицательных интервалов исключено: 1" in await text(c)
    assert any(
        e["type"] == "report.negative_interval" for e in await rows(database, event)
    )
    await c.click("1. A")
    await c.click("Исправить №1")
    await c.send("15")
    await c.click("Подтвердить правку")
    assert any(e["type"] == "records.recomputed" for e in await rows(database, event))


async def test_earlier_ui_correction_recomputes_two_later_workouts(database):
    c = DeliveryClient(database)
    c.clock.value = datetime(2026, 12, 1, 10, tzinfo=UTC)
    await c.build((("8(80кг)",),))
    await c.launch()
    await c.press(1, "→ 1.")
    for day, value in ((2, "10(80кг)"), (3, "11(80кг)")):
        c.clock.value = datetime(2026, 12, day, 10, tzinfo=UTC)
        await previous_run(c)
        await actual(c, 1, value)
    data = await entries(c)
    first = min(data, key=lambda e: e[0]["started_at"])[0]
    assert sum(map(len, records(data).values())) == 4
    await c.send("История тренировок")
    await c.click("01.12.2026")
    await c.click("1. A")
    await c.click("Исправить №1")
    await c.send("12(80кг)")
    await c.click("Подтвердить правку")
    assert not any(records(await entries(c)).values())
    await c.send("Моя статистика")
    assert "рекордов — 0" in await text(c)
    assert (
        next(w for w in await rows(database, workout) if w["id"] == first["id"])[
            "ended_at"
        ]
        == first["ended_at"]
    )


async def test_real_aiogram_history_note_and_late_correction(database):
    from gymbot.delivery.worker import Worker
    from gymbot.telegram.poller import Poller
    from tests.integration.bot_api import bot_api

    async with bot_api() as (transport, api):
        c = DeliveryClient(database)
        c.transport = transport
        c.poller = Poller(c.application, transport)
        c.worker = Worker(database, 999, transport, c.clock)
        await c.build((("12×2,5 кг",),))
        await c.launch()
        await c.press(1, "→ 1.")
        await c.send("История тренировок")
        await c.click("13.12.2026")
        await c.click("Комментарий к тренировке")
        await c.send("Синтетическая заметка HTTP")
        await c.click("Сохранить комментарий")
        assert "Синтетическая заметка HTTP" in await text(c)
        await c.click("1. A")
        await c.click("Исправить №1")
        await c.send("10×2,5 кг")
        await c.click("Подтвердить правку")
        await c.send("Моя статистика")
        assert "25 кг" in await text(c)
        assert "getUpdates" in api.methods and "answerCallbackQuery" in api.methods
        assert "editMessageText" in api.methods
        await c.worker.close()


async def test_history_confirmation_rejects_changed_fact_version(database):
    c = DeliveryClient(database)
    await c.build((("10",),))
    await c.launch()
    await c.press(1, "→ 1.")
    await c.send("/result")
    await c.click("1. A")
    await c.click("Исправить №1")
    await c.send("12")
    item = (await rows(database, work_set))[0]
    async with database.begin() as conn:
        owner = (await conn.execute(sa.select(account))).mappings().one()
        repo = Workouts(conn, owner, c.clock.now())
        work = await repo.get((await rows(database, workout))[0]["id"])
        slot = await repo.slot(work, item["slot_id"])
        await ReportsRepository(repo).correct(
            work, slot, item["id"], item["revision"], "15"
        )
    await c.click("Подтвердить правку")
    assert (await rows(database, work_set))[0]["actual_raw"] == "15"
    assert any(e["reason"] == "validation" for e in await rows(database, event))


@pytest.mark.parametrize("kind", ["note", "fact"])
async def test_report_input_preserves_unknown_slash_text(database, kind):
    c = DeliveryClient(database)
    await c.build((("10",),))
    await c.launch()
    if kind == "note":
        await c.click("Комментарий к тренировке")
    else:
        await c.press(1, "→ 1.")
        await c.send("/result")
        await c.click("1. A")
        await c.click("Исправить №1")
    value = "/слева дискомфорт"
    await c.send(value)
    assert value in await text(c)
    await c.click("Сохранить комментарий" if kind == "note" else "Подтвердить правку")
    saved = (await rows(database, work_note if kind == "note" else work_set))[0]
    assert saved["text" if kind == "note" else "actual_raw"] == value
    journal = [
        e
        for e in await rows(database, event)
        if e["reason"] == "reports." + kind + "_input"
    ]
    assert journal[-1]["type"] == "reports.input"


async def test_exercise_statistics_keep_slot_and_set_order_after_corrections(database):
    c = DeliveryClient(database)
    await c.build((("11", "22", "33"),))
    await c.click("Добавить упражнение")
    await c.click("Выбрать из моих упражнений")
    await c.click("№1. A")
    await c.click("Своё значение")
    await c.send("55")
    await c.click("Сохранить")
    await c.launch()
    for number in range(1, 4):
        await c.press(1, f"→ {number}.")
    await c.press(2, "→ 1.")
    for position, replacement in (("1. A", "44"), ("2. A", "66")):
        await c.send("/result")
        await c.click(position)
        await c.click("Исправить №1")
        await c.send(replacement)
        await c.click("Подтвердить правку")
    await c.send("Моя статистика")
    await c.click("По упражнениям")
    await c.click("A")
    assert "44 / 22 / 33 / 66" in await text(c)


async def test_historical_edit_refreshes_repeated_active_cards_and_keeps_live_keys(
    database,
):
    c = DeliveryClient(database)
    await c.build((("11",),))
    await c.click("Добавить упражнение")
    await c.click("Выбрать из моих упражнений")
    await c.click("№1. A")
    await c.click("Своё значение")
    await c.send("22")
    await c.click("Сохранить")
    await c.launch()
    await c.press(1, "→ 1.")
    await c.press(2, "→ 1.")
    await previous_run(c)
    keys = [await c.position_button(i, "→ 1.") for i in (1, 2)]
    active = next(w for w in await rows(database, workout) if w["status"] == "active")
    active_slots = [
        s for s in await rows(database, work_slot) if s["workout_id"] == active["id"]
    ]
    for position in (1, 2):
        await c.send("/result")
        await c.click(f"{position}. A")
        await c.click("Исправить №1")
        if position == 1:
            await c.send("23")
            await c.click("Подтвердить правку")
            for i in (1, 2):
                assert "Позиция 1. A: 23" in (await c.position(i))[0].text
            await c.click("Исправить №1")
        await c.click("Пометить пропущенным")
        await c.click("Да, пометить пропущенным")
    for i in (1, 2):
        assert "В прошлый раз" not in (await c.position(i))[0].text
        assert await c.position_button(i, "→ 1.") == keys[i - 1]
    assert [
        s for s in await rows(database, work_slot) if s["workout_id"] == active["id"]
    ] == active_slots
    current = next(w for w in await rows(database, workout) if w["id"] == active["id"])
    assert current["pending_count"] == active["pending_count"] == 2
    assert current["event_seq"] == active["event_seq"]
    await c.update(c.callback(*keys[0]))
    assert (
        next(w for w in await rows(database, workout) if w["id"] == active["id"])[
            "pending_count"
        ]
        == 1
    )
    assert await c.position_button(2, "→ 1.") == keys[1]


async def test_historical_skip_refreshes_active_card_to_earlier_source(database):
    c = DeliveryClient(database)
    await c.build((("11",),))
    await c.launch()
    await c.press(1, "→ 1.")
    await previous_run(c)
    await actual(c, 1, "22")
    await previous_run(c)
    assert "Позиция 1. A: 22" in (await c.position(1))[0].text
    await c.send("/result")
    await c.click("1. A")
    await c.click("Исправить №1")
    await c.click("Пометить пропущенным")
    await c.click("Да, пометить пропущенным")
    assert "Позиция 1. A: 11" in (await c.position(1))[0].text
    await c.press(1, "Весь результат")
    assert "Позиция 1. A: 11" in await text(c)


async def test_fitting_description_line_kept_whole_in_report(database):
    from gymbot.telegram.text_pages import units

    c = DeliveryClient(database)
    await c.new_program("План")
    line = ("а" + "\u0301" * 7) * 470
    assert units(line) == 3760
    await c.new_exercise("A", line)
    await c.click("15")
    await c.click("Сохранить")
    await c.launch()
    await c.press(1, "→ 1.")
    await c.send("/result")
    content = []
    for _ in range(10):
        message, _ = await c.current()
        assert units(message.text) <= 4096
        content.append(message.text)
        if not any(
            b["text"] == "➡️ Далее"
            for row in message.keyboard["inline_keyboard"]
            for b in row
        ):
            break
        await c.click("Далее")
    assert any(line in page for page in content)


async def test_history_cursor_stays_stable_when_new_workout_appears(database):
    from uuid import uuid4

    from gymbot.storage.schema import action_key

    c = DeliveryClient(database)
    await c.build((("10",),))
    await c.launch()
    await c.press(1, "→ 1.")
    for _ in range(10):
        await previous_run(c)
        await c.press(1, "→ 1.")
    expected = {str(w["id"]) for w in await rows(database, workout)}
    await c.send("История тренировок")

    async def visible_ids():
        message, _ = await c.current()
        keys = {k["token"]: k for k in await rows(database, action_key)}
        targets = [
            keys[b["callback_data"]]["payload"].get("target", {})
            for row in message.keyboard["inline_keyboard"]
            for b in row
            if b.get("callback_data") in keys
        ]
        return [
            s["workout_id"]
            for s in targets
            if s.get("view") == "reports" and s.get("step") == "detail"
        ]

    first_page = await visible_ids()
    assert len(first_page) == 8
    # Независимый импорт нового закрытого снимка между двумя запросами страниц.
    old = max(await rows(database, workout), key=lambda w: w["started_at"])
    new_id = uuid4()
    async with database.begin() as conn:
        start = c.clock.now() + timedelta(hours=1)
        await conn.execute(
            workout.insert().values(
                **dict(
                    old,
                    id=new_id,
                    started_at=start,
                    ended_at=start + timedelta(minutes=1),
                )
            )
        )
    await c.click("→")
    second_page = await visible_ids()
    assert not set(first_page) & set(second_page)
    assert set(first_page + second_page) == expected
    await c.click("←")
    assert await visible_ids() == first_page
    await c.send("История тренировок")
    assert (await visible_ids())[0] == str(new_id)
    async with database.connect() as conn:
        indexes = (
            (
                await conn.execute(
                    sa.text(
                        "SELECT indexname FROM pg_indexes "
                        "WHERE schemaname=current_schema()"
                    )
                )
            )
            .scalars()
            .all()
        )
    assert (
        "work_slot_exercise_workout" in indexes and "workout_program_history" in indexes
    )


async def test_active_history_refresh_keeps_card_page_and_page_key(database):
    c = DeliveryClient(database)
    await c.build((tuple(str(n) for n in range(11, 21)),))
    await c.launch()
    for number in range(1, 11):
        await c.press(1, f"→ {number}.")
    await previous_run(c)
    await c.press(1, "→")
    before = await c.position_button(1, "←")
    assert "9. 19" in (await c.position(1))[0].text
    await c.send("/result")
    await c.click("1. A")
    await c.click("Исправить №1")
    await c.send("23")
    await c.click("Подтвердить правку")
    assert "9. 19" in (await c.position(1))[0].text
    assert await c.position_button(1, "←") == before
    await c.update(c.callback(*before))
    assert "→ 1. 11" in (await c.position(1))[0].text


async def test_history_refresh_updates_waiting_first_card_without_new_send(database):
    c = DeliveryClient(database)
    await c.build((("11",),))
    await c.launch()
    await c.press(1, "→ 1.")
    await c.send("/start")
    c.autoflush = False
    await c.click("Повторить:")
    c.autoflush = True
    panels = await rows(database, work_card)
    pending = next(p for p in panels if p["message_id"] is None)
    async with database.begin() as conn:
        await conn.execute(
            outbox.update()
            .where(outbox.c.work_card_id == pending["id"])
            .values(available_at=c.clock.now() + timedelta(days=1))
        )
    await c.flush()
    jobs_before = [
        j for j in await rows(database, outbox) if j["work_card_id"] == pending["id"]
    ]
    await c.send("/result")
    await c.click("1. A")
    await c.click("Исправить №1")
    await c.send("23")
    await c.click("Подтвердить правку")
    jobs_after = [
        j for j in await rows(database, outbox) if j["work_card_id"] == pending["id"]
    ]
    assert len(jobs_before) == len(jobs_after) == 1
    assert jobs_after[0]["available_at"] == jobs_before[0]["available_at"]
    c.clock.value += timedelta(days=1)
    await c.flush()
    assert "Позиция 1. A: 23" in (await c.position(1))[0].text
    assert (
        len(
            [
                j
                for j in await rows(database, outbox)
                if j["work_card_id"] == pending["id"]
            ]
        )
        == 1
    )


async def test_first_card_inflight_refresh_repaints_known_binding_once(database):
    import asyncio

    c = DeliveryClient(database)
    await c.build((("11",),))
    await c.launch()
    await c.press(1, "→ 1.")
    await c.send("/start")
    c.autoflush = False
    await c.click("Повторить:")
    pending = next(
        p for p in await rows(database, work_card) if p["message_id"] is None
    )
    async with database.begin() as conn:
        await conn.execute(
            outbox.update()
            .where(outbox.c.work_card_id == pending["id"])
            .values(available_at=c.clock.now() + timedelta(days=1))
        )
    c.autoflush = True
    await c.flush()
    await c.send("/result")
    await c.click("1. A")
    await c.click("Исправить №1")
    await c.send("23")
    async with database.begin() as conn:
        await conn.execute(
            outbox.update()
            .where(outbox.c.work_card_id == pending["id"])
            .values(available_at=c.clock.now())
        )
    arrived, release = asyncio.Event(), asyncio.Event()
    original = c.transport.send

    async def blocked(message):
        if message.message_id is None and message.text.startswith("A\n"):
            arrived.set()
            await release.wait()
        return await original(message)

    c.transport.send = blocked
    c.clock.advance()
    before = len(c.transport.sent)
    task = asyncio.create_task(c.worker.run_once())
    try:
        await asyncio.wait_for(arrived.wait(), 2)
        c.autoflush = False
        await c.click("Подтвердить правку")
        release.set()
        assert await task
        c.autoflush = True
        await c.flush()
        assert "Позиция 1. A: 23" in (await c.position(1))[0].text
        assert (
            len(
                [
                    m
                    for m in c.transport.sent[before:]
                    if m.message_id is None and m.text.startswith("A\n")
                ]
            )
            == 1
        )
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


async def test_history_large_grapheme_name_respects_actual_page_prefix(database):
    c = DeliveryClient(database)
    name = ("а" + "\u0301" * 73) * 55
    await c.new_program(name)
    await c.new_exercise("A")
    await c.click("15")
    await c.click("Сохранить")
    await c.launch()
    await c.press(1, "→ 1.")
    await c.send("История тренировок")
    for _ in range(10):
        message, _ = await c.current()
        assert len(message.text.encode("utf-16-le")) // 2 <= 4096
        if not any(
            b["text"] == "Текст →"
            for row in message.keyboard["inline_keyboard"]
            for b in row
        ):
            break
        await c.click("Текст →")


async def test_error_notice_preserves_long_note_and_page_navigation(database):
    c = DeliveryClient(database)
    await c.build((("15",),))
    await c.launch()
    await c.click("Комментарий к тренировке")
    value = ("а" + "\u0301" * 8) * 449
    assert len(value) == 4041
    await c.send(value)
    await c.click("Сохранить комментарий")
    await c.click("Комментарий к тренировке")
    await c.send(" ")
    assert "Недопустимая длина" in await text(c)
    content = []
    for _ in range(10):
        message, _ = await c.current()
        assert len(message.text.encode("utf-16-le")) // 2 <= 4096
        content.append(message.text)
        if not any(
            b["text"] == "Текст →"
            for row in message.keyboard["inline_keyboard"]
            for b in row
        ):
            break
        await c.click("Текст →")
    assert any(value in page for page in content)
    assert (await rows(database, work_note))[0]["text"] == value
    await c.send(" ")
    assert "Недопустимая длина" in await text(c)
    assert len((await text(c)).encode("utf-16-le")) // 2 <= 4096
    await c.send("Исправлено")
    assert "Недопустимая длина" not in await text(c)
    await c.click("Сохранить комментарий")
    assert (await rows(database, work_note))[0]["text"] == "Исправлено"
