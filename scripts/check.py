"""Одинаковая точка проверки на Linux, macOS и Windows."""

import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
for arguments in (
    ["ruff", "format", "--check", "."],
    ["ruff", "check", "."],
    ["pytest"],
):
    result = subprocess.run([sys.executable, "-m", *arguments], cwd=root, check=False)
    if result.returncode:
        sys.exit(result.returncode)
