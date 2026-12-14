"""Экспорт истории через доставленные кнопки, PG17 и HTTP Bot API."""

import csv
from datetime import UTC, datetime, timedelta
from io import BytesIO, StringIO
from zipfile import ZipFile

import pytest
import sqlalchemy as sa

from gymbot.storage.schema import account, outbox, work_set
from tests.integration.test_home_navigation import client as client
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


async def open_export(c, plans=("8(7,5кг)", "30 сек", "до отказа")):
    c.clock.value = datetime(2026, 12, 12, 15, tzinfo=UTC)
    await c.build((plans,))
    async with c.engine.begin() as conn:
        await conn.execute(account.update().values(zone="Europe/Moscow"))
    await c.launch()
    for i in range(len(plans)):
        await c.press(1, f"→ {i + 1}.")
    await c.send("Моя статистика")
    await c.click("Экспорт результатов")


async def jobs(c):
    return [j for j in await rows(c.engine, outbox) if j["kind"] == "export"]


def csv_rows(data):
    return list(csv.reader(StringIO(data.decode("utf-8-sig")), delimiter=";"))


async def test_csv_snapshot_restart_owner_and_exact_delivery(client):
    c = client
    await open_export(c)
    token, mid = await c.button("CSV")
    await c.send("/start", user=202)
    await c.update(c.callback(token, mid, user=202))
    assert not await jobs(c)
    c.autoflush = False
    request = c.callback(token, mid)
    await c.update(request)
    assert await c.application.process_update(request) == "duplicate"
    await c.update(c.callback(token, mid))
    assert len(await jobs(c)) == 1
    snapshot = (await jobs(c))[0]["export_payload"]
    assert snapshot["rows"][0][9:12] == ["8", "7.5", "60"]
    async with c.engine.begin() as conn:
        await conn.execute(
            work_set.update()
            .where(work_set.c.position == 1)
            .values(actual_raw="9", reps=9, weight=None)
        )
    await c.restart()
    await c.flush()
    (job,) = await jobs(c)
    assert job["status"] == "sent" and "rows" not in job["export_payload"]
    sent = c.transport.messages[(101, job["message_id"])]
    assert sent.filename == "results.csv" and sent.document
    data = csv_rows(sent.document)
    assert len(data) == 4
    assert data[1][1] == "Europe/Moscow"
    assert data[1][9:12] == ["8", "7,5", "60"]
    assert data[2][12] == "30" and data[3][9:13] == ["", "", "", ""]
    if c.api:
        assert c.api.methods.count("sendDocument") == 1
        assert c.api.documents == [(101, "results.csv", sent.document)]


async def test_xlsx_from_same_rows_and_pending_dedup(client):
    c = client
    await open_export(c, ("10",))
    c.autoflush = False
    await c.click("Excel (XLSX)")
    c.clock.advance()
    await c.worker.run_once()  # Доставить свежую панель, оставив документ в очереди.
    assert not any(m.document for m in c.transport.sent)
    await c.click("Excel (XLSX)")
    from gymbot.storage.schema import event

    assert any(
        e["reason"] == "reports.export_pending" for e in await rows(c.engine, event)
    )
    assert len(await jobs(c)) == 1
    await c.flush()
    (job,) = await jobs(c)
    sent = c.transport.messages[(101, job["message_id"])]
    assert sent.filename == "results.xlsx"
    with ZipFile(BytesIO(sent.document)) as z:
        sheet = z.read("xl/worksheets/sheet1.xml").decode()
        assert '<c r="J2"><v>10</v></c>' in sheet


async def test_empty_and_frozen_period(client):
    c = client
    await open_export(c, ("10",))
    c.clock.value = datetime(2027, 1, 1, tzinfo=UTC)
    await c.click("CSV")
    assert len(await jobs(c)) == 1
    await c.click("Назад к статистике")
    await c.click("Экспорт результатов")
    await c.click("CSV")
    assert "нет подходов" in (await c.current())[0].text
    assert len(await jobs(c)) == 1


@pytest.mark.parametrize(
    "outcome,expected",
    [("429", "sent"), ("403", "failed"), ("disconnect", "uncertain")],
)
async def test_document_delivery_errors(client, monkeypatch, outcome, expected):
    from gymbot.telegram.transport import (
        PermanentRefusal,
        TemporaryRefusal,
        UnknownDelivery,
    )

    c = client
    await open_export(c, ("10",))
    attempts = []
    if c.api:
        c.api.document_outcomes.append(
            {
                "429": {
                    "ok": False,
                    "error_code": 429,
                    "description": "Too Many Requests",
                    "parameters": {"retry_after": 5},
                },
                "403": {"ok": False, "error_code": 403, "description": "Forbidden"},
                "disconnect": "disconnect",
            }[outcome]
        )
    else:
        original = c.transport.send

        async def send(message):
            if message.document:
                attempts.append(c.clock.now())
                if len(attempts) == 1:
                    raise {
                        "429": TemporaryRefusal(5),
                        "403": PermanentRefusal(),
                        "disconnect": UnknownDelivery(),
                    }[outcome]
            return await original(message)

        monkeypatch.setattr(c.transport, "send", send)
    await c.click("CSV")
    c.clock.value += timedelta(minutes=2)
    await c.restart()
    await c.flush()
    (job,) = await jobs(c)
    assert job["status"] == expected and "rows" not in job["export_payload"]
    assert len(c.api.documents if c.api else attempts) == (2 if outcome == "429" else 1)
    if outcome == "429" and not c.api:
        assert attempts[1] - attempts[0] >= timedelta(seconds=5)
    if outcome != "429":
        assert any(
            "файл результатов" in m.text or "файл" in m.text
            for m in c.transport.sent
            if not m.document
        )


async def test_admitted_lease_expiry_notifies_without_resending(client):
    from tests.integration.admission import admitted_claim

    c = client
    await open_export(c, ("10",))
    c.autoflush = False
    await c.click("CSV")
    c.clock.advance()
    await c.worker.run_once()  # Сначала актуальная панель, затем новый документ.
    c.clock.advance()
    claim = await c.worker._claim()
    assert claim["kind"] == "export"
    await admitted_claim(c.worker, claim)
    c.clock.value += timedelta(seconds=31)
    await c.worker._maintain()
    await c.flush()
    assert (await jobs(c))[0]["status"] == "uncertain"
    assert not any(m.document for m in c.transport.sent)
    assert any("Неизвестно, доставлен ли файл" in m.text for m in c.transport.sent)


async def test_erase_removes_snapshot_and_notice(client, tmp_path):
    from gymbot.operations.erasure import ErasureLedger, erase

    c = client
    await open_export(c, ("10",))
    c.autoflush = False
    await c.click("CSV")
    ledger = ErasureLedger(tmp_path / "ledger", b"E" * 32)
    ledger.initialize()
    async with c.engine.begin() as conn:
        owner = (await conn.execute(sa.select(account))).mappings().one()
        await erase(conn, owner, ledger, c.clock.now())
    await c.flush()
    assert not await jobs(c)
    assert not any(m.document for m in c.transport.sent)


async def test_resource_limits_are_visible_without_truncation(client, monkeypatch):
    from gymbot.reports import export_data, export_files

    c = client
    await open_export(c, ("10", "5"))
    monkeypatch.setattr(export_data, "MAX_ROWS", 1)
    await c.click("CSV")
    assert "меньший период" in (await c.current())[0].text
    assert not await jobs(c)
    monkeypatch.setattr(export_data, "MAX_ROWS", 10000)
    monkeypatch.setattr(export_data, "MAX_SNAPSHOT_BYTES", 1100)
    await c.click("CSV")
    assert "объём текста" in (await c.current())[0].text
    assert not await jobs(c)
    monkeypatch.setattr(export_data, "MAX_SNAPSHOT_BYTES", 8 * 1024 * 1024)

    def invalid(*args):
        raise ValueError("synthetic cell error")

    monkeypatch.setattr(export_files, "render_export", invalid)
    await c.click("Excel (XLSX)")
    assert (await jobs(c))[0]["status"] == "failed"
    assert "rows" not in (await jobs(c))[0]["export_payload"]
    assert not any(m.document for m in c.transport.sent)
    assert any("Не удалось подготовить" in m.text for m in c.transport.sent)


async def test_two_owners_equal_names_extra_plan_and_fresh_skip(client):
    from gymbot.storage.schema import work_slot
    from tests.integration.test_pilot import build_user

    c = client
    await open_export(c, ("10", "5"))
    await build_user(c, 202, ["15"])
    await c.press(1, "→ 1.", user=202)
    async with c.engine.begin() as conn:
        owner = await conn.scalar(
            sa.select(account.c.id).where(account.c.telegram_user_id == 101)
        )
        slot = await conn.scalar(
            sa.select(work_slot.c.id).where(work_slot.c.owner_id == owner)
        )
        await conn.execute(
            work_set.update()
            .where(work_set.c.slot_id == slot, work_set.c.position == 1)
            .values(origin="extra", plan_raw="15", actual_raw="12", reps=12)
        )
        await conn.execute(
            work_set.update()
            .where(work_set.c.slot_id == slot, work_set.c.position == 2)
            .values(status="skipped", actual_raw=None, reps=None, weight=None)
        )
        await conn.execute(work_slot.update().values(name="Одинаковые"))
    await c.click("CSV")
    job = (await jobs(c))[0]
    result = csv_rows(c.transport.messages[(101, job["message_id"])].document)
    assert len(result) == 3
    assert result[1][6:9] == ["15", "12", "Выполнен (дополнительно)"]
    assert result[2][7:13] == ["", "Пропуск", "", "", "", ""]
    assert not any(
        m.document for (chat, _), m in c.transport.messages.items() if chat == 202
    )


async def test_excel_cell_limit_is_explicit_and_csv_preserves_text(client):
    c = client
    await open_export(c, ("10",))
    long = "а" * 32768
    async with c.engine.begin() as conn:
        await conn.execute(work_set.update().values(plan_raw=long))
    await c.click("Excel (XLSX)")
    assert "32 767" in (await c.current())[0].text
    assert not await jobs(c)
    await c.click("CSV")
    job = (await jobs(c))[0]
    assert (
        csv_rows(c.transport.messages[(101, job["message_id"])].document)[1][6] == long
    )


@pytest.mark.parametrize(
    "revision", ["0011_exercise_chart", "0012_results_export", "0013_program_sharing"]
)
async def test_real_archives_and_restore_fence_export(client, tmp_path, revision):
    from alembic import command

    from gymbot.delivery.worker import Worker
    from gymbot.operations.backup import backup, restore
    from gymbot.operations.erasure import ErasureLedger
    from gymbot.storage.migrate import alembic_config
    from gymbot.telegram.transport import MemoryTransport
    from tests.integration.test_pilot import empty_target

    c = client
    await open_export(c, ("10",))
    if revision != "0011_exercise_chart":
        c.autoflush = False
        await c.click("CSV")
    await c.worker.close()
    if revision != "0013_program_sharing":
        async with c.engine.begin() as conn:
            await conn.run_sync(
                lambda sync: command.downgrade(alembic_config(sync), revision)
            )
    ledger = ErasureLedger(tmp_path / "ledger", b"E" * 32)
    ledger.initialize()
    archive = tmp_path / "synthetic.enc"
    await backup(c.engine, archive, b"B" * 32, c.clock.now())
    async with empty_target(c.engine) as (target, _):
        report = await restore(target, archive, b"B" * 32, ledger, c.clock.now())
        assert report["revision"] == revision
        async with target.connect() as conn:
            assert (
                await conn.scalar(sa.text("SELECT version_num FROM alembic_version"))
                == "0013_program_sharing"
            )
        restored = await rows(target, outbox)
        exports = [j for j in restored if j["kind"] == "export"]
        assert len(exports) == int(revision != "0011_exercise_chart")
        assert all(
            j["status"] == "suppressed_restore" and "rows" not in j["export_payload"]
            for j in exports
        )
        wire = MemoryTransport()
        worker = Worker(target, 999, wire, c.clock)
        try:
            await worker.run_once()
            assert not any(m.document for m in wire.sent)
        finally:
            await worker.close()


async def test_actual_ui_correction_and_exact_large_decimal(client):
    from decimal import Decimal

    c = client
    await open_export(c, ("10",))
    await c.send("/result")
    await c.click("1. A")
    await c.click("Исправить №1")
    await c.send("8(7,5кг)")
    await c.click("Подтвердить правку")
    await c.send("Моя статистика")
    await c.click("Экспорт результатов")
    await c.click("CSV")
    job = (await jobs(c))[0]
    result = csv_rows(c.transport.messages[(101, job["message_id"])].document)
    assert result[1][6:8] == ["10", "8(7,5кг)"]
    assert result[1][9:12] == ["8", "7,5", "60"]
    raw = "1234567890123456789012345678901234567890"
    async with c.engine.begin() as conn:
        await conn.execute(
            work_set.update().values(
                reps=Decimal(raw), weight=Decimal("7.5"), actual_raw=raw + "(7,5кг)"
            )
        )
    await c.click("CSV")
    job = next(j for j in await jobs(c) if j["id"] != job["id"])
    result = csv_rows(c.transport.messages[(101, job["message_id"])].document)
    assert result[1][9:12] == [raw, "7,5", str(int(raw) * 15 // 2)]


async def test_statistics_period_survives_month_change_before_export(client):
    c = client
    await open_export(c, ("10",))
    await c.click("Назад к статистике")
    c.clock.value = datetime(2027, 1, 1, tzinfo=UTC)
    await c.click("Экспорт результатов")
    assert "2026-12-01" in (await c.current())[0].text
    await c.click("CSV")
    assert len(await jobs(c)) == 1


async def test_worker_reads_one_snapshot_only_and_keeps_complete_document(client):
    c = client
    await open_export(c, ("10",))
    c.autoflush = False
    await c.click("CSV")
    (job,) = await jobs(c)
    payload = job["export_payload"]
    payload["rows"][0][2] = "А" * 500000
    async with c.engine.begin() as conn:
        await conn.execute(
            outbox.update()
            .where(outbox.c.id == job["id"])
            .values(export_payload=payload)
        )
    payload_reads = []

    def observe(conn, cursor, statement, parameters, context, executemany):
        if cursor.description:
            names = {description[0] for description in cursor.description}
            if names & {"export_payload", "chart_payload"}:
                payload_reads.append(names)

    sa.event.listen(c.engine.sync_engine, "after_cursor_execute", observe)
    try:
        await c.flush()
    finally:
        sa.event.remove(c.engine.sync_engine, "after_cursor_execute", observe)
    assert len(payload_reads) == 1
    sent = c.transport.messages[(101, (await jobs(c))[0]["message_id"])]
    # csv.reader имеет небольшой глобальный предел поля: проверяем байты напрямую.
    assert ("А" * 500000).encode() in sent.document
    assert "rows" not in (await jobs(c))[0]["export_payload"]
