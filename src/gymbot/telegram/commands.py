"""Команды, которые действительно имеют маршрут приложения."""

from aiogram.types import BotCommand, BotCommandScopeAllPrivateChats

COMMANDS = (
    ("start", "Открыть главное меню"),
    ("train", "Начать тренировку"),
    ("resume", "Продолжить текущую тренировку"),
    ("result", "Показать последний результат"),
)
KNOWN_COMMANDS = frozenset(f"/{name}" for name, _ in COMMANDS)


async def register_commands(bot):
    commands = [BotCommand(command=name, description=text) for name, text in COMMANDS]
    scope = BotCommandScopeAllPrivateChats()
    for language in ("", "ru"):
        await bot.set_my_commands(commands, scope=scope, language_code=language)
        observed = await bot.get_my_commands(scope=scope, language_code=language)
        if tuple((item.command, item.description) for item in observed) != COMMANDS:
            raise RuntimeError("command_registration_mismatch")
