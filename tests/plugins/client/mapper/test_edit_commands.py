"""Tests for the exit and flag edit commands and what a game update does to an edit."""

import shlex
from typing import Any

from bastproxy.plugins.client.mapper.libs._graph import Exit
from bastproxy.plugins.client.mapper.plugin._mapper import MapperPlugin
from bastproxy.plugins.core.commands import CommandResult

from .conftest import Harness
from .test_mapper_commands import _parser, _text


def _typed(h: Harness, name: str, line: str = "") -> CommandResult:
    """Parse a typed command line like the command system does and run the command."""
    command = getattr(MapperPlugin, f"_command_{name}")
    h.args = vars(_parser(command).parse_args(shlex.split(line)))
    result = getattr(h.plugin, f"_command_{name}")()
    assert isinstance(result, CommandResult)
    return result


def _maps(h: Harness) -> tuple[Any, Any]:
    return h.plugin.store.load_graph().snapshot(), h.plugin.graph.snapshot()


def _refused(h: Harness, name: str, line: str, text: str) -> None:
    """Run a command that must fail, leave the map as it was and say ``text``."""
    before = _maps(h)
    result = _typed(h, name, line)
    assert result.success is False
    assert text in _text(result)
    assert _maps(h) == before


def _agree(h: Harness) -> None:
    stored, live = _maps(h)
    assert stored == live


def _exit(h: Harness, uid: str, direction: str) -> Exit | None:
    return h.plugin.store.get_exit(uid, direction)  # type: ignore[no-any-return]


# ---- exitdel ----


def test_exitdel_direction(test_map: Harness) -> None:
    """exitdel removes an exit of the current room and prints it."""
    p = test_map.plugin
    p.current_room = "D"
    result = _typed(test_map, "exitdel", "e")
    assert result.success is True
    assert "e -> E (cost 1) requires " in _text(result)
    assert "level" in _text(result)
    assert _exit(test_map, "D", "e") is None
    _agree(test_map)
    assert _typed(test_map, "exitdel", "e").success is False  # already gone


def test_exitdel_room_option_and_refusals(test_map: Harness) -> None:
    """-r picks the room; no room, an unknown room and bad selectors are refused."""
    _refused(test_map, "exitdel", "n", "no room given")
    _refused(test_map, "exitdel", "n -r zz", "room zz is not known")
    _refused(test_map, "exitdel", "x -r A", "enter portal, n, s")
    _refused(test_map, "exitdel", "N -r A", "has no exit N")
    test_map.plugin.current_room = "A"
    _refused(test_map, "exitdel", "", "exactly one")
    _refused(test_map, "exitdel", "n -t B", "exactly one")
    _refused(test_map, "exitdel", "-t B -f C", "exactly one")
    assert _typed(test_map, "exitdel", "n -r A").success is True
    assert _exit(test_map, "A", "n") is None


def test_exitdel_to_and_from(test_map: Harness) -> None:
    """-t deletes the exits from the room to a room, -f the exits from a room to the room."""
    p = test_map.plugin
    p._api_exit_add("A", "jump", "B")
    p.current_room = "A"
    result = _typed(test_map, "exitdel", "-t B")
    assert result.success is True
    assert "deleted 2 exit(s)" in _text(result)
    assert [e.dir for e in p.graph.exits_from("A")] == ["enter portal", "s"]
    _agree(test_map)
    _refused(test_map, "exitdel", "-t B", "no exit to room B")
    _refused(test_map, "exitdel", "-t -1", "by its direction")
    _refused(test_map, "exitdel", "-t zz", "by its direction")
    result = _typed(test_map, "exitdel", "-f B -r C")
    assert result.success is True
    assert _exit(test_map, "B", "n") is None
    _agree(test_map)
    _refused(test_map, "exitdel", "-f zz -r C", "room zz is not known")


def test_exitdel_changes_the_route(test_map: Harness) -> None:
    """The path found before and after a delete differs."""
    p = test_map.plugin
    before = [s["dir"] for s in p._api_path_get("A", "C")["steps"]]
    _typed(test_map, "exitdel", "n -r A")
    after = [s["dir"] for s in p._api_path_get("A", "C")["steps"]]
    assert (before, after) == (["n", "n"], ["enter portal"])


# ---- exitchange ----


def test_exitchange(test_map: Harness) -> None:
    """exitchange changes the destination and keeps cost and requirement."""
    p = test_map.plugin
    p.current_room = "D"
    result = _typed(test_map, "exitchange", "e F")
    assert result.success is True
    assert _exit(test_map, "D", "e") == Exit("D", "e", "F", 1, {"level": 50})
    _agree(test_map)
    assert "nothing changed" in _text(_typed(test_map, "exitchange", "e F"))
    assert [s["touid"] for s in p._api_path_get("D", "F")["steps"]] == ["F"]


def test_exitchange_refusals(test_map: Harness) -> None:
    """The room, exit and destination must be stored."""
    _refused(test_map, "exitchange", "n B", "no room given")
    _refused(test_map, "exitchange", "n B -r zz", "room zz is not known")
    _refused(test_map, "exitchange", "x B -r A", "has no exit x")
    _refused(test_map, "exitchange", "n zz -r A", "room zz is not known")
    _refused(test_map, "exitchange", "n -1 -r A", "room -1 is not known")


# ---- exitrename ----


def test_exitrename_with_quoted_names(test_map: Harness) -> None:
    """A custom exit is renamed, names with spaces quoted, and keeps its details."""
    p = test_map.plugin
    p.current_room = "A"
    result = _typed(test_map, "exitrename", '"enter portal" "go in"')
    assert result.success is True
    assert _exit(test_map, "A", "enter portal") is None
    assert _exit(test_map, "A", "go in") == Exit("A", "go in", "C", 5)
    _agree(test_map)
    assert "nothing changed" in _text(_typed(test_map, "exitrename", '"go in" "go in"'))


def test_exitrename_refusals(test_map: Harness) -> None:
    """Plain directions, an empty name and a taken name are refused."""
    p = test_map.plugin
    p.current_room = "A"
    _refused(test_map, "exitrename", "n north", "plain direction")
    _refused(test_map, "exitrename", '"enter portal" n', "plain direction")
    _refused(test_map, "exitrename", '"enter portal" ""', "empty")
    _refused(test_map, "exitrename", '"enter portal" s', "plain direction")
    p._api_exit_add("A", "jump", "B")
    _refused(test_map, "exitrename", '"enter portal" jump', "already has an exit jump")
    _refused(test_map, "exitrename", "x y", "has no exit x")
    _refused(test_map, "exitrename", "a b -r zz", "room zz is not known")


def test_rename_shows_in_path_steps(test_map: Harness) -> None:
    """A renamed exit is the step a path names."""
    p = test_map.plugin
    _typed(test_map, "exitdel", "n -r A")  # the portal is the only way left
    _typed(test_map, "exitrename", '"enter portal" "go in" -r A')
    assert [s["dir"] for s in p._api_path_get("A", "C")["steps"]] == ["go in"]


def test_names_with_at_are_escaped(test_map: Harness) -> None:
    """A colour code in an exit name is escaped in the reply."""
    p = test_map.plugin
    p._api_exit_add("A", "say @Rred", "B")
    result = _typed(test_map, "exitrename", '"say @Rred" "say @Gx" -r A')
    assert "say @@Rred" in _text(result)
    assert "say @@Gx" in _text(result)
    result = _typed(test_map, "exitdel", '"say @Gx" -r A')
    assert "say @@Gx -> B" in _text(result)
    assert "@Gx" not in _text(result).replace("@@Gx", "")
    _refused(test_map, "exitdel", '"say @Rred" -r A', "say @@Rred")


# ---- noportal and norecall ----


def test_noportal_and_norecall(test_map: Harness) -> None:
    """The flags are set, reported when already set, cleared, and the others stay."""
    p = test_map.plugin
    p.current_room = "A"
    p._api_room_flag_add("A", "shop")
    assert [s["dir"] for s in p._api_path_get("A", "F")["steps"]] == ["portal f"]
    assert _typed(test_map, "noportal").success is True
    assert p.store.get_room("A")["flags"] == ["shop", "noportal"]
    assert "noportal" in p.graph.room_flags("A")
    assert [s["dir"] for s in p._api_path_get("A", "F")["steps"]] == ["n", "n", "portal f"]
    assert "already has the flag noportal" in _text(_typed(test_map, "noportal"))
    assert _typed(test_map, "noportal", "-c").success is True
    assert p.store.get_room("A")["flags"] == ["shop"]
    assert "does not have the flag noportal" in _text(_typed(test_map, "noportal", "-c"))
    assert [s["dir"] for s in p._api_path_get("A", "F")["steps"]] == ["portal f"]
    assert _typed(test_map, "norecall", "C").success is True
    assert "norecall" in p.graph.room_flags("C")
    assert [s["dir"] for s in p._api_path_get("C", "A")["steps"]] == ["e", "recall"]
    assert _typed(test_map, "norecall", "C -c").success is True
    assert [s["dir"] for s in p._api_path_get("C", "A")["steps"]] == ["recall"]
    _agree(test_map)


def test_flag_commands_refusals(test_map: Harness) -> None:
    """No room and an unknown room are refused."""
    _refused(test_map, "noportal", "", "no room given")
    _refused(test_map, "norecall", "zz", "room zz is not known")
    _refused(test_map, "noportal", "*", "room * is not known")


# ---- the providers ----


def test_providers_are_raised_for_the_current_room_only(test_map: Harness) -> None:
    """An edit of the current room raises room and local; another room raises nothing."""
    p = test_map.plugin
    raised: list[str] = []
    p.web_providers = {"room", "local", "area"}
    p.api.table["plugins.core.web:web.provider.changed.raise"] = lambda _o, name: raised.append(
        name
    )
    p.current_room = "A"
    _typed(test_map, "exitdel", "n -r B")
    _typed(test_map, "noportal", "C")
    assert raised == []
    for line in ("exitchange s D", 'exitrename "enter portal" go', "exitdel s"):
        _typed(test_map, line.split()[0], line.split(" ", 1)[1])
        assert raised[:2] == ["room", "local"], line
        raised.clear()
    _typed(test_map, "noportal", "-c")  # not set: no change, nothing raised
    assert raised == []
    _typed(test_map, "noportal")
    assert raised[:2] == ["room", "local"]
    raised.clear()
    p._api_exit_add("C", "jump", "A")
    raised.clear()
    _typed(test_map, "exitdel", "-f C -r A")  # the exit leaves C, the current room is A
    assert raised == []
    p._api_exit_add("A", "jump", "C")
    _typed(test_map, "exitdel", "-t C")  # the exit leaves A
    assert raised[:2] == ["room", "local"]


# ---- what a game update does to an edit ----


def _update(h: Harness, **room: Any) -> None:
    h.events.clear()
    h.plugin._api_room_add({"uid": "A", "area": "test", **room})


def test_resend_deleted_exit_the_game_still_sends(test_map: Harness) -> None:
    """The exit comes back as a new exit: cost 1, no requirement, and it is reported."""
    p = test_map.plugin
    _typed(test_map, "exitdel", "s -r A")
    _update(test_map, exits={"n": "B", "s": "E"})
    assert _exit(test_map, "A", "s") == Exit("A", "s", "E", 1, None)
    assert test_map.event("room_mismatch")["differences"]["exits"] == {"s": (None, "E")}
    assert p.graph.snapshot() == p.store.load_graph().snapshot()


def test_resend_deleted_exit_the_game_does_not_send(test_map: Harness) -> None:
    """The exit stays deleted and nothing is reported."""
    _typed(test_map, "exitdel", "s -r A")
    _update(test_map, exits={"n": "B"})
    assert _exit(test_map, "A", "s") is None
    assert "room_mismatch" not in test_map.names()


def test_resend_changed_destination_known_uid_then_accept(test_map: Harness) -> None:
    """The edit is kept and reported on every update; accept takes the game's destination."""
    p = test_map.plugin
    _typed(test_map, "exitchange", "n D -r A")
    for _ in range(2):
        _update(test_map, exits={"n": "B", "s": "E"})
        assert _exit(test_map, "A", "n") == Exit("A", "n", "D", 1, None)
        assert test_map.event("room_mismatch")["differences"]["exits"] == {"n": ("D", "B")}
    test_map.args = {"uid": "A"}
    assert p._command_accept().success is True
    assert _exit(test_map, "A", "n") == Exit("A", "n", "B", 1, None)
    _agree(test_map)


def test_resend_changed_destination_unexplored(test_map: Harness) -> None:
    """A game that sends -1 keeps the edit and reports nothing."""
    _typed(test_map, "exitchange", "n D -r A")
    _update(test_map, exits={"n": "-1", "s": "E"})
    assert _exit(test_map, "A", "n") is not None
    assert _exit(test_map, "A", "n").touid == "D"  # type: ignore[union-attr]
    assert "room_mismatch" not in test_map.names()


def test_resend_with_ignoreexits_overwrites_the_edit(test_map: Harness) -> None:
    """A room with ignoreexits takes the game's destination, with no report."""
    _typed(test_map, "exitchange", "n D -r A")
    test_map.plugin._api_room_flag_add("A", "ignoreexits")
    _update(test_map, exits={"n": "B"})
    assert _exit(test_map, "A", "n").touid == "B"  # type: ignore[union-attr]
    assert "room_mismatch" not in test_map.names()


def test_resend_changed_plain_exit_the_game_does_not_send(test_map: Harness) -> None:
    """The edited plain exit is kept and reported removed; accept deletes it."""
    p = test_map.plugin
    _typed(test_map, "exitchange", "n D -r A")
    _update(test_map, exits={"s": "E"})
    assert _exit(test_map, "A", "n").touid == "D"  # type: ignore[union-attr]
    assert test_map.event("room_mismatch")["differences"]["exits"] == {"n": ("D", None)}
    test_map.args = {"uid": "A"}
    assert p._command_accept().success is True
    assert _exit(test_map, "A", "n") is None


def test_resend_renamed_custom_exit(test_map: Harness) -> None:
    """The rename is kept; the old name sent again is added beside it."""
    _typed(test_map, "exitrename", '"enter portal" "go in" -r A')
    _update(test_map, exits={"n": "B", "s": "E"})
    assert _exit(test_map, "A", "go in") is not None
    assert "room_mismatch" not in test_map.names()
    _update(test_map, exits={"n": "B", "s": "E", "enter portal": "C"})
    assert _exit(test_map, "A", "go in") == Exit("A", "go in", "C", 5)
    assert _exit(test_map, "A", "enter portal") == Exit("A", "enter portal", "C", 1, None)
    assert test_map.event("room_mismatch")["differences"]["exits"] == {"enter portal": (None, "C")}


def test_resend_flags(test_map: Harness) -> None:
    """noportal and norecall survive an update without flags or with the same ones."""
    p = test_map.plugin
    _typed(test_map, "noportal", "A")
    _typed(test_map, "norecall", "A")
    _update(test_map)
    assert p.store.get_room("A")["flags"] == ["noportal", "norecall"]
    _update(test_map, flags=["noportal", "norecall"])
    assert p.store.get_room("A")["flags"] == ["noportal", "norecall"]
    _update(test_map, flags=["shop"])
    assert p.store.get_room("A")["flags"] == ["shop"]
    assert p.graph.room_flags("A") == {"shop"}


def test_resend_flags_keep_ignoreexits(test_map: Harness) -> None:
    """An update with its own flags list replaces them but keeps ignoreexits."""
    p = test_map.plugin
    p._api_room_flag_add("A", "ignoreexits")
    _typed(test_map, "noportal", "A")
    _update(test_map, flags=[])
    assert p.store.get_room("A")["flags"] == ["ignoreexits"]


def test_edits_keep_a_held_update(test_map: Harness) -> None:
    """A held update is still there after an edit of its room."""
    p = test_map.plugin
    _typed(test_map, "exitchange", "n D -r A")
    _update(test_map, exits={"n": "B", "s": "E"})
    assert "A" in p.mismatches
    _typed(test_map, "exitdel", "s -r A")
    _typed(test_map, "noportal", "A")
    assert "A" in p.mismatches


def test_batch_add_and_edits(test_map: Harness) -> None:
    """overwrite=True takes the import's destination, False keeps the edit; both re-add."""
    p = test_map.plugin
    _typed(test_map, "exitchange", "n D -r A")
    _typed(test_map, "exitdel", "s -r A")
    row = [
        {"fromuid": "A", "dir": "n", "touid": "B"},
        {"fromuid": "A", "dir": "s", "touid": "E", "cost": 10},
    ]
    p._api_map_batch_add(exits=row, overwrite=False)
    assert _exit(test_map, "A", "n").touid == "D"  # type: ignore[union-attr]
    assert _exit(test_map, "A", "s") == Exit("A", "s", "E", 10)
    _typed(test_map, "exitdel", "s -r A")
    p._api_map_batch_add(exits=row, overwrite=True)
    assert _exit(test_map, "A", "n").touid == "B"  # type: ignore[union-attr]
    assert _exit(test_map, "A", "s") == Exit("A", "s", "E", 10)
    _agree(test_map)
