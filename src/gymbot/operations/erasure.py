"""Подтверждённое удаление и подписанный журнал вне резервной копии БД."""

import hmac
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from gymbot.safety import SafeError
from gymbot.storage.locks import mutation_guard
from gymbot.storage.schema import (
    account,
    delivery_budget,
    erasure_receipt,
    metadata,
    workout,
)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


class ErasureLedger:
    def __init__(self, path, key):
        if len(key) != 32:
            raise SafeError("Для журнала удалений нужен отдельный ключ 32 байта.")
        self.path, self.key = Path(path), key

    def subject(self, owner_id):
        return hmac.digest(
            self.key, b"subject:v1:" + UUID(str(owner_id)).bytes, "sha256"
        ).hex()

    def initialize(self):
        if self.checkpoint_path.exists():
            raise SafeError("Журнал уже инициализирован или требует восстановления.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "xb") as output:
            os.chmod(self.path, 0o600)
            output.flush()
            os.fsync(output.fileno())
        self._checkpoint(b"")

    @property
    def checkpoint_path(self):
        return self.path.with_name(self.path.name + ".head")

    def _checkpoint(self, raw):
        import hashlib
        import tempfile

        head = dict(version=1, size=len(raw), digest=hashlib.sha256(raw).hexdigest())
        signed = dict(
            head,
            signature=hmac.digest(
                self.key, b"head:v1:" + canonical(head), "sha256"
            ).hex(),
        )
        descriptor, name = tempfile.mkstemp(
            prefix=".ledger-head-", dir=self.path.parent
        )
        try:
            with os.fdopen(descriptor, "wb") as output:
                output.write(canonical(signed))
                output.flush()
                os.fsync(output.fileno())
            os.replace(name, self.checkpoint_path)
        finally:
            Path(name).unlink(missing_ok=True)

    def records(self):
        import hashlib

        result = []
        try:
            raw = self.path.read_bytes()
            head = json.loads(self.checkpoint_path.read_bytes())
            signature = head.pop("signature")
            expected = hmac.digest(
                self.key, b"head:v1:" + canonical(head), "sha256"
            ).hex()
            if not hmac.compare_digest(signature, expected) or head["version"] != 1:
                raise ValueError
            if (
                len(raw) < head["size"]
                or hashlib.sha256(raw[: head["size"]]).hexdigest() != head["digest"]
            ):
                raise ValueError
            for line in raw.splitlines():
                signed = json.loads(line)
                signature = signed.pop("signature")
                expected = hmac.digest(
                    self.key, b"entry:v1:" + canonical(signed), "sha256"
                ).hex()
                if (
                    not hmac.compare_digest(signature, expected)
                    or signed["version"] != 1
                ):
                    raise ValueError
                UUID(signed["operation_id"])
                if len(bytes.fromhex(signed["subject"])) != 32:
                    raise ValueError
                datetime.fromisoformat(signed["deleted_at"])
                datetime.fromisoformat(signed["expires_at"])
                result.append(signed)
            if len(raw) > head["size"]:
                # Достоверный полный append успел fsync, а публикация head оборвалась.
                self._checkpoint(raw)
            return result
        except Exception:
            raise SafeError(
                "Журнал удалений недоступен или не прошёл проверку целостности."
            ) from None

    def append(self, owner_id, now):
        # Подтверждённое намерение fsync до commit: после аварии replay завершит его.
        record = dict(
            version=1,
            operation_id=str(uuid4()),
            subject=self.subject(owner_id),
            deleted_at=now.isoformat(),
            expires_at=(now + timedelta(days=30)).isoformat(),
        )
        self.records()  # Не продолжаем повреждённую цепочку молча.
        signed = dict(
            record,
            signature=hmac.digest(
                self.key, b"entry:v1:" + canonical(record), "sha256"
            ).hex(),
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self.path, os.O_APPEND | os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            os.write(descriptor, canonical(signed) + b"\n")
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        self._checkpoint(self.path.read_bytes())
        return record


def predicates(owner):
    cache = {
        account: account.c.id == owner["id"],
        delivery_budget: delivery_budget.c.chat_id == owner["private_chat_id"],
    }

    def owned(table):
        if table in cache:
            return cache[table]
        if "owner_id" in table.c:
            cache[table] = table.c.owner_id == owner["id"]
            return cache[table]
        cache[table] = None
        conditions = []
        for constraint in table.foreign_key_constraints:
            elements = list(constraint.elements)
            parent = elements[0].column.table
            condition = owned(parent)
            if condition is not None:
                conditions.append(
                    sa.tuple_(*(e.parent for e in elements)).in_(
                        sa.select(*(e.column for e in elements)).where(condition)
                    )
                )
        cache[table] = sa.or_(*conditions) if conditions else None
        return cache[table]

    return {table: owned(table) for table in metadata.tables.values()}


async def erase_rows(connection, owner):
    conditions = predicates(owner)
    await connection.execute(
        workout.update()
        .where(workout.c.owner_id == owner["id"])
        .values(current_slot_id=None)
    )
    counts = {}
    for table in reversed(metadata.sorted_tables):
        if conditions[table] is not None:
            result = await connection.execute(table.delete().where(conditions[table]))
            counts[table.name] = result.rowcount
    return counts


async def erase(connection, owner, ledger, now):
    await mutation_guard(connection, exclusive=True)
    record = ledger.append(owner["id"], now)
    counts = await erase_rows(connection, owner)
    await connection.execute(
        insert(erasure_receipt)
        .values(
            operation_id=UUID(record["operation_id"]),
            subject_digest=record["subject"],
            deleted_at=now,
            expires_at=datetime.fromisoformat(record["expires_at"]),
        )
        .on_conflict_do_nothing()
    )
    return counts


async def replay(engine, ledger, now):
    async with engine.begin() as connection:
        return await replay_rows(connection, ledger, now)


async def replay_rows(connection, ledger, now):
    await mutation_guard(connection, exclusive=True)
    # expires_at — минимальный срок хранения копий, не срок действия намерения.
    # Сбой до commit и длительный простой не дают права вернуть профиль.
    subjects = {r["subject"] for r in ledger.records()}
    erased = 0
    owners = (
        (await connection.execute(sa.select(account).with_for_update()))
        .mappings()
        .all()
    )
    for owner in owners:
        if ledger.subject(owner["id"]) in subjects:
            await erase_rows(connection, owner)
            erased += 1
    return erased
