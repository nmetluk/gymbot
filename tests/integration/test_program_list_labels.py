"""Имена программ в сообщениях и реальные ключи двух одинаковых кнопок."""

import pytest

from gymbot.storage.schema import dialog, program
from tests.integration.test_home_navigation import client as client
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


async def test_literal_names_in_catalog_train_and_copy_picker(client):
    c = client
    await c.new_program("№2. 🏋️ План 10")
    await c.new_exercise("Жим")
    await c.add_save(("10",))
    await c.new_program("Тестовая 1")
    await c.send("/train")
    original, _ = await c.current()
    labels = [b["text"] for r in original.keyboard["inline_keyboard"] for b in r]
    assert (
        original.text.splitlines()[1:]
        == labels[:2]
        == [
            "№2. 🏋️ План 10 · 1 упр.",
            "Тестовая 1 · 0 упр.",
        ]
    )
    await c.click(labels[0])
    assert "1. Жим (1 подход: 10)" in (await c.current())[0].text
    await c.send("Мои программы")
    await c.click(labels[0])
    await c.click("1. Жим")
    await c.click("Копировать в программу")
    await c.click(labels[1])
    await c.send("/start")
    await c.click("Мои программы")
    message, _ = await c.current()
    assert message.text.splitlines()[1:] == [labels[0], "Тестовая 1 · 1 упр."]
    await c.click("Тестовая 1 · 1 упр.")
    await c.button("1. Жим")


async def test_identical_labels_keep_keys_and_existing_callback_across_restart(client):
    c = client
    name = "Тестовая 1"
    for _ in range(2):
        await c.new_program(name)
    plans = sorted(await rows(c.engine, program), key=lambda p: p["number"])
    await c.send("/start")
    await c.click("Мои программы")
    for index in (1, 0):
        m, mid = await c.current()
        label = f"{name} · 0 упр."
        assert m.text.splitlines()[1:] == [label, label]
        keys = [
            b["callback_data"]
            for r in m.keyboard["inline_keyboard"]
            for b in r
            if b["text"] == label
        ]
        assert len(set(keys)) == len(keys) == 2
        if index == 1:
            await c.restart()
        await c.update(c.callback(keys[index], mid))
        assert (await rows(c.engine, dialog))[0]["state"]["id"] == str(
            plans[index]["id"]
        )
        await c.click("Назад")
