"""Единственный итог закрытия и привязанный вход в полный актуальный отчёт."""

import secrets

from gymbot.storage.schema import notification_key, outbox
from gymbot.telegram.button_labels import button_label
from gymbot.telegram.text_pages import pages


async def enqueue(
    connection, *, bot_id, owner_id, chat_id, event_id, epoch, now, work_id, text
):
    token = "v1.t." + secrets.token_urlsafe(16)
    job_id = await connection.scalar(
        outbox.insert()
        .values(
            event_id=event_id,
            bot_id=bot_id,
            chat_id=chat_id,
            semantic_key=f"summary:{work_id}",
            kind="summary",
            workout_id=work_id,
            text=pages(text)[0] + "\nПолный результат: /result",
            keyboard={
                "inline_keyboard": [
                    [
                        {
                            "text": button_label("Весь результат", "r_result"),
                            "callback_data": token,
                        }
                    ]
                ]
            },
            available_at=now,
            delivery_epoch=epoch,
        )
        .returning(outbox.c.id)
    )
    await connection.execute(
        notification_key.insert().values(
            token=token,
            owner_id=owner_id,
            workout_id=work_id,
            outbox_id=job_id,
            chat_id=chat_id,
        )
    )
