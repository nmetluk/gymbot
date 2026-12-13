"""GYM-008: принятый ввод, транзакционная очередь и настоящий HTTP Bot API."""

import asyncio
from datetime import timedelta

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.exc import IntegrityError

from gymbot.__main__ import synthetic_update
from gymbot.delivery.worker import Worker
from gymbot.operations.backup import backup, restore
from gymbot.operations.erasure import ErasureLedger
from gymbot.safety import SafeError
from gymbot.storage.migrate import alembic_config, upgrade
from gymbot.storage.schema import account, card, dialog, outbox, poll_cursor, program
from gymbot.telegram.poller import Poller
from gymbot.telegram.transport import (
    MemoryTransport,
    Outgoing,
    PermanentRefusal,
    TemporaryRefusal,
    UnknownDelivery,
)
from tests.integration.bot_api import bot_api
from tests.integration.test_delivery import DeliveryClient
from tests.integration.test_pilot import empty_target
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


async def cleanups(engine):
    return sorted(
        [j for j in await rows(engine, outbox) if j["kind"] == "delete_input"],
        key=lambda j: j["id"],
    )


async def test_accepted_names_description_sets_commands_and_callback_isolation(
    database,
):
    c = DeliveryClient(database)
    await c.new_program("Синтетическая программа")
    await c.new_exercise("Жим", "Описание")
    await c.click("Своё значение")
    await c.send("15,15,12,10,5")
    await c.click("Сохранить")
    jobs = await cleanups(database)
    assert len(jobs) == 5  # /start, программа, упражнение, описание, наборы
    assert all(j["status"] == "sent" and j["text"] == "" for j in jobs)
    assert set(c.transport.deleted) == {(101, j["target_message_id"]) for j in jobs}
    assert all(j["card_id"] is None and j["work_card_id"] is None for j in jobs)
    panel = (await rows(database, card))[0]
    assert (101, panel["message_id"]) not in c.transport.deleted
    assert (await c.current())[0].keyboard
    before = len(jobs)
    await c.click("Назад")
    assert len(await cleanups(database)) == before
    assert (await rows(database, program))[0]["name"] == "Синтетическая программа"


@pytest.mark.parametrize("value", ["Что угодно", "/unknown"])
async def test_unaccepted_text_outside_input_is_retained(database, value):
    c = DeliveryClient(database)
    await c.send("/start")
    before = await cleanups(database)
    await c.send(value)
    assert await cleanups(database) == before


async def test_validation_and_unsupported_input_remain_but_slash_name_is_accepted(
    database,
):
    c = DeliveryClient(database)
    await c.send("/start")
    await c.click("Мои программы")
    await c.click("Создать")
    before = await cleanups(database)
    await c.send(" ")
    photo = synthetic_update(next(c.updates))
    del photo["message"]["text"]
    photo["message"]["photo"] = [
        {"file_id": "synthetic", "file_unique_id": "s", "width": 1, "height": 1}
    ]
    await c.update(photo)
    assert await cleanups(database) == before
    await c.send("/неизвестное допустимое имя")
    assert len(await cleanups(database)) == len(before) + 1
    assert (await rows(database, program))[0]["name"] == "/неизвестное допустимое имя"


@pytest.mark.parametrize(
    "case", ["zero", "negative", "missing", "group", "bot", "mismatch"]
)
async def test_only_positive_exact_private_user_source(database, case):
    c = DeliveryClient(database)
    payload = synthetic_update()
    if case in {"zero", "negative", "missing"}:
        payload["message"]["message_id"] = {"zero": 0, "negative": -1, "missing": None}[
            case
        ]
        if case == "missing":
            del payload["message"]["message_id"]
            with pytest.raises(SafeError):
                await c.application.process_update(payload)
            assert not await cleanups(database)
            return
    elif case == "group":
        payload["message"]["chat"].update(type="group", id=-101)
    elif case == "bot":
        payload["message"]["from"]["is_bot"] = True
    else:
        payload["message"]["from"]["id"] = 202
    await c.update(payload)
    assert not await cleanups(database)
    assert not c.transport.deleted


async def test_commit_visibility_rollback_and_duplicate(database, monkeypatch):
    from gymbot.delivery.input_cleanup import enqueue

    c = DeliveryClient(database)
    entered, release = asyncio.Event(), asyncio.Event()

    async def hold(*args, **kwargs):
        await enqueue(*args, **kwargs)
        entered.set()
        await release.wait()
        raise RuntimeError("synthetic rollback")

    monkeypatch.setattr("gymbot.application.enqueue_input_cleanup", hold)
    task = asyncio.create_task(c.application.process_update(synthetic_update()))
    await entered.wait()
    try:
        assert not await rows(database, outbox)  # другая транзакция не видит намерение
        assert not c.transport.deleted
    finally:
        release.set()
    with pytest.raises(SafeError):
        await task
    for table in (account, dialog, outbox, poll_cursor):
        assert not await rows(database, table)
    monkeypatch.setattr("gymbot.application.enqueue_input_cleanup", enqueue)
    await c.update(synthetic_update())
    before = await cleanups(database)
    assert await c.application.process_update(synthetic_update()) == "duplicate"
    await c.flush()
    assert await cleanups(database) == before
    assert c.transport.deleted == [(101, 1001)]


@pytest.mark.parametrize(
    "failure", [PermanentRefusal(), UnknownDelivery(), TemporaryRefusal(60)]
)
async def test_delete_failures_preserve_business_and_live_card(database, failure):
    c = DeliveryClient(database)
    c.transport.delete_outcomes.extend([failure])
    c.autoflush = False
    await c.send("/start")
    for _ in range(2):
        c.clock.advance()
        assert await c.worker.run_once()
    jobs = await cleanups(database)
    assert len(await rows(database, account)) == 1
    assert (await c.current())[0].keyboard
    if isinstance(failure, PermanentRefusal):
        assert jobs[0]["status"] == "failed"
        assert c.transport.delete_attempts == [(101, 1001)]
    else:
        assert jobs[0]["status"] == "retry"
        c.clock.value += timedelta(seconds=61)
        await c.flush()
        assert (await cleanups(database))[0]["status"] == "sent"
        assert c.transport.delete_attempts == [(101, 1001), (101, 1001)]
    c.autoflush = True
    await c.send("Мои программы")
    assert "программы" in (await c.current())[0].text.lower()


async def test_retry_does_not_block_new_cards_and_maximum_attempts(database):
    c = DeliveryClient(database)
    original = c.transport.delete_message

    async def fail_first(chat, identifier):
        if identifier == 1001:
            c.transport.delete_attempts.append((chat, identifier))
            raise UnknownDelivery()
        await original(chat, identifier)

    c.transport.delete_message = fail_first
    await c.send("/start")
    c.clock.value += timedelta(seconds=3)
    await c.send("Мои программы")
    assert "программы" in (await c.current())[0].text.lower()
    for _ in range(6):
        c.clock.value += timedelta(seconds=40)
        await c.flush()
    job = (await cleanups(database))[0]
    assert job["status"] == "failed" and job["attempts"] == 5
    assert len([p for p in c.transport.delete_attempts if p == (101, 1001)]) == 5


async def test_crashed_delete_lease_is_idempotently_retried_on_restart(database):
    c = DeliveryClient(database)
    await c.send("/start")
    job = (await cleanups(database))[0]
    async with database.begin() as conn:
        from uuid import uuid4

        await conn.execute(
            outbox.update()
            .where(outbox.c.id == job["id"])
            .values(
                status="sending",
                message_id=None,
                lease_token=uuid4(),
                lease_until=c.clock.now() + timedelta(seconds=30),
            )
        )
    c.clock.value += timedelta(seconds=31)
    await c.restart()
    await c.flush()
    assert (await cleanups(database))[0]["status"] == "sent"
    assert c.transport.delete_attempts == [(101, 1001), (101, 1001)]
    assert c.transport.deleted == [(101, 1001)]


async def test_expired_input_never_reaches_transport(database):
    c = DeliveryClient(database)
    c.autoflush = False
    payload = synthetic_update()
    payload["message"]["date"] = int((c.clock.now() - timedelta(hours=48)).timestamp())
    await c.update(payload)
    await c.flush()
    assert (await cleanups(database))[0]["status"] == "cancelled"
    assert not c.transport.delete_attempts
    assert len(await rows(database, account)) == 1


async def test_real_bot_api_exact_target_and_no_callback_or_history_deletion(database):
    c = DeliveryClient(database)
    async with bot_api() as (transport, api):
        c.transport = transport
        c.poller = Poller(c.application, transport)
        await c.worker.close()
        c.worker = Worker(database, 999, transport, c.clock)
        history = Outgoing(101, "Прежнее сообщение", message_id=50)
        other = Outgoing(202, "Другой владелец", message_id=1001)
        api.messages[(101, 50)] = history
        api.messages[(202, 1001)] = other
        await c.send("/start")
        await c.click("Мои программы")
        await c.click("Создать")
        await c.send("HTTP программа")
        assert api.deletes == [(101, 1001), (101, 1004)]
        assert api.messages[(101, 50)] == history
        assert api.messages[(202, 1001)] == other
        assert api.methods.count("deleteMessage") == 2
        assert (await c.current())[0].keyboard
        assert (await rows(database, program))[0]["name"] == "HTTP программа"


@pytest.mark.parametrize(
    "code,description,parameters,status",
    [
        (400, "Bad Request: message to delete not found", None, "sent"),
        (400, "Bad Request: message can't be deleted", None, "failed"),
        (403, "Forbidden: bot was blocked by the user", None, "failed"),
        (429, "Too Many Requests", {"retry_after": 60}, "retry"),
        (500, "Internal Server Error", None, "retry"),
    ],
)
async def test_real_bot_api_delete_outcomes(
    database, code, description, parameters, status
):
    c = DeliveryClient(database)
    async with bot_api() as (transport, api):
        c.transport = transport
        c.poller = Poller(c.application, transport)
        await c.worker.close()
        c.worker = Worker(database, 999, transport, c.clock)
        api.delete_outcomes.append(
            dict(
                ok=False,
                error_code=code,
                description=description,
                parameters=parameters,
            )
        )
        c.autoflush = False
        await c.send("/start")
        for _ in range(2):
            c.clock.advance()
            assert await c.worker.run_once()
        assert (await cleanups(database))[0]["status"] == status
        assert len(await rows(database, account)) == 1
        assert (await c.current())[0].keyboard
        if status == "retry":
            before = len(api.sent)
            if code == 429:
                c.clock.value += timedelta(seconds=59)
                assert not await c.worker.run_once()
                assert len(api.sent) == before
                c.clock.value += timedelta(seconds=2)
            else:
                c.clock.value += timedelta(seconds=4)
            await c.flush()
            assert api.deletes == [(101, 1001), (101, 1001)]
            assert (await cleanups(database))[0]["status"] == "sent"


@pytest.mark.parametrize(
    "target,chat", [(None, 101), (0, 101), (-1, 101), (1001, 0), (1001, -101)]
)
async def test_database_rejects_unsafe_delete_target(database, target, chat):
    c = DeliveryClient(database)
    await c.send("/start")
    job = dict((await cleanups(database))[0])
    job.pop("id")
    job.update(semantic_key="synthetic-invalid", target_message_id=target, chat_id=chat)
    with pytest.raises(IntegrityError):
        async with database.begin() as conn:
            await conn.execute(outbox.insert().values(**job))


async def test_upgrade_0007_has_no_historic_deletes_and_preserves_delivery(database):
    c = DeliveryClient(database)
    c.autoflush = False
    await c.send("/start")
    async with database.begin() as conn:
        await conn.run_sync(
            lambda sync: command.downgrade(alembic_config(sync), "0007_pilot")
        )
        count = await conn.scalar(sa.text("SELECT count(*) FROM outbox"))
        assert count == 1
    await upgrade(database)
    assert not await cleanups(database)
    await c.flush()
    assert len(c.transport.sent) == 1 and not c.transport.deleted


async def test_old_input_deletes_do_not_hide_current_card(database):
    c = DeliveryClient(database)
    await c.send("/start")
    c.autoflush = False
    for _ in range(8):
        await c.send("Настройки")
        c.clock.advance()
        assert await c.worker.run_once()
    c.clock.value += timedelta(seconds=45)
    await c.send("Мои программы")
    before = len(c.transport.sent)
    for _ in range(4):
        c.clock.advance()
        assert await c.worker.run_once()
    assert any("программы" in msg.text.lower() for msg in c.transport.sent[before:])


async def test_non_429_delete_backoff_keeps_other_chat_available(database):
    c = DeliveryClient(database)
    c.transport.delete_outcomes.append(UnknownDelivery())
    c.autoflush = False
    await c.send("/start")
    for _ in range(2):
        c.clock.advance()
        assert await c.worker.run_once()
    await c.send("/start", user=202)
    c.clock.value += timedelta(milliseconds=500)
    assert await c.worker.run_once()
    assert c.transport.sent[-1].chat_id == 202


async def test_old_delete_suppressed_after_restore(database, tmp_path):
    c = DeliveryClient(database)
    c.autoflush = False
    await c.send("/start")
    archive = tmp_path / "copy.enc"
    ledger = ErasureLedger(tmp_path / "ledger", b"L" * 32)
    ledger.initialize()
    await backup(database, archive, b"B" * 32, c.clock.now())
    async with empty_target(database) as (target, schema):
        await restore(target, archive, b"B" * 32, ledger, c.clock.now())
        transport = MemoryTransport()
        worker = Worker(target, 999, transport, c.clock)
        try:
            for _ in range(3):
                c.clock.advance()
                await worker.run_once()
            assert not transport.delete_attempts
            assert sorted(
                j["status"]
                for j in await rows(target, outbox)
                if j["kind"] == "delete_input"
            ) == ["suppressed_restore"]
        finally:
            await worker.close()


async def test_old_cleanup_and_live_edits_both_make_progress(database):
    c = DeliveryClient(database)
    await c.send("/start")
    c.autoflush = False
    for _ in range(8):
        await c.send("Настройки")
        c.clock.advance()
        assert await c.worker.run_once()
    c.clock.value += timedelta(seconds=45)
    before = len(c.transport.deleted), len(c.transport.sent)
    for _ in range(6):
        await c.send("Настройки")
        c.clock.advance()
        assert await c.worker.run_once()
    assert len(c.transport.deleted) - before[0] == 3
    assert len(c.transport.sent) - before[1] == 3


@pytest.mark.parametrize("retry_after", [None, 60])
async def test_erasure_during_delete_preserves_real_retry_after(
    database, tmp_path, retry_after
):
    from gymbot.operations.erasure import erase
    from gymbot.storage.schema import delivery_budget

    c = DeliveryClient(database)
    c.autoflush = False
    ledger = ErasureLedger(tmp_path / "ledger", b"E" * 32)
    ledger.initialize()

    async def deleting(chat, identifier):
        assert (chat, identifier) == (101, 1001)
        async with database.begin() as conn:
            owner = (await conn.execute(sa.select(account))).mappings().one()
            await erase(conn, owner, ledger, c.clock.now())
        if retry_after:
            raise TemporaryRefusal(retry_after)

    c.transport.delete_message = deleting
    await c.send("/start")
    for _ in range(2):
        c.clock.advance()
        assert await c.worker.run_once()
    assert not await rows(database, account)
    assert not await rows(database, outbox)
    if retry_after:
        async with database.connect() as conn:
            pause = await conn.scalar(
                sa.select(delivery_budget.c.paused_until).where(
                    delivery_budget.c.chat_id == 0
                )
            )
        assert pause >= c.clock.now() + timedelta(seconds=60)


async def test_lost_http_delete_response_retries_same_target(database):
    c = DeliveryClient(database)
    async with bot_api() as (transport, api):
        c.transport = transport
        c.poller = Poller(c.application, transport)
        await c.worker.close()
        c.worker = Worker(database, 999, transport, c.clock)
        c.autoflush = False
        api.delete_outcomes.append("disconnect")
        await c.send("/start")
        for _ in range(2):
            c.clock.advance()
            assert await c.worker.run_once()
        assert (await cleanups(database))[0]["status"] == "retry"
        assert (await c.current())[0].keyboard
        c.clock.value += timedelta(seconds=3)
        await c.flush()
        assert api.deletes == [(101, 1001), (101, 1001)]
        assert (await cleanups(database))[0]["status"] == "sent"
