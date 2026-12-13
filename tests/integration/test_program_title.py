"""Название программы и выбор одноимённых записей через сохранённые кнопки."""

import pytest
import sqlalchemy as sa

from gymbot.storage.schema import action_key, dialog, program
from tests.integration.test_home_navigation import client as client
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


async def test_literal_program_title_context_and_confirmation(client):
    c = client
    name = "№2. 🏋️ Тестовая 1 (№7)"
    await c.new_program(name)
    await c.new_exercise("Упражнение 2")
    await c.add_save(("15", "10"))
    (plan,) = await rows(c.engine, program)
    card, mid = await c.current()
    assert card.text.splitlines() == [
        name,
        f"Упражнений: 1. Версия {plan['version']}",
        "1. Упражнение 2 (2 подхода: 15, 10)",
    ]
    await c.click("1. Упражнение 2")
    heading = [f"Программа: {name}", "Упражнение №1: Упражнение 2"]
    assert (await c.current())[0].text.splitlines()[:2] == heading
    await c.click("Редактировать подходы")
    editor, same = await c.current()
    assert same == mid and all(line in editor.text.splitlines() for line in heading)


async def test_old_delete_button_resolves_identical_name_by_id(client):
    c = client
    name = "№2. Тестовая 1"
    for _ in range(2):
        await c.new_program(name)
    first, second = sorted(
        await rows(c.engine, program), key=lambda plan: plan["number"]
    )
    await c.send("Мои программы")
    listing, mid = await c.current()
    keys = [
        b["callback_data"]
        for row in listing.keyboard["inline_keyboard"]
        for b in row
        if b["text"] == f"{name} · 0 упр."
    ]
    await c.update(c.callback(keys[1], mid))
    assert (await rows(c.engine, dialog))[0]["state"]["id"] == str(second["id"])
    token, mid = await c.button("Удалить программу")
    # Формат сохранённой кнопки 0.7.22.
    async with c.engine.begin() as conn:
        payload = await conn.scalar(
            sa.select(action_key.c.payload).where(action_key.c.token == token)
        )
        payload["target"]["label"] = f"№{second['number']}. {name}"
        await conn.execute(
            action_key.update()
            .where(action_key.c.token == token)
            .values(payload=payload)
        )
    await c.restart()
    await c.update(c.callback(token, mid))
    confirm, same = await c.current()
    assert (
        same == mid and confirm.text.splitlines()[0] == f"Подтвердите действие: {name}"
    )
    await c.click("Да, подтвердить")
    remaining = [p for p in await rows(c.engine, program) if not p["deleted"]]
    assert [p["id"] for p in remaining] == [first["id"]]


async def test_confirmation_retains_expected_version_after_rename(client):
    c = client
    await c.new_program("№1. План")
    await c.click("Удалить программу")
    old = await c.button("Да, подтвердить")
    async with c.engine.begin() as conn:
        await conn.execute(
            program.update()
            .where(program.c.name == "№1. План")
            .values(name="План №2", version=program.c.version + 1)
        )
    await c.update(c.callback(*old))
    (plan,) = await rows(c.engine, program)
    assert not plan["deleted"]
    message, mid = await c.current()
    assert mid == old[1] and "Объект изменён" in message.text
    assert "Подтвердите действие: План №2" in message.text.splitlines()
