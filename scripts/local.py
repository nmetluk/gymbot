"""Миграция, demo и интеграция для синтетической БД из compose.yaml, без секретов."""

import argparse
import os
import subprocess
import sys
from pathlib import Path

from gymbot.__main__ import main

parser = argparse.ArgumentParser(description="Локальная синтетическая БД Gymbot")
parser.add_argument("command", choices=["migrate", "demo", "check"])
arguments = parser.parse_args()
url = "postgresql+psycopg://gymbot_dev:local_synthetic_only@127.0.0.1:55432/gymbot_dev"
os.environ.setdefault("GYMBOT_DATABASE_URL", url)
os.environ.setdefault("GYMBOT_BOT_ID", "999")
if arguments.command == "check":
    os.environ.setdefault("GYMBOT_TEST_DATABASE_URL", url)
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("check.py")), "--integration"],
        check=False,
    )
    raise SystemExit(result.returncode)
sys.argv = [sys.argv[0], arguments.command]
raise SystemExit(main())
