"""Приёмка P через Telegram Update и реально выданные адаптером ключи кнопок."""

import asyncio
from datetime import UTC, datetime, timedelta
from itertools import count

import pytest
import sqlalchemy as sa

from gymbot.__main__ import synthetic_update
from gymbot.application import Application
from gymbot.delivery.worker import Worker
from gymbot.storage.schema import (
    account,
    card,
    dialog,
    draft_session,
    exercise,
    plan_set,
    plan_slot,
    program,
)
from gymbot.telegram.poller import Poller
from gymbot.telegram.transport import MemoryTransport

pytestmark = pytest.mark.asyncio


class Clock:
    def __init__(self):
        self.value = datetime(2026, 12, 13, 9, tzinfo=UTC)

    def now(self):
        return self.value

    def advance(self):
        self.value += timedelta(seconds=2)


async def rows(engine, table):
    async with engine.connect() as connection:
        return (await connection.execute(sa.select(table))).mappings().all()


class Client:
    def __init__(self, engine):
        self.engine, self.clock = engine, Clock()
        self.application = Application(engine, 999, self.clock)
        self.transport = MemoryTransport()
        self.poller = Poller(self.application, self.transport)
        self.updates = count(1001)

    async def restart(self):
        await self.engine.dispose()
        self.application = Application(self.engine, 999, self.clock)
        self.poller = Poller(self.application, self.transport)

    async def flush(self):
        worker = Worker(self.engine, 999, self.transport, self.clock)
        for _ in range(1000):
            self.clock.advance()
            if not await worker.run_once():
                return
        raise AssertionError("Outbox did not drain")

    async def update(self, payload):
        self.transport.updates.append(payload)
        assert await self.poller.run_once() == 1
        await self.poller.acks.drain()
        await self.flush()

    async def send(self, text, user=101):
        await self.update(synthetic_update(next(self.updates), user, text))

    async def current(self, user=101):
        async with self.engine.connect() as connection:
            row = (
                (
                    await connection.execute(
                        sa.select(card)
                        .join(account, card.c.owner_id == account.c.id)
                        .where(account.c.telegram_user_id == user)
                    )
                )
                .mappings()
                .one()
            )
        return self.transport.messages[(user, row["message_id"])], row["message_id"]

    async def button(self, label, user=101):
        message, identifier = await self.current(user)
        buttons = [
            button for row in message.keyboard["inline_keyboard"] for button in row
        ]
        exact = [button for button in buttons if button["text"] == label]
        matches = exact or [
            button for button in buttons if button["text"].startswith(label)
        ]
        assert len(matches) == 1, (
            label,
            [button["text"] for button in buttons],
            message.text,
        )
        return matches[0]["callback_data"], identifier

    def callback(self, token, message_id, user=101, update_id=None):
        identifier = update_id or next(self.updates)
        return {
            "update_id": identifier,
            "callback_query": {
                "id": f"synthetic_callback_{identifier}",
                "from": {"id": user, "is_bot": False, "first_name": "Синтетика"},
                "chat_instance": "synthetic",
                "data": token,
                "message": {
                    "message_id": message_id,
                    "date": 1800000000,
                    "from": {"id": 999, "is_bot": True, "first_name": "Gymbot"},
                    "chat": {"id": user, "type": "private"},
                    "text": "Карточка",
                },
            },
        }

    async def click(self, label, user=101):
        token, identifier = await self.button(label, user)
        await self.update(self.callback(token, identifier, user))

    async def new_program(self, name="Первая программа"):
        await self.send("/start")
        await self.click("Мои программы")
        await self.click("Создать")
        await self.send(name)

    async def new_exercise(self, name="Отжимания", description=None):
        await self.click("Добавить упражнение")
        await self.click("Создать новое")
        await self.send(name)
        if description is None:
            await self.click("Пропустить")
        else:
            await self.send(description)

    async def add_save(self, values=("15", "15", "12", "10", "5")):
        for value in values:
            await self.click(value)
        await self.click("Сохранить")


async def test_acceptance_01_04_buttons_save_restart(database):
    client = Client(database)
    await client.new_program()
    await client.new_exercise(description="Отжимания от пола на ладонях на ширине плеч")
    empty_screen, _ = await client.current()
    repeat = [
        button
        for row in empty_screen.keyboard["inline_keyboard"]
        for button in row
        if button["text"] == "Повторить"
    ][0]
    assert repeat["disabled"] == {} and "callback_data" not in repeat
    await client.add_save()
    plans, slots, sets = (
        await rows(database, program),
        await rows(database, plan_slot),
        await rows(database, plan_set),
    )
    assert len(plans) == len(slots) == 1
    assert [row["raw"] for row in sorted(sets, key=lambda row: row["position"])] == [
        "15",
        "15",
        "12",
        "10",
        "5",
    ]
    assert len({row["id"] for row in sets}) == 5
    await client.restart()
    await client.send("/start")
    await client.click("Мои программы")
    await client.click("№1.")
    await client.click("1. Отжимания")
    message, identifier = await client.current()
    assert "1. 15\n2. 15\n3. 12\n4. 10\n5. 5" in message.text
    assert "Отжимания от пола" in message.text
    assert len({out.message_id for out in client.transport.sent if out.message_id}) == 1
    assert client.transport.answers
    from gymbot.storage.schema import event

    journal = await rows(database, event)
    saved = [row for row in journal if row["type"] == "catalog.save"][0]
    assert saved["outcome"] == "accepted" and "editor_id" in saved["context"]
    assert all("Отжимания от пола" not in str(row) for row in journal)
    assert identifier > 0


async def test_acceptance_05_preview_atomicity_and_custom(database):
    client = Client(database)
    await client.new_program()
    await client.new_exercise()
    await client.click("Вставить список")
    await client.send("15 12 10 8 5")
    assert (await rows(database, draft_session))[0]["items"] == []
    await client.click("Добавить 5")
    await client.click("Вставить список")
    await client.send("15 (5 кг)\n30 сек\nдо отказа")
    await client.click("Добавить 3")
    assert len((await rows(database, draft_session))[0]["items"]) == 8
    await client.click("Вставить список")
    await client.send("10\n" + "а" * 41)
    message, _ = await client.current()
    assert "длина 41" in message.text and "1–40" in message.text
    assert len((await rows(database, draft_session))[0]["items"]) == 8
    await client.click("Назад")
    await client.click("Сохранить")
    sets = sorted(await rows(database, plan_set), key=lambda row: row["position"])
    assert len(sets) == 8
    assert sets[5]["raw"] == "15 (5 кг)"


async def test_open_draft_survives_start_restart_back_and_cancel(database):
    client = Client(database)
    await client.new_program()
    await client.new_exercise()
    await client.click("15")
    await client.send("/start")
    await client.restart()
    await client.click("Продолжить черновик")
    assert "1. 15" in (await client.current())[0].text
    await client.click("Назад")
    await client.click("Продолжить черновик")
    await client.click("Отменить правки")
    await client.click("Нет, назад")
    assert "1. 15" in (await client.current())[0].text
    await client.click("Отменить правки")
    await client.click("Да, подтвердить")
    assert (await rows(database, draft_session))[0]["status"] == "cancelled"
    assert await rows(database, plan_slot) == []


async def test_fast_buttons_distinct_updates_and_duplicate_update(database):
    client = Client(database)
    await client.new_program()
    await client.new_exercise()
    token, message_id = await client.button("15")
    first = client.callback(token, message_id)
    second = client.callback(token, message_id)
    result = await asyncio.gather(
        client.application.process_update(first),
        client.application.process_update(second),
    )
    assert result == ["catalog.changed", "catalog.changed"]
    assert len((await rows(database, draft_session))[0]["items"]) == 2
    result = await asyncio.gather(
        client.application.process_update(first),
        client.application.process_update(first),
    )
    assert result == ["duplicate", "duplicate"]
    assert len((await rows(database, draft_session))[0]["items"]) == 2
    fresh = client.callback(token, message_id)
    results = await asyncio.gather(
        client.application.process_update(fresh),
        client.application.process_update(fresh),
    )
    assert sorted(results) == ["catalog.changed", "duplicate"]
    assert len((await rows(database, draft_session))[0]["items"]) == 3
    await client.flush()
    await client.click("Сохранить")
    assert (
        await client.application.process_update(client.callback(token, message_id))
        == "stale"
    )
    assert len(await rows(database, plan_set)) == 3


@pytest.mark.parametrize("save_first", [False, True])
async def test_fast_add_save_race_has_no_lost_accepted_set(database, save_first):
    client = Client(database)
    await client.new_program()
    await client.new_exercise()
    await client.click("10")
    add, message_id = await client.button("15")
    save, _ = await client.button("Сохранить")
    actions = (
        [client.callback(save, message_id), client.callback(add, message_id)]
        if save_first
        else [client.callback(add, message_id), client.callback(save, message_id)]
    )
    # Две допустимые очередности commit; пользовательские ключи взяты с одной карточки.
    results = [await client.application.process_update(payload) for payload in actions]
    if save_first:
        assert results == ["editor.saved", "stale"]
        assert [row["raw"] for row in await rows(database, plan_set)] == ["10"]
    else:
        assert results == ["catalog.changed", "stale"]
        draft = (await rows(database, draft_session))[0]
        assert [row["raw"] for row in draft["items"]] == ["10", "15"]
        assert draft["status"] == "active"


async def test_callback_isolation_wrong_message_and_duplicate_ack(database):
    client = Client(database)
    await client.new_program()
    await client.new_exercise()
    token, message_id = await client.button("15")
    await client.send("/start", user=202)
    for payload in (
        client.callback(token, message_id, user=202),
        client.callback(token, message_id + 999),
    ):
        await client.update(payload)
    assert (await rows(database, draft_session))[0]["items"] == []
    raw = client.callback(token, message_id)
    await client.update(raw)
    # Повторный update_id приходит повторно ниже offset прямо через общий обработчик;
    # ACK-группа подтверждает каждую полученную CallbackQuery.
    assert await client.application.process_update(raw) == "duplicate"
    client.poller.acks.add(raw["callback_query"]["id"], "duplicate")
    await client.poller.acks.drain()
    assert (
        len(
            [
                item
                for item in client.transport.answers
                if item[0] == raw["callback_query"]["id"]
            ]
        )
        == 2
    )
    assert len((await rows(database, draft_session))[0]["items"]) == 1


async def test_acceptance_02_same_names_and_independent_positions(database):
    client = Client(database)
    for _ in range(2):
        await client.new_program("Утро")
        for _ in range(2):
            await client.new_exercise("Жим")
            await client.add_save(("10",))
    plans = sorted(await rows(database, program), key=lambda row: row["number"])
    assert [row["name"] for row in plans] == ["Утро", "Утро"]
    assert [row["number"] for row in plans] == [1, 2]
    assert len(await rows(database, exercise)) == 4
    await client.click("1. Жим")
    await client.click("Редактировать подходы")
    await client.click("Изменить подход")
    await client.send("1")
    await client.click("Заменить")
    await client.send("12")
    await client.click("Сохранить")
    sets = await rows(database, plan_set)
    assert sorted(row["raw"] for row in sets) == ["10", "10", "10", "12"]
    await client.send("/start")
    await client.click("Мои программы")
    message, _ = await client.current()
    assert "№1. Утро" in message.text and "№2. Утро" in message.text


async def test_acceptance_06_all_editor_operations_and_cancel(database):
    client = Client(database)
    await client.new_program()
    await client.new_exercise()
    await client.add_save(("15", "12", "10"))
    await client.click("1. Отжимания")
    await client.click("Редактировать подходы")

    async def operation(number, label, value=None):
        await client.click("Изменить подход")
        await client.send(str(number))
        await client.click(label)
        if value is not None:
            await client.send(value)

    await operation(2, "Заменить", "8")
    await operation(2, "Копировать")
    await operation(1, "Вставить до", "до отказа")
    await operation(5, "Вставить после", "30 сек")
    await operation(1, "Переместить", "6")
    await operation(2, "Удалить")
    await client.click("Сохранить")
    expected = ["15", "8", "10", "30 сек", "до отказа"]
    sets = sorted(await rows(database, plan_set), key=lambda row: row["position"])
    assert [row["raw"] for row in sets] == expected
    await client.click("Редактировать подходы")
    await client.click("15")
    await client.click("Отменить правки")
    await client.click("Да, подтвердить")
    assert [
        row["raw"]
        for row in sorted(
            await rows(database, plan_set), key=lambda row: row["position"]
        )
    ] == expected


async def test_acceptance_24_program_slot_and_separate_exercise_copies(database):
    client = Client(database)
    await client.new_program("А")
    await client.new_exercise("Жим", "Техника")
    await client.add_save(("12",))
    await client.click("Копировать программу")
    await client.send("Б")
    slots = await rows(database, plan_slot)
    assert len(slots) == 2 and len({row["exercise_id"] for row in slots}) == 1
    assert len({row["id"] for row in slots}) == 2
    assert len({row["id"] for row in await rows(database, plan_set)}) == 2
    await client.click("1. Жим")
    await client.click("Копировать в программу")
    await client.click("№2.")
    assert len(await rows(database, plan_slot)) == 3
    await client.click("2. Жим")
    await client.click("Название")
    assert "затронет 2 программ" in (await client.current())[0].text
    await client.click("Создать отдельную копию")
    slots = await rows(database, plan_slot)
    assert len({row["exercise_id"] for row in slots}) == 2
    copies = await rows(database, exercise)
    assert len(copies) == 2
    assert all(
        row["name"] == "Жим" and row["description"] == "Техника" for row in copies
    )
    await client.click("Название")
    await client.click("Изменить во всех планах")
    await client.send("Личный жим")
    names = {row["id"]: row["name"] for row in await rows(database, exercise)}
    assert sorted(
        names[row["exercise_id"]] for row in await rows(database, plan_slot)
    ) == ["Жим", "Жим", "Личный жим"]


async def test_common_edit_archive_order_rest_settings_and_confirmed_delete(database):
    client = Client(database)
    await client.new_program("План")
    await client.new_exercise("А")
    await client.add_save(("10",))
    await client.new_exercise("Б")
    await client.add_save(("12",))
    await client.click("2. Б")
    await client.click("Вверх")
    assert (await client.current())[0].text.splitlines()[1] == "Упражнение №1: Б"
    await client.click("Отдых упражнения №1")
    await client.click("90 с")
    assert "Отдых: 90 с" in (await client.current())[0].text
    await client.click("Отдых упражнения №1")
    await client.click("По умолчанию")
    assert "По умолчанию" in (await client.current())[0].text
    await client.click("Название")
    await client.click("Изменить во всех планах")
    await client.send("Новое Б")
    await client.send("/start")
    await client.click("Настройки")
    await client.click("Часовой пояс IANA")
    await client.send("Europe/Moscow")
    await client.click("Общий отдых")
    await client.click("Другое число секунд")
    await client.send("3601")
    assert "0–3600" in (await client.current())[0].text
    await client.send("60")
    owner = (await rows(database, account))[0]
    assert owner["zone"] == "Europe/Moscow" and owner["rest_seconds"] == 60
    await client.send("/start")
    await client.click("Мои упражнения")
    await client.click("№2.")
    await client.click("В архив")
    await client.click("Назад")
    assert "Новое Б" not in (await client.current())[0].text
    await client.click("Архив")
    await client.click("№2.")
    await client.click("Вернуть из архива")
    await client.send("/start")
    await client.click("Мои программы")
    await client.click("№1.")
    await client.click("1. Новое Б")
    await client.click("Удалить позицию")
    await client.click("Нет, назад")
    assert len(await rows(database, plan_slot)) == 2
    await client.click("Удалить позицию")
    await client.click("Да, подтвердить")
    assert len(await rows(database, plan_slot)) == 1
    assert len(await rows(database, exercise)) == 2
    await client.click("Удалить программу")
    assert "№1. План" in (await client.current())[0].text
    await client.click("Да, подтвердить")
    assert (await rows(database, program))[0]["deleted"]


async def test_paged_search_large_numeric_query_and_return_page(database):
    client = Client(database)
    for index in range(10):
        await client.new_program(f"План {index}")
    await client.send("/start")
    await client.click("Мои программы")
    message, _ = await client.current()
    assert "№8." in message.text and "№9." not in message.text
    await client.click("→")
    await client.click("№9.")
    await client.click("Назад")
    assert "Страница 2" in (await client.current())[0].text
    await client.click("Поиск")
    await client.send("9" * 5000)
    assert "Найдено: 0" in (await client.current())[0].text
    await client.click("Поиск")
    await client.send("0009")
    assert "№9." in (await client.current())[0].text
    await client.click("Поиск")
    await client.send("План 0")
    assert "№1. План 0" in (await client.current())[0].text


async def test_stale_saved_version_and_keys_remain_bounded(database):
    from gymbot.storage.schema import action_key

    client = Client(database)
    await client.new_program()
    await client.new_exercise()
    token, message_id = await client.button("15")
    for _ in range(20):
        await client.update(client.callback(token, message_id))
    assert len(await rows(database, action_key)) < 30
    # Внешнее изменение программы инвалидирует сохранение черновика.
    async with database.begin() as connection:
        await connection.execute(program.update().values(version=program.c.version + 1))
    await client.click("Сохранить")
    assert "План изменён" in (await client.current())[0].text
    assert await rows(database, plan_slot) == []
    assert len((await rows(database, draft_session))[0]["items"]) == 20
    await client.click("Отменить правки")
    await client.click("Да, подтвердить")
    assert not any(row["relaxed"] for row in await rows(database, action_key))


@pytest.mark.parametrize("symbol", ["я", "е\u0301", "👩‍👩‍👧‍👦"])
async def test_acceptance_03_field_limits_through_input_and_preserved_draft(
    database, symbol
):
    client = Client(database)
    await client.send("/start")
    await client.click("Мои программы")
    await client.click("Создать")
    await client.send(" \n ")
    assert "длина 0" in (await client.current())[0].text
    await client.send(symbol * 61)
    assert "длина 61" in (await client.current())[0].text
    await client.send(symbol * 60)
    assert (await rows(database, program))[0]["name"] == symbol * 60
    await client.click("Добавить упражнение")
    await client.click("Создать новое")
    await client.send(symbol * 81)
    assert "длина 81" in (await client.current())[0].text
    await client.send(symbol * 80)
    await client.send("о" * 601)
    assert "длина 601" in (await client.current())[0].text
    await client.send("о" * 600)
    await client.click("Своё значение")
    await client.send(symbol * 41)
    assert "длина 41" in (await client.current())[0].text
    assert (await rows(database, draft_session))[0]["items"] == []
    await client.send(symbol * 40)
    await client.click("Повторить")
    await client.click("Убрать последний")
    await client.click("Сохранить")
    assert [row["raw"] for row in await rows(database, plan_set)] == [symbol * 40]
    assert (await rows(database, exercise))[0]["description"] == "о" * 600


async def test_select_shared_exercise_rename_program_and_move_by_number(database):
    client = Client(database)
    await client.new_program("А")
    await client.new_exercise("Общее", "Техника")
    await client.add_save(("10",))
    await client.new_program("Б")
    await client.click("Добавить упражнение")
    await client.click("Выбрать из моих упражнений")
    await client.click("№1.")
    await client.add_save(("12",))
    assert len(await rows(database, exercise)) == 1
    assert len({row["exercise_id"] for row in await rows(database, plan_slot)}) == 1
    await client.new_exercise("Второе")
    await client.add_save(("8",))
    await client.click("2. Второе")
    await client.click("Переместить по номеру")
    await client.send("1")
    assert (await client.current())[0].text.splitlines()[1] == "Упражнение №1: Второе"
    await client.click("Назад")
    await client.click("Переименовать")
    await client.send("Новое Б")
    assert "Новое Б" in (await client.current())[0].text
    await client.click("2. Общее")
    await client.click("Описание")
    assert "затронет 2 программ" in (await client.current())[0].text
    await client.click("Изменить во всех планах")
    await client.send("Новая техника")
    entry = [row for row in await rows(database, exercise) if row["name"] == "Общее"][0]
    assert entry["description"] == "Новая техника"


async def test_plan_and_editor_pages_preserve_all_rows(database):
    client = Client(database)
    await client.new_program()
    await client.new_exercise()
    await client.click("Вставить список")
    await client.send(" ".join(str(index) for index in range(1, 21)))
    assert "Предварительный список: 20" in (await client.current())[0].text
    await client.click("→")
    assert "9. 9" in (await client.current())[0].text
    await client.click("Добавить 20")
    assert "17. 17" in (await client.current())[0].text
    await client.click("←")
    assert "9. 9" in (await client.current())[0].text
    await client.click("Сохранить")
    await client.click("1. Отжимания")
    await client.click("→")
    assert "9. 9" in (await client.current())[0].text
    assert len(await rows(database, plan_set)) == 20


async def test_upgrade_foundation_data_to_catalog(database):
    from uuid import uuid4

    from alembic import command

    from gymbot.storage.migrate import alembic_config, upgrade
    from gymbot.storage.schema import event, outbox, processed_update

    # Каждая фикстура — собственная случайная схема; откат не касается public.
    async with database.begin() as connection:
        await connection.run_sync(
            lambda conn: command.downgrade(alembic_config(conn), "0001_foundation")
        )
        owner_id = uuid4()
        await connection.execute(
            sa.text(
                "INSERT INTO account (id,telegram_user_id,private_chat_id,created_at) "
                "VALUES (:id,101,101,now())"
            ),
            {"id": owner_id},
        )
        await connection.execute(
            sa.text(
                "INSERT INTO dialog(owner_id,chat_id,step,draft) "
                "VALUES (:id,101,'menu',CAST(:draft AS jsonb))"
            ),
            {"id": owner_id, "draft": '{"old_draft":true}'},
        )
        await connection.execute(
            sa.text(
                "INSERT INTO processed_update "
                "(bot_id,update_id,owner_id,received_at,processed_at) "
                "VALUES (999,1001,:id,now(),now())"
            ),
            {"id": owner_id},
        )
        event_id = uuid4()
        await connection.execute(
            event.insert().values(
                id=event_id,
                schema_version=1,
                type="update.received",
                source="telegram",
                owner_id=owner_id,
                bot_id=999,
                update_id=1001,
                received_at=datetime.now(UTC),
                processed_at=datetime.now(UTC),
                outcome="accepted",
                reason="start",
            )
        )
        await connection.execute(
            sa.text(
                "INSERT INTO poll_cursor(bot_id,next_offset,last_received_at) "
                "VALUES (999,1002,now())"
            )
        )
        await connection.execute(
            sa.text(
                "INSERT INTO outbox "
                "(event_id,semantic_key,bot_id,chat_id,text,"
                "available_at,delivery_epoch) "
                "VALUES (:event,'legacy_reply',999,101,'Старое меню',now(),1)"
            ),
            {"event": event_id},
        )
    await upgrade(database)
    assert (await rows(database, dialog))[0]["draft"] == {"old_draft": True}
    assert (await rows(database, dialog))[0]["state"] == {}
    assert len(await rows(database, processed_update)) == 1
    assert len(await rows(database, outbox)) == 1
    assert (await rows(database, outbox))[0]["card_id"] is None
    await upgrade(database)
    transport = MemoryTransport()
    assert await Worker(database, 999, transport).run_once()
    assert transport.sent[0].text == "Старое меню"


async def test_real_aiogram_http_catalog_path(database):
    """Настоящие getUpdates/sendMessage/editMessageText/ACK с локальным Bot API."""
    import json
    from types import SimpleNamespace

    from aiogram import Bot
    from aiogram.client.session.aiohttp import AiohttpSession
    from aiogram.client.telegram import TelegramAPIServer
    from aiohttp import web

    from gymbot.telegram.transport import Outgoing, TelegramTransport

    api = SimpleNamespace(updates=[], messages={}, sent=[], answers=[])
    methods = []

    async def endpoint(request):
        method = request.match_info["method"]
        methods.append(method)
        data = await request.post()
        if method == "getUpdates":
            offset = int(data["offset"]) if "offset" in data else None
            updates, api.updates[:] = list(api.updates), []
            result = [
                item
                for item in updates
                if offset is None or item["update_id"] >= offset
            ]
        elif method == "answerCallbackQuery":
            api.answers.append(data["callback_query_id"])
            result = True
        elif method == "deleteMessage":
            result = True
        else:
            chat = int(data["chat_id"])
            identifier = (
                int(data["message_id"]) if "message_id" in data else len(api.sent) + 1
            )
            keyboard = json.loads(data["reply_markup"])
            outgoing = Outgoing(
                chat, data["text"], keyboard=keyboard, message_id=identifier
            )
            api.sent.append(outgoing)
            api.messages[(chat, identifier)] = outgoing
            result = {
                "message_id": identifier,
                "date": 1800000000,
                "chat": {"id": chat, "type": "private"},
                "text": data["text"],
            }
        return web.json_response({"ok": True, "result": result})

    server = web.Application()
    server.router.add_post("/bot{token}/{method}", endpoint)
    runner = web.AppRunner(server)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    session = AiohttpSession(
        api=TelegramAPIServer.from_base(f"http://127.0.0.1:{port}")
    )
    bot = Bot("999:" + "x" * 35, session=session)
    transport = TelegramTransport(bot)
    transport.updates, transport.messages = api.updates, api.messages
    transport.sent, transport.answers = api.sent, api.answers
    client = Client(database)
    client.transport = transport
    client.poller = Poller(client.application, transport)
    try:
        await client.new_program("Первая программа")
        await client.new_exercise("Отжимания")
        token, identifier = await client.button("15")
        first = client.callback(token, identifier)
        second = client.callback(token, identifier)
        api.updates.extend([first, first, second])
        assert await client.poller.run_once() == 3
        await client.poller.acks.drain()
        await client.flush()
        for value in ("12", "10", "5"):
            await client.click(value)
        await client.click("Сохранить")
        await client.restart()
        await client.send("/start")
        await client.click("Мои программы")
        await client.click("№1.")
        await client.click("1. Отжимания")
        assert "1. 15\n2. 15\n3. 12\n4. 10\n5. 5" in (await client.current())[0].text
        assert methods.count("sendMessage") == 1
        assert methods.count("editMessageText") > 10
        assert api.answers.count(first["callback_query"]["id"]) == 2
        assert len(await rows(database, plan_set)) == 5
    finally:
        await session.close()
        await runner.cleanup()


async def test_program_page_uses_one_limited_query_with_slot_counter(database):
    client = Client(database)
    for number in range(10):
        await client.new_program(f"План {number}")
    await client.send("/start")
    statements = []

    def capture(connection, cursor, statement, parameters, context, many):
        statements.append(statement)

    sa.event.listen(database.sync_engine, "before_cursor_execute", capture)
    try:
        await client.click("Мои программы")
    finally:
        sa.event.remove(database.sync_engine, "before_cursor_execute", capture)
    lists = [
        statement
        for statement in statements
        if "program.name" in statement and "FROM program" in statement
    ]
    assert len(lists) == 1 and "LIMIT" in lists[0]
    assert "count(" in lists[0] and "plan_slot" in lists[0]


async def test_menu_caption_is_valid_field_value_inside_input(database):
    client = Client(database)
    await client.new_program("Настройки")
    await client.new_exercise("Мои программы")
    await client.add_save(("10",))
    assert (await rows(database, program))[0]["name"] == "Настройки"
    assert (await rows(database, exercise))[0]["name"] == "Мои программы"


async def test_confirmed_program_delete_closes_its_draft_without_blocking_editor(
    database,
):
    client = Client(database)
    await client.new_program("Удаляемая")
    await client.new_exercise("Старое")
    await client.click("15")
    await client.click("Назад")
    await client.click("Удалить программу")
    assert "Несохранённые правки" in (await client.current())[0].text
    await client.click("Да, подтвердить")
    assert (await rows(database, draft_session))[0]["status"] == "cancelled"
    await client.new_program("Следующая")
    await client.new_exercise("Новое")
    await client.add_save(("10",))
    assert len(await rows(database, plan_slot)) == 1


async def test_audit_p1_photo_preserves_description_versions_and_input(database):
    client = Client(database)
    await client.new_program()
    await client.new_exercise(description="Старое описание")
    await client.add_save(("10",))
    await client.click("1. Отжимания")
    await client.click("Описание")
    await client.click("Изменить во всех планах")
    tables = (exercise, program, dialog, card, draft_session)
    before = {table.name: await rows(database, table) for table in tables}
    raw = synthetic_update(next(client.updates))
    del raw["message"]["text"]
    raw["message"]["photo"] = [
        {
            "file_id": "synthetic_photo",
            "file_unique_id": "synthetic_unique",
            "width": 1,
            "height": 1,
        }
    ]
    await client.update(raw)
    for table in tables:
        assert await rows(database, table) == before[table.name]
    assert client.transport.sent[-1].text.startswith("Отправьте текст")
    await client.click("Очистить описание")
    assert (await rows(database, exercise))[0]["description"] == ""


async def test_audit_p1_unsupported_first_message_does_not_skip_introduction(database):
    client = Client(database)
    raw = synthetic_update(next(client.updates))
    del raw["message"]["text"]
    raw["message"]["photo"] = [
        {
            "file_id": "synthetic_photo",
            "file_unique_id": "synthetic_unique",
            "width": 1,
            "height": 1,
        }
    ]
    await client.update(raw)
    assert await rows(database, account) == []
    await client.send("/start")
    assert "сохраняет ваши программы" in (await client.current())[0].text


async def test_audit_p2_replace_back_and_ninth_custom_set_are_visible(database):
    client = Client(database)
    await client.new_program()
    await client.new_exercise()
    for _ in range(8):
        await client.click("15")
    await client.click("Изменить подход")
    await client.send("1")
    await client.click("Заменить")
    await client.click("Назад")
    assert "Подход №1: 15" in (await client.current())[0].text
    await client.button("Заменить")
    await client.button("Копировать")
    await client.click("Назад")
    await client.click("Своё значение")
    await client.send("Девятый")
    assert "9. Девятый" in (await client.current())[0].text
    assert len((await rows(database, draft_session))[0]["items"]) == 9


async def test_audit_p3_program_copy_preserves_filtered_second_page(database):
    client = Client(database)
    await client.new_program("Вечер")
    for number in range(10):
        await client.new_program(f"Утро {number}")
    await client.send("/start")
    await client.click("Мои программы")
    await client.click("Поиск")
    await client.send("Утро")
    await client.click("→")
    await client.click("№10.")
    await client.click("Копировать программу")
    await client.send("Копия")
    await client.click("Назад")
    screen, _ = await client.current()
    assert "Страница 2" in screen.text and "Утро" in screen.text
    state = (await rows(database, dialog))[0]["state"]
    assert state["page"] == 1 and state["query"] == "Утро"
    assert "Копия" not in screen.text and "Вечер" not in screen.text


@pytest.mark.parametrize("path", ["direct", "picker"])
async def test_audit_p4_new_exercise_returns_to_target_plan_after_save(database, path):
    client = Client(database)
    await client.new_program("Целевая")
    await client.click("Добавить упражнение")
    if path == "picker":
        await client.click("Выбрать из моих упражнений")
        await client.click("Создать")
    else:
        await client.click("Создать новое")
    await client.send("Новое")
    await client.click("Пропустить")
    await client.click("10")
    await client.click("Назад")
    state = (await rows(database, dialog))[0]["state"]
    assert state["view"] == ("exercises" if path == "picker" else "program")
    if path == "picker":
        await client.click("Назад")
    await client.click("Продолжить черновик")
    await client.click("Сохранить")
    assert "№1. Целевая" in (await client.current())[0].text
    await client.button("Добавить упражнение")
    await client.button("Начать тренировку")
    assert [row["raw"] for row in await rows(database, plan_set)] == ["10"]


async def test_audit_p5_journal_reconstructs_route_and_distinguishes_outcomes(database):
    import json

    from gymbot.storage.schema import event

    client = Client(database)
    await client.send("/start")
    await client.click("Мои программы")
    await client.click("Назад")
    await client.click("Настройки")
    journal = sorted(
        [
            row
            for row in await rows(database, event)
            if row["type"] == "catalog.navigate"
        ],
        key=lambda row: row["update_id"],
    )
    assert [
        (
            row["context"]["from_screen"],
            row["context"]["to_screen"],
            row["context"]["navigation"],
        )
        for row in journal
    ] == [
        ("main", "programs", "open"),
        ("programs", "main", "back"),
        ("main", "settings", "open"),
    ]
    await client.new_program()
    await client.new_exercise()
    await client.click("Своё значение")
    await client.send("x" * 41)
    await client.click("Назад")
    await client.click("Отменить правки")
    await client.click("Да, подтвердить")
    await client.send("/start")
    await client.click("Мои программы")
    await client.click("Поиск")
    await client.send("synthetic_private_query")
    journal = await rows(database, event)
    assert any(
        row["outcome"] == "cancelled"
        and row["type"] == "catalog.cancel_editor"
        and row["context"]["navigation"] == "cancel"
        for row in journal
    )
    assert any(
        row["outcome"] == "rejected"
        and row["reason"] == "validation"
        and row["context"]["navigation"] == "rejected"
        for row in journal
    )
    assert any(row["context"].get("navigation") == "search" for row in journal)
    assert "synthetic_private_query" not in json.dumps(
        [dict(row) for row in journal], default=str
    )


async def test_audit_p5_cancelled_and_completed_search_have_distinct_navigation(
    database,
):
    from gymbot.storage.schema import event

    client = Client(database)

    async def latest():
        journal = [
            row for row in await rows(database, event) if row["source"] == "telegram"
        ]
        return max(journal, key=lambda row: row["update_id"])

    await client.send("/start")
    await client.click("Мои программы")
    await client.click("Поиск")
    await client.click("Назад")
    record = await latest()
    assert record["context"]["navigation"] == "back"
    assert record["context"]["from_screen"] == "input"
    assert record["context"]["to_screen"] == "programs"
    await client.click("Поиск")
    await client.send("/start")
    record = await latest()
    assert record["context"]["navigation"] == "open"
    assert record["context"]["to_screen"] == "main"
    await client.click("Мои программы")
    await client.click("Поиск")
    await client.send("synthetic_completed_query")
    record = await latest()
    assert record["context"]["navigation"] == "search"
    assert record["type"] == "catalog.input.search"
    assert "synthetic_completed_query" not in str(record)
