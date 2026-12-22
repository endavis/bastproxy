"""Tests for private dependency names bastproxy relies on.

bastproxy reads and writes private telnetlib3 attributes and imports
pydatatracker internals, so a rename in either dependency must fail
CI here rather than at runtime (issue #1141).
"""

from __future__ import annotations

from pydatatracker.tracked import TrackedDict, TrackedList
from pydatatracker.types.actor import current_actor
from pydatatracker.utils.changelog import ChangeLogEntry
from telnetlib3 import TelnetReaderUnicode


def test_private_dependency_names_still_exist() -> None:
    """Assert every private name bastproxy uses is still present."""
    reader = TelnetReaderUnicode(fn_encoding=lambda **_kw: "utf8")
    for name in (
        "_buffer",
        "_wakeup_waiter",
        "_process_chunk",
        "_mccp2_decompressor",
        "_in_mccp2_mode",
    ):
        assert hasattr(reader, name), f"telnetlib3 no longer defines {name}"

    assert hasattr(current_actor, "get")
    assert ChangeLogEntry is not None
    assert hasattr(TrackedList, "_tracking_remove_child_tracked_item")
    assert hasattr(TrackedDict, "_tracking_remove_child_tracked_item")
