"""Приёмка W: выданные кнопки, общий Telegram-вход, PG17 и worker."""

import asyncio
import json
from pathlib import Path

import pytest
import sqlalchemy as sa

from gymbot.storage.schema import (
    account,
    event,
    outbox,
    plan_set,
    program,
    work_card,
    work_key,
    work_revision,
    work_set,
    work_slot,
    work_timer,
    work_transfer,
    workout,
    workout_queue,
)
from tests.integration.test_catalog import Client, rows

pytestmark = pytest.mark.asyncio


class WorkoutClient(Client):
    async def position(self, number, user=101):
        async with self.engine.connect() as c:
            panel = (
                (
                    await c.execute(
                        sa.select(work_card)
                        .join(work_slot, work_card.c.slot_id == work_slot.c.id)
                        .join(workout, work_slot.c.workout_id == workout.c.id)
                        .join(account, workout.c.owner_id == account.c.id)
                        .where(
                            account.c.telegram_user_id == user,
                            work_slot.c.position == number,
                        )
                        .order_by(workout.c.started_at.desc(), workout.c.id)
                        .limit(1)
                    )
                )
                .mappings()
                .one()
            )
        return self.transport.messages[(user, panel["message_id"])], panel["message_id"]

    async def position_button(self, number, label, user=101):
        message, identifier = await self.position(number, user)
        buttons = [b for row in message.keyboard["inline_keyboard"] for b in row]
        exact = [b for b in buttons if b["text"] == label]
        matches = exact or [b for b in buttons if b["text"].startswith(label)]
        assert len(matches) == 1, (label, buttons, message.text)
        return matches[0]["callback_data"], identifier

    async def press(self, number, label, user=101):
        token, identifier = await self.position_button(number, label, user)
        await self.update(self.callback(token, identifier, user))

    async def build(self, values=(("15", "15", "12", "10", "5"), ("15",), ("10",))):
        await self.new_program("Круговая")
        for i, items in enumerate(values):
            await self.new_exercise(chr(65 + i), "<b>Описание & текст</b>")
            for value in items:
                if value in ("15", "12", "10", "5"):
                    await self.click(value)
                else:
                    await self.click("Своё значение")
                    await self.send(value)
            await self.click("Сохранить")

    async def launch(self, mode="Все сразу"):
        await self.click("Начать тренировку")
        await self.click(mode)


async def test_circuit_fixture_independent_cards_next_and_replay(database):
    client = WorkoutClient(database)
    fixture = json.loads(
        Path("tests/fixtures/spec_v1_1.json").read_text(encoding="utf-8")
    )["circuit"]
    # Полный эталон через план и штатный запуск.
    values = tuple(tuple(s["plan"]) for s in fixture["slots"])
    await client.build(values)
    await client.launch()
    panels = await rows(database, work_card)
    assert len({p["message_id"] for p in panels}) == 3
    bkey = await client.position_button(2, "→ 1.")
    akey = await client.position_button(1, "→ 1.")
    update = client.callback(*akey)
    await client.update(update)
    assert await client.application.process_update(update) == "duplicate"
    await client.update(client.callback(*akey))
    await client.press(1, "→ 2.")
    # Ключ Б не меняется при двух зачётах А.
    await client.update(client.callback(*bkey))
    await client.press(3, "→ 1.")
    await client.press(1, "→ 3.")
    assert "→ 4. 10" in (await client.position(1))[0].text
    assert [
        s["status"]
        for s in sorted(await rows(database, work_set), key=lambda s: str(s["id"]))
    ].count("done") == 5
    w = (await rows(database, workout))[0]
    assert w["pending_count"] == 2 and w["status"] == "active"
    slots = sorted(await rows(database, work_slot), key=lambda s: s["position"])
    assert slots[0]["next_no"] == 4 and slots[1]["next_no"] == 2
    assert "<b>Описание & текст</b>" in (await client.position(1))[0].text
    reasons = [e["reason"] for e in await rows(database, event)]
    assert "duplicate" in reasons and "stale" in reasons
    # Восстановление меняет привязку, старый ключ не получает права на зачёт.
    old = await client.position_button(1, "→ 4.")
    await client.restart()
    await client.send("/resume")
    new = await client.position_button(1, "→ 4.")
    assert old[1] != new[1]
    await client.update(client.callback(*old))
    assert (await rows(database, workout))[0]["pending_count"] == 2
    await client.update(client.callback(*new))
    await client.press(1, "→ 5.")
    assert (await rows(database, workout))[0]["status"] == "completed"
    summaries = [
        j
        for j in await rows(database, outbox)
        if j["semantic_key"].startswith("summary:")
    ]
    assert len(summaries) == 1 and "Поздравляем!" in summaries[0]["text"]


async def test_sequential_defer_extra_queue_restart(database):
    c = WorkoutClient(database)
    await c.build((("15",), ("15", "12"), ("10",)))
    await c.launch("Поочерёдно")
    assert len(await rows(database, work_card)) == 1
    await c.press(1, "→ 1.")
    assert len(await rows(database, work_card)) == 2
    await c.click("+ Подход: 1.")
    await c.click("Повторить последнее")
    await c.press(2, "Ещё действия")
    await c.click("Отложить")
    await c.restart()
    await c.send("/resume")
    w = (await rows(database, workout))[0]
    slots = sorted(await rows(database, work_slot), key=lambda s: s["position"])
    assert w["current_slot_id"] == slots[0]["id"] and slots[1]["deferred"]
    assert [q["slot_id"] for q in await rows(database, workout_queue)] == [
        slots[2]["id"]
    ]
    await c.press(1, "→ 2.")
    await c.press(3, "→ 1.")
    assert (await rows(database, workout))[0]["status"] == "active"
    await c.click("Вернуться: 2.")
    assert "→ 1. 15" in (await c.position(2))[0].text
    await c.press(2, "→ 1.")
    await c.press(2, "→ 2.")
    assert (await rows(database, workout))[0]["status"] == "completed"
    assert [s["origin"] for s in await rows(database, work_set)].count("extra") == 1


async def test_fact_confirm_correction_undo_timer_and_skip(database):
    c = WorkoutClient(database)
    await c.build((("15(60кг)", "10", "5", "5"),))
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=90))
    await c.launch()
    await c.press(1, "Другой результат")
    await c.send("12(65кг)")
    token, mid = await c.button("Подтвердить")
    await c.update(c.callback(token, mid))
    item = sorted(await rows(database, work_set), key=lambda i: i["position"])[0]
    timer = (await rows(database, work_timer))[0]
    assert item["actual_raw"] == "12(65кг)" and item["plan_raw"] == "15(60кг)"
    assert item["reps"] == 12 and item["weight"] == 65
    assert timer["generation"] == 1 and timer["status"] == "pending"
    await c.update(c.callback(token, mid))
    assert (await rows(database, work_timer))[0] == timer
    await c.press(1, "Ещё действия")
    await c.click("Исправить значение")
    await c.click("1.")
    await c.send("11(65кг)")
    await c.click("Подтвердить")
    changed = sorted(await rows(database, work_set), key=lambda i: i["position"])[0]
    assert (
        changed["actual_raw"] == "11(65кг)"
        and changed["credited_at"] == item["credited_at"]
    )
    assert changed["credited_seq"] == item["credited_seq"]
    assert (await rows(database, work_timer))[0] == timer
    await c.press(1, "Ещё действия")
    await c.click("Снять отметку")
    assert (await rows(database, workout))[0]["pending_count"] == 4
    assert (await rows(database, work_timer))[0]["status"] == "cancelled"
    assert len(await rows(database, work_revision)) == 3
    await c.press(1, "→ 1.")
    await c.press(1, "Пропустить")
    assert "№2" in (await c.current())[0].text
    await c.click("Да, пропустить")
    assert "→ 3." in (await c.position(1))[0].text
    await c.press(1, "Ещё действия")
    await c.click("Пропустить упражнение")
    await c.click("Да, пропустить остаток")
    items = sorted(await rows(database, work_set), key=lambda i: i["position"])
    assert [i["status"] for i in items] == ["done", "skipped", "skipped", "skipped"]
    assert all(i["actual_raw"] is None and i["credited_at"] is None for i in items[1:])
    summary = next(
        j
        for j in await rows(database, outbox)
        if j["semantic_key"].startswith("summary:")
    )
    assert "с пропусками" in summary["text"] and "Поздравляем" not in summary["text"]


async def test_two_last_credits_concurrent_single_summary(database):
    c = WorkoutClient(database)
    await c.build((("15",), ("10",)))
    await c.launch()
    a = await c.position_button(1, "→ 1.")
    b = await c.position_button(2, "→ 1.")
    results = await asyncio.gather(
        c.application.process_update(c.callback(*a)),
        c.application.process_update(c.callback(*b)),
    )
    assert results == ["workout.credit", "workout.credit"]
    w = (await rows(database, workout))[0]
    assert w["pending_count"] == 0 and w["status"] == "completed"
    assert (
        len(
            [
                j
                for j in await rows(database, outbox)
                if j["semantic_key"] == f"summary:{w['id']}"
            ]
        )
        == 1
    )
    assert [s["status"] for s in await rows(database, work_set)] == ["done", "done"]
    events = [e for e in await rows(database, event) if e["workout_id"] == w["id"]]
    assert len({e["workout_seq"] for e in events}) == 3
    await c.flush()


@pytest.mark.parametrize("add_first", [True, False])
async def test_add_last_credit_race_commit_order(database, add_first):
    c = WorkoutClient(database)
    await c.build((("15",),))
    await c.launch()
    credit = await c.position_button(1, "→ 1.")
    await c.press(1, "+ Подход")
    add = await c.button("Повторить последнее")
    first, second = (add, credit) if add_first else (credit, add)
    # Барьер commit: обе команды уже получены со своими живыми ключами.
    first_payload, second_payload = c.callback(*first), c.callback(*second)
    await c.application.process_update(first_payload)
    await c.application.process_update(second_payload)
    w = (await rows(database, workout))[0]
    assert w["status"] == ("active" if add_first else "completed")
    assert w["pending_count"] == (2 if add_first else 0)
    assert len(await rows(database, work_set)) == (2 if add_first else 1)
    # При add-first первая версия кнопки становится старой: новая отметка законна.
    await c.flush()
    if add_first:
        await c.press(1, "→ 1.")
        await c.press(1, "→ 2.")
    assert (
        len(
            [
                j
                for j in await rows(database, outbox)
                if j["semantic_key"].startswith("summary:")
            ]
        )
        == 1
    )


async def test_interrupt_resume_repeat_snapshot_and_owner(database):
    c = WorkoutClient(database)
    await c.build((("15", "12"),))
    await c.launch("Поочерёдно")
    old = await c.position_button(1, "→ 1.")
    await c.send("/start", user=202)
    await c.update(c.callback(*old, user=202))
    assert (await rows(database, workout))[0]["pending_count"] == 2
    # Неверная привязка сообщения также ничего не меняет.
    await c.update(c.callback(old[0], old[1] + 1000))
    assert (await rows(database, workout))[0]["pending_count"] == 2
    await c.update(c.callback(*old))
    await c.send("/train")
    assert "Тренировка идёт" in (await c.current())[0].text
    await c.click("Прервать")
    await c.click("Нет, продолжить")
    assert (await rows(database, workout))[0]["status"] == "active"
    # Каталог меняется и логически удаляется, снимок остаётся прежним.
    async with database.begin() as conn:
        await conn.execute(
            program.update().values(
                name="Изменён", version=program.c.version + 1, deleted=True
            )
        )
        await conn.execute(plan_set.update().values(raw="99"))
    await c.restart()
    await c.send("/resume")
    assert "→ 2. 12" in (await c.position(1))[0].text
    await c.click("Прервать")
    await c.click("Да, прервать")
    w = (await rows(database, workout))[0]
    assert w["status"] == "interrupted" and w["program_name"] == "Круговая"
    summary = next(
        j
        for j in await rows(database, outbox)
        if j["semantic_key"].startswith("summary:")
    )
    assert "прервана" in summary["text"] and "Поздравляем" not in summary["text"]
    await c.send("/result")
    assert "12" in (await c.current())[0].text
    await c.send("/start")
    assert "Повторить:" not in str((await c.current())[0].keyboard)
    async with database.begin() as conn:
        await conn.execute(program.update().values(deleted=False))
    await c.send("/start")
    await c.click("Повторить:")
    assert "изменилась" in (await c.current())[0].text
    assert "99" in (await c.current())[0].text
    await c.click("Все сразу")
    works = sorted(await rows(database, workout), key=lambda w: w["started_at"])
    assert len(works) == 2 and works[-1]["status"] == "active"
    await c.update(c.callback(*old))
    assert (await rows(database, work_set))[-1]["status"] == "waiting"
    await c.send("/train")
    assert len(await rows(database, workout)) == 2


async def test_extra_exercise_existing_new_and_selective_transfer(database):
    c = WorkoutClient(database)
    await c.build((("15", "12"),))
    await c.launch()
    await c.press(1, "Другой результат")
    await c.send("10")
    await c.click("Подтвердить")
    await c.click("+ Упражнение")
    await c.click("№1.")
    await c.send("5 10")
    await c.click("Добавить упражнение")
    await c.click("+ Упражнение")
    await c.click("Создать новое")
    await c.send("Новое")
    await c.click("Пропустить")
    await c.send("30 сек")
    await c.click("Добавить упражнение")
    assert (await rows(database, workout))[0]["pending_count"] == 4
    assert len(await rows(database, plan_set)) == 2
    await c.press(1, "→ 2.")
    await c.press(2, "→ 1.")
    await c.press(2, "→ 2.")
    await c.press(3, "→ 1.")
    await c.click("Обновить программу")
    await c.click("□ 1.1. 15 → 10")
    await c.click("Применить выбранное")
    assert [
        p["raw"]
        for p in sorted(await rows(database, plan_set), key=lambda p: p["position"])
    ] == ["10", "12"]
    assert len(await rows(database, work_slot)) == 3
    assert len(await rows(database, work_transfer)) == 1
    assert (await rows(database, workout))[0]["program_version"] == 2
    await c.send("/start")
    await c.click("Повторить:")
    assert "изменилась" in (await c.current())[0].text
    await c.click("Все сразу")
    assert len(await rows(database, work_slot)) == 4


async def test_transfer_version_conflict_separate_copy(database):
    c = WorkoutClient(database)
    await c.build((("15",),))
    await c.launch()
    await c.press(1, "Другой результат")
    await c.send("12")
    await c.click("Подтвердить")
    async with database.begin() as conn:
        await conn.execute(
            program.update().values(version=program.c.version + 1, name="Новое имя")
        )
        await conn.execute(plan_set.update().values(raw="99"))
    await c.click("Обновить программу")
    await c.click("□ 1.1. 15 → 12")
    await c.click("Применить выбранное")
    assert "Версия программы изменилась" in (await c.current())[0].text
    await c.click("Сохранить отдельную программу")
    await c.send("Отдельная")
    assert len(await rows(database, program)) == 2
    assert sorted(p["raw"] for p in await rows(database, plan_set)) == ["12", "99"]
    assert (await rows(database, work_set))[0]["plan_raw"] == "15"
    assert (await rows(database, work_set))[0]["actual_raw"] == "12"


async def test_future_set_forged_target_and_page_do_not_move_cursor(database):
    c = WorkoutClient(database)
    await c.build((tuple("15" for _ in range(10)),))
    await c.launch()
    token, mid = await c.position_button(1, "→ 1.")
    items = sorted(await rows(database, work_set), key=lambda i: i["position"])
    async with database.begin() as conn:
        await conn.execute(
            work_key.update()
            .where(work_key.c.token == token)
            .values(payload={"set_id": str(items[2]["id"])})
        )
    await c.update(c.callback(token, mid))
    assert (await rows(database, work_slot))[0]["next_no"] == 1
    assert (await rows(database, workout))[0]["pending_count"] == 10
    await c.press(1, "→")
    assert "9. 15" in (await c.position(1))[0].text
    assert (await rows(database, work_slot))[0]["next_no"] == 1
    await c.press(1, "←")
    for i in range(1, 9):
        await c.press(1, f"→ {i}.")
    assert "→ 9. 15" in (await c.position(1))[0].text


@pytest.mark.parametrize("operation", ["skip", "skip_all", "undo"])
@pytest.mark.parametrize("source", [1, 2])
async def test_timer_survives_unrelated_skip_and_undo(database, operation, source):
    c = WorkoutClient(database)
    await c.build((("15", "12", "10"), ("15", "12", "10")))
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=90))
    await c.launch()
    other = 3 - source
    await c.press(other, "→ 1.")
    await c.press(source, "→ 1.")
    timer = (await rows(database, work_timer))[0]
    if operation == "skip":
        await c.press(other, "Пропустить")
        await c.click("Да, пропустить")
    else:
        await c.press(other, "Ещё действия")
        if operation == "undo":
            await c.click("Снять отметку")
        else:
            await c.click("Пропустить упражнение")
            await c.click("Да, пропустить остаток")
    assert (await rows(database, work_timer))[0] == timer
    await c.press(source, "Ещё действия")
    await c.click("Снять отметку")
    changed = (await rows(database, work_timer))[0]
    assert changed["generation"] == timer["generation"] + 1
    assert changed["source_set_id"] is None and changed["status"] == "cancelled"


async def test_real_aiogram_http_workout_restore_and_finish(database):
    from gymbot.telegram.poller import Poller
    from tests.integration.bot_api import bot_api

    async with bot_api() as (transport, api):
        c = WorkoutClient(database)
        c.transport = transport
        c.poller = Poller(c.application, transport)
        await c.build((("15", "12"), ("10",)))
        await c.launch()
        original = [p["message_id"] for p in await rows(database, work_card)]
        a = (await c.position(1))[0]
        assert a.entities == [{"type": "italic", "offset": 0, "length": 1}]
        assert "<b>Описание & текст</b>" in a.text
        akey = await c.position_button(1, "→ 1.")
        bkey = await c.position_button(2, "→ 1.")
        first = c.callback(*akey)
        transport.updates.extend([first, first, c.callback(*bkey)])
        assert await c.poller.run_once() == 3
        await c.poller.acks.drain()
        await c.flush()
        assert api.answers.count(first["callback_query"]["id"]) == 2
        assert (await rows(database, workout))[0]["pending_count"] == 1
        await c.restart()
        await c.send("/resume")
        panels = await rows(database, work_card)
        assert any(p["message_id"] not in original for p in panels)
        await c.press(1, "→ 2.")
        assert (await rows(database, workout))[0]["status"] == "completed"
        assert (
            len(
                [
                    j
                    for j in await rows(database, outbox)
                    if j["semantic_key"].startswith("summary:")
                ]
            )
            == 1
        )
        assert (
            "editMessageText" in api.methods and api.methods.count("sendMessage") >= 5
        )


async def test_migration_p_data_keys_draft_and_pending_delivery_survive(database):
    from alembic import command

    from gymbot.storage.migrate import alembic_config, upgrade
    from gymbot.storage.schema import (
        action_key,
        card,
        dialog,
        draft_session,
        exercise,
        plan_slot,
    )

    c = WorkoutClient(database)
    await c.build((("15", "12"),))
    await c.click("1. A")
    await c.click("Редактировать подходы")
    await c.click("15")
    tables = (
        account,
        program,
        exercise,
        plan_slot,
        plan_set,
        card,
        dialog,
        draft_session,
        action_key,
    )
    before = {t.name: await rows(database, t) for t in tables}
    original_event = (await rows(database, event))[0]
    async with database.begin() as conn:
        await conn.execute(
            outbox.insert().values(
                event_id=original_event["id"],
                semantic_key="legacy-p-pending",
                bot_id=999,
                chat_id=101,
                text="Отложенное сообщение P",
                available_at=c.clock.now(),
                delivery_epoch=1,
            )
        )
    async with database.begin() as conn:
        await conn.run_sync(
            lambda sync: command.downgrade(alembic_config(sync), "0002_catalog")
        )
    await upgrade(database)
    await upgrade(database)
    for t in tables:
        assert await rows(database, t) == before[t.name]
    await c.flush()
    assert any(sent.text == "Отложенное сообщение P" for sent in c.transport.sent)
    await c.click("Сохранить")
    await c.click("Назад")
    await c.launch()
    assert (await rows(database, workout))[0]["pending_count"] == 3


async def test_true_concurrent_add_and_finish_preserve_aggregate(database):
    c = WorkoutClient(database)
    await c.build((("15",),))
    await c.launch()
    credit = await c.position_button(1, "→ 1.")
    await c.press(1, "+ Подход")
    add = await c.button("Повторить последнее")
    await asyncio.gather(
        c.application.process_update(c.callback(*credit)),
        c.application.process_update(c.callback(*add)),
    )
    w = (await rows(database, workout))[0]
    items = await rows(database, work_set)
    assert w["pending_count"] == sum(s["status"] == "waiting" for s in items)
    assert (w["status"] == "completed", len(items)) in ((True, 1), (False, 2))
    assert len(
        [
            j
            for j in await rows(database, outbox)
            if j["semantic_key"].startswith("summary:")
        ]
    ) == (w["status"] == "completed")


async def test_repeat_same_mode_clean_state_and_single_active_constraint(database):
    from sqlalchemy.exc import IntegrityError

    c = WorkoutClient(database)
    await c.build((("15",),))
    await c.launch("Поочерёдно")
    await c.press(1, "→ 1.")
    first = (await rows(database, workout))[0]
    await c.send("/start")
    await c.click("Повторить:")
    works = await rows(database, workout)
    second = next(w for w in works if w["status"] == "active")
    assert second["mode"] == "sequential" and second["pending_count"] == 1
    assert second["id"] != first["id"]
    async with database.begin() as conn:
        with pytest.raises(IntegrityError):
            async with conn.begin_nested():
                await conn.execute(
                    workout.insert().values(
                        **dict(second, id=__import__("uuid").uuid4())
                    )
                )
        item = next(
            i for i in await rows(database, work_set) if i["status"] == "waiting"
        )
        with pytest.raises(IntegrityError):
            async with conn.begin_nested():
                await conn.execute(
                    work_set.update()
                    .where(work_set.c.id == item["id"])
                    .values(status="done")
                )


async def test_two_owners_active_isolation_and_cross_owner_fk(database):
    from sqlalchemy.exc import IntegrityError

    c = WorkoutClient(database)
    await c.build((("15", "12"),))
    await c.launch()
    foreign = await c.position_button(1, "→ 1.")
    await c.send("/start", 202)
    for kind, value in [
        ("click", "Мои программы"),
        ("click", "Создать"),
        ("send", "Второй"),
        ("click", "Добавить упражнение"),
        ("click", "Создать новое"),
        ("send", "Упражнение Б"),
        ("click", "Пропустить"),
        ("click", "10"),
        ("click", "Сохранить"),
        ("click", "Начать тренировку"),
        ("click", "Все сразу"),
    ]:
        await (c.click(value, 202) if kind == "click" else c.send(value, 202))
    before = await rows(database, workout)
    await c.update(c.callback(*foreign, user=202))
    assert await rows(database, workout) == before
    await c.press(1, "→ 1.", 202)
    owners = {a["telegram_user_id"]: a["id"] for a in await rows(database, account)}
    works = {w["owner_id"]: w for w in await rows(database, workout)}
    assert works[owners[101]]["pending_count"] == 2
    assert works[owners[202]]["pending_count"] == 0
    slot = next(
        s for s in await rows(database, work_slot) if s["owner_id"] == owners[101]
    )
    async with database.begin() as conn:
        with pytest.raises(IntegrityError):
            async with conn.begin_nested():
                await conn.execute(
                    work_slot.update()
                    .where(work_slot.c.id == slot["id"])
                    .values(owner_id=owners[202])
                )


async def test_cancel_invalid_fact_stale_confirmation_and_empty_mode(database):
    c = WorkoutClient(database)
    await c.new_program()
    await c.launch()
    assert await rows(database, workout) == []
    assert "Добавьте" in (await c.current())[0].text
    await c.click("Назад")
    await c.new_exercise("А")
    await c.add_save(("15", "12"))
    await c.launch()
    await c.press(1, "Другой результат")
    await c.send(" ")
    assert (await rows(database, workout))[0]["pending_count"] == 2
    await c.click("Назад")
    assert (await rows(database, work_timer))[0]["generation"] == 0
    credit = await c.position_button(1, "→ 1.")
    await c.press(1, "Другой результат")
    await c.send("10")
    confirm = await c.button("Подтвердить")
    await c.update(c.callback(*credit))
    await c.update(c.callback(*confirm))
    items = sorted(await rows(database, work_set), key=lambda i: i["position"])
    assert items[0]["actual_raw"] == "15" and items[1]["status"] == "waiting"


@pytest.mark.parametrize("conflict", [False, True])
async def test_selected_addition_exclusion_and_copy_keep_snapshot(database, conflict):
    from gymbot.storage.schema import plan_slot

    c = WorkoutClient(database)
    await c.build((("15", "12", "10"),))
    await c.launch()
    await c.press(1, "+ Подход")
    await c.click("Своё значение")
    await c.send("5")
    await c.press(1, "→ 1.")
    await c.press(1, "Пропустить")
    await c.click("Да, пропустить")
    await c.press(1, "→ 3.")
    await c.press(1, "→ 4.")
    before_sets = await rows(database, work_set)
    before_slots = await rows(database, work_slot)
    if conflict:
        async with database.begin() as conn:
            await conn.execute(program.update().values(version=program.c.version + 1))
    await c.click("Обновить программу")
    await c.click("□ 1.2. Исключить: 12")
    await c.click("□ 1.4. Добавить: 5")
    await c.click("Применить выбранное")
    if conflict:
        await c.click("Сохранить отдельную программу")
        await c.send("С выбором")
    target = (await rows(database, work_transfer))[0]["program_id"]
    async with database.connect() as conn:
        values = (
            (
                await conn.execute(
                    sa.select(plan_set.c.raw)
                    .join(plan_slot, plan_set.c.slot_id == plan_slot.c.id)
                    .where(plan_slot.c.program_id == target)
                    .order_by(plan_slot.c.position, plan_set.c.position)
                )
            )
            .scalars()
            .all()
        )
    assert values == ["15", "10", "5"]
    assert await rows(database, work_set) == before_sets
    assert await rows(database, work_slot) == before_slots


@pytest.mark.parametrize("source_rest", [None, 0, 45])
@pytest.mark.parametrize("conflict", [False, True])
async def test_selected_copy_preserves_rest_semantics_and_resolved_snapshot(
    database, source_rest, conflict
):
    from gymbot.storage.schema import plan_slot

    c = WorkoutClient(database)
    await c.build((("15",),))
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=90))
        await conn.execute(plan_slot.update().values(rest=source_rest))
    original = (await rows(database, plan_slot))[0]
    await c.launch()
    snapshot = (await rows(database, work_slot))[0]
    assert snapshot["source_rest"] == source_rest
    assert snapshot["rest"] == (90 if source_rest is None else source_rest)
    await c.press(1, "Другой результат")
    await c.send("12")
    await c.click("Подтвердить")
    finished_snapshot = (await rows(database, work_slot))[0]
    if conflict:
        async with database.begin() as conn:
            await conn.execute(program.update().values(version=program.c.version + 1))
    await c.click("Обновить программу")
    await c.click("□ 1.1. 15 → 12")
    await c.click("Применить выбранное")
    if conflict:
        await c.click("Сохранить отдельную программу")
        await c.send("Копия настройки")
    target = (await rows(database, work_transfer))[0]["program_id"]
    slots = await rows(database, plan_slot)
    copied = next(s for s in slots if s["program_id"] == target)
    assert copied["rest"] == source_rest
    assert (
        copied["exercise_id"] == original["exercise_id"]
        and copied["position"] == original["position"]
    )
    assert (await rows(database, work_slot))[0] == finished_snapshot
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=120))
    await c.click("Открыть программу")
    await c.launch()
    latest = next(
        s for s in await rows(database, work_slot) if s["id"] != snapshot["id"]
    )
    assert latest["rest"] == (120 if source_rest is None else source_rest)
    assert (await rows(database, work_slot))[0]["rest"] == snapshot["rest"]


@pytest.mark.parametrize(
    "text", ["Мои программы", "Мои упражнения", "Настройки", "Лишний текст"]
)
async def test_mode_text_and_menu_do_not_poison_poller_offset(database, text):
    from gymbot.__main__ import synthetic_update
    from gymbot.storage.schema import poll_cursor, processed_update

    c = WorkoutClient(database)
    await c.build((("15",),))
    await c.click("Начать тренировку")
    first_id = next(c.updates)
    second_id = next(c.updates)
    first = synthetic_update(first_id, 101, text)
    second = synthetic_update(second_id, 101, "/start")
    # Два последовательных update: каждый фиксируется, второй не заблокирован первым.
    c.transport.updates.append(first)
    assert await c.poller.run_once() == 1
    assert await c.application.offset() == first_id + 1
    c.transport.updates.append(second)
    assert await c.poller.run_once() == 1
    assert await c.application.offset() == second_id + 1
    assert (await rows(database, poll_cursor))[0]["next_offset"] == second_id + 1
    assert (
        len(
            [
                p
                for p in await rows(database, processed_update)
                if p["update_id"] in (first_id, second_id)
            ]
        )
        == 2
    )
    assert await rows(database, workout) == []
    await c.flush()
    assert "Главное меню" in (await c.current())[0].text
    await c.poller.acks.drain()


@pytest.mark.parametrize(
    "step", ["hub", "fact_confirm", "extra_preview", "finished", "transfer", "conflict"]
)
async def test_readonly_workout_steps_ignore_extra_text_and_accept_menu(database, step):
    from gymbot.__main__ import synthetic_update
    from gymbot.storage.schema import dialog

    c = WorkoutClient(database)
    await c.build((("15", "12"),))
    await c.launch()
    w = (await rows(database, workout))[0]
    # Достижимые read-only шаги с заполненным контекстом; общий ввод не имеет права
    # обращаться к полям шага ввода. Проверяем offset и навигацию отдельно.
    slot = (await rows(database, work_slot))[0]
    item = sorted(await rows(database, work_set), key=lambda row: row["position"])[0]
    state = {
        "view": "workout",
        "step": step,
        "workout_id": str(w["id"]),
        "slot_id": str(slot["id"]),
        "expected_slot": slot["version"],
        "set_id": str(item["id"]),
        "number": 1,
        "old": "15",
        "value": "12",
        "correction": False,
        "exercise_id": str(slot["exercise_id"]),
        "values": ["15"],
        "selected": [],
    }
    async with database.begin() as conn:
        await conn.execute(dialog.update().values(state=state))
    await c.send("Лишний текст")
    assert (await rows(database, workout))[0]["pending_count"] == 2
    await c.send("Мои программы")
    assert (await rows(database, dialog))[0]["state"]["view"] == "programs"
    next_id = next(c.updates)
    assert (
        await c.application.process_update(synthetic_update(next_id, 101, "/start"))
        == "start"
    )


async def test_callback_target_context_survives_other_slot_input(database):
    c = WorkoutClient(database)
    await c.build((("15", "12"), ("10",)))
    await c.launch()
    b = await c.position_button(2, "→ 1.")
    await c.press(1, "Другой результат")
    update = c.callback(*b)
    await c.update(update)
    slots = {s["position"]: s for s in await rows(database, work_slot)}
    items = {
        s["slot_id"]: s for s in await rows(database, work_set) if s["status"] == "done"
    }
    journal = next(
        e
        for e in await rows(database, event)
        if e["update_id"] == update["update_id"] and e["source"] == "telegram"
    )
    assert journal["context"]["slot_id"] == str(slots[2]["id"])
    assert journal["context"]["set_id"] == str(items[slots[2]["id"]]["id"])
    assert journal["context"]["from_slot_id"] == str(slots[1]["id"])
    assert journal["context"]["from_step"] == "fact_input"
    assert journal["context"]["to_step"] == "hub"


async def test_sequential_future_addition_waits_for_its_queue_turn(database):
    c = WorkoutClient(database)
    await c.build((("15",), ("10",)))
    await c.launch("Поочерёдно")
    await c.click("+ Подход: 2.")
    await c.click("Повторить последнее")
    assert len(await rows(database, work_card)) == 1
    assert (await rows(database, workout))[0]["pending_count"] == 3
    await c.press(1, "→ 1.")
    assert len(await rows(database, work_card)) == 2
    assert "→ 1. 10" in (await c.position(2))[0].text
    assert "2. 10 — Дополнительный" in (await c.position(2))[0].text
    await c.press(2, "→ 1.")
    await c.press(2, "→ 2.")
    assert (await rows(database, workout))[0]["status"] == "completed"


async def test_last_remaining_hint_hub_preserves_other_card_key(database):
    c = WorkoutClient(database)
    await c.build((("15",), ("10",)))
    await c.launch()
    a = await c.position_button(1, "→ 1.")
    version = next(
        s["version"] for s in await rows(database, work_slot) if s["position"] == 1
    )
    await c.press(2, "→ 1.")
    assert (
        "Хотите добавить ещё? Нажмите + до последней отметки"
        in (await c.current())[0].text
    )
    assert await c.position_button(1, "→ 1.") == a
    assert (
        next(
            s["version"] for s in await rows(database, work_slot) if s["position"] == 1
        )
        == version
    )
    await c.update(c.callback(*a))
    assert (await rows(database, workout))[0]["status"] == "completed"


async def test_long_description_full_text_russian_status_and_closed_card_pages(
    database,
):
    from gymbot.storage.schema import exercise
    from gymbot.telegram.text_pages import units

    c = WorkoutClient(database)
    # 600 допустимых графем при большом числе code points; полный текст требует
    # нескольких Telegram-страниц, границы измеряются в UTF-16.
    description = "Д" + ("а" + "\u0301" * 12) * 599
    await c.build((tuple("15" for _ in range(9)),))
    async with database.begin() as conn:
        await conn.execute(exercise.update().values(description=description))
    await c.launch()
    await c.press(1, "Весь текст")
    chunks = [(await c.current())[0].text]
    while True:
        screen, mid = await c.current()
        forward = [
            b
            for row in screen.keyboard["inline_keyboard"]
            for b in row
            if b["text"] == "Текст →"
        ]
        if not forward:
            break
        await c.update(c.callback(forward[0]["callback_data"], mid))
        chunks.append((await c.current())[0].text)
    assert description in "".join(chunks)
    assert "Ожидает" in "".join(chunks) and "(waiting)" not in "".join(chunks)
    assert all(units(s.text) <= 4096 for s in c.transport.sent)
    await c.click("Назад")
    for i in range(1, 10):
        await c.press(1, f"→ {i}.")
    assert (await rows(database, workout))[0]["status"] == "completed"
    facts = await rows(database, work_set)
    await c.press(1, "←")
    assert any(
        b["text"] == "✓ 1. 15"
        for row in (await c.position(1))[0].keyboard["inline_keyboard"]
        for b in row
    )
    assert await rows(database, work_set) == facts
    await c.press(1, "Весь текст")
    chunks = [(await c.current())[0].text]
    while True:
        screen, mid = await c.current()
        forward = [
            b
            for row in screen.keyboard["inline_keyboard"]
            for b in row
            if b["text"] == "Текст →"
        ]
        if not forward:
            break
        await c.update(c.callback(forward[0]["callback_data"], mid))
        chunks.append((await c.current())[0].text)
    assert description in "".join(chunks)
    assert "Выполнен" in "".join(chunks) and "(done)" not in "".join(chunks)
    assert await rows(database, work_set) == facts
    assert all(units(s.text) <= 4096 for s in c.transport.sent)


async def test_transfer_exclusion_preserves_open_draft_and_its_editor(database):
    from gymbot.storage.schema import draft_session, plan_slot

    c = WorkoutClient(database)
    await c.build((("15",), ("10",)))
    await c.launch()
    await c.send("/start")
    await c.click("Мои программы")
    await c.click("№1.")
    await c.click("1. A")
    await c.click("Редактировать подходы")
    await c.click("12")
    draft = next(
        d for d in await rows(database, draft_session) if d["status"] == "active"
    )
    source_slots = await rows(database, plan_slot)
    await c.press(1, "Пропустить")
    await c.click("Да, пропустить")
    await c.press(2, "→ 1.")
    await c.click("Обновить программу")
    await c.click("□ 1.1. Исключить")
    await c.click("Применить выбранное")
    assert "черновик" in (await c.current())[0].text
    assert (
        next(d for d in await rows(database, draft_session) if d["id"] == draft["id"])
        == draft
    )
    await c.click("Сохранить отдельную программу")
    await c.send("Без А")
    after_slots = await rows(database, plan_slot)
    assert all(s in after_slots for s in source_slots)
    await c.send("/start")
    await c.click("Продолжить черновик")
    assert "1. 15\n2. 12" in (await c.current())[0].text
    await c.click("Сохранить")
    assert (
        next(d for d in await rows(database, draft_session) if d["id"] == draft["id"])[
            "status"
        ]
        == "closed"
    )
    values = sorted(
        [p for p in await rows(database, plan_set) if p["slot_id"] == draft["slot_id"]],
        key=lambda p: p["position"],
    )
    assert [p["raw"] for p in values] == ["15", "12"]


@pytest.mark.parametrize(
    "property", ["rest", "description", "exercise_name", "program_name"]
)
async def test_repeat_preview_distinguishes_single_property_change(database, property):
    from gymbot.storage.schema import exercise, plan_slot

    c = WorkoutClient(database)
    await c.build((("15",),))
    await c.launch()
    await c.press(1, "→ 1.")
    async with database.begin() as conn:
        if property == "rest":
            await conn.execute(plan_slot.update().values(rest=90))
        elif property == "description":
            await conn.execute(exercise.update().values(description="Другое описание"))
        elif property == "exercise_name":
            await conn.execute(
                exercise.update().values(name="Новое название упражнения")
            )
        else:
            await conn.execute(program.update().values(name="Новое имя программы"))
        await conn.execute(program.update().values(version=program.c.version + 1))
    await c.send("/start")
    await c.click("Повторить:")
    text = (await c.current())[0].text
    before, after = text.split("Сейчас:")
    if property == "rest":
        assert "По умолчанию (0 с)" in before and "Отдых: 90 с" in after
    elif property == "description":
        assert "<b>Описание & текст</b>" in before and "Другое описание" in after
    elif property == "exercise_name":
        assert "1. A:" in before and "Новое название упражнения" in after
    else:
        assert "Программа: Круговая" in before and "Новое имя программы" in text
    assert await c.application.offset() is not None


@pytest.mark.parametrize("caption", ["Продолжить", "Начать тренировку"])
@pytest.mark.parametrize("active", [False, True])
async def test_free_text_captions_in_catalogue_and_workout_input(
    database, caption, active
):
    c = WorkoutClient(database)
    if active:
        await c.build((("15", "12"),))
        await c.launch()
    await c.new_program(caption)
    assert any(p["name"] == caption for p in await rows(database, program))
    await c.new_exercise(caption)
    await c.add_save(("15", "12"))
    assert (await c.current())[0].text.startswith("№")
    if caption == "Продолжить":
        from gymbot.storage.schema import dialog

        await c.send("/start")
        await c.click("Мои программы")
        await c.send(caption)
        assert (await rows(database, dialog))[0]["state"]["query"] == caption
        await c.click("№2." if active else "№1.")
    if not active:
        await c.launch()
    await c.press(1, "Другой результат")
    await c.send(caption)
    assert caption in (await c.current())[0].text
    await c.click("Подтвердить")
    assert any(i["actual_raw"] == caption for i in await rows(database, work_set))
    assert (
        len([w for w in await rows(database, workout) if w["status"] == "active"]) == 1
    )


@pytest.mark.parametrize("entry", ["inline", "reply", "command"])
async def test_train_entries_open_same_active_hub(database, entry):
    from gymbot.storage.schema import dialog

    c = WorkoutClient(database)
    await c.build((("15", "12"),))
    await c.launch()
    identifier = (await rows(database, workout))[0]["id"]
    await c.send("/start")
    if entry == "inline":
        await c.click("Начать тренировку")
    else:
        await c.send("/train" if entry == "command" else "Начать тренировку")
    state = (await rows(database, dialog))[0]["state"]
    assert (state["view"], state["step"], state["workout_id"]) == (
        "workout",
        "hub",
        str(identifier),
    )
    await c.button("Прервать")
    await c.button("Восстановить карточки")
    assert len(await rows(database, workout)) == 1
