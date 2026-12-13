"""GYM-013: контекст в выданной карточке и продолжение выбора из справочника."""

import pytest

from gymbot.catalog.repository import Repository
from gymbot.storage.schema import account, draft_session, exercise, plan_set, plan_slot
from gymbot.telegram.text_pages import units
from tests.integration.test_home_navigation import client, labels
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio
__all__ = ["client"]


async def screen(c):
    return (await c.current())[0]


async def heading(c, plan, entry, number=None):
    text = (await screen(c)).text
    assert f"Программа: {plan}" in text.splitlines()
    expected = f"Упражнение №{number}" if number else "Новая позиция"
    assert f"{expected}: {entry}" in text
    if number is None:
        assert "Упражнение №" not in text


async def picker(c):
    await c.click("Добавить упражнение")
    await c.click("Выбрать из моих упражнений")


async def test_context_from_program_to_rest_draft_operations_and_resume(client):
    c = client
    await c.new_program("Вечер")
    await c.new_exercise("Жим")
    await heading(c, "Вечер", "Жим")
    await c.add_save(("10",))
    await picker(c)
    await c.click("Жим")
    await heading(c, "Вечер", "Жим")
    assert len(await rows(c.engine, plan_slot)) == 1
    await c.add_save(("15",))
    await c.click("2. Жим")
    await heading(c, "Вечер", "Жим", 2)
    await c.click("Отдых упражнения №2")
    await heading(c, "Вечер", "Жим", 2)
    assert "⏱️ По умолчанию" in labels(await screen(c))
    await c.click("Другое число секунд")
    await heading(c, "Вечер", "Жим", 2)
    await c.send("77")
    slots = sorted(await rows(c.engine, plan_slot), key=lambda s: s["position"])
    assert [s["rest"] for s in slots] == [None, 77]
    await c.click("Редактировать подходы")
    await heading(c, "Вечер", "Жим", 2)
    await c.click("Изменить подход")
    await heading(c, "Вечер", "Жим", 2)
    await c.send("1")
    await heading(c, "Вечер", "Жим", 2)
    await c.click("Заменить")
    await heading(c, "Вечер", "Жим", 2)
    await c.send("8")
    await c.click("Вставить список")
    await heading(c, "Вечер", "Жим", 2)
    await c.send("5 10")
    await heading(c, "Вечер", "Жим", 2)
    await c.click("Добавить 2")
    await c.click("Отменить правки")
    await heading(c, "Вечер", "Жим", 2)
    await c.click("Нет, назад")
    await c.click("Назад")
    await c.click("Вверх")
    await heading(c, "Вечер", "Жим", 1)
    await c.click("Назад")
    await c.click("Переименовать")
    await c.send("Суббота")
    await c.send("/start")
    await c.restart()
    await c.click("Продолжить черновик")
    await heading(c, "Суббота", "Жим", 1)
    await c.click("Сохранить")
    assert "⏱️ Отдых упражнения №1" in labels(await screen(c))
    await c.click("На главную")
    await c.click("Настройки")
    await c.click("Общий отдых")
    assert "Общий отдых" in (await screen(c)).text
    assert "Упражнение №" not in (await screen(c)).text
    assert "⏱️ По умолчанию" not in labels(await screen(c))
    await c.click("Другое число секунд")
    assert "Общий отдых" in (await screen(c)).text


@pytest.mark.parametrize("finish", ["cancel", "resume_save", "resume_cancel"])
async def test_picker_remembers_selection_while_another_draft_is_resolved(
    client, finish
):
    c = client
    await c.new_program("Старая")
    await c.new_exercise("Жим")
    await c.add_save(("10",))
    await c.click("1. Жим")
    await c.click("Редактировать подходы")
    await c.send("42")
    await c.new_program("Целевая")
    await picker(c)
    await c.click("Поиск")
    await c.send("Жим")
    selection = await c.button("Жим")
    await c.update(c.callback(*selection))
    busy = await screen(c)
    assert "Программа: Старая" in busy.text and "Программа: Целевая" in busy.text
    if finish.startswith("resume"):
        await c.click("Продолжить черновик")
        await heading(c, "Старая", "Жим", 1)
        await c.click("На главную")
        await c.restart()
        await c.click("Продолжить черновик")
    if finish == "resume_save":
        await c.click("Сохранить")
    else:
        await c.click("Отменить правки")
        await c.click("Да, подтвердить")
    await heading(c, "Целевая", "Жим")
    assert "✏️ Своё значение" in labels(await screen(c))
    assert len(await rows(c.engine, plan_slot)) == 1
    assert sorted(s["raw"] for s in await rows(c.engine, plan_set)) == (
        ["10", "42"] if finish == "resume_save" else ["10"]
    )
    await c.update(c.callback(*selection))
    assert len(await rows(c.engine, plan_slot)) == 1
    await c.click("5")
    await c.click("Назад")
    assert "Найдено: 1" in (await screen(c)).text
    await c.click("Назад")
    assert "Целевая" in (await screen(c)).text
    await c.click("Продолжить черновик")
    save = await c.button("Сохранить")
    payload = c.callback(*save)
    await c.update(payload)
    assert await c.application.process_update(payload) == "duplicate"
    await c.update(c.callback(*save))
    assert len(await rows(c.engine, plan_slot)) == 2
    assert (await screen(c)).text.splitlines()[0] == "Целевая"
    assert not [
        d for d in await rows(c.engine, draft_session) if d["status"] == "active"
    ]
    await c.click("1. Жим")
    await heading(c, "Целевая", "Жим", 1)
    assert "1. 5" in (await screen(c)).text


async def test_previous_rest_label_keeps_action_binding(client, monkeypatch):
    from gymbot.telegram import views_plans

    c = client
    await c.build((("10",), ("15",)))
    render = views_plans.render

    async def previous(views, state):
        result = await render(views, state)
        if state.get("view") == "slot":
            for row in result.rows:
                for button in row:
                    if button.text.startswith("Отдых упражнения №"):
                        button.text = "Отдых позиции"
        return result

    with monkeypatch.context() as patch:
        patch.setattr(views_plans, "render", previous)
        await c.click("2. B")
        old = await c.button("Отдых позиции")
    await c.update(c.callback(*old))
    assert "Упражнение №2: B" in (await screen(c)).text
    await c.click("60 с")
    assert "⏱️ Отдых упражнения №2" in labels(await screen(c))
    await c.update(c.callback(*old))
    assert "⏱️ Отдых упражнения №2" in labels(await screen(c))


async def test_long_context_fits_pages_and_preserves_input(client):
    c = client
    name = ("🏋" + "\u0301" * 35) * 58
    await c.new_program(name)
    await c.new_exercise(name)
    await c.send("30 сек")
    pieces = []
    while True:
        m = await screen(c)
        assert units(m.text) <= 4096
        pieces.append(m.text.split("\nТекст: ")[0])
        if "Текст →" not in labels(m):
            break
        await c.click("Текст →")
    content = "".join(pieces)
    assert f"Программа: {name}" in content and f"Новая позиция: {name}" in content
    assert "1. 30 сек" in content
    await c.click("Сохранить")
    assert [s["raw"] for s in await rows(c.engine, plan_set)] == ["30 сек"]


async def test_picker_second_page_back_and_selected_exercise_id(client):
    c = client
    await c.new_program("Страницы")
    owner = (await rows(c.engine, account))[0]
    async with c.engine.begin() as conn:
        repo = Repository(conn, owner["id"])
        for _ in range(10):
            entry = await repo.create(exercise, "Жим")

    async def click_second_match(c):
        message, mid = await c.current()
        keys = [
            b["callback_data"]
            for row in message.keyboard["inline_keyboard"]
            for b in row
            if b["text"] == "Жим"
        ]
        assert len(set(keys)) == len(keys) == 2
        await c.update(c.callback(keys[1], mid))

    await picker(c)
    await c.click("Поиск")
    await c.send("Жим")
    await c.click("→")
    await click_second_match(c)
    await heading(c, "Страницы", "Жим")
    await c.click("5")
    await c.click("Назад")
    msg = await screen(c)
    assert "Страница 2" in msg.text and msg.text.splitlines()[1:] == ["Жим", "Жим"]
    await click_second_match(c)
    await c.click("Сохранить")
    saved = (await rows(c.engine, plan_slot))[0]
    assert saved["exercise_id"] == entry["id"] and saved["position"] == 1


async def test_pending_new_exercise_is_created_once_after_cancel(client):
    c = client
    await c.new_program("Утро")
    await c.new_exercise("База")
    await c.click("10")
    await c.click("Назад")
    await c.new_exercise("Другая")
    assert [r["name"] for r in await rows(c.engine, exercise)] == ["База"]
    assert "Сначала завершите" in (await screen(c)).text
    await c.click("Отменить правки")
    await c.click("Да, подтвердить")
    await heading(c, "Утро", "Другая")
    await c.add_save(("5",))
    assert len(await rows(c.engine, plan_slot)) == 1
    assert sorted(e["name"] for e in await rows(c.engine, exercise)) == [
        "База",
        "Другая",
    ]


@pytest.mark.parametrize("exit_label", ["На главную", "Назад"])
async def test_busy_choice_survives_home_and_can_be_withdrawn(client, exit_label):
    c = client
    await c.build((("10",),))
    await c.click("1. A")
    await c.click("Редактировать подходы")
    await c.click("12")
    await c.new_program("Вторая")
    await picker(c)
    await c.click("A")
    await c.click(exit_label)
    await c.send("/start")
    await c.click("Продолжить черновик")
    await c.click("Сохранить")
    if exit_label == "На главную":
        await heading(c, "Вторая", "A")
    else:
        await heading(c, "Круговая", "A", 1)
    assert len(await rows(c.engine, plan_slot)) == 1


async def test_disappearing_selection_preserves_previous_save(client):
    c = client
    await c.build((("10",), ("15",)))
    await c.click("1. A")
    await c.click("Редактировать подходы")
    await c.click("12")
    await c.new_program("Другая")
    await picker(c)
    await c.click("B")
    await c.click("Продолжить черновик")
    async with c.engine.begin() as conn:
        await conn.execute(
            exercise.update()
            .where(exercise.c.name == "B")
            .values(archived=True, version=exercise.c.version + 1)
        )
    await c.click("Сохранить")
    assert "больше недоступны" in (await screen(c)).text
    assert sorted(s["raw"] for s in await rows(c.engine, plan_set)) == [
        "10",
        "12",
        "15",
    ]
    assert len(await rows(c.engine, plan_slot)) == 2
