"""Ошибка отправки содержит только класс исхода, без исходного исключения API."""

from collections import deque
from dataclasses import dataclass
from typing import Protocol

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramConflictError,
    TelegramEntityTooLarge,
    TelegramForbiddenError,
    TelegramMigrateToChat,
    TelegramNetworkError,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.types import (
    BufferedInputFile,
    InlineKeyboardMarkup,
    KeyboardButton,
    MessageEntity,
    ReplyKeyboardMarkup,
)

from gymbot.safety import SafeError
from gymbot.telegram.button_labels import MENU_ICONS


class TemporaryRefusal(Exception):
    def __init__(self, retry_after=1):
        self.retry_after = max(1, int(retry_after))
        super().__init__("Временный отказ транспорта.")


class PermanentRefusal(Exception):
    def __init__(self):
        super().__init__("Доставка отклонена транспортом.")


class UnknownDelivery(Exception):
    def __init__(self):
        super().__init__("Исход доставки неизвестен.")


@dataclass(frozen=True, repr=False)
class Outgoing:
    chat_id: int
    text: str
    menu: bool = False
    keyboard: dict | None = None
    message_id: int | None = None
    entities: list[dict] | None = None
    keyboard_only: bool = False
    photo: bytes | None = None
    document: bytes | None = None
    filename: str | None = None


class Transport(Protocol):
    async def send(self, message: Outgoing) -> int: ...
    async def delete_message(self, chat_id: int, message_id: int) -> None: ...
    async def get_updates(self, offset: int | None, limit: int = 100): ...
    async def answer_callback(self, identifier: str, reason: str): ...


def menu_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=f"{MENU_ICONS[label]} {label}") for label in row]
            for row in (
                ("Начать тренировку",),
                ("Мои программы", "Мои упражнения"),
                ("История тренировок", "Моя статистика"),
                ("Настройки",),
            )
        ],
        resize_keyboard=True,
    )


class MemoryTransport:
    """Только синтетика. Ни сокетов, ни создания Bot."""

    def __init__(self, updates=(), outcomes=(), delete_outcomes=()):
        self.updates = list(updates)
        self.outcomes = deque(outcomes)
        self.delete_outcomes = deque(delete_outcomes)
        self.delete_attempts = []
        self.deleted = []
        self.sent: list[Outgoing] = []
        self.poll_offsets = []
        self.answers = []
        self.messages = {}

    async def get_updates(self, offset, limit=100):
        self.poll_offsets.append(offset)
        updates, self.updates = self.updates[:limit], self.updates[limit:]
        return [
            update
            for update in updates
            if offset is None
            or (
                update.update_id
                if hasattr(update, "update_id")
                else update["update_id"]
            )
            >= offset
        ]

    async def send(self, message):
        outcome = self.outcomes.popleft() if self.outcomes else None
        if isinstance(outcome, Exception):
            raise outcome
        self.sent.append(message)
        identifier = message.message_id or len(self.sent)
        self.messages[(message.chat_id, identifier)] = message
        return identifier

    async def delete_message(self, chat_id, message_id):
        self.delete_attempts.append((chat_id, message_id))
        outcome = self.delete_outcomes.popleft() if self.delete_outcomes else None
        if isinstance(outcome, Exception):
            raise outcome
        if (chat_id, message_id) not in self.deleted:
            self.deleted.append((chat_id, message_id))

    async def answer_callback(self, identifier, reason):
        self.answers.append((identifier, reason))


class TelegramTransport:
    def __init__(self, bot: Bot):
        self.bot = bot

    async def get_updates(self, offset, limit=100):
        try:
            return await self.bot.get_updates(
                offset=offset,
                timeout=25,
                limit=limit,
                allowed_updates=["message", "callback_query"],
            )
        except Exception:
            raise SafeError("Не удалось получить обновления Telegram.") from None

    async def send(self, message):
        try:
            markup = (
                InlineKeyboardMarkup.model_validate(message.keyboard)
                if message.keyboard
                else (menu_keyboard() if message.menu else None)
            )
            if message.document is not None:
                result = await self.bot.send_document(
                    chat_id=message.chat_id,
                    document=BufferedInputFile(
                        message.document, filename=message.filename
                    ),
                    caption=message.text,
                    request_timeout=10,
                )
            elif message.photo is not None:
                result = await self.bot.send_photo(
                    chat_id=message.chat_id,
                    photo=BufferedInputFile(message.photo, filename="progress.png"),
                    caption=message.text,
                    request_timeout=10,
                )
            elif message.message_id is not None and message.keyboard_only:
                result = await self.bot.edit_message_reply_markup(
                    chat_id=message.chat_id,
                    message_id=message.message_id,
                    reply_markup=markup,
                    request_timeout=10,
                )
            elif message.message_id is not None:
                result = await self.bot.edit_message_text(
                    chat_id=message.chat_id,
                    message_id=message.message_id,
                    text=message.text,
                    entities=[MessageEntity.model_validate(e) for e in message.entities]
                    if message.entities
                    else None,
                    reply_markup=markup,
                    request_timeout=10,
                )
            else:
                result = await self.bot.send_message(
                    chat_id=message.chat_id,
                    text=message.text,
                    entities=[MessageEntity.model_validate(e) for e in message.entities]
                    if message.entities
                    else None,
                    reply_markup=markup,
                    request_timeout=10,
                )
            return (
                result.message_id
                if hasattr(result, "message_id")
                else message.message_id
            )
        except TelegramRetryAfter as error:
            raise TemporaryRefusal(error.retry_after) from None
        except TelegramBadRequest as error:
            if (
                message.message_id is not None
                and "message is not modified" in error.message.lower()
            ):
                return message.message_id
            raise PermanentRefusal() from None
        except (
            TelegramForbiddenError,
            TelegramNotFound,
            TelegramConflictError,
            TelegramUnauthorizedError,
            TelegramEntityTooLarge,
            TelegramMigrateToChat,
        ):
            # Не переносим личную адресацию на migrate_to_chat_id из ответа API.
            raise PermanentRefusal() from None
        except (TelegramNetworkError, TelegramServerError):
            raise UnknownDelivery() from None
        except TelegramAPIError:
            raise PermanentRefusal() from None
        except Exception:
            # Сетевые ошибки, 5xx и неожиданные ответы могли случиться после отправки.
            raise UnknownDelivery() from None

    async def delete_message(self, chat_id, message_id):
        try:
            result = await self.bot.delete_message(
                chat_id=chat_id, message_id=message_id, request_timeout=10
            )
            if result is not True:
                raise UnknownDelivery()
        except TelegramRetryAfter as error:
            raise TemporaryRefusal(error.retry_after) from None
        except TelegramBadRequest as error:
            # Повтор после потерянного ответа безопасен: нужного сообщения уже нет.
            if "message to delete not found" in error.message.lower():
                return
            raise PermanentRefusal() from None
        except (TelegramNetworkError, TelegramServerError):
            raise UnknownDelivery() from None
        except TelegramAPIError:
            # Включая запрет, возраст, неверный токен и миграцию: адрес не меняется.
            raise PermanentRefusal() from None
        except Exception:
            raise UnknownDelivery() from None

    async def answer_callback(self, identifier, reason):
        if reason == "account.deleted":
            await self.bot.answer_callback_query(
                identifier, text="Данные удалены. /start — начать заново."
            )
            return
        message = (
            "Откройте актуальную карточку."
            if reason
            in (
                "stale",
                "validation",
                "error",
                "unsupported",
                "private_only",
                "identity_mismatch",
            )
            else "Готово"
        )
        busy = reason == "workout.actual_busy"
        if busy:
            message = "Ввод открыт у другого упражнения. Завершите или отмените его."
        try:
            await self.bot.answer_callback_query(
                callback_query_id=identifier,
                text=message,
                show_alert=busy,
                request_timeout=2,
            )
        except Exception:
            raise SafeError("Не удалось подтвердить кнопку Telegram.") from None
