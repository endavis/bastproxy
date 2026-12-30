"""A line keeps its lock and its change entries on pydatatracker 0.4.0 (#1203).

The library's whole-object lock would also freeze ``was_sent`` and, on a move, would unlock a
line that no live parent locks. These tests pin what core relies on: a locked line refuses every
tracked field except ``was_sent``, keeps that lock when it is stored somewhere else, and records
its lock entries once.
"""

import subprocess
import sys
import textwrap
from typing import Any

import pytest

from bastproxy.libs.records.managers.records import RMANAGER
from bastproxy.libs.records.rtypes.base import BaseRecord
from bastproxy.libs.records.rtypes.networkdata import _LINE_FIELDS, NetworkData, NetworkDataLine

# A value for each tracked field that differs from the one a fresh line holds.
_NEW_VALUES: dict[str, Any] = {
    "line": "changed",
    "send": False,
    "is_prompt": True,
    "had_line_endings": False,
    "prelogin": True,
    "preamble": False,
    "color": "@R",
    "line_modified": True,
    "was_sent": True,
    "originated": "client",
    "line_type": "COMMAND-TELNET",
    "split_from": None,
    "mxp_mode": None,
    "links": (),
}
_LOCKED_FIELDS = [name for name in _LINE_FIELDS if name != "was_sent"]


def _lock_entries(record: Any) -> int:
    """Count the lock entries a record holds."""
    return sum(1 for entry in record.tracking_changes() if entry.extra.get("action") == "lock")


def _assert_refused(line: NetworkDataLine) -> None:
    """Every tracked field but ``was_sent`` refuses a write, and ``was_sent`` takes one."""
    for name in _LOCKED_FIELDS:
        with pytest.raises(RuntimeError):
            setattr(line, name, _NEW_VALUES[name])
    assert line.was_sent is False
    line.was_sent = True
    assert line.was_sent is True


def test_new_values_cover_every_tracked_field() -> None:
    assert set(_NEW_VALUES) == set(_LINE_FIELDS)


def test_a_new_line_tracks_its_fields_without_recording_their_first_values() -> None:
    line = NetworkDataLine("first", color="@G")
    assert line.tracking_changes() == []
    assert line.tracking_get_original_value("line") == "first"
    assert line.tracking_get_original_value("color") == "@G"
    assert not line.line_modified
    line.line = "second"
    assert [e.extra["location"] for e in line.tracking_changes()] == ["line", "line_modified"]


def test_a_line_that_cannot_be_decoded_registers_no_record() -> None:
    before = dict(RMANAGER.get_types()).get("NetworkDataLine", 0)
    with pytest.raises(UnicodeDecodeError):
        NetworkDataLine(b"\xff\xfe")
    assert dict(RMANAGER.get_types()).get("NetworkDataLine", 0) == before


def test_locked_line_refuses_every_field_but_was_sent() -> None:
    line = NetworkDataLine("a")
    line.tracking_lock()
    _assert_refused(line)


def test_locked_list_locks_its_lines_but_not_was_sent() -> None:
    net_data = NetworkData("a")
    net_data.tracking_lock()
    _assert_refused(net_data[0])


def test_deleting_a_field_of_a_locked_line_is_refused() -> None:
    line = NetworkDataLine("a")
    line.tracking_lock()
    for name in _LOCKED_FIELDS:
        with pytest.raises(RuntimeError):
            delattr(line, name)


def test_locked_line_stays_locked_in_a_new_list_while_the_old_one_lives() -> None:
    old = NetworkData("a")
    line = old[0]
    line.tracking_lock()
    new = NetworkData()
    new.append(line)
    assert not new.locked
    _assert_refused(line)


def test_locked_line_stays_locked_in_a_new_list_after_the_old_one_is_gone() -> None:
    old = NetworkData("a")
    line = old[0]
    old.tracking_lock()
    del old
    new = NetworkData()
    new.append(line)
    _assert_refused(line)


def test_locked_line_stays_locked_when_popped_from_an_unlocked_list() -> None:
    net_data = NetworkData(["a", "b"])
    line = net_data[0]
    line.tracking_lock()
    assert net_data.pop(0) is line
    _assert_refused(line)


def test_locked_line_stays_locked_as_another_lines_split_from() -> None:
    source = NetworkDataLine("a")
    source.tracking_lock()
    other = NetworkDataLine("b")
    other.split_from = source
    _assert_refused(source)


def test_lock_entries_are_recorded_once_for_a_line_locked_twice() -> None:
    once = NetworkDataLine("a")
    once.tracking_lock()
    expected = _lock_entries(once)
    assert expected > 0
    twice = NetworkDataLine("a")
    twice.tracking_lock()
    twice.tracking_lock()
    assert _lock_entries(twice) == expected


def test_lock_entries_are_recorded_once_for_line_then_list() -> None:
    once = NetworkDataLine("a")
    once.tracking_lock()
    expected = _lock_entries(once)
    net_data = NetworkData("a")
    line = net_data[0]
    line.tracking_lock()
    net_data.tracking_lock()
    assert _lock_entries(line) == expected


def test_lock_entries_are_recorded_once_for_list_then_line() -> None:
    once = NetworkDataLine("a")
    once.tracking_lock()
    expected = _lock_entries(once)
    net_data = NetworkData("a")
    line = net_data[0]
    net_data.tracking_lock()
    line.tracking_lock()
    assert _lock_entries(line) == expected


def test_lock_entries_are_recorded_once_for_list_line_list() -> None:
    once = NetworkDataLine("a")
    once.tracking_lock()
    expected = _lock_entries(once)
    net_data = NetworkData("a")
    line = net_data[0]
    net_data.tracking_lock()
    line.tracking_lock()
    net_data.tracking_lock()
    assert _lock_entries(line) == expected


def test_lock_entries_of_a_shared_split_from_are_recorded_once() -> None:
    alone = NetworkDataLine("src")
    only = NetworkDataLine("one")
    only.split_from = alone
    only.tracking_lock()
    expected = _lock_entries(alone)
    assert expected > 0
    source = NetworkDataLine("src")
    first, second = NetworkDataLine("one"), NetworkDataLine("two")
    first.split_from = source
    second.split_from = source
    first.tracking_lock()
    second.tracking_lock()
    assert _lock_entries(source) == expected


@pytest.mark.parametrize("make", [BaseRecord, lambda: NetworkDataLine("a")])
def test_callers_reserved_extra_keys_are_kept_under_a_prefix(make: Any) -> None:
    record = make()
    record.addupdate("Info", "x", extra={"creation_sequence": "mine", "path": "mine", "k": 1})
    update = next(u for u in record.updates if u.action == "x")
    assert update.extra["extra_creation_sequence"] == "mine"
    assert update.extra["extra_path"] == "mine"
    assert "creation_sequence" not in update.extra
    assert "path" not in update.extra
    assert update.creation_sequence >= 0


def test_base_record_update_keeps_stack_uuid_and_sequence_with_capture_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(RMANAGER, "capture_stacks", True)
    record = BaseRecord()
    record.addupdate("Info", "first")
    record.addupdate("Info", "second")
    first, second = record.updates
    assert first.stack
    assert first.uuid != second.uuid
    assert 0 <= first.creation_sequence < second.creation_sequence
    assert first.entry.uuid == record._updates[0].uuid


def test_an_entry_pydatatracker_makes_has_no_sequence() -> None:
    line = NetworkDataLine("a")
    line.line = "b"
    changes = [u for u in line.updates if u.creation_sequence < 0]
    assert changes


_NO_WARNINGS = textwrap.dedent(
    """
    import warnings

    warnings.simplefilter("ignore")
    warnings.filterwarnings(
        "error",
        message=r".*(use tracking_|supported from|removal no earlier).*",
        category=DeprecationWarning,
    )
    from bastproxy.libs.records.rtypes.dictrecord import BaseDictRecord
    from bastproxy.libs.records.rtypes.networkdata import NetworkData, NetworkDataLine

    line = NetworkDataLine("a", originated="mud")
    line.line = "b"
    line.addupdate("Info", "x")
    line.tracking_lock()
    line.was_sent = True
    line.format()
    net_data = NetworkData(["a", "b"])
    net_data.append("c")
    net_data.tracking_lock()
    rec = BaseDictRecord(data={"a": 1})
    rec["b"] = 2
    rec.tracking_lock()
    print("ok")
    """
)


def test_records_raise_no_pydatatracker_deprecation_warning() -> None:
    """Class definitions warn at import, so this runs in a fresh interpreter."""
    result = subprocess.run(
        [sys.executable, "-I", "-c", _NO_WARNINGS],
        capture_output=True,
        text=True,
        check=False,
        env=None,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
