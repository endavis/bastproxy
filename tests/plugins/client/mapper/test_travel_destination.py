"""travel.destination.set, the room a game plugin's movement is for (#1242), on made-up maps."""

import pytest

from bastproxy.plugins.client.mapper.libs._walk import GotoTarget

from .conftest import Harness
from .test_resume import (
    GAME,
    NOTHING,
    _assert_refused,
    _at,
    _gate,
    _goto_and_stop,
    _resume,
    _run,
    _text,
    _told,
    _walk_and_stop,
)
from .test_travel_hold import Holder, _listen
from .test_travel_stopped import _finish, _stopped

LABEL = "speedwalk to Example Town"


def _name(h: Harness, uid: str, **options: bool) -> bool:
    result = h.plugin._api_travel_destination_set(uid, **options)
    assert isinstance(result, bool)
    return result


def _leg(h: Harness, destination: str = "D", leg: str = "C") -> None:
    """From A, a goto leg to ``leg`` on the way to ``destination``."""
    _at(h, "A")
    assert h.plugin._api_goto_start(leg) is True
    assert _name(h, destination) is True
    h.mud.clear()
    h.events.clear()


def _assert_goes_for(h: Harness, uid: str, mud: list[str]) -> None:
    result = _resume(h)
    assert result.success is True
    assert f"finding a path to {uid}" in _text(result)
    assert h.mud == mud


def test_resume_goes_for_the_destination_of_a_goto_under_way(test_map: Harness) -> None:
    _leg(test_map)
    result = _resume(test_map)
    assert result.success is True
    assert _text(result) == "finding a path to D"
    assert test_map.mud == ["n", "n", "e"]
    assert test_map.plugin.goto_target == GotoTarget("D", True, True)


def test_resume_goes_for_the_destination_after_stop(test_map: Harness) -> None:
    _leg(test_map)
    assert _run(test_map, "stop").success is True
    _at(test_map, "B")
    _assert_goes_for(test_map, "D", ["n", "e"])


def test_the_destination_keeps_its_options(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_exit_add("*", "portal d", "D")
    _at(test_map, "A")
    p._api_goto_start("C")
    assert _name(test_map, "D", portals=False, recalls=False) is True
    _run(test_map, "stop")
    _assert_goes_for(test_map, "D", ["n", "n", "e"])
    assert p.goto_target == GotoTarget("D", False, False)


async def test_resume_after_stop_during_the_search_of_the_leg(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _at(test_map, "A")
    gate = _gate(monkeypatch)
    test_map.plugin._api_goto_start("C")
    assert _name(test_map, "D") is True
    _run(test_map, "stop")
    gate.set()
    await _finish(test_map)
    assert test_map.mud == []
    assert _resume(test_map).success is True
    await _finish(test_map)
    assert test_map.mud == ["n", "n", "e"]


def test_arrival_at_the_end_of_the_leg_keeps_the_destination(test_map: Harness) -> None:
    _leg(test_map)
    _at(test_map, "C")
    assert test_map.plugin.goto_target is None
    _assert_goes_for(test_map, "D", ["e"])


def test_it_wins_over_an_older_stopped_walk(test_map: Harness) -> None:
    _at(test_map, "A")
    _walk_and_stop(test_map, "B")
    assert _name(test_map, "D") is True
    _assert_goes_for(test_map, "D", ["n", "n", "e"])


@pytest.mark.parametrize("form", ["command", "api"])
def test_resume_during_a_walk_leg_stops_it(test_map: Harness, form: str) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    if form == "command":
        _run(test_map, "walkto", uid="C")
    else:
        p._api_walk_start("C")
    assert _name(test_map, "D") is True
    test_map.events.clear()
    result = _resume(test_map)
    assert result.success is True
    assert _text(result) == "walk stopped\nfinding a path to D"
    assert test_map.mud == ["n", "n", "e"]
    assert p.walk.state == "stopped"
    assert _stopped(test_map)[0]["walk"] == "C"
    test_map.mud.clear()
    p._api_room_current_set("B")
    assert test_map.mud == []


async def test_resume_while_a_walk_leg_is_searching(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _at(test_map, "A")
    gate = _gate(monkeypatch)
    test_map.plugin._api_walk_start("C")
    assert _name(test_map, "D") is True
    assert _resume(test_map).success is True
    gate.set()
    await _finish(test_map)
    assert test_map.mud == ["n", "n", "e"]
    assert test_map.plugin.walk.state == "stopped"


def test_resume_stops_a_recorded_movement(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    p._api_travel_set(GAME, LABEL)
    assert _name(test_map, "D") is True
    test_map.events.clear()
    result = _resume(test_map)
    assert _text(result) == f"{LABEL} stopped\nfinding a path to D"
    assert test_map.mud == ["n", "n", "e"]
    assert p.travels == {}
    assert _stopped(test_map)[0]["plugins"] == {GAME: LABEL}


def test_a_goto_started_by_a_handler_of_the_stop_wins(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    p._api_travel_set(GAME, LABEL)
    assert _name(test_map, "D") is True
    _listen(test_map, "travel_stopped", lambda: p._api_goto_start("B"))
    result = _resume(test_map)
    assert result.success is True
    assert _text(result) == f"{LABEL} stopped"
    assert test_map.mud == ["n"]


def test_where_names_the_destination(test_map: Harness) -> None:
    _leg(test_map)
    result = _run(test_map, "where", uid=None)
    assert _text(result) == "finding a path to D (the last destination)"


def test_with_no_path_it_is_kept(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_add({"uid": "G", "name": "Room G", "area": "test"})
    _leg(test_map, destination="G")
    for _ in range(2):
        assert _resume(test_map).success is True
        assert "no path to G" in _told(test_map)
        assert test_map.mud == []
    assert p.destination == GotoTarget("G", True, True)
    p._api_exit_add("C", "w", "G")
    _assert_goes_for(test_map, "G", ["n", "n", "w"])


def test_stop_and_resume_again(test_map: Harness) -> None:
    _leg(test_map)
    _resume(test_map)
    assert _run(test_map, "stop").success is True
    _assert_goes_for(test_map, "D", ["n", "n", "e"])


def test_resume_while_held(test_map: Harness) -> None:
    p = test_map.plugin
    _leg(test_map)
    holder = Holder(test_map)
    for _ in range(2):
        assert _resume(test_map).success is True
        assert test_map.mud == []
    assert holder.asked() == [("goto", "D"), ("goto", "D")]
    assert holder.finish(index=0) is False
    assert _run(test_map, "stop").success is True
    assert holder.finish() is False
    assert p.destination == GotoTarget("D", True, True)
    assert _resume(test_map).success is True
    assert holder.finish() is True
    assert test_map.mud == ["n", "n", "e"]


def test_walk_clear_keeps_it(test_map: Harness) -> None:
    _at(test_map, "A")
    test_map.plugin._api_walk_start("C")
    assert _name(test_map, "D") is True
    assert test_map.plugin._api_walk_clear() is True
    _assert_goes_for(test_map, "D", ["n", "n", "e"])


def test_the_newest_call_wins(test_map: Harness) -> None:
    _leg(test_map)
    assert _name(test_map, "B") is True
    _assert_goes_for(test_map, "B", ["n"])


def test_arrival_forgets_it_and_the_leg(test_map: Harness) -> None:
    p = test_map.plugin
    _leg(test_map, destination="B")
    _run(test_map, "stop")
    _at(test_map, "B")
    assert (p.destination, p.goto_target, p.stopped_goto) == (None, None, None)
    _assert_refused(test_map)
    assert p.last_destination == GotoTarget("B", True, True)


def test_after_arrival_an_older_walk_is_resumed(test_map: Harness) -> None:
    _at(test_map, "A")
    _walk_and_stop(test_map, "C")
    assert _name(test_map, "B") is True
    _at(test_map, "B")
    _assert_goes_for(test_map, "C", ["n"])


@pytest.mark.parametrize("newer", ["goto", "walk", "restart", "disconnect"])
def test_it_is_forgotten(test_map: Harness, newer: str) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _walk_and_stop(test_map, "C")
    assert _name(test_map, "D") is True
    if newer == "goto":
        p._api_goto_start("B")
    elif newer == "walk":
        p._api_walk_start("B")
    elif newer == "restart":
        assert p._api_walk_restart() is True
    else:
        p._eventcb_disconnect()
    assert p.destination is None


@pytest.mark.parametrize("uid", ["nowhere", "A"])
def test_an_unknown_or_the_current_room_changes_nothing(test_map: Harness, uid: str) -> None:
    p = test_map.plugin
    _leg(test_map)
    p._api_room_current_set("A")
    test_map.events.clear()
    test_map.client.clear()
    assert _name(test_map, uid) is False
    assert p.destination == p.last_destination == GotoTarget("D", True, True)
    assert (test_map.mud, test_map.client, test_map.events) == ([], [], [])


def test_a_deleted_destination_sends_nothing(test_map: Harness) -> None:
    _leg(test_map)
    assert test_map.plugin._api_room_remove("D") is True
    assert _resume(test_map).success is True
    assert test_map.mud == []
    assert "no path to D" in _told(test_map)


def test_without_the_call_a_leg_resumes_as_before(test_map: Harness) -> None:
    _at(test_map, "A")
    _goto_and_stop(test_map, "C")
    _assert_goes_for(test_map, "C", ["n", "n"])
    _at(test_map, "C")
    _assert_refused(test_map, NOTHING)
