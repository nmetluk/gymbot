"""GYM-012: межпроцессные регрессии аудита, отмена и владение отправкой."""

import asyncio
import inspect
import multiprocessing
import os
import time
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from gymbot.__main__ import synthetic_update
from gymbot.application import Application
from gymbot.delivery.worker import Worker
from gymbot.runtime import create_event_loop
from gymbot.storage.database import make_engine
from gymbot.storage.schema import delivery_budget, event, outbox
from gymbot.telegram.transport import MemoryTransport, TemporaryRefusal

BOT = 999


def child(
    url,
    schema,
    role,
    start_release,
    after_preflight,
    go_after_preflight,
    entered_send,
    release_send,
    done,
    results,
):
    class Wire(MemoryTransport):
        async def send(self, message):
            entered_send.set()
            results.put(("request", role, message.chat_id, time.monotonic()))
            if role == "A":
                if not await asyncio.to_thread(release_send.wait, 8):
                    raise AssertionError("release delivery")
                results.put(("429", role, message.chat_id, time.monotonic()))
                raise TemporaryRefusal(60)
            return 500 + message.chat_id

    async def drive():
        eng = make_engine(url, options=f"-csearch_path={schema}")
        w = Worker(eng, BOT, Wire())
        orig = w._preflight

        async def checkpoint(job):
            frame = await orig(job)
            if role == "B" and frame is not None:
                after_preflight.set()
                if not await asyncio.to_thread(go_after_preflight.wait, 8):
                    raise AssertionError("release preflight")
            return frame

        w._preflight = checkpoint
        try:
            await w.start()
            results.put(("ready", role))
            if not await asyncio.to_thread(start_release.wait, 8):
                raise AssertionError("start worker")
            await w.run_once()
            results.put(("finish", role))
        except BaseException as exc:
            results.put(("exception", role, type(exc).__name__))
            raise
        finally:
            await w.close()
            await eng.dispose()
            done.set()

    asyncio.run(drive(), loop_factory=create_event_loop)


async def seed(db):
    await Application(db, BOT).process_update(synthetic_update())
    async with db.begin() as conn:
        source = await conn.scalar(sa.select(event.c.id).limit(1))
        await conn.execute(outbox.update().values(status="cancelled"))
        now = datetime.now(UTC) - timedelta(seconds=1)
        for chat in [1101, 1102]:
            await conn.execute(
                outbox.insert().values(
                    event_id=source,
                    semantic_key=f"independent:{chat}",
                    bot_id=BOT,
                    chat_id=chat,
                    text="Проверка доставки",
                    available_at=now,
                    delivery_epoch=1,
                )
            )
        return await conn.scalar(sa.text("select current_schema()"))


@pytest.mark.asyncio
async def test_two_processes_429_between_preflight_and_wire(database):
    schema = await seed(database)
    ctx = multiprocessing.get_context("spawn")
    q = ctx.Queue()
    pending = {}
    seen = []
    timeline = []
    for role in ["A", "B"]:
        starts, pf, proceed, sent, release, done = [ctx.Event() for _ in range(6)]
        proc = ctx.Process(
            target=child,
            args=(
                os.environ["GYMBOT_TEST_DATABASE_URL"],
                schema,
                role,
                starts,
                pf,
                proceed,
                sent,
                release,
                done,
                q,
            ),
        )
        proc.start()
        pending[role] = (starts, pf, proceed, sent, release, done, proc)
    a, b = pending["A"], pending["B"]
    try:
        for _ in range(2):
            seen.append(await asyncio.to_thread(q.get, True, 8))
        assert {tuple(m[:2]) for m in seen} == {("ready", "A"), ("ready", "B")}
        a[0].set()
        assert await asyncio.to_thread(a[3].wait, 5)
        await asyncio.sleep(0.075)
        b[0].set()
        # A fixed dispatcher may admit B only after A has completed.
        await asyncio.to_thread(b[1].wait, 0.65)
        a[4].set()
        assert await asyncio.to_thread(a[5].wait, 5)
        b[2].set()
        assert await asyncio.to_thread(b[5].wait, 5)
        for p in (a[6], b[6]):
            await asyncio.to_thread(p.join, 3)
            assert p.exitcode == 0
        while not q.empty():
            timeline.append(q.get(timeout=1))
        refused = next(m[3] for m in timeline if m[0] == "429")
        assert not [
            m for m in timeline if m[0] == "request" and refused < m[3] < refused + 60
        ], timeline
        async with database.begin() as conn:
            until = await conn.scalar(
                sa.select(delivery_budget.c.paused_until).where(
                    delivery_budget.c.chat_id == 0, delivery_budget.c.bot_id == BOT
                )
            )
            assert until > datetime.now(UTC) + timedelta(seconds=45)

        class Clock:
            def now(self):
                return until + timedelta(seconds=5)

        tx = MemoryTransport()
        worker = Worker(database, BOT, tx, Clock())
        try:
            await worker.run_once()
            async with database.begin() as conn:
                active = (
                    (
                        await conn.execute(
                            sa.select(outbox.c.status).where(
                                outbox.c.semantic_key.like("independent:%")
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert "sent" in active
        finally:
            await worker.close()
    finally:
        for entry in pending.values():
            for e in [entry[0], entry[2], entry[4]]:
                e.set()
            if entry[6].is_alive():
                entry[6].terminate()
            entry[6].join(3)


class Clock:
    def __init__(self):
        self.value = datetime.now(UTC)

    def now(self):
        return self.value


@pytest.mark.asyncio
async def test_cancel_after_external_request_never_replays_oneoff(database):
    await seed(database)
    entered = asyncio.Event()
    tx = MemoryTransport()
    original = tx.send

    async def accepted_then_cancel(msg):
        await original(msg)
        entered.set()
        await asyncio.Event().wait()

    tx.send = accepted_then_cancel
    clock = Clock()
    old = Worker(database, BOT, tx, clock)
    fresh = Worker(database, BOT, tx, clock)
    try:
        in_flight = asyncio.create_task(old.run_once())
        await asyncio.wait_for(entered.wait(), 4)
        in_flight.cancel()
        await asyncio.gather(in_flight, return_exceptions=True)
        tx.send = original
        # The cancelled caller's lifecycle remains open. Its dispatch
        # guard must stop excluding other chats before the lease expires.
        clock.value += timedelta(seconds=2)
        await asyncio.wait_for(fresh.run_once(), 4)
        assert [x.chat_id for x in tx.sent] == [1101, 1102]
        clock.value += timedelta(minutes=2)
        for _ in range(3):
            await asyncio.wait_for(fresh.run_once(), 4)
            clock.value += timedelta(seconds=2)
        assert [x.chat_id for x in tx.sent] == [1101, 1102]
        async with database.connect() as conn:
            states = (
                (
                    await conn.execute(
                        sa.select(outbox.c.status)
                        .where(outbox.c.semantic_key.like("independent:%"))
                        .order_by(outbox.c.id)
                    )
                )
                .scalars()
                .all()
            )
        assert states == ["uncertain", "sent"]
    finally:
        await old.close()
        await fresh.close()


@pytest.mark.asyncio
async def test_cancel_after_observed_429_preserves_pause(database):
    await seed(database)
    seen, allow_persist = asyncio.Event(), asyncio.Event()
    clock = Clock()
    tx = MemoryTransport(outcomes=[TemporaryRefusal(60)])
    old = Worker(database, BOT, tx, clock)
    fresh = Worker(database, BOT, tx, clock)
    finish = old._finish

    async def at_known_429(job, status, message_id, delay, **kwargs):
        if kwargs.get("pause"):
            seen.set()
            await allow_persist.wait()
        return await finish(job, status, message_id, delay, **kwargs)

    old._finish = at_known_429
    try:
        attempt = asyncio.create_task(old.run_once())
        await asyncio.wait_for(seen.wait(), 4)
        attempt.cancel()
        allow_persist.set()
        await asyncio.gather(attempt, return_exceptions=True)
        await old.close()
        clock.value += timedelta(seconds=3)
        await asyncio.wait_for(fresh.run_once(), 4)
        async with database.connect() as conn:
            until = await conn.scalar(
                sa.select(delivery_budget.c.paused_until).where(
                    delivery_budget.c.chat_id == 0, delivery_budget.c.bot_id == BOT
                )
            )
        assert not tx.sent and until >= clock.now() + timedelta(seconds=57), [
            item.chat_id for item in tx.sent
        ]
    finally:
        allow_persist.set()
        await old.close()
        await fresh.close()


@pytest.mark.asyncio
async def test_closed_lifecycle_after_preflight_does_not_send(database):
    await seed(database)
    clock = Clock()
    tx = MemoryTransport()
    worker = Worker(database, BOT, tx, clock)
    preflight = worker._preflight

    async def close_before_http(claim):
        result = await preflight(claim)
        if result is not None:
            await worker.lifecycle.connection.close()
        return result

    worker._preflight = close_before_http
    try:
        await worker.run_once()
        assert not tx.sent
    finally:
        await worker.close()


@pytest.mark.asyncio
async def test_http_holds_no_sql_transaction_and_does_not_block_business(database):
    await seed(database)
    entered, release = asyncio.Event(), asyncio.Event()
    clock = Clock()

    class BlockingWire(MemoryTransport):
        async def send(self, message):
            entered.set()
            await release.wait()
            return await super().send(message)

    wire = BlockingWire()
    first = Worker(database, BOT, wire, clock)
    second = Worker(database, BOT, wire, clock)
    task = asyncio.create_task(first.run_once())
    try:
        await asyncio.wait_for(entered.wait(), 4)
        async with database.connect() as c:
            state = (
                await c.execute(
                    sa.text(
                        "SELECT state,xact_start FROM pg_stat_activity WHERE pid=:pid"
                    ),
                    {"pid": first.lifecycle.backend_pid},
                )
            ).one()
        assert state == ("idle", None)
        assert first.lifecycle.connection.autocommit
        clock.value += timedelta(seconds=2)
        assert not await asyncio.wait_for(second.run_once(), 4)
        assert not wire.sent
        await asyncio.wait_for(
            Application(database, BOT, clock).process_update(
                synthetic_update(1003, 303)
            ),
            4,
        )
        release.set()
        assert await asyncio.wait_for(task, 4)
        assert not first.lifecycle.send_owned
        clock.value += timedelta(seconds=2)
        assert await second.run_once()
        assert [m.chat_id for m in wire.sent] == [1101, 1102]
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await first.close()
        await second.close()


@pytest.mark.asyncio
async def test_epoch_after_preflight_closes_permission_before_http(database):
    from gymbot.operations.recovery import fence

    await seed(database)
    clock = Clock()
    wire = MemoryTransport()
    old = Worker(database, BOT, wire, clock)
    fresh = Worker(database, BOT, wire, clock)
    preflight = old._preflight

    async def advance_epoch(job):
        frame = await preflight(job)
        if frame:
            await fence(database, clock.now())
        return frame

    old._preflight = advance_epoch
    try:
        assert not await old.run_once()
        assert not wire.sent and not old.lifecycle.send_owned
        assert old.fenced
        await Application(database, BOT, clock).process_update(
            synthetic_update(1003, 303)
        )
        clock.value += timedelta(seconds=2)
        assert await fresh.run_once()
        assert [m.chat_id for m in wire.sent] == [303]
    finally:
        await old.close()
        await fresh.close()


@pytest.mark.asyncio
async def test_known_429_cancel_keeps_correlated_finish_log(database, capsys):
    import json

    await seed(database)
    async with database.connect() as c:
        correlation = await c.scalar(sa.select(event.c.correlation_id).limit(1))
    capsys.readouterr()
    entered, release = asyncio.Event(), asyncio.Event()
    clock = Clock()
    wire = MemoryTransport(outcomes=[TemporaryRefusal(60)])
    worker = Worker(database, BOT, wire, clock)
    finish = worker._finish

    async def held_finish(*args, **kwargs):
        entered.set()
        await release.wait()
        return await finish(*args, **kwargs)

    worker._finish = held_finish
    task = asyncio.create_task(worker.run_once())
    try:
        await asyncio.wait_for(entered.wait(), 4)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        finished = [r for r in records if r["phase"] == "finish"]
        assert len(finished) == 1 and finished[0]["outcome"] == "retry"
        assert finished[0]["correlation_id"] == str(correlation)
        assert not worker.lifecycle.send_owned
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await worker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect", ["client", "database"])
async def test_loss_while_pool_epoch_read_pending(database, monkeypatch, disconnect):
    await seed(database)

    class Clock:
        value = datetime.now(UTC)

        def now(self):
            return self.value

    clock = Clock()
    old_wire = MemoryTransport()
    new_wire = MemoryTransport(outcomes=[TemporaryRefusal(60)])
    old, new = (
        Worker(database, BOT, old_wire, clock),
        Worker(database, BOT, new_wire, clock),
    )
    await old.start()
    await new.start()
    epoch_read, release = asyncio.Event(), asyncio.Event()
    real = AsyncConnection.scalar

    async def hold(conn, statement, *args, **kwargs):
        if (
            asyncio.current_task() is old_task
            and "poll_cursor.delivery_epoch" in str(statement)
            and any(f.function == "_deliver" for f in inspect.stack())
        ):
            epoch_read.set()
            await release.wait()
        return await real(conn, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncConnection, "scalar", hold)
    old_task = asyncio.create_task(old.run_once())
    try:
        # Final pre-HTTP permission check has verified the guard backend but
        # must still get the epoch from the independent business connection.
        await asyncio.wait_for(epoch_read.wait(), 4)
        if disconnect == "client":
            await old.lifecycle.connection.close()
        else:
            # Only the PID allocated to this test-owned worker.
            async with database.begin() as conn:
                stopped = await conn.scalar(
                    sa.select(
                        sa.func.pg_terminate_backend(old.lifecycle.backend_pid, 2000)
                    )
                )
                assert stopped
        clock.value += timedelta(seconds=2)
        assert await asyncio.wait_for(new.run_once(), 4)
        async with database.connect() as conn:
            until = await conn.scalar(
                sa.select(delivery_budget.c.paused_until).where(
                    delivery_budget.c.chat_id == 0, delivery_budget.c.bot_id == BOT
                )
            )
        assert until >= clock.now() + timedelta(seconds=60)
        release.set()
        await asyncio.wait_for(old_task, 4)
        assert not old_wire.sent
    finally:
        release.set()
        await asyncio.gather(old_task, return_exceptions=True)
        await old.close()
        await new.close()


@pytest.mark.asyncio
async def test_busy_or_paused_admission_refunds_unsent_attempt(database):
    await seed(database)
    clock = Clock()
    wire = MemoryTransport()
    worker = Worker(database, BOT, wire, clock)
    try:
        await worker.start()
        claimed = await worker._claim()
        prepared = await worker._preflight(claimed)
        until = clock.now() + timedelta(seconds=60)
        async with database.begin() as c:
            await c.execute(
                delivery_budget.update()
                .where(delivery_budget.c.bot_id == BOT, delivery_budget.c.chat_id == 0)
                .values(paused_until=until)
            )
        assert await worker.lifecycle.acquire_send()
        try:
            assert not await worker._admit(prepared)
        finally:
            await worker.lifecycle.release_send()
        async with database.connect() as c:
            job = (
                (await c.execute(sa.select(outbox).where(outbox.c.id == claimed["id"])))
                .mappings()
                .one()
            )
        assert job["status"] == "queued" and job["attempts"] == 0
        assert job["lease_token"] is None and job["available_at"] >= until
        assert not wire.sent
        clock.value = until + timedelta(seconds=1)
        assert await worker.run_once()
        assert wire.sent
    finally:
        await worker.close()


@pytest.mark.asyncio
async def test_normal_finish_releases_send_gate_and_global_budget(database):
    await seed(database)
    clock = Clock()
    wire = MemoryTransport()
    first, second = (
        Worker(database, BOT, wire, clock),
        Worker(database, BOT, wire, clock),
    )
    finish_entered, release_finish = asyncio.Event(), asyncio.Event()
    finish = first._finish

    async def held_finish(*args, **kwargs):
        finish_entered.set()
        await release_finish.wait()
        return await finish(*args, **kwargs)

    first._finish = held_finish
    task = asyncio.create_task(first.run_once())
    try:
        await asyncio.wait_for(finish_entered.wait(), 4)
        assert not first.lifecycle.send_owned
        clock.value += timedelta(seconds=2)
        assert await asyncio.wait_for(second.run_once(), 4)
        assert [m.chat_id for m in wire.sent] == [1101, 1102]
        # Ordinary finish must not wait for an unrelated budget-row lock.
        async with database.begin() as c:
            await c.execute(
                sa.select(delivery_budget)
                .where(delivery_budget.c.bot_id == BOT, delivery_budget.c.chat_id == 0)
                .with_for_update()
            )
            release_finish.set()
            assert await asyncio.wait_for(task, 4)
    finally:
        release_finish.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await first.close()
        await second.close()


@pytest.mark.asyncio
async def test_idle_maintenance_is_bounded_but_epoch_is_checked_each_claim(database):
    from gymbot.operations.recovery import fence

    await seed(database)
    async with database.begin() as c:
        await c.execute(outbox.update().values(status="cancelled"))
    clock = Clock()
    wire = MemoryTransport()
    worker = Worker(database, BOT, wire, clock)
    maintain = worker._maintain
    count = 0

    async def counted():
        nonlocal count
        count += 1
        await maintain()

    worker._maintain = counted
    try:
        assert not await worker.run_once()
        for _ in range(5):
            clock.value += timedelta(milliseconds=10)
            assert not await worker.run_once()
        assert count == 1
        clock.value += timedelta(milliseconds=201)
        assert not await worker.run_once()
        assert count == 2
        await fence(database, clock.now())
        clock.value += timedelta(milliseconds=1)
        assert not await worker.run_once()
        assert worker.fenced and count == 2
        assert not wire.sent
    finally:
        await worker.close()


@pytest.mark.asyncio
async def test_known_timer_deadline_inside_maintenance_interval_is_not_delayed(
    database,
):
    from gymbot.storage.schema import plan_slot, work_timer
    from tests.integration.test_delivery import DeliveryClient, rows

    c = DeliveryClient(database)
    try:
        await c.build((("15", "12"),))
        async with database.begin() as conn:
            await conn.execute(plan_slot.update().values(rest=90))
        await c.launch()
        await c.press(1, "→ 1.")
        timer = (await rows(database, work_timer))[0]
        c.clock.value = timer["due_at"] - timedelta(milliseconds=100)
        await c.worker._maintain()
        assert c.worker.maintenance_due == timer["due_at"]
        c.clock.value = timer["due_at"]
        assert await c.worker.run_once()
        assert (await rows(database, work_timer))[0]["status"] == "sent"
    finally:
        await c.worker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("new_pause", [False, True])
async def test_prepare_overlaps_rate_interval_but_admission_obeys_budget(
    database, new_pause
):
    await seed(database)
    clock, wire = Clock(), MemoryTransport()
    worker = Worker(database, BOT, wire, clock)
    prepared, release = asyncio.Event(), asyncio.Event()
    try:
        await worker.start()
        boundary = clock.now() + timedelta(milliseconds=40)
        async with database.begin() as c:
            await c.execute(
                delivery_budget.update()
                .where(delivery_budget.c.bot_id == BOT, delivery_budget.c.chat_id == 0)
                .values(next_at=boundary)
            )
        real = worker._preflight

        async def hold(claimed):
            job = await real(claimed)
            prepared.set()
            await release.wait()
            return job

        worker._preflight = hold
        task = asyncio.create_task(worker.run_once())
        await asyncio.wait_for(prepared.wait(), 2)
        assert clock.now() < boundary and not wire.sent
        assert database.pool.checkedout() == 0
        assert not worker.lifecycle.send_owned
        async with database.begin() as c:
            reserved = (
                (await c.execute(sa.select(outbox).where(outbox.c.chat_id == 1101)))
                .mappings()
                .one()
            )
            assert not reserved["dispatch_admitted"] and reserved["attempts"] == 0
            if new_pause:
                await c.execute(
                    delivery_budget.update()
                    .where(
                        delivery_budget.c.bot_id == BOT, delivery_budget.c.chat_id == 0
                    )
                    .values(paused_until=boundary + timedelta(seconds=60))
                )
        clock.value = boundary
        release.set()
        await task
        assert bool(wire.sent) is not new_pause
        if new_pause:
            async with database.connect() as c:
                row = (
                    (await c.execute(sa.select(outbox).where(outbox.c.chat_id == 1101)))
                    .mappings()
                    .one()
                )
            assert row["status"] == "queued" and row["attempts"] == 0
    finally:
        release.set()
        if "task" in locals():
            await asyncio.gather(task, return_exceptions=True)
        await worker.close()


@pytest.mark.asyncio
async def test_short_slot_wait_keeps_prepared_reserve_without_gate_or_attempt(database):
    await seed(database)
    clock, wire = Clock(), MemoryTransport()
    worker = Worker(database, BOT, wire, clock)
    waiting, resume = asyncio.Event(), asyncio.Event()
    waiting_slot = False
    try:
        await worker.start()
        claimed = await worker._claim()
        job = await worker._preflight(claimed)
        boundary = clock.now() + timedelta(milliseconds=40)
        async with database.begin() as c:
            identifier = await c.scalar(
                sa.select(event.c.correlation_id).where(event.c.id == job["event_id"])
            )
            await c.execute(
                delivery_budget.update()
                .where(delivery_budget.c.bot_id == BOT, delivery_budget.c.chat_id == 0)
                .values(next_at=boundary)
            )
        real_admit, real_release = worker._admit, worker.lifecycle.release_send

        async def admit(frame):
            nonlocal waiting_slot
            result = await real_admit(frame)
            waiting_slot = bool(result and result.get("wait_until"))
            return result

        async def release():
            await real_release()
            if waiting_slot:
                waiting.set()
                await resume.wait()

        worker._admit, worker.lifecycle.release_send = admit, release
        task = asyncio.create_task(
            worker._dispatch_prepared(job, identifier, clock.now())
        )
        await asyncio.wait_for(waiting.wait(), 2)
        assert not worker.lifecycle.send_owned and database.pool.checkedout() == 0
        async with database.connect() as c:
            reserved = (
                (await c.execute(sa.select(outbox).where(outbox.c.id == job["id"])))
                .mappings()
                .one()
            )
        assert reserved["status"] == "sending"
        assert reserved["lease_token"] == claimed["lease_token"]
        assert reserved["attempts"] == 0 and not reserved["dispatch_admitted"]
        clock.value = boundary
        resume.set()
        assert await asyncio.wait_for(task, 2)
        assert [msg.chat_id for msg in wire.sent] == [1101]
        async with database.connect() as c:
            attempts = await c.scalar(
                sa.select(outbox.c.attempts).where(outbox.c.id == job["id"])
            )
        assert attempts == 1
    finally:
        resume.set()
        if "task" in locals():
            await asyncio.gather(task, return_exceptions=True)
        await worker.close()
