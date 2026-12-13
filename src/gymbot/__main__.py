"""Запуск: python -m gymbot migrate|demo|poll|worker."""

import argparse
import asyncio
from uuid import uuid4

from aiogram import Bot
from sqlalchemy import text

from gymbot.application import Application
from gymbot.config import Settings
from gymbot.delivery.worker import Worker
from gymbot.runtime import create_event_loop
from gymbot.safety import Code, Outcome, configure_logging, emit, protected
from gymbot.storage.database import check_database, make_engine
from gymbot.storage.migrate import upgrade
from gymbot.telegram.poller import Poller
from gymbot.telegram.transport import MemoryTransport, TelegramTransport


def synthetic_update(
    update_id=1001, user_id=101, text="/start", *, chat_type="private"
):
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": 1800000000,
            "from": {"id": user_id, "is_bot": False, "first_name": "Синтетика"},
            "chat": {"id": user_id, "type": chat_type, "first_name": "Синтетика"},
            "text": text,
        },
    }


@protected(Code.STARTUP)
async def demo(engine, settings):
    # Даже ошибочное рабочее окружение не даёт demo доступа к рабочему outbox.
    await check_database(engine, require_schema=False)
    schema = "gymbot_demo_" + uuid4().hex
    async with engine.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    isolated = make_engine(settings.database_url, options=f"-csearch_path={schema}")
    try:
        await upgrade(isolated)
        transport = MemoryTransport([synthetic_update(), synthetic_update()])
        application = Application(isolated, 999)
        await Poller(application, transport).run_once()
        await Worker(isolated, 999, transport).run_once()
        emit(Code.STARTUP, Outcome.OK)
    finally:
        await isolated.dispose()
        async with engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


async def execute(command):
    live = command in ("poll", "worker")
    settings = Settings.from_env(live=live)
    engine = make_engine(settings.database_url)
    bot = None
    worker = None
    try:
        if command == "migrate":
            await upgrade(engine)
            emit(Code.MIGRATION, Outcome.OK)
            return
        if command == "demo":
            await demo(engine, settings)
            return
        await check_database(engine)
        bot = Bot(settings.token)
        transport = TelegramTransport(bot)
        application = Application(engine, settings.bot_id)
        if command == "poll":
            await Poller(application, transport).run()
        elif command == "worker":
            worker = Worker(engine, settings.bot_id, transport)
            await worker.start()
            while True:
                if not await worker.run_once():
                    if worker.fenced:
                        raise RuntimeError("delivery_epoch_or_session_changed")
                    await asyncio.sleep(0.05)
    finally:
        if worker is not None:
            await worker.close()
        if bot is not None:
            await bot.session.close()
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description="Gymbot: приложение и миграции")
    parser.add_argument("command", choices=["migrate", "demo", "poll", "worker"])
    args = parser.parse_args()
    configure_logging()
    try:
        asyncio.run(execute(args.command), loop_factory=create_event_loop)
    except KeyboardInterrupt:
        return 0
    except Exception:
        # Включает ошибки сторонних библиотек и конфигурации без их str/traceback.
        emit(Code.STARTUP, Outcome.ERROR)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
