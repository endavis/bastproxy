# Project: bastproxy
# Filename: plugins/client/mapper/libs/_graph.py
#
# File Description: the in-memory map graph and the pathfinder
#
# By: Bast
"""The in-memory map graph and Dijkstra pathfinding (ADR-0021).

This module imports nothing from bastproxy, so it is tested on its own.
"""

import heapq
import itertools
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from ._schema import (
    ANYWHERE_UID,
    NOPORTAL_FLAG,
    NORECALL_FLAG,
    PLAIN_DIRECTIONS,
    RECALL_UID,
    SHORT_DIRECTIONS,
    UNKNOWN_UID,
)


@dataclass(frozen=True)
class Exit:
    """An exit from a room, or from the virtual rooms ``*`` and ``**``."""

    fromuid: str
    dir: str
    touid: str = UNKNOWN_UID
    cost: int = 1
    requirement: Any = None
    assumed: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Return the exit as a plain dict, with ``assumed`` only for an assumed exit."""
        data: dict[str, Any] = {
            "fromuid": self.fromuid,
            "touid": self.touid,
            "dir": self.dir,
            "cost": self.cost,
            "requirement": self.requirement,
        }
        if self.assumed:
            data["assumed"] = True
        return data


# Added to the cost an adapter gives an assumed exit, so a known route is preferred.
ASSUMED_EXTRA_COST = 1


class AssumedExits:
    """Wrap an adapter's provider of assumed exits so a search can call it safely.

    ``provider(uid)`` returns dicts with ``dir``, ``touid`` and an optional ``cost``
    (default 1). Calling this object returns ``Exit`` objects marked assumed, each
    costing the provider's cost plus ``ASSUMED_EXTRA_COST``. It never raises: items that
    are not valid are dropped and counted in ``bad``, and the first exception the
    provider raised is kept in ``error``. It may run in a worker thread, so it logs
    nothing; the owner reads ``error`` and ``bad`` after the search.
    """

    def __init__(self, provider: Callable[[str], Any]) -> None:
        """Wrap ``provider``."""
        self._provider = provider
        self.error: Exception | None = None
        self.bad = 0

    def __call__(self, uid: str) -> list[Exit]:
        """Return the assumed exits from ``uid``."""
        try:
            items = list(self._provider(uid))
        except Exception as exc:
            if self.error is None:
                self.error = exc
            return []
        exits: list[Exit] = []
        for item in items:
            exit_ = self._build(uid, item)
            if exit_ is None:
                self.bad += 1
            else:
                exits.append(exit_)
        return exits

    @staticmethod
    def _build(uid: str, item: Any) -> Exit | None:
        """Return the exit for one provider item, or None when it is not valid."""
        if not isinstance(item, dict):
            return None
        direction = item.get("dir")
        touid = item.get("touid")
        cost = item.get("cost", 1)
        if not isinstance(direction, str) or not direction:
            return None
        if not isinstance(touid, str) or touid in (UNKNOWN_UID, ANYWHERE_UID, RECALL_UID, uid):
            return None
        if isinstance(cost, bool) or not isinstance(cost, int) or cost < 0:
            return None
        return Exit(uid, direction, touid, cost + ASSUMED_EXTRA_COST, None, True)


def requirement_key(requirement: Any) -> str:
    """Return a stable string for a requirement, the same whatever its dict key order."""
    return json.dumps(requirement, sort_keys=True)


def verdict_key(exit_: Exit) -> tuple[str, str]:
    """Return the key one requirement answer is kept under.

    The kind of exit (``*``, ``**`` or "" for a room exit) and the requirement key, as a
    game may judge a portal or a recall differently from a room exit.
    """
    kind = exit_.fromuid if exit_.fromuid in (ANYWHERE_UID, RECALL_UID) else ""
    return kind, requirement_key(exit_.requirement)


@dataclass
class PathResult:
    """A found path: its total cost and the exits to take."""

    cost: int
    steps: list[Exit] = field(default_factory=list)


class MapGraph:
    """Rooms with flags and the exits between them, kept in memory.

    ``freeze`` hands out a view that a worker thread can read while the graph keeps
    changing: the view shares the outer dicts and the next write copies them first
    (copy-on-write). The per-room exit dicts are replaced on a write, never mutated,
    so a shared outer dict never changes under a reader.
    """

    def __init__(self) -> None:
        """Initialize an empty graph."""
        self._flags: dict[str, frozenset[str]] = {}
        self._exits: dict[str, dict[str, Exit]] = {}
        self._shared = False
        self._requirements: dict[tuple[str, str], Exit] = {}
        # fromuid -> exits that share a known touid with another exit from that room
        self._parallel: dict[str, tuple[Exit, ...]] = {}

    def _index_parallel(self, fromuid: str) -> None:
        """Rebuild the parallel-exit index entry of one room."""
        exits = self._exits.get(fromuid, {})
        counts: dict[str, int] = {}
        for exit_ in exits.values():
            if exit_.touid != UNKNOWN_UID:
                counts[exit_.touid] = counts.get(exit_.touid, 0) + 1
        parallel = tuple(
            e for e in exits.values() if counts.get(e.touid, 0) > 1 and e.touid != UNKNOWN_UID
        )
        if parallel:
            self._parallel[fromuid] = parallel
        else:
            self._parallel.pop(fromuid, None)

    def parallel_exits(self) -> list[Exit]:
        """Return the exits that share a known destination with another exit from the same room."""
        return [e for exits in self._parallel.values() for e in exits]

    def _unshare(self) -> None:
        """Copy the outer dicts when a frozen view shares them."""
        if self._shared:
            self._flags = dict(self._flags)
            self._exits = dict(self._exits)
            self._shared = False

    def freeze(self) -> "MapGraph":
        """Return a view of the graph as it is now that no later write changes."""
        view = object.__new__(MapGraph)
        view._flags = self._flags
        view._exits = self._exits
        view._shared = True
        view._requirements = dict(self._requirements)
        view._parallel = dict(self._parallel)
        self._shared = True
        return view

    def requirements(self) -> dict[tuple[str, str], Exit]:
        """Return a sample exit for every ``verdict_key`` ever set."""
        return dict(self._requirements)

    def set_room(self, uid: str, flags: Iterable[str] = ()) -> None:
        """Add a room or replace its flags."""
        self._unshare()
        self._flags[uid] = frozenset(flags)

    def room_flags(self, uid: str) -> frozenset[str]:
        """Return the flags of a room, empty for an unknown room."""
        return self._flags.get(uid, frozenset())

    def has_room(self, uid: str) -> bool:
        """Check if a room is in the graph."""
        return uid in self._flags

    def remove_room(self, uid: str) -> None:
        """Remove a room and every exit from and to it."""
        self._unshare()
        self._flags.pop(uid, None)
        self._exits.pop(uid, None)
        self._parallel.pop(uid, None)
        replacements: dict[str, dict[str, Exit]] = {}
        for fromuid, exits in self._exits.items():
            if any(e.touid == uid for e in exits.values()):
                replacements[fromuid] = {d: e for d, e in exits.items() if e.touid != uid}
        self._exits.update(replacements)
        for fromuid in replacements:
            self._index_parallel(fromuid)

    def set_exit(self, exit_: Exit) -> None:
        """Add an exit or replace the exit with the same room and direction."""
        self._unshare()
        inner = dict(self._exits.get(exit_.fromuid, {}))
        inner[exit_.dir] = exit_
        self._exits[exit_.fromuid] = inner
        self._index_parallel(exit_.fromuid)
        if exit_.requirement is not None:
            self._requirements.setdefault(verdict_key(exit_), exit_)

    def remove_exit(self, fromuid: str, direction: str) -> None:
        """Remove an exit if it exists."""
        self._unshare()
        if direction in self._exits.get(fromuid, {}):
            inner = dict(self._exits[fromuid])
            del inner[direction]
            self._exits[fromuid] = inner
            self._index_parallel(fromuid)

    def exits_from(self, uid: str) -> list[Exit]:
        """Return the exits stored for a room, not counting exits from anywhere."""
        return list(self._exits.get(uid, {}).values())

    def snapshot(self) -> dict[str, Any]:
        """Return a comparable copy of the graph, used by tests."""
        return {
            "rooms": dict(self._flags),
            "exits": {u: dict(e) for u, e in self._exits.items() if e},
        }


def rooms_within(graph: MapGraph, start: str, depth: int) -> dict[str, int]:
    """Return ``{uid: steps}`` for the rooms within ``depth`` steps of ``start``, breadth first.

    Only stored exits to stored rooms are walked, whatever their requirement and area;
    an exit to an unexplored or unstored room is skipped. An unstored ``start`` gives ``{}``.
    """
    if not graph.has_room(start):
        return {}
    steps = {start: 0}
    frontier = [start]
    for step in range(1, depth + 1):
        following: list[str] = []
        for uid in frontier:
            for exit_ in graph.exits_from(uid):
                target = exit_.touid
                if target == UNKNOWN_UID or target in steps or not graph.has_room(target):
                    continue
                steps[target] = step
                following.append(target)
        frontier = following
        if not frontier:
            break
    return steps


def find_path(
    graph: MapGraph,
    start: str,
    target: str,
    *,
    max_depth: int,
    allowed: Callable[[Exit], bool],
    portals: bool = True,
    recalls: bool = True,
    preferred: Callable[[Exit], bool] | None = None,
    assumed: Callable[[str], list[Exit]] | None = None,
) -> PathResult | None:
    """Find the cheapest path from ``start`` to ``target``.

    Ties on cost go to the path with fewer steps. A relaxation that would make a path
    longer than ``max_depth`` steps is dropped, so a target whose cheapest route is
    longer than the limit is unreachable even when a costlier, shorter route exists.
    Exits to an unexplored room and exits ``allowed`` rejects are never used.
    A ``noportal`` room cannot take the ``*`` exits and a ``norecall`` room cannot
    take the ``**`` exits; the start does not have to be a known room.
    With ``portals`` false the exits from ``*`` are never used, and with ``recalls``
    false the exits from ``**`` are never used.
    With ``preferred`` set, the exits of a room it accepts are relaxed first, so on an
    equal cost and step count an exit it accepts beats an exit to the same room it does
    not, whatever order they were stored in. A lower cost still wins.
    With ``assumed`` set, it gives the assumed exits from a room (``AssumedExits``). From
    a room the graph stores, one is used only when the room has a stored exit in the same
    direction to an unexplored room; from a room the graph does not store, all are used.
    On an equal cost the path with fewer assumed steps wins, then the one with fewer steps.
    """
    if start == target:
        return PathResult(0, [])
    counter = itertools.count()
    best: dict[str, tuple[int, int]] = {start: (0, 0)}
    came: dict[str, tuple[str, Exit]] = {}
    heap: list[tuple[int, int, int, int, str]] = [(0, 0, 0, next(counter), start)]
    portals_done = False
    recall_done = False
    while heap:
        cost, used, steps, _tie, uid = heapq.heappop(heap)
        if (cost, used) > best.get(uid, (cost, used)):
            continue
        if uid == target:
            path: list[Exit] = []
            node = target
            while node != start:
                node, exit_ = came[node]
                path.append(exit_)
            path.reverse()
            return PathResult(cost, path)
        if steps + 1 > max_depth:
            continue
        flags = graph.room_flags(uid)
        candidates = graph.exits_from(uid)
        # The exits from anywhere lead to the same rooms from every room, and rooms
        # come off the heap cheapest first, so only the first room that may use them
        # can improve a cost. Relax them once per search, not once per room.
        if portals and not portals_done and NOPORTAL_FLAG not in flags:
            portals_done = True
            candidates += graph.exits_from(ANYWHERE_UID)
        if recalls and not recall_done and NORECALL_FLAG not in flags:
            recall_done = True
            candidates += graph.exits_from(RECALL_UID)
        if assumed is not None:
            candidates += _usable_assumed(graph, uid, candidates, assumed(uid))
        if preferred is not None:
            candidates.sort(key=lambda e: not preferred(e))
        for exit_ in candidates:
            if exit_.touid == UNKNOWN_UID or not allowed(exit_):
                continue
            new = (cost + exit_.cost, used + exit_.assumed)
            if exit_.touid not in best or new < best[exit_.touid]:
                best[exit_.touid] = new
                came[exit_.touid] = (uid, exit_)
                heapq.heappush(heap, (*new, steps + 1, next(counter), exit_.touid))
    return None


def find_distances(
    graph: MapGraph,
    start: str,
    targets: Iterable[str],
    *,
    max_depth: int,
    allowed: Callable[[Exit], bool],
) -> dict[str, int]:
    """Return ``{uid: steps}`` for the ``targets`` that ``find_path`` reaches from ``start``.

    One search serves every target, so the cost is that of one ``find_path`` that
    ends late, not one search per target. It pops rooms in the same order as
    ``find_path`` with the default options (portals and recalls on, no preference, no
    assumed exits), so each count equals ``len(find_path(...).steps)``. The search ends
    when every target has been reached. A target that is not reachable is missing.
    """
    wanted = set(targets)
    found: dict[str, int] = {}
    if start in wanted:
        found[start] = 0
        wanted.discard(start)
    counter = itertools.count()
    best: dict[str, int] = {start: 0}
    heap: list[tuple[int, int, int, str]] = [(0, 0, next(counter), start)]
    portals_done = False
    recall_done = False
    while heap and wanted:
        cost, steps, _tie, uid = heapq.heappop(heap)
        if cost > best.get(uid, cost):
            continue
        if uid in wanted:
            found[uid] = steps
            wanted.discard(uid)
            if not wanted:
                break
        if steps + 1 > max_depth:
            continue
        flags = graph.room_flags(uid)
        candidates = graph.exits_from(uid)
        if not portals_done and NOPORTAL_FLAG not in flags:
            portals_done = True
            candidates += graph.exits_from(ANYWHERE_UID)
        if not recall_done and NORECALL_FLAG not in flags:
            recall_done = True
            candidates += graph.exits_from(RECALL_UID)
        for exit_ in candidates:
            if exit_.touid == UNKNOWN_UID or not allowed(exit_):
                continue
            new = cost + exit_.cost
            if exit_.touid not in best or new < best[exit_.touid]:
                best[exit_.touid] = new
                heapq.heappush(heap, (new, steps + 1, next(counter), exit_.touid))
    return found


def _usable_assumed(graph: MapGraph, uid: str, stored: list[Exit], extra: list[Exit]) -> list[Exit]:
    """Return the assumed exits a search may use from ``uid``.

    A room the graph stores keeps its stored exits: an assumed exit stands in only for a
    stored exit in the same direction whose destination is unexplored.
    """
    if not extra or not graph.has_room(uid):
        return extra
    unexplored = {e.dir for e in stored if e.touid == UNKNOWN_UID}
    return [e for e in extra if e.dir in unexplored]


def speedwalk(steps: Iterable[Exit] | list[str], separator: str) -> str:
    """Compress a path into a speedwalk string such as ``3n2e``.

    ``steps`` are exits or direction strings. Consecutive plain directions become runs
    of a count and a short direction (a single step stays bare) written together. A
    custom exit is its own segment. Segments are joined with ``separator``, so the line
    can be typed back as separate commands. An empty path gives ``""``.
    """
    segments: list[str] = []
    plain = ""
    run_dir = ""
    run_count = 0

    def end_run() -> None:
        nonlocal plain, run_dir, run_count
        if run_count:
            plain += f"{run_count}{run_dir}" if run_count > 1 else run_dir
        run_dir = ""
        run_count = 0

    def end_plain() -> None:
        nonlocal plain
        end_run()
        if plain:
            segments.append(plain)
        plain = ""

    for step in steps:
        direction = step if isinstance(step, str) else step.dir
        if direction in PLAIN_DIRECTIONS:
            short = SHORT_DIRECTIONS.get(direction, direction)
            if short != run_dir:
                end_run()
                run_dir = short
            run_count += 1
        else:
            end_plain()
            segments.append(direction)
    end_plain()
    return separator.join(segments)
