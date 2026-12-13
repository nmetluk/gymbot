"""Приветствие при объединении первого ответа и разовая регистрация подсказок."""

import pytest

from gymbot.storage.schema import outbox
from gymbot.telegram.commands import COMMANDS, KNOWN_COMMANDS, register_commands
from gymbot.telegram.messages import EMPTY_PLAN, INTRODUCTION, PRIVACY, WELCOME
from gymbot.telegram.transport import UnknownDelivery
from gymbot.version import SERVICE_VERSION
from tests.integration.bot_api import bot_api
from tests.integration.test_delivery import DeliveryClient
from tests.integration.test_home_navigation import client as client

pytestmark = pytest.mark.asyncio

LEGACY_MENU = (
    "Главное меню\n"
    "Начать тренировку\nМои программы\nМои упражнения\n"
    "История тренировок\nМоя статистика\nНастройки"
)


async def test_registers_four_private_commands_and_verifies_both_languages():
    expected = [
        {"command": "start", "description": "Открыть главное меню"},
        {"command": "train", "description": "Начать тренировку"},
        {"command": "resume", "description": "Продолжить текущую тренировку"},
        {"command": "result", "description": "Показать последний результат"},
    ]
    assert KNOWN_COMMANDS == {"/" + c["command"] for c in expected}
    assert [dict(command=name, description=text) for name, text in COMMANDS] == expected
    async with bot_api() as (transport, api):
        await register_commands(transport.bot)
        await register_commands(transport.bot)
        assert api.methods == ["setMyCommands", "getMyCommands"] * 4
        assert api.commands == {
            ("all_private_chats", ""): expected,
            ("all_private_chats", "ru"): expected,
        }


@pytest.mark.parametrize("first, latest", [("/train", "/start"), ("/start", "/train")])
async def test_first_notification_follows_latest_panel_before_first_send(
    client, first, latest
):
    c = client
    c.autoflush = False
    await c.send(first)
    await c.send(latest)
    c.clock.advance()
    assert await c.worker.run_once()
    first_send, mid = await c.current()
    if latest == "/start":
        body = f"{WELCOME}\n\nВерсия бота: {SERVICE_VERSION}"
        assert (
            first_send.text == f"{WELCOME}\n\n{PRIVACY}Версия бота: {SERVICE_VERSION}"
        )
    else:
        body = EMPTY_PLAN
        assert first_send.text == INTRODUCTION + body
    await c.flush()
    final, last_mid = await c.current()
    assert mid == last_mid
    assert final.text == body
    assert len(c.transport.messages) == 1


@pytest.mark.parametrize("legacy", [False, True])
async def test_uncertain_first_send_recovers_privacy_once(database, legacy):
    c = DeliveryClient(database)
    try:
        c.transport.outcomes.append(UnknownDelivery())
        await c.send("/start")
        if legacy:
            async with database.begin() as conn:
                await conn.execute(
                    outbox.update()
                    .where(
                        outbox.c.status == "uncertain", outbox.c.card_id.is_not(None)
                    )
                    .values(text=INTRODUCTION + LEGACY_MENU + "\n\nВерсия бота: 0.7.11")
                )
        await c.restart()
        await c.send("/start")
        recovered, mid = await c.current()
        version_line = f"Версия бота: {SERVICE_VERSION}"
        assert recovered.text == f"{WELCOME}\n\n{PRIVACY}{version_line}"
        await c.send("/start")
        current, current_mid = await c.current()
        assert current_mid == mid
        assert current.text == f"{WELCOME}\n\n{version_line}"
    finally:
        await c.worker.close()
