"""Tests for the mapper plugin: APIs, change detection and walking."""

import asyncio
import itertools
import logging
import threading
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from bastproxy.libs.plugins import imputils
from bastproxy.plugins.client.mapper.libs._graph import Exit, MapGraph
from bastproxy.plugins.client.mapper.libs._schema import DB_NAME, DB_VERSION, TABLES
from bastproxy.plugins.client.mapper.libs._walk import MAX_REROUTES, GotoTarget
from bastproxy.plugins.client.mapper.plugin import _mapper as mapper_module
from bastproxy.plugins.client.mapper.plugin._mapper import EVENTS, MapperPlugin

from .conftest import OWNER, FakeApi, Harness, build_grid, build_map, grid_factory, grid_provider


def test_path_get_shape_and_cost(test_map: Harness) -> None:
    """path.get returns the documented dict."""
    p = test_map.plugin
    path = p._api_path_get("A", "C")
    assert path is not None
    assert set(path) == {"start", "target", "cost", "steps"}
    assert (path["start"], path["target"], path["cost"]) == ("A", "C", 2)
    assert set(path["steps"][0]) == {"fromuid", "touid", "dir", "cost", "requirement"}
    assert p._api_path_get("A", "A") == {"start": "A", "target": "A", "cost": 0, "steps": []}
    assert p._api_path_get("A", "nowhere") is None


def test_requirement_callback(test_map: Harness) -> None:
    """The callback gets the decoded requirement and the exit, once per requirement."""
    p = test_map.plugin
    assert p._api_path_get("A", "E")["cost"] == 4  # no callback: allowed
    calls: list[Any] = []

    def block(requirement: Any, exit_: dict[str, Any]) -> bool:
        calls.append((requirement, exit_["dir"]))
        return False

    p._api_requirement_register("game", block)
    assert p._api_path_get("A", "E")["cost"] == 10
    assert calls == [({"level": 50}, "e")]
    p._api_requirement_register("game", lambda r, e: True)
    assert p._api_path_get("A", "E")["cost"] == 4
    p._api_requirement_unregister("game")
    assert p._active(p.requirement_callbacks) is None


def test_requirement_callback_raising_blocks(test_map: Harness) -> None:
    """A callback that raises counts as blocked."""
    p = test_map.plugin

    def boom(requirement: Any, exit_: dict[str, Any]) -> bool:
        raise RuntimeError("x")

    p._api_requirement_register("game", boom)
    assert p._api_path_get("A", "E")["cost"] == 10


def test_max_depth_setting_and_argument(test_map: Harness) -> None:
    """max_depth defaults to the setting."""
    p = test_map.plugin
    test_map.settings["maxdepth"] = 3
    assert p._api_path_get("A", "E")["cost"] == 10
    assert p._api_path_get("A", "E", 5)["cost"] == 4
    assert p._api_path_get("A", "C", 0) is None


def test_graph_matches_database(test_map: Harness) -> None:
    """After writes, the in-memory graph equals one loaded from the database."""
    p = test_map.plugin
    p._api_exit_remove("A", "s")
    p._api_room_remove("F")
    p._api_exit_add("C", "e", "D", 2)
    fresh = p.store.load_graph()
    assert isinstance(fresh, MapGraph)
    assert fresh.snapshot() == p.graph.snapshot()


def test_room_api(test_map: Harness) -> None:
    """room.get includes exits and note; list, unexplored and remove work."""
    p = test_map.plugin
    assert p._api_room_note_set("A", "hello") is True
    assert p._api_room_note_set("zz", "x") is False
    room = p._api_room_get("A")
    assert room["note"] == "hello"
    assert {e["dir"] for e in room["exits"]} == {"n", "enter portal", "s"}
    assert [r["uid"] for r in p._api_room_list(name="room b")] == ["B"]
    assert [r["uid"] for r in p._api_room_list(flag="noportal")] == ["B"]
    assert [r["uid"] for r in p._api_room_list.__call__(area="test", limit=2)] == ["A", "B"]
    assert [r["uid"] for r in p._api_room_list_unexplored()] == ["E", "F"]
    assert p._api_room_note_get("A") == "hello"
    assert p._api_room_note_remove("A") is True
    assert p._api_room_remove("B") is True
    assert p._api_room_get("B") is None
    assert [e["dir"] for e in p._api_exit_list("A")] == ["enter portal", "s"]
    assert p._api_exit_list("*")[0]["dir"] == "portal f"


def test_area_api(harness: Harness) -> None:
    """Areas add, get, list and remove with their rooms."""
    p = harness.plugin
    assert p._api_area_add("", "x") is False
    assert p._api_area_add("a", "Area A", ["f"], {"k": 1}) is True
    assert p._api_area_get("a")["name"] == "Area A"
    assert [a["uid"] for a in p._api_area_list()] == ["a"]
    p._api_room_add({"uid": "1", "area": "a", "exits": {"n": "2"}})
    p._api_room_add({"uid": "2", "area": "a"})
    p._api_room_add({"uid": "3", "area": "b"})
    p._api_room_note_set("1", "n")
    assert p._api_area_remove("a") == 2
    assert p._api_area_get("a") is None
    assert p._api_room_get("1") is None
    assert p.graph.exits_from("1") == []
    assert p._api_room_get("3") is not None


def test_bad_input_rejected(harness: Harness) -> None:
    """A room without a uid and a bad exit are not stored."""
    p = harness.plugin
    assert p._api_room_add({"name": "x"}) is False
    assert p._api_exit_add("", "n") is False
    assert p._api_exit_add("1", "n", requirement=object()) is False
    assert p._api_exit_add("1", "n", cost=-1) is False
    assert harness.events == []


def test_change_detection(test_map: Harness) -> None:
    """room.add raises room_changed, and room_mismatch only on a contradiction."""
    p = test_map.plugin
    p._api_room_add({"uid": "N", "area": "test"})
    assert test_map.names() == ["room_changed"]
    assert test_map.event("room_changed") == {"uid": "N", "new": True}
    test_map.events.clear()
    p._api_room_add({"uid": "N", "area": "test"})
    assert test_map.names() == ["room_changed"]
    assert test_map.event("room_changed")["new"] is False
    test_map.events.clear()
    p._api_room_add({"uid": "A", "area": "other"})
    assert test_map.event("room_mismatch")["differences"] == {"area": ("test", "other")}
    test_map.events.clear()
    p._api_room_add({"uid": "A", "area": "other", "exits": {"n": "C", "x": "D", "s": "E"}})
    diffs = test_map.event("room_mismatch")["differences"]["exits"]
    assert diffs == {"n": ("B", "C"), "x": (None, "D")}


def test_unexplored_update_is_not_a_mismatch(test_map: Harness) -> None:
    """An update with -1 keeps the known touid; stored exits missing from it are kept."""
    p = test_map.plugin
    p._api_room_add(
        {"uid": "A", "area": "test", "exits": {"n": "-1", "s": "E", "enter portal": "C"}}
    )
    assert "room_mismatch" not in test_map.names()
    exits = {e["dir"]: e["touid"] for e in p._api_exit_list("A")}
    assert exits == {"n": "B", "s": "E", "enter portal": "C"}


def test_walk_to_target(test_map: Harness) -> None:
    """A walk sends one step, then the next on arrival, then finishes."""
    p = test_map.plugin
    p._api_room_current_set("A")
    test_map.events.clear()
    assert p._api_walk_start("C") is True
    assert test_map.mud == ["n"]
    assert test_map.names() == ["walk_started", "walk_step"]
    p._api_room_current_set("A")  # a re-sent room is ignored
    assert test_map.mud == ["n"]
    p._api_room_current_set("B")
    assert test_map.mud == ["n", "n"]
    assert p._api_walk_get()["state"] == "walking"
    p._api_room_current_set("C")
    assert test_map.mud == ["n", "n"]
    assert test_map.names().count("walk_done") == 1
    assert p._api_walk_get()["state"] == "idle"
    assert test_map.event("walk_done") == {"target": "C"}


def test_walk_never_starts_on_its_own(test_map: Harness) -> None:
    """Arrivals while idle or stopped send nothing and raise no walk events."""
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_room_current_set("B")
    assert test_map.mud == []
    assert test_map.names() == ["room_arrived", "room_arrived"]
    p._api_walk_start("C")
    p._api_walk_clear()
    test_map.mud.clear()
    test_map.events.clear()
    p._api_room_current_set("C")
    assert test_map.mud == []
    assert not [n for n in test_map.names() if n.startswith("walk")]


def test_path_get_portals_and_recalls(test_map: Harness) -> None:
    """path.get can leave out the exits from ``*`` and ``**`` (#798)."""
    p = test_map.plugin
    assert p._api_path_get("A", "F", portals=False) is None
    default = p._api_path_get("A", "F")
    assert default is not None
    assert [s["dir"] for s in default["steps"]] == ["portal f"]
    assert p._api_path_get("E", "A", recalls=False) is None
    assert p._api_path_get("E", "A", portals=False) is not None


def test_walk_start_without_portals_or_recalls(test_map: Harness) -> None:
    """walk.start with the options off fails where only a portal or recall leads (#798)."""
    p = test_map.plugin
    p._api_room_current_set("A")
    assert p._api_walk_start("F", portals=False) is True
    assert test_map.event("walk_failed")["reason"] == "no path"
    assert test_map.mud == []
    p._api_room_current_set("E")
    assert p._api_walk_start("A", recalls=False) is True
    assert test_map.event("walk_failed")["reason"] == "no path"
    assert test_map.mud == []
    assert p._api_walk_start("A") is True
    assert test_map.mud == ["recall"]


def test_walk_start_failures(test_map: Harness) -> None:
    """No current room or no path returns False and raises walk_failed."""
    p = test_map.plugin
    assert p._api_walk_start("C") is False
    assert test_map.event("walk_failed")["reason"] == "current room unknown"
    p._api_room_current_set("A")
    assert p._api_walk_start("nowhere") is True
    assert test_map.event("walk_failed")["reason"] == "no path"
    assert test_map.mud == []


def test_walk_start_at_target(test_map: Harness) -> None:
    """Starting at the target finishes at once."""
    p = test_map.plugin
    p._api_room_current_set("A")
    assert p._api_walk_start("A") is True
    assert test_map.mud == []
    assert test_map.event("walk_done") == {"target": "A"}
    assert p._api_walk_get()["state"] == "idle"


def test_unexpected_room_reroutes(test_map: Harness) -> None:
    """An unexpected room re-paths and continues."""
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    test_map.mud.clear()
    p._api_room_current_set("D")  # somewhere else
    assert p._api_walk_get()["reroutes"] == 1
    assert test_map.mud == ["recall"]  # D to C goes back through recall
    assert p._api_walk_get()["state"] == "walking"
    assert "walk_failed" not in test_map.names()


def test_unexpected_room_reroute_sends_step(test_map: Harness) -> None:
    """With a path from the new room, the walk goes on from there."""
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("D")
    test_map.mud.clear()
    p._api_room_current_set("C")
    assert test_map.mud == ["e"]
    assert p._api_walk_get()["reroutes"] == 1
    p._api_room_current_set("D")
    assert p._api_walk_get()["state"] == "idle"


def test_reroute_off_and_cap(test_map: Harness) -> None:
    """With reroute off, or after MAX_REROUTES, the walk stops."""
    p = test_map.plugin
    test_map.settings["reroute"] = False
    p._api_room_current_set("A")
    p._api_walk_start("D")
    p._api_room_current_set("C")
    assert p._api_walk_get()["state"] == "stopped"
    test_map.settings["reroute"] = True
    p._api_walk_restart()
    p.walk.reroutes = MAX_REROUTES
    p._api_room_current_set("B")
    assert p._api_walk_get()["state"] == "stopped"
    assert test_map.event("walk_failed")["reason"] == "unexpected room"


def test_restart_and_clear(test_map: Harness) -> None:
    """clear keeps the target, restart re-paths from here; both report state."""
    p = test_map.plugin
    assert p._api_walk_restart() is False
    assert p._api_walk_clear() is False
    p._api_room_current_set("A")
    p._api_walk_start("C")
    assert p._api_walk_clear() is True
    assert test_map.event("walk_failed")["reason"] == "stopped"
    assert p._api_walk_get()["target"] == "C"
    p._api_room_current_set("B")
    test_map.mud.clear()
    assert p._api_walk_restart() is True
    assert test_map.mud == ["n"]
    p._api_room_current_set("C")
    assert p._api_walk_get()["state"] == "idle"


def test_restart_at_target_finishes(test_map: Harness) -> None:
    """Restarting when already at the target finishes at once."""
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    p._api_walk_clear()
    p.current_room = "C"
    assert p._api_walk_restart() is True
    assert test_map.event("walk_done") == {"target": "C"}


def test_disconnect_stops_walk(test_map: Harness) -> None:
    """The MUD disconnect event stops an active walk."""
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    p._eventcb_disconnect()
    assert p._api_walk_get()["state"] == "stopped"
    assert test_map.event("walk_failed")["reason"] == "disconnected"


def test_movement_callback(test_map: Harness) -> None:
    """A movement callback is used per step; a bad one falls back to the directions."""
    p = test_map.plugin
    seen: list[list[str]] = []

    def move(steps: list[dict[str, Any]]) -> list[str]:
        seen.append([s["dir"] for s in steps])
        return ["run " + "".join(s["dir"] for s in steps)]

    p._api_movement_register("game", move)
    p._api_room_current_set("A")
    p._api_walk_start("C")
    p._api_room_current_set("B")
    assert seen == [["n"], ["n"]]
    assert test_map.mud == ["run n", "run n"]
    test_map.mud.clear()
    p._api_movement_register("game", lambda steps: 1 / 0)
    assert p._send_steps(p._find("A", "C").steps) == ["n", "n"]
    assert test_map.mud == ["n", "n"]
    p._api_movement_register("game", lambda steps: "no")
    assert p._send_steps(p._find("A", "C").steps) == ["n", "n"]


def test_callbacks_dropped_on_unregister_and_unload(test_map: Harness) -> None:
    """Unregistering or unloading the owner drops its callbacks."""
    p = test_map.plugin
    p._api_movement_register("one", lambda s: ["x"])
    p._api_movement_register("two", lambda s: ["y"])
    assert list(p.movement_callbacks) == ["one", "two"]
    p._api_movement_unregister("two")
    assert list(p.movement_callbacks) == ["one"]
    p._api_requirement_register("one", lambda r, e: True)
    record = {"plugin_id": "one"}
    p.api.table["plugins.core.events:event.current.record.get"] = lambda: record
    p._eventcb_plugin_unloaded()
    assert p.movement_callbacks == {}
    assert p.requirement_callbacks == {}


def test_room_note_shown_on_arrival(test_map: Harness) -> None:
    """A note is shown on arrival when shownotes is on."""
    p = test_map.plugin
    p._api_room_note_set("B", "careful")
    p._api_room_current_set("B")
    assert test_map.client == [["Note: careful"]]
    test_map.settings["shownotes"] = False
    p._api_room_current_set("B")
    assert len(test_map.client) == 1


def test_arrival_event_and_current(test_map: Harness) -> None:
    """room.current.set records the room and raises room_arrived with the previous one."""
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_room_current_set("B")
    assert test_map.event("room_arrived") == {"uid": "B", "previous": "A"}
    assert p._api_room_current_get() == "B"


def _record(into: list[Any], item: Any, result: Any) -> Any:
    """Record a call and return its result."""
    into.append(item)
    return result


def test_after_load_creates_database(tmp_path: Path) -> None:
    """after_load asks sqldb for the map database with no directory and adds events and settings."""
    p: Any = object.__new__(MapperPlugin)
    p.plugin_id = OWNER
    db = MagicMock()
    db.select.return_value = []
    created: list[Any] = []
    added: list[str] = []
    p.api = FakeApi(
        {
            "plugins.core.sqldb:database.add": lambda *a, **k: _record(created, (a, k), db),
            "plugins.core.events:event.add": lambda name, *a, **k: added.append(name),
            "plugins.core.settings:setting.add": lambda pid, name, *a, **k: added.append(name),
        }
    )
    p._phook_initialize()
    assert created == [((OWNER, DB_NAME, TABLES), {"version": DB_VERSION})]
    assert len(TABLES) == 5
    assert len(added) == len(EVENTS) + 6
    assert {"maxdepth", "shownotes", "reroute", "find_limit"} <= set(added)
    assert p.store.db is db


def test_find_limit_setting_is_added() -> None:
    """after_load adds find_limit, default 50, 0 allowed, negatives and bools refused (#800)."""
    p: Any = object.__new__(MapperPlugin)
    p.plugin_id = OWNER
    db = MagicMock()
    db.select.return_value = []
    kwargs: dict[str, dict[str, Any]] = {}
    defaults: dict[str, Any] = {}

    def add_setting(_pid: str, name: str, default: Any, *_a: Any, **k: Any) -> None:
        kwargs[name] = k
        defaults[name] = default

    p.api = FakeApi(
        {
            "plugins.core.sqldb:database.add": lambda *a, **k: db,
            "plugins.core.events:event.add": lambda *a, **k: None,
            "plugins.core.settings:setting.add": add_setting,
        }
    )
    p._phook_initialize()
    assert defaults["find_limit"] == 50
    validator = kwargs["find_limit"]["validator"]
    assert validator(0) == ""
    assert validator(-1) != ""
    assert validator(True) != ""


def test_loading_sends_nothing(test_map: Harness) -> None:
    """Building the map sends nothing to the MUD."""
    assert test_map.mud == []
    assert test_map.plugin.walk.state == "idle"


def test_plugin_is_discovered() -> None:
    """Discovery finds the plugin under the plugins.client package."""
    plugins_dir = Path(__file__).resolve().parents[4] / "src" / "bastproxy" / "plugins"
    result = imputils.find_packages_and_plugins(plugins_dir, "bastproxy.plugins.")
    ids = [item["plugin_id"] for item in result.plugins]
    assert "bastproxy.plugins.client.mapper" in ids
    assert not result.errors


def test_build_map_helper_is_idempotent(harness: Harness) -> None:
    """Building the map twice leaves the same graph."""
    build_map(harness.plugin)
    first = harness.plugin.graph.snapshot()
    build_map(harness.plugin)
    assert harness.plugin.graph.snapshot() == first
    assert mapper_module.EVENT_PREFIX == "ev_plugins.client.mapper_"


@pytest.mark.parametrize("name", list(EVENTS))
def test_events_have_descriptions(name: str) -> None:
    """Every event has a description and argument descriptions."""
    description, args = EVENTS[name]
    assert description
    assert args


# searches in a worker thread
def _blocking_find(gate: threading.Event, seen: list[int]) -> Any:
    """Wrap find_path so it waits for ``gate`` in the worker thread."""
    real = mapper_module.find_path

    def blocked(*args: Any, **kwargs: Any) -> Any:
        seen.append(threading.get_ident())
        assert gate.wait(5)
        return real(*args, **kwargs)

    return blocked


async def _finish(h: Harness) -> None:
    await asyncio.wait_for(asyncio.gather(*h.tasks), 10)


async def test_search_does_not_block_loop(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loop keeps running while a walk search waits in its worker."""
    p = test_map.plugin
    p._api_room_current_set("A")
    gate = threading.Event()
    seen: list[int] = []
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate, seen))
    assert p._api_walk_start("C") is True
    assert p._api_walk_get()["state"] == "searching"
    ran: list[bool] = []

    async def other() -> None:
        ran.append(True)
        gate.set()

    await asyncio.wait_for(other(), 5)
    await _finish(test_map)
    assert ran == [True]
    assert seen
    assert seen[0] != threading.get_ident()
    assert "walk_started" in test_map.names()
    assert test_map.mud == ["n"]


async def test_graph_changes_during_search(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Writes while the search waits do not change its result or the database match."""
    p = test_map.plugin
    p._api_room_current_set("A")
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate, []))
    p._api_walk_start("C")
    p._api_exit_remove("A", "n")
    p._api_room_remove("B")
    p._api_exit_add("A", "x", "F")
    gate.set()
    await _finish(test_map)
    steps = test_map.event("walk_started")["steps"]
    assert [s["dir"] for s in steps] == ["n", "n"]
    assert p.graph.snapshot() == p.store.load_graph().snapshot()


async def test_requirement_callback_on_loop(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The callback runs on the loop thread once per requirement in the map."""
    p = test_map.plugin
    p._api_exit_add("A", "up", "F", 1, {"level": 99})
    threads: list[int] = []
    asked: list[Any] = []

    def callback(requirement: Any, _exit: dict[str, Any]) -> bool:
        threads.append(threading.get_ident())
        asked.append(requirement)
        return False

    p._api_requirement_register("t", callback)
    p._api_room_current_set("A")
    p._api_walk_start("C")
    await _finish(test_map)
    assert set(threads) == {threading.get_ident()}
    assert sorted(asked, key=str) == [{"level": 50}, {"level": 99}]


async def test_raising_callback_blocks_in_thread_search(test_map: Harness) -> None:
    """A callback that raises blocks the exit for a threaded search."""
    p = test_map.plugin

    def broken(_r: Any, _e: dict[str, Any]) -> bool:
        raise RuntimeError("boom")

    p._api_requirement_register("t", broken)
    p._api_room_current_set("D")
    p._api_walk_start("E")
    await _finish(test_map)
    steps = test_map.event("walk_started")["steps"]
    assert [s["dir"] for s in steps] == ["recall", "s"]


async def test_clear_during_search_drops_result(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """walk.clear stops the search; restart gives one walk_started."""
    p = test_map.plugin
    p._api_room_current_set("A")
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate, []))
    p._api_walk_start("C")
    assert p._api_walk_clear("stopped") is True
    assert p._api_walk_get()["state"] == "stopped"
    gate.set()
    await _finish(test_map)
    assert "walk_started" not in test_map.names()
    p._api_walk_start("C")
    await _finish(test_map)
    assert test_map.names().count("walk_started") == 1


async def test_superseded_start_gives_one_walk_started(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """clear then restart before the first search ends leaves a single walk_started."""
    p = test_map.plugin
    p._api_room_current_set("A")
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate, []))
    p._api_walk_start("C")
    p._api_walk_clear("stopped")
    assert p._api_walk_restart() is True
    gate.set()
    await _finish(test_map)
    assert test_map.names().count("walk_started") == 1


async def test_moved_during_search(test_map: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A move while searching fails the walk, which can be resumed."""
    p = test_map.plugin
    p._api_room_current_set("A")
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate, []))
    p._api_walk_start("C")
    p._api_room_current_set("B")
    gate.set()
    await _finish(test_map)
    assert test_map.event("walk_failed")["reason"] == "moved during search"
    assert p._api_walk_get()["state"] == "stopped"
    monkeypatch.undo()
    assert p._api_walk_restart() is True
    await _finish(test_map)
    assert p._api_walk_get()["state"] == "walking"


async def test_reroute_while_searching(test_map: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second arrival during a reroute search is ignored."""
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    await _finish(test_map)
    test_map.tasks.clear()
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate, []))
    p._api_room_current_set("D")
    assert p._api_walk_get()["state"] == "searching"
    p._api_room_current_set("D")
    gate.set()
    await _finish(test_map)
    assert p.walk.reroutes == 1
    assert p._api_walk_get()["state"] == "walking"


async def test_search_error_fails_walk(test_map: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A worker that raises is logged and fails the walk instead of hanging."""
    p = test_map.plugin
    p._api_room_current_set("A")

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(mapper_module, "find_path", boom)
    p._api_walk_start("C")
    await _finish(test_map)
    assert test_map.event("walk_failed")["reason"] == "search failed"
    assert p._api_walk_get()["state"] == "stopped"


async def test_unload_during_search(test_map: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A search that ends after unload does nothing."""
    p = test_map.plugin
    p._api_room_current_set("A")
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate, []))
    p._api_walk_start("C")
    p._phook_mapper_uninitialize()
    gate.set()
    await _finish(test_map)
    assert "walk_started" not in test_map.names()


def test_room_add_keeps_exit_lock(test_map: Harness) -> None:
    """Recapturing a room keeps an exit's cost and requirement, in the db and graph (#762)."""
    p = test_map.plugin
    p._api_exit_add("A", "n", "B", 3, {"level": 100})
    p._api_room_add({"uid": "A", "name": "Room A", "area": "test", "exits": {"n": "B", "w": "-1"}})
    assert p.store.get_exit("A", "n") == Exit("A", "n", "B", 3, {"level": 100})
    graph_exit = {e.dir: e for e in p.graph.exits_from("A")}["n"]
    assert (graph_exit.cost, graph_exit.requirement) == (3, {"level": 100})
    # a new exit from room.add gets the defaults
    assert p.store.get_exit("A", "w") == Exit("A", "w", "-1", 1, None)


def test_room_add_recapture_still_blocks_locked_exit(test_map: Harness) -> None:
    """A requirement callback still rejects a locked exit after the room is recaptured."""
    p = test_map.plugin
    p._api_requirement_register("game", lambda r, e: r != {"level": 100})
    p._api_exit_add("A", "n", "B", 1, {"level": 100})
    p._api_room_add({"uid": "A", "area": "test", "exits": {"n": "B"}})
    assert p._api_path_get("A", "B") is None  # the only way to B is the locked exit


def test_exit_add_still_overwrites_lock(test_map: Harness) -> None:
    """An explicit exit.add sets cost and requirement."""
    p = test_map.plugin
    p._api_exit_add("A", "n", "B", 3, {"level": 100})
    p._api_exit_add("A", "n", "B", 2, None)
    assert p.store.get_exit("A", "n") == Exit("A", "n", "B", 2, None)
    assert {e.dir: e for e in p.graph.exits_from("A")}["n"].cost == 2


# ---- mismatch handling (#795, #796, #797) ----


def _mismatch_on_a(h: Harness) -> None:
    """Lock A n -> B, then send an update that contradicts area and exits."""
    p = h.plugin
    p._api_exit_add("A", "n", "B", 3, {"level": 100})
    h.events.clear()
    p._api_room_add({"uid": "A", "name": "New A", "area": "other", "exits": {"n": "C", "w": "Z"}})


def test_hybrid_policy_holds_area_and_exits(test_map: Harness) -> None:
    """Name updates, the area and the touid of an existing exit are held (#796)."""
    p = test_map.plugin
    _mismatch_on_a(test_map)
    diffs = test_map.event("room_mismatch")["differences"]
    assert diffs["area"] == ("test", "other")
    assert diffs["name"] == ("Room A", "New A")
    assert diffs["exits"] == {"n": ("B", "C"), "w": (None, "Z"), "s": ("E", None)}
    room = p.store.get_room("A")
    assert room is not None
    assert (room["area"], room["name"]) == ("test", "New A")
    kept = p.store.get_exit("A", "n")
    assert kept is not None
    assert (kept.touid, kept.cost, kept.requirement) == ("B", 3, {"level": 100})
    assert p.graph.snapshot() == p.store.load_graph().snapshot()
    assert p.store.get_exit("A", "w") is not None
    assert p.store.get_exit("A", "s") is not None
    assert "A" in p.mismatches


def test_partial_update_keeps_area(test_map: Harness) -> None:
    """An update without an area keeps the stored one and raises no mismatch."""
    p = test_map.plugin
    p._api_room_add({"uid": "A", "name": "Room A"})
    room = p.store.get_room("A")
    assert room is not None
    assert room["area"] == "test"
    assert "room_mismatch" not in test_map.names()


def test_empty_stored_area_is_filled(harness: Harness) -> None:
    """A room stored without an area gets one from a later update."""
    p = harness.plugin
    p._api_room_add({"uid": "1", "name": "x"})
    harness.events.clear()
    p._api_room_add({"uid": "1", "name": "x", "area": "a"})
    room = p.store.get_room("1")
    assert room is not None
    assert room["area"] == "a"
    assert "room_mismatch" not in harness.names()


def test_room_add_accept(test_map: Harness) -> None:
    """accept=True replaces the area and touids, keeps the lock, raises no mismatch."""
    p = test_map.plugin
    _mismatch_on_a(test_map)
    test_map.events.clear()
    p._api_room_add({"uid": "A", "area": "other", "exits": {"n": "C", "w": "Z"}}, accept=True)
    room = p.store.get_room("A")
    assert room is not None
    assert room["area"] == "other"
    moved = p.store.get_exit("A", "n")
    assert moved is not None
    assert (moved.touid, moved.cost, moved.requirement) == ("C", 3, {"level": 100})
    assert "room_mismatch" not in test_map.names()
    assert "A" not in p.mismatches


def test_pending_cleanup(test_map: Harness) -> None:
    """A matching update, room.remove and area.remove drop the held update."""
    p = test_map.plugin
    _mismatch_on_a(test_map)
    p._api_room_add({"uid": "A", "area": "test"})
    assert "A" not in p.mismatches
    _mismatch_on_a(test_map)
    p._api_room_remove("A")
    assert "A" not in p.mismatches
    p._api_room_add({"uid": "B", "area": "other"})
    assert "B" in p.mismatches
    p._api_area_remove("test")
    assert p.mismatches == {}


def test_ignoreexits_room(test_map: Harness) -> None:
    """A flagged room writes contradicting touids, but still holds an area change."""
    p = test_map.plugin
    assert p._api_room_flag_add("A", "ignoreexits") is True
    p._api_room_add({"uid": "A", "area": "other", "exits": {"n": "C"}})
    diffs = test_map.event("room_mismatch")["differences"]
    assert diffs == {"area": ("test", "other")}
    exit_n = p.store.get_exit("A", "n")
    assert exit_n is not None
    assert exit_n.touid == "C"
    room = p.store.get_room("A")
    assert room is not None
    assert room["area"] == "test"


def test_room_add_update_with_ignoreexits_is_not_compared(test_map: Harness) -> None:
    """An update that carries ignoreexits raises no exit mismatch and holds nothing (#1008)."""
    p = test_map.plugin
    p._api_exit_add("A", "n", "B", 3, {"level": 100})
    test_map.events.clear()
    p._api_room_add({"uid": "A", "area": "test", "exits": {"n": "C"}, "flags": ["ignoreexits"]})
    assert "room_mismatch" not in test_map.names()
    assert "A" not in p.mismatches
    exit_n = p.store.get_exit("A", "n")
    assert exit_n is not None
    assert exit_n.touid == "C"
    room = p.store.get_room("A")
    assert room is not None
    assert "ignoreexits" in room["flags"]
    # a later plain update to the now flagged room stays quiet too
    test_map.events.clear()
    p._api_room_add({"uid": "A", "area": "test", "exits": {"n": "D"}})
    assert "room_mismatch" not in test_map.names()
    # without the flag on either side the mismatch is still raised
    p._api_exit_add("B", "n", "A", 1, None)
    test_map.events.clear()
    p._api_room_add({"uid": "B", "area": "test", "exits": {"n": "C"}})
    assert test_map.event("room_mismatch")["differences"]["exits"] == {"n": ("A", "C")}


def test_room_add_keeps_ignoreexits_flag(test_map: Harness) -> None:
    """An update whose flags leave ignoreexits out keeps it; no flags key keeps all."""
    p = test_map.plugin
    p._api_room_flag_add("A", "ignoreexits")
    p._api_room_add({"uid": "A", "area": "test", "flags": ["shop"]})
    room = p.store.get_room("A")
    assert room is not None
    assert room["flags"] == ["shop", "ignoreexits"]
    p._api_room_add({"uid": "A", "area": "test"})
    room = p.store.get_room("A")
    assert room is not None
    assert room["flags"] == ["shop", "ignoreexits"]
    assert p.graph.room_flags("A") == frozenset({"shop", "ignoreexits"})


def test_room_flag_api(test_map: Harness) -> None:
    """room.flag.add and room.flag.remove return, store and update the graph."""
    p = test_map.plugin
    assert p._api_room_flag_add("zz", "x") is False
    assert p._api_room_flag_add("A", "x") is True
    assert p._api_room_flag_add("A", "x") is True
    room = p.store.get_room("A")
    assert room is not None
    assert room["flags"] == ["x"]
    assert p.graph.room_flags("A") == frozenset({"x"})
    assert p._api_room_flag_remove("A", "y") is False
    assert p._api_room_flag_remove("zz", "x") is False
    assert p._api_room_flag_remove("A", "x") is True
    room = p.store.get_room("A")
    assert room is not None
    assert room["flags"] == []
    assert p.graph.room_flags("A") == frozenset()


def test_mapper_accepts_command_extensions(harness: Harness) -> None:
    """Game adapters add commands under the mapper (#834, ADR-0024)."""
    plugin: Any = object.__new__(type(harness.plugin))
    plugin.plugin_id = harness.plugin.plugin_id
    plugin.api = harness.plugin.api
    type(plugin)._phook_init_plugin(plugin)
    assert plugin.accepts_command_extensions_f is True


def test_marker_callback_gets_a_copy_and_its_list(test_map: Harness) -> None:
    """The callback sees a copy of the room dict and its list of str is the room's markers."""
    p = test_map.plugin
    room = {"uid": "A", "name": "Room A"}

    def mark(given: dict[str, Any]) -> list[str]:
        given["name"] = "changed"
        return ["x", "y"]

    assert p._room_markers(room) == []  # no callback
    p._api_room_marker_register("game", mark)
    assert p._room_markers(room) == ["x", "y"]
    assert room["name"] == "Room A"


def test_marker_callback_that_raises_or_returns_bad_data_gives_no_markers(
    test_map: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    p = test_map.plugin
    room = {"uid": "A"}
    for bad in (lambda r: 1 / 0, lambda r: "no", lambda r: ["a", 1], lambda r: None):
        p._api_room_marker_register("game", bad)
        caplog.clear()
        with caplog.at_level(logging.ERROR):
            assert p._room_markers(room) == []
        assert any("marker callback failed" in r.getMessage() for r in caplog.records)


def test_terrain_colors_validation_and_replacement(
    test_map: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    p = test_map.plugin
    with caplog.at_level(logging.WARNING):
        p._api_terrain_color_register(
            "game", {"a": "#fff", "b": "red", "c": "#12345g", "d": "#abcdef"}
        )
    assert p.terrain_color_maps == {"game": {"a": "#fff", "d": "#abcdef"}}
    assert sum("invalid colours dropped" in r.getMessage() for r in caplog.records) == 1
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        p._api_terrain_color_register("game", {"a": "#000"})
        assert caplog.records == []  # the same owner replacing itself is silent
        p._api_terrain_color_register("other", {"a": "#111"})
    assert any("replaces the one of game" in r.getMessage() for r in caplog.records)
    assert p._active(p.terrain_color_maps) == {"a": "#111"}
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        p._api_terrain_color_register("bad", ["#fff"])
    assert "bad" not in p.terrain_color_maps
    assert any("not a mapping" in r.getMessage() for r in caplog.records)


def test_marker_and_color_callbacks_dropped_on_unregister_and_unload(test_map: Harness) -> None:
    p = test_map.plugin
    p._api_room_marker_register("one", lambda r: ["x"])
    p._api_room_marker_register("two", lambda r: ["y"])
    p._api_terrain_color_register("one", {"a": "#fff"})
    p._api_terrain_color_register("two", {"a": "#000"})
    p._api_room_marker_unregister("two")
    p._api_terrain_color_unregister("two")
    assert list(p.marker_callbacks) == ["one"]
    assert list(p.terrain_color_maps) == ["one"]
    record = {"plugin_id": "one"}
    p.api.table["plugins.core.events:event.current.record.get"] = lambda: record
    p._eventcb_plugin_unloaded()
    assert p.marker_callbacks == {}
    assert p.terrain_color_maps == {}


def _walking(h: Harness, start: str, target: str) -> Any:
    """Start a walk and clear what was sent, returning the plugin."""
    p = h.plugin
    p._api_room_current_set(start)
    p._api_walk_start(target)
    h.mud.clear()
    h.events.clear()
    return p


def test_refusal_closed_retries_once(test_map: Harness) -> None:
    """A closed door gets its open command and the move again, once per step."""
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    test_map.mud.clear()
    test_map.events.clear()
    assert p._api_walk_refusal_set("closed", "open n") is True
    assert test_map.mud == ["open n", "n"]
    assert test_map.event("walk_step")["commands"] == ["open n", "n"]
    assert test_map.event("walk_step")["index"] == 0
    p._api_room_current_set("B")
    test_map.mud.clear()
    assert p._api_walk_refusal_set("closed", "open n") is True  # a later step retries again
    assert test_map.mud == ["open n", "n"]
    p._api_room_current_set("C")
    assert p._api_walk_get()["state"] == "idle"


def test_refusal_closed_twice_on_a_step_detours(test_map: Harness) -> None:
    """A second closed refusal on the same step blocks the exit and reroutes."""
    p = _walking(test_map, "A", "C")
    p._api_walk_refusal_set("closed", "open n")
    test_map.mud.clear()
    assert p._api_walk_refusal_set("closed", "open n") is True
    assert p._api_walk_get()["blocked"] == [("A", "n")]
    assert test_map.mud == ["enter portal"]


def test_refusal_blocked_reroutes_and_completes(test_map: Harness) -> None:
    """A blocked exit is avoided; the walk goes around and finishes."""
    p = _walking(test_map, "A", "C")
    assert p._api_walk_refusal_set("blocked") is True
    assert test_map.mud == ["enter portal"]
    assert p._api_walk_get()["blocked"] == [("A", "n")]
    assert p._api_walk_get()["reroutes"] == 1
    p._api_room_current_set("C")
    assert p._api_walk_get()["state"] == "idle"
    assert "walk_done" in test_map.names()


def test_refusal_closed_without_command_is_blocked(test_map: Harness) -> None:
    """A closed refusal with no open command acts as blocked."""
    p = _walking(test_map, "A", "C")
    assert p._api_walk_refusal_set("closed") is True
    assert test_map.mud == ["enter portal"]
    assert p._api_walk_get()["blocked"] == [("A", "n")]


def test_refusal_no_route_left(test_map: Harness) -> None:
    """With no way around, the walk stops and sends nothing more."""
    p = test_map.plugin
    p._api_room_current_set("D")
    p._api_walk_start("E", portals=False, recalls=False)
    test_map.mud.clear()
    test_map.events.clear()
    assert p._api_walk_refusal_set("blocked") is True
    assert p._api_walk_get()["state"] == "stopped"
    assert test_map.event("walk_failed")["reason"] == "no route around blocked exit"
    assert test_map.mud == []


def test_refusal_reroute_limit_and_setting(test_map: Harness) -> None:
    """With reroute off or the limit reached, a blocked exit stops the walk."""
    p = _walking(test_map, "A", "C")
    p.walk.reroutes = MAX_REROUTES
    assert p._api_walk_refusal_set("blocked") is True
    assert p._api_walk_get()["state"] == "stopped"
    assert test_map.event("walk_failed")["reason"] == "blocked exit"
    assert test_map.mud == []
    test_map.settings["reroute"] = False
    p._api_walk_restart()
    p.walk.reroutes = 0
    test_map.events.clear()
    assert p._api_walk_refusal_set("blocked") is True
    assert test_map.event("walk_failed")["reason"] == "blocked exit"


def test_blocked_cleared_on_new_walk_and_restart(test_map: Harness) -> None:
    """The blocked set lasts for one walk, a restart or a new walk clears it."""
    p = _walking(test_map, "A", "C")
    p._api_walk_refusal_set("blocked")
    p._api_walk_clear()
    p._api_walk_restart()
    assert p._api_walk_get()["blocked"] == []
    p._api_walk_refusal_set("blocked")
    assert p._api_walk_get()["blocked"] == [("A", "n")]
    p._api_walk_start("C")
    assert p._api_walk_get()["blocked"] == []


def test_blocked_refusal_leaves_the_map_alone(test_map: Harness) -> None:
    """A blocked exit is never written to the store or the graph."""
    p = test_map.plugin
    before_graph = [e.to_dict() for u in "ABCDEF" for e in p.graph.exits_from(u)]
    before_store = [e.to_dict() for u in "ABCDEF" for e in p.store.exits_from(u)]
    _walking(test_map, "A", "C")
    p._api_walk_refusal_set("blocked")
    assert [e.to_dict() for u in "ABCDEF" for e in p.graph.exits_from(u)] == before_graph
    assert [e.to_dict() for u in "ABCDEF" for e in p.store.exits_from(u)] == before_store
    assert not any(n.startswith("exit") for n in test_map.names())


def test_refusal_ignored_when_nothing_waits(test_map: Harness) -> None:
    """No waiting step, or an unknown kind, sends nothing and returns False."""
    p = test_map.plugin
    assert p._api_walk_refusal_set("blocked") is False  # idle
    p = _walking(test_map, "A", "C")
    assert p._api_walk_refusal_set("jammed", "open n") is False
    p._api_walk_clear()
    test_map.mud.clear()
    assert p._api_walk_refusal_set("closed", "open n") is False  # stopped
    assert test_map.mud == []
    assert p._api_walk_get()["blocked"] == []


def test_step_callback_adds_commands_before_move(test_map: Harness) -> None:
    """The pre-step callback gets the step dict; its commands go before the move."""
    p = test_map.plugin
    seen: list[dict[str, Any]] = []

    def pre(step: dict[str, Any]) -> list[str]:
        seen.append(step)
        return [f"open {step['dir']}"]

    p._api_walk_step_register("game", pre)
    p._api_room_current_set("A")
    p._api_walk_start("C")
    assert test_map.mud == ["open n", "n"]
    assert seen[0]["fromuid"] == "A"
    assert test_map.event("walk_step")["commands"] == ["open n", "n"]
    test_map.mud.clear()
    p._api_walk_refusal_set("closed", "open n")  # the retry does not ask the callback again
    assert test_map.mud == ["open n", "n"]
    assert len(seen) == 1


def test_step_callback_bad_sends_only_move(test_map: Harness) -> None:
    """A callback that raises or returns bad data adds nothing."""
    p = test_map.plugin
    p._api_room_current_set("A")
    for bad in (lambda step: 1 / 0, lambda step: "open n", lambda step: [1]):
        p._api_walk_step_register("game", bad)
        test_map.mud.clear()
        p._api_walk_start("C")
        assert test_map.mud == ["n"]


def _goto_steps(p: Any) -> list[Any]:
    """The steps of A to C: two steps north."""
    return list(p._find("A", "C").steps)


def test_goto_commands_pre_step_on_first_step(test_map: Harness) -> None:
    """Commands for the first step go before the moves."""
    p = test_map.plugin
    p._api_walk_step_register(
        "game", lambda step: [f"open {step['dir']}"] if step["fromuid"] == "A" else []
    )
    assert p._goto_commands(_goto_steps(p)) == ["open n", "n", "n"]


def test_goto_commands_speedwalk_one_callback_call(test_map: Harness) -> None:
    """With commands on the first step only, the movement callback runs once."""
    p = test_map.plugin
    calls: list[int] = []

    def move(steps: list[dict[str, Any]]) -> list[str]:
        calls.append(len(steps))
        return ["run " + "".join(s["dir"] for s in steps)]

    p._api_movement_register("game", move)
    p._api_walk_step_register("game", lambda step: ["open n"] if step["fromuid"] == "A" else [])
    assert p._goto_commands(_goto_steps(p)) == ["open n", "run nn"]
    assert calls == [2]


def test_goto_commands_pre_step_on_later_step(test_map: Harness) -> None:
    """Commands for a later step split the path into runs."""
    p = test_map.plugin
    p._api_movement_register("game", lambda steps: ["run " + "".join(s["dir"] for s in steps)])
    p._api_walk_step_register("game", lambda step: ["open n"] if step["fromuid"] == "B" else [])
    assert p._goto_commands(_goto_steps(p)) == ["run n", "open n", "run n"]


def test_goto_runs_share_one_walk_id_and_next_goto_differs(test_map: Harness) -> None:
    """Every run of one goto carries one walk_id in both callbacks; the next goto has another."""
    p = test_map.plugin
    pre_ids: list[int] = []
    move_ids: list[list[int]] = []

    def pre(step: dict[str, Any]) -> list[str]:
        pre_ids.append(step["walk_id"])
        return ["open n"] if step["fromuid"] == "B" else []

    def move(steps: list[dict[str, Any]]) -> list[str]:
        move_ids.append([s["walk_id"] for s in steps])
        return ["run " + "".join(s["dir"] for s in steps)]

    p._api_walk_step_register("game", pre)
    p._api_movement_register("game", move)
    p._goto_commands(_goto_steps(p))
    assert len(move_ids) == 2  # the door on B split the path into two runs
    first = {i for ids in move_ids for i in ids} | set(pre_ids)
    assert len(first) == 1
    move_ids.clear()
    pre_ids.clear()
    p._goto_commands(_goto_steps(p))
    second = {i for ids in move_ids for i in ids} | set(pre_ids)
    assert len(second) == 1
    assert first != second


def test_walk_keeps_one_walk_id_and_restart_gets_a_new_one(test_map: Harness) -> None:
    """A step by step walk keeps one walk_id for all its steps; a new walk and a resume differ."""
    p = test_map.plugin
    ids: list[int] = []
    pre_ids: list[int] = []

    def move(steps: list[dict[str, Any]]) -> list[str]:
        ids.append(steps[0]["walk_id"])
        return ["x"]

    def pre(step: dict[str, Any]) -> list[str]:
        pre_ids.append(step["walk_id"])
        return []

    p._api_movement_register("game", move)
    p._api_walk_step_register("game", pre)
    p._api_room_current_set("A")
    p._api_walk_start("C")
    p._api_room_current_set("B")
    assert len(ids) == 2
    assert len(set(ids)) == 1
    assert pre_ids == ids
    p._api_walk_start("C")
    assert ids[-1] != ids[0]
    again = ids[-1]
    p._api_walk_clear()
    p._api_walk_restart()
    assert ids[-1] not in (again, ids[0])


def test_goto_commands_callback_sees_every_step(test_map: Harness) -> None:
    """The pre-step callback is asked for each step in order."""
    p = test_map.plugin
    seen: list[str] = []

    def record(step: dict[str, Any]) -> list[str]:
        seen.append(step["fromuid"])
        return []

    p._api_walk_step_register("game", record)
    assert p._goto_commands(_goto_steps(p)) == ["n", "n"]
    assert seen == ["A", "B"]


def test_goto_commands_bad_callback_adds_nothing(test_map: Harness) -> None:
    """A callback that raises or returns bad data adds nothing."""
    p = test_map.plugin
    for bad in (lambda step: 1 / 0, lambda step: "open n", lambda step: [1]):
        p._api_walk_step_register("game", bad)
        assert p._goto_commands(_goto_steps(p)) == ["n", "n"]


def test_goto_commands_without_callback_or_steps(test_map: Harness) -> None:
    """No callback leaves the path as before; an empty path asks nothing."""
    p = test_map.plugin
    assert p._goto_commands(_goto_steps(p)) == ["n", "n"]
    asked: list[Any] = []

    def record_step(step: dict[str, Any]) -> list[str]:
        asked.append(step)
        return []

    p._api_walk_step_register("game", record_step)
    assert p._goto_commands([]) == []
    assert asked == []


def test_step_callback_dropped_on_unregister_and_unload(test_map: Harness) -> None:
    """Unregistering or unloading the owner drops its pre-step callback."""
    p = test_map.plugin
    p._api_walk_step_register("one", lambda s: [])
    p._api_walk_step_register("two", lambda s: [])
    p._api_walk_step_unregister("two")
    assert list(p.step_callbacks) == ["one"]
    p.api.table["plugins.core.events:event.current.record.get"] = lambda: {"plugin_id": "one"}
    p._eventcb_plugin_unloaded()
    assert p.step_callbacks == {}


# ---- exit preference (#896) ----


def _tie_map(p: Any, plain_first: bool = True, cexit_cost: int = 1) -> None:
    """G -w and cexit-> W (the same cost), W -n-> X."""
    for uid in "GWX":
        p._api_room_add({"uid": uid, "name": uid, "area": "t"})
    pair = [("w", 1), ("open w;w", cexit_cost)]
    for direction, cost in pair if plain_first else reversed(pair):
        p._api_exit_add("G", direction, "W", cost)
    p._api_exit_add("W", "n", "X")


def _dirs(path: dict[str, Any]) -> list[str]:
    return [s["dir"] for s in path["steps"]]


def test_preference_callback_takes_the_cexit_on_a_tie(harness: Harness) -> None:
    """path.get takes the preferred exit on an equal cost, whatever the storage order."""
    p = harness.plugin
    _tie_map(p, plain_first=True)
    assert _dirs(p._api_path_get("G", "X")) == ["w", "n"]
    p._api_exit_preference_register("game", lambda e: e["dir"].startswith("open"))
    assert _dirs(p._api_path_get("G", "X")) == ["open w;w", "n"]


def test_preference_callback_cheaper_plain_wins(harness: Harness) -> None:
    """A cheaper plain exit still beats a costlier preferred one."""
    p = harness.plugin
    _tie_map(p, plain_first=False, cexit_cost=2)
    p._api_exit_preference_register("game", lambda e: e["dir"].startswith("open"))
    assert _dirs(p._api_path_get("G", "X")) == ["w", "n"]


def test_preference_callback_raising_is_not_preferred(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    """A callback that raises counts as not preferred and is logged."""
    p = harness.plugin
    _tie_map(p, plain_first=True)

    def boom(exit_: dict[str, Any]) -> bool:
        raise RuntimeError("x")

    p._api_exit_preference_register("game", boom)
    with caplog.at_level(logging.ERROR):
        assert _dirs(p._api_path_get("G", "X")) == ["w", "n"]
    assert "preference callback failed" in caplog.text


def test_preference_callback_asked_only_about_parallel_exits(harness: Harness) -> None:
    """The callback runs for the exits that share a destination, not for the whole map."""
    p = harness.plugin
    _tie_map(p)
    asked: list[str] = []

    def prefer(exit_: dict[str, Any]) -> bool:
        asked.append(exit_["dir"])
        return False

    p._api_exit_preference_register("game", prefer)
    p._api_path_get("G", "X")
    assert sorted(asked) == ["open w;w", "w"]


def test_preference_callback_dropped_on_unregister_and_unload(harness: Harness) -> None:
    """Unregistering or unloading the owner drops the callback."""
    p = harness.plugin
    p._api_exit_preference_register("one", lambda e: True)
    p._api_exit_preference_register("two", lambda e: True)
    p._api_exit_preference_unregister("two")
    assert list(p.preference_callbacks) == ["one"]
    p.api.table["plugins.core.events:event.current.record.get"] = lambda: {"plugin_id": "one"}
    p._eventcb_plugin_unloaded()
    assert p.preference_callbacks == {}


# ---- assumed exits (#905) ----


def _grid_plugin(h: Harness, **kwargs: Any) -> Any:
    p = h.plugin
    build_grid(p)
    p._api_exit_extra_register("game", grid_factory(**kwargs))
    h.events.clear()
    return p


def test_path_get_crosses_the_grid_then_none_after_unregister(harness: Harness) -> None:
    """path.get finds a path over unstored cells; without the factory there is none."""
    p = _grid_plugin(harness)
    path = p._api_path_get("c00", "c40")
    assert path is not None
    assert _dirs(path) == ["e"] * 4
    assert all(step["assumed"] is True for step in path["steps"])
    assert [s["touid"] for s in path["steps"]] == ["c10", "c20", "c30", "c40"]
    p._api_exit_extra_unregister("game")
    assert p._api_path_get("c00", "c40") is None


def test_path_get_routes_around_an_impassable_cell(harness: Harness) -> None:
    """A cell the provider leaves out is never entered."""
    p = _grid_plugin(harness, walls=frozenset({"c20"}))
    path = p._api_path_get("c00", "c40")
    assert path is not None
    assert "c20" not in [s["touid"] for s in path["steps"]]
    assert len(path["steps"]) == 6


def test_extra_callback_registration_and_unload(harness: Harness) -> None:
    """The most recent registration is active and unloading the owner drops it."""
    p = harness.plugin
    p._api_exit_extra_register("one", lambda args: None)
    p._api_exit_extra_register("two", lambda args: None)
    p._api_exit_extra_unregister("two")
    assert list(p.extra_callbacks) == ["one"]
    p.api.table["plugins.core.events:event.current.record.get"] = lambda: {"plugin_id": "one"}
    p._eventcb_plugin_unloaded()
    assert p.extra_callbacks == {}


def test_factory_gets_start_and_target_once_per_search(harness: Harness) -> None:
    """The factory is called on each search with the start and target."""
    calls: list[Any] = []
    p = _grid_plugin(harness, calls=calls)
    p._api_path_get("c00", "c40")
    assert calls == [{"start": "c00", "target": "c40"}]
    p.current_room = "c00"
    p._api_walk_start("c40")
    assert calls[-1] == {"start": "c00", "target": "c40"}
    assert len(calls) == 2


def test_failing_factory_is_logged_and_search_continues(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    """A raising or non-callable factory result logs once and searches without it."""
    p = harness.plugin
    build_map(p)

    def boom(_args: dict[str, Any]) -> Any:
        raise RuntimeError("factory")

    p._api_exit_extra_register("game", boom)
    with caplog.at_level(logging.ERROR):
        assert p._api_path_get("A", "C")["cost"] == 2
    assert "assumed exit factory failed" in caplog.text
    caplog.clear()
    p._api_exit_extra_register("game", lambda _args: 5)
    with caplog.at_level(logging.ERROR):
        assert p._api_path_get("A", "C")["cost"] == 2
    assert "not callable" in caplog.text


def test_bad_provider_is_logged_after_the_search(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    """A provider that raises and a bad item are logged once, on the loop."""
    p = harness.plugin
    build_grid(p)

    def bad_items(_uid: str) -> list[Any]:
        return [{"dir": "e"}, "junk"]

    p._api_exit_extra_register("game", lambda _args: bad_items)
    with caplog.at_level(logging.ERROR):
        assert p._api_path_get("c00", "c40") is None
    assert caplog.text.count("gave 2 bad exits") == 1

    def boom(_uid: str) -> list[Any]:
        raise RuntimeError("provider")

    p._api_exit_extra_register("game", lambda _args: boom)
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert p._api_path_get("c00", "c40") is None
    assert caplog.text.count("assumed exit provider failed") == 1


async def test_factory_on_loop_provider_in_worker_with_a_snapshot(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The factory runs on the loop, the provider in the worker, from a frozen snapshot."""
    p = harness.plugin
    build_grid(p)
    factory_threads: list[int] = []
    provider_threads: list[int] = []
    walls: set[str] = set()

    def factory(_args: dict[str, Any]) -> Any:
        factory_threads.append(threading.get_ident())
        inner = grid_provider(5, 3, frozenset(walls))

        def provider(uid: str) -> list[dict[str, Any]]:
            provider_threads.append(threading.get_ident())
            return inner(uid)

        return provider

    p._api_exit_extra_register("game", factory)
    p._api_room_current_set("c00")
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate, []))
    p._api_walk_start("c40")
    walls.update({"c10", "c20", "c30"})  # changes after the snapshot was taken
    gate.set()
    await _finish(harness)
    assert factory_threads == [threading.get_ident()]
    assert provider_threads
    assert set(provider_threads) == {provider_threads[0]} != {threading.get_ident()}
    steps = harness.event("walk_started")["steps"]
    assert [s["touid"] for s in steps] == ["c10", "c20", "c30", "c40"]
    count = len(provider_threads)
    p._api_room_current_set("c10")
    assert len(provider_threads) == count  # nothing calls the provider after the search


def test_refused_assumed_step_blocks_and_reroutes(harness: Harness) -> None:
    """A blocked assumed step is avoided and the walk goes around it."""
    p = _grid_plugin(harness)
    p._api_room_current_set("c00")
    p._api_walk_start("c40")
    assert harness.mud == ["e"]
    assert harness.event("walk_step")["step"]["assumed"] is True
    harness.mud.clear()
    assert p._api_walk_refusal_set("blocked") is True
    assert p._api_walk_get()["blocked"] == [("c00", "e")]
    assert harness.mud == ["s"]
    for uid in ("c01", "c11", "c21", "c31", "c30", "c40"):
        p._api_room_current_set(uid)
    assert p._api_walk_get()["state"] == "idle"
    assert "walk_done" in harness.names()


def test_wrong_arrival_on_an_assumed_step_blocks_it_and_reroutes(harness: Harness) -> None:
    """The MUD put the character elsewhere: the assumed exit is blocked for the walk."""
    p = _grid_plugin(harness)
    p._api_room_current_set("c00")
    p._api_walk_start("c40")
    harness.mud.clear()
    p._api_room_current_set("c01")  # not the c10 the assumed step promised
    assert ("c00", "e") in p._api_walk_get()["blocked"]
    assert p._api_walk_get()["reroutes"] == 1
    assert harness.mud == ["e"]  # on towards c11


def test_wrong_arrival_on_a_stored_step_does_not_block(test_map: Harness) -> None:
    """Only an assumed step is blocked on a wrong arrival."""
    p = _walking(test_map, "A", "C")
    p._api_room_current_set("D")
    assert p._api_walk_get()["blocked"] == []


def test_assumed_exits_are_never_stored(harness: Harness) -> None:
    """Searching and walking over assumed cells writes nothing to the store or graph."""
    p = _grid_plugin(harness)
    before = p.graph.snapshot()
    stored = p.store.load_graph().snapshot()
    p._api_path_get("c00", "c40")
    p._api_room_current_set("c00")
    p._api_walk_start("c40")
    assert p.graph.snapshot() == before
    assert p.store.load_graph().snapshot() == stored


def test_walk_restart_api_unchanged_for_goto_changes(test_map: Harness) -> None:
    """walk.restart is False for a walking walk and True for a stopped one."""
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    assert p._api_walk_restart() is False
    p._api_walk_clear()
    assert p._api_walk_restart() is True


def test_disconnect_clears_the_goto_target(test_map: Harness) -> None:
    """The MUD disconnect event clears a stored goto target (#1127)."""
    p = test_map.plugin
    p.goto_target = GotoTarget("C")
    p._eventcb_disconnect()
    assert p.goto_target is None


def test_arrival_clears_only_the_matching_goto_target(test_map: Harness) -> None:
    """room.current.set drops the goto target on reaching it, not before."""
    p = test_map.plugin
    p.goto_target = GotoTarget("C")
    p._api_room_current_set("B")
    assert p.goto_target is not None
    p._api_room_current_set("C")
    assert p.goto_target is None


def test_room_current_set_publishes_the_room(test_map: Harness) -> None:
    """The current room is published for state: action conditions, as text."""
    test_map.plugin._api_room_current_set("B")
    assert test_map.state == {"client.mapper.room.current": "B"}
    test_map.plugin._api_room_current_set("C")
    assert test_map.state == {"client.mapper.room.current": "C"}


def test_disconnect_withdraws_the_published_room(test_map: Harness) -> None:
    test_map.plugin._api_room_current_set("B")
    test_map.plugin._eventcb_disconnect()
    assert test_map.state == {}


def test_localdepth_setting_is_added() -> None:
    """after_load adds localdepth, default 10, only 1 to 50 steps allowed (#1051)."""
    p: Any = object.__new__(MapperPlugin)
    p.plugin_id = OWNER
    db = MagicMock()
    db.select.return_value = []
    kwargs: dict[str, dict[str, Any]] = {}
    defaults: dict[str, Any] = {}

    def add_setting(_pid: str, name: str, default: Any, *_a: Any, **k: Any) -> None:
        kwargs[name] = k
        defaults[name] = default

    p.api = FakeApi(
        {
            "plugins.core.sqldb:database.add": lambda *a, **k: db,
            "plugins.core.events:event.add": lambda *a, **k: None,
            "plugins.core.settings:setting.add": add_setting,
        }
    )
    p._phook_initialize()
    assert defaults["localdepth"] == 10
    validator = kwargs["localdepth"]["validator"]
    assert validator(1) == ""
    assert validator(50) == ""
    assert validator(0) != ""
    assert validator(51) != ""
    assert validator(True) != ""


# goto searches overlapping in worker threads (#1127)
async def test_newest_goto_sends_alone(test_map: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two gotos started before the first search ends send only the second path."""
    p = test_map.plugin
    p._api_room_current_set("A")
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate, []))
    assert p._api_goto_start("C") is True
    assert p._api_goto_start("D") is True
    gate.set()
    await _finish(test_map)
    assert test_map.mud == ["n", "n", "e"]
    assert p.goto_target == GotoTarget("D", True, True)
    assert [a["target"] for n, a in test_map.events if n.endswith("_goto_started")] == ["D"]


async def test_stop_during_goto_search_sends_nothing(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """stop during a search says it stopped the search and the path is not sent."""
    p = test_map.plugin
    p._api_room_current_set("A")
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate, []))
    assert p._api_goto_start("C") is True
    assert p._stop_lines() == ["goto search stopped"]
    gate.set()
    await _finish(test_map)
    assert test_map.mud == []
    assert p.goto_target is None
    assert "goto_started" not in test_map.names()
    assert p._stop_lines() == []


async def test_goto_after_stop_sends(test_map: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A goto started after stop is the newest and sends its path."""
    p = test_map.plugin
    p._api_room_current_set("A")
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate, []))
    p._api_goto_start("C")
    p._stop_lines()
    p._api_goto_start("B")
    gate.set()
    await _finish(test_map)
    assert test_map.mud == ["n"]


async def test_disconnect_during_goto_search_sends_nothing(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A MUD disconnect during a search drops the path."""
    p = test_map.plugin
    p._api_room_current_set("A")
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate, []))
    p._api_goto_start("C")
    p._eventcb_disconnect()
    gate.set()
    await _finish(test_map)
    assert test_map.mud == []
    assert p.goto_target is None


def test_disconnect_forgets_the_room_and_goto_target(test_map: Harness) -> None:
    """A disconnect clears the current room and goto target, and the providers cope."""
    p = test_map.plugin
    p._api_room_current_set("A")
    p.goto_target = GotoTarget("C", True, True)
    p._eventcb_disconnect()
    assert p.current_room is None
    assert p.goto_target is None
    assert p._api_room_current_get() is None
    assert p._provider_room() is None
    assert p._current_area() is None
    assert p.published_area is None
    assert p._api_goto_start("C") is False


def test_room_current_clear_forgets_the_room(test_map: Harness) -> None:
    """clear returns True once, the room is unknown and the value is withdrawn (#1214)."""
    p = test_map.plugin
    p._api_room_current_set("A")
    test_map.events.clear()
    assert p._api_room_current_clear() is True
    assert p._api_room_current_get() is None
    assert p._provider_room() is None
    assert p.published_area is None
    assert test_map.state == {}
    assert "room_arrived" not in test_map.names()


def test_room_current_clear_tells_the_providers_once(test_map: Harness) -> None:
    """The providers hear of the clear once, and a second clear does nothing."""
    p = test_map.plugin
    p._api_room_current_set("A")
    told = MagicMock()
    p._provider_changed = told
    assert p._api_room_current_clear() is True
    assert [c.args[0] for c in told.call_args_list] == ["room", "local", "area"]
    told.reset_mock()
    assert p._api_room_current_clear() is False
    told.assert_not_called()


def test_room_current_clear_without_a_room_does_nothing(test_map: Harness) -> None:
    """Before any room is known, clear returns False and changes nothing."""
    p = test_map.plugin
    assert p._api_room_current_clear() is False
    assert test_map.state == {}
    assert test_map.events == []


def test_arrival_after_clear_has_no_previous_and_shows_the_note(test_map: Harness) -> None:
    """The next set is a normal arrival, even for the same room."""
    p = test_map.plugin
    p._api_room_note_set("B", "careful")
    p._api_room_current_set("B")
    assert test_map.client == [["Note: careful"]]
    p._api_room_current_clear()
    test_map.events.clear()
    p._api_room_current_set("B")
    assert test_map.event("room_arrived") == {"uid": "B", "previous": None}
    assert test_map.client == [["Note: careful"], ["Note: careful"]]
    assert test_map.state == {"client.mapper.room.current": "B"}


def test_room_current_clear_leaves_the_walk_and_goto_alone(test_map: Harness) -> None:
    """A walk goes on after a clear, when the step's destination is reached."""
    p = test_map.plugin
    p._api_room_current_set("A")
    assert p._api_walk_start("C") is True
    assert test_map.mud == ["n"]
    p.goto_target = GotoTarget("E")
    p._api_room_current_clear()
    assert p._api_walk_get()["state"] == "walking"
    assert p.goto_target is not None
    p._api_room_current_set("B")
    assert test_map.mud == ["n", "n"]
    p._api_room_current_set("C")
    assert p._api_walk_get()["state"] == "idle"
    assert "walk_failed" not in test_map.names()


def test_resume_while_the_room_is_unknown(test_map: Harness) -> None:
    """resume says the room is not known and sends nothing."""
    p = test_map.plugin
    p._api_room_current_set("A")
    p._api_walk_start("C")
    p._api_room_current_clear()
    test_map.mud.clear()
    result = p._command_resume()
    assert result.success is False
    assert test_map.mud == []


async def test_goto_search_finishing_while_unknown_sends_nothing(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A goto search that ends after a clear sends nothing and does not raise."""
    p = test_map.plugin
    p._api_room_current_set("A")
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate, []))
    p._api_goto_start("C")
    p._api_room_current_clear()
    gate.set()
    await _finish(test_map)
    assert test_map.mud == []


async def test_walk_search_finishing_while_unknown_fails_quietly(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A walk search that ends after a clear fails with a reason and sends nothing."""
    p = test_map.plugin
    p._api_room_current_set("A")
    gate = threading.Event()
    monkeypatch.setattr(mapper_module, "find_path", _blocking_find(gate, []))
    p._api_walk_start("C")
    p._api_room_current_clear()
    gate.set()
    await _finish(test_map)
    assert test_map.mud == []
    assert test_map.event("walk_failed")["reason"] == "moved during search"


def test_room_next_set_sets_the_list(test_map: Harness) -> None:
    """room.next.set copies the list, starts at the first uid and next follows it (#1206)."""
    p = test_map.plugin
    p.current_room = "A"
    p.last_find_next = 2
    uids = ["C", "B"]
    assert p._api_room_next_set(uids) is True
    uids.append("D")
    assert p.last_find == ["C", "B"]
    assert p.last_find_next == 0
    assert p._api_room_next_set(("B", "C")) is True
    assert p.last_find == ["B", "C"]


@pytest.mark.parametrize("bad", [[], [""], ["A", 1], ["A", None], "ABC", None, 5])
def test_room_next_set_refuses_bad_input(test_map: Harness, bad: Any) -> None:
    """An empty or invalid list is refused with False and the previous list stays (#1206)."""
    p = test_map.plugin
    p.last_find = ["C", "D"]
    p.last_find_next = 1
    seq = p._find_seq
    assert p._api_room_next_set(bad) is False
    assert p.last_find == ["C", "D"]
    assert p.last_find_next == 1
    assert p._find_seq == seq


# one requirement on a room exit, a portal and a recall, each the only way to its room
_KIND_LEVEL = {"level": 100}
_KIND_EXITS = {
    "": ("A", "n", "B"),
    "*": ("*", "enter gate", "C"),
    "**": ("**", "recall", "D"),
}


@pytest.mark.parametrize("reload", [False, True], ids=["live", "reloaded"])
@pytest.mark.parametrize("allowed_kind", list(_KIND_EXITS), ids=["room", "portal", "recall"])
@pytest.mark.parametrize(
    "order",
    list(itertools.permutations(_KIND_EXITS)),
    ids=lambda o: ",".join(k or "room" for k in o),
)
def test_requirement_answered_for_each_kind_of_exit(
    harness: Harness, order: tuple[str, ...], allowed_kind: str, reload: bool
) -> None:
    """The answer for one kind of exit is never used for another, in any order (#1244)."""
    p = harness.plugin
    for uid in "ABCD":
        p._api_room_add({"uid": uid, "area": "test"})
    for kind in order:
        fromuid, direction, touid = _KIND_EXITS[kind]
        p._api_exit_add(fromuid, direction, touid, 1, _KIND_LEVEL)
    if reload:
        p.graph = p.store.load_graph()

    def callback(requirement: Any, exit_: dict[str, Any]) -> bool:
        fromuid = exit_["fromuid"]
        return (fromuid if fromuid in ("*", "**") else "") == allowed_kind

    p._api_requirement_register("game", callback)
    p._api_room_current_set("A")
    for kind, (_, _, target) in _KIND_EXITS.items():
        expected = kind == allowed_kind
        assert (p._api_path_get("A", target) is not None) is expected, kind
        for start, started, failed in (
            (p._api_goto_start, "goto_started", "goto_failed"),
            (p._api_walk_start, "walk_started", "walk_failed"),
        ):
            harness.events.clear()
            harness.mud.clear()
            assert start(target) is True
            assert (started in harness.names()) is expected, (kind, started)
            assert (failed in harness.names()) is not expected, (kind, failed)
            assert bool(harness.mud) is expected, kind
            p._api_walk_clear()


def test_room_exits_sharing_a_requirement_are_asked_once_per_search(harness: Harness) -> None:
    """Two room exits with one requirement still cost one call per search (#1244)."""
    p = harness.plugin
    for uid in "ABC":
        p._api_room_add({"uid": uid, "area": "test"})
    p._api_exit_add("A", "n", "B", 1, _KIND_LEVEL)
    p._api_exit_add("B", "n", "C", 1, _KIND_LEVEL)
    calls: list[str] = []

    def callback(requirement: Any, exit_: dict[str, Any]) -> bool:
        calls.append(exit_["fromuid"])
        return True

    p._api_requirement_register("game", callback)
    assert p._api_path_get("A", "C") is not None
    assert len(calls) == 1
    p._api_room_current_set("A")
    for start in (p._api_goto_start, p._api_walk_start):
        calls.clear()
        assert start("C") is True
        assert len(calls) == 1
        p._api_walk_clear()
