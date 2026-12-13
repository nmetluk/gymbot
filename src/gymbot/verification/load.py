"""Открытая нагрузка: генератор не ждёт ни commit, ни доставки предыдущей отметки."""

import argparse
import asyncio
import contextlib
import io
import json
import math
import os
import platform
import subprocess
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import sqlalchemy as sa

from gymbot.__main__ import synthetic_update
from gymbot.application import Application
from gymbot.delivery.worker import Worker
from gymbot.runtime import create_event_loop
from gymbot.storage.database import make_engine
from gymbot.storage.migrate import upgrade
from gymbot.storage.schema import (
    account,
    event,
    exercise,
    outbox,
    plan_set,
    plan_slot,
    program,
    work_card,
    work_revision,
    work_set,
    work_slot,
    workout,
)
from gymbot.telegram.poller import Poller
from gymbot.telegram.transport import MemoryTransport, TemporaryRefusal


def percentiles(values):
    ordered = sorted(values)
    return {
        f"p{n}": round(ordered[max(0, math.ceil(len(ordered) * n / 100) - 1)], 3)
        if ordered
        else None
        for n in (50, 95, 99)
    }


class Records(io.TextIOBase):
    """Строгий JSONL-парсер: в артефакт попадают только числовые агрегаты."""

    def __init__(self):
        self.pending = ""
        self.records = []

    def write(self, text):
        self.pending += text
        while "\n" in self.pending:
            line, self.pending = self.pending.split("\n", 1)
            if line:
                record = json.loads(line)
                assert set(record) == {
                    "schema_version",
                    "service_version",
                    "database_revision",
                    "timestamp",
                    "severity",
                    "code",
                    "correlation_id",
                    "phase",
                    "duration",
                    "duration_unit",
                    "outcome",
                }
                assert record["duration_unit"] == "ms"
                self.records.append((perf_counter(), record))
        return len(text)


class SyntheticTransport(MemoryTransport):
    def __init__(self, mode):
        super().__init__()
        self.mode = mode
        self.start = None
        self.failures = 0
        self.not_before = 0
        self.violations = 0
        self.offered = {}
        self.ingress_lag = []

    async def get_updates(self, offset, limit=100):
        updates = await super().get_updates(offset, limit)
        if self.start is not None:
            now = perf_counter()
            self.ingress_lag.extend(
                (now - self.offered[u["update_id"]]) * 1000 for u in updates
            )
        return updates

    async def send(self, message):
        now = perf_counter()
        if now < self.not_before:
            self.violations += 1
        if (
            self.start is not None
            and self.mode == "retry"
            and self.failures < 4
            and now - self.start >= 120 * (self.failures + 1)
        ):
            self.failures += 1
            self.not_before = now + 2
            raise TemporaryRefusal(2)
        return await super().send(message)

    async def answer_callback(self, identifier, reason):
        await asyncio.sleep(0.15)
        await super().answer_callback(identifier, reason)


class MeasuredWorker(Worker):
    def __init__(self, *args, deliveries, **kwargs):
        super().__init__(*args, **kwargs)
        self.deliveries = deliveries

    async def _finish(self, job, status, message_id, delay, **kwargs):
        await super()._finish(job, status, message_id, delay, **kwargs)
        if status == "sent" and job.get("work_card_id"):
            self.deliveries.append(
                (
                    perf_counter(),
                    job["work_card_id"],
                    job["card_generation"],
                    job["version"],
                )
            )


def callback(update_id, user, token, message_id):
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"synthetic_{update_id}",
            "from": {"id": user, "is_bot": False, "first_name": "Синтетика"},
            "chat_instance": "synthetic",
            "data": token,
            "message": {
                "message_id": message_id,
                "date": 1800000000,
                "from": {"id": 999, "is_bot": True, "first_name": "Синтетика"},
                "chat": {"id": user, "type": "private"},
                "text": "Карточка",
            },
        },
    }


def button(transport, user, label, *, position=None):
    # Берётся именно уже выданная кнопка, а не ключ из таблицы БД.
    matches = []
    for (chat, identifier), message in transport.messages.items():
        if chat != user or not message.keyboard:
            continue
        if position is not None and f"Упражнение {position} из " not in message.text:
            continue
        for row in message.keyboard["inline_keyboard"]:
            for item in row:
                if item["text"] == label or item["text"].startswith(label):
                    matches.append((item["callback_data"], identifier))
    if not matches:
        raise RuntimeError("expected_delivered_button_missing")
    return matches[-1]


async def seed(engine, users, sets):
    async with engine.begin() as c:
        for i in range(users):
            owner, program_id = uuid4(), uuid4()
            await c.execute(
                account.insert().values(
                    id=owner,
                    telegram_user_id=10001 + i,
                    private_chat_id=10001 + i,
                    created_at=datetime.now(UTC),
                )
            )
            await c.execute(
                program.insert().values(
                    id=program_id, owner_id=owner, number=1, name="Нагрузка"
                )
            )
            positions = min(2, sets)
            for position in range(1, positions + 1):
                exercise_id, slot = uuid4(), uuid4()
                await c.execute(
                    exercise.insert().values(
                        id=exercise_id,
                        owner_id=owner,
                        number=position,
                        name="Синтетика " + str(position),
                    )
                )
                await c.execute(
                    plan_slot.insert().values(
                        id=slot,
                        owner_id=owner,
                        program_id=program_id,
                        exercise_id=exercise_id,
                        position=position,
                        rest=0,
                    )
                )
                count = (sets + positions - position) // positions
                await c.execute(
                    plan_set.insert(),
                    [
                        dict(
                            id=uuid4(),
                            owner_id=owner,
                            slot_id=slot,
                            position=j + 1,
                            raw="10",
                        )
                        for j in range(count)
                    ],
                )


async def run(engine, mode, users=100, sets=60, seconds=600):
    transport = SyntheticTransport(mode)
    app = Application(engine, 999)
    poller = Poller(app, transport)
    deliveries = []
    workers = [
        MeasuredWorker(engine, 999, transport, deliveries=deliveries) for _ in range(2)
    ]
    stop = asyncio.Event()
    sequence = 1000
    tasks = []
    records = Records()
    queue_samples = []
    errors = []
    receiving_busy = False

    async def sending(worker):
        while not stop.is_set():
            if not await worker.run_once():
                await asyncio.sleep(0.01)

    async def receiving():
        nonlocal receiving_busy
        while not stop.is_set():
            if transport.updates:
                receiving_busy = True
                try:
                    await poller.run_once()
                finally:
                    receiving_busy = False
            else:
                await asyncio.sleep(0.005)

    async def sampling():
        while not stop.is_set():
            async with engine.connect() as c:
                sample = (
                    await c.execute(
                        sa.select(
                            sa.func.count(), sa.func.min(outbox.c.available_at)
                        ).where(outbox.c.status.in_(["queued", "retry", "sending"]))
                    )
                ).one()
            queue_samples.append(
                (
                    sample[0],
                    max(0, (datetime.now(UTC) - sample[1]).total_seconds())
                    if sample[1]
                    else 0,
                )
            )
            await asyncio.sleep(1)

    async def settled(timeout=90):
        deadline = perf_counter() + timeout
        while perf_counter() < deadline:
            async with engine.connect() as c:
                pending = await c.scalar(
                    sa.select(sa.func.count())
                    .select_from(outbox)
                    .where(outbox.c.status.in_(["queued", "retry", "sending"]))
                )
            if not transport.updates and not receiving_busy and not pending:
                await poller.acks.drain()
                return
            for task in tasks:
                if task.done():
                    await task
            await asyncio.sleep(0.05)
        raise RuntimeError("load_drain_timeout")

    def enqueue(user, text=None, label=None):
        nonlocal sequence
        sequence += 1
        payload = (
            synthetic_update(sequence, user, text)
            if text is not None
            else callback(sequence, user, *button(transport, user, label))
        )
        transport.updates.append(payload)
        transport.offered[sequence] = perf_counter()
        return payload

    with contextlib.redirect_stdout(records):
        try:
            await seed(engine, users, sets)
            tasks = [asyncio.create_task(sending(w)) for w in workers]
            tasks.append(asyncio.create_task(receiving()))
            # Подготовка данных не входит в замер. Сам запуск — штатными входами.
            positions = min(2, sets)
            for text, label in (
                ("/train", None),
                (None, f"Нагрузка · {positions} упр."),
                (None, "🏋️ Начать тренировку"),
                (None, "🔀 Все сразу"),
            ):
                for i in range(users):
                    enqueue(10001 + i, text, label)
                await settled()
            # Все занятия и обе независимые карточки доставлены до начала окна.
            async with engine.connect() as c:
                active = await c.scalar(
                    sa.select(sa.func.count())
                    .select_from(workout)
                    .where(
                        workout.c.status == "active", workout.c.pending_count == sets
                    )
                )
            assert active == users
            visible = {
                (10001 + i, position): button(
                    transport, 10001 + i, "→ ", position=position
                )
                for i in range(users)
                for position in range(1, positions + 1)
            }
            start_index = len(records.records)
            deliveries.clear()
            start = perf_counter()
            transport.start = start
            tasks.append(asyncio.create_task(sampling()))
            emission_lag = []
            total = users * sets
            offered_count = 0
            for index in range(total):
                due = start + index * seconds / total
                await asyncio.sleep(max(0, due - perf_counter()))
                emission_lag.append((perf_counter() - due) * 1000)
                user = 10001 + index % users
                position = (index // users) % positions + 1
                try:
                    visible[user, position] = button(
                        transport, user, "→ ", position=position
                    )
                except RuntimeError:
                    errors.append("delivered_button_missing")
                # Даже при задержке выдачи предъявляем настоящий ранее видимый ключ.
                # Полученный stale — отказ нагрузки, а не скрытый пропуск/ожидание.
                sequence += 1
                payload = callback(sequence, user, *visible[user, position])
                transport.offered[sequence] = perf_counter()
                transport.updates.append(payload)
                offered_count += 1
                if mode == "retry" and index % 10 == 0:
                    transport.updates.append(payload)
                    offered_count += 1
                if mode == "retry" and index % 100 == 0:
                    sequence += 1
                    transport.updates.append(
                        callback(sequence, user, *visible[user, position])
                    )
                    transport.offered[sequence] = perf_counter()
                    offered_count += 1
            await asyncio.sleep(max(0, start + seconds - perf_counter()))
            window = perf_counter() - start
            await settled(120)
            drain = perf_counter() - start - window
            measured = records.records[start_index:]
        finally:
            stop.set()
            await asyncio.gather(*tasks)
            await poller.acks.drain()
            for worker in workers:
                await worker.close()
    commits = {
        r["correlation_id"]: (when, r)
        for when, r in measured
        if r["code"] == "input" and r["phase"] == "commit"
    }
    accepted = {
        key: value for key, value in commits.items() if value[1]["outcome"] == "ok"
    }
    async with engine.connect() as c:
        jobs = (
            (
                await c.execute(
                    sa.select(
                        outbox,
                        event.c.correlation_id,
                        event.c.context,
                        work_card.c.slot_id.label("delivered_slot_id"),
                    )
                    .join(event, outbox.c.event_id == event.c.id)
                    .outerjoin(work_card, work_card.c.id == outbox.c.work_card_id)
                )
            )
            .mappings()
            .all()
        )
        states = dict(
            (
                await c.execute(
                    sa.select(workout.c.status, sa.func.count()).group_by(
                        workout.c.status
                    )
                )
            ).all()
        )
        facts = await c.scalar(
            sa.select(sa.func.count())
            .select_from(work_set)
            .where(work_set.c.status == "done")
        )
        all_facts = await c.scalar(sa.select(sa.func.count()).select_from(work_set))
        revisions = await c.scalar(
            sa.select(sa.func.count()).select_from(work_revision)
        )
        summary_jobs = [j for j in jobs if j["kind"] == "summary"]
        summaries = len(summary_jobs)
        summary_counts = Counter(
            j["chat_id"] for j in summary_jobs if j["status"] == "sent"
        )
        summary_contents = all(
            j["status"] == "sent"
            and j["message_id"] is not None
            and j["text"].startswith("Поздравляем! Тренировка завершена")
            and f"Выполнено: {sets}. Пропущено: 0. Осталось: 0." in j["text"]
            and f"По плану: {sets} из {sets}. Дополнительных выполнено: 0." in j["text"]
            and f"Учтено {sets * 10} повторений в {sets} из {sets} подходов."
            in j["text"]
            and j["entities"]
            and j["entities"][0]["type"] == "bold"
            and [b["text"] for row in j["keyboard"]["inline_keyboard"] for b in row]
            == ["📊 Весь результат", "🏠 На главную"]
            and (j["chat_id"], j["message_id"]) in transport.messages
            and transport.messages[(j["chat_id"], j["message_id"])].text == j["text"]
            and transport.messages[(j["chat_id"], j["message_id"])].entities
            == j["entities"]
            and transport.messages[(j["chat_id"], j["message_id"])].keyboard
            == j["keyboard"]
            and (j["chat_id"], j["message_id"]) not in transport.deleted
            for j in summary_jobs
        )
        per_owner = (
            await c.execute(
                sa.select(work_slot.c.owner_id, sa.func.count())
                .select_from(
                    work_set.join(work_slot, work_set.c.slot_id == work_slot.c.id)
                )
                .where(work_set.c.status == "done")
                .group_by(work_slot.c.owner_id)
            )
        ).all()
        pg = await c.scalar(sa.text("SHOW server_version"))
    delays = []
    for job in jobs:
        entry = accepted.get(str(job["correlation_id"]))
        if (
            entry is None
            or not job["work_card_id"]
            or str(job["delivered_slot_id"]) != job["context"].get("slot_id")
        ):
            continue
        # materialize может обновить version задания. Исходная версия — в semantic_key.
        version = int(job["semantic_key"].rsplit(":", 1)[1])
        matches = [
            t
            for t, identifier, generation, v in deliveries
            if identifier == job["work_card_id"]
            and generation == job["card_generation"]
            and v >= version
            and t >= entry[0]
        ]
        if matches:
            delays.append((min(matches) - entry[0]) * 1000)
    duration = [r["duration"] for _, r in accepted.values()]
    outcomes = Counter(r["outcome"] for _, r in commits.values())
    report = dict(
        schema_version=1,
        mode=mode,
        users=users,
        sets_per_user=sets,
        offered_unique=total,
        positions_per_workout=positions,
        actually_offered=offered_count,
        received_requests=len(commits),
        timing_complete=len(accepted) == total and len(commits) == offered_count,
        window_seconds=round(window, 3),
        drain_seconds=round(drain, 3),
        ingress_commit_ms=percentiles(duration),
        commit_delivery_ms=percentiles(delays),
        delivery_coverage=len(delays),
        emission_lag_ms=percentiles(emission_lag),
        offer_ingress_ms=percentiles(transport.ingress_lag),
        max_emission_lag_ms=round(max(emission_lag), 3),
        ack_ms=percentiles(
            [
                r["duration"]
                for _, r in measured
                if r["code"] == "poll" and r["phase"] == "finish"
            ]
        ),
        ack_peak=poller.acks.peak,
        outcomes=dict(outcomes),
        completed=states.get("completed", 0),
        done_facts=facts,
        all_facts=all_facts,
        revisions=revisions,
        summaries=summaries,
        sent_summaries=sum(summary_counts.values()),
        summary_per_owner_counts=sorted(Counter(summary_counts.values()).items()),
        summary_contents_verified=summary_contents,
        owner_fact_counts=sorted(Counter(n for _, n in per_owner).items()),
        max_queue=max((n for n, _ in queue_samples), default=0),
        oldest_queue_seconds=round(
            max((age for _, age in queue_samples), default=0), 3
        ),
        transport_429=transport.failures,
        early_send_violations=transport.violations,
        final_jobs=dict(Counter(j["status"] for j in jobs)),
        generator_errors=len(errors),
        python=platform.python_version(),
        platform=platform.platform(),
        cpu_count=os.cpu_count(),
        postgresql=pg,
        head=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
    )
    report["passed"] = (
        len(accepted) == total
        and report["actually_offered"]
        == total
        + (math.ceil(total / 10) + math.ceil(total / 100) if mode == "retry" else 0)
        and len(commits) == offered_count
        and facts == total
        and all_facts == revisions == total
        and states == {"completed": users}
        and summaries == users
        and len(summary_counts) == users
        and all(n == 1 for n in summary_counts.values())
        and summary_contents
        and all(n == sets for _, n in per_owner)
        and len(delays) == total
        and report["ingress_commit_ms"]["p95"] <= 500
        and not errors
        and seconds <= window <= seconds + 5
        and max(emission_lag) <= 1000
        and not transport.violations
        and not any(
            j["status"] in {"failed", "uncertain", "queued", "retry", "sending"}
            for j in jobs
        )
        and (
            mode != "retry"
            or (
                outcomes["duplicate"] == math.ceil(total / 10)
                and outcomes["stale"] == math.ceil(total / 100)
                and (seconds < 600 or transport.failures == 4)
            )
        )
    )
    return report


async def execute(args):
    engine = make_engine(os.environ["GYMBOT_TEST_DATABASE_URL"])
    schema = "gymbot_load_" + uuid4().hex
    async with engine.begin() as c:
        await c.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
    isolated = make_engine(engine.url, options=f"-csearch_path={schema}")
    try:
        await upgrade(isolated)
        report = await run(isolated, args.mode, args.users, args.sets, args.seconds)
        Path(args.output).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(json.dumps(report, ensure_ascii=False))
        return 0 if report["passed"] else 1
    finally:
        await isolated.dispose()
        async with engine.begin() as c:
            await c.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["normal", "retry"], required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--users", type=int, default=100)
    parser.add_argument("--sets", type=int, default=60)
    parser.add_argument("--seconds", type=float, default=600)
    args = parser.parse_args()
    if not (1 <= args.users <= 100 and 1 <= args.sets <= 60 and args.seconds > 0):
        parser.error("invalid synthetic workload size")
    return asyncio.run(execute(args), loop_factory=create_event_loop)


if __name__ == "__main__":
    raise SystemExit(main())
