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


async def test_outstanding_erasure_survives_31_day_downtime(database, tmp_path):
    from datetime import UTC, datetime, timedelta

    from gymbot.__main__ import synthetic_update
    from gymbot.application import Application

    now = datetime.now(UTC)
    await Application(database, 999).process_update(synthetic_update())
    owner = (await rows(database, account))[0]
    ledger = ErasureLedger(tmp_path / "ledger", b"E" * 32)
    ledger.initialize()
    ledger.append(owner["id"], now)  # fsync успел, SQL commit ещё нет.
    assert await replay(database, ledger, now + timedelta(days=31)) == 1
    assert not await rows(database, account)


async def test_custom_schema_restore_refuses_default_search_path(database, tmp_path):
    from gymbot.operations.backup import backup, restore
    from gymbot.safety import SafeError
    from gymbot.storage.database import make_engine

    c = DeliveryClient(database)
    await c.send("/start")
    ledger = ErasureLedger(tmp_path / "ledger", b"E" * 32)
    ledger.initialize()
    archive = tmp_path / "snapshot.enc"
    await backup(database, archive, b"B" * 32)
    async with empty_target(database) as (correct, schema):
        wrong = make_engine(correct.url)
        try:
            with pytest.raises(SafeError):
                await restore(wrong, archive, b"B" * 32, ledger)
            async with correct.connect() as conn:
                from gymbot.operations import gate

                assert not await gate.exists(conn)
                assert not await conn.scalar(
                    sa.text("SELECT to_regclass(:relation)"),
                    {"relation": schema + ".account"},
                )
        finally:
            await wrong.dispose()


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


@pytest.mark.parametrize(
    "source_revision",
    [
        "0006_reports_navigation",
        "0007_pilot",
        "0008_input_cleanup",
        "0009_dispatch_admission",
        "0010_bot_cleanup",
        "0011_exercise_chart",
        "0012_results_export",
        "0013_program_sharing",
    ],
)
async def test_real_encrypted_backup_restore_deletion_and_fencing(
    database, tmp_path, source_revision
):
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
            lambda sync: command.downgrade(alembic_config(sync), source_revision)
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
        assert report["revision"] == source_revision and report["erased_profiles"] == 1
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


@pytest.mark.parametrize("rate_limited", [False, True])
async def test_erasure_during_delivery_preserves_global_pause(
    database, tmp_path, rate_limited
):
    from datetime import UTC, datetime, timedelta

    from gymbot.__main__ import synthetic_update
    from gymbot.application import Application
    from gymbot.delivery.worker import Worker
    from gymbot.operations.erasure import erase
    from gymbot.storage.schema import delivery_budget
    from gymbot.telegram.transport import MemoryTransport, TemporaryRefusal

    ledger = ErasureLedger(tmp_path / "ledger", b"E" * 32)
    ledger.initialize()
    now = datetime.now(UTC)

    class DeletingTransport(MemoryTransport):
        async def send(self, message):
            async with database.begin() as conn:
                owner = (await conn.execute(sa.select(account))).mappings().one()
                await erase(conn, owner, ledger, now)
            if rate_limited:
                raise TemporaryRefusal(30)
            return await super().send(message)

    await Application(database, 999).process_update(synthetic_update())
    worker = Worker(database, 999, DeletingTransport())
    try:
        assert await worker.run_once()
        assert not await rows(database, account)
        assert not await rows(database, outbox)
        if rate_limited:
            async with database.connect() as conn:
                pause = await conn.scalar(
                    sa.select(delivery_budget.c.paused_until).where(
                        delivery_budget.c.chat_id == 0
                    )
                )
                assert pause >= now + timedelta(seconds=30)
    finally:
        await worker.close()


@pytest.mark.parametrize("phase", ["preflight", "expire", "fence"])
async def test_deleted_candidate_is_normal_during_delivery_maintenance(
    database, tmp_path, monkeypatch, phase
):
    from datetime import timedelta

    from gymbot.delivery import recovery
    from gymbot.delivery.worker import Worker
    from gymbot.operations.erasure import erase
    from gymbot.storage.schema import poll_cursor
    from gymbot.telegram.transport import MemoryTransport

    c = DeliveryClient(database)
    c.autoflush = False
    await c.send("/start")
    ledger = ErasureLedger(tmp_path / "ledger", b"E" * 32)
    ledger.initialize()
    worker = Worker(database, 999, MemoryTransport(), c.clock)
    try:
        claimed = await worker._claim()
        assert claimed
        original = recovery.lock_context

        async def deleting_context(conn, job):
            async with database.begin() as other:
                owner = (await other.execute(sa.select(account))).mappings().first()
                if owner is None:
                    return await original(conn, job)
                # Внешний SQL в обход protocol guard: проверяем пропавшую строку.
                await erase_rows(other, owner)
            return await original(conn, job)

        if phase == "preflight":
            async with database.begin() as conn:
                owner = (await conn.execute(sa.select(account))).mappings().one()
                await erase(conn, owner, ledger, c.clock.now())
            assert await worker._preflight(claimed) is None
        else:
            monkeypatch.setattr(recovery, "lock_context", deleting_context)
            async with database.begin() as conn:
                if phase == "expire":
                    await recovery.expire(
                        conn, 999, c.clock.now() + timedelta(seconds=31), epoch=1
                    )
                else:
                    await conn.execute(poll_cursor.update().values(delivery_epoch=2))
                    await recovery.fence(conn, 999, c.clock.now())
        assert not await rows(database, outbox)
        assert not await rows(database, account)
    finally:
        await worker.close()


async def test_acceptance_22_navigation_and_stale_key_do_not_change_intervals(database):
    from datetime import timedelta

    from gymbot.reports.metrics import totals
    from gymbot.storage.schema import work_revision, workout
    from tests.integration.test_reports import entries

    c = DeliveryClient(database)
    await c.build((("15", "12"),))
    await c.launch()
    started = (await rows(database, workout))[0]["started_at"]
    first = await c.position_button(1, "→ 1.")
    c.clock.value = started + timedelta(seconds=30)
    await c.update(c.callback(*first))
    c.clock.value = started + timedelta(seconds=60)
    await c.send("Мои программы")
    await c.click("Назад")
    await c.update(c.callback(*first))  # отдельный update со старым жившим ключом
    c.clock.value = started + timedelta(seconds=120)
    await c.press(1, "→ 2.")
    work, slots, items = (await entries(c))[0]
    result = totals(work, slots, items)
    assert result["done"] == 2 and result["within_intervals_s"] == [90]
    assert result["between_intervals_s"] == [] and result["duration_s"] == 120
    assert len(await rows(database, work_revision)) == 2
    assert any(e["reason"] == "stale" for e in await rows(database, event))


@pytest.mark.parametrize(
    "privilege", ["member", "set_role", "schema_create", "database_create"]
)
async def test_provision_refuses_existing_effective_privileges(database, privilege):
    from uuid import uuid4

    from gymbot.operations.roles import provision

    prefix = "gx_" + uuid4().hex[:12]
    migrator, runtime, backup, parent = [
        prefix + s for s in ("_ddl", "_app", "_read", "_parent")
    ]
    try:
        async with database.begin() as conn:
            schema = await conn.scalar(sa.text("SELECT current_schema()"))
            database_name = await conn.scalar(sa.text("SELECT current_database()"))
            inherit = "NOINHERIT" if privilege == "set_role" else "INHERIT"
            await conn.execute(sa.text(f'CREATE ROLE "{runtime}" NOLOGIN {inherit}'))
            if privilege in {"member", "set_role"}:
                await conn.execute(sa.text(f'CREATE ROLE "{parent}" NOLOGIN CREATEDB'))
                await conn.execute(sa.text(f'GRANT "{parent}" TO "{runtime}"'))
            elif privilege == "schema_create":
                await conn.execute(
                    sa.text(f'GRANT CREATE ON SCHEMA "{schema}" TO "{runtime}"')
                )
            else:
                await conn.execute(
                    sa.text(
                        f'GRANT CREATE ON DATABASE "{database_name}" TO "{runtime}"'
                    )
                )
        with pytest.raises(ValueError):
            await provision(database, migrator, runtime, backup)
        async with database.connect() as conn:
            assert not await conn.scalar(
                sa.text("SELECT 1 FROM pg_roles WHERE rolname=:name"),
                {"name": migrator},
            )
            if privilege in {"member", "set_role"}:
                # Отказ не меняет чужую роль и не отзывает её права/членство.
                assert await conn.scalar(
                    sa.text("SELECT rolcreatedb FROM pg_roles WHERE rolname=:name"),
                    {"name": parent},
                )
                assert await conn.scalar(
                    sa.text("SELECT pg_has_role(:member,:parent,'MEMBER')"),
                    {"member": runtime, "parent": parent},
                )
    finally:
        async with database.begin() as conn:
            for name in (runtime, parent, migrator, backup):
                if await conn.scalar(
                    sa.text("SELECT 1 FROM pg_roles WHERE rolname=:name"),
                    {"name": name},
                ):
                    await conn.execute(sa.text(f'DROP OWNED BY "{name}"'))
                    await conn.execute(sa.text(f'DROP ROLE "{name}"'))


async def test_erased_claim_candidate_does_not_recreate_private_budget(
    database, tmp_path, monkeypatch
):
    import importlib

    from gymbot.delivery.worker import Worker
    from gymbot.storage.schema import delivery_budget
    from gymbot.telegram.transport import MemoryTransport

    module = importlib.import_module("gymbot.delivery.worker")
    c = DeliveryClient(database)
    c.autoflush = False
    await c.send("/start")
    ledger = ErasureLedger(tmp_path / "ledger", b"E" * 32)
    ledger.initialize()
    original = module.ready_heads

    async def deleting_heads(conn, *args):
        candidates = await original(conn, *args)
        async with database.begin() as other:
            owner = (await other.execute(sa.select(account))).mappings().one()
            # Внешний SQL в обход protocol guard: проверяем пропавшую строку.
            await erase_rows(other, owner)
        return candidates

    worker = Worker(database, 999, MemoryTransport(), c.clock)
    try:
        monkeypatch.setattr(module, "ready_heads", deleting_heads)
        assert await worker._claim() is None
        assert not await rows(database, account)
        assert all(b["chat_id"] == 0 for b in await rows(database, delivery_budget))
    finally:
        await worker.close()


async def test_real_pg_cli_encoded_password_backup_and_restore(database, tmp_path):
    from uuid import uuid4

    from gymbot.operations.backup import backup, restore
    from gymbot.storage.database import make_engine

    role = "gx_cli_" + uuid4().hex[:12]
    password = "synthetic:@/%пароль"
    ledger = ErasureLedger(tmp_path / "ledger", b"E" * 32)
    ledger.initialize()
    reader = None
    try:
        async with database.begin() as conn:
            schema = await conn.scalar(sa.text("SELECT current_schema()"))
            # Создаваемая собственная роль, никаких рабочих паролей.
            quoted = conn.dialect.identifier_preparer.quote
            # DDL PASSWORD не принимает bind; литерал цитирует psycopg adapter.
            from psycopg import sql

            statement = (
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}")
                .format(sql.Identifier(role), sql.Literal(password))
                .as_string()
            )
            await conn.execute(sa.text(statement))
            await conn.execute(
                sa.text(f'GRANT USAGE ON SCHEMA {quoted(schema)} TO "{role}"')
            )
            await conn.execute(
                sa.text(
                    f'GRANT SELECT ON ALL TABLES IN SCHEMA {quoted(schema)} TO "{role}"'
                )
            )
            await conn.execute(
                sa.text(
                    "GRANT SELECT ON ALL SEQUENCES IN SCHEMA "
                    f'{quoted(schema)} TO "{role}"'
                )
            )
        reader = make_engine(
            database.url.set(username=role, password=password).update_query_dict(
                {"sslpassword": "synthetic_tls_marker:@/%", "sslmode": "disable"}
            ),
            options=f"-csearch_path={schema}",
        )
        archive = tmp_path / "encoded.enc"
        await backup(reader, archive, b"B" * 32)
        async with empty_target(database) as (target, _):
            async with target.begin() as conn:
                name = await conn.scalar(sa.text("SELECT current_database()"))
                await conn.execute(
                    sa.text(f'GRANT CREATE ON DATABASE "{name}" TO "{role}"')
                )
            operator = make_engine(
                target.url.set(username=role, password=password).update_query_dict(
                    {"sslpassword": "synthetic_tls_marker:@/%", "sslmode": "disable"}
                ),
                options=f"-csearch_path={schema}",
            )
            try:
                assert (await restore(operator, archive, b"B" * 32, ledger))[
                    "revision"
                ] == "0013_program_sharing"
            finally:
                await operator.dispose()
    finally:
        if reader:
            await reader.dispose()
        async with database.begin() as conn:
            if await conn.scalar(
                sa.text("SELECT 1 FROM pg_roles WHERE rolname=:name"), {"name": role}
            ):
                await conn.execute(sa.text(f'DROP OWNED BY "{role}"'))
                await conn.execute(sa.text(f'DROP ROLE "{role}"'))


async def test_live_work_card_precedes_auxiliary_hub_and_other_card_stays_valid(
    database,
):
    from gymbot.storage.schema import work_card, work_slot

    c = DeliveryClient(database)
    await c.build((("15", "12"), ("10", "5")))
    await c.launch()
    b = await c.position_button(2, "→ 1.")
    c.autoflush = False
    await c.press(1, "→ 1.")
    sent = len(c.transport.sent)
    c.clock.advance()
    assert await c.worker.run_once()
    first = c.transport.sent[sent]
    assert "Упражнение 1 из 2" in first.text and "→ 2. 12" in first.text
    # Реальный выданный ключ независимой Б не инвалидирован правкой А.
    assert await c.application.process_update(c.callback(*b)) == "workout.credit"
    # Вспомогательный хаб тоже получает ограниченное ожидание внутри чата.
    from datetime import timedelta

    c.clock.value += timedelta(seconds=31)
    before = len(c.transport.sent)
    assert await c.worker.run_once()
    assert "Осталось 2" in c.transport.sent[before].text
    async with database.connect() as conn:
        slots = (
            (await conn.execute(sa.select(work_slot).order_by(work_slot.c.position)))
            .mappings()
            .all()
        )
        assert [s["next_no"] for s in slots] == [2, 2]
        assert await conn.scalar(sa.select(sa.func.count()).select_from(work_card)) == 2
    c.autoflush = True
    await c.flush()


async def test_chat_fairness_with_100_continuous_known_edits(database):
    from datetime import timedelta

    from gymbot.delivery.worker import Worker
    from gymbot.storage.schema import delivery_budget
    from gymbot.telegram.transport import MemoryTransport

    c = DeliveryClient(database)
    c.autoflush = False
    await c.send("/start")
    original = (await rows(database, event))[0]
    now = c.clock.now()
    base = dict(event_id=original["id"], bot_id=999, delivery_epoch=1, available_at=now)
    async with database.begin() as conn:
        await conn.execute(outbox.update().values(status="cancelled"))
        await conn.execute(
            outbox.insert(),
            [
                dict(
                    base,
                    semantic_key=f"fair-edit:{i}",
                    chat_id=10001 + i,
                    target_message_id=1,
                    text="Синтетическая правка",
                )
                for i in range(100)
            ],
        )
        await conn.execute(
            delivery_budget.insert(),
            [
                dict(
                    bot_id=999,
                    chat_id=10001 + i,
                    next_at=now - timedelta(seconds=1),
                    paused_until=now - timedelta(seconds=1),
                )
                for i in range(100)
            ],
        )
        await conn.execute(
            delivery_budget.insert().values(
                bot_id=999,
                chat_id=202,
                next_at=now - timedelta(days=1),
                paused_until=now - timedelta(days=1),
            )
        )
        await conn.execute(
            outbox.insert().values(
                **base, semantic_key="fair-new:0", chat_id=202, text="Новый ответ"
            )
        )
    transport = MemoryTransport()
    worker = Worker(database, 999, transport, c.clock)
    try:
        assert await worker.run_once()
        assert transport.sent[-1].chat_id == 202  # не скрыт за LIMIT100.
        async with database.begin() as conn:
            await conn.execute(
                outbox.insert().values(
                    **base,
                    semantic_key="fair-new:1",
                    chat_id=202,
                    text="Следующий ответ",
                )
            )
        for step in range(101):
            c.clock.value += timedelta(milliseconds=50)
            if not await worker.run_once():
                continue
            message = transport.sent[-1]
            if message.chat_id == 202:
                break
            # Конкурирующие чаты продолжают выдавать edit, очередь не иссякает.
            async with database.begin() as conn:
                await conn.execute(
                    outbox.insert().values(
                        **dict(base, available_at=c.clock.now()),
                        semantic_key=f"fair-repeat:{step}",
                        chat_id=message.chat_id,
                        target_message_id=1,
                        text="Ещё правка",
                    )
                )
        else:
            pytest.fail("Доступный ответ голодает за непрерывными edit")
        assert transport.sent[-1].text == "Следующий ответ"
        assert 1 <= step <= 100
    finally:
        await worker.close()


async def test_fifo_new_heads_age_while_known_edits_continue(database):
    from datetime import timedelta

    from gymbot.delivery.worker import Worker
    from gymbot.telegram.transport import MemoryTransport

    c = DeliveryClient(database)
    c.autoflush = False
    await c.send("/start")
    original = (await rows(database, event))[0]
    now = c.clock.now()
    base = dict(event_id=original["id"], bot_id=999, delivery_epoch=1, chat_id=101)
    async with database.begin() as conn:
        await conn.execute(outbox.update().values(status="cancelled"))
        for number in (1, 2):
            await conn.execute(
                outbox.insert().values(
                    **base,
                    available_at=now,
                    semantic_key=f"aged-new:{number}",
                    text=f"Новый {number}",
                )
            )
    transport = MemoryTransport()
    worker = Worker(database, 999, transport, c.clock)
    observed = []
    try:
        for step in range(90):
            async with database.begin() as conn:
                await conn.execute(
                    outbox.insert().values(
                        **base,
                        available_at=c.clock.now(),
                        semantic_key=f"aged-edit:{step}",
                        target_message_id=41,
                        text="Быстрая правка",
                    )
                )
            assert await worker.run_once()
            if transport.sent[-1].text.startswith("Новый"):
                observed.append((step, transport.sent[-1].text))
            elif step < 30:
                assert transport.sent[-1].text == "Быстрая правка"
            if len(observed) == 2:
                break
            c.clock.value += timedelta(seconds=1)
        assert observed == [(30, "Новый 1"), (31, "Новый 2")]
    finally:
        await worker.close()


async def test_command_owner_lock_allows_worker_event_fk_without_deadlock(
    database, monkeypatch
):
    import asyncio
    import importlib

    from gymbot.__main__ import synthetic_update

    app_module = importlib.import_module("gymbot.application")
    worker_module = importlib.import_module("gymbot.delivery.worker")
    c = DeliveryClient(database)
    await c.send("/start")
    c.autoflush = False
    await c.send("/start")  # Ожидающая правка известного меню.
    app_has_owner, worker_has_card, app_attempts_card = [
        asyncio.Event() for _ in range(3)
    ]
    present, lock_context = app_module.present, worker_module.lock_context

    async def paused_present(*args, **kwargs):
        app_has_owner.set()  # account уже заблокирован обработчиком команды.
        await asyncio.wait_for(worker_has_card.wait(), 3)
        app_attempts_card.set()
        return await present(*args, **kwargs)

    paused = False

    async def paused_context(conn, job):
        nonlocal paused
        await asyncio.wait_for(app_has_owner.wait(), 3)
        context = await lock_context(conn, job)
        if not paused:
            paused = True
            worker_has_card.set()
            await asyncio.wait_for(app_attempts_card.wait(), 3)
        return context  # Следующий record берёт FK KEY SHARE на account.

    monkeypatch.setattr(app_module, "present", paused_present)
    monkeypatch.setattr(worker_module, "lock_context", paused_context)
    payload = synthetic_update(next(c.updates), 101, "/start")
    result = await asyncio.wait_for(
        asyncio.gather(c.application.process_update(payload), c.worker.run_once()), 5
    )
    assert result == ["start", True]
    assert await c.application.offset() == payload["update_id"] + 1
    assert any(e["source"] == "worker" for e in await rows(database, event))
    assert await c.application.process_update(payload) == "duplicate"


async def test_erasure_waits_before_owner_while_worker_holds_chat_budget(
    database, tmp_path, monkeypatch
):
    import asyncio
    import importlib

    from gymbot.storage.schema import card, delivery_budget

    module = importlib.import_module("gymbot.delivery.worker")
    app_module = importlib.import_module("gymbot.application")
    c = DeliveryClient(database)
    ledger = ErasureLedger(tmp_path / "ledger", b"E" * 32)
    ledger.initialize()
    c.application.erasure_ledger = ledger
    await c.send("/start")
    await c.send("Настройки")
    await c.click("Удалить мои данные")
    token, message_id = await c.button("Да, удалить все мои данные")
    panel = (await rows(database, card))[0]
    source = next(e for e in await rows(database, event) if e["owner_id"])
    async with database.begin() as conn:
        await conn.execute(
            outbox.insert().values(
                event_id=source["id"],
                semantic_key="cross:erase-budget",
                bot_id=999,
                chat_id=101,
                text=panel["text"],
                keyboard=panel["keyboard"],
                card_id=panel["id"],
                card_generation=panel["generation"],
                version=panel["version"],
                available_at=c.clock.now(),
                delivery_epoch=1,
            )
        )
    budget_locked, proceed, exclusive_started = [asyncio.Event() for _ in range(3)]
    deleting_pid = None
    original = module.lock_context
    original_guard = app_module.mutation_guard
    paused = False

    async def paused_context(conn, job):
        nonlocal paused
        if not paused:
            paused = True
            budget_locked.set()  # _claim уже держит global/chat budget и shared guard.
            await asyncio.wait_for(proceed.wait(), 4)
        return await original(conn, job)

    monkeypatch.setattr(module, "lock_context", paused_context)

    async def tracked_guard(conn, *, exclusive=False):
        nonlocal deleting_pid
        if exclusive:
            deleting_pid = await conn.scalar(sa.text("SELECT pg_backend_pid()"))
            exclusive_started.set()
        await original_guard(conn, exclusive=exclusive)

    monkeypatch.setattr(app_module, "mutation_guard", tracked_guard)
    sending = asyncio.create_task(c.worker.run_once())
    deleting = None
    try:
        await asyncio.wait_for(budget_locked.wait(), 3)
        deleting = asyncio.create_task(
            c.application.process_update(c.callback(token, message_id))
        )
        await asyncio.wait_for(exclusive_started.wait(), 3)
        # Ждём фактическую блокировку exclusive advisory, не произвольную паузу.
        for _ in range(100):
            async with database.connect() as conn:
                waiting = await conn.scalar(
                    sa.text(
                        "SELECT EXISTS(SELECT 1 FROM pg_locks "
                        "WHERE pid=:pid AND locktype='advisory' "
                        "AND mode='ExclusiveLock' AND NOT granted)"
                    ),
                    {"pid": deleting_pid},
                )
            if waiting:
                break
            await asyncio.sleep(0.01)
        assert waiting and not deleting.done()
        async with database.begin() as conn:
            # Удаление пока не держит account: нет инверсии owner↔budget.
            assert await conn.scalar(
                sa.select(account.c.id).with_for_update(nowait=True)
            )
        proceed.set()
        assert await asyncio.wait_for(deleting, 5) == "account.deleted"
        assert await asyncio.wait_for(sending, 5)
        assert not await rows(database, account) and not await rows(database, outbox)
        assert all(b["chat_id"] == 0 for b in await rows(database, delivery_budget))
    finally:
        proceed.set()
        await asyncio.gather(
            sending, *([deleting] if deleting else []), return_exceptions=True
        )
