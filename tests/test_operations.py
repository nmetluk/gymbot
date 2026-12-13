"""Неизменяемые внешние доказательства и криптографическая целостность X."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidTag

from gymbot.operations.backup import decrypt, encrypt
from gymbot.operations.erasure import ErasureLedger
from gymbot.safety import SafeError


def test_ledger_missing_differs_from_initialized_empty_and_truncation(tmp_path):
    ledger = ErasureLedger(tmp_path / "ledger.jsonl", b"E" * 32)
    with pytest.raises(SafeError):
        ledger.records()
    ledger.initialize()
    assert ledger.records() == []
    record = ledger.append(uuid4(), datetime.now(UTC))
    assert ledger.records() == [record]
    ledger.path.write_bytes(b"")
    with pytest.raises(SafeError):
        ledger.records()
    ledger.path.unlink()
    with pytest.raises(SafeError):
        ledger.initialize()


def test_complete_append_recovers_checkpoint_after_interruption(tmp_path, monkeypatch):
    ledger = ErasureLedger(tmp_path / "ledger.jsonl", b"E" * 32)
    ledger.initialize()
    original = ledger._checkpoint
    monkeypatch.setattr(
        ledger, "_checkpoint", lambda raw: (_ for _ in ()).throw(OSError())
    )
    with pytest.raises(OSError):
        ledger.append(uuid4(), datetime.now(UTC))
    monkeypatch.setattr(ledger, "_checkpoint", original)
    assert len(ledger.records()) == 1
    assert len(ledger.records()) == 1


def test_encrypted_copy_requires_authentication_before_restore(tmp_path):
    raw, encrypted, restored = [
        tmp_path / name for name in ("raw", "encrypted", "restored")
    ]
    raw.write_bytes(b"synthetic-private-data" * 100000)
    info = dict(
        format_version=1,
        revision="0007_pilot",
        created_at=datetime.now(UTC).isoformat(),
    )
    encrypt(raw, encrypted, b"B" * 32, info)
    assert b"synthetic-private-data" not in encrypted.read_bytes()
    assert decrypt(encrypted, restored, b"B" * 32) == info
    assert restored.read_bytes() == raw.read_bytes()
    with pytest.raises(InvalidTag):
        decrypt(encrypted, restored, b"C" * 32)
    damaged = bytearray(encrypted.read_bytes())
    damaged[-20] ^= 1
    encrypted.write_bytes(damaged)
    with pytest.raises(InvalidTag):
        decrypt(encrypted, restored, b"B" * 32)


@pytest.mark.parametrize("command", ["pg_dump", "pg_restore"])
@pytest.mark.parametrize("query_password", [False, True])
def test_postgres_cli_password_never_reaches_argv(monkeypatch, command, query_password):
    import importlib
    from types import SimpleNamespace

    from sqlalchemy.engine import make_url

    module = importlib.import_module("gymbot.operations.backup")
    # URL-encoded двоеточие, @, /, %, Unicode и query override.
    secret = "s:@/%пароль"
    url = make_url(
        "postgresql+psycopg://user:s%3A%40%2F%25%D0%BF%D0%B0%D1%80%D0%BE%D0%BB%D1%8C@localhost/synthetic"
    )
    if query_password:
        secret = "query:@/%секрет"
        url = url.update_query_dict({"password": secret})
    calls = []
    monkeypatch.setattr(module, "executable", lambda name: name)
    monkeypatch.setattr(module.subprocess, "run", lambda *a, **k: calls.append((a, k)))
    module.pg_call(SimpleNamespace(url=url), command, ["--no-owner"])
    arguments, options = calls[0]
    dsn = make_url(arguments[0][-1])
    assert dsn.password is None and "password" not in dsn.query
    assert options["env"]["PGPASSWORD"] == secret
    assert secret not in " ".join(arguments[0])
    assert dsn.username == "user" and dsn.database == "synthetic"


def test_killed_backup_scratch_is_private_and_cleaned_on_next_start(
    tmp_path, monkeypatch
):
    import os
    import subprocess
    import sys

    from gymbot.operations.scratch import scratch

    root = tmp_path / "private-scratch"
    monkeypatch.setenv("GYMBOT_BACKUP_SCRATCH", str(root))
    code = (
        "from gymbot.operations.scratch import scratch; import time; "
        "context=scratch(); p=context.__enter__(); "
        "(p/'snapshot.dump').write_bytes(b'synthetic-private-data'); "
        "print('ready',flush=True); time.sleep(30)"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", code],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=dict(os.environ),
    )
    try:
        assert process.stdout.readline().strip() == b"ready"
        remnants = list(root.glob("job-*/snapshot.dump"))
        assert len(remnants) == 1
        if os.name == "posix":
            assert root.stat().st_mode & 0o077 == 0
        # Пока писатель жив, не удалять его scratch.
        with pytest.raises(OSError):
            with scratch():
                pass
        process.kill()
        process.wait(timeout=10)
        assert remnants[0].exists()  # SIGKILL не исполняет finally.
        with scratch() as clean:
            assert not remnants[0].exists()
            assert not list(clean.iterdir())
        assert not list(root.glob("job-*"))
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        process.stdout.close()
