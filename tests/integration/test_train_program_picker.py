"""GYM-022. Кнопки сценария запуска и независимый вход в каталог."""

import pytest

from gymbot.catalog.repository import Repository
from gymbot.storage.schema import account, dialog, program, workout
from tests.integration.test_home_navigation import client as client
from tests.integration.test_home_navigation import labels
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


async def train(c, entry):
    if entry == "inline":
        await c.click("Начать тренировку")
    else:
        await c.send(entry)


@pytest.mark.parametrize(
    "entry", ["inline", "/train", "Начать тренировку", "🏋️ Начать тренировку"]
)
async def test_all_entries_only_offer_existing_programs(client, entry):
    c = client
    await c.new_program("Первая")
    await c.send("/start")
    await train(c, entry)
    m, _ = await c.current()
    assert labels(m) == ["Первая · 0 упр.", "🔍 Поиск", "⬅️ Назад", "🏠 На главную"]
    await c.click("Поиск")
    await c.send("Несуществующее")
    m, _ = await c.current()
    assert "Найдено: 0" in m.text and labels(m) == [
        "🔍 Поиск",
        "⬅️ Назад",
        "🏠 На главную",
    ]
    await c.click("Назад")
    await c.click("Мои программы")
    await c.click("Создать")
    await c.send("Вторая")
    assert len(await rows(c.engine, program)) == 2


async def test_filtered_page_back_from_mode_and_restart_keeps_picker(client):
    c = client
    await c.new_program("Соседняя")
    owner = (await rows(c.engine, account))[0]
    async with c.engine.begin() as conn:
        repo = Repository(conn, owner["id"])
        for i in range(10):
            await repo.create(program, f"День {i}")
    await c.send("/train")
    await c.send("День")
    await c.click("→")
    before, _ = await c.current()
    assert "Страница 2" in before.text and "➕ Создать" not in labels(before)
    await c.click("День 9 · 0 упр.")
    await c.click("Начать тренировку")
    await c.restart()
    await c.click("Назад")
    assert "День 9" in (await c.current())[0].text
    await c.click("Назад")
    after, _ = await c.current()
    assert (after.text, labels(after)) == (before.text, labels(before))
    await c.click("На главную")
    await c.click("Мои программы")
    await c.click("Соседняя · 0 упр.")
    await c.click("Начать тренировку")
    await c.click("Назад")
    await c.click("Назад")
    assert "➕ Создать" in labels((await c.current())[0])


async def test_first_program_legacy_create_and_active_workout(client):
    c = client
    await c.send("/train")
    assert "Пока нет сохранённой программы" in (await c.current())[0].text
    await c.click("Мои программы")
    # Ранее выданная кнопка списка без признака входа.
    create = await c.button("Создать")
    await c.restart()
    await c.update(c.callback(*create))
    await c.send("Первая")
    await c.new_exercise("Упражнение")
    await c.add_save(("8",))
    await c.send("/train")
    await c.click("Первая · 1 упр.")
    await c.launch()
    identifier = (await rows(c.engine, workout))[0]["id"]
    for entry in ("inline", "/train", "Начать тренировку", "🏋️ Начать тренировку"):
        await c.send("/start")
        await train(c, entry)
        state = (await rows(c.engine, dialog))[0]["state"]
        assert (state["view"], state["step"], state["workout_id"]) == (
            "workout",
            "hub",
            str(identifier),
        )
    assert len(await rows(c.engine, workout)) == 1
