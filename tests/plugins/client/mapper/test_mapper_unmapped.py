"""Tests for the mapper areas and unmapped commands."""

from typing import Any

from bastproxy.plugins.core.commands import CommandResult

from .conftest import Harness


def _run(h: Harness, command: str, **args: Any) -> CommandResult:
    h.args = args
    result = getattr(h.plugin, f"_command_{command}")()
    assert isinstance(result, CommandResult)
    return result


def _lines(result: CommandResult) -> list[str]:
    return [result.message] if isinstance(result.message, str) else list(result.message)


def _cells(result: CommandResult) -> list[list[str]]:
    """The cells of each table row of a command's output, the header first."""
    return [line.split(" | ") for line in _lines(result) if " | " in line]


def _fill(h: Harness) -> None:
    """Two areas with rooms, one named only by its rooms, and a mix of exits."""
    plugin = h.plugin
    plugin._api_area_add("alpha", "Alpha Keep")
    plugin._api_area_add("beta", "beta Woods")
    plugin._api_area_add("empty", "Aardvark Hollow")  # an area with no rooms
    plugin._api_room_add({"uid": "1", "name": "Gate", "area": "alpha"})
    plugin._api_room_add({"uid": "2", "name": "Hall", "area": "alpha"})
    plugin._api_room_add({"uid": "3", "name": "Tree", "area": "beta"})
    plugin._api_room_add({"uid": "4", "name": "Pit", "area": "gamma"})
    add = plugin._api_exit_add
    add("1", "n", "2")  # mapped
    add("1", "e", "-1")  # unexplored, not unmapped
    add("1", "s", "900")  # unmapped: known uid, not stored
    add("2", "w", "901")  # unmapped
    add("3", "d", "902")  # unmapped
    add("*", "portal x", "903")  # not a room: left out
    add("**", "recall", "904")  # not a room: left out


def test_areas(harness: Harness) -> None:
    """areas lists the areas with rooms by name, with their counts and totals."""
    _fill(harness)
    result = _run(harness, "areas", name=[])
    assert result.success is True
    assert _cells(result) == [
        ["uid", "name", "rooms"],
        ["alpha", "Alpha Keep", "2"],
        ["beta", "beta Woods", "1"],
        ["gamma", "", "1"],
    ]
    assert _lines(result)[-1] == "3 areas, 4 rooms"


def test_areas_filter(harness: Harness) -> None:
    """A part of the name, in any case, narrows the list; no match says so."""
    _fill(harness)
    result = _run(harness, "areas", name=["WOODS"])
    assert _cells(result)[1:] == [["beta", "beta Woods", "1"]]
    assert _lines(result)[-1] == "1 areas, 1 rooms"
    assert _lines(_run(harness, "areas", name=["aardvark"])) == ["No areas found"]


def test_unmapped_counts(harness: Harness) -> None:
    """Without an argument each area gets its count; -1 and * and ** exits are left out."""
    _fill(harness)
    result = _run(harness, "unmapped", target=None)
    assert result.success is True
    assert _cells(result) == [
        ["area", "name", "unmapped exits"],
        ["alpha", "Alpha Keep", "2"],
        ["beta", "beta Woods", "1"],
    ]
    assert _lines(result)[-1] == "3 unmapped exits in 2 areas"


def test_unmapped_none(harness: Harness) -> None:
    """A map with only mapped and unexplored exits has nothing to report."""
    harness.plugin._api_room_add({"uid": "1", "name": "Gate", "area": "alpha"})
    harness.plugin._api_exit_add("1", "n", "-1")
    assert _lines(_run(harness, "unmapped", target=None)) == ["No unmapped exits"]


def test_unmapped_area(harness: Harness) -> None:
    """An area part, in any case, lists one row per exit, with the room's links."""
    _fill(harness)
    result = _run(harness, "unmapped", target="ALP")
    assert result.success is True
    assert _cells(result) == [
        ["area", "room", "uid", "dir", "to", "Go"],
        ["alpha", "Gate", "1", "s", "900", "(w) (g)"],
        ["alpha", "Hall", "2", "w", "901", "(w) (g)"],
    ]
    assert _lines(result)[-1] == "2 unmapped exits"
    assert _lines(_run(harness, "unmapped", target="nowhere")) == ["No unmapped exits in nowhere"]


def test_unmapped_here(harness: Harness) -> None:
    """here uses the area of the current room."""
    _fill(harness)
    harness.plugin.current_room = "3"
    result = _run(harness, "unmapped", target="here")
    assert _cells(result)[1:] == [["beta", "Tree", "3", "d", "902", "(w) (g)"]]


def test_unmapped_here_unknown_room(harness: Harness) -> None:
    """here fails when the current room is unknown, cleared or not stored."""
    _fill(harness)
    result = _run(harness, "unmapped", target="here")
    assert result.success is False
    assert _lines(result) == ["the current area is not known"]
    harness.plugin.current_room = "3"
    harness.plugin._api_room_current_clear()
    assert _run(harness, "unmapped", target="here").success is False
    harness.plugin.current_room = "not-stored"
    assert _run(harness, "unmapped", target="here").success is False


def test_unmapped_counts_a_stored_destination_only_once_stored(harness: Harness) -> None:
    """An exit to a uid stops being unmapped when that room is stored."""
    _fill(harness)
    harness.plugin._api_room_add({"uid": "900", "name": "New", "area": "alpha"})
    result = _run(harness, "unmapped", target="alpha")
    assert _cells(result)[1:] == [["alpha", "Hall", "2", "w", "901", "(w) (g)"]]
