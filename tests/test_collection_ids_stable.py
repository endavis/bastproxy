"""Collection ids must not change between two collections in one process (#1091).

mutmut's clean pass calls ``pytest.main`` twice in one process: a stats run,
then a run with explicit test ids. In pytest 9.2.0 an id supplied through
``ids=`` (a list or a callable such as ``ids=repr``) is re-escaped on every
collection, so an id holding a character that pytest's ascii escaping rewrites
(backslash, newline, other control characters, non-ASCII) changes between the
two collections, and the second run fails with "not found" (exit 4).
``pytest.param(id=...)`` and automatic ids are stable. Use those, or plain
ASCII ids without a backslash.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = Path(__file__).resolve().parent

_SCRIPT = """
import sys
import pytest

class Collector:
    def __init__(self):
        self.ids = []

    def pytest_collection_modifyitems(self, items):
        self.ids = [item.nodeid for item in items]

runs = []
for _ in range(2):
    collector = Collector()
    pytest.main(
        ["--collect-only", "-q", "-p", "no:cacheprovider", sys.argv[1]],
        plugins=[collector],
    )
    runs.append(collector.ids)
first, second = set(runs[0]), set(runs[1])
print("COLLECTED", len(first))
for node_id in sorted(first ^ second):
    print("DIFF", ascii(node_id))
"""


def test_collection_ids_are_stable_across_two_collections() -> None:
    """No test id differs between two ``pytest.main`` collections in a process."""
    result = subprocess.run(
        [sys.executable, "-c", _SCRIPT, str(TESTS_DIR)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    lines = result.stdout.splitlines()
    collected = [line for line in lines if line.startswith("COLLECTED")]
    assert collected, result.stdout + result.stderr
    differing = [line for line in lines if line.startswith("DIFF")]
    assert not differing, "ids change between collections:\n" + "\n".join(differing)
