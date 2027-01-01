"""resume after a stop, and from the last destination (#1235), on made-up maps."""

import threading
from typing import Any

import pytest

from bastproxy.plugins.client.mapper.libs._walk import GotoTarget
from bastproxy.plugins.client.mapper.plugin import _mapper as mapper_module
from bastproxy.plugins.core.commands import CommandResult

from .conftest import Harness
from .test_travel_stopped import _blocking_find, _finish, _stopped, _web

GAME = "plugins.test.game"
NOTHING = "there is nothing to resume"


def _run(h: Harness, name: str, **args: Any) -> CommandResult:
    defaults: dict[str, dict[str, Any]] = {
        "goto": {"noportals": False},
        "walkto": {"noportals": False},
    }
    h.args = {**defaults.get(name, {}), **args}
    result = getattr(h.plugin, f"_command_{name}")()
    assert isinstance(result, CommandResult)
    return result


def _text(result: CommandResult) -> str:
    return "\n".join([result.message] if isinstance(result.message, str) else result.message)


def _told(h: Harness) -> str:
    return "\n".join(line for msg in h.client for line in ([msg] if isinstance(msg, str) else msg))


def _at(h: Harness, uid: str) -> None:
    """Arrive in a room and forget what was sent before."""
    h.plugin._api_room_current_set(uid)
    h.mud.clear()
    h.client.clear()


def _goto_and_stop(h: Harness, uid: str, **args: Any) -> None:
    assert _run(h, "goto", uid=uid, **args).success is True
    assert _run(h, "stop").success is True


def _walk_and_stop(h: Harness, uid: str) -> None:
    assert _run(h, "walkto", uid=uid).success is True
    assert _run(h, "stop").success is True


def _resume(h: Harness) -> CommandResult:
    h.mud.clear()
    h.client.clear()
    return _run(h, "resume")


def _assert_refused(h: Harness, message: str = NOTHING) -> None:
    result = _resume(h)
    assert result.success is False
    assert message in _text(result)
    assert h.mud == []


def _gate(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Make every search from now on wait for the returned event."""
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate))
    return gate


def test_resume_goes_on_to_a_stopped_goto(test_map: Harness) -> None:
    _at(test_map, "A")
    _goto_and_stop(test_map, "C", noportals=True)
    first = test_map.event("goto_started")["walk_id"]
    _at(test_map, "B")
    test_map.events.clear()
    result = _resume(test_map)
    assert result.success is True
    assert _text(result) == "finding a path to C"
    assert test_map.mud == ["n"]
    assert test_map.names().count("goto_started") == 1
    started = test_map.event("goto_started")
    assert started["start"] == "B"
    assert started["target"] == "C"
    assert started["walk_id"] != first
    assert test_map.plugin.stopped_goto is None
    assert test_map.plugin.goto_target == GotoTarget("C", False, False)


@pytest.mark.parametrize("from_room", ["A", "B"])
def test_resume_of_a_stopped_goto_keeps_noportals(test_map: Harness, from_room: str) -> None:
    """Neither the portal exit nor the recall exit is used after the resume."""
    p = test_map.plugin
    p._api_exit_add("*", "portal c", "C")
    _at(test_map, "A")
    p._api_goto_start("C", portals=False, recalls=False)
    _run(test_map, "stop")
    _at(test_map, from_room)
    assert _resume(test_map).success is True
    assert test_map.mud == (["n", "n"] if from_room == "A" else ["n"])
    assert p.goto_target == GotoTarget("C", False, False)


def test_resume_after_a_web_stop(test_map: Harness) -> None:
    _at(test_map, "A")
    _run(test_map, "goto", uid="C")
    test_map.plugin._api_room_current_set("B")
    assert _web(test_map, "stop")["ok"] is True
    assert _resume(test_map).success is True
    assert test_map.mud == ["n"]


async def test_resume_of_a_goto_stopped_during_its_search(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = test_map.plugin
    p._api_exit_add("*", "portal c", "C")
    _at(test_map, "A")
    gate = _gate(monkeypatch)
    _goto_and_stop(test_map, "C", noportals=True)
    gate.set()
    await _finish(test_map)
    assert test_map.mud == []
    assert _resume(test_map).success is True
    await _finish(test_map)
    assert test_map.mud == ["n", "n"]


async def test_newer_walk_wins_over_a_goto_stopped_during_its_search(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    gate = _gate(monkeypatch)
    _run(test_map, "goto", uid="D")
    _run(test_map, "walkto", uid="C")
    _run(test_map, "stop")
    gate.set()
    await _finish(test_map)
    assert p.stopped_goto is None
    assert _resume(test_map).success is True
    await _finish(test_map)
    assert p.walk.state == "walking"
    assert p.walk.target == "C"
    assert test_map.mud == ["n"]


async def test_stop_of_a_searching_resume_keeps_the_goto(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _run(test_map, "goto", uid="C")
    await _finish(test_map)
    _run(test_map, "stop")
    gate = _gate(monkeypatch)
    _resume(test_map)
    assert _run(test_map, "stop").success is True
    gate.set()
    await _finish(test_map)
    assert p.stopped_goto == GotoTarget("C")
    assert _resume(test_map).success is True
    await _finish(test_map)
    assert p.goto_target == GotoTarget("C")
    assert test_map.mud != []


def test_second_stop_finds_nothing_and_keeps_the_goto(test_map: Harness) -> None:
    _at(test_map, "A")
    _goto_and_stop(test_map, "C")
    result = _run(test_map, "stop")
    assert result.success is False
    assert "there is nothing to stop" in _text(result)
    assert len(_stopped(test_map)) == 1
    _at(test_map, "B")
    assert _resume(test_map).success is True
    assert test_map.mud == ["n"]


def test_a_run_reported_after_stop_is_a_new_run(test_map: Harness) -> None:
    _at(test_map, "A")
    _goto_and_stop(test_map, "C")
    assert test_map.plugin._api_character_running_set(GAME, True) is True


def test_goto_stopped_after_a_stopped_walk_wins(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _walk_and_stop(test_map, "D")
    _goto_and_stop(test_map, "C")
    assert _resume(test_map).success is True
    assert p.goto_target == GotoTarget("C")
    assert p.walk.state == "stopped"


def test_walk_stopped_after_a_stopped_goto_wins(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _goto_and_stop(test_map, "D")
    _walk_and_stop(test_map, "C")
    assert _resume(test_map).success is True
    assert p.walk.state == "walking"
    assert p.walk.target == "C"
    assert p.goto_target is None


def test_walk_restarted_after_a_stopped_goto_wins(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _walk_and_stop(test_map, "C")
    _goto_and_stop(test_map, "D")
    assert p._api_walk_restart() is True
    _run(test_map, "stop")
    assert p.stopped_goto is None
    assert _resume(test_map).success is True
    assert p.walk.state == "walking"
    assert p.walk.target == "C"
    assert p.goto_target is None


def test_stopped_goto_with_no_path_is_tried_again(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _goto_and_stop(test_map, "C", noportals=True)
    _at(test_map, "F")
    assert _resume(test_map).success is True
    assert "no path to C" in _told(test_map)
    assert test_map.mud == []
    assert p.stopped_goto == GotoTarget("C", False, False)
    _at(test_map, "B")
    assert _resume(test_map).success is True
    assert test_map.mud == ["n"]
    assert p.stopped_goto is None


def test_resume_in_the_room_of_a_stopped_goto_sends_nothing(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _goto_and_stop(test_map, "C")
    p.current_room = "C"  # arrived without the mapper hearing of it
    result = _resume(test_map)
    assert result.success is True
    assert _text(result) == "already in C, nothing to resume"
    assert test_map.mud == []
    assert p.goto_target is None
    assert p.stopped_goto is None


@pytest.mark.parametrize("command", ["goto", "walkto"])
def test_resume_goes_to_the_last_destination(test_map: Harness, command: str) -> None:
    """After an arrival and a move away, with the options it was started with."""
    p = test_map.plugin
    p._api_exit_add("*", "portal c", "C")
    _at(test_map, "A")
    _run(test_map, command, uid="C", noportals=True)
    p._api_room_current_set("B")
    p._api_room_current_set("C")
    _at(test_map, "A")
    result = _resume(test_map)
    assert result.success is True
    assert _text(result) == "finding a path to C (the last destination)"
    assert test_map.mud == ["n", "n"]
    assert p.goto_target == GotoTarget("C", False, False)


async def test_resume_to_the_last_destination_can_be_stopped_and_resumed(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _run(test_map, "goto", uid="C")
    await _finish(test_map)
    p._api_room_current_set("C")
    _at(test_map, "B")
    gate = _gate(monkeypatch)
    _resume(test_map)
    _run(test_map, "stop")
    gate.set()
    await _finish(test_map)
    assert p.stopped_goto == GotoTarget("C")
    assert _resume(test_map).success is True
    await _finish(test_map)
    assert test_map.mud == ["n"]


def test_arrival_at_a_stopped_goto_leaves_an_older_walk(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _walk_and_stop(test_map, "D")
    _goto_and_stop(test_map, "C")
    p._api_room_current_set("C")
    assert p.stopped_goto is None
    _at(test_map, "A")
    assert _resume(test_map).success is True
    assert p.walk.state == "walking"
    assert p.walk.target == "D"


def test_last_destination_removed_from_the_map(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _run(test_map, "goto", uid="C")
    p._api_room_current_set("C")
    _at(test_map, "A")
    assert p._api_room_remove("C") is True
    _assert_refused(test_map, "the last destination C is no longer in the map")


async def test_resume_does_not_start_a_goto_while_a_walk_searches(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    gate = _gate(monkeypatch)
    _run(test_map, "walkto", uid="C")
    _assert_refused(test_map)
    assert p._goto_pending is None
    gate.set()
    await _finish(test_map)
    assert p.walk.state == "walking"


def test_resume_does_not_go_while_a_plugin_moves_the_character(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _run(test_map, "goto", uid="C")
    p._api_room_current_set("C")
    _at(test_map, "A")
    assert p._api_travel_set(GAME, "patrol of Example Wall") is True
    _assert_refused(test_map)


def test_plugin_goto_replaces_a_stopped_goto(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _goto_and_stop(test_map, "D")
    assert p._api_goto_start("B") is True
    assert p.stopped_goto is None
    assert p.last_destination == GotoTarget("B")


def test_plugin_goto_without_a_known_room_keeps_the_stopped_goto(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _goto_and_stop(test_map, "D")
    p._api_room_current_clear()
    assert p._api_goto_start("B") is False
    assert p.stopped_goto == GotoTarget("D")
    assert p.last_destination == GotoTarget("D")


def test_resume_without_a_known_room_keeps_the_stopped_goto(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _goto_and_stop(test_map, "C")
    p._api_room_current_clear()
    _assert_refused(test_map, "the current room is not known")
    assert p.stopped_goto == GotoTarget("C")


def test_disconnect_forgets_a_stopped_goto(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _goto_and_stop(test_map, "C")
    p._eventcb_disconnect()
    assert p.stopped_goto is None
    _at(test_map, "B")
    _assert_refused(test_map)


def test_resume_with_nothing_started(test_map: Harness) -> None:
    _at(test_map, "A")
    _assert_refused(test_map)
