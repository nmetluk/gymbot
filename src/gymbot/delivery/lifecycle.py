"""Живой sender узнаётся по сессионной блокировке, не по ходу часов.

Общая блокировка разрешает несколько sender одной эпохи. Первый получает
исключительную до восстановления, затем понижает её до общей. При смерти
процесса PostgreSQL освобождает соединение и следующий старт видит простой.
Отдельная блокировка входа не даёт ожидающему принять смерть первого
до окончания восстановления за готовность сервиса.
"""

import hashlib

import psycopg
import sqlalchemy as sa
from psycopg import sql
from sqlalchemy.dialects.postgresql import insert

from gymbot.storage.schema import poll_cursor


class SenderLifecycle:
    def __init__(self, engine, bot_id):
        self.engine, self.bot_id = engine, bot_id
        self.connection = None
        self.epoch = None
        self.key = None
        self.gate_key = None
        self.send_key = None
        self.send_owned = False
        self.backend_pid = None
        self.schema = None
        self.cold = False
        self.fenced = False

    async def start(self):
        async with self.engine.begin() as c:
            await c.execute(
                insert(poll_cursor).values(bot_id=self.bot_id).on_conflict_do_nothing()
            )
            self.epoch = await c.scalar(
                sa.select(poll_cursor.c.delivery_epoch).where(
                    poll_cursor.c.bot_id == self.bot_id
                )
            )
            schema = await c.scalar(sa.text("SELECT current_schema()"))
            self.schema = schema
        digest = hashlib.sha256(
            f"gymbot:sender:{schema}:{self.bot_id}:{self.epoch}".encode()
        ).digest()
        self.key = -1 - (int.from_bytes(digest[:8], "big") & (2**63 - 1))
        gate_digest = hashlib.sha256(digest + b":startup-gate").digest()
        self.gate_key = -1 - (int.from_bytes(gate_digest[:8], "big") & (2**63 - 1))
        # Одна внешняя попытка на schema/bot, включая разные эпохи.
        send_digest = hashlib.sha256(
            f"gymbot:send-gate:v1:{schema}:{self.bot_id}".encode()
        ).digest()
        self.send_key = -1 - (int.from_bytes(send_digest[:8], "big") & (2**63 - 1))
        # Отдельная libpq-сессия не занимает checkout пула бизнес-транзакций.
        url = self.engine.url.set(drivername="postgresql").render_as_string(
            hide_password=False
        )
        self.connection = await psycopg.AsyncConnection.connect(
            url, autocommit=True, connect_timeout=5
        )
        # Gate удерживается до ready: ожидающий не принимает освобождение
        # exclusive после смерти первого за доказательство готовности сервиса.
        await self.connection.execute("SELECT pg_advisory_lock(%s)", (self.gate_key,))
        cursor = await self.connection.execute(
            "SELECT pg_backend_pid(),pg_try_advisory_lock(%s)", (self.key,)
        )
        self.backend_pid, self.cold = await cursor.fetchone()
        if not self.cold:
            await self.connection.execute(
                "SELECT pg_advisory_lock_shared(%s)", (self.key,)
            )
        return self.cold

    async def ready(self):
        if self.cold:
            await self.connection.execute(
                "SELECT pg_advisory_lock_shared(%s)", (self.key,)
            )
            await self.connection.execute("SELECT pg_advisory_unlock(%s)", (self.key,))
        await self.connection.execute("SELECT pg_advisory_unlock(%s)", (self.gate_key,))

    @property
    def alive(self):
        return (
            not self.fenced
            and self.connection is not None
            and not self.connection.closed
        )

    async def active(self, *, job=None, now=None):
        if self.fenced:
            return False
        if self.connection is None or self.connection.closed:
            self.fenced = True
            return False
        connection = self.connection
        try:
            async with self.engine.connect() as c:
                current = await c.scalar(
                    sa.select(poll_cursor.c.delivery_epoch).where(
                        poll_cursor.c.bot_id == self.bot_id
                    )
                )
            if current != self.epoch:
                self.fenced = True
                return False
            # Последний SQL-await перед transport — на самой guard-сессии,
            # после закрытия engine-транзакции. Проверяем epoch и backend вместе.
            if job is None:
                query = sql.SQL(
                    "SELECT pg_backend_pid(),delivery_epoch FROM {}.poll_cursor "
                    "WHERE bot_id=%s"
                ).format(sql.Identifier(self.schema))
                values = (self.bot_id,)
            else:
                eligible = sql.SQL("")
                values = (job["id"], job["lease_token"], now)
                if job.get("publication_id"):
                    eligible = sql.SQL(
                        " AND EXISTS(SELECT 1 FROM {}.program_share "
                        "WHERE id=%s AND revoked_at IS NULL)"
                    ).format(sql.Identifier(self.schema))
                    values += (job["publication_id"],)
                query = sql.SQL(
                    "SELECT pg_backend_pid(),delivery_epoch, EXISTS(SELECT 1 FROM "
                    "{}.outbox WHERE id=%s AND status='sending' AND lease_token=%s "
                    "AND dispatch_admitted AND lease_until>%s {}) FROM {}.poll_cursor "
                    "WHERE bot_id=%s"
                ).format(
                    sql.Identifier(self.schema), eligible, sql.Identifier(self.schema)
                )
                values += (self.bot_id,)
            cursor = await connection.execute(query, values)
            row = await cursor.fetchone()
            if row is None or row[:2] != (self.backend_pid, self.epoch):
                self.fenced = True
            elif job is not None and not row[2]:
                return False
        except Exception:
            self.fenced = True
        return not self.fenced

    async def acquire_send(self):
        if not self.alive:
            return False
        connection = self.connection
        if connection is None or connection.closed:
            self.fenced = True
            return False
        try:
            cursor = await connection.execute(
                "SELECT pg_try_advisory_lock(%s)", (self.send_key,)
            )
            self.send_owned = (await cursor.fetchone())[0]
            return self.send_owned
        except BaseException:
            # Отмена могла потерять ответ уже успешного try-lock.
            self.fenced = True
            connection.pgconn.finish()
            raise

    async def release_send(self):
        if not self.send_owned:
            return
        self.send_owned = False
        connection = self.connection
        if connection is not None and not connection.closed:
            try:
                await connection.execute(
                    "SELECT pg_advisory_unlock(%s)", (self.send_key,)
                )
            except BaseException:
                # Повреждённую сессию нельзя оставить владельцем допуска.
                self.fenced = True
                connection.pgconn.finish()
                raise

    async def close(self):
        self.fenced = True
        if self.connection is not None:
            await self.connection.close()
            self.connection = None

    def __del__(self):
        # Защита одношаговых встраиваний/tests. CLI закрывает сессию явно.
        connection = getattr(self, "connection", None)
        if connection is not None and not connection.closed:
            connection.pgconn.finish()
