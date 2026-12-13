"""GYM-019. Вход по названию и неприменённые строки принадлежат одной позиции."""

import pytest

from gymbot.storage.schema import dialog, draft_session, event, exercise, plan_set
from tests.integration.test_home_navigation import client, labels
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio
__all__ = ["client"]


async def active(c):
    return next(
        d for d in await rows(c.engine, draft_session) if d["status"] == "active"
    )


async def test_typed_name_matches_exact_active_unicode_and_retains_program(client):
    c = client
    await c.new_program("Первый")
    for name in ("Жим", "Жим узкий"):
        await c.new_exercise(name)
        await c.add_save(("10",))
    await c.new_program("Второй")
    await c.click("Добавить упражнение")
    message, _ = await c.current()
    assert "Введите название" in message.text
    await c.send("жИМ")
    message, _ = await c.current()
    assert "Новая позиция: Жим" in message.text
    assert "Программа: Второй" in message.text
    await c.click("8")
    await c.click("Сохранить")
    assert len(await rows(c.engine, exercise)) == 2
    assert len(await rows(c.engine, plan_set)) == 3
    await c.click("Добавить упражнение")
    await c.send("/start")
    assert (await rows(c.engine, dialog))[0]["state"]["view"] == "main"


@pytest.mark.parametrize("route", ["direct", "picker"])
async def test_new_named_selection_waits_for_explicit_cancel_and_keeps_description(
    client,
    route,
):
    c = client
    await c.new_program("Исходная")
    await c.new_exercise("Старое")
    await c.click("Вставить список")
    await c.send("12 10")
    await c.new_program("Цель")
    await c.click("Добавить упражнение")
    if route == "picker":
        await c.click("Выбрать из моих упражнений")
        await c.click("Создать")
    await c.send("Новое")
    await c.send("Синтетическое описание")
    assert [r["name"] for r in await rows(c.engine, exercise)] == ["Старое"]
    await c.click("Отменить правки")
    await c.click("Нет, назад")
    assert (await active(c))["return_state"]["pending_preview"] == ["12", "10"]
    await c.click("Отменить правки")
    await c.click("Да, подтвердить")
    entry = next(r for r in await rows(c.engine, exercise) if r["name"] == "Новое")
    assert entry["description"] == "Синтетическое описание"
    assert (await active(c))["exercise_id"] == entry["id"]
    assert not await rows(c.engine, plan_set)
    assert not any(
        "Синтетическое описание" in str(e) for e in await rows(c.engine, event)
    )


@pytest.mark.parametrize("legacy", [False, True])
async def test_home_restart_resumes_preview_of_same_draft_then_applies_once(
    client, legacy
):
    c = client
    await c.new_program("План")
    await c.new_exercise("Шаг")
    await c.click("Вставить список")
    await c.send("20 18 18")
    draft = await active(c)
    if legacy:
        stored = dict(draft["return_state"])
        stored.pop("pending_preview")
        state = (await rows(c.engine, dialog))[0]["state"]
        async with c.engine.begin() as conn:
            await conn.execute(
                draft_session.update()
                .where(draft_session.c.id == draft["id"])
                .values(return_state=stored)
            )
            await conn.execute(
                dialog.update().values(state=dict(state, values=["20", "18", "18"]))
            )
        await c.restart()
    await c.click("Назад")
    msg, _ = await c.current()
    assert "💾 Сохранить" not in labels(msg)
    await c.click("На главную")
    await c.restart()
    await c.click("Продолжить черновик")
    assert (await active(c))["id"] == draft["id"] and (await active(c))["items"] == []
    await c.click("Продолжить список")
    key = await c.button("Добавить 3")
    await c.update(c.callback(*key))
    await c.update(c.callback(*key))
    assert not await rows(c.engine, plan_set)
    assert [i["raw"] for i in (await active(c))["items"]] == ["20", "18", "18"]
    assert "pending_preview" not in (await active(c))["return_state"]
    await c.click("Сохранить")
    assert len(await rows(c.engine, plan_set)) == 3


async def test_custom_shortcut_and_old_text_prompt_preserve_pending_list(client):
    c = client
    await c.new_program("План")
    await c.new_exercise("Шаг")
    await c.click("Вставить список")
    old_prompt = (await rows(c.engine, dialog))[0]["state"]
    await c.send("12 10")
    await c.click("Назад")
    await c.click("Своё значение")
    await c.click("Продолжить список")
    assert "1. 12" in (await c.current())[0].text
    async with c.engine.begin() as conn:
        await conn.execute(dialog.update().values(state=old_prompt))
    await c.restart()
    await c.send("99 99")
    assert (await active(c))["return_state"]["pending_preview"] == ["12", "10"]
    assert (await active(c))["items"] == []


@pytest.mark.parametrize("name", ["Настройки", "⚙️ Настройки"])
async def test_add_reply_navigates_but_explicit_name_accepts_literal(client, name):
    c = client
    await c.new_program("План")
    await c.click("Добавить упражнение")
    await c.send(name)
    assert (await rows(c.engine, dialog))[0]["state"]["view"] == "settings"
    await c.click("На главную")
    await c.click("Мои программы")
    await c.click("План")
    await c.new_exercise(name)
    assert (await rows(c.engine, exercise))[0]["name"] == name


async def test_declining_only_pending_changes_opens_waiting_target(client):
    c = client
    await c.new_program("Первый")
    await c.new_exercise("Упражнение")
    await c.click("Вставить список")
    await c.send("15 10")
    await c.new_program("Второй")
    await c.click("Добавить упражнение")
    await c.send("Упражнение")
    await c.click("Продолжить черновик")
    await c.click("Продолжить список")
    await c.click("Отказаться от списка")
    message, _ = await c.current()
    assert "Программа: Второй" in message.text
    assert (await active(c))["items"] == []
    assert not await rows(c.engine, plan_set)


@pytest.mark.parametrize("route", ["pop", "replace"])
async def test_clean_editor_keeps_deferred_add_and_can_finish_after_restart(
    client, route
):
    c = client
    await c.new_program("Первая")
    await c.new_exercise("Исходное")
    await c.add_save(("15",))
    await c.click("1. Исходное")
    await c.click("Редактировать подходы")
    if route == "pop":
        await c.click("8")
    else:
        await c.click("Изменить подход")
        await c.send("1")
        await c.click("Заменить")
        await c.send("8")
    await c.new_program("Вторая")
    await c.click("Добавить упражнение")
    await c.send("Будущее")
    await c.send("Синтетическое описание")
    await c.click("Продолжить черновик")
    if route == "pop":
        await c.click("Убрать последний")
    else:
        await c.click("Изменить подход")
        await c.send("1")
        await c.click("Заменить")
        await c.send("15")
    await c.click("На главную")
    await c.restart()
    await c.click("Продолжить черновик")
    assert "💾 Сохранить" not in labels((await c.current())[0])
    await c.click("Продолжить добавление")
    entry = next(r for r in await rows(c.engine, exercise) if r["name"] == "Будущее")
    assert entry["description"] == "Синтетическое описание"
    assert (await active(c))["exercise_id"] == entry["id"]
    assert [r["raw"] for r in await rows(c.engine, plan_set)] == ["15"]


@pytest.mark.parametrize("replace", [False, True])
async def test_second_proposal_needs_explicit_replacement(client, replace):
    c = client
    await c.new_program("Исходная")
    await c.new_exercise("Первое")
    await c.click("15")
    for number in ("Один", "Два"):
        await c.new_program("План " + number)
        await c.click("Добавить упражнение")
        await c.send("Цель " + number)
        await c.send("Описание " + number)
    assert (await active(c))["return_state"]["pending_add"][
        "description"
    ] == "Описание Один"
    assert "Сохранён предыдущий выбор" in (await c.current())[0].text
    if replace:
        await c.click("Заменить отложенный выбор")
    else:
        await c.click("Назад")
    await c.send("/start")
    await c.restart()
    await c.click("Продолжить черновик")
    await c.click("Сохранить")
    number = "Два" if replace else "Один"
    entry = next(
        r for r in await rows(c.engine, exercise) if r["name"] == "Цель " + number
    )
    assert entry["description"] == "Описание " + number
    assert (await active(c))["exercise_id"] == entry["id"]
    assert len(await rows(c.engine, exercise)) == 2
