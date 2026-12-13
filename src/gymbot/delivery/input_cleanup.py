"""Намерение создаётся в той же транзакции, сеть доступна только worker после commit."""

from datetime import timedelta

from gymbot.storage.schema import outbox

REJECTED = frozenset(
    {
        "stale",
        "validation",
        "unsupported",
        "unsupported_type",
        "private_only",
        "identity_mismatch",
        "not_available",
    }
)


async def enqueue(
    c, *, message, callback, reason, owner_id, bot_id, event_id, epoch, now
):
    if (
        callback is not None
        or owner_id is None
        or reason in REJECTED
        or message is None
        or message.text is None
        or message.chat.type != "private"
        or message.chat.id <= 0
        or message.from_user is None
        or message.from_user.is_bot
        or message.from_user.id != message.chat.id
        or message.message_id <= 0
    ):
        return
    await c.execute(
        outbox.insert().values(
            event_id=event_id,
            bot_id=bot_id,
            chat_id=message.chat.id,
            semantic_key=f"delete-input:{event_id}",
            kind="delete_input",
            text="",
            target_message_id=message.message_id,
            available_at=now,
            delete_before=min(
                message.date + timedelta(hours=48), now + timedelta(hours=48)
            ),
            delivery_epoch=epoch,
        )
    )
