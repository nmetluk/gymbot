"""Неизменяемые внешние доказательства и криптографическая целостность X."""

from datetime import UTC, datetime
from pathlib import Path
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
def test_postgres_cli_password_never_reaches_argv(
    tmp_path, monkeypatch, command, query_password
):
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
    from configparser import ConfigParser

    calls = []
    monkeypatch.setattr(module, "executable", lambda name: name)

    def called(*args, **kwargs):
        config = ConfigParser(interpolation=None)
        config.read(kwargs["env"]["PGSERVICEFILE"], encoding="utf-8")
        calls.append((args, kwargs, dict(config["gymbot"])))

    monkeypatch.setattr(module.subprocess, "run", called)
    module.pg_call(
        SimpleNamespace(url=url), command, ["--no-owner"], credential_directory=tmp_path
    )
    arguments, options, parameters = calls[0]
    assert arguments[0][-1] == "service=gymbot"
    assert parameters["password"] == secret
    assert "PGPASSWORD" not in options["env"]
    assert secret not in " ".join(arguments[0])
    assert parameters["user"] == "user" and parameters["dbname"] == "synthetic"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("command", ["pg_dump", "pg_restore"])
@pytest.mark.parametrize("parameter", ["sslpassword", "sslkey", "options"])
def test_all_libpq_query_values_stay_out_of_argv(
    tmp_path, monkeypatch, command, parameter
):
    import importlib
    from types import SimpleNamespace

    from sqlalchemy.engine import URL

    module = importlib.import_module("gymbot.operations.backup")
    marker = "synthetic_private_marker:@/%"
    url = URL.create(
        "postgresql+psycopg",
        host="localhost",
        database="synthetic",
        query={parameter: marker},
    )
    calls = []
    monkeypatch.setattr(module, "executable", lambda name: name)

    def called(arguments, **kwargs):
        private = Path(kwargs["env"]["PGSERVICEFILE"])
        assert marker not in " ".join(arguments)
        assert parameter + "=" + marker in private.read_text(encoding="utf-8")
        calls.append(True)

    monkeypatch.setattr(module.subprocess, "run", called)
    module.pg_call(SimpleNamespace(url=url), command, [], credential_directory=tmp_path)
    assert calls == [True] and not list(tmp_path.iterdir())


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
        remnants = list(root.glob("gymbot-v1/job-*/snapshot.dump"))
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
            assert [p.name for p in clean.iterdir()] == [".gymbot-job"]
        assert not list(root.glob("gymbot-v1/job-*"))
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        process.stdout.close()


def test_scratch_preserves_foreign_objects_and_symlink_targets(tmp_path, monkeypatch):
    from gymbot.operations.scratch import JOB_MARK, marker, scratch

    base = tmp_path / "private"
    base.mkdir(mode=0o700)
    monkeypatch.setenv("GYMBOT_BACKUP_SCRATCH", str(base))
    foreign = base / "job-personal"
    foreign.mkdir()
    (foreign / "keep").write_bytes(b"foreign")
    (base / "keep-file").write_bytes(b"foreign")
    with scratch() as job:
        namespace = job.parent
    stranger = namespace / "job-unmarked"
    stranger.mkdir()
    (stranger / "keep").write_bytes(b"foreign")
    own = namespace / "job-interrupted"
    own.mkdir()
    marker(own / ".gymbot-job", JOB_MARK)
    (own / "snapshot.dump").write_bytes(b"synthetic-private-data")
    target = tmp_path / "outside"
    target.mkdir()
    (target / "keep").write_bytes(b"foreign")
    linked = namespace / "job-link"
    try:
        linked.symlink_to(target, target_is_directory=True)
        (own / "link").symlink_to(target, target_is_directory=True)
        symlinks_available = True
    except OSError:
        symlinks_available = False  # Windows без права создания symlink.
    with scratch():
        assert not own.exists()
        assert (foreign / "keep").read_bytes() == b"foreign"
        assert (base / "keep-file").read_bytes() == b"foreign"
        assert (stranger / "keep").read_bytes() == b"foreign"
        assert (target / "keep").read_bytes() == b"foreign"
        if symlinks_available:
            assert linked.is_symlink()


def test_scratch_refuses_existing_unmarked_namespace(tmp_path, monkeypatch):
    from gymbot.operations.scratch import scratch

    base = tmp_path / "private"
    namespace = base / "gymbot-v1"
    namespace.mkdir(mode=0o700, parents=True)
    # mkdir parents использует umask; отдельно закрываем базовый каталог.
    base.chmod(0o700)
    personal = namespace / "job-personal"
    personal.mkdir()
    (personal / "keep").write_bytes(b"foreign")
    monkeypatch.setenv("GYMBOT_BACKUP_SCRATCH", str(base))
    with pytest.raises(ValueError):
        with scratch():
            pass
    assert (personal / "keep").read_bytes() == b"foreign"
