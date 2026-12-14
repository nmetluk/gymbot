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
    for value in ("p_" + "x" * 32, "bad_argument"):
        before = (await c.current(202))[1]
        await c.send("/start " + value, user=202)
        msg, mid = await c.current(202)
        assert mid != before and "недоступна или отозвана" in msg.text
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
