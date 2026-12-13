"""Одинаковая точка проверки на Linux, macOS и Windows."""

import argparse
import os
import subprocess
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument(
    "--integration", action="store_true", help="Также проверить PostgreSQL 17"
)
parser.add_argument("--evidence", help="JSON с фактическими доказательствами 01–42")
arguments = parser.parse_args()
if arguments.integration and not os.environ.get("GYMBOT_TEST_DATABASE_URL"):
    parser.error(
        "Для интеграции задайте GYMBOT_TEST_DATABASE_URL синтетической БД PG17."
    )
root = Path(__file__).resolve().parents[1]
tests = ["pytest", "tests"]
if arguments.evidence:
    if not arguments.integration:
        parser.error("--evidence требует --integration")
    tests.extend(["--junitxml", str(Path(arguments.evidence).with_suffix(".xml"))])
if not arguments.integration:
    tests.append("--ignore=tests/integration")
for command in (
    ["ruff", "format", "--check", "."],
    ["ruff", "check", "."],
    tests,
):
    result = subprocess.run([sys.executable, "-m", *command], cwd=root, check=False)
    if result.returncode:
        sys.exit(result.returncode)
if arguments.evidence:
    from gymbot.verification.evidence import build

    if not build(Path(arguments.evidence).with_suffix(".xml"), arguments.evidence):
        sys.exit("Матрица 01–42 не подтверждена полным JUnit.")
