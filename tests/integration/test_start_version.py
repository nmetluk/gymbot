"""Версия сервиса в основной карточке личного /start."""

import pytest

from gymbot.storage.schema import draft_session, work_revision, work_set, workout
from gymbot.telegram.messages import MENU, PRIVACY, WELCOME
from gymbot.version import SERVICE_VERSION
from tests.integration.test_home_navigation import client as client
from tests.integration.test_home_navigation import labels
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


async def test_start_updates_same_menu_with_running_version(client):
    c = client
    menu = f"{WELCOME}\n\nВерсия бота: {SERVICE_VERSION}"
    await c.send("/start")
    first, identifier = await c.current()
    assert first.text == f"{WELCOME}\n\n{PRIVACY}Версия бота: {SERVICE_VERSION}"
    assert len(labels(first)) == 6
    await c.click("Настройки")
    await c.click("На главную")
    assert (await c.current())[0].text == MENU
    await c.send("/start example")
    again, current_id = await c.current()
    assert current_id == identifier
    assert again.text == menu
    assert labels(again) == labels(first)
    assert len(c.transport.messages) == 1
    if c.api:
        assert c.api.methods.count("sendMessage") == 1
        assert "editMessageText" in c.api.methods


async def test_start_with_draft_keeps_edits(client):
    c = client
    await c.new_program("Первая")
    await c.new_exercise("Планка")
    await c.send("30 сек")
    before = await rows(c.engine, draft_session)
    await c.send("/start")
    main, _ = await c.current()
    assert f"Версия бота: {SERVICE_VERSION}" in main.text.splitlines()
    assert "▶️ Продолжить черновик" in labels(main)
    assert await rows(c.engine, draft_session) == before
    await c.click("Продолжить черновик")
    assert "30 сек" in (await c.current())[0].text


async def test_start_with_workout_preserves_live_card(client):
    c = client
    await c.build((("15", "12"),))
    await c.launch()
    key = await c.position_button(1, "→ 1.")
    tables = workout, work_revision, work_set
    before = {t.name: await rows(c.engine, t) for t in tables}
    await c.send("/start")
    main, _ = await c.current()
    assert f"Версия бота: {SERVICE_VERSION}" in main.text.splitlines()
    assert "▶️ Продолжить тренировку" in labels(main)
    for table in tables:
        assert await rows(c.engine, table) == before[table.name]
    await c.update(c.callback(*key))
    assert sum(s["status"] == "done" for s in await rows(c.engine, work_set)) == 1
