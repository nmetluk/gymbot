"""Запуск: python -m gymbot migrate|demo|poll|worker."""

import argparse
import asyncio
from datetime import UTC, datetime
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
from gymbot.telegram.commands import register_commands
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


async def execute(command, *, file=None, roles=None):
    live = command in ("poll", "worker", "set-commands")
    settings = Settings.from_env(live=live)
    if command == "set-commands":
        async with Bot(settings.token) as bot:
            await register_commands(bot)
        return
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
        ledger = None
        if settings.erasure_key:
            from gymbot.operations.erasure import ErasureLedger

            ledger = ErasureLedger(settings.erasure_path, settings.erasure_key)
        if command in {
            "backup",
            "restore",
            "fence",
            "replay-deletions",
            "roles",
            "init-ledger",
            "clean-scratch",
        }:
            from gymbot.operations.backup import backup, restore
            from gymbot.operations.erasure import replay
            from gymbot.operations.recovery import fence
            from gymbot.operations.roles import provision

            if command in {"restore", "replay-deletions"} and ledger is None:
                raise ValueError("erasure_ledger_required")
            if command in {"backup", "restore"} and (
                file is None or settings.backup_key is None
            ):
                raise ValueError("encrypted_backup_configuration")
            if command == "clean-scratch":
                from gymbot.operations.scratch import scratch

                with scratch():
                    pass
            elif command == "init-ledger":
                if ledger is None:
                    raise ValueError("erasure_ledger_required")
                ledger.initialize()
            elif command == "backup":
                await backup(engine, file, settings.backup_key)
            elif command == "restore":
                await restore(engine, file, settings.backup_key, ledger)
            elif command == "fence":
                await fence(engine, datetime.now(UTC))
            elif command == "replay-deletions":
                await replay(engine, ledger, datetime.now(UTC))
            elif command == "roles":
                await provision(engine, *roles)
            emit(Code.RESTORE if command != "backup" else Code.BACKUP, Outcome.OK)
            return
        await check_database(engine)
        bot = Bot(settings.token)
        transport = TelegramTransport(bot)
        from gymbot.operations.erasure import replay

        await replay(engine, ledger, datetime.now(UTC))
        bot_username = None
        if command == "poll":
            identity = await bot.get_me()
            if identity.id != settings.bot_id:
                raise ValueError("bot_identity_mismatch")
            bot_username = identity.username
        application = Application(
            engine, settings.bot_id, erasure_ledger=ledger, bot_username=bot_username
        )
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
    parser.add_argument(
        "command",
        choices=[
            "set-commands",
            "migrate",
            "demo",
            "poll",
            "worker",
            "backup",
            "restore",
            "fence",
            "replay-deletions",
            "roles",
            "init-ledger",
            "clean-scratch",
        ],
    )
    parser.add_argument("--file", help="Путь к зашифрованной копии")
    parser.add_argument("--roles", nargs=3, metavar=("MIGRATOR", "RUNTIME", "BACKUP"))
    args = parser.parse_args()
    configure_logging()
    try:
        asyncio.run(
            execute(args.command, file=args.file, roles=args.roles),
            loop_factory=create_event_loop,
        )
    except KeyboardInterrupt:
        return 0
    except Exception:
        # Включает ошибки сторонних библиотек и конфигурации без их str/traceback.
        emit(Code.STARTUP, Outcome.ERROR)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
