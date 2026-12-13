from uuid import uuid4

from gymbot.storage.schema import event


async def write_event(
    connection,
    *,
    bot_id,
    kind,
    source,
    now,
    outcome,
    reason,
    owner_id=None,
    update_id=None,
    received_at=None,
    context=None,
):
    event_id = uuid4()
    await connection.execute(
        event.insert().values(
            id=event_id,
            schema_version=1,
            type=kind,
            source=source,
            bot_id=bot_id,
            owner_id=owner_id,
            update_id=update_id,
            received_at=received_at or now,
            processed_at=now,
            outcome=outcome,
            reason=reason,
            context=context or {},
        )
    )
    return event_id
