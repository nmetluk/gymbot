"""0009: прежний sending мог начаться; новый резерв восстанавливается."""

from datetime import timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command

from gymbot.delivery.worker import Worker
from gymbot.operations.backup import backup, restore
from gymbot.operations.erasure import ErasureLedger
from gymbot.storage.migrate import alembic_config, upgrade
from gymbot.storage.schema import outbox
from gymbot.telegram.transport import MemoryTransport
from tests.integration.test_pilot import empty_target
from tests.integration.test_retry_gate import BOT, Clock, seed

pytestmark = pytest.mark.asyncio


async def test_legacy_sending_is_backfilled_as_potential_http(database):
    await seed(database)
    clock = Clock()
    async with database.begin() as c:
        await c.run_sync(
            lambda sync: command.downgrade(alembic_config(sync), "0008_input_cleanup")
        )
        await c.execute(
            outbox.update()
            .where(outbox.c.chat_id == 1101)
            .values(
                status="sending",
                attempts=1,
                lease_token=uuid4(),
                lease_until=clock.now() - timedelta(seconds=1),
            )
        )
    await upgrade(database)
    async with database.connect() as c:
        assert (
            await c.scalar(
                sa.select(outbox.c.dispatch_admitted).where(outbox.c.chat_id == 1101)
            )
            is True
        )
    wire = MemoryTransport()
    worker = Worker(database, BOT, wire, clock)
    try:
        await worker.run_once()
        assert [m.chat_id for m in wire.sent] == [1102]
        async with database.connect() as c:
            assert (
                await c.scalar(
                    sa.select(outbox.c.status).where(outbox.c.chat_id == 1101)
                )
                == "uncertain"
            )
    finally:
        await worker.close()


async def test_downgrade_returns_unadmitted_reserve_to_queue(database):
    await seed(database)
    clock = Clock()
    worker = Worker(database, BOT, MemoryTransport(), clock)
    try:
        claim = await worker._claim()
        assert not claim["dispatch_admitted"] and claim["attempts"] == 0
    finally:
        await worker.close()
    async with database.begin() as c:
        await c.run_sync(
            lambda sync: command.downgrade(alembic_config(sync), "0008_input_cleanup")
        )
        row = (
            await c.execute(
                sa.text(
                    "SELECT status,attempts,lease_token FROM outbox WHERE chat_id=1101"
                )
            )
        ).one()
        assert row == ("queued", 0, None)
    await upgrade(database)
    wire = MemoryTransport()
    fresh = Worker(database, BOT, wire, clock)
    try:
        assert await fresh.run_once()
        assert [m.chat_id for m in wire.sent] == [1101]
        async with database.connect() as c:
            assert (
                await c.scalar(
                    sa.select(outbox.c.attempts).where(outbox.c.chat_id == 1101)
                )
                == 1
            )
    finally:
        await fresh.close()


async def test_new_backup_unadmitted_lease_is_still_fenced_after_restore(
    database, tmp_path
):
    await seed(database)
    clock = Clock()
    worker = Worker(database, BOT, MemoryTransport(), clock)
    try:
        claim = await worker._claim()
        assert not claim["dispatch_admitted"]
    finally:
        await worker.close()
    ledger = ErasureLedger(tmp_path / "ledger", b"E" * 32)
    ledger.initialize()
    archive = tmp_path / "synthetic.enc"
    await backup(database, archive, b"B" * 32, clock.now())
    async with empty_target(database) as (target, _):
        report = await restore(target, archive, b"B" * 32, ledger, clock.now())
        assert report["revision"] == "0009_dispatch_admission"
        wire = MemoryTransport()
        fresh = Worker(target, BOT, wire, clock)
        try:
            assert not await fresh.run_once()
            assert not wire.sent
            async with target.connect() as c:
                rows = (
                    (
                        await c.execute(
                            sa.select(outbox.c.status).where(
                                outbox.c.semantic_key.like("independent:%")
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
            assert rows == ["suppressed_restore", "suppressed_restore"]
        finally:
            await fresh.close()
