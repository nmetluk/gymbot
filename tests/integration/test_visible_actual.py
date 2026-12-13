"""Факт вводится и подтверждается на том же сообщении упражнения."""

import pytest

from gymbot.storage.schema import work_revision, work_set
from tests.integration.test_home_navigation import client as client
from tests.integration.test_home_navigation import labels
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("mode", ["Все сразу", "Поочерёдно"])
async def test_visible_actual_on_source_message(client, mode):
    c = client
    await c.build((("15", "12"), ("10",)))
    await c.launch(mode)
    old = await c.position_button(1, "Другой результат")
    hub = (await c.current())[1]
    await c.update(c.callback(*old))
    prompt, mid = await c.position(1)
    assert mid == old[1] and mid != hub
    assert "Введите" in prompt.text and "Подход №1" in prompt.text
    assert "15" in prompt.text and prompt.text.startswith("A")
    assert not any("Другой результат" in b for b in labels(prompt))
    await c.send(" ")
    error, same = await c.position(1)
    assert same == mid and "длина" in error.text.lower()
    await c.send("9(40кг)")
    key = await c.position_button(1, "Подтвердить")
    assert key[1] == mid
    await c.update(c.callback(*old))
    await c.restart()
    assert await c.position_button(1, "Подтвердить") == key
    await c.update(c.callback(*key))
    await c.update(c.callback(*key))
    receipt, same = await c.position(1)
    assert same == mid and "9(40кг)" in receipt.text and "1 из 2" in receipt.text
    assert any("→ 2. 12" in b for b in labels(receipt))
    facts = [row for row in await rows(c.engine, work_set) if row["status"] == "done"]
    assert [(row["actual_raw"], row["plan_raw"]) for row in facts] == [
        ("9(40кг)", "15")
    ]
    assert len(await rows(c.engine, work_revision)) == 1


async def test_other_actual_cannot_redirect_a_pending_value(client):
    c = client
    await c.build((("15",), ("10", "5")))
    await c.launch()
    await c.press(1, "Другой результат")
    await c.send("13")
    obsolete = await c.position_button(1, "Подтвердить")
    await c.press(2, "Другой результат")
    assert "13" in (await c.position(1))[0].text
    assert "Открыт ввод у упражнения №1 «A»" in (await c.position(2))[0].text
    await c.press(1, "Отмена")
    assert "Открыт ввод" not in (await c.position(2))[0].text
    await c.press(2, "Другой результат")
    await c.send("7")
    await c.update(c.callback(*obsolete))
    assert not await rows(c.engine, work_revision)
    await c.press(2, "Подтвердить")
    done = [row for row in await rows(c.engine, work_set) if row["status"] == "done"]
    assert [(row["actual_raw"], row["plan_raw"]) for row in done] == [("7", "10")]


async def test_long_last_value_pages_and_receipt(client):
    from gymbot.telegram.text_pages import units

    c = client
    await c.build((("15",),))
    await c.launch()
    await c.press(1, "Другой результат")
    value = "А" + "\u0301" * 4030 + "Я"
    await c.send(value)
    fragments = []
    while True:
        msg, _ = await c.position(1)
        assert units(msg.text) <= 4096
        fragments.append(msg.text.split("\n", 2)[2].rsplit("\nТекст:", 1)[0])
        if "Текст →" not in labels(msg):
            break
        await c.press(1, "Текст →")
    assert len(fragments) > 1 and value in "".join(fragments)
    mid = (await c.position(1))[1]
    await c.press(1, "Подтвердить")
    receipt = next(
        msg
        for msg in c.transport.sent
        if msg.message_id == mid and "Сохранено, подход №1" in msg.text
    )
    deleted = c.api.deletes if c.api else c.transport.deleted
    assert (101, mid) in deleted
    assert units(receipt.text) <= 4096
    assert "Сохранено, подход №1" in receipt.text and "1 из 1" in receipt.text
    assert (await rows(c.engine, work_set))[0]["actual_raw"] == value
