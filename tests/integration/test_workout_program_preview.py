"""Предпросмотр запуска сохраняет состав, черновик и контекст выбора."""

import pytest

from gymbot.storage.schema import draft_session, program, workout
from gymbot.telegram import views_plans
from tests.integration.test_home_navigation import client as client
from tests.integration.test_home_navigation import labels
from tests.integration.test_program_set_summary import seed
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio

CONTROLS = ["🏋️ Начать тренировку", "⬅️ Назад", "🏠 На главную"]


async def test_preview_reads_saved_sets_and_preserves_draft(client):
    c = client
    await seed(c, [["15", "15"], ["8 кг"]])
    await c.click("1. Жим")
    await c.click("Редактировать подходы")
    await c.send("9")
    drafts = await rows(c.engine, draft_session)
    await c.send("/train")
    await c.click("Состав ·")
    message, mid = await c.current()
    assert message.text.splitlines() == [
        "Состав",
        "Упражнений: 2",
        "1. Жим (№7) (2 подхода: 15, 15)",
        "2. Жим (№7) (1 подход: 8 кг)",
    ]
    assert labels(message) == CONTROLS
    assert await rows(c.engine, draft_session) == drafts
    await c.click("На главную")
    await c.click("Мои программы")
    await c.click("Состав ·")
    await c.click("Продолжить черновик")
    editor, current_mid = await c.current()
    assert "9" in editor.text and current_mid == mid


async def test_changed_program_keeps_filtered_preview_page(client):
    c = client
    plan = await seed(c, [["5"]] * 9)
    await c.send("/train")
    await c.send("остав")
    await c.click("Состав ·")
    await c.click("→")
    preview, _ = await c.current()
    assert labels(preview) == ["←", *CONTROLS]
    await c.click("Начать тренировку")
    async with c.engine.begin() as conn:
        await conn.execute(
            program.update()
            .where(program.c.id == plan["id"])
            .values(version=program.c.version + 1)
        )
    await c.click("Все сразу")
    assert not await rows(c.engine, workout)
    await c.restart()
    await c.click("Назад")
    refreshed, _ = await c.current()
    assert (refreshed.text, labels(refreshed)) == (preview.text, labels(preview))
    await c.click("Назад")
    picker, _ = await c.current()
    assert "остав" in picker.text and "➕ Создать" not in labels(picker)


@pytest.mark.parametrize(
    "old_choice", ["Добавить упражнение", "1. Жим", "Удалить программу"]
)
async def test_old_edit_buttons_refresh_preview(client, monkeypatch, old_choice):
    c = client
    await seed(c, [["10"]])
    await c.send("/train")
    with monkeypatch.context() as old:
        old.setattr(views_plans, "is_training_preview", lambda state: False)
        await c.click("Состав ·")
        key = await c.button(old_choice)
    await c.restart()
    await c.update(c.callback(*key))
    preview, _ = await c.current()
    assert labels(preview) == CONTROLS
    assert "1. Жим (№7) (1 подход: 10)" in preview.text
    assert len(await rows(c.engine, program)) == 1
