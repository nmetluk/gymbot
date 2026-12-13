"""GYM-020. Проверяем строки сообщения и реальные inline-кнопки."""

import pytest

from gymbot.catalog.repository import Repository
from gymbot.storage.schema import account, dialog, draft_session, exercise, plan_slot
from gymbot.telegram import views_lists
from tests.integration.test_home_navigation import client as client
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


def buttons(message):
    return [b for row in message.keyboard["inline_keyboard"] for b in row]


@pytest.mark.parametrize("choose", [False, True])
async def test_two_identical_buttons_select_their_own_ids(client, choose):
    c = client
    await c.new_program("План")
    owner = (await rows(c.engine, account))[0]
    name = "№2. 🏋️ Шаг"
    async with c.engine.begin() as conn:
        repo = Repository(conn, owner["id"])
        entries = [
            await repo.create(exercise, name, desc) for desc in ("Лево", "Право")
        ]
    if choose:
        await c.click("Добавить упражнение")
        await c.click("Выбрать из моих упражнений")
    else:
        await c.send("Мои упражнения")
    for index in (1, 0):
        m, mid = await c.current()
        assert m.text.splitlines()[1:] == [name, name]
        keys = [b["callback_data"] for b in buttons(m) if b["text"] == name]
        assert len(set(keys)) == len(keys) == 2
        await c.restart()
        await c.update(c.callback(keys[index], mid))
        if choose:
            draft = next(
                r
                for r in await rows(c.engine, draft_session)
                if r["status"] == "active"
            )
            assert draft["exercise_id"] == entries[index]["id"]
        else:
            assert (await rows(c.engine, dialog))[0]["state"]["id"] == str(
                entries[index]["id"]
            )
            assert entries[index]["description"] in (await c.current())[0].text
        await c.click("Назад")
    assert not await rows(c.engine, plan_slot)


async def test_literal_names_colliding_controls_search_and_archive(client):
    c = client
    await c.send("/start")
    owner = (await rows(c.engine, account))[0]
    names = ["Назад", "🏠 На главную", "→", "🔍 Поиск"] + [f"Шаг {i}" for i in range(5)]
    async with c.engine.begin() as conn:
        repo = Repository(conn, owner["id"])
        for name in names:
            await repo.create(exercise, name)
    await c.click("Мои упражнения")
    m, _ = await c.current()
    assert m.text.splitlines()[1:] == names[:8]
    assert [b["text"] for b in buttons(m)][:4] == [
        "Назад",
        "Открыть: 🏠 На главную",
        "Открыть: →",
        "Открыть: 🔍 Поиск",
    ]
    await c.click("Открыть: →")
    assert "№3. →" in (await c.current())[0].text
    await c.click("В архив")
    await c.click("Назад")
    await c.click("Архив")
    m, _ = await c.current()
    assert m.text.splitlines()[1:] == ["→"] and buttons(m)[0]["text"] == "→"
    await c.click("Действующие")
    await c.click("Поиск")
    await c.send("2")
    m, _ = await c.current()
    assert m.text.splitlines()[1:] == ["🏠 На главную", "Шаг 2"]


@pytest.mark.parametrize("choose", [False, True])
async def test_delivered_numbered_button_still_opens_after_restart(
    client, monkeypatch, choose
):
    c = client
    await c.new_program("План")
    await c.new_exercise("Шаг")
    await c.add_save(("10",))
    entry = (await rows(c.engine, exercise))[0]
    current_render = views_lists.render

    async def previous_render(views, state):
        result = await current_render(views, state)
        result.text = result.text.replace("\nШаг", "\n№1. Шаг")
        result.rows[0][0].text = "№1. Шаг"
        result.rows[0][0].entity = False
        return result

    with monkeypatch.context() as patch:
        patch.setattr(views_lists, "render", previous_render)
        if choose:
            await c.click("Добавить упражнение")
            await c.click("Выбрать из моих упражнений")
        else:
            await c.send("Мои упражнения")
        old = await c.button("№1. Шаг")
    await c.restart()
    await c.update(c.callback(*old))
    if choose:
        assert (
            next(
                r
                for r in await rows(c.engine, draft_session)
                if r["status"] == "active"
            )["exercise_id"]
            == entry["id"]
        )
    else:
        assert (await rows(c.engine, dialog))[0]["state"]["id"] == str(entry["id"])
    await c.click("Назад")
    m, _ = await c.current()
    assert m.text.splitlines()[1:] == ["Шаг"] and buttons(m)[0]["text"] == "Шаг"
