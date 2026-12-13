"""CI Windows: своя БД в предустановленном PG17 одноразовой VM GitHub Actions."""

import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from sqlalchemy.engine import URL

root = Path(__file__).resolve().parents[1]
binary_dir = Path(os.environ["PGBIN"])
version = subprocess.check_output(
    [str(binary_dir / "postgres.exe"), "--version"], text=True
)
if not version.startswith("postgres (PostgreSQL) 17."):
    raise SystemExit("PGBIN должен указывать на PostgreSQL 17.")
print(version.strip(), flush=True)
# PGUSER/PGPASSWORD задаёт официальный синтетический образ runner, не пользователь.
admin_env = dict(os.environ)
username = admin_env["PGUSER"]
database_name = "gymbot_ci_" + uuid4().hex


def pg(command, *args):
    subprocess.run(
        [
            str(binary_dir / f"{command}.exe"),
            "-h",
            "127.0.0.1",
            "-p",
            "5432",
            "-U",
            username,
            *args,
        ],
        env=admin_env,
        check=True,
        cwd=root,
    )


pg("createdb", database_name)
try:
    environment = dict(admin_env)
    url = URL.create(
        "postgresql+psycopg",
        username=username,
        password=admin_env["PGPASSWORD"],
        host="127.0.0.1",
        port=5432,
        database=database_name,
    ).render_as_string(hide_password=False)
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
    pg("dropdb", database_name)
