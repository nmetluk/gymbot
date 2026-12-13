"""GYM-011: работа с подходами конкретной позиции через обычную клавиатуру."""

import pytest

from gymbot.storage.schema import draft_session, plan_set, program
from tests.integration.test_home_navigation import client, labels
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio
__all__ = ["client"]


async def buttons(c):
    return labels((await c.current())[0])


async def existing(c):
    await c.new_program("Утро")
    await c.new_exercise("Жим")
    assert "💾 Сохранить" not in await buttons(c)
    await c.add_save(("15", "10"))
    await c.click("1. Жим")
    await c.click("Редактировать подходы")


async def test_clean_editor_revert_and_save(client):
    c = client
    await existing(c)
    before = await rows(c.engine, plan_set)
    version = (await rows(c.engine, program))[0]["version"]
    assert "💾 Сохранить" not in await buttons(c)
    fast = await c.button("12")
    await c.click("12")
    await c.click("Убрать последний")
    assert "💾 Сохранить" not in await buttons(c)
    await c.click("На главную")
    assert "▶️ Продолжить черновик" not in await buttons(c)
    await c.click("Мои программы")
    await c.click("Утро · 1 упр.")
    await c.click("1. Жим")
    await c.click("Редактировать подходы")
    await c.update(c.callback(*fast))
    assert "💾 Сохранить" not in await buttons(c)
    assert await rows(c.engine, plan_set) == before
    assert (await rows(c.engine, program))[0]["version"] == version
    await c.click("Изменить подход")
    await c.send("2")
    await c.click("Заменить")
    await c.send("8")
    await c.click("На главную")
    await c.restart()
    await c.click("Продолжить черновик")
    await c.click("Сохранить")
    assert "2. 8" in (await c.current())[0].text
    await c.click("На главную")
    assert "▶️ Продолжить черновик" not in await buttons(c)


async def test_existing_reorder_does_not_conflict(client):
    c = client
    await existing(c)
    await c.click("5")
    async with c.engine.begin() as conn:
        await conn.execute(program.update().values(version=program.c.version + 1))
    await c.click("Сохранить")
    assert "3. 5" in (await c.current())[0].text
    assert not [
        d for d in await rows(c.engine, draft_session) if d["status"] == "active"
    ]


async def active(c):
    return next(
        d for d in await rows(c.engine, draft_session) if d["status"] == "active"
    )


async def test_empty_new_and_empty_modified_position(client):
    c = client
    await c.new_program("Утро")
    await c.new_exercise("Жим")
    assert "💾 Сохранить" not in await buttons(c)
    await c.click("Назад")
    assert "▶️ Продолжить черновик" not in await buttons(c)
    await c.click("Добавить упражнение")
    await c.click("Выбрать из моих упражнений")
    await c.click("Жим")
    await c.add_save(("10",))
    await c.click("1. Жим")
    await c.click("Редактировать подходы")
    await c.click("Убрать последний")
    assert "💾 Сохранить" not in await buttons(c)
    await c.click("На главную")
    await c.click("Продолжить черновик")
    assert (await active(c))["items"] == []
    await c.click("8")
    await c.click("Сохранить")
    assert [s["raw"] for s in await rows(c.engine, plan_set)] == ["8"]


async def test_shared_exercise_picker_and_dirty_other_slot(client):
    c = client
    await existing(c)
    await c.click("Назад")
    await c.click("Копировать в программу")
    await c.click("Утро · 1 упр.")
    await c.click("1. Жим")
    await c.click("Редактировать подходы")
    await c.click("5")
    first = await active(c)
    await c.click("На главную")
    await c.click("Мои упражнения")
    await c.click("Жим")
    await c.click("Редактировать подходы")
    assert any("позиция 1" in b for b in await buttons(c))
    await c.click("№1 · позиция 2")
    await c.click("Редактировать подходы")
    assert "Упражнение №1: Жим" in (await c.current())[0].text
    assert "▶️ Продолжить черновик" in await buttons(c)
    assert (await active(c))["items"] == first["items"]
    await c.click("Отменить правки")
    await c.click("Да, подтвердить")
    assert (await c.current())[0].text.splitlines()[1] == "Упражнение №2: Жим"
    await c.click("Редактировать подходы")
    second = await active(c)
    assert second["slot_id"] != first["slot_id"]
    await c.send("42")
    await c.click("Сохранить")
    await c.click("Назад")
    assert "Выберите позицию" in (await c.current())[0].text
    sets = await rows(c.engine, plan_set)
    assert [s["slot_id"] for s in sets if s["raw"] == "42"] == [second["slot_id"]]
    assert all(s["raw"] != "5" for s in sets)


@pytest.mark.parametrize("legacy", [False, True])
async def test_conflict_requires_current_confirmation_on_original_position(
    client, legacy
):
    c = client
    await existing(c)
    await c.click("5")
    d = await active(c)
    async with c.engine.begin() as conn:
        if legacy:
            old = dict(d["return_state"])
            del old["base_items"]
            await conn.execute(
                draft_session.update()
                .where(draft_session.c.id == d["id"])
                .values(return_state=old)
            )
        await conn.execute(
            plan_set.update().where(plan_set.c.position == 1).values(raw="7")
        )
        await conn.execute(program.update().values(version=program.c.version + 1))
    await c.click("На главную")
    await c.restart()
    await c.click("Продолжить черновик")
    await c.click("Сохранить")
    msg = (await c.current())[0]
    assert "Сейчас в позиции:\n1. 7" in msg.text and "Ваши подходы:\n1. 15" in msg.text
    confirm = await c.button("Заменить подходы в этой позиции")
    async with c.engine.begin() as conn:
        await conn.execute(
            plan_set.update().where(plan_set.c.position == 1).values(raw="6")
        )
    await c.update(c.callback(*confirm))
    assert "Сейчас в позиции:\n1. 6" in (await c.current())[0].text
    assert len(await rows(c.engine, plan_set)) == 2
    latest = await c.button("Заменить подходы в этой позиции")
    await c.update(c.callback(*latest))
    await c.update(c.callback(*latest))
    sets = sorted(await rows(c.engine, plan_set), key=lambda s: s["position"])
    assert [s["raw"] for s in sets] == ["15", "10", "5"]
    assert {s["slot_id"] for s in sets} == {d["slot_id"]}
    assert [str(s["id"]) for s in sets] == [i["id"] for i in d["items"]]
    assert "3. 5" in (await c.current())[0].text
    await c.click("На главную")
    assert "▶️ Продолжить черновик" not in await buttons(c)


async def test_keyboard_only_edit_keeps_actions_and_equal_sets_have_identity(client):
    c = client
    await c.new_program("Утро")
    await c.new_exercise("Жим")
    await c.add_save(("10", "10"))
    await c.click("1. Жим")
    await c.click("Редактировать подходы")
    original, mid = await c.current()
    await c.click("Изменить подход")
    await c.send("1")
    assert {
        "✏️ Заменить",
        "📋 Копировать",
        "➕ Вставить до",
        "➕ Вставить после",
        "↕️ Переместить",
        "🗑️ Удалить",
    } <= set(await buttons(c))
    await c.click("Переместить")
    await c.send("2")
    assert (await c.current())[0].text == original.text
    assert (await c.current())[1] == mid
    assert "💾 Сохранить" in await buttons(c)
    await c.click("Изменить подход")
    await c.send("2")
    await c.click("Переместить")
    await c.send("1")
    assert "💾 Сохранить" not in await buttons(c)
    # Отказ ввода повторён: текст тот же, строгие кнопки обновляются через markup.
    await c.send("\u2800")
    previous_key = await c.button("Изменить подход")
    if c.api:
        start = len(c.api.methods)
    await c.send("\u2800")
    if c.api:
        assert "editMessageReplyMarkup" in c.api.methods[start:]
    assert (await c.button("Изменить подход")) != previous_key
    await c.click("Изменить подход")
    await c.send("1")
    await c.click("Заменить")
    await c.send("8")
    await c.click("Изменить подход")
    await c.send("1")
    await c.click("Заменить")
    await c.send("10")
    assert "💾 Сохранить" not in await buttons(c)
