# Project: bastproxy
# Filename: plugins/client/mapper/libs/_requests.py
#
# File Description: the mapper's web socket requests
#
# By: Bast
"""The ``client.mapper.*`` requests: the checks on a client's data, then the mapper's own calls.

The handlers take callables, not the plugin, so they run without one. Core's request layer
refuses a view-only session before a handler runs; the mapper adds no check of its own.
"""

# Standard Library
from collections.abc import Awaitable, Callable
from typing import Any

MAX_UID_LENGTH = 200
MAX_NOTE_LENGTH = 2000

Handler = Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]


class MapperRequestError(Exception):
    """A refused request: a short ``code`` and a ``message`` for the client."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _ok(data: Any) -> dict[str, Any]:
    return {"ok": True, "data": data}


def _fail(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "code": code, "message": message}


class MapperRequests:
    """The handlers of the mapper requests, over callables of the mapper plugin."""

    def __init__(
        self,
        *,
        current_room: Callable[[], str | None],
        room_exists: Callable[[str], bool],
        goto_start: Callable[[str], bool],
        walk_start: Callable[[str, bool], bool],
        stop_lines: Callable[[], list[str]],
        room_details: Callable[[str], dict[str, Any] | None],
        note_get: Callable[[str], str | None],
        note_set: Callable[[str, str], bool],
        note_remove: Callable[[str], bool],
    ) -> None:
        self._current_room = current_room
        self._room_exists = room_exists
        self._goto_start = goto_start
        self._walk_start = walk_start
        self._stop_lines = stop_lines
        self._room_details = room_details
        self._note_get = note_get
        self._note_set = note_set
        self._note_remove = note_remove

    def table(self) -> dict[str, tuple[Handler, bool]]:
        """The requests by name, each with whether a view-only session may make it."""
        return {
            "goto": (self._guard(self._goto), False),
            "walkto": (self._guard(self._walkto), False),
            "stop": (self._guard(self._stop), False),
            "room": (self._guard(self._room), False),
            "note": (self._guard(self._note), False),
        }

    @staticmethod
    def _guard(function: Callable[[dict[str, Any]], Any]) -> Handler:
        """Wrap an operation: a refused one becomes an ``ok: false`` result."""

        def handler(data: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
            try:
                return _ok(function(data))
            except MapperRequestError as err:
                return _fail(err.code, err.message)

        return handler

    @staticmethod
    def _uid(data: dict[str, Any]) -> str:
        """The room uid in the data; a missing or odd one is ``bad_request``."""
        uid = data.get("uid")
        if not isinstance(uid, str) or not uid or len(uid) > MAX_UID_LENGTH:
            raise MapperRequestError(
                "bad_request", f"uid must be a text of 1 to {MAX_UID_LENGTH} characters"
            )
        return uid

    def _known_uid(self, data: dict[str, Any]) -> str:
        """The uid, once it names a stored room."""
        uid = self._uid(data)
        if not self._room_exists(uid):
            raise MapperRequestError("unknown_room", f"room {uid} is not known")
        return uid

    def _located_uid(self, data: dict[str, Any]) -> str:
        """The uid of a stored room, once the current room is known."""
        uid = self._known_uid(data)
        if self._current_room() is None:
            raise MapperRequestError("no_current_room", "the current room is not known")
        return uid

    def _goto(self, data: dict[str, Any]) -> dict[str, Any]:
        uid = self._located_uid(data)
        if not self._goto_start(uid):
            raise MapperRequestError("no_current_room", "the current room is not known")
        return {"uid": uid, "message": f"finding a path to {uid}"}

    def _walkto(self, data: dict[str, Any]) -> dict[str, Any]:
        self._uid(data)
        portals = data.get("portals", True)
        if not isinstance(portals, bool):
            raise MapperRequestError("bad_request", "portals must be true or false")
        uid = self._located_uid(data)
        if not self._walk_start(uid, portals):
            raise MapperRequestError("no_current_room", "the current room is not known")
        return {"uid": uid, "message": f"finding a path to {uid}"}

    def _stop(self, data: dict[str, Any]) -> dict[str, Any]:
        lines = self._stop_lines()
        if not lines:
            raise MapperRequestError("nothing_to_stop", "there is nothing to stop")
        return {"stopped": lines}

    def _room(self, data: dict[str, Any]) -> dict[str, Any]:
        uid = self._known_uid(data)
        room = self._room_details(uid)
        if room is None:
            raise MapperRequestError("unknown_room", f"room {uid} is not known")
        return room

    def _note(self, data: dict[str, Any]) -> dict[str, Any]:
        uid = self._known_uid(data)
        if "text" not in data:
            return {"uid": uid, "note": self._note_get(uid)}
        text = data["text"]
        if not isinstance(text, str):
            raise MapperRequestError("bad_request", "text must be a text")
        if len(text) > MAX_NOTE_LENGTH:
            raise MapperRequestError(
                "bad_request", f"text must be at most {MAX_NOTE_LENGTH} characters"
            )
        if text == "":
            return {"uid": uid, "note": None, "removed": self._note_remove(uid)}
        self._note_set(uid, text)
        return {"uid": uid, "note": text}


class LocalMapRequest:
    """The ``local`` request: the local map data centred on any stored room (#1213).

    It only reads: it does not change the tracked rooms, the current room or a walk. It is
    not for a view-only session, like ``room``, which core's request layer refuses.
    """

    def __init__(
        self,
        *,
        room_exists: Callable[[str], bool],
        local_map: Callable[[str], Awaitable[dict[str, Any] | None]],
    ) -> None:
        self._room_exists = room_exists
        self._local_map = local_map

    async def handle(self, data: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        """Return the local map around ``data["uid"]``, or a refusal."""
        try:
            uid = MapperRequests._uid(data)
            if not self._room_exists(uid):
                raise MapperRequestError("unknown_room", f"room {uid} is not known")
            result = await self._local_map(uid)
            if result is None:
                raise MapperRequestError("unknown_room", f"room {uid} is not known")
            return _ok(result)
        except MapperRequestError as err:
            return _fail(err.code, err.message)
