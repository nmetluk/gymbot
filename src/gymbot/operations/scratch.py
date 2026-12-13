"""Отдельный приватный scratch; межпроцессная блокировка и уборка после аварии."""

import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def scratch(*, forbidden=None):
    default = Path(tempfile.gettempdir()) / (
        "gymbot-private-scratch-"
        + (str(os.getuid()) if os.name == "posix" else "service")
    )
    root = Path(os.environ.get("GYMBOT_BACKUP_SCRATCH", str(default)))
    if root.is_symlink():
        raise ValueError("scratch_symlink")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if forbidden is not None and root.resolve().is_relative_to(
        Path(forbidden).resolve()
    ):
        raise ValueError("scratch_inside_backup_directory")
    stat = root.stat()
    if os.name == "posix" and (stat.st_uid != os.getuid() or stat.st_mode & 0o077):
        raise ValueError("scratch_must_be_private")
    with open(root / ".lock", "a+b") as lock:
        os.chmod(root / ".lock", 0o600)
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            lock.write(b"0")
            lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            # Удаляем только собственные job-каталоги под отдельным root.
            # Активный другой процесс держал бы lock и не допустил уборку.
            for old in root.glob("job-*"):
                if old.is_dir() and not old.is_symlink():
                    shutil.rmtree(old)
            with tempfile.TemporaryDirectory(prefix="job-", dir=root) as temporary:
                yield Path(temporary)
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
