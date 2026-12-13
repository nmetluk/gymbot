"""Эксплуатационные сценарии X на реальной PostgreSQL 17 и синтетике."""

import json
from contextlib import asynccontextmanager
from uuid import UUID

import pytest
import sqlalchemy as sa

from gymbot.operations.erasure import ErasureLedger, erase_rows, replay
from gymbot.storage.schema import account, erasure_receipt, event, outbox, work_set
from tests.integration.test_delivery import DeliveryClient, rows

pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def empty_target(database):
    from uuid import uuid4

    from gymbot.storage.database import make_engine

    async with database.connect() as c:
        schema = await c.scalar(sa.text("SELECT current_schema()"))
    name = "gymbot_restore_" + uuid4().hex
    admin = make_engine(database.url)
    async with admin.connect() as c:
        c = await c.execution_options(isolation_level="AUTOCOMMIT")
        await c.execute(sa.text(f'CREATE DATABASE "{name}"'))
    target = make_engine(
        database.url.set(database=name), options=f"-csearch_path={schema}"
    )
    try:
        yield target, schema
    finally:
        await target.dispose()
        async with admin.connect() as c:
            c = await c.execution_options(isolation_level="AUTOCOMMIT")
            await c.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        await admin.dispose()


async def test_backup_interruption_does_not_publish_partial_archive(
    database, tmp_path, monkeypatch
):
    import importlib

    from gymbot.safety import SafeError

    module = importlib.import_module("gymbot.operations.backup")
    archive = tmp_path / "snapshot.enc"

    def interrupted(source, destination, key, info):
        destination.write_bytes(b"incomplete")
        raise OSError("synthetic interruption")

    original = module.encrypt
    monkeypatch.setattr(module, "encrypt", interrupted)
    with pytest.raises(SafeError):
        await module.backup(database, archive, b"B" * 32)
    assert not archive.exists()
    assert not list(tmp_path.glob(".gymbot-backup-*"))
    monkeypatch.setattr(module, "encrypt", original)
    await module.backup(database, archive, b"B" * 32)
    complete = archive.read_bytes()
    with pytest.raises(SafeError):
        await module.backup(database, archive, b"B" * 32)
    assert archive.read_bytes() == complete


@pytest.mark.parametrize("boundary", ["imported", "replay", "fence"])
async def test_restore_interruption_is_gated_and_resumable(
    database, tmp_path, monkeypatch, boundary
):
    import importlib
    from datetime import UTC, datetime

    from gymbot.__main__ import synthetic_update
    from gymbot.application import Application
    from gymbot.operations import gate
    from gymbot.safety import SafeError
    from gymbot.storage.database import check_database

    module = importlib.import_module("gymbot.operations.backup")
    ledger = ErasureLedger(tmp_path / "ledger.jsonl", b"E" * 32)
    ledger.initialize()
    c = DeliveryClient(database)
    await c.send("/start")
    original_owner = (await rows(database, account))[0]
    archive = tmp_path / "snapshot.enc"
    now = datetime.now(UTC)
    await module.backup(database, archive, b"B" * 32, now)
    ledger.append(original_owner["id"], now)
    async with empty_target(database) as (target, schema):
        # Отсутствующий внешний журнал: ни одной записи/служебной схемы в цели.
        missing = ErasureLedger(tmp_path / "typo.jsonl", b"E" * 32)
        with pytest.raises(SafeError):
            await module.restore(target, archive, b"B" * 32, missing, now)
        async with target.connect() as conn:
            assert not await gate.exists(conn)
            assert not await conn.scalar(
                sa.text("SELECT to_regclass(:relation)"),
                {"relation": schema + ".account"},
            )
        update = gate.update
        replay_rows = module.replay_rows
        fence_rows = module.fence_rows

        async def interrupted_update(conn, schema, **values):
            if values.get("stage") == "imported":
                raise OSError("after external pg_restore commit")
            await update(conn, schema, **values)

        async def interrupted(*args, **kwargs):
            raise OSError("synthetic interruption")

        if boundary == "imported":
            monkeypatch.setattr(gate, "update", interrupted_update)
        elif boundary == "replay":
            monkeypatch.setattr(module, "replay_rows", interrupted)
        else:
            monkeypatch.setattr(module, "fence_rows", interrupted)
        with pytest.raises(SafeError):
            await module.restore(target, archive, b"B" * 32, ledger, now)
        with pytest.raises(SafeError):
            await check_database(target)
        with pytest.raises(SafeError):
            await Application(target, 999).process_update(synthetic_update())
        async with target.connect() as conn:
            state = await gate.state(conn, schema)
            assert state["stage"] != "ready"
        monkeypatch.setattr(gate, "update", update)
        monkeypatch.setattr(module, "replay_rows", replay_rows)
        monkeypatch.setattr(module, "fence_rows", fence_rows)
        result = await module.restore(target, archive, b"B" * 32, ledger, now)
        assert result["erased_profiles"] == 1
        assert not await rows(target, account)
        await check_database(target)
        # Повтор готового restore не импортирует снимок и не повышает эпоху снова.
        assert await module.restore(target, archive, b"B" * 32, ledger, now) == result


async def test_user_erasure_repeat_old_keys_other_owner_and_replay(database, tmp_path):
    c = DeliveryClient(database)
    ledger = ErasureLedger(tmp_path / "separate-ledger.jsonl", b"E" * 32)
    ledger.initialize()
    c.application.erasure_ledger = ledger
    await c.build((("15", "12"),))
    await c.launch()
    await c.press(1, "→ 1.")
    old = await c.position_button(1, "→ 2.")
    await c.send("/start", user=202)
    second = next(
        o for o in await rows(database, account) if o["telegram_user_id"] == 202
    )
    original = next(
        o for o in await rows(database, account) if o["telegram_user_id"] == 101
    )
    await c.send("Настройки")
    await c.click("Удалить мои данные")
    token, message_id = await c.button("Да, удалить все мои данные")
    payload = c.callback(token, message_id)
    await c.update(payload)
    owners = await rows(database, account)
    assert [o["id"] for o in owners] == [second["id"]]
    assert not await rows(database, work_set)
    assert not any(j["chat_id"] == 101 for j in await rows(database, outbox))
    assert len(await rows(database, erasure_receipt)) == 1
    assert await c.application.process_update(payload) == "duplicate"
    await c.update(c.callback(*old))
    assert not any(o["telegram_user_id"] == 101 for o in await rows(database, account))
    await c.send("/start")
    fresh = next(
        o for o in await rows(database, account) if o["telegram_user_id"] == 101
    )
    assert fresh["id"] != original["id"] and not await rows(database, work_set)
    content = ledger.path.read_text(encoding="utf-8")
    assert str(original["id"]) not in content and "telegram_user_id" not in content
    assert await replay(database, ledger, c.clock.now()) == 0
    assert any(o["id"] == fresh["id"] for o in await rows(database, account))
    # Имитируем восстановленный старый профиль без изменения нового поколения.
    async with database.begin() as conn:
        await erase_rows(conn, fresh)
        await conn.execute(account.insert().values(**dict(original)))
    assert await replay(database, ledger, c.clock.now()) == 1
    assert await replay(database, ledger, c.clock.now()) == 0
    assert (await rows(database, account))[0]["id"] == second["id"]


async def test_jsonl_correlation_receive_commit_delivery_has_no_request_data(
    database, capsys
):
    c = DeliveryClient(database)
    await c.send("/start")
    events = await rows(database, event)
    original = next(e for e in events if e["source"] == "telegram")
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    correlation = str(original["correlation_id"])
    related = [r for r in records if r["correlation_id"] == correlation]
    assert {r["phase"] for r in related} >= {"receive", "commit", "attempt", "finish"}
    assert all(r["duration_unit"] == "ms" and r["duration"] >= 0 for r in related)
    assert UUID(correlation)
    assert all(
        set(r)
        == {
            "schema_version",
            "service_version",
            "database_revision",
            "timestamp",
            "severity",
            "code",
            "correlation_id",
            "phase",
            "duration",
            "duration_unit",
            "outcome",
        }
        for r in records
    )
    assert all(
        "/start" not in json.dumps(r) and "telegram_user_id" not in json.dumps(r)
        for r in records
    )


async def build_user(c, user, values):
    await c.send("/start", user=user)
    for label in ("Мои программы", "Создать"):
        await c.click(label, user=user)
    await c.send("Синтетическая программа", user=user)
    await c.click("Добавить упражнение", user=user)
    await c.click("Создать новое", user=user)
    await c.send("Упражнение", user=user)
    await c.click("Пропустить", user=user)
    for value in values:
        await c.click(value, user=user)
    await c.click("Сохранить", user=user)
    await c.click("Начать тренировку", user=user)
    await c.click("Все сразу", user=user)


async def test_real_encrypted_backup_restore_deletion_and_fencing(database, tmp_path):
    from datetime import timedelta
    from time import perf_counter
    from uuid import uuid4

    from alembic import command

    from gymbot.application import Application
    from gymbot.delivery import timers
    from gymbot.delivery.worker import Worker
    from gymbot.operations.backup import backup, restore
    from gymbot.operations.recovery import fence
    from gymbot.storage.database import make_engine
    from gymbot.storage.migrate import alembic_config, upgrade
    from gymbot.storage.schema import work_timer, workout
    from gymbot.telegram.transport import MemoryTransport

    c = DeliveryClient(database)
    ledger = ErasureLedger(tmp_path / "outside-copy.jsonl", b"E" * 32)
    ledger.initialize()
    c.application.erasure_ledger = ledger
    await c.build((("15", "12"),))
    await c.launch()
    await build_user(c, 202, ("15", "12"))
    await build_user(c, 303, ("15",))
    async with database.begin() as conn:
        await conn.execute(
            account.update()
            .where(account.c.telegram_user_id == 202)
            .values(rest_seconds=60)
        )
        # Настройка зафиксирована на старте; назначаем синтетический интервал снимка.
        from gymbot.storage.schema import work_slot

        owner202 = await conn.scalar(
            sa.select(account.c.id).where(account.c.telegram_user_id == 202)
        )
        await conn.execute(
            work_slot.update().where(work_slot.c.owner_id == owner202).values(rest=60)
        )
    c.autoflush = False
    await c.press(1, "→ 1.", user=202)
    old = await c.position_button(1, "→ 1.", user=202)
    await c.press(1, "→ 1.", user=303)
    c.clock.value = max(
        t["due_at"] for t in await rows(database, work_timer) if t["due_at"]
    )
    async with database.begin() as conn:
        await timers.scan(conn, 999, c.clock.now())
    # Копия поддерживаемой предыдущей R: факты и очередь сохранены при downgrade.
    async with database.begin() as conn:
        schema = await conn.scalar(sa.text("SELECT current_schema()"))
        await conn.run_sync(
            lambda sync: command.downgrade(
                alembic_config(sync), "0006_reports_navigation"
            )
        )
    archive = tmp_path / "synthetic.pg.enc"
    await backup(database, archive, b"B" * 32, c.clock.now())
    await upgrade(database)
    c.autoflush = True
    await c.flush()
    assert sum(m.text == "Время отдыха истекло" for m in c.transport.sent) == 1
    assert sum(m.text.startswith("Поздравляем!") for m in c.transport.sent) == 1
    await c.send("Настройки")
    await c.click("Удалить мои данные")
    await c.click("Да, удалить все мои данные")
    await fence(database, c.clock.now())
    assert not await c.worker.run_once() and c.worker.fenced
    target_name = "gymbot_restore_" + uuid4().hex
    admin = make_engine(database.url, options=None)
    async with admin.connect() as conn:
        conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        await conn.execute(sa.text(f'CREATE DATABASE "{target_name}"'))
    target = make_engine(
        database.url.set(database=target_name), options=f"-csearch_path={schema}"
    )
    transport = MemoryTransport()
    worker = Worker(target, 999, transport, c.clock)
    started = perf_counter()
    try:
        report = await restore(
            target, archive, b"B" * 32, ledger, c.clock.now() + timedelta(seconds=1)
        )
        assert (
            report["revision"] == "0006_reports_navigation"
            and report["erased_profiles"] == 1
        )
        assert perf_counter() - started < 4 * 3600
        assert {o["telegram_user_id"] for o in await rows(target, account)} == {
            202,
            303,
        }
        assert await rows(target, work_set)
        assert any(
            w["status"] == "active" and w["pending_count"] == 1
            for w in await rows(target, workout)
        )
        for _ in range(10):
            c.clock.advance()
            if not await worker.run_once():
                break
        assert not transport.sent
        assert any(
            j["status"] == "suppressed_restore" for j in await rows(target, outbox)
        )
        app = Application(target, 999, c.clock, erasure_ledger=ledger)
        assert await app.process_update(c.callback(*old, user=202)) == "stale"
        from gymbot.__main__ import synthetic_update

        assert (
            await app.process_update(synthetic_update(next(c.updates), 303, "/result"))
            == "reports.result"
        )
        assert (
            await app.process_update(synthetic_update(next(c.updates), 202, "/resume"))
            == "workout.resumed"
        )
    finally:
        await worker.close()
        await target.dispose()
        async with admin.connect() as conn:
            conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await conn.execute(sa.text(f'DROP DATABASE "{target_name}" WITH (FORCE)'))
        await admin.dispose()


async def test_runtime_and_backup_roles_are_minimal(database, tmp_path):
    from uuid import uuid4

    from gymbot.__main__ import synthetic_update
    from gymbot.application import Application
    from gymbot.operations.roles import provision
    from gymbot.storage.database import make_engine

    prefix = "gx_" + uuid4().hex[:12]
    migrator, runtime, backup = [
        prefix + suffix for suffix in ("_ddl", "_app", "_read")
    ]
    login = prefix + "_login"
    async with database.connect() as conn:
        schema = await conn.scalar(sa.text("SELECT current_schema()"))
    app = None
    try:
        await provision(database, migrator, runtime, backup)
        await provision(database, migrator, runtime, backup)
        async with database.begin() as conn:
            await conn.execute(
                sa.text(
                    f"CREATE ROLE \"{login}\" LOGIN PASSWORD 'synthetic_only_pilot' "
                    f'IN ROLE "{runtime}"'
                )
            )
        app = make_engine(
            database.url.set(username=login, password="synthetic_only_pilot"),
            options=f"-csearch_path={schema}",
        )
        application = Application(app, 999)
        assert await application.process_update(synthetic_update()) == "start"
        async with app.connect() as conn:
            assert (
                await conn.scalar(sa.select(sa.func.count()).select_from(account)) == 1
            )
        for statement in (
            f'CREATE TABLE "{schema}".forbidden(id int)',
            "UPDATE alembic_version SET version_num=version_num",
            "SELECT * FROM erasure_receipt",
        ):
            with pytest.raises(sa.exc.DBAPIError):
                async with app.begin() as conn:
                    await conn.execute(sa.text(statement))
        async with database.connect() as conn:
            rights = (
                await conn.execute(
                    sa.text(
                        "SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,"
                        "rolbypassrls FROM pg_roles WHERE rolname=:name"
                    ),
                    {"name": runtime},
                )
            ).one()
            assert not any(rights)
            assert await conn.scalar(
                sa.text("SELECT has_table_privilege(:role,'account','SELECT')"),
                {"role": backup},
            )
            assert not await conn.scalar(
                sa.text("SELECT has_table_privilege(:role,'account','DELETE')"),
                {"role": backup},
            )
    finally:
        if app:
            await app.dispose()
        async with database.begin() as conn:
            for name in (login, migrator, runtime, backup):
                exists = await conn.scalar(
                    sa.text("SELECT 1 FROM pg_roles WHERE rolname=:name"),
                    {"name": name},
                )
                if exists:
                    await conn.execute(
                        sa.text(f'REASSIGN OWNED BY "{name}" TO CURRENT_USER')
                    )
                    await conn.execute(sa.text(f'DROP OWNED BY "{name}"'))
                    await conn.execute(sa.text(f'DROP ROLE "{name}"'))
