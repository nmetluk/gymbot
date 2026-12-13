import asyncio
import inspect
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from gymbot.delivery.worker import Worker
from gymbot.storage.schema import account, event, outbox, poll_cursor, work_timer
from gymbot.telegram.transport import MemoryTransport
from tests.integration.admission import admitted_claim
from tests.integration.test_delivery import DeliveryClient, rows
from tests.integration.test_retry_gate import BOT, seed


class Clock:
    def __init__(self):
        self.value = datetime.now(UTC)

    def now(self):
        return self.value


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["cancel", "expiry"])
async def test_competing_unadmitted_job_is_not_lost(database, stop):
    await seed(database)
    clock = Clock()
    entered, finish_a = asyncio.Event(), asyncio.Event()
    tx = MemoryTransport()
    real_send = tx.send

    async def hold(msg):
        if msg.chat_id == 1101:
            entered.set()
            await finish_a.wait()
        return await real_send(msg)

    tx.send = hold
    first, second = [Worker(database, BOT, tx, clock) for _ in range(2)]
    await first.start()
    await second.start()
    p = asyncio.create_task(first.run_once())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        clock.value += timedelta(seconds=1)
        if stop == "cancel":
            rejected = asyncio.Event()

            async def delay_return(*args):
                rejected.set()
                await asyncio.Event().wait()

            second._return_unstarted = delay_return
            q = asyncio.create_task(second.run_once())
            await asyncio.wait_for(rejected.wait(), 2)
            q.cancel()
            await asyncio.gather(q, return_exceptions=True)
            assert not any(m.chat_id == 1102 for m in tx.sent)
            finish_a.set()
            await p
            clock.value += timedelta(seconds=31)
        else:
            # Claims may wait outside the dispatch gate for slow SQL/pool consumers.
            claimed = asyncio.Event()
            release = asyncio.Event()
            orig = second._preflight

            async def wait_preflight(job):
                frame = await orig(job)
                claimed.set()
                await release.wait()
                return frame

            second._preflight = wait_preflight
            q = asyncio.create_task(second.run_once())
            await asyncio.wait_for(claimed.wait(), 2)
            finish_a.set()
            await p
            clock.value += timedelta(seconds=31)
            await first.run_once()
            release.set()
            await q
        for _ in range(3):
            await first.run_once()
            clock.value += timedelta(seconds=2)
        async with database.connect() as c:
            row = (
                await c.execute(
                    sa.select(outbox.c.status, outbox.c.attempts).where(
                        outbox.c.chat_id == 1102
                    )
                )
            ).one()
        assert row == ("sent", 1) and sum(m.chat_id == 1102 for m in tx.sent) == 1, row
    finally:
        finish_a.set()
        await asyncio.gather(p, return_exceptions=True)
        await first.close()
        await second.close()


@pytest.mark.asyncio
async def test_busy_rejections_do_not_journal_external_attempts(database):
    await seed(database)
    clock = Clock()
    tx = MemoryTransport()
    first, second = [Worker(database, BOT, tx, clock) for _ in range(2)]
    await first.start()
    await second.start()
    try:
        assert await first.lifecycle.acquire_send()
        for _ in range(4):
            await second.run_once()
            clock.value += timedelta(milliseconds=100)
        async with database.connect() as c:
            timeline = (
                await c.execute(
                    sa.select(event.c.type, event.c.reason).where(
                        event.c.source == "worker"
                    )
                )
            ).all()
            counts = (
                (
                    await c.execute(
                        sa.select(outbox.c.attempts).where(
                            outbox.c.semantic_key.like("independent:%")
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert not tx.sent and counts == [0, 0]
        assert not [e for e in timeline if e.type == "delivery.attempt"], timeline
    finally:
        await first.close()
        await second.close()


@pytest.mark.asyncio
async def test_no_external_timer_attempt_before_expiry_can_be_delivered(database):
    ui = DeliveryClient(database)
    await ui.build((("15", "12"),))
    async with database.begin() as conn:
        await conn.execute(account.update().values(rest_seconds=60))
    await ui.launch()
    await ui.press(1, "→ 1.")
    timer = (await rows(database, work_timer))[0]
    other = Worker(database, 999, ui.transport, ui.clock)
    await other.start()
    preflight = other._preflight
    waiting, release = asyncio.Event(), asyncio.Event()

    async def hold(job):
        frame = await preflight(job)
        if frame and frame["kind"] == "timer":
            waiting.set()
            await release.wait()
        return frame

    other._preflight = hold
    ui.clock.value = timer["due_at"]
    pending = asyncio.create_task(other.run_once())
    try:
        await asyncio.wait_for(waiting.wait(), 3)
        ui.clock.value += timedelta(seconds=31)
        await ui.worker.run_once()
        release.set()
        await pending
        for _ in range(3):
            ui.clock.value += timedelta(seconds=2)
            await ui.worker.run_once()
        current = (await rows(database, work_timer))[0]
        jobs = [row for row in await rows(database, outbox) if row["kind"] == "timer"]
        assert sum(m.text == "Время отдыха истекло" for m in ui.transport.sent) == 1, (
            current["status"],
            [(j["status"], j["attempts"]) for j in jobs],
        )
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)
        await other.close()
        await ui.worker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("delay", ["during_guard", "before_guard"])
async def test_last_guard_check_uses_fresh_lease_clock(database, monkeypatch, delay):
    await seed(database)
    clock, tx = Clock(), MemoryTransport()
    worker = Worker(database, BOT, tx, clock)
    entered, go = asyncio.Event(), asyncio.Event()
    real = AsyncConnection.scalar

    async def hold(c, statement, *args, **kwargs):
        if (
            delay == "during_guard"
            and "poll_cursor.delivery_epoch" in str(statement)
            and any(f.function == "_deliver" for f in inspect.stack())
        ):
            entered.set()
            await go.wait()
        return await real(c, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncConnection, "scalar", hold)
    if delay == "before_guard":
        real_deliver = worker._deliver

        async def hold_delivery(job):
            entered.set()
            await go.wait()
            return await real_deliver(job)

        monkeypatch.setattr(worker, "_deliver", hold_delivery)
    task = asyncio.create_task(worker.run_once())
    try:
        await asyncio.wait_for(entered.wait(), 3)
        clock.value += timedelta(seconds=31)
        go.set()
        await task
        assert not tx.sent
        async with database.connect() as c:
            job = (
                (await c.execute(sa.select(outbox).where(outbox.c.chat_id == 1101)))
                .mappings()
                .one()
            )
        assert job["status"] == "retry"
        assert job["lease_token"] is None
        # Допуск был записан, но истёк до transport; повтор остаётся возможным.
        clock.value += timedelta(seconds=1)
        assert await worker.run_once()
        clock.value += timedelta(seconds=1)
        assert await worker.run_once()
        assert [msg.chat_id for msg in tx.sent].count(1101) == 1
    finally:
        go.set()
        await asyncio.gather(task, return_exceptions=True)
        await worker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", ["lease", "epoch"])
async def test_untransmitted_return_preserves_new_authority(database, replacement):
    await seed(database)
    worker = Worker(database, BOT, MemoryTransport(), Clock())
    try:
        await worker.start()
        claimed = await worker._claim()
        admitted = await admitted_claim(worker, claimed)
        changed = (
            dict(lease_token=uuid4())
            if replacement == "lease"
            else dict(delivery_epoch=admitted["delivery_epoch"] + 1)
        )
        async with database.begin() as c:
            if replacement == "epoch":
                await c.execute(
                    poll_cursor.update()
                    .where(poll_cursor.c.bot_id == BOT)
                    .values(delivery_epoch=changed["delivery_epoch"])
                )
            await c.execute(
                outbox.update().where(outbox.c.id == admitted["id"]).values(**changed)
            )
        await worker._release_untransmitted(admitted)
        async with database.connect() as c:
            current = (
                (
                    await c.execute(
                        sa.select(outbox).where(outbox.c.id == admitted["id"])
                    )
                )
                .mappings()
                .one()
            )
        assert current["status"] == "sending"
        assert all(current[key] == value for key, value in changed.items())
    finally:
        await worker.close()
