"""Tests for the mapper graph and pathfinder."""

from collections.abc import Callable
from typing import Any

from bastproxy.plugins.client.mapper.libs._graph import (
    ASSUMED_EXTRA_COST,
    AssumedExits,
    Exit,
    MapGraph,
    find_distances,
    find_path,
    requirement_key,
    speedwalk,
    verdict_key,
)


def _graph() -> MapGraph:
    graph = MapGraph()
    for uid in "ABCDEF":
        graph.set_room(uid, ["noportal"] if uid == "B" else [])
    for exit_ in (
        Exit("A", "n", "B"),
        Exit("B", "n", "C"),
        Exit("A", "enter portal", "C", 5),
        Exit("C", "e", "D"),
        Exit("D", "e", "E", 1, {"level": 50}),
        Exit("A", "s", "E", 10),
        Exit("*", "portal f", "F"),
        Exit("**", "recall", "A"),
        Exit("E", "w", "-1"),
    ):
        graph.set_exit(exit_)
    return graph


def _allow(_: Exit) -> bool:
    return True


def _path(
    start: str,
    target: str,
    allowed: Callable[[Exit], bool] = _allow,
    depth: int = 300,
    graph: MapGraph | None = None,
) -> tuple[int, list[str]] | None:
    result = find_path(graph or _graph(), start, target, max_depth=depth, allowed=allowed)
    return None if result is None else (result.cost, [s.dir for s in result.steps])


def test_cheapest_path_wins() -> None:
    """A to C goes through B (cost 2), not the portal (5)."""
    assert _path("A", "C") == (2, ["n", "n"])


def test_requirement_blocks_and_allows() -> None:
    """A blocked exit falls back to the costly route; an allowed one is used."""
    blocked = _path("A", "E", allowed=lambda e: e.requirement is None)
    assert blocked == (10, ["s"])
    assert _path("A", "E") == (4, ["n", "n", "e", "e"])


def test_anywhere_exit_has_fromuid_star() -> None:
    """F is reached through the exit from anywhere."""
    result = find_path(_graph(), "A", "F", max_depth=5, allowed=_allow)
    assert result is not None
    assert [(s.fromuid, s.dir) for s in result.steps] == [("*", "portal f")]


def test_noportal_room_cannot_use_portals() -> None:
    """From B the portal is blocked, so the path leaves B first."""
    result = find_path(_graph(), "B", "F", max_depth=5, allowed=_allow)
    assert result is not None
    assert [s.dir for s in result.steps] == ["n", "portal f"]
    assert _path("B", "F", depth=1) is None


def test_norecall_room_cannot_recall() -> None:
    """A norecall room blocks the ** exits; another room can recall."""
    graph = _graph()
    graph.set_room("D", ["norecall"])
    assert _path("D", "A", depth=1, graph=graph) is None
    assert _path("D", "A", graph=graph) == (2, ["e", "recall"])
    assert _path("C", "A", graph=graph) == (1, ["recall"])


def test_anywhere_exits_checked_once_per_search() -> None:
    """The exits from anywhere are relaxed from one room, not from every room."""
    seen: list[str] = []

    def counting(exit_: Exit) -> bool:
        seen.append(exit_.fromuid)
        return True

    assert _path("A", "zz", allowed=counting) is None
    assert seen.count("*") == 1
    assert seen.count("**") == 1


def test_anywhere_exits_from_first_room_that_may_use_them() -> None:
    """A noportal start does not use up the portals; the next room relaxes them."""
    graph = _graph()
    graph.set_exit(Exit("*", "portal far", "C", 1))
    graph.set_exit(Exit("B", "n", "C", 9))
    # B is noportal: recall to A, then the portal from A.
    assert _path("B", "C", graph=graph) == (2, ["recall", "portal far"])


def test_unknown_start_uses_anywhere_exits() -> None:
    """A start that is not in the graph still has the anywhere exits."""
    assert _path("zzz", "F") == (1, ["portal f"])


def test_depth_limit() -> None:
    """The depth limit bounds the search."""
    assert _path("A", "E", depth=3) == (10, ["s"])
    assert _path("A", "E", depth=0) is None
    assert _path("A", "A", depth=0) == (0, [])


def test_start_is_target_and_unreachable() -> None:
    """The same room costs nothing; unreachable gives None; -1 exits are not used."""
    assert _path("A", "A") == (0, [])
    assert _path("E", "A", allowed=lambda e: e.dir != "recall") is None
    graph = _graph()
    graph.set_exit(Exit("E", "w", "-1"))
    assert _path("E", "E2", graph=graph) is None
    assert _path("E", "D", allowed=lambda e: e.dir != "recall", graph=graph) is None


def test_remove_room_and_exit() -> None:
    """Removing a room removes the exits to it."""
    graph = _graph()
    graph.remove_room("B")
    assert _path("A", "C", graph=graph) == (5, ["enter portal"])
    graph.remove_exit("A", "enter portal")
    assert _path("A", "C", graph=graph) is None
    assert not graph.has_room("B")


def test_exit_to_dict() -> None:
    """to_dict has the documented keys."""
    assert Exit("A", "n", "B", 2, {"x": 1}).to_dict() == {
        "fromuid": "A",
        "touid": "B",
        "dir": "n",
        "cost": 2,
        "requirement": {"x": 1},
    }


def _small_graph() -> MapGraph:
    g = MapGraph()
    for uid in "ABC":
        g.set_room(uid)
    g.set_exit(Exit("A", "n", "B"))
    g.set_exit(Exit("B", "n", "C", 1, {"level": 5}))
    return g


def test_freeze_shares_until_write() -> None:
    """A view shares the dicts until the original is written to."""
    g = _small_graph()
    view = g.freeze()
    assert view._flags is g._flags
    before = view.snapshot()
    g.set_room("D")
    assert view._flags is not g._flags
    assert view.snapshot() == before


def test_frozen_view_unchanged_by_every_write() -> None:
    """set_exit, remove_exit and remove_room leave a view alone."""
    for write in (
        lambda g: g.set_exit(Exit("A", "s", "C")),
        lambda g: g.set_exit(Exit("A", "n", "C")),
        lambda g: g.remove_exit("A", "n"),
        lambda g: g.remove_room("B"),
    ):
        g = _small_graph()
        view = g.freeze()
        before = view.snapshot()
        write(g)
        assert view.snapshot() == before
        assert g.snapshot() != before
        found = find_path(view, "A", "C", max_depth=9, allowed=lambda _e: True)
        assert found is not None
        assert found.cost == 2


def test_two_freezes_stay_intact() -> None:
    """Views taken at different times keep their own state."""
    g = _small_graph()
    first = g.freeze()
    g.set_exit(Exit("A", "s", "C"))
    second = g.freeze()
    g.remove_room("C")
    assert "s" in {e.dir for e in second.exits_from("A")}
    assert "s" not in {e.dir for e in first.exits_from("A")}
    assert second.has_room("C")
    assert first.has_room("C")


def test_requirement_index() -> None:
    """The index keeps one entry per distinct requirement, even after removal."""
    g = _small_graph()
    g.set_exit(Exit("A", "e", "C", 1, {"level": 5}))
    g.set_exit(Exit("A", "w", "C", 1, {"level": 9}))
    assert len(g.requirements()) == 2
    g.remove_room("C")
    assert len(g.requirements()) == 2
    assert requirement_key({"a": 1, "b": 2}) == requirement_key({"b": 2, "a": 1})


def test_portals_option_blocks_the_exits_from_anywhere() -> None:
    """With portals off the ``*`` exits are never used; the default uses them (#798)."""
    graph = _graph()
    assert _path("A", "F", graph=graph) == (1, ["portal f"])
    result = find_path(graph, "A", "F", max_depth=300, allowed=_allow, portals=False)
    assert result is None


def test_recalls_option_blocks_the_exits_from_anywhere_else() -> None:
    """With recalls off the ``**`` exits are never used, and portals stay on (#798)."""
    graph = _graph()
    assert _path("E", "A", graph=graph) == (1, ["recall"])
    assert find_path(graph, "E", "A", max_depth=300, allowed=_allow, recalls=False) is None
    result = find_path(graph, "E", "A", max_depth=300, allowed=_allow, portals=False)
    assert result is not None
    assert [s.dir for s in result.steps] == ["recall"]


def test_speedwalk_compresses_runs() -> None:
    """A run of plain directions becomes a count and a short direction (#799)."""
    assert speedwalk(["n", "n", "n", "e", "e"], "|") == "3n2e"
    assert speedwalk(["north", "north"], "|") == "2n"
    assert speedwalk(["northeast", "n", "n"], "|") == "ne2n"


def test_speedwalk_custom_exit_is_its_own_segment() -> None:
    """A custom exit is joined to the runs with the separator (#799)."""
    steps = ["n", "n", "enter portal", "e", "e", "s"]
    assert speedwalk(steps, "|") == "2n|enter portal|2es"
    assert speedwalk(steps, ";") == "2n;enter portal;2es"


def test_speedwalk_single_and_empty() -> None:
    """A single step stays bare and an empty path gives an empty string (#799)."""
    assert speedwalk(["n"], "|") == "n"
    assert speedwalk([], "|") == ""
    assert speedwalk([Exit("A", "n", "B"), Exit("B", "n", "C")], "|") == "2n"


# ---- exit preference on an equal cost (#896) ----


def _is_open(exit_: Exit) -> bool:
    return exit_.dir.startswith("open")


def _tie_graph(cexit_first: bool, plain_cost: int = 1, cexit_cost: int = 1) -> MapGraph:
    """G reaches W by a plain ``w`` and a cexit ``open w;w``; W -n-> X."""
    graph = MapGraph()
    for uid in "GWX":
        graph.set_room(uid)
    exits = [Exit("G", "w", "W", plain_cost), Exit("G", "open w;w", "W", cexit_cost)]
    if cexit_first:
        exits.reverse()
    for exit_ in (*exits, Exit("W", "n", "X")):
        graph.set_exit(exit_)
    return graph


def _tie_dirs(graph: MapGraph, preferred: Callable[[Exit], bool] | None) -> list[str]:
    result = find_path(graph, "G", "X", max_depth=300, allowed=_allow, preferred=preferred)
    assert result is not None
    return [s.dir for s in result.steps]


def test_preferred_exit_wins_whatever_the_storage_order() -> None:
    """On an equal cost the preferred exit is taken, plain stored first or last."""
    for cexit_first in (True, False):
        graph = _tie_graph(cexit_first)
        assert _tie_dirs(graph, _is_open) == ["open w;w", "n"]


def test_no_preference_keeps_the_first_stored_exit() -> None:
    """With no callback the first stored exit wins, as before."""
    assert _tie_dirs(_tie_graph(cexit_first=False), None) == ["w", "n"]
    assert _tie_dirs(_tie_graph(cexit_first=True), None) == ["open w;w", "n"]


def test_cheaper_plain_beats_costlier_preferred() -> None:
    """A lower cost still wins over a preferred exit."""
    for cexit_first in (True, False):
        graph = _tie_graph(cexit_first, plain_cost=1, cexit_cost=2)
        assert _tie_dirs(graph, _is_open) == ["w", "n"]


def test_preference_does_not_beat_fewer_steps() -> None:
    """A preferred last exit of a longer path does not beat the shorter path."""
    graph = MapGraph()
    for uid in "SMT":
        graph.set_room(uid)
    graph.set_exit(Exit("S", "short", "T", 2))
    graph.set_exit(Exit("S", "a", "M"))
    graph.set_exit(Exit("M", "open b", "T"))
    result = find_path(graph, "S", "T", max_depth=300, allowed=_allow, preferred=_is_open)
    assert result is not None
    assert [s.dir for s in result.steps] == ["short"]


def test_parallel_index_follows_the_exits() -> None:
    """The index lists exits that share a known destination, and tracks every change."""
    graph = _tie_graph(cexit_first=False)
    assert {e.dir for e in graph.parallel_exits()} == {"w", "open w;w"}
    graph.set_exit(Exit("G", "open w;w", "X"))  # re-pointed
    assert graph.parallel_exits() == []
    graph.set_exit(Exit("G", "open w;w", "W"))
    graph.remove_exit("G", "w")
    assert graph.parallel_exits() == []
    graph.set_exit(Exit("G", "w", "W"))
    graph.remove_room("W")
    assert graph.parallel_exits() == []
    graph.set_exit(Exit("G", "a", "-1"))
    graph.set_exit(Exit("G", "b", "-1"))
    assert graph.parallel_exits() == []  # unexplored exits are not parallel
    graph.set_exit(Exit("*", "p1", "G"))
    graph.set_exit(Exit("*", "p2", "G"))
    assert {e.dir for e in graph.parallel_exits()} == {"p1", "p2"}
    graph.remove_room("G")
    assert graph.parallel_exits() == []


def test_frozen_view_keeps_its_parallel_index() -> None:
    """A write after freeze does not change the view's index."""
    graph = _tie_graph(cexit_first=False)
    view = graph.freeze()
    graph.remove_exit("G", "w")
    assert graph.parallel_exits() == []
    assert {e.dir for e in view.parallel_exits()} == {"w", "open w;w"}


# ---- assumed exits (#905) ----


def _grid(walls: frozenset[str] = frozenset(), width: int = 5, height: int = 3) -> AssumedExits:
    def provider(uid: str) -> list[dict[str, Any]]:
        x, y = int(uid[1]), int(uid[2])
        steps = {"e": (1, 0), "w": (-1, 0), "n": (0, -1), "s": (0, 1)}
        return [
            {"dir": d, "touid": f"c{x + dx}{y + dy}"}
            for d, (dx, dy) in steps.items()
            if 0 <= x + dx < width and 0 <= y + dy < height and f"c{x + dx}{y + dy}" not in walls
        ]

    return AssumedExits(provider)


def _grid_graph() -> MapGraph:
    """The two end cells are stored; each has exits to unexplored rooms."""
    graph = MapGraph()
    for uid in ("c00", "c40"):
        graph.set_room(uid)
    for direction in ("e", "s"):
        graph.set_exit(Exit("c00", direction))
    for direction in ("w", "s"):
        graph.set_exit(Exit("c40", direction))
    return graph


def _assumed_path(
    graph: MapGraph,
    start: str,
    target: str,
    assumed: Callable[[str], list[Exit]] | None,
    allowed: Callable[[Exit], bool] = _allow,
    depth: int = 300,
) -> tuple[int, list[str], list[bool]] | None:
    result = find_path(graph, start, target, max_depth=depth, allowed=allowed, assumed=assumed)
    if result is None:
        return None
    return result.cost, [s.dir for s in result.steps], [s.assumed for s in result.steps]


def test_assumed_path_crosses_unstored_cells() -> None:
    """A path runs over cells the graph never stored, each step marked assumed."""
    found = _assumed_path(_grid_graph(), "c00", "c40", _grid())
    assert found == (4 * (1 + ASSUMED_EXTRA_COST), ["e"] * 4, [True] * 4)


def test_assumed_exit_dict_has_the_assumed_key_only_when_assumed() -> None:
    """to_dict adds assumed for an assumed exit, and stored exits are unchanged."""
    result = find_path(_grid_graph(), "c00", "c40", max_depth=300, allowed=_allow, assumed=_grid())
    assert result is not None
    assert result.steps[0].to_dict()["assumed"] is True
    assert "assumed" not in Exit("A", "n", "B").to_dict()
    assert set(Exit("A", "n", "B").to_dict()) == {"fromuid", "touid", "dir", "cost", "requirement"}


def test_assumed_path_goes_around_a_wall() -> None:
    """The provider leaves out an impassable cell, so the search detours."""
    found = _assumed_path(_grid_graph(), "c00", "c40", _grid(frozenset({"c20"})))
    assert found is not None
    cost, dirs, _flags = found
    assert dirs.count("e") == 4
    assert len(dirs) == 6
    assert cost == 6 * (1 + ASSUMED_EXTRA_COST)


def test_assumed_path_none_when_walled_off() -> None:
    """A wall across the grid leaves no path."""
    walls = frozenset({"c20", "c21", "c22"})
    assert _assumed_path(_grid_graph(), "c00", "c40", _grid(walls)) is None


def test_stored_route_of_equal_cost_beats_fewer_assumed_steps() -> None:
    """One assumed step costs 2, as does two stored steps; the stored route wins."""
    graph = MapGraph()
    for uid in ("S", "M", "T"):
        graph.set_room(uid)
    graph.set_exit(Exit("S", "a", "M"))
    graph.set_exit(Exit("M", "b", "T"))
    graph.set_exit(Exit("S", "x"))
    extra = AssumedExits(lambda uid: [{"dir": "x", "touid": "T"}] if uid == "S" else [])
    assert _assumed_path(graph, "S", "T", extra) == (2, ["a", "b"], [False, False])


def test_cheaper_stored_route_wins_and_cheaper_assumed_route_wins() -> None:
    """The lower total cost wins whichever kind of step makes it."""
    graph = MapGraph()
    for uid in ("S", "M", "T"):
        graph.set_room(uid)
    graph.set_exit(Exit("S", "x"))
    extra = AssumedExits(lambda uid: [{"dir": "x", "touid": "T", "cost": 0}] if uid == "S" else [])
    graph.set_exit(Exit("S", "a", "M", 1))
    graph.set_exit(Exit("M", "b", "T", 1))
    assert _assumed_path(graph, "S", "T", extra) == (1, ["x"], [True])
    graph.set_exit(Exit("S", "a", "T", 1))
    assert _assumed_path(graph, "S", "T", extra) == (1, ["a"], [False])


def test_equal_cost_equal_assumed_steps_prefers_fewer_steps() -> None:
    """With no assumed step on either route, the fewer-steps rule of find_path holds."""
    graph = MapGraph()
    for uid in ("S", "M", "T"):
        graph.set_room(uid)
    graph.set_exit(Exit("S", "a", "M", 1))
    graph.set_exit(Exit("M", "b", "T", 1))
    graph.set_exit(Exit("S", "c", "T", 2))
    extra = AssumedExits(lambda uid: [])
    assert _assumed_path(graph, "S", "T", extra) == (2, ["c"], [False])


def _merge_graph() -> MapGraph:
    graph = MapGraph()
    graph.set_room("X")
    graph.set_exit(Exit("X", "n", "Y"))
    graph.set_exit(Exit("X", "e"))
    return graph


def _merge_provider(uid: str) -> list[dict[str, Any]]:
    if uid != "X":
        return []
    return [
        {"dir": "n", "touid": "Z"},
        {"dir": "e", "touid": "W"},
        {"dir": "s", "touid": "V"},
    ]


def test_stored_room_uses_an_assumed_exit_only_for_an_unexplored_stored_exit() -> None:
    """From a stored room, only the exit stored as unexplored is replaced."""
    graph = _merge_graph()
    extra = AssumedExits(_merge_provider)
    assert _assumed_path(graph, "X", "W", extra) == (2, ["e"], [True])
    assert _assumed_path(graph, "X", "Z", extra) is None  # n is stored, to Y
    assert _assumed_path(graph, "X", "V", extra) is None  # no stored s exit
    assert _assumed_path(graph, "X", "Y", extra) == (1, ["n"], [False])


def test_unstored_start_uses_every_assumed_exit() -> None:
    """A node the graph does not store takes all the provider's exits."""
    extra = AssumedExits(_merge_provider)
    assert _assumed_path(MapGraph(), "X", "V", extra) == (2, ["s"], [True])


def test_assumed_exits_are_filtered_by_allowed_blocked_and_depth() -> None:
    """The allowed filter and max_depth apply to assumed steps too."""
    graph = _grid_graph()
    assert _assumed_path(graph, "c00", "c40", _grid(), allowed=lambda e: e.fromuid != "c00") is None
    assert _assumed_path(graph, "c00", "c40", _grid(), depth=3) is None
    assert _assumed_path(graph, "c00", "c40", _grid(), depth=4) is not None


def test_no_assumed_exits_leaves_the_search_unchanged() -> None:
    """With assumed=None the stored-only results are the same as before."""
    assert _path("A", "E") == (4, ["n", "n", "e", "e"])
    graph = _grid_graph()
    assert _assumed_path(graph, "c00", "c40", None) is None


def test_assumed_exits_validates_items_and_never_raises() -> None:
    """Bad items are dropped and counted; a raising provider keeps its first error."""
    items: list[Any] = [
        {"dir": "e", "touid": "b"},
        {"dir": "w", "touid": "b", "cost": 0},
        {"dir": "n", "touid": "-1"},
        {"dir": "s", "touid": "*"},
        {"dir": "u", "touid": "**"},
        {"dir": "d", "touid": "a"},
        {"dir": "x", "touid": "b", "cost": True},
        {"dir": "y", "touid": "b", "cost": -1},
        {"dir": "", "touid": "b"},
        {"dir": "z", "touid": 5},
        "junk",
    ]
    wrapped = AssumedExits(lambda _uid: items)
    exits = wrapped("a")
    assert [(e.dir, e.cost, e.assumed, e.fromuid) for e in exits] == [
        ("e", 1 + ASSUMED_EXTRA_COST, True, "a"),
        ("w", ASSUMED_EXTRA_COST, True, "a"),
    ]
    assert wrapped.bad == 9
    assert wrapped.error is None

    def boom(_uid: str) -> list[Any]:
        raise RuntimeError("first")

    failing = AssumedExits(boom)
    assert failing("a") == []
    assert failing("b") == []
    assert isinstance(failing.error, RuntimeError)
    assert str(failing.error) == "first"
    assert AssumedExits(lambda _uid: 5)("a") == []


def _steps_by_find_path(
    graph: MapGraph, start: str, targets: list[str], depth: int, allowed: Callable[[Exit], bool]
) -> dict[str, int]:
    found: dict[str, int] = {}
    for target in targets:
        result = find_path(graph, start, target, max_depth=depth, allowed=allowed)
        if result is not None:
            found[target] = len(result.steps)
    return found


def test_find_distances_equal_find_path_steps() -> None:
    """Every count equals the steps of find_path, with depth limits and a blocked exit."""
    graph = _graph()
    targets = [*"ABCDEF", "nowhere"]
    for allowed in (_allow, lambda e: e.requirement is None, lambda e: e.dir != "recall"):
        for depth in (0, 1, 2, 3, 300):
            for start in "ABCDEF":
                assert find_distances(
                    graph, start, targets, max_depth=depth, allowed=allowed
                ) == _steps_by_find_path(graph, start, targets, depth, allowed)


def test_find_distances_unreachable_is_missing() -> None:
    """A target the search cannot reach, or an empty target list, gives no entry."""
    graph = _graph()
    graph.set_room("G", [])
    assert find_distances(graph, "A", ["G", "B"], max_depth=300, allowed=_allow) == {"B": 1}
    assert find_distances(graph, "A", [], max_depth=300, allowed=_allow) == {}
    assert find_distances(graph, "A", ["A"], max_depth=0, allowed=_allow) == {"A": 0}


def test_requirement_index_keeps_a_sample_for_each_kind_of_exit() -> None:
    """A room exit, a portal and a recall with one requirement are kept apart (#1244)."""
    g = MapGraph()
    level = {"level": 100}
    exits = [
        Exit("*", "enter gate", "C", 1, level),
        Exit("A", "n", "B", 1, level),
        Exit("**", "recall", "D", 1, level),
        Exit("B", "n", "C", 1, level),
    ]
    for exit_ in exits:
        g.set_exit(exit_)
    key = requirement_key(level)
    assert [verdict_key(e) for e in exits] == [("*", key), ("", key), ("**", key), ("", key)]
    samples = {("*", key): exits[0], ("", key): exits[1], ("**", key): exits[2]}
    assert g.requirements() == samples
    assert g.freeze().requirements() == samples
