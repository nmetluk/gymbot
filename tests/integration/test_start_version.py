"""Версия сервиса в основной карточке личного /start."""

import pytest

from gymbot.storage.schema import draft_session, work_revision, work_set, workout
from gymbot.telegram.messages import PRIVACY, WELCOME
from gymbot.telegram.transport import UnknownDelivery
from gymbot.version import SERVICE_VERSION
from tests.integration.test_home_navigation import client as client
from tests.integration.test_home_navigation import labels
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("exit_label", ["На главную", "Назад"])
async def test_inline_home_edits_but_start_sends_menu_with_running_version(
    client, exit_label
):
    c = client
    menu = f"{WELCOME}\n\nВерсия бота: {SERVICE_VERSION}"
    await c.send("/start")
    first, identifier = await c.current()
    assert first.text == f"{WELCOME}\n\n{PRIVACY}Версия бота: {SERVICE_VERSION}"
    assert len(labels(first)) == 6
    await c.click("Настройки")
    nested, _ = await c.current()
    assert WELCOME not in nested.text and "Версия бота:" not in nested.text
    callback = c.callback(*await c.button(exit_label))
    await c.restart()
    mark = len(c.api.methods) if c.api else 0
    await c.update(callback)
    assert await c.application.process_update(callback) == "duplicate"
    home, home_id = await c.current()
    assert home_id == identifier
    assert home.text == menu
    assert labels(home) == labels(first)
    if c.api:
        assert c.api.methods[mark:].count("editMessageText") == 1
        assert "sendMessage" not in c.api.methods[mark:]
    await c.send("/start example")
    again, current_id = await c.current()
    assert current_id > identifier
    assert again.text == menu
    assert labels(again) == labels(first)
    assert (101, current_id) in c.transport.messages
    if c.api:
        assert (101, identifier) not in c.transport.messages
        assert c.api.methods.count("sendMessage") == 2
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


@pytest.mark.parametrize("recover", [False, True])
async def test_first_result_without_history_keeps_welcome_notice_and_privacy(
    client, monkeypatch, recover
):
    c = client
    if recover:

        async def unknown(message):
            raise UnknownDelivery()

        with monkeypatch.context() as patch:
            patch.setattr(c.transport, "send", unknown)
            await c.send("/result")
        await c.restart()
    await c.send("/result")
    main, identifier = await c.current()
    version_line = f"Версия бота: {SERVICE_VERSION}"
    notice = "Пока нет итогов. История появится после занятия."
    assert main.text == f"{WELCOME}\n\n{PRIVACY}{notice}\n\n{version_line}"
    await c.click("Настройки")
    await c.click("На главную")
    current, current_id = await c.current()
    assert current_id == identifier
    assert current.text == f"{WELCOME}\n\n{version_line}"
