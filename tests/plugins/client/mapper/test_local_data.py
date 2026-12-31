"""The added data of the ``client.mapper.local`` snapshot: notes, kinds, exits, areas (#1213)."""

import asyncio
import json
from typing import Any

import pytest

from bastproxy.plugins.client.mapper.libs._graph import Exit, MapGraph
from bastproxy.plugins.client.mapper.libs._local import (
    KIND_LIMIT,
    LOCAL_TEXT_LIMIT,
    build_rooms,
    details_text,
    is_one_way,
    linked_rooms,
    valid_kind,
)

from .conftest import Harness


def _graph(rooms: list[str], exits: list[tuple[str, str, str]]) -> MapGraph:
    graph = MapGraph()
    for uid in rooms:
        graph.set_room(uid)
    for fromuid, direction, touid in exits:
        graph.set_exit(Exit(fromuid, direction, touid))
    return graph


# the pure builder


def test_details_text_is_sorted_key_value_lines_of_non_blank_text() -> None:
    details = {"b": "second", "a": "first", "n": 5, "blank": "  ", "none": None, "lst": ["x"]}
    assert details_text(details) == "a: first\nb: second"
    assert details_text({}) == ""
    assert details_text(None) == ""
    assert details_text({"a": "  padded  "}) == "a:   padded  "


def test_details_text_and_notes_are_cut_with_an_ellipsis() -> None:
    text = details_text({"a": "x" * 800})
    assert len(text) == LOCAL_TEXT_LIMIT
    assert text.endswith("…")
    assert details_text({"a": "x" * (LOCAL_TEXT_LIMIT - 3)}) == "a: " + "x" * (LOCAL_TEXT_LIMIT - 3)


def test_valid_kind_is_one_to_thirty_two_characters_of_text() -> None:
    assert valid_kind("shop") == "shop"
    assert valid_kind("k" * KIND_LIMIT) == "k" * KIND_LIMIT
    assert valid_kind("k" * (KIND_LIMIT + 1)) is None
    for bad in ("", None, 3, ["shop"], b"shop"):
        assert valid_kind(bad) is None


def test_custom_exits_are_one_way_only_without_any_stored_exit_back() -> None:
    graph = _graph(
        ["a", "b", "c", "d"],
        [
            ("a", "e", "b"),
            ("b", "w", "a"),
            ("a", "n", "c"),
            ("a", "s", "-1"),
            ("a", "enter hole", "ghost"),
            ("a", "in", "a"),
            ("a", "up", "d"),
            ("d", "leave to a", "a"),
        ],
    )
    one_way = {e.dir: is_one_way(graph, e) for e in graph.exits_from("a")}
    assert one_way == {
        "e": False,
        "n": True,
        "s": False,
        "enter hole": False,
        "in": False,
        "up": False,
    }


def _one_way(exits: list[tuple[str, str, str]], rooms: list[str] | None = None) -> bool:
    graph = _graph(rooms or ["a", "b", "c"], exits)
    return is_one_way(graph, graph.exits_from("a")[0])


def test_a_compass_exit_is_not_one_way_when_the_opposite_leads_back() -> None:
    assert _one_way([("a", "n", "b"), ("b", "s", "a")]) is False


def test_a_compass_exit_is_one_way_when_only_another_direction_leads_back() -> None:
    assert _one_way([("a", "n", "b"), ("b", "e", "a")]) is True


def test_a_compass_exit_is_one_way_when_the_opposite_is_unexplored() -> None:
    assert _one_way([("a", "n", "b"), ("b", "s", "-1")]) is True


def test_a_compass_exit_is_one_way_when_the_opposite_leads_elsewhere() -> None:
    assert _one_way([("a", "n", "b"), ("b", "s", "c")]) is True


def test_a_compass_exit_is_one_way_when_the_opposite_is_missing() -> None:
    assert _one_way([("a", "n", "b")]) is True


def test_a_compass_self_loop_is_one_way_unless_the_opposite_also_leads_there() -> None:
    assert _one_way([("a", "n", "a")]) is True
    assert _one_way([("a", "n", "a"), ("a", "s", "a")]) is False


def test_a_custom_self_loop_is_not_one_way() -> None:
    assert _one_way([("a", "in", "a")]) is False


def test_a_custom_exit_is_one_way_only_without_a_stored_way_back() -> None:
    assert _one_way([("a", "portal", "b")]) is True
    assert _one_way([("a", "portal", "b"), ("b", "n", "a")]) is False
    assert _one_way([("a", "portal", "b"), ("b", "back", "a")]) is False


@pytest.mark.parametrize(
    ("direction", "opposite"),
    [("n", "s"), ("s", "n"), ("e", "w"), ("w", "e"), ("u", "d"), ("d", "u")],
)
def test_each_compass_direction_needs_its_opposite_back(direction: str, opposite: str) -> None:
    other = next(d for d in "nsewud" if d not in (direction, opposite))
    assert _one_way([("a", direction, "b"), ("b", opposite, "a")]) is False
    assert _one_way([("a", direction, "b"), ("b", other, "a")]) is True
    assert _one_way([("a", direction, "b"), ("b", opposite, "c")]) is True
    assert _one_way([("a", direction, "b")]) is True


def test_exits_from_anywhere_do_not_count_as_a_way_back() -> None:
    graph = _graph(["a", "b"], [("a", "e", "b"), ("*", "portal a", "a")])
    assert is_one_way(graph, graph.exits_from("a")[0]) is True


def test_linked_rooms_adds_the_stored_destinations() -> None:
    graph = _graph(["a", "b", "c"], [("a", "e", "b"), ("a", "n", "-1"), ("a", "s", "ghost")])
    assert linked_rooms(graph, ["a"]) == frozenset({"a", "b"})
    assert linked_rooms(graph, []) == frozenset()


def test_build_rooms_sorts_and_leaves_sparse_keys_out_of_a_plain_room() -> None:
    graph = _graph(["a", "b"], [("a", "e", "b"), ("b", "w", "a")])
    rooms: list[dict[str, Any]] = [
        {"uid": uid, "name": uid, "area": "", "terrain": "", "x": None, "y": None, "z": 0}
        | {"flags": [], "details": {}}
        for uid in ("b", "a")
    ]
    items, layout = build_rooms(
        rooms,
        graph,
        "a",
        {"a": 0, "b": 1},
        {"a": [], "b": []},
        {},
        {},
        frozenset(),
    )
    assert layout == "exits"
    assert [i["uid"] for i in items] == ["a", "b"]
    assert set(items[0]) == {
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
    assert items[0]["exits"] == [{"dir": "e", "touid": "b", "unexplored": False}]


# the snapshot


def _seed(h: Harness) -> None:
    plugin = h.plugin
    plugin._api_area_add("one", "Area One")
    plugin._api_area_add("two")
    plugin._api_room_add({"uid": "r1", "name": "Hall", "area": "one", "terrain": "road"})
    plugin._api_room_add(
        {"uid": "r2", "name": "Court", "area": "one", "details": {"owner": "the guild", "n": 3}}
    )
    plugin._api_room_add({"uid": "r3", "name": "Gate", "area": "two"})
    plugin._api_room_add({"uid": "r4", "name": "Yard"})
    plugin._api_exit_add("r1", "e", "r2")
    plugin._api_exit_add("r2", "w", "r1")
    plugin._api_exit_add("r2", "e", "r3")
    plugin._api_exit_add("r3", "e", "r4", 1, {"level": 50})
    plugin._api_exit_add("r3", "n", "-1")


def _local(h: Harness, uid: str | None = None) -> Any:
    if uid is None:
        return asyncio.run(h.plugin._provider_local())
    return asyncio.run(h.plugin._local_map(uid))


def _by_uid(data: Any) -> dict[str, Any]:
    return {r["uid"]: r for r in data["rooms"]}


def test_area_and_areas_name_the_areas_among_the_rooms(harness: Harness) -> None:
    _seed(harness)
    harness.plugin.current_room = "r2"
    data = _local(harness)
    assert data["area"] == {"uid": "one", "name": "Area One"}
    assert data["areas"] == {"one": "Area One", "two": ""}


def test_area_is_null_for_a_room_without_one(harness: Harness) -> None:
    _seed(harness)
    harness.plugin.current_room = "r4"
    data = _local(harness)
    assert data["area"] is None
    assert data["areas"] == {}


def test_an_area_without_a_stored_name_is_an_empty_name(harness: Harness) -> None:
    harness.plugin._api_room_add({"uid": "x", "name": "X", "area": "unlisted"})
    harness.plugin.current_room = "x"
    data = _local(harness)
    assert data["area"] == {"uid": "unlisted", "name": ""}
    assert data["areas"] == {"unlisted": ""}


def test_a_plain_map_has_no_sparse_keys(harness: Harness) -> None:
    _seed(harness)
    harness.plugin.current_room = "r1"
    for room in _local(harness)["rooms"]:
        for key in ("note", "kind", "locked", "has_requirement", "one_way"):
            assert key not in room
        assert ("details" in room) == (room["uid"] == "r2")
        if room["uid"] != "r3":
            for exit_ in room["exits"]:
                assert not {"locked", "has_requirement"} & set(exit_)


def test_note_and_details_are_sent_and_cut(harness: Harness) -> None:
    _seed(harness)
    harness.plugin.current_room = "r1"
    harness.plugin._api_room_note_set("r1", "mind the step")
    harness.plugin._api_room_note_set("r3", "n" * 900)
    rooms = _by_uid(_local(harness))
    assert rooms["r1"]["note"] == "mind the step"
    assert rooms["r2"]["details"] == "owner: the guild"
    assert len(rooms["r3"]["note"]) == LOCAL_TEXT_LIMIT
    assert rooms["r3"]["note"].endswith("…")
    assert "note" not in rooms["r2"]


def test_a_removed_note_is_not_sent(harness: Harness) -> None:
    _seed(harness)
    harness.plugin.current_room = "r1"
    harness.plugin._api_room_note_set("r1", "x")
    harness.plugin._api_room_note_remove("r1")
    assert "note" not in _by_uid(_local(harness))["r1"]


def test_one_way_exits_are_marked(harness: Harness) -> None:
    _seed(harness)
    harness.plugin.current_room = "r1"
    rooms = _by_uid(_local(harness))
    assert rooms["r1"]["exits"] == [{"dir": "e", "touid": "r2", "unexplored": False}]
    assert {e["dir"]: e for e in rooms["r2"]["exits"]} == {
        "e": {"dir": "e", "touid": "r3", "unexplored": False, "one_way": True},
        "w": {"dir": "w", "touid": "r1", "unexplored": False},
    }


def test_requirements_are_flagged_without_a_callback_and_never_sent_raw(
    harness: Harness,
) -> None:
    _seed(harness)
    harness.plugin.current_room = "r3"
    data = _local(harness)
    exit_ = next(e for e in _by_uid(data)["r3"]["exits"] if e["dir"] == "e")
    assert exit_ == {
        "dir": "e",
        "touid": "r4",
        "unexplored": False,
        "has_requirement": True,
        "one_way": True,
    }
    assert "level" not in json.dumps(data)


def test_locked_follows_the_requirement_callback(harness: Harness) -> None:
    _seed(harness)
    harness.plugin.current_room = "r3"
    asked: list[Any] = []

    def callback(requirement: Any, _exit: dict[str, Any]) -> bool:
        asked.append(requirement)
        return bool(requirement["level"] <= 10)

    harness.plugin.requirement_callbacks["owner"] = callback
    exit_ = next(e for e in _by_uid(_local(harness))["r3"]["exits"] if e["dir"] == "e")
    assert exit_["locked"] is True
    assert exit_["has_requirement"] is True
    assert asked == [{"level": 50}]
    harness.plugin.requirement_callbacks["owner"] = lambda *_a: True
    exit_ = next(e for e in _by_uid(_local(harness))["r3"]["exits"] if e["dir"] == "e")
    assert "locked" not in exit_
    assert exit_["has_requirement"] is True


def test_a_raising_requirement_callback_locks_the_exit_and_logs(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    _seed(harness)
    harness.plugin.current_room = "r3"

    def boom(_requirement: Any, _exit: dict[str, Any]) -> bool:
        raise RuntimeError("no")

    harness.plugin.requirement_callbacks["owner"] = boom
    with caplog.at_level("ERROR"):
        exit_ = next(e for e in _by_uid(_local(harness))["r3"]["exits"] if e["dir"] == "e")
    assert exit_["locked"] is True
    assert "requirement callback failed" in caplog.text


# kinds


def _kinds(data: Any) -> dict[str, Any]:
    return {uid: room.get("kind") for uid, room in _by_uid(data).items()}


def test_kind_comes_from_the_callback(harness: Harness) -> None:
    _seed(harness)
    harness.plugin.current_room = "r1"
    seen: list[str] = []

    def callback(room: dict[str, Any]) -> str | None:
        seen.append(room["uid"])
        return {"r1": "shop", "r2": "", "r3": None}.get(room["uid"], "healer")

    harness.plugin.kind_callbacks["owner"] = callback
    assert _kinds(_local(harness)) == {"r1": "shop", "r2": None, "r3": None, "r4": "healer"}
    assert sorted(seen) == ["r1", "r2", "r3", "r4"]


def test_no_kind_callback_means_no_kind(harness: Harness) -> None:
    _seed(harness)
    harness.plugin.current_room = "r1"
    assert set(_kinds(_local(harness)).values()) == {None}


@pytest.mark.parametrize("bad", [5, ["shop"], "k" * (KIND_LIMIT + 1), b"shop"])
def test_an_invalid_kind_gives_none_and_one_error(
    harness: Harness, caplog: pytest.LogCaptureFixture, bad: Any
) -> None:
    _seed(harness)
    harness.plugin.current_room = "r1"
    harness.plugin.kind_callbacks["owner"] = lambda _room: bad
    with caplog.at_level("ERROR"):
        kinds = _kinds(_local(harness))
    assert set(kinds.values()) == {None}
    assert len([r for r in caplog.records if "kind" in r.getMessage()]) == 1


def test_a_raising_kind_callback_gives_none_and_one_error(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    _seed(harness)
    harness.plugin.current_room = "r1"

    def callback(room: dict[str, Any]) -> str:
        if room["uid"] == "r1":
            return "shop"
        raise RuntimeError("no")

    harness.plugin.kind_callbacks["owner"] = callback
    with caplog.at_level("ERROR"):
        kinds = _kinds(_local(harness))
    assert kinds == {"r1": "shop", "r2": None, "r3": None, "r4": None}
    assert len([r for r in caplog.records if "kind callback failed" in r.getMessage()]) == 1


# refresh


def _watch(h: Harness) -> list[str]:
    raised: list[str] = []
    h.plugin.web_providers = {"room", "local", "area"}

    def changed(_owner: str, name: str) -> bool:
        raised.append(name)
        return True

    h.plugin.api.table["plugins.core.web:web.provider.changed.raise"] = changed
    return raised


def test_kind_register_unregister_and_unload_raise_local(harness: Harness) -> None:
    raised = _watch(harness)
    harness.plugin._api_room_kind_register("owner", lambda _room: "shop")
    assert raised == ["local"]
    harness.plugin._api_room_kind_unregister("owner")
    assert raised == ["local", "local"]
    harness.plugin._api_room_kind_unregister("owner")
    assert raised == ["local", "local"]
    harness.plugin._api_room_kind_register("owner", lambda _room: "shop")
    raised.clear()
    harness.plugin.api.table["plugins.core.events:event.current.record.get"] = lambda: {
        "plugin_id": "owner"
    }
    harness.plugin._eventcb_plugin_unloaded()
    assert raised == ["local"]
    assert harness.plugin.kind_callbacks == {}


def _tracked(h: Harness) -> list[str]:
    _seed(h)
    h.plugin.current_room = "r1"
    _local(h, None)
    return _watch(h)


def test_writes_to_the_rooms_of_the_snapshot_raise_local_only(harness: Harness) -> None:
    raised = _tracked(harness)
    plugin = harness.plugin
    plugin._api_room_note_set("r2", "n")
    assert raised == ["local"]
    plugin._api_room_note_remove("r2")
    plugin._api_room_flag_add("r3", "safe")
    plugin._api_exit_add("r2", "s", "r3")
    plugin._api_exit_remove("r2", "s")
    assert raised == ["local"] * 5
    raised.clear()
    plugin._api_room_note_remove("r2")
    assert raised == []


def test_a_destination_outside_the_snapshot_is_tracked_for_one_way(harness: Harness) -> None:
    _seed(harness)
    harness.plugin.current_room = "r1"
    harness.settings["localdepth"] = 1
    data = _local(harness, None)
    assert [r["uid"] for r in data["rooms"]] == ["r1", "r2"]
    raised = _watch(harness)
    harness.plugin._api_exit_add("r3", "w", "r2")
    assert raised == ["local"]
    raised.clear()
    harness.plugin._api_room_flag_add("r4", "x")
    assert raised == []


def test_writes_before_any_snapshot_or_outside_it_raise_nothing(harness: Harness) -> None:
    _seed(harness)
    harness.plugin.current_room = "r1"
    raised = _watch(harness)
    harness.plugin._api_room_note_set("r2", "n")
    assert raised == []
    harness.settings["localdepth"] = 1
    _local(harness, None)
    harness.plugin._api_room_flag_add("r4", "x")
    assert raised == []


def test_a_preview_does_not_change_what_is_tracked(harness: Harness) -> None:
    raised = _tracked(harness)
    before = harness.plugin.local_rooms
    _local(harness, "r4")
    assert harness.plugin.local_rooms == before
    harness.plugin._api_room_flag_add("r4", "x")
    assert raised == ["local"]  # r4 is a destination of r3, so it is tracked from r1's snapshot


def test_area_changes_raise_local_when_the_area_is_included(harness: Harness) -> None:
    raised = _tracked(harness)
    plugin = harness.plugin
    plugin._api_area_add("one", "Area One")
    assert "local" not in raised
    plugin._api_area_add("one", "Renamed")
    assert raised.count("local") == 1
    plugin._api_area_add("elsewhere", "Not shown")
    assert raised.count("local") == 1


def test_removing_an_included_area_raises_local(harness: Harness) -> None:
    raised = _tracked(harness)
    harness.plugin._api_area_add("far", "Far")
    harness.plugin._api_room_add({"uid": "f1", "name": "F", "area": "far"})
    assert harness.plugin._api_area_remove("far") == 1
    assert "local" not in raised
    harness.plugin._api_area_remove("two")
    assert "local" in raised


def test_an_unavailable_current_room_clears_the_tracking(harness: Harness) -> None:
    _tracked(harness)
    assert harness.plugin.local_rooms
    harness.plugin.current_room = None
    assert _local(harness, None) is None
    assert harness.plugin.local_rooms == frozenset()
    assert harness.plugin.local_areas == {}


def test_every_new_key_together(harness: Harness) -> None:
    plugin = harness.plugin
    plugin._api_area_add("market", "Market Square")
    plugin._api_room_add({"uid": "100", "name": "Fountain", "area": "market", "terrain": "city"})
    plugin._api_room_add(
        {
            "uid": "101",
            "name": "Armoury",
            "area": "market",
            "terrain": "inside",
            "details": {"owner": "Brenna"},
        }
    )
    plugin._api_room_add({"uid": "102", "name": "Cellar", "area": "market", "terrain": "inside"})
    plugin._api_exit_add("100", "n", "101")
    plugin._api_exit_add("101", "s", "100")
    plugin._api_exit_add("101", "down", "102", 1, {"key": "cellar"})
    plugin._api_room_note_set("101", "Buy a spare sword here.")
    plugin.kind_callbacks["demo"] = lambda room: "shop" if room["uid"] == "101" else None
    plugin.requirement_callbacks["demo"] = lambda _req, _exit: False
    plugin.current_room = "100"
    data = _local(harness)
    rooms = _by_uid(data)
    assert rooms["101"]["kind"] == "shop"
    down = next(e for e in rooms["101"]["exits"] if e["dir"] == "down")
    assert down == {
        "dir": "down",
        "touid": "102",
        "unexplored": False,
        "has_requirement": True,
        "locked": True,
        "one_way": True,
    }


def test_notes_and_area_names_cover_more_than_one_chunk_of_uids(harness: Harness) -> None:
    store = harness.plugin.store
    for index in range(1200):
        store.add_area(f"a{index}", f"Area {index}", [], {})
        store.set_note(f"r{index}", f"note {index}")
    uids = [f"r{index}" for index in range(1200)] + ["no-note"]
    notes = store.get_notes(uids)
    assert len(notes) == 1200
    assert notes["r1199"] == "note 1199"
    names = store.area_names([f"a{index}" for index in range(1200)] + ["no-area"])
    assert len(names) == 1200
    assert names["a1199"] == "Area 1199"
    assert store.get_notes([]) == {}
    assert store.area_names([]) == {}
