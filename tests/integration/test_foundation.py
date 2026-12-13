import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext

from gymbot.__main__ import synthetic_update
from gymbot.application import Application
from gymbot.delivery.worker import Worker
from gymbot.safety import SafeError
from gymbot.storage.database import check_database
from gymbot.storage.migrate import upgrade
from gymbot.storage.schema import (
    account,
    dialog,
    event,
    metadata,
    outbox,
    poll_cursor,
    processed_update,
)
from gymbot.telegram.messages import (
    EMPTY_PLAN,
    INTRODUCTION,
    PRIVACY,
    PRIVATE_ONLY,
    WELCOME,
)
from gymbot.telegram.poller import Poller
from gymbot.telegram.transport import (
    MemoryTransport,
    PermanentRefusal,
    TemporaryRefusal,
    UnknownDelivery,
)
from gymbot.version import SERVICE_VERSION
from tests.integration.admission import admitted_claim

pytestmark = pytest.mark.asyncio
START_MENU = f"{WELCOME}\n\nВерсия бота: {SERVICE_VERSION}"


FIRST_START = f"{WELCOME}\n\n{PRIVACY}Версия бота: {SERVICE_VERSION}"


class Clock:
    def __init__(self):
        self.value = datetime(2026, 12, 13, 7, tzinfo=UTC)

    def now(self):
        return self.value

    def advance(self, seconds):
        self.value += timedelta(seconds=seconds)


async def rows(engine, table):
    async with engine.connect() as connection:
        return (await connection.execute(sa.select(table))).mappings().all()


async def replies(engine):
    """Исходящие ответы F; задания delete_input проверяются отдельно в GYM-008."""
    async with engine.connect() as connection:
        return (
            (
                await connection.execute(
                    sa.select(outbox)
                    .where(outbox.c.kind != "delete_input")
                    .order_by(outbox.c.id)
                )
            )
            .mappings()
            .all()
        )


async def test_migration_repeat_and_restart_preserve_data(database):
    await check_database(database)
    app = Application(database, 999, Clock())
    await app.process_update(synthetic_update())
    await upgrade(database)
    await database.dispose()  # новые соединения после рестарта процесса
    await check_database(database)
    assert len(await rows(database, account)) == 1
    assert len(await replies(database)) == 1
    async with database.connect() as connection:
        differences = await connection.run_sync(
            lambda conn: compare_metadata(MigrationContext.configure(conn), metadata)
        )
    assert differences == []


async def test_start_new_start_and_draft_preservation(database):
    clock = Clock()
    app = Application(database, 999, clock)
    assert await app.process_update(synthetic_update()) == "start"
    first = (await rows(database, dialog))[0]
    async with database.begin() as connection:
        await connection.execute(
            dialog.update().values(draft={"synthetic_draft": ["12", "10"]})
        )
    assert await app.process_update(synthetic_update(1002)) == "start"
    current = (await rows(database, dialog))[0]
    assert current["owner_id"] == first["owner_id"]
    assert current["draft"] == {"synthetic_draft": ["12", "10"]}
    assert current["version"] == 2
    jobs = await replies(database)
    assert jobs[0]["text"] == FIRST_START
    assert jobs[1]["text"] == START_MENU
    assert len(await rows(database, account)) == 1
    assert (await rows(database, poll_cursor))[0]["next_offset"] == 1003


async def test_concurrent_duplicate_creates_one_effect(database):
    app = Application(database, 999, Clock())
    results = await asyncio.gather(
        app.process_update(synthetic_update()), app.process_update(synthetic_update())
    )
    assert sorted(results) == ["duplicate", "start"]
    for table in (account, dialog, processed_update):
        assert len(await rows(database, table)) == 1
    assert len(await replies(database)) == 1
    assert len(await rows(database, outbox)) == 2
    events = await rows(database, event)
    assert {item["type"] for item in events} == {"update.received", "update.duplicate"}
    assert len(events) == 2


async def test_commit_then_new_worker_delivers_once(database):
    clock = Clock()
    app = Application(database, 999, clock)
    await app.process_update(synthetic_update())
    await database.dispose()
    transport = MemoryTransport()
    worker = Worker(database, 999, transport, clock)
    assert await worker.run_once()
    assert not await Worker(database, 999, transport, clock).run_once()
    assert len(transport.sent) == 1
    assert (await replies(database))[0]["status"] == "sent"
    assert {row["source"] for row in await rows(database, event)} == {
        "telegram",
        "worker",
    }


async def test_two_users_and_group_are_isolated(database):
    clock = Clock()
    app = Application(database, 999, clock)
    await app.process_update(synthetic_update(1001, 101))
    await app.process_update(synthetic_update(1002, 202, "/train"))
    group = synthetic_update(1003, 101, "/start", chat_type="group")
    group["message"]["chat"]["id"] = -303
    await app.process_update(group)
    transport = MemoryTransport()
    worker = Worker(database, 999, transport, clock)
    for _ in range(3):
        assert await worker.run_once()
        clock.advance(1)  # T: общий бюджет бота действует и между разными чатами.
    assert len(await rows(database, account)) == 2
    assert {(item.chat_id, item.text) for item in transport.sent} == {
        (101, FIRST_START),
        (202, INTRODUCTION + EMPTY_PLAN),
        (-303, PRIVATE_ONLY),
    }
    assert "101" not in transport.sent[-1].text
    assert "202" not in transport.sent[-1].text
    group_event = [
        item for item in await rows(database, event) if item["reason"] == "private_only"
    ][0]
    assert group_event["owner_id"] is None


async def test_known_refusal_retry_and_recovery(database):
    clock = Clock()
    await Application(database, 999, clock).process_update(synthetic_update())
    transport = MemoryTransport(outcomes=[TemporaryRefusal(7)])
    worker = Worker(database, 999, transport, clock)
    assert await worker.run_once()
    job = (await replies(database))[0]
    assert job["status"] == "retry" and job["attempts"] == 1
    assert not transport.sent
    clock.advance(6)
    assert not await worker.run_once()
    clock.advance(1)
    assert await Worker(database, 999, transport, clock).run_once()
    assert len(transport.sent) == 1
    assert (await replies(database))[0]["status"] == "sent"


@pytest.mark.parametrize(
    "failure,status", [(PermanentRefusal(), "failed"), (UnknownDelivery(), "uncertain")]
)
async def test_terminal_failure_is_not_replayed(database, failure, status):
    clock = Clock()
    await Application(database, 999, clock).process_update(synthetic_update())
    transport = MemoryTransport(outcomes=[failure])
    worker = Worker(database, 999, transport, clock)
    assert await worker.run_once()
    clock.advance(100)
    assert await Worker(database, 999, transport, clock).run_once()  # cleanup
    clock.advance(1)
    assert not await Worker(database, 999, transport, clock).run_once()
    assert not transport.sent
    assert (await replies(database))[0]["status"] == status


async def test_expired_sending_is_uncertain_not_resent(database):
    clock = Clock()
    await Application(database, 999, clock).process_update(synthetic_update())
    worker = Worker(database, 999, MemoryTransport(), clock)
    frame = await worker._claim()
    assert await admitted_claim(worker, frame)  # HTTP мог начаться после допуска
    clock.advance(31)
    restarted_transport = MemoryTransport()
    assert await Worker(database, 999, restarted_transport, clock).run_once()
    assert restarted_transport.deleted == [(101, 1001)]
    assert not restarted_transport.sent
    assert (await replies(database))[0]["status"] == "uncertain"


async def test_two_workers_do_not_send_same_job(database):
    clock = Clock()
    await Application(database, 999, clock).process_update(synthetic_update())
    transport = MemoryTransport()
    results = await asyncio.gather(
        Worker(database, 999, transport, clock).run_once(),
        Worker(database, 999, transport, clock).run_once(),
    )
    assert sorted(results) == [False, True]
    assert len(transport.sent) == 1


async def test_chat_order_blocks_later_message_during_retry(database):
    clock = Clock()
    app = Application(database, 999, clock)
    await app.process_update(synthetic_update())
    await app.process_update(synthetic_update(1002))
    transport = MemoryTransport(outcomes=[TemporaryRefusal(7)])
    worker = Worker(database, 999, transport, clock)
    assert await worker.run_once()
    assert not await worker.run_once()
    clock.advance(7)
    assert await worker.run_once()
    assert not await worker.run_once()  # примерно одно сообщение в секунду на чат
    clock.advance(1)
    assert await worker.run_once()
    assert [item.text for item in transport.sent] == [
        FIRST_START,
        START_MENU,
    ]


async def test_week_idle_reused_id_does_not_conflict_with_old_outbox(database):
    clock = Clock()
    app = Application(database, 999, clock)
    await app.process_update(synthetic_update())
    clock.advance(8 * 86400)
    assert await app.offset() is None
    assert await app.process_update(synthetic_update()) == "start"
    jobs = await replies(database)
    assert len(jobs) == 2
    assert len({job["semantic_key"] for job in jobs}) == 2
    assert len(await rows(database, account)) == 1
    assert (await rows(database, poll_cursor))[0]["next_offset"] == 1002


async def test_rollback_does_not_advance_cursor_or_leave_partial_state(
    database, monkeypatch, capsys
):
    async def fail(*args, **kwargs):
        raise RuntimeError("synthetic_secret SQL and original update")

    monkeypatch.setattr("gymbot.application.write_event", fail)
    with pytest.raises(SafeError) as caught:
        await Application(database, 999, Clock()).process_update(synthetic_update())
    assert "synthetic_secret" not in str(caught.value)
    for table in (account, dialog, processed_update, event, outbox, poll_cursor):
        assert await rows(database, table) == []
    assert "original update" not in capsys.readouterr().out


async def test_poll_commits_only_successful_prefix_and_replays(database, monkeypatch):
    clock = Clock()
    app = Application(database, 999, clock)
    real_process = app.process_update

    async def fail_second(payload, **kwargs):
        if payload["update_id"] == 1002:
            raise SafeError("Синтетический отказ.")
        return await real_process(payload, **kwargs)

    monkeypatch.setattr(app, "process_update", fail_second)
    updates = [synthetic_update(1001), synthetic_update(1002)]
    with pytest.raises(SafeError):
        await Poller(app, MemoryTransport(updates)).run_once()
    assert await app.offset() == 1002
    monkeypatch.setattr(app, "process_update", real_process)
    transport = MemoryTransport(updates)
    assert await Poller(app, transport).run_once() == 1
    assert transport.poll_offsets == [1002]
    assert len(await replies(database)) == 2
    assert await app.offset() == 1003


async def test_untrusted_payload_and_identifiers_absent_from_diagnostics(
    database, capsys
):
    app = Application(database, 999, Clock())
    user_id = 9876543210123
    raw = synthetic_update(7654321, user_id, "synthetic_private_message")
    await app.process_update(raw)
    with pytest.raises(SafeError) as caught:
        await app.process_update({"update_id": "synthetic_token_secret", "raw": raw})
    stdout = capsys.readouterr().out
    output = stdout + str(caught.value) + repr(caught.value)
    for forbidden in (
        str(user_id),
        "synthetic_private_message",
        "synthetic_token_secret",
        "7654321",
    ):
        assert forbidden not in output
    for line in stdout.splitlines():
        assert json.loads(line)["schema_version"] == 1
    events = await rows(database, event)
    assert all("synthetic_private_message" not in str(item) for item in events)


async def test_unsupported_update_advances_cursor_without_reply(database):
    app = Application(database, 999, Clock())
    assert await app.process_update({"update_id": 1001}) == "unsupported"
    assert await app.offset() == 1002
    assert await rows(database, account) == []
    assert await rows(database, outbox) == []


async def test_expired_worker_cannot_confirm_delivered_response(database):
    clock = Clock()
    await Application(database, 999, clock).process_update(synthetic_update())

    class SlowTransport(MemoryTransport):
        async def send(self, message):
            clock.advance(31)
            # Другой worker уже восстановил истёкшую попытку как uncertain.
            cleanup = MemoryTransport()
            assert not await Worker(database, 999, cleanup, clock).run_once()
            assert cleanup.deleted == []  # send-gate удерживает первый HTTP
            assert not cleanup.sent
            return await super().send(message)

    transport = SlowTransport()
    assert await Worker(database, 999, transport, clock).run_once()
    assert len(transport.sent) == 1
    assert (await replies(database))[0]["status"] == "uncertain"


async def test_known_refusals_stop_after_bounded_attempts(database):
    clock = Clock()
    await Application(database, 999, clock).process_update(synthetic_update())
    transport = MemoryTransport(outcomes=[TemporaryRefusal(1) for _ in range(5)])
    worker = Worker(database, 999, transport, clock)
    for _ in range(10):
        if (await replies(database))[0]["attempts"] == 5:
            break
        assert await worker.run_once()
        clock.advance(60)
    assert not await worker.run_once()
    job = (await replies(database))[0]
    assert job["status"] == "failed" and job["attempts"] == 5
    assert not transport.sent


async def test_poll_batch_uses_server_received_time_for_every_update(database):
    clock = Clock()
    app = Application(database, 999, clock)
    transport = MemoryTransport([synthetic_update(1001), synthetic_update(1002)])
    assert await Poller(app, transport).run_once() == 2
    for row in await rows(database, processed_update):
        assert row["received_at"] == clock.now()
        assert row["processed_at"] == clock.now()


async def test_private_identity_mismatch_does_not_create_owner(database):
    raw = synthetic_update()
    raw["message"]["chat"]["id"] = 202
    assert (
        await Application(database, 999, Clock()).process_update(raw)
        == "identity_mismatch"
    )
    assert await rows(database, account) == []
    assert await rows(database, outbox) == []


async def test_only_one_live_poller_holds_advisory_lock(database):
    entered = asyncio.Event()

    class WaitingTransport(MemoryTransport):
        async def get_updates(self, offset, limit=100):
            entered.set()
            await asyncio.Event().wait()

    app = Application(database, 999, Clock())
    task = asyncio.create_task(Poller(app, WaitingTransport()).run())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        with pytest.raises(SafeError, match="уже запущен"):
            await Poller(app, MemoryTransport()).run()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_schema_version_is_checked_at_start(database):
    async with database.begin() as connection:
        await connection.execute(
            sa.text("UPDATE alembic_version SET version_num='outdated'")
        )
    with pytest.raises(SafeError, match="миграции"):
        await check_database(database)


@pytest.mark.parametrize("fail_demo", [False, True])
async def test_demo_cannot_consume_working_outbox(database, monkeypatch, fail_demo):
    from gymbot.__main__ import execute

    await Application(database, 888, Clock()).process_update(
        synthetic_update(1001, 202)
    )
    tables = (account, dialog, event, outbox, processed_update, poll_cursor)
    before = {table.name: await rows(database, table) for table in tables}
    from uuid import uuid4

    from gymbot.storage.migrate import upgrade as original_upgrade

    demo_id = uuid4()
    demo_schema = "gymbot_demo_" + demo_id.hex
    monkeypatch.setattr("gymbot.__main__.uuid4", lambda: demo_id)
    observed = []

    async def observe_upgrade(isolated):
        async with isolated.connect() as connection:
            current = await connection.scalar(sa.text("SELECT current_schema()"))
        observed.append(current)
        if fail_demo:
            raise RuntimeError("synthetic_demo_failure")
        await original_upgrade(isolated)

    monkeypatch.setattr("gymbot.__main__.upgrade", observe_upgrade)
    async with database.connect() as connection:
        schema = await connection.scalar(sa.text("SELECT current_schema()"))
    url = database.url.update_query_dict({"options": f"-csearch_path={schema}"})
    monkeypatch.setenv("GYMBOT_DATABASE_URL", url.render_as_string(hide_password=False))
    monkeypatch.setenv("GYMBOT_BOT_ID", "888")
    if fail_demo:
        with pytest.raises(SafeError):
            await execute("demo")
    else:
        await execute("demo")
    assert observed == [demo_schema]
    for table in tables:
        assert await rows(database, table) == before[table.name]
    assert (await replies(database))[0]["status"] == "queued"
    async with database.connect() as connection:
        remains = await connection.scalar(
            sa.text("SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname=:schema)"),
            {"schema": demo_schema},
        )
    assert not remains


@pytest.mark.parametrize("first_command", ["/start", "/train"])
async def test_first_private_entry_explains_storage_and_first_program_once(
    database, first_command
):
    app = Application(database, 999, Clock())
    await app.process_update(synthetic_update(1001, 101, first_command))
    await app.process_update(synthetic_update(1001, 101, first_command))
    await app.process_update(synthetic_update(1002, 101, "/start"))
    await app.process_update(synthetic_update(1003, 101, "/train"))
    jobs = await replies(database)
    assert len(jobs) == 3
    assert "сохраняет ваши программы" in jobs[0]["text"]
    assert jobs[0]["text"] == (
        FIRST_START if first_command == "/start" else INTRODUCTION + EMPTY_PLAN
    )
    assert jobs[1]["text"] == START_MENU
    assert jobs[2]["text"] == EMPTY_PLAN
    assert "сохраняет ваши программы" not in jobs[1]["text"]
    assert "создайте первую программу" not in jobs[1]["text"]
    from gymbot.storage.schema import workout

    assert not await rows(database, workout)


async def test_chat_migration_refusal_cannot_retarget_private_delivery(database):
    from types import SimpleNamespace

    from aiogram.exceptions import TelegramMigrateToChat
    from aiogram.methods import SendMessage

    from gymbot.telegram.transport import TelegramTransport

    clock = Clock()
    await Application(database, 999, clock).process_update(synthetic_update())
    attempted_chats = []

    async def send_message(**kwargs):
        attempted_chats.append(kwargs["chat_id"])
        raise TelegramMigrateToChat(
            method=SendMessage(chat_id=101, text="test"),
            message="synthetic_private_error",
            migrate_to_chat_id=-404,
        )

    async def delete_message(**kwargs):
        assert kwargs["chat_id"] == 101 and kwargs["message_id"] == 1001
        return True

    transport = TelegramTransport(
        SimpleNamespace(send_message=send_message, delete_message=delete_message)
    )
    worker = Worker(database, 999, transport, clock)
    assert await worker.run_once()
    clock.advance(60)
    assert await worker.run_once()  # точное удаление входящего сообщения
    clock.advance(1)
    assert not await worker.run_once()
    assert attempted_chats == [101]
    assert (await replies(database))[0]["chat_id"] == 101
    assert (await replies(database))[0]["status"] == "failed"
    assert (await rows(database, account))[0]["private_chat_id"] == 101


@pytest.mark.parametrize("next_id", [1001, 9000])
async def test_delayed_old_update_cannot_hide_smaller_or_reused_id(database, next_id):
    clock = Clock()
    app = Application(database, 999, clock)
    old = synthetic_update(9000)
    old["message"]["date"] = int((clock.now() - timedelta(hours=12)).timestamp())
    await Poller(app, MemoryTransport([old])).run_once()
    assert await app.offset() == 9001
    # По Telegram прошло 7д1ч; по серверному received_at только 6д13ч.
    clock.advance(6 * 86400 + 13 * 3600)
    transport = MemoryTransport([synthetic_update(next_id)])
    assert await Poller(app, transport).run_once() == 1
    assert transport.poll_offsets == [None]  # транспорт реально отсекает ID < offset
    assert len(await replies(database)) == 2
    assert await app.offset() == next_id + 1


async def test_idle_cursor_reset_boundary_has_a_day_of_safety_margin(database):
    clock = Clock()
    app = Application(database, 999, clock)
    await app.process_update(synthetic_update(9000))
    clock.advance(5 * 86400 - 1)
    assert await app.offset() == 9001
    clock.advance(2)
    assert await app.offset() is None
    assert await rows(database, processed_update) == []


async def test_postgres_tests_share_cli_loop_factory(database):
    import sys

    loop = asyncio.get_running_loop()
    if sys.platform == "win32":
        assert isinstance(loop, asyncio.SelectorEventLoop)
    await check_database(database)
