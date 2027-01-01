"""Movements a game plugin makes itself, and what stop does with them (#1231)."""

import asyncio
import logging
import threading
from typing import Any

import pytest

from bastproxy.plugins.client.mapper.plugin import _mapper as mapper_module
from bastproxy.plugins.client.mapper.plugin._mapper import MapperPlugin
from bastproxy.plugins.core.commands import CommandResult
from bastproxy.plugins.core.web.libs._request import RequestTable

from .conftest import Harness

GAME = "plugins.test.game"
OTHER = "plugins.test.other"
LABEL = "speedwalk to Example Town"
OTHER_LABEL = "patrol of Example Wall"


def _command(h: Harness, name: str, **args: Any) -> CommandResult:
    h.args = args
    result = getattr(h.plugin, f"_command_{name}")()
    assert isinstance(result, CommandResult)
    return result


def _stop(h: Harness) -> CommandResult:
    return _command(h, "stop")


def _web_stop(h: Harness) -> dict[str, Any]:
    table = RequestTable()

    def add(owner: str, request: str, handler: Any, *, view_only: bool = False) -> str:
        return table.add(owner, request, handler, view_only=view_only)

    h.plugin.api.table["plugins.core.web:web.request.add"] = add
    MapperPlugin._phook_add_web_requests(h.plugin)
    handler: Any = table.get("client.mapper.stop").handler  # type: ignore[union-attr]
    result: dict[str, Any] = handler({}, {"view_only": False, "connection": "c1"})
    return result


def _set(h: Harness, label: Any = LABEL, owner: str = GAME) -> bool:
    result: bool = h.plugin._api_travel_set(owner, label)
    return result


def _clear(h: Harness, owner: str = GAME) -> bool:
    result: bool = h.plugin._api_travel_clear(owner)
    return result


def _stopped(h: Harness) -> list[dict[str, Any]]:
    return [args for name, args in h.events if name.endswith("_travel_stopped")]


def _args(plugins: dict[str, str] | None = None, **targets: str) -> dict[str, Any]:
    """The event arguments expected: every key present, the reason ``stopped``."""
    empty: dict[str, Any] = {"goto": None, "goto_search": None, "walk": None, "walk_search": None}
    return {**empty, "reason": "stopped", "plugins": plugins or {}, "game_run": False, **targets}


def _listen(h: Harness, event: str, callback: Any) -> None:
    """Call ``callback`` inside the raise of an event, as a registered plugin would."""
    real = h.plugin.api.table["plugins.core.events:event.raise"]

    def raise_event(name: str, event_args: dict[str, Any] | None = None) -> None:
        real(name, event_args)
        if name.endswith(f"_{event}"):
            callback()

    h.plugin.api.table["plugins.core.events:event.raise"] = raise_event


def _unload(h: Harness, owner: str) -> None:
    h.plugin.api.table["plugins.core.events:event.current.record.get"] = lambda: {
        "plugin_id": owner
    }
    h.plugin._eventcb_plugin_unloaded()


def test_stop_ends_a_plugin_movement(test_map: Harness) -> None:
    assert _set(test_map) is True
    result = _stop(test_map)
    assert result.success is True
    assert result.message == [f"{LABEL} stopped"]
    assert _stopped(test_map) == [_args({GAME: LABEL})]
    assert test_map.mud == []


def test_web_stop_ends_a_plugin_movement(test_map: Harness) -> None:
    _set(test_map)
    assert _web_stop(test_map) == {"ok": True, "data": {"stopped": [f"{LABEL} stopped"]}}
    assert _stopped(test_map) == [_args({GAME: LABEL})]


def test_colour_codes_are_escaped_in_the_typed_reply_only(test_map: Harness) -> None:
    label = "speedwalk to Foo@RBar"
    _set(test_map, label)
    assert _stop(test_map).message == ["speedwalk to Foo@@RBar stopped"]
    _set(test_map, label)
    assert _web_stop(test_map)["data"] == {"stopped": [f"{label} stopped"]}
    assert _stopped(test_map) == [_args({GAME: label})] * 2


def test_second_stop_has_nothing_to_stop(test_map: Harness) -> None:
    _set(test_map)
    _stop(test_map)
    assert _stop(test_map).message == ["there is nothing to stop"]
    assert _web_stop(test_map)["code"] == "nothing_to_stop"
    assert len(_stopped(test_map)) == 1


def test_cleared_movement_is_not_stopped(test_map: Harness) -> None:
    _set(test_map)
    assert _clear(test_map) is True
    assert _stop(test_map).success is False
    assert _stopped(test_map) == []


def test_late_or_unknown_clear_is_false(test_map: Harness) -> None:
    _set(test_map)
    assert _clear(test_map, OTHER) is False
    _stop(test_map)
    assert _clear(test_map) is False


def test_repeated_set_replaces_the_label_and_keeps_the_place(test_map: Harness) -> None:
    _set(test_map)
    _set(test_map, OTHER_LABEL, OTHER)
    assert _set(test_map, "route to Example Keep") is True
    assert _stop(test_map).message == ["route to Example Keep stopped", f"{OTHER_LABEL} stopped"]
    assert _stopped(test_map) == [_args({GAME: "route to Example Keep", OTHER: OTHER_LABEL})]


def test_clearing_one_owner_leaves_the_other(test_map: Harness) -> None:
    _set(test_map)
    _set(test_map, OTHER_LABEL, OTHER)
    _clear(test_map)
    assert _stop(test_map).message == [f"{OTHER_LABEL} stopped"]
    assert _stopped(test_map) == [_args({OTHER: OTHER_LABEL})]


def test_label_of_200_characters_is_accepted(test_map: Harness) -> None:
    assert _set(test_map, "x" * 200) is True


@pytest.mark.parametrize("label", ["", None, 5, "x" * 201, "two\nlines", "\x1b[31mred"])
def test_bad_label_is_refused_and_keeps_the_earlier_one(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch, label: Any
) -> None:
    warnings: list[int] = []
    monkeypatch.setattr(
        mapper_module, "log_to", lambda _to, level, *_a, **_k: warnings.append(level)
    )
    _set(test_map)
    assert _set(test_map, label) is False
    assert warnings == [logging.WARNING]
    assert _stop(test_map).message == [f"{LABEL} stopped"]


def test_goto_and_plugin_movement(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_goto_start("C")
    _set(test_map)
    assert _stop(test_map).message == ["goto to C stopped", f"{LABEL} stopped"]
    assert _stopped(test_map) == [_args({GAME: LABEL}, goto="C")]


def test_walk_and_plugin_movement(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    _set(test_map)
    test_map.events.clear()
    assert _stop(test_map).message == ["walk stopped", f"{LABEL} stopped"]
    assert test_map.names() == ["walk_failed", "travel_stopped"]
    assert _stopped(test_map) == [_args({GAME: LABEL}, walk="C")]


async def test_goto_search_and_plugin_movement(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    gate = threading.Event()
    real = mapper_module.find_path

    def blocked(*args: Any, **kwargs: Any) -> Any:
        assert gate.wait(5)
        return real(*args, **kwargs)

    monkeypatch.setattr(mapper_module, "find_path", blocked)
    p._api_goto_start("C")
    _set(test_map)
    assert _stop(test_map).message == ["goto search stopped", f"{LABEL} stopped"]
    gate.set()
    await asyncio.wait_for(asyncio.gather(*test_map.tasks), 10)
    assert _stopped(test_map) == [_args({GAME: LABEL}, goto_search="C")]
    assert test_map.mud == []


def _goto_arrives(h: Harness) -> None:
    h.plugin._api_goto_start("B")
    h.plugin._api_room_current_set("B")


def _goto_without_a_path(h: Harness) -> None:
    h.plugin._api_goto_start("Z")


def _walk_done(h: Harness) -> None:
    h.plugin._api_walk_start("B")
    h.plugin._api_room_current_set("B")
    assert "walk_done" in h.names()


def _resume_of_a_walk(h: Harness) -> None:
    h.plugin._api_walk_start("B")
    h.plugin._api_walk_clear()
    assert _command(h, "resume").success is True
    h.plugin._api_room_current_set("B")


@pytest.mark.parametrize(
    "travel", [_goto_arrives, _goto_without_a_path, _walk_done, _resume_of_a_walk]
)
def test_record_survives_a_goto_or_walk(test_map: Harness, travel: Any) -> None:
    test_map.plugin._api_room_current_set("A")
    _set(test_map)
    travel(test_map)
    test_map.events.clear()
    assert _stop(test_map).message == [f"{LABEL} stopped"]
    assert _stopped(test_map) == [_args({GAME: LABEL})]


def test_walk_clear_with_only_a_plugin_movement(test_map: Harness) -> None:
    _set(test_map)
    assert test_map.plugin._api_walk_clear() is False
    assert _stopped(test_map) == []
    assert _stop(test_map).message == [f"{LABEL} stopped"]


def test_walk_clear_with_a_walk_keeps_the_movement(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    _set(test_map)
    assert p._api_walk_clear() is True
    assert _stopped(test_map) == [_args(walk="C")]
    assert _stop(test_map).message == [f"{LABEL} stopped"]


def test_clear_from_walk_failed_during_stop_is_still_reported(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    _set(test_map)
    results: list[bool] = []
    _listen(test_map, "walk_failed", lambda: results.append(_clear(test_map)))
    assert _stop(test_map).message == ["walk stopped", f"{LABEL} stopped"]
    assert results == [False]
    assert _stopped(test_map) == [_args({GAME: LABEL}, walk="C")]


def test_handler_of_travel_stopped_may_set_a_new_movement(test_map: Harness) -> None:
    _set(test_map)
    results: list[bool] = []

    def handle() -> None:
        if not results:
            results.append(_clear(test_map))
            _set(test_map, OTHER_LABEL)

    _listen(test_map, "travel_stopped", handle)
    assert _stop(test_map).message == [f"{LABEL} stopped"]
    assert results == [False]
    assert _stop(test_map).message == [f"{OTHER_LABEL} stopped"]


def test_unload_of_the_owner_drops_its_movement(test_map: Harness) -> None:
    _set(test_map)
    _set(test_map, OTHER_LABEL, OTHER)
    _unload(test_map, GAME)
    assert _stopped(test_map) == []
    assert _stop(test_map).message == [f"{OTHER_LABEL} stopped"]


def test_disconnect_drops_every_movement(test_map: Harness) -> None:
    _set(test_map)
    _set(test_map, OTHER_LABEL, OTHER)
    test_map.plugin._eventcb_disconnect()
    assert _stop(test_map).success is False
    assert _stopped(test_map) == []


class Raised:
    """What the mapper raised for the ``run`` provider, with a game sending paths itself."""

    def __init__(self, h: Harness) -> None:
        self.h = h
        self.raised: list[str] = []
        p = h.plugin

        def changed(_owner: str, name: str) -> bool:
            self.raised.append(name)
            return True

        p.api.table["plugins.core.web:web.provider.changed.raise"] = changed
        p.web_providers = {"run"}
        p._api_movement_register("g", lambda steps: ["run " + "".join(s["dir"] for s in steps)])
        p.current_room = "A"

    def running(self, running: bool) -> bool:
        result: bool = self.h.plugin._api_character_running_set(GAME, running)
        return result


def test_movement_apis_and_stop_raise_no_run(test_map: Harness) -> None:
    runs = Raised(test_map)
    assert runs.running(True) is True
    before = test_map.plugin._provider_run()
    runs.raised.clear()
    _set(test_map)
    _clear(test_map)
    _set(test_map)
    _stop(test_map)
    assert runs.raised == []
    assert test_map.plugin._provider_run() == before


def test_run_after_the_stop_counts(test_map: Harness) -> None:
    runs = Raised(test_map)
    _set(test_map)
    assert runs.running(True) is True
    _stop(test_map)
    runs.raised.clear()
    runs.running(False)
    assert runs.running(True) is True
    assert runs.raised == ["run"]


def test_stop_ends_the_wait_for_a_goto_end(test_map: Harness) -> None:
    runs = Raised(test_map)
    p = test_map.plugin
    p._api_goto_end_register(OTHER)
    _command(test_map, "goto", uid="C", noportals=False)
    walk_id = p._walk_id
    _set(test_map)
    runs.running(True)
    _stop(test_map)
    runs.running(False)
    runs.raised.clear()
    assert p._api_goto_end_set(OTHER, walk_id) is False
    assert runs.running(True) is True
    assert runs.raised == ["run"]
