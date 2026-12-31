# Project: bastproxy
# Filename: plugins/client/mapper/libs/_local.py
#
# File Description: the pure builder of the rooms of the local map data
#
# By: Bast
"""Build the rooms of the ``client.mapper.local`` data (#1213).

This module imports nothing from other plugins and calls no API, database or log, so
``build_rooms`` is safe to run in a worker thread on a frozen graph. The plugin does the reads
that need the loop (notes, markers, kinds, requirement answers) and hands the results in.

Room and exit keys the data adds are sparse: a key is left out when there is nothing to say,
so a client that ignores them, and the size of the data, stay as they were.
"""

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from ._graph import Exit, MapGraph
from ._pages import local_positions
from ._schema import UNKNOWN_UID

LOCAL_TEXT_LIMIT = 500
KIND_LIMIT = 32
_OPPOSITE_DIRECTIONS = {
    "n": "s",
    "s": "n",
    "e": "w",
    "w": "e",
    "u": "d",
    "d": "u",
}


def cut(text: str, limit: int = LOCAL_TEXT_LIMIT) -> str:
    """Return ``text``, cut to ``limit`` characters with a final ellipsis when it is longer."""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def details_text(details: Any) -> str:
    """Return one ``key: value`` line per non-blank text entry of a room's details.

    The lines are sorted by key and the whole text is cut to ``LOCAL_TEXT_LIMIT``. Values
    that are not non-blank text are adapter data and are skipped. The text is as stored.
    """
    if not isinstance(details, Mapping):
        return ""
    lines = [
        f"{key}: {value}"
        for key, value in sorted(details.items(), key=lambda item: str(item[0]))
        if isinstance(value, str) and value.strip()
    ]
    return cut("\n".join(lines))


def valid_kind(value: Any) -> str | None:
    """Return the display kind when it is a text of 1 to ``KIND_LIMIT`` characters, else None."""
    if isinstance(value, str) and 1 <= len(value) <= KIND_LIMIT:
        return value
    return None


def is_one_way(view: MapGraph, exit_: Exit) -> bool:
    """Whether the exit is one-way, as the original MUSHclient mapper marks it.

    An exit is only judged when it leads to a stored room. Unexplored exits and exits to rooms
    that are not stored are not one-way, and exits from ``*`` and ``**`` never count as a way
    back. For ``n``, ``s``, ``e``, ``w``, ``u`` and ``d`` the exit in the opposite direction
    must lead back to this exit's room: one-way when it is missing, unexplored or leads
    elsewhere, and another exit of the destination leading back does not help. That holds for
    an exit to its own room too, so it is one-way unless the opposite direction also leads to
    the same room. For any other (custom) exit any stored exit of the destination back to
    this room counts, and an exit to its own room is not one-way.
    """
    target = exit_.touid
    if target == UNKNOWN_UID or not view.has_room(target):
        return False
    opposite = _OPPOSITE_DIRECTIONS.get(exit_.dir)
    if opposite is not None:
        return not any(
            back.dir == opposite and back.touid == exit_.fromuid for back in view.exits_from(target)
        )
    if target == exit_.fromuid:
        return False
    return not any(back.touid == exit_.fromuid for back in view.exits_from(target))


def linked_rooms(view: MapGraph, uids: Iterable[str]) -> frozenset[str]:
    """Return ``uids`` plus the stored destinations of their exits.

    A write to a destination can change whether an exit to it is one-way.
    """
    result: set[str] = set()
    for uid in uids:
        result.add(uid)
        for exit_ in view.exits_from(uid):
            if exit_.touid != UNKNOWN_UID and view.has_room(exit_.touid):
                result.add(exit_.touid)
    return frozenset(result)


def _exit_item(view: MapGraph, exit_: Exit, locked: frozenset[tuple[str, str]]) -> dict[str, Any]:
    item: dict[str, Any] = {
        "dir": exit_.dir,
        "touid": exit_.touid,
        "unexplored": exit_.touid == UNKNOWN_UID,
    }
    if exit_.requirement is not None:
        item["has_requirement"] = True
        if (exit_.fromuid, exit_.dir) in locked:
            item["locked"] = True
    if is_one_way(view, exit_):
        item["one_way"] = True
    return item


def build_rooms(
    rooms: Sequence[Mapping[str, Any]],
    view: MapGraph,
    center: str,
    steps: Mapping[str, int],
    markers: Mapping[str, list[str]],
    kinds: Mapping[str, str],
    notes: Mapping[str, str],
    locked: frozenset[tuple[str, str]],
) -> tuple[list[dict[str, Any]], str]:
    """Return ``(items, layout)``: the rooms of the local map sorted by ``(steps, uid)``.

    ``rooms`` are stored room dicts, ``kinds`` and ``notes`` are by uid with only the rooms
    that have one, and ``locked`` holds ``(fromuid, dir)`` of the exits the requirement
    callback refuses now.
    """
    positions, layout = local_positions(rooms, view, center)
    items: list[dict[str, Any]] = []
    for room in rooms:
        uid = room["uid"]
        x, y, z = positions[uid]
        item: dict[str, Any] = {
            "uid": uid,
            "name": room["name"],
            "area": room["area"],
            "terrain": room["terrain"],
            "x": room["x"],
            "y": room["y"],
            "z": room["z"],
            "flags": list(room["flags"]),
            "markers": markers[uid],
            "exits": [_exit_item(view, e, locked) for e in view.exits_from(uid)],
            "steps": steps[uid],
            "pos": {"x": x, "y": y, "z": z},
        }
        if notes.get(uid):
            item["note"] = cut(notes[uid])
        if details := details_text(room.get("details")):
            item["details"] = details
        if uid in kinds:
            item["kind"] = kinds[uid]
        items.append(item)
    items.sort(key=lambda item: (item["steps"], item["uid"]))
    return items, layout
