"""Приёмка T: обычные входы приложения, PG17, часы и управляемый Telegram."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from gymbot.delivery.worker import Worker
from gymbot.storage.schema import (
    account,
    event,
    notification_key,
    outbox,
    plan_slot,
    work_card,
    work_set,
    work_slot,
    work_timer,
    workout,
)
from tests.integration.admission import admitted_claim
from tests.integration.test_workouts import WorkoutClient, rows

pytestmark = pytest.mark.asyncio


class DeliveryClient(WorkoutClient):
    def __init__(self, engine):
        super().__init__(engine)
        self.worker = Worker(engine, 999, self.transport, self.clock)
        self.autoflush = True

    async def update(self, payload):
        self.transport.updates.append(payload)
        assert await self.poller.run_once() == 1
        await self.poller.acks.drain()
        if self.autoflush:
            await self.flush()

    async def flush(self):
        for _ in range(2000):
            self.clock.advance()
            if not await self.worker.run_once():
                return
        raise AssertionError("Delivery did not drain")

    async def restart(self):
        await self.worker.close()
        await super().restart()
        self.worker = Worker(self.engine, 999, self.transport, self.clock)
        await self.worker.start()

    async def at(self, value):
        self.clock.value = value
        return await self.worker.run_once()


async def test_timer_replacement_exact_deadline_single_notification(database):
    c = DeliveryClient(database)
    await c.build((("15", "12"), ("10", "5")))
    async with database.begin() as conn:
        slots = sorted(await rows(database, plan_slot), key=lambda s: s["position"])
        for slot, rest in zip(slots, [90, 60], strict=True):
            await conn.execute(
                plan_slot.update().where(plan_slot.c.id == slot["id"]).values(rest=rest)
            )
    start = datetime(2026, 12, 13, 10, tzinfo=UTC)
    c.clock.value = start - timedelta(seconds=10)
    await c.launch()
    c.clock.value = start
    await c.press(1, "→ 1.")
    first = (await rows(database, work_timer))[0]
    assert first["due_at"] == start + timedelta(seconds=90)
    assigned = next(
        e for e in await rows(database, event) if e["type"] == "timer.assigned"
    )
    assert datetime.fromisoformat(assigned["context"]["due_at"]) == first["due_at"]
    c.clock.value = start + timedelta(seconds=40)
    await c.press(2, "→ 1.")
    timer = (await rows(database, work_timer))[0]
    assert timer["due_at"] == start + timedelta(seconds=100)
    assert timer["generation"] == first["generation"] + 1
    assert not await c.at(start + timedelta(seconds=90))
    assert not await c.at(start + timedelta(seconds=99))
    assert await c.at(start + timedelta(seconds=100))
    assert [s.text for s in c.transport.sent].count("Время отдыха истекло") == 1
    assert (await rows(database, work_timer))[0]["status"] == "sent"
    assert not await c.at(start + timedelta(seconds=101))
    key = (await rows(database, notification_key))[0]
    before = await rows(database, work_set)
    await c.update(c.callback(key["token"], key["message_id"]))
    assert await rows(database, work_set) == before
    assert "Тренировка идёт" in (await c.current())[0].text


async def test_inherit_custom_off_and_manual_stop_through_buttons(database):
    c = DeliveryClient(database)
    await c.build((("15", "12"), ("15", "12"), ("15", "12")))
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=60))
        slots = sorted(await rows(database, plan_slot), key=lambda s: s["position"])
        for slot, rest in zip(slots, [None, 90, 0], strict=True):
            await conn.execute(
                plan_slot.update().where(plan_slot.c.id == slot["id"]).values(rest=rest)
            )
    await c.launch()
    await c.press(1, "→ 1.")
    a = (await rows(database, work_timer))[0]
    await c.press(2, "→ 1.")
    b = (await rows(database, work_timer))[0]
    assert (
        a["due_at"]
        - next(
            s["credited_at"]
            for s in await rows(database, work_set)
            if s["id"] == a["source_set_id"]
        )
    ).total_seconds() == 60
    assert (
        b["due_at"]
        - next(
            s["credited_at"]
            for s in await rows(database, work_set)
            if s["id"] == b["source_set_id"]
        )
    ).total_seconds() == 90
    await c.click("Остановить таймер")
    stopped = (await rows(database, work_timer))[0]
    assert (
        stopped["status"] == "cancelled"
        and stopped["generation"] == b["generation"] + 1
    )
    await c.press(2, "→ 2.")
    latest = (await rows(database, work_timer))[0]
    assert latest["status"] == "pending"
    await c.press(3, "→ 1.")
    off = (await rows(database, work_timer))[0]
    assert (
        off["status"] == "cancelled" and off["generation"] == latest["generation"] + 1
    )
    c.clock.value += timedelta(minutes=10)
    assert not await c.worker.run_once()
    assert not any(s.text == "Время отдыха истекло" for s in c.transport.sent)


@pytest.mark.parametrize("restart_after_due", [False, True])
async def test_restart_future_restored_overdue_skipped(database, restart_after_due):
    c = DeliveryClient(database)
    await c.build((("15", "12"),))
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=60))
    await c.launch()
    await c.press(1, "→ 1.")
    timer = (await rows(database, work_timer))[0]
    c.clock.value = (
        timer["due_at"] + timedelta(seconds=1)
        if restart_after_due
        else timer["due_at"] - timedelta(seconds=10)
    )
    await c.restart()
    if restart_after_due:
        assert (await rows(database, work_timer))[0]["status"] == "skipped_downtime"
        assert not await c.worker.run_once()
        assert any(
            e["type"] == "timer.skipped_downtime" for e in await rows(database, event)
        )
    else:
        assert (await rows(database, work_timer))[0]["status"] == "pending"
        assert await c.at(timer["due_at"])
    assert [s.text for s in c.transport.sent].count("Время отдыха истекло") == (
        not restart_after_due
    )


async def test_commit_restart_resume_rebind_before_old_callback(database):
    c = DeliveryClient(database)
    await c.build((("15", "12", "10"),))
    await c.launch()
    old = await c.position_button(1, "→ 1.")
    c.autoflush = False
    await c.update(c.callback(*old))  # commit, но правка ещё не отправлена
    await c.restart()
    await c.send("/resume")
    await c.flush()
    assert "✓ 1. 15" in (await c.position(1))[0].text
    assert "→ 2. 12" in (await c.position(1))[0].text
    new = await c.position_button(1, "→ 2.")
    assert new[1] != old[1]
    await c.update(c.callback(*old))
    assert (await rows(database, workout))[0]["pending_count"] == 2
    await c.update(c.callback(*new))
    await c.flush()
    assert (await rows(database, workout))[0]["pending_count"] == 1
    assert (
        len([j for j in await rows(database, outbox) if j["status"] == "superseded"])
        >= 1
    )


async def test_ready_chat_not_hidden_by_105_rows_of_throttled_chat(database):
    from gymbot.__main__ import synthetic_update
    from gymbot.application import Application
    from gymbot.telegram.transport import MemoryTransport

    c = DeliveryClient(database)
    app = Application(database, 999, c.clock)
    await app.process_update(synthetic_update())
    original = (await rows(database, event))[0]
    async with database.begin() as conn:
        await conn.execute(outbox.update().values(status="cancelled"))
        await conn.execute(
            outbox.insert(),
            [
                dict(
                    event_id=original["id"],
                    semantic_key=f"fair:{i}",
                    bot_id=999,
                    chat_id=101,
                    text=f"Синтетическое {i}",
                    available_at=c.clock.now(),
                    delivery_epoch=1,
                )
                for i in range(105)
            ],
        )
        await conn.execute(
            outbox.insert().values(
                event_id=original["id"],
                semantic_key="fair:other",
                bot_id=999,
                chat_id=202,
                text="Другой чат",
                available_at=c.clock.now(),
                delivery_epoch=1,
            )
        )
    transport = MemoryTransport()
    worker = Worker(database, 999, transport, c.clock)
    assert await worker.run_once()
    assert transport.sent[-1].chat_id == 101
    c.clock.value += timedelta(milliseconds=500)
    assert await worker.run_once()
    assert transport.sent[-1].chat_id == 202
    assert [s.text for s in transport.sent] == ["Синтетическое 0", "Другой чат"]
    c.clock.value += timedelta(milliseconds=500)
    assert await worker.run_once()
    assert transport.sent[-1].text == "Синтетическое 1"


async def test_scan_rechecks_replaced_future_generation_after_selection(
    database, monkeypatch
):
    from gymbot.delivery import timers

    c = DeliveryClient(database)
    await c.build((("15", "12", "10"),))
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=60))
    await c.launch()
    await c.press(1, "→ 1.")
    old = (await rows(database, work_timer))[0]
    c.clock.value = old["due_at"]
    selected, proceed = asyncio.Event(), asyncio.Event()
    original = timers.one
    paused = False

    async def pause(connection, statement):
        nonlocal paused
        if not paused and any(t.name == "workout" for t in statement.get_final_froms()):
            paused = True
            selected.set()
            await proceed.wait()
        return await original(connection, statement)

    monkeypatch.setattr(timers, "one", pause)

    async def scan():
        async with database.begin() as conn:
            await timers.scan(conn, 999, c.clock.now())

    task = asyncio.create_task(scan())
    await asyncio.wait_for(selected.wait(), 2)
    c.autoflush = False
    await c.press(1, "→ 2.")
    replacement = (await rows(database, work_timer))[0]
    assert replacement["due_at"] > c.clock.now()
    proceed.set()
    await task
    assert (await rows(database, work_timer))[0] == replacement
    assert not any(j["kind"] == "timer" for j in await rows(database, outbox))


async def test_scan_pending_not_starved_by_100_queued(database):
    from uuid import uuid4

    from gymbot.delivery import timers

    c = DeliveryClient(database)
    await c.build((("15", "12"),))
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=60))
    await c.launch()
    await c.press(1, "→ 1.")
    real = (await rows(database, work_timer))[0]
    real_work = (await rows(database, workout))[0]
    c.clock.value = real["due_at"]
    async with database.begin() as conn:
        # Исторические строки разных запусков для очереди; реальная новая pending
        # должна попасть в scan независимо от предыдущих queued.
        for _ in range(100):
            identifier = uuid4()
            await conn.execute(
                workout.insert().values(
                    **dict(
                        real_work,
                        id=identifier,
                        status="interrupted",
                        ended_at=c.clock.now(),
                        current_slot_id=None,
                    )
                )
            )
            await conn.execute(
                work_timer.insert().values(
                    workout_id=identifier,
                    bot_id=999,
                    generation=1,
                    status="queued",
                    source_set_id=real["source_set_id"],
                    due_at=c.clock.now() - timedelta(seconds=30),
                    delivery_epoch=1,
                )
            )
        await timers.scan(conn, 999, c.clock.now())
    current = next(
        t
        for t in await rows(database, work_timer)
        if t["workout_id"] == real["workout_id"]
    )
    assert current["status"] == "queued"
    assert any(
        j["kind"] == "timer" and j["workout_id"] == real["workout_id"]
        for j in await rows(database, outbox)
    )


async def test_migration_w_backfills_live_timer_and_pending_edits(database):
    from alembic import command

    from gymbot.storage.migrate import alembic_config, upgrade
    from gymbot.storage.schema import poll_cursor

    c = DeliveryClient(database)
    await c.build((("15", "12", "10"),))
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=90))
        await conn.execute(poll_cursor.update().values(delivery_epoch=3))
    await c.restart()  # после смены эпохи отправитель должен быть новым
    await c.launch()
    c.autoflush = False
    token, mid = await c.position_button(1, "→ 1.")
    update = c.callback(token, mid)
    await c.update(update)
    timer = (await rows(database, work_timer))[0]
    facts = await rows(database, work_set)
    assert timer["status"] == "pending" and timer["due_at"] > c.clock.now()
    async with database.begin() as conn:
        await conn.run_sync(
            lambda sync: command.downgrade(alembic_config(sync), "0003_workouts")
        )
    await upgrade(database)
    await upgrade(database)
    migrated = (await rows(database, work_timer))[0]
    assert (migrated["bot_id"], migrated["delivery_epoch"]) == (999, 3)
    assert (
        migrated["source_set_id"] == timer["source_set_id"]
        and migrated["due_at"] == timer["due_at"]
    )
    jobs = [j for j in await rows(database, outbox) if j["status"] == "queued"]
    assert len(jobs) == 2
    pending = next(j for j in jobs if j["kind"] == "card")
    assert (
        pending["workout_id"] == timer["workout_id"]
        and pending["target_message_id"] == mid
    )
    await c.restart()
    await c.flush()
    assert "✓ 1. 15" in (await c.position(1))[0].text
    assert "→ 2. 12" in (await c.position(1))[0].text
    assert await c.application.process_update(update) == "duplicate"
    assert await rows(database, work_set) == facts
    assert await c.at(timer["due_at"])
    assert [s.text for s in c.transport.sent].count("Время отдыха истекло") == 1
    assert await rows(database, work_set) == facts


async def bulk_catalog(c, plans=100, slots=50, sets=25):
    from uuid import uuid4

    from gymbot.storage.schema import exercise, plan_set, program

    await c.send("/start")
    owner = (await rows(c.engine, account))[0]["id"]
    program_ids = [uuid4() for _ in range(plans)]
    exercises = [uuid4() for _ in range(slots)]
    positions = [uuid4() for _ in range(slots)]
    async with c.engine.begin() as conn:
        await conn.execute(
            program.insert(),
            [
                dict(
                    id=identifier, owner_id=owner, number=i + 1, name=f"План {i + 1:03}"
                )
                for i, identifier in enumerate(program_ids)
            ],
        )
        await conn.execute(
            exercise.insert(),
            [
                dict(
                    id=identifier,
                    owner_id=owner,
                    number=i + 1,
                    name=f"Упражнение {i + 1}",
                    description="Описание <&>",
                )
                for i, identifier in enumerate(exercises)
            ],
        )
        await conn.execute(
            plan_slot.insert(),
            [
                dict(
                    id=identifier,
                    owner_id=owner,
                    program_id=program_ids[0],
                    exercise_id=exercises[i],
                    position=i + 1,
                )
                for i, identifier in enumerate(positions)
            ],
        )
        await conn.execute(
            plan_set.insert(),
            [
                dict(
                    id=uuid4(),
                    owner_id=owner,
                    slot_id=identifier,
                    position=i + 1,
                    raw="15",
                )
                for identifier in positions
                for i in range(sets)
            ],
        )
    await c.click("Мои программы")
    return program_ids[0]


async def test_100_programs_50_cards_25_sets_progress_and_first_card_live(database):
    from gymbot.storage.schema import delivery_progress

    c = DeliveryClient(database)
    await bulk_catalog(c)
    for _ in range(12):
        await c.click("→")
    assert "План 100 · 0 упр." in (await c.current())[0].text
    await c.click("Поиск")
    await c.send("1")
    await c.click("План 001 · 50 упр.")
    for _ in range(6):
        await c.click("→")
    assert "50. Упражнение 50" in (await c.current())[0].text
    await c.click("Начать тренировку")
    c.autoflush = False
    await c.click("Все сразу")
    assert len(await rows(database, work_card)) == 50
    marked = False
    for _ in range(20):
        c.clock.advance()
        assert await c.worker.run_once()
        panels = await rows(database, work_card)
        bound = [p for p in panels if p["message_id"] is not None]
        if bound and not marked:
            assert len(bound) < 50
            await c.press(1, "→ 1.")
            marked = True
        if marked and "✓ 1." in (await c.position(1))[0].text:
            break
    else:
        raise AssertionError("First card did not become usable during issuance")
    assert (
        len([p for p in await rows(database, work_card) if p["message_id"] is not None])
        < 50
    )
    c.autoflush = True
    await c.press(1, "→")
    await c.press(1, "→")
    await c.press(1, "→")
    assert "25. 15" in (await c.position(1))[0].text
    slot = next(s for s in await rows(database, work_slot) if s["position"] == 1)
    assert slot["next_no"] == 2
    panels = await rows(database, work_card)
    assert len({p["message_id"] for p in panels}) == 50 and all(
        p["message_id"] for p in panels
    )
    assert (await rows(database, workout))[0]["pending_count"] == 1249
    progress = (await rows(database, delivery_progress))[0]
    assert progress["delivered"] == 50 and progress["total"] == 50
    texts = [
        s.text
        for s in c.transport.sent
        if "Карточки: выдано" in s.text or "Выдаём карточки" in s.text
    ]
    assert len(texts) >= 3 and "50 из 50" in texts[-1]
    await c.press(2, "→ 1.")
    assert (await rows(database, workout))[0]["pending_count"] == 1248


async def test_429_pause_then_interrupt_cancels_unsent_tail(database):
    from gymbot.telegram.transport import TemporaryRefusal

    c = DeliveryClient(database)
    await bulk_catalog(c, plans=1, slots=12, sets=2)
    await c.click("План 001 · 12 упр.")
    await c.click("Начать тренировку")
    c.autoflush = False
    await c.click("Все сразу")
    c.clock.advance()
    assert await c.worker.run_once()  # хаб уже доступен
    c.transport.outcomes.append(TemporaryRefusal(7))
    c.clock.advance()
    assert await c.worker.run_once()
    retry = next(j for j in await rows(database, outbox) if j["status"] == "retry")
    failed_at = c.clock.now()
    assert retry["available_at"] >= failed_at + timedelta(seconds=7)
    await c.click("Прервать")
    c.clock.value = failed_at + timedelta(seconds=6)
    assert not await c.worker.run_once()
    c.clock.value = failed_at + timedelta(seconds=7)
    assert await c.worker.run_once()  # подтверждение — правка известного хаба
    await c.click("Да, прервать")
    assert (await rows(database, workout))[0]["status"] == "interrupted"
    assert all(
        j["status"] == "cancelled"
        for j in await rows(database, outbox)
        if j["kind"] == "card"
    )
    c.autoflush = True
    await c.flush()
    assert all(p["message_id"] is None for p in await rows(database, work_card))
    assert (
        len(
            [
                j
                for j in await rows(database, outbox)
                if j["kind"] == "summary" and j["status"] == "sent"
            ]
        )
        == 1
    )
    assert not any(i["status"] == "done" for i in await rows(database, work_set))


@pytest.mark.parametrize("kind", ["timer", "summary"])
async def test_unknown_accepted_oneoff_is_not_sent_again(database, kind):
    from gymbot.telegram.transport import UnknownDelivery

    c = DeliveryClient(database)
    await c.build((("15", "12"),) if kind == "timer" else (("15",),))
    if kind == "timer":
        async with database.begin() as conn:
            await conn.execute(account.update().values(rest_seconds=60))
    await c.launch()
    original = c.transport.send
    failed = False

    def matches(message):
        return (
            message.text == "Время отдыха истекло"
            if kind == "timer"
            else message.text.startswith("Поздравляем!")
        )

    async def accept_then_timeout(message):
        nonlocal failed
        identifier = await original(message)
        if matches(message) and not failed:
            failed = True
            raise UnknownDelivery()
        return identifier

    c.transport.send = accept_then_timeout
    await c.press(1, "→ 1.")
    if kind == "timer":
        timer = (await rows(database, work_timer))[0]
        assert await c.at(timer["due_at"])
    assert failed
    jobs = [j for j in await rows(database, outbox) if j["kind"] == kind]
    assert len(jobs) == 1 and jobs[0]["status"] == "uncertain"
    assert sum(matches(s) for s in c.transport.sent) == 1
    c.clock.value += timedelta(minutes=10)
    await c.restart()
    assert not await c.worker.run_once()
    assert sum(matches(s) for s in c.transport.sent) == 1
    await c.send("/resume" if kind == "timer" else "/result")
    assert sum(matches(s) for s in c.transport.sent) == 1


async def test_lost_edit_lease_and_late_response_repaint_latest(database):
    from gymbot.telegram.transport import Outgoing

    c = DeliveryClient(database)
    await c.build((("15", "12", "10"),))
    await c.launch()
    c.autoflush = False
    await c.press(1, "→ 1.")
    c.clock.advance()
    old_worker = c.worker
    claimed = await old_worker._claim()
    assert claimed["kind"] == "card" and claimed["target_message_id"]
    old = await old_worker._preflight(claimed)
    old = await admitted_claim(old_worker, old)
    c.clock.value += timedelta(seconds=31)
    restarted = Worker(database, 999, c.transport, c.clock)
    await restarted.start()
    c.worker = restarted
    await c.flush()  # Восстановлены и рабочая карточка, и ожидавший старый хаб.
    await c.press(1, "→ 2.")
    await c.flush()
    assert "→ 3. 10" in (await c.position(1))[0].text
    facts = await rows(database, work_set)
    # Внешний API принял старую правку после новой. Старый lease не вправе
    # подтвердить её, но наблюдаемый поздний ответ ставит актуальную перерисовку.
    await c.transport.send(
        Outgoing(
            old["chat_id"],
            old["text"],
            keyboard=old["keyboard"],
            message_id=old["target_message_id"],
            entities=old["entities"],
        )
    )
    await old_worker._finish(old, "sent", old["target_message_id"], 1)
    await c.flush()
    assert "→ 3. 10" in (await c.position(1))[0].text
    assert await rows(database, work_set) == facts
    assert any(
        j["semantic_key"].startswith("repaint:") and j["status"] == "sent"
        for j in await rows(database, outbox)
    )


async def test_unknown_edit_retries_current_frame_not_old_payload(database):
    from gymbot.telegram.transport import UnknownDelivery

    c = DeliveryClient(database)
    await c.build((("15", "12", "10"),))
    await c.launch()
    original = c.transport.send
    failed = False

    async def uncertain_edit(message):
        nonlocal failed
        result = await original(message)
        if (
            message.message_id
            and message.text.startswith("A\n")
            and "✓ 1." in message.text
            and not failed
        ):
            failed = True
            raise UnknownDelivery()
        return result

    c.transport.send = uncertain_edit
    c.autoflush = False
    await c.press(1, "→ 1.")
    c.clock.advance()
    assert await c.worker.run_once()
    assert failed
    retry = next(j for j in await rows(database, outbox) if j["status"] == "retry")
    assert retry["target_message_id"] is not None
    await c.press(1, "→ 2.")  # принятая внешним API правка уже показала кнопку №2
    c.clock.value += timedelta(seconds=4)
    await c.flush()
    assert "→ 3. 10" in (await c.position(1))[0].text
    assert (await rows(database, workout))[0]["pending_count"] == 1
    assert len([p for p in await rows(database, work_card) if p["message_id"]]) == 1


async def test_real_aiogram_keyboard_only_and_timer_button(database):
    from gymbot.telegram.poller import Poller
    from tests.integration.bot_api import bot_api

    async with bot_api() as (transport, api):
        c = DeliveryClient(database)
        c.transport = transport
        c.poller = Poller(c.application, transport)
        c.worker = Worker(database, 999, transport, c.clock)
        await c.build((("15", "12"),))
        async with database.begin() as conn:
            await conn.execute(account.update().values(rest_seconds=60))
        await c.launch()
        await c.press(1, "К тренировке")
        assert "editMessageReplyMarkup" in api.methods
        await c.press(1, "→ 1.")
        timer = (await rows(database, work_timer))[0]
        assert await c.at(timer["due_at"])
        key = (await rows(database, notification_key))[0]
        await c.update(c.callback(key["token"], key["message_id"]))
        assert "Тренировка идёт" in (await c.current())[0].text
        assert api.methods.count("answerCallbackQuery") >= 3


async def test_ack_and_commit_do_not_wait_for_blocked_delivery(database):
    c = DeliveryClient(database)
    await c.build((("15", "12"),))
    await c.launch()
    original = c.transport.send
    sending, release = asyncio.Event(), asyncio.Event()

    async def blocked(message):
        if message.text == "Задержанная отправка":
            sending.set()
            await release.wait()
        return await original(message)

    c.transport.send = blocked
    source = (await rows(database, event))[0]
    async with database.begin() as conn:
        await conn.execute(
            outbox.insert().values(
                event_id=source["id"],
                semantic_key="blocked:synthetic",
                bot_id=999,
                chat_id=101,
                text="Задержанная отправка",
                available_at=c.clock.now(),
                delivery_epoch=1,
            )
        )
    c.clock.advance()
    task = asyncio.create_task(c.worker.run_once())
    await asyncio.wait_for(sending.wait(), 2)
    c.autoflush = False
    before = len(c.transport.answers)
    await c.press(1, "→ 1.")
    assert len(c.transport.answers) == before + 1 and not release.is_set()
    assert (await rows(database, workout))[0]["pending_count"] == 1
    release.set()
    assert await task
    await c.flush()


async def test_unknown_new_card_requires_resume_and_rejects_old_binding(database):
    from gymbot.telegram.transport import UnknownDelivery

    c = DeliveryClient(database)
    await c.build((("15", "12"), ("10", "5")))
    await c.click("Начать тренировку")
    c.autoflush = False
    await c.click("Все сразу")
    original = c.transport.send
    failed = False

    async def accepted_unknown(message):
        nonlocal failed
        result = await original(message)
        if message.message_id is None and message.text.startswith("A\n") and not failed:
            failed = True
            raise UnknownDelivery()
        return result

    c.transport.send = accepted_unknown
    for _ in range(10):
        c.clock.advance()
        await c.worker.run_once()
        if failed:
            break
    assert failed
    old_message = next(
        s for s in c.transport.sent if s.text.startswith("A\n") and s.message_id is None
    )
    old_id = next(
        identifier
        for (chat, identifier), m in c.transport.messages.items()
        if m is old_message
    )
    old_token = next(
        b["callback_data"]
        for row in old_message.keyboard["inline_keyboard"]
        for b in row
        if b["text"].startswith("→ 1.")
    )
    await c.restart()
    await c.flush()
    assert (
        sum(s.text.startswith("A\n") and s.message_id is None for s in c.transport.sent)
        == 1
    )
    await c.update(c.callback(old_token, old_id))
    assert (await rows(database, workout))[0]["pending_count"] == 4
    await c.send("/resume")
    await c.flush()
    assert (await c.position(1))[1] != old_id
    await c.update(c.callback(old_token, old_id))
    await c.press(1, "→ 1.")
    await c.flush()
    assert (await rows(database, workout))[0]["pending_count"] == 3


async def test_restore_epoch_suppresses_old_jobs_and_timer(database):
    from gymbot.storage.schema import poll_cursor

    c = DeliveryClient(database)
    await c.build((("15", "12"),))
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=90))
    await c.launch()
    c.autoflush = False
    await c.press(1, "→ 1.")
    timer = (await rows(database, work_timer))[0]
    before = await rows(database, work_set)
    async with database.begin() as conn:
        await conn.execute(poll_cursor.update().values(delivery_epoch=2))
    await c.restart()
    await c.flush()
    assert [
        j for j in await rows(database, outbox) if j["status"] == "suppressed_restore"
    ]
    assert (await rows(database, work_timer))[0]["status"] == "suppressed_restore"
    c.clock.value = timer["due_at"] + timedelta(seconds=1)
    assert not await c.worker.run_once()
    await c.send("/resume")
    await c.flush()
    assert await rows(database, work_set) == before
    assert not any(s.text == "Время отдыха истекло" for s in c.transport.sent)
    assert any(
        j["kind"] == "card" and j["delivery_epoch"] == 2 and j["status"] == "sent"
        for j in await rows(database, outbox)
    )


async def test_global_and_per_chat_budgets_persist_across_workers(database):
    from gymbot.__main__ import synthetic_update
    from gymbot.application import Application
    from gymbot.telegram.transport import MemoryTransport

    c = DeliveryClient(database)
    await Application(database, 999, c.clock).process_update(synthetic_update())
    source = (await rows(database, event))[0]
    async with database.begin() as conn:
        await conn.execute(outbox.update().values(status="cancelled"))
        await conn.execute(
            outbox.insert(),
            [
                dict(
                    event_id=source["id"],
                    semantic_key=f"budget:{i}",
                    bot_id=999,
                    chat_id=1000 + i,
                    text="Синтетика",
                    available_at=c.clock.now(),
                    delivery_epoch=1,
                )
                for i in range(30)
            ],
        )
    transport = MemoryTransport()
    first, second = (
        Worker(database, 999, transport, c.clock),
        Worker(database, 999, transport, c.clock),
    )
    assert sorted(await asyncio.gather(first.run_once(), second.run_once())) == [
        False,
        True,
    ]
    assert not await second.run_once()
    c.clock.value += timedelta(milliseconds=39)
    assert not await second.run_once()
    c.clock.value += timedelta(milliseconds=1)
    assert await second.run_once()
    assert len(transport.sent) == 2 and len({s.chat_id for s in transport.sent}) == 2


@pytest.mark.parametrize("accepted_before_stop", [False, True])
async def test_stop_fences_timer_before_send_and_records_unavoidable_accepted_call(
    database, accepted_before_stop
):
    c = DeliveryClient(database)
    await c.build((("15", "12"),))
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=60))
    await c.launch()
    await c.press(1, "→ 1.")
    timer = (await rows(database, work_timer))[0]
    c.clock.value = timer["due_at"]
    c.autoflush = False
    if not accepted_before_stop:
        await c.worker._maintain()
        claim = await c.worker._claim()
        assert claim["kind"] == "timer"
        await c.click("Остановить таймер")
        assert await c.worker._preflight(claim) is None
    else:
        original = c.transport.send
        accepted, release = asyncio.Event(), asyncio.Event()

        async def hold_reply(message):
            identifier = await original(message)
            if message.text == "Время отдыха истекло":
                accepted.set()
                await release.wait()
            return identifier

        c.transport.send = hold_reply
        task = asyncio.create_task(c.worker.run_once())
        await asyncio.wait_for(accepted.wait(), 2)
        await c.click("Остановить таймер")
        release.set()
        assert await task
        assert any(
            e["type"] == "delivery.late_sent" for e in await rows(database, event)
        )
    assert (await rows(database, work_timer))[0]["status"] == "cancelled"
    assert [s.text for s in c.transport.sent].count(
        "Время отдыха истекло"
    ) == accepted_before_stop
    c.clock.value += timedelta(minutes=10)
    await c.restart()
    await c.flush()
    assert [s.text for s in c.transport.sent].count(
        "Время отдыха истекло"
    ) == accepted_before_stop


async def test_unattempted_edits_coalesce_to_current_frame(database):
    c = DeliveryClient(database)
    await c.build((("15", "12", "10"),))
    await c.launch()
    # Первая правка была видна, следующая кнопка действительно выдана пользователю.
    await c.press(1, "→ 1.")
    c.autoflush = False
    await c.press(1, "→ 2.")
    # Две допустимые страницы создают несколько кадров, не меняя next_no.
    current_card = (await rows(database, work_card))[0]
    source = next(
        j
        for j in await rows(database, outbox)
        if j["work_card_id"] == current_card["id"] and j["status"] == "queued"
    )
    async with database.begin() as conn:
        await conn.execute(
            outbox.insert().values(
                **{k: v for k, v in source.items() if k not in ("id", "semantic_key")},
                semantic_key="coalesce:duplicate",
            )
        )
    before = len(c.transport.sent)
    await c.flush()
    edits = [
        s
        for s in c.transport.sent[before:]
        if s.message_id == current_card["message_id"]
    ]
    assert len(edits) == 1 and "→ 3. 10" in edits[0].text
    assert any(
        e["type"] == "delivery.coalesced"
        and e["context"].get("superseded_count", 0) >= 1
        for e in await rows(database, event)
    )


async def test_restart_processes_all_overdue_batches_before_scheduling(database):
    from uuid import uuid4

    c = DeliveryClient(database)
    await c.build((("15", "12"),))
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=60))
    await c.launch()
    await c.press(1, "→ 1.")
    real = (await rows(database, work_timer))[0]
    template = (await rows(database, workout))[0]
    c.clock.value = real["due_at"] + timedelta(seconds=1)
    async with database.begin() as conn:
        for _ in range(105):
            identifier = uuid4()
            await conn.execute(
                workout.insert().values(
                    **dict(
                        template,
                        id=identifier,
                        status="interrupted",
                        ended_at=c.clock.now(),
                        current_slot_id=None,
                    )
                )
            )
            await conn.execute(
                work_timer.insert().values(
                    workout_id=identifier,
                    bot_id=999,
                    generation=1,
                    status="queued",
                    source_set_id=real["source_set_id"],
                    due_at=real["due_at"] - timedelta(seconds=30),
                    delivery_epoch=1,
                )
            )
    await c.restart()
    timers = await rows(database, work_timer)
    assert all(t["status"] not in ("pending", "queued") for t in timers)
    assert (
        next(t for t in timers if t["workout_id"] == real["workout_id"])["status"]
        == "skipped_downtime"
    )
    assert not await c.worker.run_once()
    assert not any(s.text == "Время отдыха истекло" for s in c.transport.sent)


async def test_old_epoch_response_cannot_confirm_binding(database):
    from gymbot.storage.schema import card, poll_cursor
    from gymbot.telegram.transport import Outgoing

    c = DeliveryClient(database)
    await c.build((("15", "12"),))
    await c.launch()
    c.autoflush = False
    await c.press(1, "→ 1.")
    c.clock.advance()
    claim = await c.worker._claim()
    job = await c.worker._preflight(claim)
    job = await admitted_claim(c.worker, job)
    before = (await rows(database, card))[0]
    async with database.begin() as conn:
        await conn.execute(poll_cursor.update().values(delivery_epoch=2))
    identifier = await c.transport.send(
        Outgoing(
            job["chat_id"],
            job["text"],
            keyboard=job["keyboard"],
            message_id=job["target_message_id"],
        )
    )
    await c.worker._finish(job, "sent", identifier, 1)
    stored = next(j for j in await rows(database, outbox) if j["id"] == job["id"])
    assert stored["status"] == "suppressed_restore"
    assert (await rows(database, card))[0]["sent_version"] == before["sent_version"]
    assert any(e["type"] == "delivery.late_sent" for e in await rows(database, event))
    assert (
        len([s for s in await rows(database, work_set) if s["status"] == "done"]) == 1
    )


async def test_coalescing_keeps_full_repaint_after_late_edit(database):
    from gymbot.telegram.transport import Outgoing

    c = DeliveryClient(database)
    await c.build((("15", "12"), ("10", "5")))
    await c.launch()
    c.autoflush = False
    await c.press(1, "→ 1.")
    c.clock.advance()
    assert await c.worker.run_once()  # Рабочая карточка перед вспомогательным хабом.
    c.clock.advance()
    old_worker = c.worker
    claim = await old_worker._claim()
    old = await old_worker._preflight(claim)
    old = await admitted_claim(old_worker, old)
    assert old["card_id"] and "Осталось 3" in old["text"]
    c.clock.value += timedelta(seconds=31)
    c.worker = Worker(database, 999, c.transport, c.clock)
    await c.worker.start()
    await c.flush()
    await c.press(1, "→ 2.")
    await c.flush()
    assert "Осталось 2" in (await c.current())[0].text
    await c.transport.send(
        Outgoing(
            old["chat_id"],
            old["text"],
            keyboard=old["keyboard"],
            message_id=old["target_message_id"],
        )
    )
    await c.press(2, "К тренировке")
    await old_worker._finish(old, "sent", old["target_message_id"], 1)
    before = len(c.transport.sent)
    await c.flush()
    frames = [
        s for s in c.transport.sent[before:] if s.message_id == old["target_message_id"]
    ]
    assert len(frames) == 1 and not frames[0].keyboard_only
    assert "Осталось 2" in frames[0].text


async def test_deleted_message_recovers_only_through_resume(database):
    from gymbot.telegram.transport import PermanentRefusal

    c = DeliveryClient(database)
    await c.build((("15", "12"),))
    await c.launch()
    old = await c.position_button(1, "→ 1.")
    c.autoflush = False
    await c.update(c.callback(*old))
    del c.transport.messages[(101, old[1])]
    original = c.transport.send

    async def enforce_existing_message(message):
        if (
            message.message_id
            and (message.chat_id, message.message_id) not in c.transport.messages
        ):
            raise PermanentRefusal()
        return await original(message)

    c.transport.send = enforce_existing_message
    await c.flush()
    assert any(
        j["kind"] == "card" and j["status"] == "failed"
        for j in await rows(database, outbox)
    )
    await c.send("/resume")
    await c.flush()
    assert (await c.position(1))[1] != old[1]
    assert "✓ 1. 15" in (await c.position(1))[0].text
    assert "→ 2. 12" in (await c.position(1))[0].text
    await c.update(c.callback(*old))
    assert (await rows(database, workout))[0]["pending_count"] == 1


async def test_later_short_429_cannot_reduce_existing_bot_pause(database):
    from gymbot.__main__ import synthetic_update
    from gymbot.application import Application
    from gymbot.storage.schema import delivery_budget
    from gymbot.telegram.transport import MemoryTransport

    c = DeliveryClient(database)
    app = Application(database, 999, c.clock)
    await app.process_update(synthetic_update(1001, 101))
    await app.process_update(synthetic_update(1002, 202))
    first, second = (
        Worker(database, 999, MemoryTransport(), c.clock),
        Worker(database, 999, MemoryTransport(), c.clock),
    )
    start = c.clock.now()
    a = await admitted_claim(first, await first._claim())
    c.clock.value += timedelta(milliseconds=40)
    b = await admitted_claim(second, await second._claim())
    assert a["chat_id"] != b["chat_id"]
    await first._finish(a, "retry", None, 30, pause=True)
    c.clock.value += timedelta(seconds=1)
    await second._finish(b, "retry", None, 2, pause=True)
    common = next(r for r in await rows(database, delivery_budget) if r["chat_id"] == 0)
    assert common["paused_until"] >= start + timedelta(seconds=30)
    c.clock.value = start + timedelta(seconds=5)
    assert not await first.run_once()
    assert not first.transport.sent


async def test_unknown_card_addition_does_not_repeat_send_without_resume(database):
    from gymbot.telegram.transport import UnknownDelivery

    c = DeliveryClient(database)
    await c.build((("15", "12"),))
    await c.click("Начать тренировку")
    c.autoflush = False
    await c.click("Все сразу")
    c.clock.advance()
    assert await c.worker.run_once()
    c.transport.outcomes.append(UnknownDelivery())
    c.clock.advance()
    assert await c.worker.run_once()
    assert (await rows(database, work_card))[0]["message_id"] is None
    await c.click("+ Подход: 1.")
    await c.flush()
    await c.click("Повторить последнее")
    await c.flush()
    assert (await rows(database, workout))[0]["pending_count"] == 3
    assert (await rows(database, work_card))[0]["message_id"] is None
    assert not any(
        s.text.startswith("A\n") and s.message_id is None for s in c.transport.sent
    )
    await c.send("/resume")
    await c.flush()
    assert (await rows(database, work_card))[0]["message_id"] is not None


async def test_unconfirmed_first_menu_recovers_on_start_with_introduction(database):
    from gymbot.storage.schema import card
    from gymbot.telegram.transport import UnknownDelivery

    c = DeliveryClient(database)
    c.transport.outcomes.append(UnknownDelivery())
    await c.send("/start")
    first = (await rows(database, card))[0]
    assert first["message_id"] is None
    await c.send("/start")
    current = (await rows(database, card))[0]
    assert current["generation"] == first["generation"] + 1 and current["message_id"]
    assert "сохраняет ваши программы" in (await c.current())[0].text
    await c.send("/start")
    assert "сохраняет ваши программы" not in (await c.current())[0].text


async def test_second_live_sender_does_not_skip_due_timer(database):
    c = DeliveryClient(database)
    await c.build((("15", "12"),))
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=60))
    await c.launch()
    await c.press(1, "→ 1.")
    timer = (await rows(database, work_timer))[0]
    c.clock.value = timer["due_at"] + timedelta(milliseconds=10)
    second = Worker(database, 999, c.transport, c.clock)
    await second.start()
    try:
        assert (await rows(database, work_timer))[0]["status"] == "pending"
        assert await c.worker.run_once()
        assert [s.text for s in c.transport.sent].count("Время отдыха истекло") == 1
    finally:
        await second.close()


async def test_old_sender_is_fenced_from_new_epoch_commands(database):
    from gymbot.__main__ import synthetic_update
    from gymbot.application import Application
    from gymbot.storage.schema import poll_cursor

    c = DeliveryClient(database)
    app = Application(database, 999, c.clock)
    await app.process_update(synthetic_update(1001, 101))
    assert await c.worker.run_once()
    async with database.begin() as conn:
        await conn.execute(poll_cursor.update().values(delivery_epoch=2))
    c.clock.advance()
    await app.process_update(synthetic_update(1002, 202))
    sent = len(c.transport.sent)
    assert not await c.worker.run_once() and c.worker.fenced
    assert len(c.transport.sent) == sent
    replacement = Worker(database, 999, c.transport, c.clock)
    try:
        assert await replacement.run_once()
        assert c.transport.sent[-1].chat_id == 202
    finally:
        await replacement.close()


async def test_unrelated_skip_cannot_change_timer_obligation_epoch(database):
    from gymbot.storage.schema import poll_cursor

    c = DeliveryClient(database)
    await c.build((("15", "12"), ("10", "5")))
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=90))
    await c.launch()
    await c.press(1, "→ 1.")
    timer = (await rows(database, work_timer))[0]
    await c.press(2, "Пропустить")
    c.autoflush = False
    async with database.begin() as conn:
        await conn.execute(poll_cursor.update().values(delivery_epoch=2))
    await c.click("Да, пропустить")
    preserved = (await rows(database, work_timer))[0]
    assert (
        preserved["generation"] == timer["generation"]
        and preserved["delivery_epoch"] == 1
    )
    await c.restart()
    await c.flush()
    c.clock.value = timer["due_at"]
    assert not await c.worker.run_once()
    assert not any(s.text == "Время отдыха истекло" for s in c.transport.sent)


async def test_cancelled_inflight_timer_still_imposes_429_pause(database):
    from gymbot.storage.schema import delivery_budget
    from gymbot.telegram.transport import TemporaryRefusal

    c = DeliveryClient(database)
    await c.build((("15", "12"),))
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=60))
    await c.launch()
    await c.press(1, "→ 1.")
    c.clock.value = (await rows(database, work_timer))[0]["due_at"]
    c.autoflush = False
    arrived, release = asyncio.Event(), asyncio.Event()
    original = c.transport.send

    async def limited(message):
        if message.text == "Время отдыха истекло":
            arrived.set()
            await release.wait()
            raise TemporaryRefusal(60)
        return await original(message)

    c.transport.send = limited
    task = asyncio.create_task(c.worker.run_once())
    await asyncio.wait_for(arrived.wait(), 2)
    await c.click("Остановить таймер")
    release.set()
    assert await task
    common = next(b for b in await rows(database, delivery_budget) if b["chat_id"] == 0)
    assert common["paused_until"] >= c.clock.now() + timedelta(seconds=60)
    assert (await rows(database, work_timer))[0]["status"] == "cancelled"
    count = len(c.transport.sent)
    c.clock.advance()
    assert not await c.worker.run_once()
    assert len(c.transport.sent) == count


async def test_waiting_sender_repeats_recovery_if_first_start_is_cancelled(
    database, monkeypatch
):
    import sqlalchemy as sa

    from gymbot.delivery import recovery

    c = DeliveryClient(database)
    await c.build((("15", "12"),))
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=60))
    await c.launch()
    await c.press(1, "→ 1.")
    c.clock.value = (await rows(database, work_timer))[0]["due_at"] + timedelta(
        seconds=10
    )
    await c.worker.close()
    first, second = [Worker(database, 999, c.transport, c.clock) for _ in range(2)]
    entered = asyncio.Event()
    original = recovery.fence

    async def hold(*args):
        if not entered.is_set():
            entered.set()
            await asyncio.Event().wait()
        return await original(*args)

    monkeypatch.setattr(recovery, "fence", hold)
    first_task = asyncio.create_task(first.start())
    second_task = None
    try:
        await asyncio.wait_for(entered.wait(), 2)
        second_task = asyncio.create_task(second.start())
        for _ in range(200):
            async with database.connect() as conn:
                waiting = await conn.scalar(
                    sa.text(
                        "SELECT count(*) FROM pg_locks WHERE locktype='advisory' "
                        "AND NOT granted AND objid=(:key & 4294967295)"
                    ),
                    {"key": first.lifecycle.gate_key},
                )
            if waiting:
                break
            await asyncio.sleep(0.01)
        assert waiting, "Второй sender должен ждать завершения первого восстановления"
        first_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first_task
        await first.close()
        await asyncio.wait_for(second_task, 3)
        assert second.lifecycle.cold
        await second.run_once()
        assert (await rows(database, work_timer))[0]["status"] == "skipped_downtime"
        assert not any(m.text == "Время отдыха истекло" for m in c.transport.sent)
    finally:
        for task in (first_task, second_task):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        await first.close()
        await second.close()


async def test_old_maintenance_snapshot_preserves_new_epoch_command(
    database, monkeypatch
):
    from sqlalchemy.ext.asyncio import AsyncConnection

    from gymbot.__main__ import synthetic_update
    from gymbot.application import Application
    from gymbot.storage.schema import poll_cursor

    c = DeliveryClient(database)
    app = Application(database, 999, c.clock)
    await app.process_update(synthetic_update(100, 101))
    assert await c.worker.run_once()
    epoch_read, release = asyncio.Event(), asyncio.Event()
    original = AsyncConnection.scalar

    async def hold(connection, statement, *args, **kwargs):
        result = await original(connection, statement, *args, **kwargs)
        if (
            asyncio.current_task() is old_task
            and "poll_cursor.delivery_epoch" in str(statement)
            and not epoch_read.is_set()
        ):
            epoch_read.set()
            await release.wait()
        return result

    monkeypatch.setattr(AsyncConnection, "scalar", hold)
    old_task = asyncio.create_task(c.worker._maintain())
    fresh = Worker(database, 999, c.transport, c.clock)
    try:
        await asyncio.wait_for(epoch_read.wait(), 2)
        async with database.begin() as conn:
            await conn.execute(poll_cursor.update().values(delivery_epoch=2))
        await app.process_update(synthetic_update(101, 102))
        release.set()
        await old_task
        c.clock.advance()
        assert await fresh.run_once()
        job = next(
            j
            for j in await rows(database, outbox)
            if j["chat_id"] == 102 and j["kind"] != "delete_input"
        )
        assert job["status"] == "sent"
    finally:
        release.set()
        await asyncio.gather(old_task, return_exceptions=True)
        await c.worker.close()
        await fresh.close()
