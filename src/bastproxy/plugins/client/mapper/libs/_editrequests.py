# Project: bastproxy
# Filename: plugins/client/mapper/libs/_editrequests.py
#
# File Description: the mapper's web socket requests that edit the map
#
# By: Bast
"""The ``client.mapper`` requests that edit rooms and exits, and run room actions (#1208).

The handlers take callables, not the plugin, so they run without one. Every one is made by a
session that may write: core's request layer refuses a view-only session before a handler
runs. A client value is checked here, then handed to the mapper's own edit methods as a
value, never built into a command string.
"""

# Standard Library
import json
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ._edit import EditError
from ._graph import Exit
from ._requests import MAX_UID_LENGTH, Handler, MapperRequestError, _fail, _ok
from ._roomactions import MAX_EXIT_LENGTH, RoomAction, RoomActions

MAX_ACTION_NAME_LENGTH = 64

ACTION_FAILED = "the action failed"


def _text(data: dict[str, Any], key: str, limit: int) -> str:
    """A text of 1 to ``limit`` characters without control or surrogate characters."""
    value = data.get(key)
    if (
        not isinstance(value, str)
        or not value
        or len(value) > limit
        or any(unicodedata.category(c) in ("Cc", "Cs") for c in value)
    ):
        raise MapperRequestError(
            "bad_request",
            f"{key} must be a text of 1 to {limit} characters without control characters",
        )
    return value


class MapperEditRequests:
    """The handlers of the edit requests, over callables of the mapper plugin."""

    def __init__(
        self,
        *,
        room_stored: Callable[[str], bool],
        exit_stored: Callable[[str, str], bool],
        change_exit: Callable[[str, str, str], tuple[Exit, Exit]],
        rename_exit: Callable[[str, str, str], tuple[Exit, Exit]],
        set_ignore: Callable[[str, bool], bool],
        delete_exit: Callable[[str, str], Exit],
        purge_room: Callable[[str], Path | None],
        room_get: Callable[[str], dict[str, Any] | None],
        edited: Callable[[str], None],
        actions: RoomActions,
        action_failed: Callable[[RoomAction], None],
        current_failed: Callable[[RoomAction], None],
    ) -> None:
        self._room_stored = room_stored
        self._exit_stored = exit_stored
        self._change_exit = change_exit
        self._rename_exit = rename_exit
        self._set_ignore = set_ignore
        self._delete_exit = delete_exit
        self._purge_room = purge_room
        self._room_get = room_get
        self._edited = edited
        self._actions = actions
        self._action_failed = action_failed
        self._current_failed = current_failed

    def table(self) -> dict[str, tuple[Handler, bool]]:
        """The requests by name, each with whether a view-only session may make it."""
        return {
            "exitchange": (self._guard(self._exitchange), False),
            "exitrename": (self._guard(self._exitrename), False),
            "ignoreexits": (self._guard(self._ignoreexits), False),
            "exitdel": (self._guard(self._exitdel), False),
            "purge": (self._guard(self._purge), False),
            "actions": (self._guard(self._list_actions), False),
            "action": (self._guard(self._action), False),
        }

    @staticmethod
    def _guard(function: Callable[[dict[str, Any]], Any]) -> Handler:
        """Wrap an operation: a refused one becomes an ``ok: false`` result."""

        def handler(data: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
            try:
                return _ok(function(data))
            except (MapperRequestError, EditError) as err:
                return _fail(err.code, err.message)

        return handler

    @staticmethod
    def _uid(data: dict[str, Any]) -> str:
        return _text(data, "uid", MAX_UID_LENGTH)

    def _exitchange(self, data: dict[str, Any]) -> dict[str, Any]:
        uid = self._uid(data)
        direction = _text(data, "dir", MAX_EXIT_LENGTH)
        touid = _text(data, "touid", MAX_UID_LENGTH)
        old, new = self._change_exit(uid, direction, touid)
        changed = old != new
        if changed:
            self._edited(uid)
        return {"uid": uid, "changed": changed, "exit": new.to_dict()}

    def _exitrename(self, data: dict[str, Any]) -> dict[str, Any]:
        uid = self._uid(data)
        direction = _text(data, "dir", MAX_EXIT_LENGTH)
        new_name = _text(data, "new", MAX_EXIT_LENGTH).strip()
        before, after = self._rename_exit(uid, direction, new_name)
        changed = before != after
        if changed:
            self._edited(uid)
        return {"uid": uid, "changed": changed, "exit": after.to_dict()}

    def _ignoreexits(self, data: dict[str, Any]) -> dict[str, Any]:
        uid = self._uid(data)
        on = data.get("on")
        if not isinstance(on, bool):
            raise MapperRequestError("bad_request", "on must be true or false")
        changed = self._set_ignore(uid, on)
        if changed:
            self._edited(uid)
        return {"uid": uid, "on": on, "changed": changed}

    def _exitdel(self, data: dict[str, Any]) -> dict[str, Any]:
        uid = self._uid(data)
        direction = _text(data, "dir", MAX_EXIT_LENGTH)
        removed = self._delete_exit(uid, direction)
        self._edited(uid)
        return {"uid": uid, "exit": removed.to_dict()}

    def _purge(self, data: dict[str, Any]) -> dict[str, Any]:
        uid = self._uid(data)
        if not self._room_stored(uid):
            raise MapperRequestError("unknown_room", f"room {uid} is not known")
        backup = self._purge_room(uid)
        if backup is None:
            raise MapperRequestError(
                "backup_failed", "nothing was removed: the map could not be backed up first"
            )
        self._edited(uid)
        return {"uid": uid, "backup": backup.name}

    def _list_actions(self, data: dict[str, Any]) -> dict[str, Any]:
        room: dict[str, Any] | None = None
        if data.get("uid") is not None:
            uid = self._uid(data)
            room = self._room_get(uid) if self._room_stored(uid) else None
            if room is None:
                raise MapperRequestError("unknown_room", f"room {uid} is not known")
        listed: list[dict[str, Any]] = []
        for action in self._actions.items():
            entry = action.describe()
            if room is not None and action.current is not None:
                entry["current"] = self._current(action, room)
            listed.append(entry)
        return {"actions": listed}

    def _current(self, action: RoomAction, room: dict[str, Any]) -> dict[str, Any] | None:
        """The values an action has now for a room; None when its callback fails."""
        if action.current is None:
            return None
        try:
            value = action.current(dict(room))
            if not isinstance(value, dict):
                raise TypeError("the current callback must return a dict")
            json.dumps(value, allow_nan=False)
        except Exception:
            self._current_failed(action)
            return None
        return value

    def _action(self, data: dict[str, Any]) -> dict[str, Any]:
        uid = self._uid(data)
        name = _text(data, "action", MAX_ACTION_NAME_LENGTH)
        args = data.get("args", {})
        if not isinstance(args, dict):
            raise MapperRequestError("bad_request", "args must be an object")
        action = self._actions.get(name)
        if action is None:
            raise MapperRequestError("unknown_action", f"there is no action {name}")
        try:
            values = action.parse(args)
        except ValueError as err:
            raise MapperRequestError("bad_request", str(err)) from None
        if not self._room_stored(uid):
            raise MapperRequestError("unknown_room", f"room {uid} is not known")
        exit_arg = action.exit_arg
        if exit_arg is not None and not self._exit_stored(uid, values[exit_arg.name]):
            raise MapperRequestError(
                "unknown_exit", f"room {uid} has no exit {values[exit_arg.name]}"
            )
        try:
            result = action.callback(uid, values)
            if (
                not isinstance(result, tuple | list)
                or len(result) != 2
                or not isinstance(result[0], bool)
                or not isinstance(result[1], str)
            ):
                raise TypeError("the action callback must return (bool, str)")
        except Exception:
            self._action_failed(action)
            raise MapperRequestError("action_failed", ACTION_FAILED) from None
        ok, message = result
        if not ok:
            raise MapperRequestError("refused", message)
        self._edited(uid)
        return {"uid": uid, "action": name, "message": message}
