"""Короткие SQL-фазы и узкий допуск HTTP; сеть всегда вне SQL-транзакции."""

import asyncio
from datetime import timedelta
from time import perf_counter
from uuid import uuid4

import sqlalchemy as sa

from gymbot.clock import SystemClock
from gymbot.delivery import chat_cleanup, progress, recovery, timers
from gymbot.delivery.completion import complete
from gymbot.delivery.lifecycle import SenderLifecycle
from gymbot.delivery.queue import (
    DELETE_KINDS,
    OUTBOX_METADATA,
    READY,
    budget,
    coalesce,
    invalid,
    lock_context,
    materialize,
    one,
    record,
    repair,
    settle,
)
from gymbot.delivery.selection import ready_heads
from gymbot.safety import Code, Outcome, correlated, emit, protected
from gymbot.storage.locks import mutation_guard
from gymbot.storage.schema import (
    card,
    delivery_budget,
    event,
    notification_key,
    outbox,
    poll_cursor,
    work_timer,
)
from gymbot.telegram.messages import INTRODUCTION_PREFIXES
from gymbot.telegram.transport import Outgoing, PermanentRefusal, TemporaryRefusal

LEASE_SECONDS = 30
GLOBAL_INTERVAL = timedelta(milliseconds=40)
CHAT_INTERVAL = timedelta(seconds=1)
MAINTENANCE_INTERVAL = timedelta(milliseconds=250)


class Worker:
    def __init__(self, engine, bot_id, transport, clock=None):
        self.engine, self.bot_id, self.transport = engine, bot_id, transport
        self.clock = clock or SystemClock()
        self.started = False
        self.start_lock = asyncio.Lock()
        self.send_lock = asyncio.Lock()
        self.maintained_at = None
        self.maintenance_due = None
        self.lifecycle = SenderLifecycle(engine, bot_id)

    async def start(self):
        async with self.start_lock:
            if self.started:
                return
            from gymbot.operations.gate import require_ready

            async with self.engine.connect() as c:
                await require_ready(c)
            cold = await self.lifecycle.start()
            now = self.clock.now()
            async with self.engine.begin() as c:
                await mutation_guard(c)
                await budget(c, self.bot_id, 0)
                await recovery.fence(c, self.bot_id, now)
                await recovery.expire(c, self.bot_id, now, epoch=self.lifecycle.epoch)
            if cold:
                while True:
                    async with self.engine.begin() as c:
                        await mutation_guard(c)
                        count = await timers.scan(
                            c,
                            self.bot_id,
                            now,
                            restart=True,
                            expected_epoch=self.lifecycle.epoch,
                        )
                    if count < 100:
                        break
            await self.lifecycle.ready()
            self.started = True

    async def close(self):
        await self.lifecycle.close()

    @property
    def fenced(self):
        return self.lifecycle.fenced

    async def _maintain(self):
        async with self.engine.begin() as c:
            await mutation_guard(c)
            now = self.clock.now()
            await recovery.fence(c, self.bot_id, now)
            await recovery.expire(c, self.bot_id, now, epoch=self.lifecycle.epoch)
            await timers.scan(c, self.bot_id, now, expected_epoch=self.lifecycle.epoch)
            deadlines = sa.union_all(
                sa.select(work_timer.c.due_at.label("at")).where(
                    work_timer.c.bot_id == self.bot_id,
                    work_timer.c.delivery_epoch == self.lifecycle.epoch,
                    work_timer.c.status == "pending",
                ),
                sa.select(outbox.c.lease_until.label("at")).where(
                    outbox.c.bot_id == self.bot_id,
                    outbox.c.delivery_epoch == self.lifecycle.epoch,
                    outbox.c.status == "sending",
                ),
            ).subquery()
            deadline = await c.scalar(sa.select(sa.func.min(deadlines.c.at)))
        self.maintained_at = now
        self.maintenance_due = (
            min(now + MAINTENANCE_INTERVAL, deadline)
            if deadline
            else (now + MAINTENANCE_INTERVAL)
        )

    async def _claim(self):
        await self.start()
        if not self.lifecycle.alive:
            return None
        now = self.clock.now()
        async with self.engine.begin() as c:
            await mutation_guard(c)
            epoch = await c.scalar(
                sa.select(poll_cursor.c.delivery_epoch).where(
                    poll_cursor.c.bot_id == self.bot_id
                )
            )
            if epoch != self.lifecycle.epoch:
                self.lifecycle.fenced = True
                return None
            common = await one(
                c,
                sa.select(delivery_budget).where(
                    delivery_budget.c.bot_id == self.bot_id,
                    delivery_budget.c.chat_id == 0,
                ),
            )
            if common is None:
                common = await budget(c, self.bot_id, 0)
            # Готовим следующий резерв во время короткого rate-интервала.
            # Известную 429 не обходим; долгий будущий slot не арендуем заранее.
            if (
                common["paused_until"] > now
                or common["next_at"] > now + MAINTENANCE_INTERVAL
            ):
                return None
            candidates = await ready_heads(c, self.bot_id, now, self.lifecycle.epoch)
            settled = False
            for candidate in candidates:
                chat = await budget(c, self.bot_id, candidate["chat_id"])
                if max(chat["next_at"], chat["paused_until"]) > now:
                    continue
                sending = await c.scalar(
                    sa.select(outbox.c.id)
                    .where(
                        outbox.c.bot_id == self.bot_id,
                        outbox.c.chat_id == candidate["chat_id"],
                        outbox.c.status == "sending",
                    )
                    .limit(1)
                )
                if sending:
                    continue
                ctx = await lock_context(c, candidate)
                job = await one(
                    c,
                    sa.select(*OUTBOX_METADATA)
                    .where(outbox.c.id == candidate["id"])
                    .with_for_update(),
                )
                if job is None:
                    # Кандидат мог исчезнуть вместе с профилем после SELECT.
                    from gymbot.storage.schema import account

                    owner_exists = await c.scalar(
                        sa.select(account.c.id).where(
                            account.c.private_chat_id == candidate["chat_id"]
                        )
                    )
                    if owner_exists is None:
                        await c.execute(
                            delivery_budget.delete().where(
                                delivery_budget.c.bot_id == self.bot_id,
                                delivery_budget.c.chat_id == candidate["chat_id"],
                            )
                        )
                    continue
                if job["status"] not in READY:
                    continue
                bad = await invalid(c, job, ctx, now, current_epoch=epoch)
                if bad:
                    await settle(c, job, bad, now, "preflight")
                    settled = True
                    continue
                if job["kind"] == "progress":
                    await progress.refresh(
                        c,
                        job["workout_id"],
                        self.bot_id,
                        job["chat_id"],
                        job["event_id"],
                        job["delivery_epoch"],
                        now,
                        initial=True,
                    )
                    ctx = await lock_context(c, job)
                job = await materialize(c, job, ctx)
                panel = ctx["panel"]
                if (
                    panel is not None
                    and job["target_message_id"]
                    and job["kind"] != "progress"
                    and panel["sent_version"] == job["version"]
                    and panel["sent_text"] == job["text"]
                    and not job["force_text"]
                ):
                    await settle(c, job, "superseded", now, "already_current")
                    settled = True
                    continue
                job = await coalesce(c, job, now)
                token = uuid4()
                await c.execute(
                    outbox.update()
                    .where(outbox.c.id == job["id"])
                    .values(
                        status="sending",
                        dispatch_admitted=False,
                        lease_token=token,
                        lease_until=now + timedelta(seconds=LEASE_SECONDS),
                    )
                )
                return dict(
                    job,
                    lease_token=token,
                    dispatch_admitted=False,
                    dispatch_not_before=common["next_at"],
                )
            return dict(skipped=True) if settled else None

    async def _preflight(self, claimed):
        if (
            claimed["delivery_epoch"] != self.lifecycle.epoch
            or not self.lifecycle.alive
        ):
            return None
        now = self.clock.now()
        async with self.engine.begin() as c:
            await mutation_guard(c)
            ctx = await lock_context(c, claimed)
            job = await one(
                c,
                sa.select(*OUTBOX_METADATA)
                .where(outbox.c.id == claimed["id"])
                .with_for_update(),
            )
            if (
                job is None
                or job["status"] != "sending"
                or job["lease_token"] != claimed["lease_token"]
                or job["lease_until"] <= now
            ):
                return None
            bad = await invalid(c, job, ctx, now)
            if bad:
                await settle(c, job, bad, now, "preflight")
                return None
            job = await materialize(c, job, ctx)
            panel = ctx["panel"]
            keyboard_only = bool(
                job["target_message_id"]
                and panel is not None
                and job["kind"] != "progress"
                and panel["sent_text"] == job["text"]
                and panel["sent_entities"] == job["entities"]
                and not job["force_text"]
            )
            return dict(job, keyboard_only=keyboard_only)

    async def _finish(self, job, status, message_id, delay, *, pause=False):
        now = self.clock.now()
        async with self.engine.begin() as c:
            await mutation_guard(c)
            if pause or (
                job["kind"] not in DELETE_KINDS
                and (
                    status == "retry"
                    or (job["lease_until"] <= now and job["target_message_id"])
                )
            ):
                await budget(c, self.bot_id, 0)
            if pause:
                await c.execute(
                    delivery_budget.update()
                    .where(
                        delivery_budget.c.bot_id == self.bot_id,
                        delivery_budget.c.chat_id == 0,
                    )
                    .values(
                        paused_until=sa.func.greatest(
                            delivery_budget.c.paused_until,
                            now + timedelta(seconds=delay),
                        )
                    )
                )
            ctx = await lock_context(c, job)
            current = await one(
                c,
                sa.select(*OUTBOX_METADATA)
                .where(outbox.c.id == job["id"])
                .with_for_update(),
            )
            if current is None or not job["dispatch_admitted"]:
                # Удаление не отменяет реальный общий Retry-After, применённый выше.
                return
            if (
                job["card_id"]
                and job["target_message_id"] is None
                and status in {"sent", "retry", "failed"}
                and job["text"].startswith(INTRODUCTION_PREFIXES)
                and job["delivery_epoch"]
                == await c.scalar(
                    sa.select(poll_cursor.c.delivery_epoch).where(
                        poll_cursor.c.bot_id == self.bot_id
                    )
                )
            ):
                pending = False
                if status != "sent":
                    # Старый отказ может прийти уже после успешного нового /start.
                    delivered = sa.select(outbox.c.id).where(
                        outbox.c.card_id == job["card_id"],
                        outbox.c.delivery_epoch == job["delivery_epoch"],
                        outbox.c.target_message_id.is_(None),
                        outbox.c.message_id > 0,
                        sa.or_(
                            *(
                                outbox.c.text.startswith(p)
                                for p in INTRODUCTION_PREFIXES
                            )
                        ),
                    )
                    pending = not await c.scalar(sa.select(delivered.exists()))
                if pending != ctx["panel"]["intro_pending"]:
                    await c.execute(
                        card.update()
                        .where(card.c.id == job["card_id"])
                        .values(intro_pending=pending)
                    )
            known_new = (
                status == "sent"
                and job["target_message_id"] is None
                and (job["work_card_id"] or job["card_id"])
            )
            lost_lease = (
                current["status"] != "sending"
                or current["lease_token"] != job["lease_token"]
            )
            if known_new and (lost_lease or current["lease_until"] <= now):
                # Сохраняем адрес для уборки без восстановления прав старой аренды.
                await c.execute(
                    outbox.update()
                    .where(outbox.c.id == job["id"], outbox.c.message_id.is_(None))
                    .values(message_id=message_id)
                )
                await chat_cleanup.after_delivery(c, job, now)
            # Положительный ответ для уникального send итога может прийти уже
            # после expire. У него нет автоматического повтора или нового адресата.
            late_summary = (
                job["kind"] == "summary"
                and status == "sent"
                and (
                    current["status"] == "uncertain"
                    or (not lost_lease and current["lease_until"] <= now)
                )
                and await invalid(c, job, ctx, now) is None
            )
            if late_summary:
                await record(c, job, now, "late_sent", "confirmed_summary")
            if lost_lease and not late_summary:
                if status == "sent":
                    await repair(c, job, ctx, now, str(job["lease_token"]))
                return
            if not late_summary and current["lease_until"] <= now:
                status = (
                    ("retry" if job["attempts"] < 5 else "failed")
                    if job["kind"] in DELETE_KINDS
                    else ("retry" if job["target_message_id"] else "uncertain")
                )
                if not known_new:
                    message_id = None
            bad = await invalid(c, job, ctx, now)
            if bad:
                if status == "sent":
                    await c.execute(
                        outbox.update()
                        .where(outbox.c.id == job["id"])
                        .values(message_id=message_id)
                    )
                    await record(c, job, now, "late_sent", bad)
                    if known_new:
                        await chat_cleanup.after_delivery(c, job, now)
                await settle(c, current, bad, now, "finish_fence")
                return
            await c.execute(
                outbox.update()
                .where(outbox.c.id == job["id"])
                .values(
                    status=status,
                    message_id=message_id,
                    lease_token=None,
                    lease_until=None,
                    available_at=now + timedelta(seconds=delay),
                    force_text=job["force_text"] or status == "retry",
                )
            )
            if status == "retry" and not pause and job["kind"] not in DELETE_KINDS:
                await c.execute(
                    delivery_budget.update()
                    .where(
                        delivery_budget.c.bot_id == self.bot_id,
                        delivery_budget.c.chat_id == 0,
                    )
                    .values(
                        paused_until=sa.func.greatest(
                            delivery_budget.c.paused_until,
                            now + timedelta(seconds=delay),
                        )
                    )
                )
            if job["kind"] == "timer":
                await c.execute(
                    work_timer.update()
                    .where(
                        work_timer.c.workout_id == job["workout_id"],
                        work_timer.c.generation == job["timer_generation"],
                    )
                    .values(
                        status="sent"
                        if status == "sent"
                        else (
                            "uncertain"
                            if status == "uncertain"
                            else ("cancelled" if status == "failed" else "queued")
                        )
                    )
                )
            panel = ctx["panel"]
            if status == "sent" and panel is not None:
                table = ctx["table"]
                condition = (
                    table.c.workout_id == job["progress_id"]
                    if job["progress_id"]
                    else table.c.id == (job["work_card_id"] or job["card_id"])
                )
                values = dict(message_id=message_id)
                if job["card_id"] and job["text"].startswith(INTRODUCTION_PREFIXES):
                    values["intro_pending"] = False
                if job["kind"] != "progress":
                    values.update(
                        sent_text=job["text"],
                        sent_entities=job["entities"],
                        sent_version=job["version"],
                    )
                await c.execute(table.update().where(condition).values(**values))
                if panel["version"] != job["version"]:
                    await repair(
                        c,
                        job,
                        dict(ctx, panel=dict(panel, message_id=message_id)),
                        now,
                        str(job["lease_token"]),
                    )
                if job["work_card_id"] and panel["message_id"] is None:
                    await progress.refresh(
                        c,
                        job["workout_id"],
                        self.bot_id,
                        job["chat_id"],
                        job["event_id"],
                        job["delivery_epoch"],
                        now,
                    )
            if status == "sent" and job["kind"] in {"timer", "summary"}:
                await c.execute(
                    notification_key.update()
                    .where(notification_key.c.outbox_id == job["id"])
                    .values(message_id=message_id)
                )
            if status == "sent" and (
                job["kind"] == "summary"
                or (known_new and job["card_id"] and job["card_generation"] > 1)
            ):
                await chat_cleanup.after_delivery(c, job, now)
            await record(c, job, now, status)
            if job["kind"] == "export":
                from gymbot.reports.export_data import delivery_notice

                await delivery_notice(c, job, now, status)

    @protected(Code.DELIVERY)
    async def run_once(self):
        await self.start()
        if not self.lifecycle.alive:
            return False
        now = self.clock.now()
        if (
            self.maintenance_due is None
            or now >= self.maintenance_due
            or now < self.maintained_at
        ):
            await self._maintain()
        async with self.send_lock:
            claimed = await self._claim()
            if claimed is None:
                return False
            if claimed.get("skipped"):
                return True
            job = await self._preflight(claimed)
            if job is None:
                return True
            async with self.engine.connect() as c:
                identifier = await c.scalar(
                    sa.select(event.c.correlation_id).where(
                        event.c.id == job["event_id"]
                    )
                )
            if identifier is None:
                return True
            if job["kind"] in {"export", "chart"}:
                field = (
                    outbox.c.export_payload
                    if job["kind"] == "export"
                    else outbox.c.chart_payload
                )
                async with self.engine.connect() as c:
                    snapshot = await c.scalar(
                        sa.select(field).where(
                            outbox.c.id == job["id"],
                            outbox.c.status == "sending",
                            outbox.c.lease_token == job["lease_token"],
                            outbox.c.delivery_epoch == self.lifecycle.epoch,
                        )
                    )
                if snapshot is None:
                    return True
                try:
                    if job["kind"] == "export":
                        from gymbot.reports.export_data import render_document

                        job["document"] = await asyncio.to_thread(
                            render_document, snapshot
                        )
                        stem = (
                            "program"
                            if snapshot.get("document_type") == "program"
                            else "results"
                        )
                        job["filename"] = stem + "." + snapshot["format"]
                    else:
                        from gymbot.reports.exercise_chart import render_png

                        job["photo"] = await asyncio.to_thread(render_png, snapshot)
                except Exception:
                    await self._return_unstarted(job, job["kind"] + "_render_failed")
                    return True
                finally:
                    del snapshot
            return await self._dispatch_prepared(
                job, identifier, claimed["dispatch_not_before"]
            )

    async def _dispatch_prepared(self, job, identifier, not_before):
        # До четверти секунды держим только устойчивый резерв: без SQL/gate.
        # Это конвейер подготовки, а не новый HTTP-attempt или горячий requeue.
        deadline = perf_counter() + MAINTENANCE_INTERVAL.total_seconds()
        while True:
            delay = (not_before - self.clock.now()).total_seconds()
            if delay > 0:
                await asyncio.sleep(min(delay, max(0, deadline - perf_counter())))
            if not await self.lifecycle.acquire_send():
                if not self.lifecycle.alive or perf_counter() >= deadline:
                    await self._return_unstarted(job, "send_gate_busy")
                    return False
                await asyncio.sleep(0.005)
                continue
            try:
                admitted = await self._admit(job)
                if not admitted:
                    return False
                not_before = admitted.get("wait_until")
                if not_before is None:
                    with correlated(identifier):
                        return await self._deliver(admitted)
            finally:
                await complete(self.lifecycle.release_send())
            if perf_counter() >= deadline:
                await self._return_unstarted(job, "rate_slot_wait")
                return False

    async def _defer(self, c, job, now, until, reason):
        await c.execute(
            outbox.update()
            .where(outbox.c.id == job["id"])
            .values(
                status="queued" if job["attempts"] == 0 else "retry",
                dispatch_admitted=True,
                lease_token=None,
                lease_until=None,
                available_at=max(now + GLOBAL_INTERVAL, until),
            )
        )

    async def _return_unstarted(self, claimed, reason):
        now = self.clock.now()
        async with self.engine.begin() as c:
            await mutation_guard(c)
            common = await one(
                c,
                sa.select(delivery_budget).where(
                    delivery_budget.c.bot_id == self.bot_id,
                    delivery_budget.c.chat_id == 0,
                ),
            )
            if common is None:
                common = await budget(c, self.bot_id, 0)
            ctx = await lock_context(c, claimed)
            job = await one(
                c,
                sa.select(*OUTBOX_METADATA)
                .where(outbox.c.id == claimed["id"])
                .with_for_update(),
            )
            if (
                job is None
                or job["dispatch_admitted"]
                or job["status"] != "sending"
                or (job["lease_token"] != claimed["lease_token"])
            ):
                return
            bad = await invalid(c, job, ctx, now)
            if bad:
                if bad == "suppressed_restore":
                    self.lifecycle.fenced = True
                await settle(c, job, bad, now, "unstarted_fence")
                return
            if reason == "export_render_failed":
                from gymbot.reports.export_data import delivery_notice

                await settle(c, job, "failed", now, reason)
                await delivery_notice(c, job, now, "failed")
                return
            if reason == "chart_render_failed":
                await settle(c, job, "failed", now, reason)
                return
            await self._defer(
                c, job, now, max(common["next_at"], common["paused_until"]), reason
            )

    async def _admit(self, claimed):
        now = self.clock.now()
        async with self.engine.begin() as c:
            await mutation_guard(c)
            epoch = await c.scalar(
                sa.select(poll_cursor.c.delivery_epoch).where(
                    poll_cursor.c.bot_id == self.bot_id
                )
            )
            if epoch != self.lifecycle.epoch:
                self.lifecycle.fenced = True
                return False
            common = await budget(c, self.bot_id, 0)
            chat = await budget(c, self.bot_id, claimed["chat_id"])
            ctx = await lock_context(c, claimed)
            job = await one(
                c,
                sa.select(*OUTBOX_METADATA)
                .where(outbox.c.id == claimed["id"])
                .with_for_update(),
            )
            if (
                job is None
                or job["dispatch_admitted"]
                or job["status"] != "sending"
                or job["lease_token"] != claimed["lease_token"]
            ):
                return False
            bad = await invalid(c, job, ctx, now, current_epoch=epoch)
            if bad:
                if bad == "suppressed_restore":
                    self.lifecycle.fenced = True
                await settle(c, job, bad, now, "admission_fence")
                return False
            if job["lease_until"] <= now:
                await self._defer(c, job, now, now, "unstarted_lease_expired")
                return False
            until = max(
                common["next_at"],
                common["paused_until"],
                chat["next_at"],
                chat["paused_until"],
            )
            if until > now:
                if (
                    common["paused_until"] <= now
                    and chat["paused_until"] <= now
                    and until <= now + MAINTENANCE_INTERVAL
                ):
                    # Никаких прав отправки/attempts: caller отпустит gate и
                    # переждёт короткий slot, сохранив подготовленный резерв.
                    return {"wait_until": until}
                await self._defer(c, job, now, until, "admission_pause")
                return False
            await c.execute(
                delivery_budget.update()
                .where(
                    delivery_budget.c.bot_id == self.bot_id,
                    delivery_budget.c.chat_id == 0,
                )
                .values(next_at=now + GLOBAL_INTERVAL)
            )
            await c.execute(
                delivery_budget.update()
                .where(
                    delivery_budget.c.bot_id == self.bot_id,
                    delivery_budget.c.chat_id == job["chat_id"],
                )
                .values(
                    next_at=now + CHAT_INTERVAL,
                    last_was_delete=job["kind"] in DELETE_KINDS,
                )
            )
            admitted = dict(
                claimed,
                dispatch_admitted=True,
                attempts=job["attempts"] + 1,
                lease_until=now + timedelta(seconds=LEASE_SECONDS),
            )
            await c.execute(
                outbox.update()
                .where(outbox.c.id == job["id"])
                .values(
                    dispatch_admitted=True,
                    attempts=admitted["attempts"],
                    lease_until=admitted["lease_until"],
                )
            )
            await record(c, admitted, now, "attempt")
            return admitted

    async def _complete_attempt(self, job, status, message_id, delay, pause):
        if not pause:
            await self.lifecycle.release_send()
        await self._finish(job, status, message_id, delay, pause=pause)

    async def _release_untransmitted(self, claimed):
        """Только владелец, ещё не вызвавший transport, может вернуть свой admit."""
        now = self.clock.now()
        async with self.engine.begin() as c:
            await mutation_guard(c)
            epoch = await c.scalar(
                sa.select(poll_cursor.c.delivery_epoch).where(
                    poll_cursor.c.bot_id == self.bot_id
                )
            )
            if epoch != self.lifecycle.epoch or epoch != claimed["delivery_epoch"]:
                return
            ctx = await lock_context(c, claimed)
            job = await one(
                c,
                sa.select(*OUTBOX_METADATA)
                .where(outbox.c.id == claimed["id"])
                .with_for_update(),
            )
            if (
                job is None
                or job["status"] != "sending"
                or job["lease_token"] != claimed["lease_token"]
                or job["delivery_epoch"] != epoch
            ):
                return
            bad = await invalid(c, job, ctx, now, current_epoch=epoch)
            if bad:
                await settle(c, job, bad, now, "untransmitted_fence")
                return
            await self._defer(c, job, now, now, "untransmitted_lease_expired")

    async def _deliver(self, job):
        if not self.lifecycle.send_owned:
            return False
        active = await self.lifecycle.active(job=job, now=self.clock.now())
        # Нет SQL-await между этой свежей проверкой и входом в transport.
        if job["lease_until"] <= self.clock.now():
            await complete(self._release_untransmitted(job))
            return False
        if not active:
            if self.lifecycle.alive:
                # Guard ответил, HTTP точно не начат; отзыв/пропажа публикации
                # не должны оставлять admitted lease для будущего uncertain.
                await complete(self._release_untransmitted(job))
            return False
        started = perf_counter()
        emit(Code.DELIVERY, Outcome.OK, phase="attempt")
        message_id, delay = None, 1
        pause = False
        try:
            if job["kind"] in DELETE_KINDS:
                await asyncio.wait_for(
                    self.transport.delete_message(
                        job["chat_id"], job["target_message_id"]
                    ),
                    10,
                )
                message_id = job["target_message_id"]
            else:
                message_id = await asyncio.wait_for(
                    self.transport.send(
                        Outgoing(
                            job["chat_id"],
                            job["text"],
                            job["menu"],
                            job["keyboard"],
                            job["target_message_id"],
                            job["entities"],
                            job["keyboard_only"],
                            photo=job.get("photo"),
                            document=job.get("document"),
                            filename=job.get("filename"),
                        )
                    ),
                    10,
                )
            if not isinstance(message_id, int) or message_id <= 0:
                raise ValueError
            status = "sent"
        except TemporaryRefusal as error:
            pause = True
            status = "retry" if job["attempts"] < 5 else "failed"
            delay = max(error.retry_after, min(2 ** job["attempts"], 30))
        except PermanentRefusal:
            status = "failed"
        except Exception:
            status = (
                "retry"
                if job["target_message_id"] and job["attempts"] < 5
                else ("failed" if job["kind"] in DELETE_KINDS else "uncertain")
            )
            delay = min(2 ** job["attempts"], 30)
        cancelled = None
        try:
            await complete(
                self._complete_attempt(job, status, message_id, delay, pause)
            )
        except asyncio.CancelledError as error:
            cancelled = error
        outcome = {
            "sent": Outcome.OK,
            "retry": Outcome.RETRY,
            "uncertain": Outcome.UNCERTAIN,
            "failed": Outcome.REJECTED,
        }[status]
        emit(
            Code.DELIVERY,
            outcome,
            phase="finish",
            duration_ms=(perf_counter() - started) * 1000,
        )
        if cancelled is not None:
            raise cancelled
        return True
