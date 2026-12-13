"""CI Windows: свой временный кластер из PG17 binaries, без установки службы."""

import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
binary_dir = Path(os.environ["PGBIN"])
version = subprocess.check_output(
    [str(binary_dir / "postgres.exe"), "--version"], text=True
)
if not version.startswith("postgres (PostgreSQL) 17."):
    raise SystemExit("PGBIN должен указывать на PostgreSQL 17.")
print(version.strip(), flush=True)
with socket.socket() as reservation:
    reservation.bind(("127.0.0.1", 0))
    port = reservation.getsockname()[1]
with tempfile.TemporaryDirectory(prefix="gymbot-pg17-") as temporary:
    data = Path(temporary) / "data"
    log = Path(temporary) / "server.log"

    def pg(command, *args):
        subprocess.run(
            [str(binary_dir / f"{command}.exe"), *map(str, args)], check=True, cwd=root
        )

    pg(
        "initdb",
        "-D",
        data,
        "-A",
        "trust",
        "-U",
        "gymbot_test",
        "--no-locale",
        "-E",
        "UTF8",
    )
    started = False
    try:
        pg(
            "pg_ctl",
            "-D",
            data,
            "-l",
            log,
            "-o",
            f"-h 127.0.0.1 -p {port}",
            "-w",
            "start",
        )
        started = True
        pg(
            "createdb",
            "-h",
            "127.0.0.1",
            "-p",
            port,
            "-U",
            "gymbot_test",
            "gymbot_test",
        )
        environment = dict(os.environ)
        url = f"postgresql+psycopg://gymbot_test@127.0.0.1:{port}/gymbot_test"
        environment.update(
            GYMBOT_DATABASE_URL=url, GYMBOT_TEST_DATABASE_URL=url, GYMBOT_BOT_ID="999"
        )
        environment.pop("GYMBOT_TELEGRAM_TOKEN", None)
        for arguments in (
            ["-m", "gymbot", "migrate"],
            ["-m", "gymbot", "migrate"],
            ["-m", "gymbot", "demo"],
            ["scripts/check.py", "--integration"],
        ):
            subprocess.run(
                [sys.executable, *arguments], cwd=root, env=environment, check=True
            )
    finally:
        if started:
            pg("pg_ctl", "-D", data, "-m", "immediate", "-w", "stop")
