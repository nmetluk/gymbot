"""Явный запрос графика, настоящий multipart и семантика outbox."""

from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest
import sqlalchemy as sa
from PIL import Image

from gymbot.operations.erasure import ErasureLedger, erase
from gymbot.reports.exercise_chart import load_series
from gymbot.reports.repository import ReportsRepository
from gymbot.storage.schema import account, exercise, outbox, work_set
from gymbot.workouts.repository import Workouts
from tests.integration.test_home_navigation import client as client
from tests.integration.test_home_navigation import labels
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


async def open_chart(c, plans=("12", "8(35кг)", "2 минут")):
    c.clock.value = datetime(2026, 12, 12, 15, tzinfo=UTC)
    await c.build((plans,))
    async with c.engine.begin() as conn:
        await conn.execute(account.update().values(zone="Europe/Moscow"))
    await c.launch()
    for i in range(len(plans)):
        await c.press(1, f"→ {i + 1}.")
    await c.send("Моя статистика")
    await c.click("По упражнениям")
    await c.click("A")
    await c.click("График")
    return await c.current()


async def jobs(c):
    return [j for j in await rows(c.engine, outbox) if j["kind"] == "chart"]


async def test_chart_navigation_data_png_and_idempotency(client):
    c = client
    menu, mid = await open_chart(c)
    assert "01.12.2026 — 01.01.2027" in menu.text
    assert "Europe/Moscow" in menu.text and len(labels(menu)) >= 4
    assert not await jobs(c)
    key, mid = await c.button("Максимальная длительность")
    await c.send("/start", user=202)
    await c.update(c.callback(key, mid, user=202))
    await c.update(c.callback(key, mid + 100))
    assert not await jobs(c)
    c.autoflush = False
    tap = c.callback(key, mid)
    await c.update(tap)
    assert await c.application.process_update(tap) == "duplicate"
    await c.restart()
    c.autoflush = True
    await c.flush()
    (job,) = await jobs(c)
    assert job["chart_payload"]["points"][0][1] == "120" and job["status"] == "sent"
    wire = c.transport.messages[(101, job["message_id"])]
    assert "Максимальная длительность (с)" in wire.text
    with Image.open(BytesIO(wire.photo)) as png:
        assert png.format == "PNG" and png.width >= 700
        png.verify()
    if c.api:
        assert (
            c.api.photos == [(101, wire.photo)]
            and c.api.methods.count("sendPhoto") == 1
        )
    exact, same = await c.current()
    assert same > job["message_id"] > mid
    assert "одна точка" in exact.text and "120 с" in exact.text
    await c.update(c.callback(key, mid))
    assert len(await jobs(c)) == 1
    await c.click("Назад")
    await c.click("Лучший подход без веса")
    assert "12 повт." in (await c.current())[0].text
    await c.click("Назад")
    await c.click("Максимальный рабочий вес")
    assert "35 кг" in (await c.current())[0].text
    await c.click("Назад")
    await c.click("Назад")
    assert "Лучший вес" in (await c.current())[0].text


async def test_chart_no_recognized_values(client):
    c = client
    menu, _ = await open_chart(c, ("до отказа",))
    assert "нет распознанных значений" in menu.text
    assert not any("Максимальн" in label for label in labels(menu))
    assert not await jobs(c)


@pytest.mark.parametrize(
    "outcome,expected",
    [("429", "sent"), ("disconnect", "uncertain"), ("403", "failed")],
)
async def test_photo_transport_outcomes(client, outcome, expected, monkeypatch):
    from gymbot.telegram.transport import (
        PermanentRefusal,
        TemporaryRefusal,
        UnknownDelivery,
    )

    c = client
    await open_chart(c, ("10",))
    attempts = []
    if c.api:
        c.api.photo_outcomes.append(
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
        send = c.transport.send

        async def fail(msg):
            if msg.photo is not None:
                attempts.append(c.clock.now())
                if len(attempts) == 1:
                    raise {
                        "429": TemporaryRefusal(5),
                        "disconnect": UnknownDelivery(),
                        "403": PermanentRefusal(),
                    }[outcome]
            return await send(msg)

        monkeypatch.setattr(c.transport, "send", fail)
    await c.click("Лучший подход без веса")
    c.clock.value += timedelta(minutes=2)
    await c.restart()
    await c.flush()
    (job,) = await jobs(c)
    assert job["status"] == expected
    assert len(c.api.photos if c.api else attempts) == (2 if outcome == "429" else 1)
    if outcome == "429" and not c.api:
        assert attempts[1] - attempts[0] >= timedelta(seconds=5)


async def test_erase_removes_queued_chart(client, tmp_path):
    c = client
    await open_chart(c, ("10",))
    c.autoflush = False
    await c.click("Лучший подход без веса")
    assert (await jobs(c))[0]["status"] == "queued"
    ledger = ErasureLedger(tmp_path / "ledger.jsonl", b"E" * 32)
    ledger.initialize()
    async with c.engine.begin() as conn:
        owner = (await conn.execute(sa.select(account))).mappings().one()
        await erase(conn, owner, ledger, c.clock.now())
    await c.flush()
    assert not await jobs(c) and not any(m.photo for m in c.transport.sent)


async def test_chart_isolated_and_fresh_fact(client):
    c = client
    await open_chart(c, ("10",))
    await c.send("/start", user=202)
    start = datetime(2026, 12, 1, tzinfo=UTC)
    end = datetime(2027, 1, 1, tzinfo=UTC)
    async with c.engine.begin() as conn:
        owners = (
            (
                await conn.execute(
                    sa.select(account).order_by(account.c.telegram_user_id)
                )
            )
            .mappings()
            .all()
        )
        entry = await conn.scalar(sa.select(exercise.c.id))
        repo = ReportsRepository(Workouts(conn, owners[0], c.clock.now()))
        foreign = ReportsRepository(Workouts(conn, owners[1], c.clock.now()))
        assert not (await load_series(foreign, entry, start, end, "UTC")).points
        assert (await load_series(repo, entry, start, end, "UTC")).values("reps")[0][
            1
        ] == 10
        await conn.execute(work_set.update().values(actual_raw="8", reps=8))
    await c.click("Лучший подход без веса")
    assert "8 повт." in (await c.current())[0].text


async def test_two_positions_grouped_by_id_and_homonym_excluded(client):
    from gymbot.storage.schema import work_slot, workout

    c = client
    await c.new_program("План")
    await c.new_exercise("Жим")
    await c.add_save(("10",))
    await c.click("Добавить упражнение")
    await c.click("Выбрать из моих упражнений")
    await c.click("Жим")
    await c.add_save(("15",))
    await c.new_exercise("Жим")
    await c.send("99")
    await c.click("Сохранить")
    await c.launch()
    async with c.engine.begin() as conn:
        slots = sorted(await rows(c.engine, work_slot), key=lambda s: s["position"])
        first, second, homonym = [s["exercise_id"] for s in slots]
        assert first == second != homonym
        owner = (await conn.execute(sa.select(account))).mappings().one()
        repo = ReportsRepository(Workouts(conn, owner, c.clock.now()))
        bounds = (
            c.clock.now() - timedelta(days=1),
            c.clock.now() + timedelta(days=1),
            "UTC",
        )
        assert not (await load_series(repo, first, *bounds)).points
    for pos in (1, 2, 3):
        await c.press(pos, "→ 1.")
    async with c.engine.begin() as conn:
        repo = ReportsRepository(Workouts(conn, owner, c.clock.now()))
        series = await load_series(repo, first, *bounds)
        assert len(series.points) == 1 and series.points[0].done_sets == 2
        assert series.values("reps")[0][1] == 15
        assert (await load_series(repo, homonym, *bounds)).values("reps")[0][1] == 99
        await conn.execute(workout.update().values(status="interrupted"))
        assert not (await load_series(repo, first, *bounds)).points


async def test_deletion_during_render_prevents_photo(client, tmp_path, monkeypatch):
    import asyncio
    import threading

    from gymbot.reports import exercise_chart

    c = client
    await open_chart(c, ("10",))
    c.autoflush = False
    await c.click("Лучший подход без веса")
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()

    def blocked(payload):
        loop.call_soon_threadsafe(started.set)
        if not release.wait(10):
            raise RuntimeError("Тест не освободил render")
        return b"PNG"

    monkeypatch.setattr(exercise_chart, "render_png", blocked)

    async def pump():
        for _ in range(50):
            c.clock.advance()
            await c.worker.run_once()
            if started.is_set():
                break

    task = asyncio.create_task(pump())
    try:
        await asyncio.wait_for(started.wait(), 5)
        ledger = ErasureLedger(tmp_path / "ledger", b"E" * 32)
        ledger.initialize()
        async with c.engine.begin() as conn:
            owner = (await conn.execute(sa.select(account))).mappings().one()
            await erase(conn, owner, ledger, c.clock.now())
    finally:
        release.set()
        await task
    await c.flush()
    assert not await jobs(c) and not any(m.photo for m in c.transport.sent)
