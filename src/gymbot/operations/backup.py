"""PG17 dump, потоковый AES-GCM и восстановление только в пустую БД."""

import asyncio
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from gymbot.operations import gate
from gymbot.operations.erasure import replay_rows
from gymbot.operations.recovery import fence_rows
from gymbot.operations.scratch import scratch
from gymbot.safety import Code, protected
from gymbot.storage.migrate import alembic_config

MAGIC = b"GYMBOTBK1"
CHUNK = 1024 * 1024


def executable(name):
    root = os.environ.get("PGBIN")
    path = (
        str(Path(root) / (name + (".exe" if os.name == "nt" else "")))
        if root
        else shutil.which(name)
    )
    if not path:
        raise RuntimeError("pg17_binary_missing")
    version = subprocess.run(
        [path, "--version"], capture_output=True, check=True
    ).stdout.decode("ascii", errors="replace")
    if not re.search(r"\b17\.", version):
        raise RuntimeError("pg17_binary_required")
    return path


def pg_call(engine, name, arguments, *, credential_directory):
    environment = dict(os.environ)
    original = engine.url
    # URL.set(password=None) сохраняет прежний пароль; URL в argv не используем.
    query = dict(original.query)
    password = query.pop("password", original.password)
    passfile = query.pop("passfile", None)
    if password is not None:
        if not isinstance(password, str):
            raise ValueError("single_password_required")
        environment.pop("PGPASSWORD", None)
    if passfile is not None:
        if not isinstance(passfile, str):
            raise ValueError("single_passfile_required")
        environment["PGPASSFILE"] = passfile
    # В query есть и другие секреты libpq (sslpassword, PIN в sslkey URI).
    # Ни один параметр соединения не передаётся в argv, включая будущие ключи.
    parameters = dict(
        host=original.host,
        port=original.port,
        user=original.username,
        dbname=original.database,
        password=password,
    )
    parameters.update(query)
    lines = ["[gymbot]"]
    for key, value in parameters.items():
        if value is None:
            continue
        if key == "service" or not re.fullmatch(r"[a-z_]+", key):
            raise ValueError("unsupported_service_parameter")
        if isinstance(value, tuple):
            if key not in {"host", "port"}:
                raise ValueError("unsupported_repeated_parameter")
            value = ",".join(value)
        value = str(value)
        # Формат service-файла не поддерживает многострочные значения.
        if value != value.strip() or any(c in value for c in "\r\n\0"):
            raise ValueError("unsupported_service_value")
        lines.append(key + "=" + value)
    descriptor, path = tempfile.mkstemp(prefix="libpq-", dir=credential_directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as output:
            output.write("\n".join(lines) + "\n")
            output.flush()
            os.fsync(output.fileno())
        environment["PGSERVICEFILE"] = path
        subprocess.run(
            [executable(name), *arguments, "--dbname", "service=gymbot"],
            env=environment,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
    finally:
        Path(path).unlink(missing_ok=True)


def encrypt(source, destination, key, info):
    if len(key) != 32:
        raise ValueError("key_length")
    nonce = os.urandom(12)
    encoded = json.dumps(info, sort_keys=True).encode()
    header = MAGIC + nonce + struct.pack(">I", len(encoded)) + encoded
    cipher = Cipher(algorithms.AES256(key), modes.GCM(nonce)).encryptor()
    cipher.authenticate_additional_data(header)
    with open(source, "rb") as incoming, open(destination, "xb") as outgoing:
        os.chmod(destination, 0o600)
        outgoing.write(header)
        size = 0
        while block := incoming.read(CHUNK):
            size += len(block)
            if size > 2**36 - 32:
                raise ValueError("gcm_size_limit")
            outgoing.write(cipher.update(block))
        outgoing.write(cipher.finalize())
        outgoing.write(cipher.tag)
        outgoing.flush()
        os.fsync(outgoing.fileno())


def decrypt(source, destination, key):
    with open(source, "rb") as incoming:
        if incoming.read(len(MAGIC)) != MAGIC:
            raise ValueError("backup_format")
        nonce = incoming.read(12)
        length = struct.unpack(">I", incoming.read(4))[0]
        if not 0 < length < 4096:
            raise ValueError("backup_metadata")
        encoded = incoming.read(length)
        header = MAGIC + nonce + struct.pack(">I", length) + encoded
        start = incoming.tell()
        incoming.seek(-16, 2)
        end = incoming.tell()
        tag = incoming.read(16)
        if end < start:
            raise ValueError("backup_size")
        cipher = Cipher(algorithms.AES256(key), modes.GCM(nonce, tag)).decryptor()
        cipher.authenticate_additional_data(header)
        incoming.seek(start)
        remaining = end - start
        with open(destination, "wb") as outgoing:
            os.chmod(destination, 0o600)
            while remaining:
                block = incoming.read(min(CHUNK, remaining))
                if not block:
                    raise ValueError("backup_truncated")
                remaining -= len(block)
                outgoing.write(cipher.update(block))
            outgoing.write(
                cipher.finalize()
            )  # До успешной проверки pg_restore не вызывается.
        info = json.loads(encoded)
        if info["format_version"] != 1:
            raise ValueError("backup_version")
        return info


@protected(Code.BACKUP)
async def backup(engine, destination, key, now=None):
    now = now or datetime.now(UTC)
    async with engine.connect() as c:
        await gate.require_ready(c)
        schema = await c.scalar(sa.text("SELECT current_schema()"))
        revision = await c.scalar(sa.text("SELECT version_num FROM alembic_version"))
    info = dict(
        format_version=1, created_at=now.isoformat(), schema=schema, revision=revision
    )
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with (
        scratch(forbidden=destination.parent) as private,
        tempfile.TemporaryDirectory(
            prefix=".gymbot-backup-", dir=destination.parent
        ) as temporary,
    ):
        raw = private / "snapshot.dump"
        await asyncio.to_thread(
            pg_call,
            engine,
            "pg_dump",
            [
                "--format=custom",
                "--no-owner",
                "--no-acl",
                "--schema",
                schema,
                "--file",
                str(raw),
            ],
            credential_directory=private,
        )
        encrypted = Path(temporary) / "snapshot.enc"
        await asyncio.to_thread(encrypt, raw, encrypted, key, info)
        # Полный fsync архива предшествует атомарной публикации без перезаписи.
        os.link(encrypted, destination)
    return info


@protected(Code.RESTORE)
async def restore(engine, source, key, ledger, now=None):
    now = now or datetime.now(UTC)
    # Проверка внешнего журнала предшествует любой записи в целевую БД.
    ledger.records()
    with open(source, "rb") as incoming:
        digest = hashlib.file_digest(incoming, "sha256").hexdigest()
    with scratch(forbidden=Path(source).parent) as temporary:
        raw = temporary / "snapshot.dump"
        info = await asyncio.to_thread(decrypt, source, raw, key)
        if info["revision"] not in {
            "0006_reports_navigation",
            "0007_pilot",
            "0008_input_cleanup",
            "0009_dispatch_admission",
            "0010_bot_cleanup",
            "0011_exercise_chart",
            "0012_results_export",
            "0013_program_sharing",
        }:
            raise ValueError("unsupported_backup_revision")
        created = datetime.fromisoformat(info["created_at"])
        if now - created > timedelta(days=30) or created > now + timedelta(minutes=5):
            raise ValueError("backup_outside_retention")
        schema = info["schema"]
        async with engine.begin() as c:
            # Не допускаем replay/fence в public при импорте другой схемы.
            current = await c.scalar(sa.text("SELECT current_schema()"))
            if current != schema:
                path = await c.scalar(sa.text("SHOW search_path"))
                configured = await c.scalar(
                    sa.text("SELECT parse_ident(:path)"), {"path": path}
                )
                if configured != [schema]:
                    raise ValueError("restore_search_path_mismatch")
            progress = await gate.state(c, schema)
            if progress is not None and progress["backup_digest"] != digest:
                raise ValueError("different_restore_already_started")
            if progress is None:
                count = await c.scalar(
                    sa.text(
                        "SELECT count(*) FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid=c.relnamespace "
                        "WHERE n.nspname !~ '^pg_' "
                        "AND n.nspname NOT IN ('information_schema','gymbot_control')"
                    )
                )
                if count:
                    raise ValueError("restore_target_not_empty")
                await gate.prepare(c)
                await c.execute(
                    gate.restore_state.insert().values(
                        schema_name=schema, backup_digest=digest, stage="importing"
                    )
                )
        # Только служебная строка заблокирована во время внешнего pg_restore.
        async with engine.begin() as c:
            progress = await gate.state(c, schema, lock=True)
            if progress["stage"] == "importing":
                await asyncio.to_thread(
                    pg_call,
                    engine,
                    "pg_restore",
                    [
                        "--single-transaction",
                        "--exit-on-error",
                        "--clean",
                        "--if-exists",
                        "--no-owner",
                        "--no-acl",
                        str(raw),
                    ],
                    credential_directory=temporary,
                )
                await gate.update(c, schema, stage="imported")
        async with engine.begin() as c:
            progress = await gate.state(c, schema, lock=True)
            if progress["stage"] == "imported":
                await c.run_sync(
                    lambda sync: command.upgrade(alembic_config(sync), "head")
                )
                removed = await replay_rows(c, ledger, now)
                await gate.update(c, schema, stage="replayed", erased_profiles=removed)
        async with engine.begin() as c:
            progress = await gate.state(c, schema, lock=True)
            if progress["stage"] == "replayed":
                epochs = await fence_rows(c, now)
                await gate.update(c, schema, stage="ready", epochs=epochs)
            progress = await gate.state(c, schema)
    return dict(
        info, erased_profiles=progress["erased_profiles"], epochs=progress["epochs"]
    )
