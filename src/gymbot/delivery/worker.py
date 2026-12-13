import asyncio
from datetime import timedelta
from uuid import uuid4

import sqlalchemy as sa

from gymbot.clock import SystemClock
from gymbot.safety import Code, Outcome, emit, protected
from gymbot.storage.events import write_event
from gymbot.storage.schema import card, event, outbox, poll_cursor, work_card
from gymbot.telegram.transport import Outgoing, PermanentRefusal, TemporaryRefusal


class Worker:
    def __init__(self, engine, bot_id, transport, clock=None):
        self.engine, self.bot_id, self.transport = engine, bot_id, transport
        self.clock = clock or SystemClock()

    async def _record(self, connection, job, status):
        original = (
            (
                await connection.execute(
                    sa.select(event).where(event.c.id == job["event_id"])
                )
            )
            .mappings()
            .one()
        )
        await write_event(
            connection,
            bot_id=self.bot_id,
            kind=f"delivery.{status}",
            source="worker",
            now=self.clock.now(),
            outcome=status,
            reason="transport",
            owner_id=original["owner_id"],
            update_id=original["update_id"],
        )

    async def _claim(self):
        now = self.clock.now()
        async with self.engine.begin() as connection:
            expired = (
                (
                    await connection.execute(
                        sa.select(outbox)
                        .where(
                            outbox.c.bot_id == self.bot_id,
                            outbox.c.status == "sending",
                            outbox.c.lease_until <= now,
                        )
                        .with_for_update(skip_locked=True)
                    )
                )
                .mappings()
                .all()
            )
            for job in expired:
                await connection.execute(
                    outbox.update()
                    .where(outbox.c.id == job["id"])
                    .values(
                        status="uncertain",
                        lease_token=None,
                        lease_until=None,
                    )
                )
                await self._record(connection, job, "uncertain")
            previous = outbox.alias("previous")
            # Не обходить более раннее незавершённое сообщение в том же чате.
            blocked = sa.exists(
                sa.select(previous.c.id).where(
                    previous.c.bot_id == outbox.c.bot_id,
                    previous.c.chat_id == outbox.c.chat_id,
                    previous.c.id < outbox.c.id,
                    sa.or_(
                        previous.c.status.in_(["queued", "retry", "sending"]),
                        previous.c.available_at > now,
                    ),
                )
            )
            epoch = (
                sa.select(poll_cursor.c.delivery_epoch)
                .where(poll_cursor.c.bot_id == self.bot_id)
                .scalar_subquery()
            )
            job = (
                (
                    await connection.execute(
                        sa.select(outbox)
                        .where(
                            outbox.c.bot_id == self.bot_id,
                            outbox.c.delivery_epoch == epoch,
                            outbox.c.status.in_(["queued", "retry"]),
                            outbox.c.available_at <= now,
                            ~blocked,
                        )
                        .order_by(outbox.c.id)
                        .limit(1)
                        .with_for_update(skip_locked=True)
                    )
                )
                .mappings()
                .first()
            )
            if job is None:
                return None
            bound_message_id = None
            if job["card_id"] or job["work_card_id"]:
                panel_table = work_card if job["work_card_id"] else card
                panel_id = job["work_card_id"] or job["card_id"]
                panel = (
                    (
                        await connection.execute(
                            sa.select(panel_table)
                            .where(panel_table.c.id == panel_id)
                            .with_for_update()
                        )
                    )
                    .mappings()
                    .one()
                )
                if (
                    job["work_card_id"]
                    and panel["generation"] != job["card_generation"]
                ):
                    await connection.execute(
                        outbox.update()
                        .where(outbox.c.id == job["id"])
                        .values(status="failed")
                    )
                    return dict(skipped=True)
                bound_message_id = panel["message_id"]
            token = uuid4()
            await connection.execute(
                outbox.update()
                .where(outbox.c.id == job["id"])
                .values(
                    status="sending",
                    attempts=outbox.c.attempts + 1,
                    lease_token=token,
                    lease_until=now + timedelta(seconds=30),
                )
            )
            await self._record(connection, job, "attempt")
            return dict(
                job,
                lease_token=token,
                attempts=job["attempts"] + 1,
                bound_message_id=bound_message_id,
            )

    @protected(Code.DELIVERY)
    async def run_once(self):
        job = await self._claim()
        if job is None:
            return False
        if job.get("skipped"):
            return True
        message_id, delay = None, 1
        try:
            message_id = await asyncio.wait_for(
                self.transport.send(
                    Outgoing(
                        job["chat_id"],
                        job["text"],
                        job["menu"],
                        job["keyboard"],
                        job["bound_message_id"],
                        job["entities"],
                    )
                ),
                timeout=10,
            )
            if not isinstance(message_id, int) or message_id <= 0:
                raise ValueError
            status = "sent"
        except TemporaryRefusal as error:
            status = "retry" if job["attempts"] < 5 else "failed"
            delay = max(error.retry_after, min(2 ** job["attempts"], 30))
        except PermanentRefusal:
            status = "failed"
        except Exception:
            status = (
                "retry"
                if job["bound_message_id"] and job["attempts"] < 5
                else "uncertain"
            )
            delay = min(2 ** job["attempts"], 30)
        now = self.clock.now()
        async with self.engine.begin() as connection:
            current = (
                (
                    await connection.execute(
                        sa.select(outbox)
                        .where(
                            outbox.c.id == job["id"],
                            outbox.c.status == "sending",
                            outbox.c.lease_token == job["lease_token"],
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if current is None:
                return True  # прежняя аренда уже не имеет права подтверждать доставку
            if current["lease_until"] <= now:
                status, message_id = "uncertain", None
            await connection.execute(
                outbox.update()
                .where(outbox.c.id == job["id"])
                .values(
                    status=status,
                    message_id=message_id,
                    lease_token=None,
                    lease_until=None,
                    available_at=now + timedelta(seconds=delay),
                )
            )
            if status == "sent" and (job["card_id"] or job["work_card_id"]):
                panel_table = work_card if job["work_card_id"] else card
                panel_id = job["work_card_id"] or job["card_id"]
                await connection.execute(
                    panel_table.update()
                    .where(
                        panel_table.c.id == panel_id,
                        panel_table.c.generation == job["card_generation"],
                        panel_table.c.message_id.is_(None),
                    )
                    .values(message_id=message_id)
                )
            await self._record(connection, job, status)
        emit(
            Code.DELIVERY,
            Outcome.RETRY
            if status == "retry"
            else Outcome.UNCERTAIN
            if status == "uncertain"
            else Outcome.OK
            if status == "sent"
            else Outcome.REJECTED,
        )
        return True
