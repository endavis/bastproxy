"""stop while a game plugin reports a run (#1234), on made-up maps."""

import threading
from typing import Any

import pytest

from bastproxy.plugins.client.mapper.plugin import _mapper as mapper_module
from bastproxy.plugins.core.commands import CommandResult

from .conftest import Harness
from .test_travel_hold import Holder
from .test_travel_stopped import _blocking_find, _finish, _stopped, _web

GAME = "plugins.test.game"
OTHER = "plugins.test.other"
LABEL = "speedwalk to Example Town"
NOTHING = "there is nothing to stop"


def _command(h: Harness, name: str, **args: Any) -> CommandResult:
    h.args = args
    result = getattr(h.plugin, f"_command_{name}")()
    assert isinstance(result, CommandResult)
    return result


def _stop(h: Harness) -> CommandResult:
    return _command(h, "stop")


def _report(h: Harness, running: bool = True, owner: str = GAME) -> bool:
    result: bool = h.plugin._api_character_running_set(owner, running)
    return result


def _event(**values: Any) -> dict[str, Any]:
    """The event arguments expected for a stop during a reported run."""
    empty: dict[str, Any] = {"goto": None, "goto_search": None, "walk": None, "walk_search": None}
    return {**empty, "reason": "stopped", "plugins": {}, "game_run": True, **values}


def _listen(h: Harness, event: str, callback: Any) -> None:
    """Call ``callback`` inside the raise of an event, as a registered plugin would."""
    real = h.plugin.api.table["plugins.core.events:event.raise"]

    def raise_event(name: str, event_args: dict[str, Any] | None = None) -> None:
        real(name, event_args)
        if name.endswith(f"_{event}"):
            callback()

    h.plugin.api.table["plugins.core.events:event.raise"] = raise_event


def _assert_nothing_to_stop(h: Harness) -> None:
    before = len(_stopped(h))
    result = _stop(h)
    assert result.success is False
    assert result.message == [NOTHING]
    assert _web(h, "stop")["code"] == "nothing_to_stop"
    assert len(_stopped(h)) == before


def test_stop_during_a_reported_run(test_map: Harness) -> None:
    _report(test_map)
    result = _stop(test_map)
    assert result.success is True
    assert result.message == ["run stopped"]
    assert _stopped(test_map) == [_event()]
    assert test_map.mud == []


def test_web_stop_during_a_reported_run(test_map: Harness) -> None:
    _report(test_map)
    assert _web(test_map, "stop") == {"ok": True, "data": {"stopped": ["run stopped"]}}
    assert _stopped(test_map) == [_event()]


@pytest.mark.parametrize("reports", [(), (False,), (True, False)])
def test_without_a_reported_run_there_is_nothing_to_stop(
    test_map: Harness, reports: tuple[bool, ...]
) -> None:
    for running in reports:
        _report(test_map, running)
    _assert_nothing_to_stop(test_map)
    assert _stopped(test_map) == []


def test_goto_under_way_gives_one_event_and_its_line(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_goto_start("C")
    _report(test_map)
    assert _stop(test_map).message == ["goto to C stopped"]
    assert _stopped(test_map) == [_event(goto="C")]


def test_walk_under_way_gives_one_event_and_its_line(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    _report(test_map)
    assert _stop(test_map).message == ["walk stopped"]
    assert _stopped(test_map) == [_event(walk="C")]


async def test_rerouting_walk_gives_one_event_and_its_line(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    await _finish(test_map)
    _report(test_map)
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate))
    p._api_room_current_set("D")
    result = _stop(test_map)
    gate.set()
    await _finish(test_map)
    assert result.message == ["walk stopped"]
    assert _stopped(test_map) == [_event(walk_search="C")]


def test_plugin_movement_gives_one_event_and_its_line(test_map: Harness) -> None:
    test_map.plugin._api_travel_set(GAME, LABEL)
    _report(test_map)
    assert _stop(test_map).message == [f"{LABEL} stopped"]
    assert _stopped(test_map) == [_event(plugins={GAME: LABEL})]


@pytest.mark.parametrize(
    ("start", "line", "key"),
    [
        ("_api_goto_start", "goto search stopped", "goto_search"),
        ("_api_walk_start", "walk stopped", "walk_search"),
    ],
)
async def test_search_gives_one_event_and_its_line(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch, start: str, line: str, key: str
) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    _report(test_map)
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate))
    getattr(p, start)("C")
    result = _stop(test_map)
    gate.set()
    await _finish(test_map)
    assert result.message == [line]
    assert _stopped(test_map) == [_event(**{key: "C"})]


def test_held_request_gives_one_event_and_its_line(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    Holder(test_map)
    _report(test_map)
    p._api_goto_start("C")
    assert _stop(test_map).message == ["goto search stopped"]
    assert _stopped(test_map) == [_event(goto_search="C")]


def test_second_stop_while_still_reported_raises_again(test_map: Harness) -> None:
    _report(test_map)
    _stop(test_map)
    assert _stop(test_map).message == ["run stopped"]
    assert _stopped(test_map) == [_event()] * 2
    _report(test_map, False)
    _assert_nothing_to_stop(test_map)


def test_stop_after_a_stopped_goto_while_still_reported(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_goto_start("C")
    _report(test_map)
    _stop(test_map)
    assert _stop(test_map).message == ["run stopped"]
    assert _stopped(test_map) == [_event(goto="C"), _event()]


def test_every_reporting_owner_must_report_false(test_map: Harness) -> None:
    _report(test_map)
    _report(test_map, owner=OTHER)
    _report(test_map, False)
    assert _stop(test_map).message == ["run stopped"]
    _report(test_map, False, owner=OTHER)
    _assert_nothing_to_stop(test_map)


def test_stop_leaves_the_run_and_the_report_alone(test_map: Harness) -> None:
    assert _report(test_map) is True
    run = test_map.plugin.runs.id
    test_map.events.clear()
    _stop(test_map)
    assert test_map.names() == ["travel_stopped"]
    assert test_map.plugin.runs.id == run
    assert _report(test_map) is False
    _report(test_map, False)
    assert _report(test_map) is True
    assert test_map.plugin.runs.id != run


def test_walk_clear_does_not_count_the_reported_run(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    _report(test_map)
    assert p._api_walk_clear() is True
    assert _stopped(test_map) == [_event(walk="C", game_run=False)]
    assert p._api_walk_clear() is False
    assert len(_stopped(test_map)) == 1


def test_unload_of_the_reporting_plugin_ends_the_run(test_map: Harness) -> None:
    _report(test_map)
    test_map.plugin.api.table["plugins.core.events:event.current.record.get"] = lambda: {
        "plugin_id": GAME
    }
    test_map.plugin._eventcb_plugin_unloaded()
    _assert_nothing_to_stop(test_map)


def test_disconnect_ends_the_run(test_map: Harness) -> None:
    _report(test_map)
    test_map.plugin._eventcb_disconnect()
    _assert_nothing_to_stop(test_map)


def test_report_changed_by_walk_failed_still_counts(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    _report(test_map)
    _listen(test_map, "walk_failed", lambda: _report(test_map, False))
    _stop(test_map)
    assert _stopped(test_map) == [_event(walk="C")]
