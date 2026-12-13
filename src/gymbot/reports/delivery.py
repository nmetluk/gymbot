"""Единственный итог закрытия и привязанный вход в полный актуальный отчёт."""

import secrets

from gymbot.storage.schema import notification_key, outbox
from gymbot.telegram.button_labels import button_label
from gymbot.telegram.catalog_ui import home_link


async def enqueue(
    connection, *, bot_id, owner_id, chat_id, event_id, epoch, now, work_id, text
):
    token = "v1.t." + secrets.token_urlsafe(16)
    home_token = "v1.t.h." + secrets.token_urlsafe(16)
    body, entities = text
    job_id = await connection.scalar(
        outbox.insert()
        .values(
            event_id=event_id,
            bot_id=bot_id,
            chat_id=chat_id,
            semantic_key=f"summary:{work_id}",
            kind="summary",
            workout_id=work_id,
            text=body,
            entities=entities,
            keyboard={
                "inline_keyboard": [
                    [
                        {
                            "text": button_label("Весь результат", "r_result"),
                            "callback_data": token,
                        },
                        {"text": home_link().display_text, "callback_data": home_token},
                    ]
                ]
            },
            available_at=now,
            delivery_epoch=epoch,
        )
        .returning(outbox.c.id)
    )
    await connection.execute(
        notification_key.insert(),
        [
            dict(
                token=key,
                owner_id=owner_id,
                workout_id=work_id,
                outbox_id=job_id,
                chat_id=chat_id,
            )
            for key in (token, home_token)
        ],
    )
