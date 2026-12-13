from uuid import uuid4

from gymbot.safety import correlation_id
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
    workout_change=None,
    correlation=None,
):
    event_id = uuid4()
    await connection.execute(
        event.insert().values(
            id=event_id,
            correlation_id=correlation or correlation_id(),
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
            workout_id=workout_change[0] if workout_change else None,
            workout_seq=workout_change[1] if workout_change else None,
        )
    )
    return event_id
