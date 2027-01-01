"""Tests for the mapper commands."""

import argparse
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from bastproxy.libs.textwidth import display_width
from bastproxy.plugins._baseplugin import BasePlugin
from bastproxy.plugins.client.mapper.libs._walk import GotoTarget
from bastproxy.plugins.client.mapper.plugin._mapper import FIND_LIMIT, MapperPlugin, _link_go_lines
from bastproxy.plugins.core.colors.plugin._colors import ColorsPlugin
from bastproxy.plugins.core.commands import CommandResult
from bastproxy.plugins.core.utils.plugin._utils import UtilsPlugin

from ...core.utils.test_utils_output_table import make_utils_stub
from .conftest import Harness, build_grid, grid_factory


def _run(h: Harness, name: str, **args: Any) -> CommandResult:
    defaults: dict[str, dict[str, Any]] = {
        "find": {
            "text": [],
            "area": None,
            "exact": False,
            "flag": None,
            "unexplored": False,
            "sort": False,
            "unsorted": False,
        },
        "walkto": {"noportals": False},
        "next": {"index": None, "noportals": False},
        "purge": {"room": None, "area": None},
        "note": {"words": [], "delete": False},
        "showroom": {"uid": None},
        "accept": {"uid": None},
        "ignoreexits": {"uid": None, "clear": False},
    }
    h.args = {**defaults.get(name, {}), **args}
    result = getattr(h.plugin, f"_command_{name}")()
    assert isinstance(result, CommandResult)
    return result


def _text(result: CommandResult) -> str:
    return "\n".join([result.message] if isinstance(result.message, str) else result.message)


def _sent(h: Harness) -> str:
    """Return everything sent to the client so far, as one text."""
    return "\n".join(line for msg in h.client for line in ([msg] if isinstance(msg, str) else msg))


def _rows(text: str) -> list[list[str]]:
    """Return the cells of each table line in a find output (the lines with cells)."""
    return [line.split(" | ") for line in text.splitlines() if " | " in line]


def _uids(text: str) -> list[str]:
    """Return the uid cells of the data rows of a find table, in order."""
    return [row[1] for row in _rows(text)[1:]]


def _find_text(h: Harness, **args: Any) -> str:
    """Run find with a current room and return the table the client got."""
    h.client.clear()
    result = _run(h, "find", **args)
    assert "finding the steps" in _text(result)
    return _sent(h)


def test_find(test_map: Harness) -> None:
    """find by name, area, flag, unexplored, and with no match."""
    test_map.plugin.current_room = "A"
    text = _find_text(test_map, text=["room", "c"])
    assert ["1", "C", "Room C", "test", "2", "(w) (g)"] in _rows(text)
    assert _rows(text)[0] == ["#", "uid", "name", "area", "steps", "Go"]
    assert text.splitlines()[0] == "Rooms found"  # built by table.format (#815)
    assert "F" not in _uids(text)
    assert "B" in _uids(_find_text(test_map, flag="noportal"))
    assert "A" in _uids(_find_text(test_map, area="test"))
    unexplored = _uids(_find_text(test_map, unexplored=True))
    assert "E" in unexplored
    assert "A" not in unexplored
    assert _text(_run(test_map, "find", text=["zzz"])) == "No rooms found"


def test_find_cap(harness: Harness) -> None:
    """find shows at most 50 rooms."""
    for i in range(FIND_LIMIT + 5):
        harness.plugin._api_room_add({"uid": str(i), "name": "same"})
    text = _text(_run(harness, "find", text=["same"]))
    assert f"showing {FIND_LIMIT}" in text
    assert text.count("same") == FIND_LIMIT


def test_goto(test_map: Harness) -> None:
    """goto sends the whole path; it fails with no current room or no path."""
    assert _run(test_map, "goto", uid="C").success is False
    test_map.plugin.current_room = "A"
    test_map.plugin._api_movement_register(
        "g", lambda steps: ["run " + "".join(s["dir"] for s in steps)]
    )
    assert _run(test_map, "goto", uid="C").success is True
    assert test_map.mud == ["run nn"]
    assert "going to C: run nn" in _sent(test_map)
    test_map.client.clear()
    assert _run(test_map, "goto", uid="nowhere").success is True
    assert "no path to nowhere" in _sent(test_map)


def test_goto_steps_sent_by_a_plugin(test_map: Harness) -> None:
    """goto says how many steps a plugin sent itself, never 'already there' (#1045)."""
    test_map.plugin.current_room = "A"
    test_map.plugin._api_movement_register("g", lambda steps: [])
    assert _run(test_map, "goto", uid="C").success is True
    sent = _sent(test_map)
    assert "going to C: 2 steps, sent by a plugin" in sent
    assert "already there" not in sent
    assert test_map.plugin.goto_target == GotoTarget("C", True, True)


def test_goto_one_step_sent_by_a_plugin(test_map: Harness) -> None:
    """A one-step path says '1 step', singular."""
    test_map.plugin.current_room = "A"
    test_map.plugin._api_movement_register("g", lambda steps: [])
    assert _run(test_map, "goto", uid="B").success is True
    sent = _sent(test_map)
    assert "going to B: 1 step, sent by a plugin" in sent
    assert "already there" not in sent


def test_goto_current_room_is_already_there(test_map: Harness) -> None:
    """goto to the room the character is in still says 'already there'."""
    test_map.plugin.current_room = "A"
    test_map.plugin._api_movement_register("g", lambda steps: [])
    assert _run(test_map, "goto", uid="A").success is True
    assert "going to A: already there" in _sent(test_map)
    assert test_map.plugin.goto_target is None


def test_goto_opens_a_door_the_callback_knows(test_map: Harness) -> None:
    """goto sends the pre-step callback's commands before the first move."""
    test_map.plugin.current_room = "A"
    test_map.plugin._api_walk_step_register(
        "g", lambda step: ["open n"] if step["fromuid"] == "A" else []
    )
    assert _run(test_map, "goto", uid="C").success is True
    assert test_map.mud == ["open n", "n", "n"]
    assert "going to C: open n, n, n" in _sent(test_map)


def test_walkto_resume_stop(test_map: Harness) -> None:
    """walkto starts, stop stops, resume resumes and fails when idle."""
    p = test_map.plugin
    assert _run(test_map, "walkto", uid="C").success is False
    assert _run(test_map, "resume").success is False
    assert _run(test_map, "stop").success is False
    p.current_room = "A"
    assert _run(test_map, "walkto", uid="C").success is True
    assert test_map.mud == ["n"]
    assert _run(test_map, "stop").success is True
    assert _run(test_map, "resume").success is True
    assert test_map.mud == ["n", "n"]
    test_map.client.clear()
    assert _run(test_map, "walkto", uid="nowhere").success is True
    assert "could not walk to nowhere: no path" in _sent(test_map)


def test_where_sends_nothing(test_map: Harness) -> None:
    """where shows directions and cost without moving."""
    test_map.plugin.current_room = "A"
    assert _run(test_map, "where", uid="C").success is True
    assert "cost 2: n, n" in _sent(test_map)
    assert test_map.mud == []
    test_map.client.clear()
    assert _run(test_map, "where", uid="nowhere").success is True
    assert "no path to nowhere" in _sent(test_map)
    p = test_map.plugin
    p.current_room = None
    assert _run(test_map, "where", uid="C").success is False


def test_showroom(test_map: Harness) -> None:
    """showroom shows the current room, an explicit uid, and fails for an unknown one."""
    p = test_map.plugin
    assert _run(test_map, "showroom").success is False
    p.current_room = "A"
    p._api_room_note_set("A", "a note")
    text = _text(_run(test_map, "showroom"))
    assert "a note" in text
    assert "n -> B (cost 1)" in text
    assert "D" in _text(_run(test_map, "showroom", uid="D"))
    assert 'requires {"level": 50}' in _text(_run(test_map, "showroom", uid="D"))
    assert _run(test_map, "showroom", uid="zzz").success is False


def test_purge(test_map: Harness) -> None:
    """purge removes a room or an area and needs exactly one option."""
    assert _run(test_map, "purge").success is False
    assert _run(test_map, "purge", room="A", area="test").success is False
    assert _run(test_map, "purge", room="A").success is True
    assert _run(test_map, "purge", room="A").success is False
    result = _run(test_map, "purge", area="test")
    assert "5 rooms" in _text(result)
    assert test_map.plugin._api_room_list() == []


def test_purge_reports_the_backup_file(test_map: Harness) -> None:
    """purge backs the map database up first and gives the file in the reply (#1131)."""
    p = test_map.plugin
    result = _run(test_map, "purge", room="A")
    assert result.success is True
    first = Path(_text(result).split("backup: ")[1])
    assert first.is_file()
    assert first.name.endswith(".zip")
    result = _run(test_map, "purge", area="test")
    assert result.success is True
    second = Path(_text(result).split("backup: ")[1])
    assert second.is_file()
    assert second != first
    assert p._api_room_list() == []


def test_purge_unknown_room_takes_no_backup(test_map: Harness) -> None:
    """A room that is not known fails as before, without a backup."""
    result = _run(test_map, "purge", room="zzz")
    assert result.success is False
    assert "backup" not in _text(result)


def test_purge_does_not_run_when_the_backup_fails(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed backup stops the purge and says so."""
    p = test_map.plugin
    monkeypatch.setattr(p.store, "backup", lambda name: None)
    for args in ({"room": "A"}, {"area": "test"}):
        result = _run(test_map, "purge", **args)
        assert result.success is False
        assert "nothing was removed" in _text(result)
    assert p.store.get_room("A") is not None
    assert len(p._api_room_list()) == 6
    assert p.graph.has_room("A")


def test_note(test_map: Harness) -> None:
    """note sets, shows and deletes; the uid defaults to the current room."""
    p = test_map.plugin
    assert _run(test_map, "note").success is False
    p.current_room = "A"
    assert _text(_run(test_map, "note")) == "A has no note"
    assert _run(test_map, "note", words=["be", "careful"]).success is True
    assert p._api_room_note_get("A") == "be careful"
    assert _run(test_map, "note", words=["B", "other"]).success is True
    assert p._api_room_note_get("B") == "other"
    assert "other" in _text(_run(test_map, "note", words=["B"]))
    assert _run(test_map, "note", words=["B"], delete=True).success is True
    assert _run(test_map, "note", delete=True, words=["B"]).success is False
    p.current_room = "zzz"
    assert _run(test_map, "note").success is False


def _command_names(methods: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for func in methods.values():
        data = getattr(func, "command_data", None)
        if data is None:
            continue
        name = data.command.get("name") or func.__name__.replace("_command_", " ")
        names.add(name.strip())
    return names


def test_command_names_do_not_shadow_base_plugin_commands() -> None:
    """No mapper command is named like a BasePlugin command."""
    base_names: set[str] = set()
    for klass in BasePlugin.__mro__:
        base_names |= _command_names(dict(vars(klass)))
    own = _command_names(dict(vars(MapperPlugin)))
    assert own == {
        "find",
        "goto",
        "walkto",
        "resume",
        "stop",
        "where",
        "showroom",
        "purge",
        "note",
        "accept",
        "ignoreexits",
        "next",
        "speedwalk",
        "backup",
        "areas",
        "unmapped",
        "exitdel",
        "exitchange",
        "exitrename",
        "noportal",
        "norecall",
    }
    assert not own & base_names


# ---- accept and ignoreexits (#796, #797) ----


def test_accept(test_map: Harness) -> None:
    """accept applies the held area and exits and removes stale plain exits."""
    p = test_map.plugin
    assert _run(test_map, "accept").success is False  # no current room
    p.current_room = "A"
    assert _run(test_map, "accept").success is False  # nothing held
    p._api_exit_add("A", "n", "B", 3, {"level": 100})
    p._api_room_add({"uid": "A", "area": "other", "exits": {"n": "C", "enter portal": "C"}})
    test_map.events.clear()
    assert _run(test_map, "accept").success is True
    room = p.store.get_room("A")
    assert room is not None
    assert room["area"] == "other"
    moved = p.store.get_exit("A", "n")
    assert moved is not None
    assert (moved.touid, moved.cost, moved.requirement) == ("C", 3, {"level": 100})
    assert p.store.get_exit("A", "s") is None
    assert all(e.dir != "s" for e in p.graph.exits_from("A"))
    assert p.store.get_exit("A", "enter portal") is not None
    assert "room_mismatch" not in test_map.names()
    assert _run(test_map, "accept").success is False


def test_accept_keeps_custom_exit(test_map: Harness) -> None:
    """A custom exit missing from the update survives accept."""
    p = test_map.plugin
    p._api_room_add({"uid": "A", "area": "other", "exits": {"n": "B", "s": "E"}})
    assert _run(test_map, "accept", uid="A").success is True
    assert p.store.get_exit("A", "enter portal") is not None


def test_ignoreexits_command(test_map: Harness) -> None:
    """ignoreexits sets and clears the flag, and a flagged room is not compared."""
    p = test_map.plugin
    assert _run(test_map, "ignoreexits").success is False  # no current room
    assert _run(test_map, "ignoreexits", uid="zz").success is False
    p.current_room = "A"
    assert _run(test_map, "ignoreexits").success is True
    room = p.store.get_room("A")
    assert room is not None
    assert "ignoreexits" in room["flags"]
    test_map.events.clear()
    p._api_room_add({"uid": "A", "area": "test", "exits": {"n": "C"}})
    assert "room_mismatch" not in test_map.names()
    assert _run(test_map, "ignoreexits", uid="B").success is True
    assert "ignoreexits" in p.graph.room_flags("B")
    assert _run(test_map, "ignoreexits", clear=True).success is True
    room = p.store.get_room("A")
    assert room is not None
    assert "ignoreexits" not in room["flags"]


# ---- walkto without portals, next, exact find, speedwalk, find defaults (#798-#800) ----


def _parser(command: Any) -> argparse.ArgumentParser:
    """Build the argparse parser of a command from its declared arguments."""
    parser = argparse.ArgumentParser()
    for arg in command.command_data.arguments:
        parser.add_argument(*arg["args"], **arg["kwargs"])
    return parser


def test_walkto_uses_portals_unless_told_not_to(test_map: Harness) -> None:
    """walkto uses ``*`` exits and recalls; ``-n`` does not; goto always does (#798, #837)."""
    p = test_map.plugin
    p.current_room = "A"
    assert _run(test_map, "walkto", uid="F").success is True
    assert test_map.mud == ["portal f"]
    assert (p.walk.portals, p.walk.recalls) == (True, True)
    p.walk.finish()
    test_map.mud.clear()
    assert _run(test_map, "walkto", uid="F", noportals=True).success is True
    assert "could not walk to F: no path" in _sent(test_map)
    assert test_map.mud == []
    test_map.mud.clear()
    assert _run(test_map, "goto", uid="F").success is True
    assert test_map.mud == ["portal f"]


def test_walk_keeps_its_options_on_reroute_and_resume(test_map: Harness) -> None:
    """A reroute and a resume search the way the walk started, so no recall (#798)."""
    p = test_map.plugin
    p.current_room = "A"
    _run(test_map, "walkto", uid="C", noportals=True)
    assert test_map.mud == ["n"]
    assert (p.walk.portals, p.walk.recalls) == (False, False)
    p._api_room_current_set("E")  # an unexpected room: the reroute may not recall
    assert test_map.mud == ["n"]
    assert test_map.event("walk_failed")["reason"] == "unexpected room"
    p.current_room = "A"
    test_map.mud.clear()
    _run(test_map, "walkto", uid="C", noportals=True)
    _run(test_map, "stop")
    p.current_room = "E"
    assert _run(test_map, "resume").success is True
    assert "recall" not in test_map.mud
    assert test_map.event("walk_failed")["reason"] == "no path"


def test_next_needs_a_find_result(test_map: Harness) -> None:
    """next fails before any find (#799)."""
    test_map.plugin.current_room = "A"
    result = _run(test_map, "next")
    assert result.success is False
    assert "find" in _text(result)


def test_next_walks_the_last_find(test_map: Harness) -> None:
    """next walks the entries in order, ``next N`` jumps, and the end fails (#799)."""
    p = test_map.plugin
    p.current_room = "A"
    _find_text(test_map, text=["room", "c"])
    assert p.last_find == ["C"]
    assert _run(test_map, "next").success is True
    assert test_map.mud == ["n"]
    p.walk.finish()
    result = _run(test_map, "next")
    assert result.success is False
    assert "no more rooms" in _text(result)
    test_map.mud.clear()
    assert _run(test_map, "next", index=1).success is True
    assert test_map.mud == ["n"]
    assert p.last_find_next == 1
    for bad in (0, 2):
        failed = _run(test_map, "next", index=bad)
        assert failed.success is False
        assert "1 to 1" in _text(failed)


def test_next_with_unknown_current_room_keeps_the_pointer(test_map: Harness) -> None:
    """next fails with no current room and leaves the pointer where it was (#799)."""
    p = test_map.plugin
    p.last_find = ["C", "D"]
    p.last_find_next = 1
    assert _run(test_map, "next").success is False
    assert p.last_find_next == 1


def test_next_uses_portals_unless_told_not_to(test_map: Harness) -> None:
    """next walks like walkto: it uses the portal exits, ``-n`` does not (#799, #837)."""
    p = test_map.plugin
    p.current_room = "A"
    p.last_find = ["F"]
    _run(test_map, "next", noportals=True)
    assert test_map.mud == []
    assert _run(test_map, "next", index=1).success is True
    assert test_map.mud == ["portal f"]


def test_find_without_match_keeps_the_last_result(test_map: Harness) -> None:
    """A find with no match leaves last_find alone (#799)."""
    p = test_map.plugin
    p.current_room = "A"
    _find_text(test_map, text=["room", "c"])
    assert _text(_run(test_map, "find", text=["zzz"])) == "No rooms found"
    assert p.last_find == ["C"]


def test_find_exact(test_map: Harness) -> None:
    """find -e matches the whole name; it needs text (#799)."""
    p = test_map.plugin
    p._api_room_add({"uid": "X", "name": "Room C annex", "area": "test"})
    p.current_room = "A"
    text = _find_text(test_map, text=["room", "c"], exact=True)
    assert [row[2] for row in _rows(text)[1:]] == ["Room C"]
    assert "annex" not in text
    assert _run(test_map, "find", exact=True).success is False


def test_speedwalk(test_map: Harness) -> None:
    """speedwalk prints the compressed path and sends nothing to the MUD (#799)."""
    p = test_map.plugin
    p._api_exit_add("D", "climb tree", "F")
    assert _run(test_map, "speedwalk", start="A", target="D").success is True
    assert "A to D, cost 3: 2ne" in _sent(test_map)
    test_map.client.clear()
    _run(test_map, "speedwalk", start="A", target="F")
    assert "A to F, cost 1: portal f" in _sent(test_map)
    test_map.client.clear()
    _run(test_map, "speedwalk", start="A", target="A")
    assert "already there" in _sent(test_map)
    assert test_map.mud == []
    assert _run(test_map, "speedwalk", start="nope", target="A").success is False
    assert _run(test_map, "speedwalk", start="A", target="nope").success is False


def test_speedwalk_separates_custom_exits(harness: Harness) -> None:
    """A custom exit is a segment of its own, joined by the command separator (#799)."""
    p = harness.plugin
    for uid in "ABCDE":
        p._api_room_add({"uid": uid, "name": uid, "area": "t"})
    p._api_exit_add("A", "n", "B")
    p._api_exit_add("B", "n", "C")
    p._api_exit_add("C", "enter portal", "D")
    p._api_exit_add("D", "e", "E")
    _run(harness, "speedwalk", start="A", target="E")
    assert "A to E, cost 4: 2n|enter portal|e" in _sent(harness)
    harness.client.clear()
    p.api.command_separator = ";"
    _run(harness, "speedwalk", start="A", target="E")
    assert "2n;enter portal;e" in _sent(harness)


def _area_map(h: Harness) -> None:
    p = h.plugin
    p._api_room_add({"uid": "Z", "name": "Room Z", "area": "other"})
    p._api_exit_add("Z", "n", "-1")
    p.current_room = "A"


def test_find_area_defaults_to_the_current_area(test_map: Harness) -> None:
    """A bare -a searches the current room's area, also with -u (#800)."""
    _area_map(test_map)
    text = _find_text(test_map, text=["room"], area="")
    assert "Room A" in text
    assert "Room Z" not in text
    unexplored = _find_text(test_map, area="", unexplored=True)
    assert "Room E" in unexplored
    assert "Room Z" not in unexplored
    test_map.plugin.current_room = None
    result = _run(test_map, "find", text=["room"], area="")
    assert result.success is False
    assert "current area is not known" in _text(result)


def test_find_arguments_parse() -> None:
    """The find options: a bare -a, -e, and no -a at all (#799, #800)."""
    from bastproxy.plugins.client.mapper.plugin._mapper import MapperPlugin

    parser = _parser(MapperPlugin._command_find)
    assert parser.parse_args(["-a"]).area == ""
    parsed = parser.parse_args(["room", "-a"])
    assert (parsed.area, parsed.text) == ("", ["room"])
    assert parser.parse_args(["-a", "x"]).area == "x"
    assert parser.parse_args([]).area is None
    assert parser.parse_args(["-e", "Room", "C"]).exact is True


def test_walk_command_arguments_parse() -> None:
    """walkto -n, next [index] -n, -p rejected and speedwalk's two positionals (#798, #799)."""
    from bastproxy.plugins.client.mapper.plugin._mapper import MapperPlugin

    walkto = _parser(MapperPlugin._command_walkto)
    assert walkto.parse_args(["C", "-n"]).noportals is True
    assert walkto.parse_args(["C", "--noportals"]).noportals is True
    assert walkto.parse_args(["C"]).noportals is False
    nxt = _parser(MapperPlugin._command_next)
    assert nxt.parse_args([]).index is None
    assert nxt.parse_args(["3"]).index == 3
    assert nxt.parse_args(["-n"]).noportals is True
    assert nxt.parse_args([]).noportals is False
    for parser, base in ((walkto, ["C"]), (nxt, [])):
        with pytest.raises(SystemExit):
            parser.parse_args([*base, "-p"])
    walk = _parser(MapperPlugin._command_speedwalk).parse_args(["A", "B"])
    assert (walk.start, walk.target) == ("A", "B")


def test_showroom_shows_details(test_map: Harness) -> None:
    """showroom lists the details of a room, or (none) (#800)."""
    p = test_map.plugin
    p._api_room_add({"uid": "S", "name": "Shop", "details": {"bank": 1, "healer": "Hassan"}})
    text = _text(_run(test_map, "showroom", uid="S"))
    assert "details :" in text
    assert "bank: 1" in text
    assert "healer: Hassan" in text
    assert "details : (none)" in _text(_run(test_map, "showroom", uid="A"))


def test_find_limit_setting(harness: Harness) -> None:
    """find_limit caps the table; 0 shows all; the rows are numbered (#800)."""
    for i in range(FIND_LIMIT + 5):
        harness.plugin._api_room_add({"uid": str(i), "name": "same"})
    harness.settings["find_limit"] = 3
    text = _text(_run(harness, "find", text=["same"]))
    assert "showing 3" in text
    assert text.count("same") == 3
    rows = _rows(text)
    assert rows[1][:3] == ["1", "0", "same"]
    assert rows[3][:3] == ["3", "10", "same"]
    assert harness.plugin.last_find == ["0", "1", "10"]
    harness.settings["find_limit"] = 0
    text = _text(_run(harness, "find", text=["same"]))
    assert text.count("same") == FIND_LIMIT + 5
    assert "showing" not in text
    assert len(harness.plugin.last_find) == FIND_LIMIT + 5


def test_find_escapes_name_and_area(test_map: Harness) -> None:
    """find escapes colour codes in the room name and area (#815)."""
    p = test_map.plugin
    p._api_room_add({"uid": "Z", "name": "Hot @Rroom", "area": "a@Gb"})
    p.current_room = "A"
    text = _find_text(test_map, text=["hot"])
    assert _rows(text)[1][:4] == ["1", "Z", "Hot @@Rroom", "a@@Gb"]


# ---- exit preference on a tie (#896) ----


def _tie_commands_map(h: Harness) -> None:
    p = h.plugin
    for uid in "GWX":
        p._api_room_add({"uid": uid, "name": uid, "area": "t"})
    p._api_exit_add("G", "w", "W")
    p._api_exit_add("G", "open w;w", "W")
    p._api_exit_add("W", "n", "X")
    p._api_exit_preference_register("game", lambda e: e["dir"].startswith("open"))
    p.current_room = "G"


def test_goto_takes_the_preferred_exit_on_a_tie(harness: Harness) -> None:
    """goto sends the preferred exit when two exits tie."""
    _tie_commands_map(harness)
    assert _run(harness, "goto", uid="X").success is True
    assert harness.mud == ["open w;w", "n"]


def test_walkto_takes_the_preferred_exit_on_a_tie(harness: Harness) -> None:
    """walkto sends the preferred exit first when two exits tie."""
    _tie_commands_map(harness)
    assert _run(harness, "walkto", uid="X").success is True
    assert harness.mud == ["open w;w"]


def test_speedwalk_takes_the_preferred_exit_on_a_tie(harness: Harness) -> None:
    """speedwalk lists the preferred exit when two exits tie."""
    _tie_commands_map(harness)
    _run(harness, "speedwalk", start="G", target="X")
    assert "open w;w" in _sent(harness)


# ---- assumed exits (#905) ----


def _grid_commands(h: Harness, **kwargs: Any) -> None:
    build_grid(h.plugin)
    h.plugin._api_exit_extra_register("game", grid_factory(**kwargs))
    h.plugin.current_room = "c00"


def test_goto_crosses_the_grid(harness: Harness) -> None:
    """goto sends the whole path over cells never stored."""
    _grid_commands(harness)
    assert _run(harness, "goto", uid="c40").success is True
    assert harness.mud == ["e"] * 4


def test_goto_detours_around_an_impassable_cell(harness: Harness) -> None:
    """goto leaves the walled cell out of the path."""
    _grid_commands(harness, walls=frozenset({"c20"}))
    assert _run(harness, "goto", uid="c40").success is True
    assert len(harness.mud) == 6
    assert harness.mud.count("e") == 4


def test_walkto_crosses_the_grid(harness: Harness) -> None:
    """walkto sends the first assumed step and follows the arrivals."""
    _grid_commands(harness)
    assert _run(harness, "walkto", uid="c40").success is True
    assert harness.mud == ["e"]
    for uid in ("c10", "c20", "c30", "c40"):
        harness.plugin._api_room_current_set(uid)
    assert harness.mud == ["e"] * 4
    assert harness.plugin._api_walk_get()["state"] == "idle"


def _goto_setup(h: Harness) -> None:
    h.plugin.current_room = "A"
    h.plugin._api_movement_register("g", lambda steps: ["run " + "".join(s["dir"] for s in steps)])


def test_goto_then_partial_arrival_then_resume(test_map: Harness) -> None:
    """resume sends the rest of a goto path as a speedwalk from where the character is."""
    p = test_map.plugin
    _goto_setup(test_map)
    assert _run(test_map, "goto", uid="C").success is True
    assert test_map.mud == ["run nn"]
    assert p.goto_target is not None
    assert p.goto_target.target == "C"
    p._api_room_current_set("B")
    assert p.goto_target is not None
    assert _run(test_map, "resume").success is True
    assert test_map.mud == ["run nn", "run n"]
    p._api_room_current_set("C")
    assert p.goto_target is None
    result = _run(test_map, "resume")
    assert result.success is False
    assert "there is nothing to resume" in _text(result)


def test_goto_with_no_steps_stores_no_target(test_map: Harness) -> None:
    """goto to the room the character is in stores nothing."""
    _goto_setup(test_map)
    assert _run(test_map, "goto", uid="A").success is True
    assert test_map.plugin.goto_target is None


def test_walkto_stalled_resume_restarts_without_failing(test_map: Harness) -> None:
    """resume on a stalled walk restarts it from the current room, with no walk_failed."""
    p = test_map.plugin
    p.current_room = "A"
    _run(test_map, "walkto", uid="C")
    assert p._api_walk_refusal_set("closed", "open n") is True
    assert test_map.mud == ["n", "open n", "n"]
    assert _run(test_map, "resume").success is True
    assert test_map.mud == ["n", "open n", "n", "n"]
    assert "walk_failed" not in test_map.names()
    assert p.walk.state == "walking"


def test_walkto_arrival_then_resume_has_nothing(test_map: Harness) -> None:
    """After a finished walk, resume says there is nothing to resume."""
    p = test_map.plugin
    p.current_room = "A"
    _run(test_map, "walkto", uid="C")
    p._api_room_current_set("B")
    p._api_room_current_set("C")
    result = _run(test_map, "resume")
    assert result.success is False
    assert "there is nothing to resume" in _text(result)


def test_resume_in_the_target_room_does_nothing(test_map: Harness) -> None:
    """A stopped walk whose character is already in the target room does not move."""
    p = test_map.plugin
    p.current_room = "A"
    _run(test_map, "walkto", uid="C")
    _run(test_map, "stop")
    p.current_room = "C"  # arrived without the walk hearing of it
    test_map.mud.clear()
    result = _run(test_map, "resume")
    assert result.success is True
    assert "already in C, nothing to resume" in _text(result)
    assert test_map.mud == []
    assert p.walk.state == "idle"


def test_resume_in_the_goto_target_room_does_nothing(test_map: Harness) -> None:
    """A stored goto target equal to the current room is cleared and not walked."""
    p = test_map.plugin
    _goto_setup(test_map)
    _run(test_map, "goto", uid="C")
    p.current_room = "C"
    result = _run(test_map, "resume")
    assert result.success is True
    assert "already in C, nothing to resume" in _text(result)
    assert p.goto_target is None
    assert test_map.mud == ["run nn"]


def test_resume_without_a_known_room_fails(test_map: Harness) -> None:
    """resume needs the current room."""
    result = _run(test_map, "resume")
    assert result.success is False
    assert "the current room is not known" in _text(result)


def test_stop_clears_the_goto_target(test_map: Harness) -> None:
    """stop forgets a goto target and fails when there is nothing to stop."""
    p = test_map.plugin
    _goto_setup(test_map)
    _run(test_map, "goto", uid="C")
    result = _run(test_map, "stop")
    assert result.success is True
    assert "goto to C stopped" in _text(result)
    assert p.goto_target is None
    result = _run(test_map, "stop")
    assert result.success is False
    assert "there is nothing to stop" in _text(result)


def test_walkto_clears_the_goto_target(test_map: Harness) -> None:
    """walkto after goto drops the goto target."""
    p = test_map.plugin
    _goto_setup(test_map)
    _run(test_map, "goto", uid="C")
    assert p.goto_target is not None
    _run(test_map, "walkto", uid="C")
    assert p.goto_target is None


def test_goto_after_stopped_walk_wins_resume(test_map: Harness) -> None:
    """resume follows the goto; walk.restart still restarts the stopped walk."""
    p = test_map.plugin
    _goto_setup(test_map)
    _run(test_map, "walkto", uid="C")
    _run(test_map, "stop")
    _run(test_map, "goto", uid="C")
    test_map.mud.clear()
    p._api_room_current_set("B")
    assert _run(test_map, "resume").success is True
    assert test_map.mud == ["run n"]
    assert p.walk.state == "stopped"
    assert p._api_walk_restart() is True
    assert p.walk.state == "walking"


def test_resume_goto_without_a_path_keeps_the_target(test_map: Harness) -> None:
    """A resume search that finds no path keeps the goto target."""
    p = test_map.plugin
    _goto_setup(test_map)
    p.goto_target = GotoTarget("C", portals=False, recalls=False)
    p.current_room = "E"  # without the recall exit, E has no way out
    test_map.mud.clear()
    test_map.client.clear()
    assert _run(test_map, "resume").success is True
    assert "no path to C" in _sent(test_map)
    assert p.goto_target is not None
    assert test_map.mud == []


def _anchors(lines: list[Any]) -> list[tuple[str, str, Any]]:
    """Return (text, command, args) of every link anchor in the lines, in order."""
    return [(a.text, a.command, a.args) for line in lines for a in getattr(line, "links", ())]


def test_find_go_links_threaded(test_map: Harness) -> None:
    """The threaded reply keeps one walkto and one goto link per row, with that row's uid."""
    test_map.plugin.current_room = "A"
    test_map.client.clear()
    _run(test_map, "find", text=["room"])
    lines = [line for msg in test_map.client for line in msg]
    uids = _uids(_sent(test_map))
    assert len(uids) > 1
    expected = []
    for uid in uids:
        expected += [("(w)", "client.mapper.walkto", (uid,)), ("(g)", "client.mapper.goto", (uid,))]
    assert _anchors(lines) == expected
    # the telnet text is the plain table with the Go text
    assert all(
        "(w) (g)" in str(line) for line in lines if str(line).count("|") and "Go" not in line
    )


def test_find_go_links_immediate(harness: Harness) -> None:
    """With no current room the reply message holds the links, steps pending, and a plain footer."""
    for i in range(FIND_LIMIT + 3):
        harness.plugin._api_room_add({"uid": str(i), "name": "same"})
    result = _run(harness, "find", text=["same"])
    assert isinstance(result.message, list)
    anchors = _anchors(result.message)
    assert len(anchors) == 2 * FIND_LIMIT
    uids = _uids("\n".join(result.message))
    assert anchors[0] == ("(w)", "client.mapper.walkto", (uids[0],))
    assert anchors[-1] == ("(g)", "client.mapper.goto", (uids[-1],))
    footer = result.message[-1]
    assert footer == f"{FIND_LIMIT + 3} rooms found, showing {FIND_LIMIT}"
    assert not getattr(footer, "links", ())
    assert all(" - " in line for line in result.message if " | same " in line)


def test_find_go_alignment(test_map: Harness) -> None:
    """With the real table, links keep the plain table text and its alignment."""
    plugin = test_map.plugin
    stub = make_utils_stub()
    test_map.plugin.api.table["plugins.core.utils:table.format"] = partial(
        UtilsPlugin._api_table_format, stub
    )
    rooms = plugin.store.list_rooms("room", None, None, exact=False)
    colors = ColorsPlugin._api_colorcode_strip
    for steps in (["-"] * len(rooms), [str(i * 11) for i in range(len(rooms))]):
        lines = plugin._find_lines(rooms, len(rooms), steps, 50)
        plain = [str(line) for line in lines]
        # the lines with links are exactly the data rows, and their text is the plain table
        linked = [line for line in lines if getattr(line, "links", ())]
        assert len(linked) == len(rooms)
        assert all(line.count("(w) (g)") == 1 for line in plain if line in map(str, linked))
        shown = [display_width(colors(MagicMock(), text)) for text in plain]
        assert len(set(shown[2:])) == 1  # every table line has the same width
        for line, room in zip(linked, rooms, strict=True):
            walk, goto = line.links
            assert (walk.text, walk.command, walk.args) == (
                "(w)",
                "client.mapper.walkto",
                (room["uid"],),
            )
            assert (goto.text, goto.command, goto.args) == (
                "(g)",
                "client.mapper.goto",
                (room["uid"],),
            )
            # the walk link is followed by " (g)" and the table edge; the goto link by the edge
            assert walk.tail == " (g)" + goto.tail
            assert "|" in colors(MagicMock(), goto.tail)
        assert [line for line in plain if "Go" in line]  # the header names the column


def test_find_go_mismatch_is_plain(test_map: Harness) -> None:
    """Rows that do not match the table lines give back the lines with no links."""
    lines = ["Rooms found", "a | b", "no go cell | x"]
    assert _link_go_lines(lines, ["A"]) == lines
    assert not _anchors(_link_go_lines(lines, ["A"]))


def test_goto_start_api_sends_the_whole_path(test_map: Harness) -> None:
    """goto.start sends the path like the command, stores the resume target, and says so."""
    p = test_map.plugin
    _goto_setup(test_map)
    assert p._api_goto_start("C") is True
    assert test_map.mud == ["run nn"]
    assert "going to C: run nn" in _sent(test_map)
    assert p.goto_target is not None
    assert (p.goto_target.target, p.goto_target.portals, p.goto_target.recalls) == (
        "C",
        True,
        True,
    )
    p._api_room_current_set("B")
    assert _run(test_map, "resume").success is True
    assert test_map.mud == ["run nn", "run n"]


def test_goto_start_api_without_a_current_room(test_map: Harness) -> None:
    """goto.start returns False and sends nothing when the current room is unknown."""
    assert test_map.plugin._api_goto_start("C") is False
    assert test_map.mud == []


def test_goto_start_api_no_path_stores_nothing(test_map: Harness) -> None:
    """goto.start to an unknown room starts, reports no path and clears an old target."""
    p = test_map.plugin
    _goto_setup(test_map)
    assert p._api_goto_start("C") is True
    test_map.client.clear()
    assert p._api_goto_start("nowhere") is True
    assert "no path to nowhere" in _sent(test_map)
    assert p.goto_target is None


def test_goto_start_api_options_reach_the_search(test_map: Harness) -> None:
    """goto.start passes portals and recalls to the search and keeps them for resume."""
    p = test_map.plugin
    _goto_setup(test_map)
    assert p._api_goto_start("C", portals=False, recalls=False) is True
    assert p.goto_target is not None
    assert (p.goto_target.portals, p.goto_target.recalls) == (False, False)
    seen: list[tuple[bool, bool]] = []
    real = p._search

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append((kwargs["portals"], kwargs["recalls"]))
        return real(*args, **kwargs)

    p._search = spy
    p._api_goto_start("C", portals=False, recalls=True)
    assert seen == [(False, True)]


def test_goto_command_calls_the_api(test_map: Harness) -> None:
    """The goto command goes through goto.start with its default options."""
    calls: list[tuple[str, bool, bool]] = []
    p = test_map.plugin
    p.current_room = "A"

    def fake(uid: str, portals: bool = True, recalls: bool = True) -> bool:
        calls.append((uid, portals, recalls))
        return True

    p._api_goto_start = fake
    result = _run(test_map, "goto", uid="C")
    assert result.success is True
    assert "finding a path to C" in _text(result)
    assert calls == [("C", True, True)]


def test_goto_command_raises_goto_started(test_map: Harness) -> None:
    """The goto command raises goto_started once, with the target, start, walk_id and steps."""
    p = test_map.plugin
    _goto_setup(test_map)
    test_map.events.clear()
    assert _run(test_map, "goto", uid="C").success is True
    assert test_map.names().count("goto_started") == 1
    event = test_map.event("goto_started")
    assert event == {"target": "C", "start": "A", "walk_id": p._walk_id, "step_count": 2}


def test_goto_start_api_raises_goto_started(test_map: Harness) -> None:
    """goto.start raises goto_started, also when a plugin sends the steps itself."""
    p = test_map.plugin
    p.current_room = "A"
    p._api_movement_register("g", lambda steps: [])
    test_map.events.clear()
    assert p._api_goto_start("B") is True
    assert test_map.event("goto_started") == {
        "target": "B",
        "start": "A",
        "walk_id": p._walk_id,
        "step_count": 1,
    }


def test_resume_raises_goto_started_with_a_new_walk_id(test_map: Harness) -> None:
    """resume restarting a goto raises goto_started from the new room with a new walk_id."""
    p = test_map.plugin
    _goto_setup(test_map)
    assert _run(test_map, "goto", uid="C").success is True
    first = test_map.event("goto_started")["walk_id"]
    p._api_room_current_set("B")
    test_map.events.clear()
    assert _run(test_map, "resume").success is True
    assert test_map.names().count("goto_started") == 1
    event = test_map.event("goto_started")
    assert (event["target"], event["start"], event["step_count"]) == ("C", "B", 1)
    assert event["walk_id"] != first


def test_goto_started_not_raised_when_no_path(test_map: Harness) -> None:
    """No path raises no goto_started."""
    _goto_setup(test_map)
    test_map.events.clear()
    assert _run(test_map, "goto", uid="nowhere").success is True
    assert "goto_started" not in test_map.names()


def test_goto_started_not_raised_when_already_there(test_map: Harness) -> None:
    """A goto to the current room raises no goto_started."""
    _goto_setup(test_map)
    test_map.events.clear()
    assert _run(test_map, "goto", uid="A").success is True
    assert "goto_started" not in test_map.names()


def test_goto_started_not_raised_when_moved_during_search(test_map: Harness) -> None:
    """A character that moved during the search gets no path and no goto_started."""
    p = test_map.plugin
    _goto_setup(test_map)
    test_map.events.clear()
    result = type("R", (), {"steps": [object()]})()
    p._goto_found("B", "C", True, True, result, None)
    assert "goto_started" not in test_map.names()
    assert test_map.mud == []


def test_goto_started_not_raised_when_the_search_failed(test_map: Harness) -> None:
    """A failed search raises no goto_started."""
    p = test_map.plugin
    _goto_setup(test_map)
    test_map.events.clear()
    p._goto_found("A", "C", True, True, None, RuntimeError("boom"))
    assert "goto_started" not in test_map.names()


def _sorted_map(h: Harness, here: str = "A") -> None:
    """Add an unreachable room G to the test map and stand in ``here``."""
    h.plugin._api_room_add({"uid": "G", "name": "Room G", "area": "test"})
    h.plugin.current_room = here


def test_find_sort_orders_by_steps(test_map: Harness) -> None:
    """find -s lists the nearest room first, ties in uid order, unreachable last (#1206)."""
    _sorted_map(test_map)
    text = _find_text(test_map, text=["room"], sort=True)
    assert _uids(text) == ["A", "B", "F", "C", "D", "E", "G"]
    assert [row[4] for row in _rows(text)[1:]] == ["0", "1", "1", "2", "3", "4", "-"]
    assert test_map.plugin.last_find == ["A", "B", "F", "C", "D", "E", "G"]
    assert _uids(_find_text(test_map, text=["room"])) == ["A", "B", "C", "D", "E", "F", "G"]


def test_find_sort_limit_applies_after_the_sort(test_map: Harness) -> None:
    """A nearer room is never dropped for a farther one by find_limit (#1206)."""
    _sorted_map(test_map, "E")
    test_map.settings["find_limit"] = 3
    text = _find_text(test_map, text=["room"], sort=True)
    assert _uids(text) == ["E", "A", "F"]
    assert "showing 3" in text
    assert test_map.plugin.last_find == ["E", "A", "F"]
    assert _uids(_find_text(test_map, text=["room"])) == ["A", "B", "C"]


def test_find_sort_setting_and_unsorted(test_map: Harness) -> None:
    """find_sort sorts by default and --unsorted turns it off for one find (#1206)."""
    _sorted_map(test_map, "E")
    test_map.settings["find_sort"] = True
    assert _uids(_find_text(test_map, text=["room"]))[:3] == ["E", "A", "F"]
    assert _uids(_find_text(test_map, text=["room"], unsorted=True))[:3] == ["A", "B", "C"]


def test_find_sort_and_unsorted_are_refused(test_map: Harness) -> None:
    """-s with --unsorted fails before any search, and the next list is kept (#1206)."""
    p = test_map.plugin
    p.current_room = "A"
    p.last_find = ["C"]
    seq = p._find_seq
    result = _run(test_map, "find", text=["room"], sort=True, unsorted=True)
    assert result.success is False
    assert "only one of -s and --unsorted" in _text(result)
    assert p.last_find == ["C"]
    assert p._find_seq == seq


def test_find_sort_with_unknown_current_room(test_map: Harness) -> None:
    """With no current room the rooms are listed in uid order and the table says so (#1206)."""
    p = test_map.plugin
    p.current_room = None
    result = _run(test_map, "find", text=["room"], sort=True)
    assert result.success is True
    text = _text(result)
    assert _uids(text) == ["A", "B", "C", "D", "E", "F"]
    assert "not sorted" in text
    assert p.last_find == ["A", "B", "C", "D", "E", "F"]


def test_next_follows_the_sorted_order(test_map: Harness) -> None:
    """next and next <index> walk the rooms in the order the sorted find showed (#1206)."""
    p = test_map.plugin
    _sorted_map(test_map, "E")
    _find_text(test_map, text=["room"], sort=True)
    assert p.last_find[:3] == ["E", "A", "F"]
    assert _run(test_map, "next", index=3).success is True
    assert test_map.mud == ["portal f"]
    assert p.last_find_next == 3
    p.walk.finish()
    assert _run(test_map, "next", index=2).success is True
    assert test_map.mud == ["portal f", "recall"]


def test_stale_sorted_find_is_dropped(test_map: Harness) -> None:
    """A sorted find that a newer find or room.next.set overtook sets nothing (#1206)."""
    p = test_map.plugin
    _sorted_map(test_map)
    pending: list[Any] = []
    p._in_thread = lambda work, done, name: pending.append((work, done))
    p.last_find = ["C"]
    _run(test_map, "find", text=["room"], sort=True)
    assert p._api_room_next_set(["D"]) is True
    work, done = pending.pop()
    test_map.client.clear()
    done(work(), None)
    assert "dropped" in _sent(test_map)
    assert p.last_find == ["D"]
    _run(test_map, "find", text=["room"], sort=True)
    _run(test_map, "find", text=["room", "c"], sort=True)
    (old_work, old_done), (new_work, new_done) = pending
    test_map.client.clear()
    old_done(old_work(), None)
    assert "dropped" in _sent(test_map)
    assert p.last_find == ["D"]
    new_done(new_work(), None)
    assert p.last_find == ["C"]


def test_next_walks_the_list_a_plugin_set(test_map: Harness) -> None:
    """next walks the rooms room.next.set gave, from the first (#1206)."""
    p = test_map.plugin
    p.current_room = "A"
    assert p._api_room_next_set(["C", "F"]) is True
    assert _run(test_map, "next").success is True
    assert test_map.mud == ["n"]
    p.walk.finish()
    assert _run(test_map, "next").success is True
    assert test_map.mud == ["n", "portal f"]
