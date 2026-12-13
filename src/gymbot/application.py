"""Одна транзакция команды; тот же путь используется poller и синтетикой."""

from datetime import timedelta
from uuid import uuid4

import sqlalchemy as sa
from aiogram.types import Update
from sqlalchemy.dialects.postgresql import insert

from gymbot.clock import SystemClock
from gymbot.safety import Code, Outcome, emit, protected
from gymbot.storage.events import write_event
from gymbot.storage.schema import account, dialog, outbox, poll_cursor, processed_update
from gymbot.telegram.messages import (
    EMPTY_PLAN,
    INTRODUCTION,
    MENU,
    NOT_READY,
    PRIVATE_ONLY,
)

# Telegram может переиспользовать ID спустя неделю по своему времени.
# Получение могло запоздать до 24 ч; ещё сутки запаса покрывают long polling
# (25 с) и обработку пакета. Не выводим возраст обновления из message.date.
POLL_IDLE_RESET_AFTER = timedelta(days=5)


class Application:
    def __init__(self, engine, bot_id: int, clock=None):
        self.engine = engine
        self.bot_id = bot_id
        self.clock = clock or SystemClock()

    async def _cursor(self, connection):
        await connection.execute(
            insert(poll_cursor).values(bot_id=self.bot_id).on_conflict_do_nothing()
        )
        return (
            (
                await connection.execute(
                    sa.select(poll_cursor)
                    .where(poll_cursor.c.bot_id == self.bot_id)
                    .with_for_update()
                )
            )
            .mappings()
            .one()
        )

    @protected(Code.POLL)
    async def offset(self):
        async with self.engine.begin() as connection:
            cursor = await self._cursor(connection)
            if (
                cursor["last_received_at"] is not None
                and self.clock.now() - cursor["last_received_at"]
                > POLL_IDLE_RESET_AFTER
            ):
                # После долгого простоя Telegram может начать с меньшего update_id.
                await connection.execute(
                    processed_update.delete().where(
                        processed_update.c.bot_id == self.bot_id
                    )
                )
                await connection.execute(
                    poll_cursor.update()
                    .where(poll_cursor.c.bot_id == self.bot_id)
                    .values(next_offset=None, last_received_at=None)
                )
                return None
            return cursor["next_offset"]

    @protected(Code.INPUT)
    async def process_update(self, payload, *, received_at=None):
        update = (
            payload if isinstance(payload, Update) else Update.model_validate(payload)
        )
        received_at = received_at or self.clock.now()
        now = self.clock.now()
        async with self.engine.begin() as connection:
            cursor = await self._cursor(connection)
            claimed = await connection.scalar(
                insert(processed_update)
                .values(
                    bot_id=self.bot_id,
                    update_id=update.update_id,
                    received_at=received_at,
                    processed_at=now,
                )
                .on_conflict_do_nothing()
                .returning(processed_update.c.update_id)
            )
            if claimed is None:
                owner_id = await connection.scalar(
                    sa.select(processed_update.c.owner_id).where(
                        processed_update.c.bot_id == self.bot_id,
                        processed_update.c.update_id == update.update_id,
                    )
                )
                await write_event(
                    connection,
                    bot_id=self.bot_id,
                    kind="update.duplicate",
                    source="telegram",
                    now=now,
                    owner_id=owner_id,
                    update_id=update.update_id,
                    received_at=received_at,
                    outcome="rejected",
                    reason="duplicate",
                )
                return "duplicate"

            owner_id = None
            response = None
            show_menu = False
            reason = "unsupported"
            message = update.message
            if message and message.from_user and not message.from_user.is_bot:
                if message.chat.type != "private":
                    reason, response = "private_only", PRIVATE_ONLY
                elif message.chat.id != message.from_user.id:
                    reason = "identity_mismatch"
                else:
                    owner_id = await connection.scalar(
                        insert(account)
                        .values(
                            id=uuid4(),
                            telegram_user_id=message.from_user.id,
                            private_chat_id=message.chat.id,
                            created_at=now,
                        )
                        .on_conflict_do_nothing(
                            index_elements=[account.c.telegram_user_id]
                        )
                        .returning(account.c.id)
                    )
                    first = owner_id is not None
                    if not first:
                        owner_id = await connection.scalar(
                            sa.select(account.c.id).where(
                                account.c.telegram_user_id == message.from_user.id
                            )
                        )
                    text = message.text or ""
                    command = text.split(" ", 1)[0]
                    if command == "/start":
                        reason, response, show_menu = (
                            "start",
                            MENU,
                            True,
                        )
                    elif command == "/train" or text == "Начать тренировку":
                        reason, response = "empty_plan", EMPTY_PLAN
                    else:
                        reason, response = "not_available", NOT_READY
                    if first:
                        response = INTRODUCTION + response
                    await connection.execute(
                        insert(dialog)
                        .values(
                            owner_id=owner_id,
                            chat_id=message.chat.id,
                            step="menu",
                        )
                        .on_conflict_do_update(
                            index_elements=[dialog.c.owner_id],
                            set_={
                                "step": "menu",
                                "version": dialog.c.version + 1,
                            },
                        )
                    )
                    await connection.execute(
                        processed_update.update()
                        .where(
                            processed_update.c.bot_id == self.bot_id,
                            processed_update.c.update_id == update.update_id,
                        )
                        .values(owner_id=owner_id)
                    )

            event_id = await write_event(
                connection,
                bot_id=self.bot_id,
                kind="update.received",
                source="telegram",
                now=now,
                owner_id=owner_id,
                update_id=update.update_id,
                received_at=received_at,
                outcome="accepted" if owner_id else "rejected",
                reason=reason,
            )
            if response is not None:
                await connection.execute(
                    outbox.insert().values(
                        event_id=event_id,
                        bot_id=self.bot_id,
                        chat_id=message.chat.id,
                        semantic_key=f"reply:{event_id}",
                        text=response,
                        menu=show_menu,
                        available_at=now,
                        delivery_epoch=cursor["delivery_epoch"],
                    )
                )
            await connection.execute(
                poll_cursor.update()
                .where(poll_cursor.c.bot_id == self.bot_id)
                .values(
                    next_offset=max(cursor["next_offset"] or 0, update.update_id + 1),
                    last_received_at=received_at,
                )
            )
        emit(Code.INPUT, Outcome.OK)
        return reason
