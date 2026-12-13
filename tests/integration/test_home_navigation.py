"""GYM-010: один переход на главную без бизнес-мутаций и потери живых карточек."""

import pytest
import pytest_asyncio

from gymbot.catalog.dialogue import Catalogue
from gymbot.delivery.worker import Worker
from gymbot.storage.schema import (
    card,
    dialog,
    draft_session,
    event,
    plan_set,
    program,
    work_card,
    work_revision,
    work_set,
    work_timer,
    workout,
)
from gymbot.telegram.messages import WELCOME
from gymbot.telegram.poller import Poller
from gymbot.version import SERVICE_VERSION
from tests.integration.bot_api import bot_api
from tests.integration.test_delivery import DeliveryClient
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(params=["memory", "http"])
async def client(database, request):
    c = DeliveryClient(database)
    if request.param == "http":
        async with bot_api() as (transport, api):
            c.transport = transport
            c.poller = Poller(c.application, transport)
            await c.worker.close()
            c.worker = Worker(database, 999, transport, c.clock)
            c.api = api
            try:
                yield c
            finally:
                await c.worker.close()
    else:
        c.api = None
        try:
            yield c
        finally:
            await c.worker.close()


def labels(message):
    return [b["text"] for row in message.keyboard["inline_keyboard"] for b in row]


async def home(c):
    message, identifier = await c.current()
    assert labels(message).count("🏠 На главную") == 1
    assert "Главное меню" not in labels(message)
    await c.click("На главную")
    current, current_id = await c.current()
    assert current_id == identifier
    assert current.text == f"{WELCOME}\n\nВерсия бота: {SERVICE_VERSION}"
    assert "🏠 На главную" not in labels(current)
    assert (await rows(c.engine, dialog))[0]["state"]["view"] == "main"


@pytest.mark.parametrize(
    "screen", ["editor", "input", "confirm", "set_actions", "preview"]
)
async def test_nested_editor_home_preserves_draft_and_returns_to_edits(client, screen):
    c = client
    await c.new_program("Синтетическая программа")
    await c.new_exercise("Планка")
    await c.send("30сек")
    old_add = await c.button("10")
    if screen == "input":
        await c.click("Своё значение")
    elif screen == "confirm":
        await c.click("Отменить правки")
    elif screen == "set_actions":
        await c.click("Изменить подход")
        await c.send("1")
    elif screen == "preview":
        await c.click("Вставить список")
        await c.send("10 8")
    before = await rows(c.engine, draft_session)
    saved = await rows(c.engine, plan_set)
    token, identifier = await c.button("На главную")
    payload = c.callback(token, identifier)
    await c.update(payload)
    assert await c.application.process_update(payload) == "duplicate"
    await c.update(c.callback(token, identifier))  # устаревший строгий ключ
    await c.update(c.callback(*old_add))  # relaxed нельзя применять вне редактора
    assert (await rows(c.engine, dialog))[0]["state"]["view"] == "main"
    assert "🏠 На главную" not in labels((await c.current())[0])
    assert await rows(c.engine, draft_session) == before
    assert await rows(c.engine, plan_set) == saved == []
    await c.restart()
    await c.click("Продолжить черновик")
    await c.update(c.callback(*old_add))
    assert [i["raw"] for i in (await rows(c.engine, draft_session))[0]["items"]] == [
        "30сек",
        "10",
    ]
    if screen == "preview":
        await c.click("Продолжить список")
        await c.click("Отказаться от списка")
    await c.click("Сохранить")
    assert [
        s["raw"]
        for s in sorted(await rows(c.engine, plan_set), key=lambda s: s["position"])
    ] == ["30сек", "10"]
    navigation = [
        e
        for e in await rows(c.engine, event)
        if e["context"].get("navigation") == "home"
    ]
    assert navigation and navigation[-1]["context"]["to_screen"] == "main"


async def test_lists_settings_reports_and_pagination_keep_home_and_back(client):
    c = client
    await c.send("/start")
    assert "🏠 На главную" not in labels((await c.current())[0])
    for menu in (
        "Мои программы",
        "Мои упражнения",
        "Настройки",
        "История тренировок",
        "Моя статистика",
    ):
        await c.click(menu)
        if menu in {"Мои программы", "Мои упражнения", "Настройки"}:
            assert "⬅️ Назад" in labels((await c.current())[0])
        await home(c)
    await c.new_program("Страницы")
    await c.new_exercise("Планка")
    for _ in range(9):
        await c.click("10")
    assert "←" in labels((await c.current())[0])
    await c.click("←")
    assert "→" in labels((await c.current())[0])
    await home(c)
    await c.click("Продолжить черновик")
    assert labels((await c.current())[0]).count("🏠 На главную") == 1
    assert len((await rows(c.engine, draft_session))[0]["items"]) == 9


async def test_home_during_workout_preserves_timer_and_source_card_keys(client):
    c = client
    await c.build((("15", "12"), ("10", "5")))
    await c.launch()
    await c.press(1, "→ 1.")
    original_a, original_b = await c.position(1), await c.position(2)
    b_key = await c.position_button(2, "→ 1.")
    await c.press(1, "Другой результат")
    tables = (workout, work_set, work_revision, work_timer)
    cards_before = {p["message_id"]: p for p in await rows(c.engine, work_card)}
    before = {t.name: await rows(c.engine, t) for t in tables}
    await home(c)
    assert "▶️ Продолжить тренировку" in labels((await c.current())[0])
    for table in tables:
        assert await rows(c.engine, table) == before[table.name]
    cards_after = {p["message_id"]: p for p in await rows(c.engine, work_card)}
    assert cards_after.keys() == cards_before.keys()
    assert cards_after[original_b[1]] == cards_before[original_b[1]]
    assert (
        cards_after[original_a[1]]["version"] > cards_before[original_a[1]]["version"]
    )
    assert await c.position_button(1, "Другой результат")
    assert (await c.position(1))[1] == original_a[1]
    assert (await c.position(2))[1] == original_b[1]
    await c.update(c.callback(*b_key))  # исходная карточка действует прямо из меню
    assert sum(s["status"] == "done" for s in await rows(c.engine, work_set)) == 2
    await c.send("/start")
    await c.click("Продолжить тренировку")
    assert "🏠 На главную" in labels((await c.current())[0])
    assert (await rows(c.engine, workout))[0]["status"] == "active"


async def test_preexisting_keyboard_gets_home_on_next_action_without_new_send(
    client, monkeypatch
):
    c = client
    original = Catalogue.render

    async def previous_render(self):
        screen = await original(self)
        screen.rows = [
            [b for b in row if b.text != "На главную"] for row in screen.rows
        ]
        screen.rows = [row for row in screen.rows if row]
        return screen

    monkeypatch.setattr(Catalogue, "render", previous_render)
    await c.new_program("Старый экран")
    await c.new_exercise("Планка")
    await c.send("30сек")
    old_id = (await c.current())[1]
    old_key = await c.button("Своё значение")
    assert "🏠 На главную" not in labels((await c.current())[0])
    sends = c.api.methods.count("sendMessage") if c.api else None
    monkeypatch.setattr(Catalogue, "render", original)
    await c.update(c.callback(*old_key))
    assert labels((await c.current())[0]).count("🏠 На главную") == 1
    await home(c)
    assert (await c.current())[1] == old_id
    assert (await rows(c.engine, card))[0]["message_id"] == old_id
    if c.api:
        assert c.api.methods.count("sendMessage") == sends == 1


async def test_home_on_delete_confirmation_does_not_confirm_or_delete(client):
    c = client
    await c.new_program("Сохранённая программа")
    await c.click("Удалить")
    before = await rows(c.engine, program)
    await home(c)
    assert await rows(c.engine, program) == before


@pytest.mark.parametrize("route", ["stats", "history"])
async def test_named_item_and_home_are_distinct_and_logged_by_destination(
    client, route
):
    c = client
    await c.new_program("На главную")
    await c.new_exercise("На главную")
    await c.click("15")
    await c.click("Сохранить")
    await c.launch()
    await c.press(1, "→ 1.")
    if route == "stats":
        await c.send("Моя статистика")
        await c.click("По упражнениям")
    else:
        await c.send("История тренировок")
        await c.click("Фильтр программы")
    current_labels = labels((await c.current())[0])
    assert current_labels.count("🏠 На главную") == 1
    assert "Открыть: На главную" in current_labels
    payload = c.callback(*await c.button("Открыть: На главную"))
    await c.update(payload)
    assert (await rows(c.engine, dialog))[0]["state"]["view"] == "reports"
    events = [
        e for e in await rows(c.engine, event) if e["update_id"] == payload["update_id"]
    ]
    assert any(e["context"].get("navigation") == "open" for e in events)
    assert not any(e["context"].get("navigation") == "home" for e in events)
    await home(c)
