"""Tests for the local map: rooms_within, local_positions and the ``local`` provider (#1051)."""

import asyncio
from typing import Any

from .conftest import Harness


def _graph(rooms: list[str], exits: list[tuple[str, str, str]]) -> Any:
    from bastproxy.plugins.client.mapper.libs._graph import Exit, MapGraph

    graph = MapGraph()
    for uid in rooms:
        graph.set_room(uid)
    for fromuid, direction, touid in exits:
        graph.set_exit(Exit(fromuid, direction, touid))
    return graph


def _within(graph: Any, start: str, depth: int) -> dict[str, int]:
    from bastproxy.plugins.client.mapper.libs._graph import rooms_within

    result: dict[str, int] = rooms_within(graph, start, depth)
    return result


def _positions(rooms: list[dict[str, Any]], graph: Any, current: str) -> tuple[Any, str]:
    from bastproxy.plugins.client.mapper.libs._pages import local_positions

    return local_positions(rooms, graph, current)


def _room(uid: str, x: Any = None, y: Any = None, z: Any = 0) -> dict[str, Any]:
    return {"uid": uid, "x": x, "y": y, "z": z}


CHAIN = _graph(["a", "b", "c", "d"], [("a", "e", "b"), ("b", "e", "c"), ("c", "e", "d")])


def test_rooms_within_limits_by_depth() -> None:
    assert _within(CHAIN, "a", 0) == {"a": 0}
    assert _within(CHAIN, "a", 2) == {"a": 0, "b": 1, "c": 2}
    assert _within(CHAIN, "a", 50) == {"a": 0, "b": 1, "c": 2, "d": 3}


def test_rooms_within_skips_unexplored_and_unstored_exits() -> None:
    graph = _graph(["a", "b"], [("a", "n", "-1"), ("a", "s", "ghost"), ("a", "e", "b")])
    assert _within(graph, "a", 5) == {"a": 0, "b": 1}


def test_rooms_within_handles_cycles_and_shortest_steps() -> None:
    graph = _graph(
        ["a", "b", "c"],
        [("a", "e", "b"), ("b", "e", "c"), ("c", "w", "a"), ("b", "w", "a"), ("a", "n", "a")],
    )
    assert _within(graph, "a", 9) == {"a": 0, "b": 1, "c": 2}


def test_rooms_within_walks_across_areas_and_unknown_start() -> None:
    # areas are not part of the graph: an exit between two rooms is walked either way
    assert _within(CHAIN, "zzz", 5) == {}
    assert _within(CHAIN, "-1", 5) == {}


def test_stored_coordinates_that_fit_are_used_and_shifted() -> None:
    graph = _graph(["a", "b"], [("a", "e", "b")])
    rooms = [_room("a", 5, 7), _room("b", 9, 7)]
    positions, layout = _positions(rooms, graph, "b")
    assert layout == "stored"
    assert positions == {"a": (-4, 0, 0), "b": (0, 0, 0)}


def test_missing_coordinates_use_the_exit_layout() -> None:
    graph = _graph(["a", "b"], [("a", "e", "b")])
    positions, layout = _positions([_room("a"), _room("b")], graph, "a")
    assert layout == "exits"
    assert positions == {"a": (0, 0, 0), "b": (1, 0, 0)}


def test_colliding_coordinates_use_the_exit_layout() -> None:
    graph = _graph(["a", "b"], [("a", "n", "b")])
    positions, layout = _positions([_room("a", 1, 1), _room("b", 1, 1)], graph, "a")
    assert layout == "exits"
    assert positions == {"a": (0, 0, 0), "b": (0, -1, 0)}


def test_a_stored_contradiction_across_areas_falls_back() -> None:
    # b is stored west of a, but a's east exit leads to it
    graph = _graph(["a", "b"], [("a", "e", "b")])
    positions, layout = _positions([_room("a", 10, 10), _room("b", 3, 10)], graph, "a")
    assert layout == "exits"
    assert positions["b"] == (1, 0, 0)


def test_a_stored_z_difference_on_a_compass_exit_falls_back() -> None:
    graph = _graph(["a", "b"], [("a", "e", "b")])
    _unused, layout = _positions([_room("a", 0, 0, 0), _room("b", 1, 0, 1)], graph, "a")
    assert layout == "exits"


def test_up_down_and_custom_exits_are_not_checked_against_stored() -> None:
    graph = _graph(["a", "b", "c"], [("a", "u", "b"), ("a", "enter gate", "c")])
    rooms = [_room("a", 0, 0, 0), _room("b", 0, 0, 1), _room("c", 40, 40, 0)]
    positions, layout = _positions(rooms, graph, "a")
    assert layout == "stored"
    assert positions["b"] == (0, 0, 1)
    assert positions["c"] == (40, 40, 0)


def test_exit_layout_offsets_follow_directions_and_are_deterministic() -> None:
    graph = _graph(["a", "b", "c", "d"], [("a", "n", "b"), ("a", "se", "c"), ("a", "d", "d")])
    rooms = [_room("d"), _room("c"), _room("b"), _room("a")]
    first, _layout = _positions(rooms, graph, "a")
    again, _layout = _positions(list(reversed(rooms)), graph, "a")
    assert first == again
    assert first == {"a": (0, 0, 0), "b": (0, -1, 0), "c": (1, 1, 0), "d": (0, 0, -1)}


# the provider


def _seed(h: Harness) -> None:
    plugin = h.plugin
    plugin._api_area_add("one", "Area One")
    plugin._api_area_add("two", "Area Two")
    plugin._api_room_add({"uid": "r1", "name": "Hall", "area": "one", "terrain": "road"})
    plugin._api_room_add({"uid": "r2", "name": "Court", "area": "one"})
    plugin._api_room_add({"uid": "r3", "name": "Gate", "area": "two", "flags": ["safe"]})
    plugin._api_room_add({"uid": "r4", "name": "Far", "area": "two"})
    plugin._api_exit_add("r1", "e", "r2")
    plugin._api_exit_add("r2", "e", "r3")
    plugin._api_exit_add("r3", "e", "r4")
    plugin._api_exit_add("r1", "n", "-1")
    plugin._api_exit_add("r2", "enter hole", "ghost")
    plugin._api_exit_add("r2", "w", "r1")


def _local(h: Harness) -> Any:
    return asyncio.run(h.plugin._provider_local())


def test_local_is_null_without_a_stored_current_room(harness: Harness) -> None:
    assert _local(harness) is None
    harness.plugin.current_room = "nowhere"
    assert _local(harness) is None
    _seed(harness)
    harness.plugin.current_room = "ghost"
    assert _local(harness) is None


def test_local_shape_on_a_two_area_map(harness: Harness) -> None:
    _seed(harness)
    harness.plugin.current_room = "r2"
    data = _local(harness)
    assert data["uid"] == "r2"
    assert data["depth"] == 10
    assert data["layout"] == "exits"
    uids = [r["uid"] for r in data["rooms"]]
    assert uids == ["r2", "r1", "r3", "r4"]
    by_uid = {r["uid"]: r for r in data["rooms"]}
    assert by_uid["r2"]["pos"] == {"x": 0, "y": 0, "z": 0}
    assert by_uid["r1"]["pos"] == {"x": -1, "y": 0, "z": 0}
    assert by_uid["r4"]["pos"] == {"x": 2, "y": 0, "z": 0}
    assert [by_uid[u]["steps"] for u in uids] == [0, 1, 1, 2]
    assert by_uid["r3"]["area"] == "two"
    assert by_uid["r3"]["flags"] == ["safe"]
    assert by_uid["r1"]["terrain"] == "road"
    assert by_uid["r1"]["exits"] == [
        {"dir": "e", "touid": "r2", "unexplored": False},
        {"dir": "n", "touid": "-1", "unexplored": True},
    ]
    assert set(by_uid["r1"]) == {
        "uid",
        "name",
        "area",
        "terrain",
        "x",
        "y",
        "z",
        "flags",
        "markers",
        "exits",
        "steps",
        "pos",
    }


def test_local_asks_the_marker_callback_for_every_room(harness: Harness) -> None:
    _seed(harness)
    harness.plugin.current_room = "r1"
    harness.plugin.marker_callbacks["owner"] = lambda room: [f"m-{room['uid']}"]
    data = _local(harness)
    assert {r["uid"]: r["markers"] for r in data["rooms"]} == {
        "r1": ["m-r1"],
        "r2": ["m-r2"],
        "r3": ["m-r3"],
        "r4": ["m-r4"],
    }


def test_local_depth_follows_the_setting(harness: Harness) -> None:
    _seed(harness)
    harness.plugin.current_room = "r1"
    harness.settings["localdepth"] = 1
    data = _local(harness)
    assert data["depth"] == 1
    assert [r["uid"] for r in data["rooms"]] == ["r1", "r2"]
    harness.settings["localdepth"] = 2
    assert [r["uid"] for r in _local(harness)["rooms"]] == ["r1", "r2", "r3"]


def test_local_uses_stored_coordinates_when_they_fit(harness: Harness) -> None:
    plugin = harness.plugin
    plugin._api_room_add({"uid": "s1", "name": "A", "area": "one", "x": 3, "y": 4, "z": 0})
    plugin._api_room_add({"uid": "s2", "name": "B", "area": "one", "x": 3, "y": 2, "z": 0})
    plugin._api_exit_add("s1", "n", "s2")
    plugin.current_room = "s1"
    data = _local(harness)
    assert data["layout"] == "stored"
    assert {r["uid"]: r["pos"] for r in data["rooms"]} == {
        "s1": {"x": 0, "y": 0, "z": 0},
        "s2": {"x": 0, "y": -2, "z": 0},
    }


def _watch(h: Harness) -> list[str]:
    raised: list[str] = []
    h.plugin.web_providers = {"room", "local", "area"}

    def changed(_owner: str, name: str) -> bool:
        raised.append(name)
        return True

    h.plugin.api.table["plugins.core.web:web.provider.changed.raise"] = changed
    return raised


def test_a_move_raises_room_local_then_area(harness: Harness) -> None:
    _seed(harness)
    raised = _watch(harness)
    harness.plugin._api_room_current_set("r1")
    assert raised == ["room", "local", "area"]
    raised.clear()
    harness.plugin._api_room_current_set("r2")
    assert raised == ["room", "local"]


def test_a_write_to_another_room_raises_nothing(harness: Harness) -> None:
    _seed(harness)
    harness.plugin._api_room_current_set("r1")
    raised = _watch(harness)
    harness.plugin._api_room_flag_add("r4", "x")
    assert raised == []


def test_changing_localdepth_raises_local(harness: Harness) -> None:
    raised = _watch(harness)
    harness.plugin._eventcb_localdepth_modified()
    assert raised == ["local"]


def test_local_colors_use_the_adapter_colour(harness: Harness) -> None:
    _seed(harness)
    harness.plugin._api_terrain_color_register("game", {"road": "#0a0"})
    harness.plugin.current_room = "r1"
    assert _local(harness)["colors"]["road"] == "#0a0"


def test_local_colors_fall_back_to_the_palette(harness: Harness) -> None:
    from bastproxy.plugins.client.mapper.libs._pages import FALLBACK_PALETTE, terrain_color

    _seed(harness)
    harness.plugin.current_room = "r1"
    color = _local(harness)["colors"]["road"]
    assert color == terrain_color("road")
    assert color in FALLBACK_PALETTE


def test_local_colors_cover_the_empty_terrain(harness: Harness) -> None:
    from bastproxy.plugins.client.mapper.libs._pages import EMPTY_TERRAIN

    _seed(harness)
    harness.plugin.current_room = "r1"
    colors = _local(harness)["colors"]
    assert colors[""] == EMPTY_TERRAIN == "#222"


def test_local_colors_keys_are_the_room_terrains(harness: Harness) -> None:
    _seed(harness)
    harness.plugin._api_room_add({"uid": "r2", "name": "Court", "area": "one", "terrain": "wood"})
    harness.plugin.current_room = "r1"
    data = _local(harness)
    assert set(data["colors"]) == {r["terrain"] for r in data["rooms"]} == {"road", "wood", ""}
