"""The travel_stopped event and ``reported`` on walk_failed (#1230)."""

import asyncio
import threading
from typing import Any

import pytest

from bastproxy.plugins.client.mapper.libs._graph import MapGraph
from bastproxy.plugins.client.mapper.plugin import _mapper as mapper_module
from bastproxy.plugins.client.mapper.plugin._mapper import MapperPlugin
from bastproxy.plugins.core.commands import CommandResult
from bastproxy.plugins.core.web.libs._request import RequestTable

from .conftest import Harness

STOPPED_EVENT = "ev_plugins.client.mapper_travel_stopped"


def _stop(h: Harness) -> CommandResult:
    h.args = {}
    result = h.plugin._command_stop()
    assert isinstance(result, CommandResult)
    return result


def _command(h: Harness, name: str, **args: Any) -> CommandResult:
    h.args = args
    result = getattr(h.plugin, f"_command_{name}")()
    assert isinstance(result, CommandResult)
    return result


def _web(h: Harness, name: str, **data: Any) -> dict[str, Any]:
    """Register the mapper's web requests and call one."""
    table = RequestTable()

    def add(owner: str, request: str, handler: Any, *, view_only: bool = False) -> str:
        return table.add(owner, request, handler, view_only=view_only)

    h.plugin.api.table["plugins.core.web:web.request.add"] = add
    MapperPlugin._phook_add_web_requests(h.plugin)
    handler: Any = table.get(f"client.mapper.{name}").handler  # type: ignore[union-attr]
    result: dict[str, Any] = handler(data, {"view_only": False, "connection": "c1"})
    return result


def _stopped(h: Harness) -> list[dict[str, Any]]:
    return [args for name, args in h.events if name == STOPPED_EVENT]


def _args(**targets: str) -> dict[str, Any]:
    """The event arguments expected: every key present, the reason ``stopped``."""
    empty: dict[str, Any] = {"goto": None, "goto_search": None, "walk": None, "walk_search": None}
    return {**empty, "reason": "stopped", "plugins": {}, "game_run": False, **targets}


def _blocking_find(gate: threading.Event) -> Any:
    """Wrap find_path so it waits for ``gate`` in the worker thread."""
    real = mapper_module.find_path

    def blocked(*args: Any, **kwargs: Any) -> Any:
        assert gate.wait(5)
        return real(*args, **kwargs)

    return blocked


async def _finish(h: Harness) -> None:
    await asyncio.wait_for(asyncio.gather(*h.tasks), 10)


def test_stop_after_goto(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_goto_start("C")
    assert _stop(test_map).success is True
    assert _stopped(test_map) == [_args(goto="C")]


def test_stop_after_goto_left_the_first_room(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_goto_start("D")
    p._api_room_current_set("B")
    _stop(test_map)
    assert _stopped(test_map) == [_args(goto="D")]


def test_stop_during_walk_raises_walk_failed_first(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    test_map.events.clear()
    _stop(test_map)
    assert test_map.names() == ["walk_failed", "travel_stopped"]
    assert _stopped(test_map) == [_args(walk="C")]


async def test_stop_during_goto_search(test_map: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate))
    p._api_goto_start("C")
    _stop(test_map)
    gate.set()
    await _finish(test_map)
    assert _stopped(test_map) == [_args(goto_search="C")]
    assert test_map.mud == []


async def test_stop_during_walk_search(test_map: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate))
    p._api_walk_start("C")
    _stop(test_map)
    gate.set()
    await _finish(test_map)
    assert _stopped(test_map) == [_args(walk_search="C")]
    assert test_map.mud == []


async def test_stop_while_resume_of_a_goto_searches(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_goto_start("D")
    await _finish(test_map)
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate))
    _command(test_map, "resume")
    _stop(test_map)
    gate.set()
    await _finish(test_map)
    assert _stopped(test_map) == [_args(goto="D", goto_search="D")]


def test_stop_with_a_goto_and_a_walk(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    p._api_goto_start("D")
    _stop(test_map)
    assert _stopped(test_map) == [_args(goto="D", walk="C")]


@pytest.mark.parametrize(
    ("start", "expected", "lines"),
    [
        ("_api_goto_start", _args(goto="C"), ["goto to C stopped"]),
        ("_api_walk_start", _args(walk="C"), ["walk stopped"]),
    ],
)
def test_web_stop(
    test_map: Harness, start: str, expected: dict[str, Any], lines: list[str]
) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    getattr(p, start)("C")
    result = _web(test_map, "stop")
    assert result == {"ok": True, "data": {"stopped": lines}}
    assert _stopped(test_map) == [expected]


def test_nothing_running_raises_nothing(test_map: Harness) -> None:
    test_map.plugin._api_room_current_set("A")
    assert _stop(test_map).success is False
    assert _web(test_map, "stop")["code"] == "nothing_to_stop"
    assert _stopped(test_map) == []


def test_second_stop_raises_nothing(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_goto_start("C")
    _stop(test_map)
    _stop(test_map)
    assert len(_stopped(test_map)) == 1


def test_stop_after_goto_arrival_raises_nothing(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_goto_start("B")
    p._api_room_current_set("B")
    _stop(test_map)
    assert _stopped(test_map) == []


def test_stop_after_walk_done_raises_nothing(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("B")
    p._api_room_current_set("B")
    assert "walk_done" in test_map.names()
    _stop(test_map)
    assert _stopped(test_map) == []


def test_walk_ending_by_itself_raises_nothing(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("Z")
    test_map.settings["reroute"] = False
    p._api_walk_start("C")
    p._api_room_current_set("E")
    p._api_walk_start("C")
    p._api_walk_refusal_set("blocked")
    reasons = [a["reason"] for n, a in test_map.events if n.endswith("_walk_failed")]
    assert reasons == ["no path", "unexpected room", "blocked exit"]
    assert _stopped(test_map) == []


async def test_disconnect_raises_nothing(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_goto_start("B")
    p._eventcb_disconnect()
    p._api_room_current_set("A")
    p._api_walk_start("C")
    await _finish(test_map)
    p._eventcb_disconnect()
    p._api_room_current_set("A")
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate))
    p._api_goto_start("C")
    p._eventcb_disconnect()
    gate.set()
    await _finish(test_map)
    assert "walk_failed" in test_map.names()
    assert _stopped(test_map) == []


def test_walk_clear_raises_once_with_its_reason(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    test_map.events.clear()
    assert p._api_walk_clear("resting") is True
    assert p._api_walk_clear("resting") is False
    assert test_map.names() == ["walk_failed", "travel_stopped"]
    assert _stopped(test_map) == [{**_args(walk="C"), "reason": "resting"}]


def _listen(h: Harness, callback: Any) -> None:
    """Call ``callback`` inside the raise of travel_stopped, as a registered plugin would."""
    real = h.plugin.api.table["plugins.core.events:event.raise"]

    def raise_event(name: str, event_args: dict[str, Any] | None = None) -> None:
        real(name, event_args)
        if name == STOPPED_EVENT:
            callback()

    h.plugin.api.table["plugins.core.events:event.raise"] = raise_event


def test_walk_clear_from_the_listener_does_nothing(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    results: list[bool] = []
    _listen(test_map, lambda: results.append(p._api_walk_clear()))
    _stop(test_map)
    assert results == [False]
    assert len(_stopped(test_map)) == 1


def test_state_is_cleared_when_raised_and_a_new_goto_survives(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    p._api_goto_start("D")
    seen: list[tuple[Any, str]] = []

    def start_goto() -> None:
        seen.append((p.goto_target, p._api_walk_get()["state"]))
        p._api_goto_start("B")

    _listen(test_map, start_goto)
    _stop(test_map)
    assert seen == [(None, "stopped")]
    assert p.goto_target.target == "B"


def test_stop_without_a_listener_sends_nothing(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    p._api_goto_start("D")
    test_map.mud.clear()
    assert _stop(test_map).message == ["walk stopped", "goto to D stopped"]
    assert test_map.mud == []


def _failure(h: Harness) -> tuple[str, bool]:
    args = h.event("walk_failed")
    return args["reason"], args["reported"]


def test_walkto_and_next_with_no_path_are_reported(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    _command(test_map, "walkto", uid="Z", noportals=False)
    assert _failure(test_map) == ("no path", True)
    assert p._api_walk_get()["state"] == "idle"
    p.last_find = ["Z"]
    test_map.events.clear()
    _command(test_map, "next", index=None, noportals=False)
    assert _failure(test_map) == ("no path", True)
    assert p._api_walk_get()["state"] == "idle"


def test_web_walkto_with_no_path_is_reported(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_room_add({"uid": "Z", "name": "Room Z", "area": "test"})
    _web(test_map, "walkto", uid="Z")
    assert _failure(test_map) == ("no path", True)


def test_api_walk_failures_are_not_reported(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("Z")
    assert _failure(test_map) == ("no path", False)
    p._api_walk_start("C")
    p._api_walk_clear()
    assert _failure(test_map) == ("stopped", False)
    test_map.settings["reroute"] = False
    p._api_walk_start("C")
    p._api_room_current_set("E")
    assert _failure(test_map) == ("unexpected room", False)


def test_failed_resume_leaves_the_walk_stopped(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    p._api_walk_clear()
    p.graph = MapGraph()
    _command(test_map, "resume")
    assert _failure(test_map) == ("no path", True)
    assert p._api_walk_get()["state"] == "stopped"
