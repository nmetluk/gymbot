"""Отдельный приватный scratch; межпроцессная блокировка и уборка после аварии."""

import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

NAMESPACE = "gymbot-v1"
OWNER_MARK = b"gymbot-scratch:v1\n"
JOB_MARK = b"gymbot-job:v1\n"


def linked(path):
    return path.is_symlink() or path.is_junction()


def marker(path, content):
    with open(path, "xb") as output:
        os.chmod(path, 0o600)
        output.write(content)
        output.flush()
        os.fsync(output.fileno())
    sync_directory(path.parent)


def sync_directory(path):
    if os.name == "posix":
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def marked(path, content):
    return (
        not linked(path)
        and path.is_file()
        and path.stat().st_size == len(content)
        and path.read_bytes() == content
    )


@contextmanager
def scratch(*, forbidden=None):
    default = Path(tempfile.gettempdir()) / (
        "gymbot-private-scratch-"
        + (str(os.getuid()) if os.name == "posix" else "service")
    )
    root = Path(os.environ.get("GYMBOT_BACKUP_SCRATCH", str(default)))
    if linked(root):
        raise ValueError("scratch_symlink")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if forbidden is not None and root.resolve().is_relative_to(
        Path(forbidden).resolve()
    ):
        raise ValueError("scratch_inside_backup_directory")
    stat = root.stat()
    if os.name == "posix" and (stat.st_uid != os.getuid() or stat.st_mode & 0o077):
        raise ValueError("scratch_must_be_private")
    # Не присваиваем существующие job-* произвольного приватного каталога.
    # Выделенное поддерево и маркеры создаёт только Gymbot.
    owned = root / NAMESPACE
    try:
        owned.mkdir(mode=0o700)
    except FileExistsError:
        pass
    else:
        marker(owned / ".gymbot-owner", OWNER_MARK)
        sync_directory(root)
    if linked(owned) or not marked(owned / ".gymbot-owner", OWNER_MARK):
        raise ValueError("scratch_namespace_not_owned")
    stat = owned.stat()
    if os.name == "posix" and (stat.st_uid != os.getuid() or stat.st_mode & 0o077):
        raise ValueError("scratch_namespace_not_private")
    root = owned
    if linked(root / ".lock"):
        raise ValueError("scratch_lock_symlink")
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
                if (
                    old.is_dir()
                    and not linked(old)
                    and marked(old / ".gymbot-job", JOB_MARK)
                ):
                    shutil.rmtree(old)
            with tempfile.TemporaryDirectory(prefix="job-", dir=root) as temporary:
                marker(Path(temporary) / ".gymbot-job", JOB_MARK)
                sync_directory(root)
                yield Path(temporary)
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
