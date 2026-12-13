"""GYM-009: следующий подход текстом, сохранность черновика и уборка ввода."""

import pytest
import pytest_asyncio

from gymbot.__main__ import synthetic_update
from gymbot.catalog.rendering import clear_notices
from gymbot.delivery.worker import Worker
from gymbot.storage.schema import dialog, draft_session, plan_set
from gymbot.telegram.poller import Poller
from tests.integration.bot_api import bot_api
from tests.integration.test_delivery import DeliveryClient
from tests.integration.test_input_cleanup import cleanups
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(params=["memory", "http"])
async def editor_client(database, request):
    c = DeliveryClient(database)
    if request.param == "http":
        async with bot_api() as (transport, api):
            c.transport = transport
            c.poller = Poller(c.application, transport)
            await c.worker.close()
            c.worker = Worker(database, 999, transport, c.clock)
            c.deleted_inputs = api.deletes
            try:
                yield c
            finally:
                await c.worker.close()
    else:
        c.deleted_inputs = c.transport.deleted
        try:
            yield c
        finally:
            await c.worker.close()


async def start_editor(c):
    await c.new_program("Синтетическая программа")
    await c.new_exercise("Планка")
    await c.click("Своё значение")
    await c.send("30сек")


async def items(c):
    draft = (await rows(c.engine, draft_session))[0]
    return [i["raw"] for i in draft["items"]]


@pytest.mark.parametrize("via_prompt", [False, True])
async def test_next_value_keeps_editor_and_same_draft(editor_client, via_prompt):
    c = editor_client
    await start_editor(c)
    before = (await rows(c.engine, draft_session))[0]
    if via_prompt:
        await c.click("Своё значение")
    await c.send("10")
    state = (await rows(c.engine, dialog))[0]["state"]
    after = (await rows(c.engine, draft_session))[0]
    assert state["view"] == "editor"
    assert after["id"] == before["id"] and after["status"] == "active"
    assert await items(c) == ["30сек", "10"]
    assert "2. 10" in (await c.current())[0].text
    assert (await c.button("8"))[0]


@pytest.mark.parametrize("via_prompt", [False, True])
async def test_full_mixed_sequence_invalid_duplicate_save_restart(
    editor_client, via_prompt
):
    c = editor_client
    await start_editor(c)
    original = (await rows(c.engine, draft_session))[0]
    old_token, old_message = await c.button("8")
    if via_prompt:
        await c.click("Своё значение")
    before = (await rows(c.engine, dialog))[0]["state"]
    cleanup_before = await cleanups(c.engine)
    for value in (" ", "10\n8", "я" * 41, "\u2800"):
        await c.send(value)
        current = (await rows(c.engine, dialog))[0]["state"]
        assert clear_notices(current) == clear_notices(before)
        assert current["_notice"] in (await c.current())[0].text
        assert (await rows(c.engine, draft_session))[0] == original
        assert await cleanups(c.engine) == cleanup_before
        assert "не выполнена" not in (await c.current())[0].text.lower()
        assert (await c.current())[0].keyboard
    payload = synthetic_update(next(c.updates), 101, "10")
    c.transport.updates.extend([payload, payload])
    assert await c.poller.run_once() == 2
    await c.poller.acks.drain()
    await c.flush()
    assert await items(c) == ["30сек", "10"]
    assert c.deleted_inputs.count((101, payload["message"]["message_id"])) == 1
    assert len(await cleanups(c.engine)) == len(cleanup_before) + 1
    await c.update(c.callback(old_token, old_message))
    await c.click("5")
    await c.click("Своё значение")
    await c.send("20сек")
    expected = ["30сек", "10", "8", "5", "20сек"]
    assert await items(c) == expected
    await c.restart()
    assert await items(c) == expected
    assert "5. 20сек" in (await c.current())[0].text
    await c.click("Сохранить")
    await c.update(c.callback(old_token, old_message))  # закрытый черновик не меняется
    await c.restart()
    await c.send("/start")
    await c.click("Мои программы")
    await c.click("Синтетическая программа · 1 упр.")
    await c.click("1. Планка")
    saved = sorted(await rows(c.engine, plan_set), key=lambda s: s["position"])
    assert [s["raw"] for s in saved] == expected
    assert "5. 20сек" in (await c.current())[0].text


async def test_direct_text_page_and_explicit_start_restore(editor_client):
    c = editor_client
    await start_editor(c)
    for _ in range(7):
        await c.click("10")
    await c.send("10 8 5")
    assert "9. 10 8 5" in (await c.current())[0].text
    await c.send("/start")
    assert await items(c) == ["30сек"] + ["10"] * 7 + ["10 8 5"]
    await c.click("Продолжить черновик")
    await c.send("20сек")
    assert await items(c) == ["30сек"] + ["10"] * 7 + ["10 8 5", "20сек"]


async def test_text_on_subscreen_does_not_append(editor_client):
    c = editor_client
    await start_editor(c)
    await c.click("Отменить правки")
    before = await items(c)
    cleanup_before = await cleanups(c.engine)
    await c.send("10")
    assert await items(c) == before
    assert await cleanups(c.engine) == cleanup_before


async def test_list_input_keeps_preview_and_requires_confirmation(editor_client):
    c = editor_client
    await start_editor(c)
    await c.click("Вставить список")
    await c.send("10 8 5")
    assert await items(c) == ["30сек"]
    assert (await rows(c.engine, dialog))[0]["state"]["view"] == "preview"
    await c.click("Добавить")
    assert await items(c) == ["30сек", "10", "8", "5"]


async def test_literal_reply_labels_inside_editor_and_explicit_commands(editor_client):
    c = editor_client
    await start_editor(c)
    expected = ["30сек"]
    for value in ("Настройки", "Моя статистика", "Начать тренировку", "/пауза"):
        await c.send(value)
        expected.append(value)
        assert await items(c) == expected
        assert (await rows(c.engine, dialog))[0]["state"]["view"] == "editor"
    await c.send("/train")
    assert await items(c) == expected
    assert (await rows(c.engine, dialog))[0]["state"]["view"] != "editor"
