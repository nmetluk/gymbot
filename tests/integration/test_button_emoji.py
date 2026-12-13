"""GYM-014: Telegram Update, видимые подписи, исходные данные и живые ключи."""

import pytest

from gymbot.storage.schema import (
    account,
    dialog,
    draft_session,
    notification_key,
    work_timer,
)
from gymbot.telegram.transport import Outgoing
from tests.integration.test_home_navigation import client, labels
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio
__all__ = ["client"]


async def test_menus_and_literal_reply_in_editors(client):
    c = client
    await c.send("/start")
    current, _ = await c.current()
    assert labels(current) == [
        "📋 Мои программы",
        "💪 Мои упражнения",
        "⚙️ Настройки",
        "🏋️ Начать тренировку",
        "🗓️ История тренировок",
        "📊 Моя статистика",
    ]
    for raw, step in [
        ("⚙️ Настройки", "settings"),
        ("Настройки", "settings"),
        ("📋 Мои программы", "programs"),
        ("Мои программы", "programs"),
        ("💪 Мои упражнения", "exercises"),
        ("Мои упражнения", "exercises"),
        ("🗓️ История тренировок", "reports"),
        ("История тренировок", "reports"),
        ("📊 Моя статистика", "reports"),
        ("Моя статистика", "reports"),
        ("🏋️ Начать тренировку", "empty"),
        ("Начать тренировку", "empty"),
    ]:
        await c.send(raw)
        assert (await rows(c.engine, dialog))[0]["state"]["view"] == step
    await c.new_program("⚙️ Настройки")
    await c.new_exercise("💪 Мои упражнения")
    for literal in ("📊 Моя статистика", "⚙️ Настройки", "Настройки"):
        await c.send(literal)
    editor = (await c.current())[0]
    assert {
        "5",
        "8",
        "10",
        "12",
        "15",
        "🔁 Повторить",
        "💾 Сохранить",
        "⬅️ Назад",
        "🏠 На главную",
    } <= set(labels(editor))
    await c.click("🏠 На главную")
    await c.click("▶️ Продолжить черновик")
    assert [i["raw"] for i in (await rows(c.engine, draft_session))[0]["items"]] == [
        "📊 Моя статистика",
        "⚙️ Настройки",
        "Настройки",
    ]
    await c.click("💾 Сохранить")
    assert (
        "1. 💪 Мои упражнения (3 подхода: 📊 Моя статистика, ⚙️ Настройки, Настройки)"
        in labels((await c.current())[0])
    )
    if c.api:
        ref = await c.transport.send(Outgoing(101, "Синтетическое меню", True))
        markup = c.api.messages[101, ref].keyboard["keyboard"]
        assert markup[-1][0]["text"] == "⚙️ Настройки"


async def test_work_keyboard_timer_summary_and_aliases(client):
    c = client
    await c.build((("15", "12"),))
    async with c.engine.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=90))
    await c.launch()
    await c.send("🏋️ Начать тренировку")
    assert (await rows(c.engine, dialog))[0]["state"]["step"] == "hub"
    first, mid = await c.position(1)
    assert {
        "→ 1. 15",
        "✏️ Другой результат",
        "⏭️ Пропустить",
        "➕ Подход",
        "⚙️ Ещё действия",
        "🏋️ К тренировке",
    } <= set(labels(first))
    await c.press(1, "→ 1.")
    timer = (await rows(c.engine, work_timer))[0]
    assert await c.at(timer["due_at"])
    sent = next(s for s in c.transport.sent if s.text == "Время отдыха истекло")
    assert labels(sent) == ["🏋️ К тренировке"]
    timer_key = (await rows(c.engine, notification_key))[0]
    await c.update(
        c.callback(
            sent.keyboard["inline_keyboard"][0][0]["callback_data"],
            timer_key["message_id"],
        )
    )
    assert (await c.position(1))[1] == mid
    await c.press(1, "→ 2.")
    identifier, summary = next(
        (ident, m)
        for (_, ident), m in c.transport.messages.items()
        if "Поздравляем!" in m.text
        and labels(m) == ["📊 Весь результат", "🏠 На главную"]
    )
    await c.update(
        c.callback(
            summary.keyboard["inline_keyboard"][0][0]["callback_data"], identifier
        )
    )
    assert (await rows(c.engine, dialog))[0]["state"]["step"] == "detail"
    await c.click("📝 Комментарий к тренировке")
    await c.send("📊 Моя статистика")
    assert "📊 Моя статистика" in (await c.current())[0].text
    await c.click("💾 Сохранить комментарий")


@pytest.mark.parametrize("name", ["🏠 На главную", "⬅️ Назад", "⚙️ Настройки"])
async def test_report_entity_keeps_name_and_own_destination(client, name):
    c = client
    await c.new_program(name)
    await c.new_exercise(name)
    await c.add_save(("10",))
    await c.launch()
    await c.press(1, "→ 1.")
    await c.send("🗓️ История тренировок")
    await c.click("🔍 Фильтр программы")
    visible = labels((await c.current())[0])
    entity_label = f"Открыть: {name}" if name.startswith(("🏠", "⬅️")) else name
    assert visible.count(entity_label) == 1 and visible.count("🏠 На главную") == 1
    await c.click(entity_label)
    state = (await rows(c.engine, dialog))[0]["state"]
    assert state["step"] == "history" and state["program_id"]


async def test_old_issued_keys_continue_and_refresh_same_message(client, monkeypatch):
    from gymbot.telegram.catalog_ui import Button

    c = client
    with monkeypatch.context() as patch:
        patch.setattr(Button, "display_text", property(lambda b: b.text))
        await c.new_program("Раньше")
        await c.new_exercise("Упражнение")
        old, binding = await c.button("Своё значение")
        fast, _ = await c.button("15")
        assert "Своё значение" in labels((await c.current())[0])
    await c.update(c.callback(old, binding))
    assert "⬅️ Назад" in labels((await c.current())[0])
    await c.click("⬅️ Назад")
    await c.update(c.callback(fast, binding))
    assert await c.button("15") == (fast, binding)
    assert "💾 Сохранить" in labels((await c.current())[0])
    await c.click("💾 Сохранить")
    await c.update(c.callback(fast, binding))
    assert (await c.current())[1] == binding
    assert (await rows(c.engine, draft_session))[0]["status"] == "closed"


async def test_decorated_reply_is_literal_during_workout_fact(client):
    c = client
    await c.build((("15",),))
    await c.launch()
    await c.press(1, "✏️ Другой результат")
    await c.send("🏋️ Начать тренировку")
    msg, _ = await c.current()
    assert "🏋️ Начать тренировку" in msg.text
    assert "✅ Подтвердить" in labels(msg)
    await c.click("✅ Подтвердить")
    from gymbot.storage.schema import work_set

    assert (await rows(c.engine, work_set))[0]["actual_raw"] == "🏋️ Начать тренировку"
