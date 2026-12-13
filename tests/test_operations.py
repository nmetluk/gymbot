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
