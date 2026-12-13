"""Доставка итога, адресная уборка и новое меню внизу чата."""

from datetime import timedelta

import pytest

from gymbot.__main__ import synthetic_update
from gymbot.operations.recovery import fence
from gymbot.storage.schema import outbox, work_revision
from gymbot.telegram.text_pages import units
from gymbot.telegram.transport import UnknownDelivery
from tests.integration.test_home_navigation import client as client
from tests.integration.test_home_navigation import labels
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


def deleted(c):
    return set(c.api.deletes if c.api else c.transport.deleted)


async def finish(c):
    await c.new_program("🔥 <План>&")
    await c.new_exercise("Жим", "📊 Выполнение")
    await c.add_save(("15",))
    await c.launch()
    old = (await c.position(1))[1]
    await c.send("/resume")
    fresh = (await c.position(1))[1]
    await c.press(1, "→ 1.")
    return old, fresh


async def test_summary_entities_home_and_exact_cleanup(client):
    c = client
    await c.send("/start", user=202)
    spare = (await c.current(202))[1]
    old, fresh = await finish(c)
    previous_menu = (await c.current())[1]
    summary = next(j for j in await rows(c.engine, outbox) if j["kind"] == "summary")
    mid = summary["message_id"]
    message = c.transport.messages[(101, mid)]
    assert old != fresh and {(101, old), (101, fresh)} <= deleted(c)
    assert {(202, spare), (101, previous_menu), (101, mid)}.isdisjoint(deleted(c))
    assert labels(message) == ["📊 Весь результат", "🏠 На главную"]
    assert "🔥 <План>&" in message.text and "План: 15; факт: 15" in message.text
    raw = message.text.encode("utf-16-le")
    bold = [
        raw[2 * e["offset"] : 2 * (e["offset"] + e["length"])].decode("utf-16-le")
        for e in message.entities
        if e["type"] == "bold"
    ]
    assert bold[0] == "Поздравляем! Тренировка завершена"
    assert bold.count("📊 Выполнение") == 1
    assert units(message.text) <= 4096
    key = message.keyboard["inline_keyboard"][0][1]["callback_data"]
    tap = c.callback(key, mid)
    await c.update(tap)
    assert await c.application.process_update(tap) == "duplicate"
    menu, menu_id = await c.current()
    assert menu_id > mid and any("Мои программы" in b for b in labels(menu))
    assert (101, previous_menu) in deleted(c)
    assert {(101, mid), (101, menu_id), (202, spare)}.isdisjoint(deleted(c))
    await c.update(
        c.callback(message.keyboard["inline_keyboard"][0][0]["callback_data"], mid)
    )
    assert (await c.current())[1] == menu_id and len(
        await rows(c.engine, work_revision)
    ) == 1


async def test_unknown_summary_keeps_sources_even_after_start(client, monkeypatch):
    c = client
    send = c.transport.send

    async def hold(message):
        if (
            message.keyboard
            and "📊 Весь результат" in labels(message)
            and "🏠 На главную" in labels(message)
            and "Поздравляем!" in message.text
        ):
            raise UnknownDelivery()
        return await send(message)

    monkeypatch.setattr(c.transport, "send", hold)
    old, fresh = await finish(c)
    await c.restart()
    await c.send("/start")
    summary = next(j for j in await rows(c.engine, outbox) if j["kind"] == "summary")
    assert summary["status"] == "uncertain" and summary["message_id"] is None
    assert {(101, old), (101, fresh)}.isdisjoint(deleted(c))


async def test_start_skips_previous_epoch_and_expired_receipts(client):
    c = client
    old, fresh = await finish(c)
    async with c.engine.begin() as conn:
        await conn.execute(outbox.delete().where(outbox.c.kind == "delete_bot"))
    c.clock.value += timedelta(hours=49)
    await c.send("/start")
    assert not [
        j
        for j in await rows(c.engine, outbox)
        if j["kind"] == "delete_bot" and j["target_message_id"] in (old, fresh)
    ]
    await c.worker.close()
    await fence(c.engine, c.clock.now())
    c.clock.value -= timedelta(hours=48)
    await c.restart()
    await c.send("/start")
    assert not [
        j
        for j in await rows(c.engine, outbox)
        if j["kind"] == "delete_bot" and j["delivery_epoch"] == 2
    ]


async def test_duplicate_start_creates_one_replacement(client):
    c = client
    await c.send("/start")
    _, old = await c.current()
    payload = synthetic_update(next(c.updates), 101, "/start")
    c.autoflush = False
    await c.update(payload)
    assert await c.application.process_update(payload) == "duplicate"
    assert (101, old) not in deleted(c)
    await c.flush()
    menu, new = await c.current()
    assert new > old and (101, old) in deleted(c) and (101, new) not in deleted(c)
    assert "Gymbot сохраняет" not in menu.text


async def test_work_receipt_after_expiry_and_summary(client, monkeypatch):
    import asyncio

    from gymbot.delivery.worker import Worker

    c = client
    await c.build((("15",),))
    await c.launch()
    old = (await c.position(1))[1]
    c.autoflush = False
    await c.send("/resume")
    worker = Worker(c.engine, 999, c.transport, c.clock)
    accepted, release = asyncio.Event(), asyncio.Event()
    real = worker._finish
    addresses = []

    async def delayed(job, status, message_id, delay, *, pause=False):
        if (
            job["work_card_id"]
            and job["target_message_id"] is None
            and status == "sent"
        ):
            addresses.append(message_id)
            accepted.set()
            await release.wait()
        await real(job, status, message_id, delay, pause=pause)

    monkeypatch.setattr(worker, "_finish", delayed)

    async def pump():
        while not accepted.is_set():
            c.clock.advance()
            await worker.run_once()

    task = asyncio.create_task(pump())
    try:
        await asyncio.wait_for(accepted.wait(), 10)
        c.clock.value += timedelta(minutes=3)
        await c.worker._maintain()
        c.autoflush = True
        await c.send("/train")
        await c.click("Прервать")
        await c.click("Да, прервать")
        assert (101, old) in deleted(c)
        assert (101, addresses[0]) not in deleted(c)
    finally:
        release.set()
        await task
        await worker.close()
    await c.flush()
    assert (101, addresses[0]) in deleted(c)


async def test_backlog_start_queues_only_twenty_missing_deletes(client):
    import sqlalchemy as sa

    c = client
    await finish(c)
    jobs = await rows(c.engine, outbox)
    source = next(
        j for j in jobs if j["kind"] == "card" and j["target_message_id"] is None
    )
    async with c.engine.begin() as conn:
        for i in range(25):
            copy = dict(source)
            copy.pop("id")
            copy.update(semantic_key=f"synthetic:previous:{i}", message_id=8000 + i)
            await conn.execute(outbox.insert().values(**copy))
    c.autoflush = False
    await c.send("/start")

    async def count():
        async with c.engine.connect() as conn:
            return await conn.scalar(
                sa.select(sa.func.count())
                .select_from(outbox)
                .where(
                    outbox.c.kind == "delete_bot",
                    outbox.c.target_message_id.between(8000, 8024),
                )
            )

    assert await count() == 20
    await c.flush()
    await c.send("/start")
    assert await count() == 25


async def test_confirmed_refusal_after_replacement_preserves_notice(
    client, monkeypatch
):
    import asyncio

    from gymbot.delivery.worker import Worker
    from gymbot.telegram.messages import PRIVACY
    from gymbot.telegram.transport import PermanentRefusal

    c = client
    c.autoflush = False
    await c.send("/start")
    worker = Worker(c.engine, 999, c.transport, c.clock)
    send, finish_attempt = c.transport.send, worker._finish
    refused, release = asyncio.Event(), asyncio.Event()

    async def refuse_first(msg):
        if PRIVACY in msg.text and not refused.is_set():
            raise PermanentRefusal()
        return await send(msg)

    async def delayed(job, status, message_id, delay, **kwargs):
        if status == "failed" and PRIVACY in job["text"]:
            refused.set()
            await release.wait()
        await finish_attempt(job, status, message_id, delay, **kwargs)

    monkeypatch.setattr(c.transport, "send", refuse_first)
    monkeypatch.setattr(worker, "_finish", delayed)

    async def pump():
        while not refused.is_set():
            c.clock.advance()
            await worker.run_once()

    task = asyncio.create_task(pump())
    try:
        await asyncio.wait_for(refused.wait(), 10)
        await c.send("/start")
        c.clock.value += timedelta(minutes=3)
        await c.worker._maintain()
        await c.flush()
        assert PRIVACY not in (await c.current())[0].text
    finally:
        release.set()
        await task
        await worker.close()
    await c.restart()
    c.autoflush = True
    await c.send("/start")
    assert PRIVACY in (await c.current())[0].text
    await c.send("/start")
    assert PRIVACY not in (await c.current())[0].text
