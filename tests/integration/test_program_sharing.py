"""GYM-030: настоящие доставленные кнопки, deep-link и независимая копия."""

import json
import re

import pytest
import sqlalchemy as sa

from gymbot.catalog import sharing
from gymbot.catalog.repository import CatalogError, Repository
from gymbot.operations.recovery import fence
from gymbot.storage.schema import (
    account,
    dialog,
    event,
    exercise,
    plan_set,
    plan_slot,
    program,
    program_import,
    program_share,
)
from tests.integration.test_home_navigation import client as client
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


async def publish(c, *, empty=False):
    c.application.bot_username = "SyntheticActualBot"
    await c.new_program("=Тестовая программа 🏋️")
    if not empty:
        await c.new_exercise("Жим", "Описание\nUnicode 🏋️")
        await c.send("15")
        await c.send("15")
        await c.send("12")
        await c.click("Сохранить")
    await c.click("Поделиться")
    await c.click("Опубликовать снимок")
    message, _ = await c.current()
    match = re.search(
        r"https://t.me/SyntheticActualBot\?start=(p_[A-Za-z0-9_-]+)", message.text
    )
    assert match, message.text
    return match[1]


async def test_share_preview_import_edit_revoke_and_no_token_in_event(client):
    c = client
    token = await publish(c)
    publication = (await rows(c.engine, program_share))[0]
    revoke = await c.button("Отозвать ссылку")
    await c.send("/start " + token, user=202)
    msg, mid = await c.current(202)
    assert "Опубликованная версия" in msg.text and "Описание" in msg.text
    add = await c.button("Добавить себе", 202)
    request = c.callback(*add, user=202)
    await c.update(request)
    assert await c.application.process_update(request) == "duplicate"
    await c.update(c.callback(*add, user=202))
    owners = {x["telegram_user_id"]: x["id"] for x in await rows(c.engine, account)}
    imports = await rows(c.engine, program_import)
    assert len(imports) == 1 and imports[0]["owner_id"] == owners[202]
    copied = next(
        p for p in await rows(c.engine, program) if p["owner_id"] == owners[202]
    )
    assert [
        s["raw"]
        for s in sorted(await rows(c.engine, plan_set), key=lambda s: s["position"])
        if s["owner_id"] == owners[202]
    ] == ["15", "15", "12"]
    await c.click("Переименовать", user=202)
    await c.send("Своя копия", user=202)
    assert (await rows(c.engine, program_share))[0]["snapshot"] == publication[
        "snapshot"
    ]
    await c.update(c.callback(*revoke))
    assert (await rows(c.engine, program_share))[0]["revoked_at"]
    await c.send("/start " + token, user=303)
    assert "недоступна или отозвана" in (await c.current(303))[0].text
    assert len(await rows(c.engine, program_import)) == 1
    assert (
        next(p for p in await rows(c.engine, program) if p["id"] == copied["id"])[
            "name"
        ]
        == "Своя копия"
    )
    assert token not in json.dumps(
        await rows(c.engine, event), default=str, ensure_ascii=False
    )


async def test_cleared_chat_normal_deep_link_unknown_and_old_preview(client):
    c = client
    token = await publish(c, empty=True)
    await c.send("/start " + token, user=202)
    old_add = await c.button("Добавить себе", 202)
    assert "Пустая программа" in (await c.current(202))[0].text
    old_mid = (await c.current(202))[1]
    await c.send("/start", user=202)
    assert (await c.current(202))[1] != old_mid
    await c.send("/start " + token, user=202)
    assert (await c.current(202))[1] != old_mid
    await c.update(c.callback(*old_add, user=202))
    assert not await rows(c.engine, program_import)
    for value in ("p_" + "x" * 32, "p_невалидный"):
        before = (await c.current(202))[1]
        await c.send("/start " + value, user=202)
        msg, mid = await c.current(202)
        assert mid != before and "недоступна или отозвана" in msg.text
        assert value not in json.dumps(
            await rows(c.engine, event), default=str, ensure_ascii=False
        )
    assert (await rows(c.engine, dialog))[1]["state"]["view"] == "main"


async def test_restore_fence_revokes_and_copy_survives(client):
    c = client
    token = await publish(c)
    await c.send("/start " + token, user=202)
    await c.click("Добавить себе", user=202)
    copies = await rows(c.engine, program_import)
    await c.worker.close()
    await fence(c.engine, c.clock.now())
    assert all(s["revoked_at"] for s in await rows(c.engine, program_share))
    assert await rows(c.engine, program_import) == copies
    async with c.engine.begin() as conn:
        with pytest.raises(CatalogError):
            await sharing.lookup(conn, token)


async def test_batch_copy_repeated_identity_rest_and_source_changes(client):
    c = client
    await publish(c)
    owner = (await rows(c.engine, account))[0]["id"]
    original = (await rows(c.engine, program))[0]
    async with c.engine.begin() as conn:
        repo = Repository(conn, owner)
        slot = (await repo.slots(original["id"]))[0]
        await repo.copy_slot(slot["id"], original["id"])
        await conn.execute(
            plan_slot.update().where(plan_slot.c.position == 2).values(rest=0)
        )
        await conn.execute(exercise.update().values(description="Новое описание"))
        identifier = await sharing.publish(repo, original["id"], c.clock.now())
        data = await conn.scalar(
            sa.select(program_share.c.snapshot).where(
                program_share.c.id == sharing.uid(identifier)
            )
        )
        assert len(data["exercises"]) == 1 and len(data["slots"]) == 2
        assert [s["rest"] for s in data["slots"]] == [None, 0]
        newtoken = await conn.scalar(
            sa.select(program_share.c.token).where(
                program_share.c.id == sharing.uid(identifier)
            )
        )
    await c.send("/start " + newtoken, user=202)
    await c.click("Добавить себе", user=202)
    recipient = next(
        a for a in await rows(c.engine, account) if a["telegram_user_id"] == 202
    )
    slots = [
        s for s in await rows(c.engine, plan_slot) if s["owner_id"] == recipient["id"]
    ]
    assert len(slots) == 2 and len({s["exercise_id"] for s in slots}) == 1
    imported = (await rows(c.engine, program_import))[0]
    async with c.engine.begin() as conn:
        await Repository(conn, recipient["id"]).update_program(
            imported["program_id"], deleted=True
        )
    await c.send("/start " + newtoken, user=202)
    await c.click("Добавить себе", user=202)
    assert (await rows(c.engine, program_import))[0]["program_id"] != imported[
        "program_id"
    ]
    assert (await rows(c.engine, program_share))[0]["snapshot"]["exercises"][0][
        "description"
    ] != "Новое описание"


async def test_queued_preview_revoked_before_delivery_is_never_sent(client):
    c = client
    token = await publish(c)
    revoke = await c.button("Отозвать ссылку")
    c.autoflush = False
    await c.send("/start " + token, user=202)
    await c.update(c.callback(*revoke))
    await c.flush()
    assert not any(m.chat_id == 202 and "Описание" in m.text for m in c.transport.sent)
    c.autoflush = True
    await c.send("/start " + token, user=202)
    assert "недоступна или отозвана" in (await c.current(202))[0].text


async def test_revoked_live_preview_and_stale_import_do_not_block_offset(client):
    c = client
    token = await publish(c)
    revoke = await c.button("Отозвать ссылку")
    await c.send("/start " + token, user=202)
    add = await c.button("Добавить себе", 202)
    await c.update(c.callback(*revoke))
    await c.update(c.callback(*add, user=202))
    assert not await rows(c.engine, program_import)
    assert "недоступна или отозвана" in (await c.current(202))[0].text
    await c.send("/start", user=202)
    assert "Версия бота: 0.10.0" in (await c.current(202))[0].text


@pytest.mark.parametrize("import_first", [False, True])
async def test_import_and_revoke_serialize_on_publication_row(database, import_first):
    import asyncio

    from gymbot.storage.schema import program_share
    from tests.integration.test_delivery import DeliveryClient

    c = DeliveryClient(database)
    try:
        await publish(c, empty=True)
        await c.send("/start", user=202)
        owners = {a["telegram_user_id"]: a["id"] for a in await rows(database, account)}
        share = (await rows(database, program_share))[0]
        async with database.begin() as first:
            repo = Repository(first, owners[202 if import_first else 101])
            if import_first:
                await sharing.import_plan(repo, share["id"])
            else:
                await sharing.revoke(repo, share["id"], c.clock.now())

            async def other():
                async with database.begin() as second:
                    repo2 = Repository(second, owners[101 if import_first else 202])
                    if import_first:
                        await sharing.revoke(repo2, share["id"], c.clock.now())
                    else:
                        with pytest.raises(CatalogError):
                            await sharing.import_plan(repo2, share["id"])

            task = asyncio.create_task(other())
            await asyncio.sleep(0.05)
            assert not task.done()
        await asyncio.wait_for(task, 5)
        assert len(await rows(database, program_import)) == int(import_first)
    finally:
        await c.worker.close()


async def test_snapshot_bounds_long_unicode_preview_and_native_url(client):
    from urllib.parse import parse_qs, urlsplit

    from gymbot.catalog.plan_snapshot import snapshot
    from gymbot.telegram.text_pages import units

    c = client
    await publish(c)
    share = (await rows(c.engine, program_share))[0]
    message, _ = await c.current()
    button = next(
        b for row in message.keyboard["inline_keyboard"] for b in row if b.get("url")
    )
    url = parse_qs(urlsplit(button["url"]).query)["url"][0]
    assert url == f"https://t.me/SyntheticActualBot?start={share['token']}"
    async with c.engine.begin() as conn:
        owner = (await rows(c.engine, account))[0]["id"]
        repo = Repository(conn, owner)
        await conn.execute(exercise.update().values(description="а" + "\u0301" * 5000))
        data = await snapshot(repo, share["program_id"])
        assert data["exercises"][0]["description"] == "а" + "\u0301" * 5000
        identifier = await sharing.publish(repo, share["program_id"], c.clock.now())
        token = await conn.scalar(
            sa.select(program_share.c.token).where(
                program_share.c.id == sharing.uid(identifier)
            )
        )
    await c.send("/start " + token, user=202)
    assert units((await c.current(202))[0].text) <= 4096
    await c.click("Текст →", user=202)
    assert units((await c.current(202))[0].text) <= 4096


async def test_author_erasure_keeps_imported_copy_and_blocks_pending_preview(client):
    from gymbot.operations.erasure import erase_rows

    c = client
    token = await publish(c)
    await c.send("/start " + token, user=202)
    await c.click("Добавить себе", user=202)
    copied = (await rows(c.engine, program_import))[0]
    c.autoflush = False
    await c.send("/start " + token, user=303)
    author = next(
        a for a in await rows(c.engine, account) if a["telegram_user_id"] == 101
    )
    async with c.engine.begin() as conn:
        await erase_rows(conn, author)
    before = len(c.transport.sent)
    await c.flush()
    assert not any(
        m.chat_id == 303 and "Описание" in m.text for m in c.transport.sent[before:]
    )
    assert not await rows(c.engine, program_share)
    assert (await rows(c.engine, program_import))[0] == copied
    assert any(p["id"] == copied["program_id"] for p in await rows(c.engine, program))


async def test_actual_backup_restore_does_not_resurrect_revoked_capability(
    client, tmp_path
):
    from gymbot.operations.backup import backup, restore
    from gymbot.operations.erasure import ErasureLedger
    from tests.integration.test_pilot import empty_target

    c = client
    token = await publish(c)
    await c.send("/start " + token, user=202)
    await c.click("Добавить себе", user=202)
    await c.worker.close()
    ledger = ErasureLedger(tmp_path / "ledger", b"E" * 32)
    ledger.initialize()
    archive = tmp_path / "synthetic.enc"
    await backup(c.engine, archive, b"B" * 32, c.clock.now())
    async with c.engine.begin() as conn:
        await conn.execute(program_share.update().values(revoked_at=c.clock.now()))
    async with empty_target(c.engine) as (target, _):
        report = await restore(target, archive, b"B" * 32, ledger, c.clock.now())
        assert report["revision"] == "0013_program_sharing"
        assert (await rows(target, program_share))[0]["revoked_at"]
        assert len(await rows(target, program_import)) == 1
        async with target.begin() as conn:
            with pytest.raises(CatalogError):
                await sharing.lookup(conn, token)


async def test_snapshot_budget_sql_guard_and_batched_10k_import(database, monkeypatch):
    from uuid import uuid4

    from gymbot.catalog import plan_snapshot
    from tests.integration.test_delivery import DeliveryClient

    c = DeliveryClient(database)
    try:
        await publish(c)
        owner = (await rows(database, account))[0]["id"]
        plan = (await rows(database, program))[0]
        slot = (await rows(database, plan_slot))[0]
        async with database.begin() as conn:
            await conn.execute(plan_set.delete())
            for i in range(0, 10000, 250):
                await conn.execute(
                    plan_set.insert(),
                    [
                        dict(
                            id=uuid4(),
                            owner_id=owner,
                            slot_id=slot["id"],
                            position=k + 1,
                            raw="15",
                        )
                        for k in range(i, i + 250)
                    ],
                )
            data = await plan_snapshot.snapshot(Repository(conn, owner), plan["id"])
            assert len(data["slots"][0]["sets"]) == 10000
            identifier = await sharing.publish(
                Repository(conn, owner), plan["id"], c.clock.now()
            )
        await c.send("/start", user=202)
        recipient = next(
            a for a in await rows(database, account) if a["telegram_user_id"] == 202
        )
        statements = []

        def observe(conn, cursor, statement, parameters, context, executemany):
            if statement.startswith("INSERT INTO plan_set"):
                statements.append(statement)

        sa.event.listen(database.sync_engine, "before_cursor_execute", observe)
        try:
            async with database.begin() as conn:
                await sharing.import_plan(Repository(conn, recipient["id"]), identifier)
        finally:
            sa.event.remove(database.sync_engine, "before_cursor_execute", observe)
        assert len(statements) == 40
        monkeypatch.setattr(plan_snapshot, "MAX_BYTES", 512)
        async with database.begin() as conn:
            await conn.execute(
                exercise.update()
                .where(exercise.c.owner_id == owner)
                .values(description="а" + "\u0301" * 1000)
            )
            with pytest.raises(CatalogError):
                await plan_snapshot.snapshot(Repository(conn, owner), plan["id"])
    finally:
        await c.worker.close()


@pytest.mark.parametrize("remove", ["revoke", "erase"])
async def test_publication_final_guard_rechecks_after_admit(client, remove):
    import asyncio

    from gymbot.operations.erasure import erase_rows
    from gymbot.storage.schema import outbox

    c = client
    token = await publish(c)
    revoke = await c.button("Отозвать ссылку")
    c.autoflush = False
    await c.send("/start " + token, user=202)
    c.clock.advance()
    reached, resume = asyncio.Event(), asyncio.Event()
    original = c.worker.lifecycle.active

    async def hold(*args, **kwargs):
        if (kwargs.get("job") or {}).get("chat_id") == 202:
            reached.set()
            await resume.wait()
        return await original(*args, **kwargs)

    c.worker.lifecycle.active = hold
    boundary = len(c.transport.sent)
    task = asyncio.create_task(c.worker.run_once())
    try:
        await asyncio.wait_for(reached.wait(), 5)
        if remove == "revoke":
            await c.update(c.callback(*revoke))
        else:
            author = next(
                a for a in await rows(c.engine, account) if a["telegram_user_id"] == 101
            )
            async with c.engine.begin() as conn:
                await erase_rows(conn, author)
    finally:
        resume.set()
        await asyncio.wait_for(task, 5)
        c.worker.lifecycle.active = original
    assert not any(m.chat_id == 202 for m in c.transport.sent[boundary:])
    jobs = [
        j for j in await rows(c.engine, outbox) if j["chat_id"] == 202 and j["card_id"]
    ]
    assert jobs and all(
        j["status"] == "cancelled" and j["lease_token"] is None for j in jobs
    )


@pytest.mark.parametrize("populated", [False, True])
async def test_exact_serialized_snapshot_budget_empty_populated_and_escapes(
    database, monkeypatch, populated
):
    from uuid import uuid4

    from gymbot.catalog import plan_snapshot
    from gymbot.domain import Field, validate_field

    owner, plan = uuid4(), uuid4()
    name = validate_field(Field.PROGRAM, "а" + "\u0301" * 220)
    async with database.begin() as conn:
        await conn.execute(
            account.insert().values(
                id=owner,
                telegram_user_id=101,
                private_chat_id=101,
                created_at=sa.func.now(),
            )
        )
        await conn.execute(
            program.insert().values(id=plan, owner_id=owner, number=1, name=name)
        )
        if populated:
            eid = uuid4()
            description = 'Кавычки " \\ и перенос\n' + "а" + "\u0301" * 100
            await conn.execute(
                exercise.insert().values(
                    id=eid,
                    owner_id=owner,
                    number=1,
                    name="Жим",
                    description=description,
                )
            )
            for i in range(2):
                sid = uuid4()
                await conn.execute(
                    plan_slot.insert().values(
                        id=sid,
                        owner_id=owner,
                        program_id=plan,
                        exercise_id=eid,
                        position=i + 1,
                    )
                )
                await conn.execute(
                    plan_set.insert(),
                    [
                        dict(
                            id=uuid4(),
                            owner_id=owner,
                            slot_id=sid,
                            position=k + 1,
                            raw=v,
                        )
                        for k, v in enumerate(["15", 'текст " \\'])
                    ],
                )
        repo = Repository(conn, owner)
        original = await plan_snapshot.snapshot(repo, plan)
        raw = json.dumps(original, ensure_ascii=False).encode("utf-8")
        assert len(raw) > len(name.encode("utf-8"))
        if populated:
            assert original["exercises"][0]["description"] == description
            assert b"\\n" in raw and b'\\"' in raw
        monkeypatch.setattr(plan_snapshot, "MAX_BYTES", len(raw))
        assert await plan_snapshot.snapshot(repo, plan) == original
        monkeypatch.setattr(plan_snapshot, "MAX_BYTES", len(raw) - 1)
        with pytest.raises(CatalogError):
            await plan_snapshot.snapshot(repo, plan)
        if not populated:
            monkeypatch.setattr(plan_snapshot, "MAX_BYTES", 512)
            with pytest.raises(CatalogError):
                await plan_snapshot.snapshot(repo, plan)
