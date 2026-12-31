"""Tests for ``goto -n`` and ``where`` with no room (#1209), on made-up maps."""

import argparse
from typing import Any

from bastproxy.plugins.client.mapper.libs._walk import GotoTarget
from bastproxy.plugins.client.mapper.plugin._mapper import MapperPlugin
from bastproxy.plugins.core.commands import CommandResult

from .conftest import Harness


def _run(h: Harness, name: str, **args: Any) -> CommandResult:
    defaults: dict[str, dict[str, Any]] = {
        "goto": {"noportals": False},
        "walkto": {"noportals": False},
        "where": {"uid": None},
    }
    h.args = {**defaults.get(name, {}), **args}
    result = getattr(h.plugin, f"_command_{name}")()
    assert isinstance(result, CommandResult)
    return result


def _text(result: CommandResult) -> str:
    return "\n".join([result.message] if isinstance(result.message, str) else result.message)


def _sent(h: Harness) -> str:
    return "\n".join(line for msg in h.client for line in ([msg] if isinstance(msg, str) else msg))


def _shortcut(h: Harness) -> None:
    """From A, C is two steps on foot (n, n) or one portal exit."""
    h.plugin._api_exit_add("*", "portal c", "C")
    h.plugin.current_room = "A"
    h.mud.clear()
    h.client.clear()


def test_goto_uses_portals_by_default(test_map: Harness) -> None:
    """Without -n a goto takes the portal, as before."""
    _shortcut(test_map)
    assert _run(test_map, "goto", uid="C").success is True
    assert test_map.mud == ["portal c"]


def test_goto_noportals_sends_the_way_on_foot(test_map: Harness) -> None:
    """goto -n sends the whole path with no exit from ``*`` or ``**``."""
    p = test_map.plugin
    _shortcut(test_map)
    assert _run(test_map, "goto", uid="C", noportals=True).success is True
    assert test_map.mud == ["n", "n"]
    assert p.goto_target == GotoTarget("C", False, False)


def test_goto_noportals_without_a_way_on_foot(test_map: Harness) -> None:
    """F is only reachable through a portal: goto -n finds no path and sends nothing."""
    _shortcut(test_map)
    assert _run(test_map, "goto", uid="F", noportals=True).success is True
    assert "no path to F" in _sent(test_map)
    assert test_map.mud == []


def test_resume_keeps_the_option_of_a_goto(test_map: Harness) -> None:
    """resume after a goto -n still avoids portals and recalls."""
    p = test_map.plugin
    _shortcut(test_map)
    _run(test_map, "goto", uid="C", noportals=True)
    p._api_room_current_set("B")
    test_map.mud.clear()
    assert _run(test_map, "resume").success is True
    assert test_map.mud == ["n"]
    p.current_room = "A"
    test_map.mud.clear()
    assert _run(test_map, "resume").success is True
    assert test_map.mud == ["n", "n"]
    assert "portal c" not in test_map.mud


def test_goto_command_arguments_parse() -> None:
    """goto takes -n and --noportals."""
    parser = argparse.ArgumentParser()
    for arg in MapperPlugin._command_goto.command_data.arguments:
        parser.add_argument(*arg["args"], **arg["kwargs"])
    assert parser.parse_args(["C", "-n"]).noportals is True
    assert parser.parse_args(["C", "--noportals"]).noportals is True
    assert parser.parse_args(["C"]).noportals is False


def test_where_without_a_room_fails_with_no_destination(test_map: Harness) -> None:
    """With no goto or walk yet, where says so."""
    test_map.plugin.current_room = "A"
    result = _run(test_map, "where")
    assert result.success is False
    assert "no last destination" in _text(result)


def test_where_names_the_last_destination_of_a_goto(test_map: Harness) -> None:
    """where uses the goto's room and says which one in its reply."""
    _shortcut(test_map)
    _run(test_map, "goto", uid="C")
    test_map.client.clear()
    result = _run(test_map, "where")
    assert result.success is True
    assert "finding a path to C (the last destination)" in _text(result)
    assert "cost 1: portal c" in _sent(test_map)


def test_where_uses_the_options_of_the_last_destination(test_map: Harness) -> None:
    """After goto -n, where shows the way on foot."""
    _shortcut(test_map)
    _run(test_map, "goto", uid="C", noportals=True)
    test_map.client.clear()
    _run(test_map, "where")
    assert "cost 2: n, n" in _sent(test_map)


def test_where_after_a_walk_and_it_is_replaced_by_a_goto(test_map: Harness) -> None:
    """The newest of a walk and a goto is the last destination."""
    _shortcut(test_map)
    _run(test_map, "walkto", uid="C", noportals=True)
    assert "finding a path to C (the last" in _text(_run(test_map, "where"))
    _run(test_map, "goto", uid="B")
    assert "finding a path to B (the last" in _text(_run(test_map, "where"))


def test_where_keeps_the_destination_after_stop_and_arrival(test_map: Harness) -> None:
    """A stop or a finished goto do not forget the last destination."""
    p = test_map.plugin
    _shortcut(test_map)
    _run(test_map, "goto", uid="C")
    p._api_room_current_set("C")
    assert p.goto_target is None
    assert "finding a path to C" in _text(_run(test_map, "where"))
    _run(test_map, "goto", uid="B")
    _run(test_map, "stop")
    assert "finding a path to B" in _text(_run(test_map, "where"))


def test_where_keeps_the_destination_of_a_failed_goto(test_map: Harness) -> None:
    """A goto that found no path still names its room for where."""
    _shortcut(test_map)
    _run(test_map, "goto", uid="F", noportals=True)
    test_map.client.clear()
    assert "finding a path to F" in _text(_run(test_map, "where"))
    assert "no path to F" in _sent(test_map)


def test_where_forgets_the_destination_on_disconnect(test_map: Harness) -> None:
    """A MUD disconnect clears the last destination."""
    p = test_map.plugin
    _shortcut(test_map)
    _run(test_map, "goto", uid="C")
    p._eventcb_disconnect()
    p.current_room = "A"
    result = _run(test_map, "where")
    assert result.success is False
    assert "no last destination" in _text(result)


def test_where_with_a_deleted_destination(test_map: Harness) -> None:
    """A room removed since the goto is reported, not searched."""
    p = test_map.plugin
    _shortcut(test_map)
    _run(test_map, "goto", uid="D")
    p._api_room_remove("D")
    result = _run(test_map, "where")
    assert result.success is False
    assert "D is no longer in the map" in _text(result)


def test_where_with_an_unknown_current_room_fails(test_map: Harness) -> None:
    """The last destination is kept, but where needs the current room."""
    p = test_map.plugin
    _shortcut(test_map)
    _run(test_map, "goto", uid="C")
    p.current_room = None
    assert _run(test_map, "where").success is False


def test_where_with_a_room_is_unchanged(test_map: Harness) -> None:
    """An explicit room still uses portals and is not remembered."""
    _shortcut(test_map)
    _run(test_map, "goto", uid="B")
    test_map.client.clear()
    assert _run(test_map, "where", uid="C").success is True
    assert "cost 1: portal c" in _sent(test_map)
    assert "finding a path to B" in _text(_run(test_map, "where"))
