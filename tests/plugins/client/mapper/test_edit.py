"""Tests for the exit and flag edits, on a real database."""

from typing import Any

import pytest

from bastproxy.plugins.client.mapper.libs._edit import (
    EditError,
    change_exit,
    delete_exit,
    delete_exits_between,
    rename_exit,
    set_flag,
)
from bastproxy.plugins.client.mapper.libs._graph import Exit

from .conftest import Harness


def _state(h: Harness) -> tuple[Any, Any]:
    """The database as a graph snapshot and the live graph snapshot."""
    p = h.plugin
    return p.store.load_graph().snapshot(), p.graph.snapshot()


def _same(h: Harness) -> None:
    """The stored map and the graph agree."""
    stored, live = _state(h)
    assert stored == live


def _refused(h: Harness, code: str, function: Any, *args: Any) -> EditError:
    """Run an edit that must be refused and check it wrote nothing."""
    before = _state(h)
    with pytest.raises(EditError) as raised:
        function(h.plugin.store, h.plugin.graph, *args)
    assert raised.value.code == code
    assert _state(h) == before
    return raised.value


def test_delete_exit(test_map: Harness) -> None:
    """A deleted exit leaves the database and the graph."""
    p = test_map.plugin
    gone = delete_exit(p.store, p.graph, "A", "n")
    assert gone == Exit("A", "n", "B")
    assert p.store.get_exit("A", "n") is None
    assert [e.dir for e in p.graph.exits_from("A")] == ["enter portal", "s"]
    _same(test_map)


def test_delete_exit_refusals(test_map: Harness) -> None:
    """An unknown room, a virtual room and an unknown exit are refused and list the exits."""
    _refused(test_map, "unknown_room", delete_exit, "zz", "n")
    _refused(test_map, "unknown_room", delete_exit, "*", "portal f")
    _refused(test_map, "unknown_room", delete_exit, "**", "recall")
    error = _refused(test_map, "unknown_exit", delete_exit, "A", "x")
    assert "enter portal, n, s" in error.message


def test_delete_exit_is_exact(test_map: Harness) -> None:
    """Exit names match exactly, so ``N`` is not ``n``."""
    _refused(test_map, "unknown_exit", delete_exit, "A", "N")


def test_delete_exits_between(test_map: Harness) -> None:
    """Every exit from one room to another goes; the others stay."""
    p = test_map.plugin
    p._api_exit_add("A", "jump", "B", 3)
    removed = delete_exits_between(p.store, p.graph, "A", "B")
    assert [e.dir for e in removed] == ["jump", "n"]
    assert [e.dir for e in p.graph.exits_from("A")] == ["enter portal", "s"]
    _same(test_map)


def test_delete_exits_between_refusals(test_map: Harness) -> None:
    """Both rooms must be stored and an exit must lead there."""
    _refused(test_map, "unknown_room", delete_exits_between, "zz", "B")
    _refused(test_map, "unknown_room", delete_exits_between, "A", "zz")
    error = _refused(test_map, "unknown_room", delete_exits_between, "A", "-1")
    assert "by its direction" in error.message
    _refused(test_map, "unknown_room", delete_exits_between, "A", "*")
    _refused(test_map, "unknown_exit", delete_exits_between, "A", "F")


def test_change_exit_keeps_cost_and_requirement(test_map: Harness) -> None:
    """A new destination keeps the cost and the requirement."""
    p = test_map.plugin
    old, new = change_exit(p.store, p.graph, "D", "e", "F")
    assert old == Exit("D", "e", "E", 1, {"level": 50})
    assert new == Exit("D", "e", "F", 1, {"level": 50})
    assert p.store.get_exit("D", "e") == new
    _same(test_map)
    _, new = change_exit(p.store, p.graph, "A", "s", "D")
    assert (new.cost, new.touid) == (10, "D")


def test_change_exit_same_value_writes_nothing(test_map: Harness) -> None:
    """Changing to the stored destination is a no-op."""
    p = test_map.plugin
    before = _state(test_map)
    old, new = change_exit(p.store, p.graph, "A", "n", "B")
    assert old == new
    assert _state(test_map) == before


def test_change_exit_refusals(test_map: Harness) -> None:
    """The room, the exit and the destination are checked before a write."""
    _refused(test_map, "unknown_room", change_exit, "zz", "n", "B")
    _refused(test_map, "unknown_exit", change_exit, "A", "x", "B")
    _refused(test_map, "unknown_room", change_exit, "A", "n", "zz")
    _refused(test_map, "unknown_room", change_exit, "A", "n", "-1")
    _refused(test_map, "unknown_room", change_exit, "A", "n", "*")


def test_rename_exit(test_map: Harness) -> None:
    """A renamed custom exit keeps its row, destination and cost."""
    p = test_map.plugin
    old, new = rename_exit(p.store, p.graph, "A", "enter portal", "step in")
    assert (old.dir, new.dir, new.touid, new.cost) == ("enter portal", "step in", "C", 5)
    assert p.store.get_exit("A", "enter portal") is None
    _same(test_map)


def test_rename_exit_keeps_exit_id_and_requirement(test_map: Harness) -> None:
    """The row is updated in place, so its id and requirement stay."""
    p = test_map.plugin
    p._api_exit_add("D", "open door", "F", 2, {"key": "red"})
    ident = p.store.db.select("SELECT exit_id FROM exits WHERE dir = ?", ("open door",))[0]
    _, new = rename_exit(p.store, p.graph, "D", "open door", "pull lever")
    assert new.requirement == {"key": "red"}
    after = p.store.db.select("SELECT exit_id FROM exits WHERE dir = ?", ("pull lever",))
    assert after[0]["exit_id"] == ident["exit_id"]


def test_rename_exit_same_name_writes_nothing(test_map: Harness) -> None:
    """Renaming to the same name is a no-op."""
    p = test_map.plugin
    before = _state(test_map)
    old, new = rename_exit(p.store, p.graph, "A", "enter portal", "enter portal")
    assert old == new
    assert _state(test_map) == before


def test_rename_exit_refusals(test_map: Harness) -> None:
    """Plain directions, empty and taken names, and unknown things are refused."""
    p = test_map.plugin
    p._api_exit_add("A", "jump", "B")
    _refused(test_map, "unknown_room", rename_exit, "zz", "jump", "x")
    _refused(test_map, "unknown_exit", rename_exit, "A", "x", "y")
    _refused(test_map, "plain_exit", rename_exit, "A", "n", "north")
    _refused(test_map, "plain_exit", rename_exit, "A", "jump", "north")
    _refused(test_map, "plain_exit", rename_exit, "A", "jump", "n")
    _refused(test_map, "bad_name", rename_exit, "A", "jump", "")
    _refused(test_map, "bad_name", rename_exit, "A", "jump", "   ")
    _refused(test_map, "exit_exists", rename_exit, "A", "jump", "enter portal")


def test_set_flag(test_map: Harness) -> None:
    """A flag is set and cleared, and the other flags stay."""
    p = test_map.plugin
    p._api_room_flag_add("A", "shop")
    assert set_flag(p.store, p.graph, "A", "noportal", True) is True
    assert p.store.get_room("A")["flags"] == ["shop", "noportal"]
    assert p.graph.room_flags("A") == {"shop", "noportal"}
    assert set_flag(p.store, p.graph, "A", "noportal", True) is False
    assert set_flag(p.store, p.graph, "A", "noportal", False) is True
    assert p.store.get_room("A")["flags"] == ["shop"]
    assert set_flag(p.store, p.graph, "A", "noportal", False) is False
    _same(test_map)


def test_set_flag_refusals(test_map: Harness) -> None:
    """An unknown or virtual room is refused."""
    _refused(test_map, "unknown_room", set_flag, "zz", "noportal", True)
    _refused(test_map, "unknown_room", set_flag, "*", "noportal", True)


def _route(h: Harness, start: str, target: str, **kw: Any) -> list[str] | None:
    result = h.plugin._api_path_get(start, target, **kw)
    return None if result is None else [s["dir"] for s in result["steps"]]


def test_paths_follow_the_edits(test_map: Harness) -> None:
    """Routes change after a delete, a change, a rename and the portal flags."""
    p = test_map.plugin
    assert _route(test_map, "A", "C") == ["n", "n"]
    delete_exit(p.store, p.graph, "A", "n")
    assert _route(test_map, "A", "C") == ["enter portal"]
    change_exit(p.store, p.graph, "A", "enter portal", "D")
    assert _route(test_map, "A", "D") == ["enter portal"]
    rename_exit(p.store, p.graph, "A", "enter portal", "step in")
    assert _route(test_map, "A", "D") == ["step in"]
    assert _route(test_map, "A", "F") == ["portal f"]
    set_flag(p.store, p.graph, "A", "noportal", True)
    assert _route(test_map, "A", "F") != ["portal f"]
    set_flag(p.store, p.graph, "A", "noportal", False)
    assert _route(test_map, "A", "F") == ["portal f"]
    assert _route(test_map, "C", "A") == ["recall"]
    set_flag(p.store, p.graph, "C", "norecall", True)
    assert _route(test_map, "C", "A") == ["e", "recall"]  # recalls from D instead
    set_flag(p.store, p.graph, "C", "norecall", False)
    assert _route(test_map, "C", "A") == ["recall"]


def test_a_frozen_view_is_not_changed(test_map: Harness) -> None:
    """A view taken before an edit keeps the old map."""
    p = test_map.plugin
    view = p.graph.freeze()
    delete_exit(p.store, p.graph, "A", "n")
    rename_exit(p.store, p.graph, "A", "enter portal", "step in")
    set_flag(p.store, p.graph, "A", "noportal", True)
    assert sorted(e.dir for e in view.exits_from("A")) == ["enter portal", "n", "s"]
    assert "noportal" not in view.room_flags("A")
