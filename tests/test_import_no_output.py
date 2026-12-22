"""Importing the package must not write to standard output (#1144)."""

import os
import subprocess
import sys
from pathlib import Path


def test_import_prints_nothing(tmp_path: Path) -> None:
    """`import bastproxy` leaves standard output empty."""
    env = {**os.environ, "BASTPROXY_HOME": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, "-c", "import bastproxy"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
