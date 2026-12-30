"""Records and updates keep creation order when their timestamps tie (#320)."""

import datetime
from collections import deque

from bastproxy.libs.records.rtypes.base import BaseRecord
from bastproxy.libs.records.rtypes.networkdata import NetworkDataLine
from bastproxy.libs.records.rtypes.update import TrackedUpdate

SAME = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
LATER = SAME + datetime.timedelta(seconds=1)


def test_base_record_ties_order_by_creation() -> None:
    first, second = BaseRecord(), BaseRecord()
    first.created = second.created = SAME
    assert sorted([second, first]) == [first, second]


def test_base_record_timestamp_beats_sequence() -> None:
    first, second = BaseRecord(), BaseRecord()
    first.created, second.created = LATER, SAME
    assert sorted([first, second]) == [second, first]


def test_tracked_record_ties_order_by_creation() -> None:
    first, second = NetworkDataLine("one"), NetworkDataLine("two")
    first._tracking_created = second._tracking_created = SAME
    assert first.created == second.created
    assert sorted([second, first]) == [first, second]


def test_tracked_record_timestamp_beats_sequence() -> None:
    first, second = NetworkDataLine("one"), NetworkDataLine("two")
    first._tracking_created, second._tracking_created = LATER, SAME
    assert sorted([first, second]) == [second, first]


def test_base_record_updates_tie_order_by_creation() -> None:
    record = BaseRecord()
    record.addupdate("Info", "one")
    record.addupdate("Info", "two")
    record._updates = deque(entry.replace(created_time=SAME) for entry in record._updates)
    first, second = record.updates
    assert first.time_taken == second.time_taken
    assert sorted([second, first]) == [first, second]


def test_tracked_update_timestamp_beats_sequence() -> None:
    record = BaseRecord()
    record.addupdate("Info", "one")
    record.addupdate("Info", "two")
    entry_one, entry_two = record._updates
    record._updates = deque(
        [entry_one.replace(created_time=LATER), entry_two.replace(created_time=SAME)]
    )
    first, second = record.updates
    assert sorted([first, second]) == [second, first]


def test_tracked_record_updates_tie_order_by_creation() -> None:
    line = NetworkDataLine("x")
    line.addupdate("Info", "one")
    line.addupdate("Info", "two")
    one, two = (u for u in line.updates if u.action in ("one", "two"))
    first = TrackedUpdate(line, one.entry.replace(created_time=SAME))
    second = TrackedUpdate(line, two.entry.replace(created_time=SAME))
    assert sorted([second, first]) == [first, second]
