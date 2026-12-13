"""Действие открывается ниже рабочей карточки, его кнопки адресны."""

import pytest

from gymbot.storage.schema import work_revision, work_set
from tests.integration.test_home_navigation import client as client
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("mode", ["Все сразу", "Поочерёдно"])
@pytest.mark.parametrize("action", ["Пропустить", "Ещё действия", "+ Подход"])
async def test_visible_work_card_actions(client, mode, action):
    c = client
    await c.build((("15", "12"), ("10",)))
    await c.launch(mode)
    old_hub = (await c.current())[1]
    key, source = await c.position_button(1, action)
    assert old_hub < source
    other = await c.position_button(2, "→ 1.") if mode == "Все сразу" else None
    tap = c.callback(key, source)
    await c.update(tap)
    msg, new_hub = await c.current()
    assert new_hub > source and (other is None or new_hub > other[1])
    assert "A" in msg.text
    assert (await c.position(1))[1] == source
    assert await c.application.process_update(tap) == "duplicate"
    await c.restart()
    assert (await c.current())[1] == new_hub
    if action == "Пропустить":
        assert "№1" in msg.text and "15" in msg.text
        stale = await c.button("Да, пропустить")
        await c.click("Назад")
        await c.update(c.callback(*stale))
        assert not await rows(c.engine, work_revision)
        await c.press(1, action)
        confirm = await c.button("Да, пропустить")
        await c.update(c.callback(*confirm))
        await c.update(c.callback(*confirm))
        assert (
            sum(r["status"] == "skipped" for r in await rows(c.engine, work_set)) == 1
        )
        assert "→ 2. 12" in (await c.position(1))[0].text
    elif action == "Ещё действия":
        await c.click("Пропустить упражнение")
        assert (await c.current())[1] == new_hub
        await c.click("Назад")
        assert (await c.current())[1] == new_hub
        assert not await rows(c.engine, work_revision)
        await c.press(1, action)
        await c.click("Пропустить упражнение")
        await c.click("Да, пропустить остаток")
        assert (
            sum(r["status"] == "skipped" for r in await rows(c.engine, work_set)) == 2
        )
    else:
        await c.click("Своё значение")
        assert (await c.current())[1] == new_hub
        await c.send("42")
        assert sum(r["plan_raw"] == "42" for r in await rows(c.engine, work_set)) == 1
    if other:
        assert await c.position_button(2, "→ 1.") == other


async def test_hub_entry_stays_put_and_wrong_card_address_is_stale(client):
    c = client
    await c.build((("15",), ("10",)))
    await c.launch()
    hub = (await c.current())[1]
    active_key, first = await c.position_button(1, "+ Подход")
    other = (await c.position(2))[1]
    await c.update(c.callback(active_key, other))
    assert (await c.current())[1] == hub
    await c.click("+ Подход: 1.")
    prompt, same = await c.current()
    assert same == hub and "1. A" in prompt.text
    await c.click("Назад")
    await c.press(1, "→ 1.")
    await c.update(c.callback(active_key, first))
    assert (await c.current())[1] == hub
    assert len(await rows(c.engine, work_set)) == 2
