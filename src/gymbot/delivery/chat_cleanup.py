"""Адреса для уборки берём только из квитанций первой отправки, никогда из edit."""

import sqlalchemy as sa


async def enqueue(
    c,
    *,
    bot_id,
    chat_id,
    event_id,
    epoch,
    now,
    work_id=None,
    panel_id=None,
    historical=False,
):
    if panel_id is not None:
        scope = """
            JOIN catalog_card p ON p.id=o.card_id AND p.owner_id=e.owner_id
                AND p.chat_id=o.chat_id
            WHERE o.kind='message' AND p.id=:panel AND p.generation>o.card_generation
                AND p.message_id IS NOT NULL AND p.message_id<>o.message_id
        """
    else:
        scope = """
            JOIN work_card p ON p.id=o.work_card_id AND p.owner_id=e.owner_id
                AND p.chat_id=o.chat_id
            JOIN work_slot s ON s.id=p.slot_id AND s.owner_id=p.owner_id
            JOIN workout w ON w.id=s.workout_id AND w.id=o.workout_id
                AND w.owner_id=p.owner_id
            WHERE o.kind='card' AND w.status IN ('completed','interrupted')
                AND EXISTS (SELECT 1 FROM outbox summary
                    WHERE summary.workout_id=w.id AND summary.bot_id=o.bot_id
                    AND summary.chat_id=o.chat_id
                    AND summary.delivery_epoch=o.delivery_epoch
                    AND summary.kind='summary' AND summary.status='sent'
                    AND summary.message_id IS NOT NULL)
        """
        if not historical:
            scope += " AND w.id=:work"
    # На /start LIMIT применяется после исключения уже обработанных адресов.
    await c.execute(
        sa.text(
            """
            INSERT INTO outbox (event_id, bot_id, chat_id, semantic_key, kind,
                target_message_id, text, available_at, delete_before, delivery_epoch)
            SELECT :event, o.bot_id, o.chat_id, key.value, 'delete_bot',
                o.message_id, '', :now, e.processed_at + interval '48 hours', :epoch
            FROM outbox o JOIN event e ON e.id=o.event_id AND e.bot_id=o.bot_id
            JOIN account a ON a.id=e.owner_id AND a.private_chat_id=o.chat_id
            CROSS JOIN LATERAL (SELECT concat('delete-bot:',o.bot_id,':',o.chat_id,
                ':',o.delivery_epoch,':',o.message_id) AS value) key
            """
            + scope
            + """
            AND o.bot_id=:bot AND o.chat_id=:chat AND o.delivery_epoch=:epoch
            AND EXISTS (SELECT 1 FROM poll_cursor pc WHERE pc.bot_id=o.bot_id
                AND pc.delivery_epoch=o.delivery_epoch)
            AND o.target_message_id IS NULL AND o.message_id>0
            AND e.processed_at + interval '48 hours' > :now
            AND NOT EXISTS (SELECT 1 FROM outbox d WHERE d.semantic_key=key.value)
            ORDER BY o.id
            """
            + (" LIMIT 20" if historical else "")
            + " ON CONFLICT (semantic_key) DO NOTHING"
        ),
        dict(
            event=event_id,
            bot=bot_id,
            chat=chat_id,
            epoch=epoch,
            now=now,
            panel=panel_id,
            work=work_id,
        ),
    )


async def after_delivery(c, job, now):
    await enqueue(
        c,
        bot_id=job["bot_id"],
        chat_id=job["chat_id"],
        event_id=job["event_id"],
        epoch=job["delivery_epoch"],
        now=now,
        work_id=job["workout_id"],
        panel_id=job["card_id"],
    )
