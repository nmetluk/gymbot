"""Состав программы показывает сохранённые значения конкретных позиций."""

from uuid import uuid4

import pytest
import sqlalchemy as sa

from gymbot.catalog.repository import Repository
from gymbot.storage.schema import exercise, plan_set, plan_slot, program
from gymbot.telegram import views_plans
from gymbot.telegram.text_pages import caption, units
from tests.integration.test_home_navigation import client as client
from tests.integration.test_home_navigation import labels
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


async def seed(c, sequences):
    await c.new_program("Состав")
    plan = (await rows(c.engine, program))[0]
    async with c.engine.begin() as conn:
        repo = Repository(conn, plan["owner_id"])
        entry = await repo.create(exercise, "Жим (№7)")
        for n, values in enumerate(sequences, 1):
            slot = uuid4()
            await conn.execute(
                plan_slot.insert().values(
                    id=slot,
                    owner_id=plan["owner_id"],
                    program_id=plan["id"],
                    exercise_id=entry["id"],
                    position=n,
                )
            )
            if values:
                await conn.execute(
                    plan_set.insert(),
                    [
                        dict(
                            id=uuid4(),
                            owner_id=plan["owner_id"],
                            slot_id=slot,
                            position=i,
                            raw=value,
                        )
                        for i, value in reversed(list(enumerate(values, 1)))
                    ],
                )
    await c.send("Мои программы")
    await c.click("Состав ·")
    return plan


async def test_same_exercise_separate_sets_changed_after_save(client):
    c = client
    await seed(
        c, [[], ["30 сек"], ["10", "8", "5"], ["15", "15", "10 кг", "до отказа"]]
    )
    expected = [
        "1. Жим (№7) (0 подходов)",
        "2. Жим (№7) (1 подход: 30 сек)",
        "3. Жим (№7) (3 подхода: 10, 8, 5)",
        "4. Жим (№7) (4 подхода: 15, 15, 10 кг, до отказа)",
    ]
    message, _ = await c.current()
    assert message.text.splitlines()[2:] == labels(message)[:4] == expected
    await c.click(expected[2])
    await c.click("Редактировать подходы")
    await c.send("6 кг")
    await c.click("Сохранить")
    await c.click("Назад")
    message, _ = await c.current()
    expected[2] = "3. Жим (№7) (4 подхода: 10, 8, 5, 6 кг)"
    assert message.text.splitlines()[2:] == labels(message)[:4] == expected


async def test_long_summary_is_available_across_text_pages_and_button_opens_slot(
    client,
):
    c = client
    values = [str(i) + "🏋️" * 36 for i in range(50)]
    await seed(c, [values])
    expected = "1. Жим (№7) (50 подходов: " + ", ".join(values) + ")"
    chunks = []
    while True:
        m, _ = await c.current()
        assert units(m.text) <= 4096
        chunks.append(m.text.split("\nТекст: ")[0])
        assert caption(expected) == labels(m)[0]
        if "Текст →" not in labels(m):
            break
        await c.click("Текст →")
    assert len(chunks) > 1 and "".join(chunks).endswith(expected)
    assert caption(expected).endswith("…")
    await c.click(caption(expected))
    assert "Упражнение №1: Жим (№7)" in (await c.current())[0].text


async def test_page_batches_sets_and_old_numbered_callback_survives_restart(
    client, monkeypatch
):
    c = client
    plan = await seed(c, [["10"] for _ in range(8)] + [["11"] * 11])
    statements = []

    def observe(conn, cursor, statement, params, context, many):
        if "FROM plan_set" in statement:
            statements.append(statement)

    sa.event.listen(c.engine.sync_engine, "before_cursor_execute", observe)
    try:
        async with c.engine.begin() as conn:
            repo = Repository(conn, plan["owner_id"])
            page, total, number = await repo.page_slots(plan["id"], 0)
    finally:
        sa.event.remove(c.engine.sync_engine, "before_cursor_execute", observe)
    assert len(statements) == 1
    assert (total, number) == (9, 0)
    assert [row["set_values"] for row in page] == [["10"]] * 8

    with monkeypatch.context() as patch:
        patch.setattr(
            views_plans,
            "slot_label",
            lambda slot: f"{slot['position']}. {slot['name']} (№1)",
        )
        await c.click("→")
        old = await c.button("9. Жим (№7) (№1)")
    await c.restart()
    await c.update(c.callback(*old))
    assert "Упражнение №9: Жим (№7)" in (await c.current())[0].text
    await c.update(c.callback(*old))
    await c.click("Назад")
    expected = "9. Жим (№7) (11 подходов: " + ", ".join(["11"] * 11) + ")"
    m, _ = await c.current()
    assert m.text.splitlines()[-1] == labels(m)[0] == expected
