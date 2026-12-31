# Project: bastproxy
# Filename: plugins/client/mapper/libs/_edit.py
#
# File Description: the edits of stored exits and room flags
#
# By: Bast
"""Edit the stored exits and the portal flags of a room (ADR-0021).

The functions take the store and the graph, check everything first and then write: the
database, then the graph. A refused edit raises ``EditError`` and writes nothing. A
repeated edit that changes nothing succeeds and writes nothing. This module imports
nothing from bastproxy, so it is tested on its own.
"""

from typing import Any

from ._graph import Exit, MapGraph
from ._schema import ANYWHERE_UIDS, PLAIN_DIRECTIONS, UNKNOWN_UID
from ._store import MapStore

UNKNOWN_ROOM = "unknown_room"
UNKNOWN_EXIT = "unknown_exit"
PLAIN_EXIT = "plain_exit"
BAD_NAME = "bad_name"
EXIT_EXISTS = "exit_exists"


class EditError(Exception):
    """A refused edit: a short ``code`` and a ``message`` for the user."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _stored_room(store: MapStore, uid: str) -> dict[str, Any]:
    """Return a stored room, refusing the virtual rooms, ``-1`` and unknown rooms."""
    room = None if uid in ANYWHERE_UIDS or uid == UNKNOWN_UID else store.get_room(uid)
    if room is None:
        raise EditError(UNKNOWN_ROOM, f"room {uid} is not known")
    return room


def _exit_of(store: MapStore, uid: str, direction: str) -> Exit:
    """Return an exit of a stored room, or refuse and list the exits the room has."""
    found = store.get_exit(uid, direction)
    if found is None:
        names = ", ".join(e.dir for e in store.exits_from(uid)) or "(none)"
        raise EditError(UNKNOWN_EXIT, f"room {uid} has no exit {direction}; its exits: {names}")
    return found


def delete_exit(store: MapStore, graph: MapGraph, uid: str, direction: str) -> Exit:
    """Delete one exit of a room and return it."""
    _stored_room(store, uid)
    found = _exit_of(store, uid, direction)
    store.remove_exit(uid, direction)
    graph.remove_exit(uid, direction)
    return found


def delete_exits_between(store: MapStore, graph: MapGraph, fromuid: str, touid: str) -> list[Exit]:
    """Delete every exit from one stored room to another and return them."""
    _stored_room(store, fromuid)
    if touid == UNKNOWN_UID:
        raise EditError(
            UNKNOWN_ROOM,
            "room -1 is not a room: delete an exit to an unexplored room by its direction",
        )
    try:
        _stored_room(store, touid)
    except EditError:
        raise EditError(
            UNKNOWN_ROOM,
            f"room {touid} is not known: delete an exit to a room that is not stored "
            "by its direction",
        ) from None
    if not any(e.touid == touid for e in store.exits_from(fromuid)):
        raise EditError(UNKNOWN_EXIT, f"room {fromuid} has no exit to room {touid}")
    removed = store.remove_exits_to(fromuid, touid)
    for exit_ in removed:
        graph.remove_exit(fromuid, exit_.dir)
    return removed


def change_exit(
    store: MapStore, graph: MapGraph, uid: str, direction: str, touid: str
) -> tuple[Exit, Exit]:
    """Point an exit at another stored room, keeping its cost and requirement.

    Returns the exit before and after; they are equal when nothing changed.
    """
    _stored_room(store, uid)
    old = _exit_of(store, uid, direction)
    _stored_room(store, touid)
    if old.touid == touid:
        return old, old
    new = store.upsert_exit(
        Exit(uid, direction, touid, old.cost, old.requirement), keep_details=True
    )
    graph.set_exit(new)
    return old, new


def rename_exit(
    store: MapStore, graph: MapGraph, uid: str, old: str, new: str
) -> tuple[Exit, Exit]:
    """Rename a custom exit, keeping its destination, cost and requirement.

    Returns the exit before and after; they are equal when nothing changed.
    """
    _stored_room(store, uid)
    found = _exit_of(store, uid, old)
    if old in PLAIN_DIRECTIONS:
        raise EditError(PLAIN_EXIT, f"{old} is a plain direction: only a custom exit is renamed")
    if not new.strip():
        raise EditError(BAD_NAME, "the new name is empty")
    if new in PLAIN_DIRECTIONS:
        raise EditError(PLAIN_EXIT, f"{new} is a plain direction: a custom exit cannot take it")
    if new == old:
        return found, found
    if store.get_exit(uid, new) is not None:
        raise EditError(EXIT_EXISTS, f"room {uid} already has an exit {new}")
    renamed = store.rename_exit(uid, old, new)
    if renamed is None:  # checked above, so only a concurrent write gets here
        raise EditError(UNKNOWN_EXIT, f"room {uid} has no exit {old}")
    graph.remove_exit(uid, old)
    graph.set_exit(renamed)
    return found, renamed


def set_flag(store: MapStore, graph: MapGraph, uid: str, flag: str, on: bool) -> bool:
    """Set or clear one flag of a stored room. Returns True when the flags changed."""
    room = _stored_room(store, uid)
    flags = list(room["flags"])
    if (flag in flags) == on:
        return False
    flags = [*flags, flag] if on else [f for f in flags if f != flag]
    store.set_room_flags(uid, flags)
    graph.set_room(uid, flags)
    return True
