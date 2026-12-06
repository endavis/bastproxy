# Project: bastproxy
# Filename: plugins/web/layouts/libs/_requests.py
#
# File Description: the layout requests
#
# By: Bast
"""The ``web.layouts.*`` requests: the checks on a client's data, then the store."""

# Standard Library
import json
import logging
from collections.abc import Callable
from typing import Any

from bastproxy.libs.logger import get_logger

from ._store import (
    LOGGER_NAME,
    MAX_LAYOUT_DEPTH,
    LayoutError,
    LayoutStore,
    check_name,
    layout_depth,
)

MAX_LAYOUT_BYTES = 32768

Handler = Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]


def _ok(data: Any) -> dict[str, Any]:
    return {"ok": True, "data": data}


def _fail(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "code": code, "message": message}


def _name(data: dict[str, Any], key: str = "name") -> str:
    """The valid name in ``data[key]``; a missing one is ``bad_request``."""
    if key not in data:
        raise LayoutError("bad_request", f"{key} is needed")
    return check_name(data[key])


def check_layout(layout: Any) -> None:
    """Raise ``LayoutError`` unless the layout is a JSON object within the size and depth limits.

    At most ``MAX_LAYOUT_BYTES`` bytes and ``MAX_LAYOUT_DEPTH`` levels (the top-level object is
    level 1); the depth is checked first, without recursion, so the result is the same on every OS.

    The size is that of the compact UTF-8 text. A value that does not serialize as strict JSON,
    such as NaN, is ``not_json``.
    """
    if not isinstance(layout, dict):
        raise LayoutError("bad_layout", "layout must be a JSON object")
    if layout_depth(layout) > MAX_LAYOUT_DEPTH:
        raise LayoutError(
            "layout_too_deep", f"layout is nested deeper than the limit of {MAX_LAYOUT_DEPTH}"
        )
    try:
        text = json.dumps(layout, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        size = len(text.encode("utf-8"))
        json.loads(text)
    except (ValueError, TypeError, RecursionError, UnicodeEncodeError):
        raise LayoutError("not_json", "layout is not strict JSON") from None
    if size > MAX_LAYOUT_BYTES:
        raise LayoutError(
            "layout_too_large", f"layout is {size} bytes, the limit is {MAX_LAYOUT_BYTES}"
        )


class LayoutRequests:
    """The handlers of the layout requests, over a store."""

    def __init__(self, store: LayoutStore) -> None:
        self._store = store

    def table(self) -> dict[str, tuple[Handler, bool]]:
        """The requests by name, each with whether a view-only session may make it."""
        return {
            "list": (self._guard(self._list), True),
            "load": (self._guard(self._load), True),
            "save": (self._guard(self._save), False),
            "rename": (self._guard(self._rename), False),
            "delete": (self._guard(self._delete), False),
            "default": (self._guard(self._default), False),
        }

    @staticmethod
    def _guard(function: Callable[[dict[str, Any]], Any]) -> Handler:
        """Wrap an operation: a refused one and a failed save become an ``ok: false`` result."""

        def handler(data: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
            try:
                return _ok(function(data))
            except LayoutError as err:
                return _fail(err.code, err.message)
            except OSError:
                get_logger(LOGGER_NAME).log(
                    logging.ERROR, "could not save the layouts", exc_info=True
                )
                return _fail("save_failed", "the layouts could not be saved")

        return handler

    def _list(self, data: dict[str, Any]) -> dict[str, Any]:
        return {"layouts": self._store.names(), "default": self._store.default}

    def _load(self, data: dict[str, Any]) -> dict[str, Any]:
        name = _name(data) if data.get("name") is not None else self._store.default
        if name is None:
            return {"name": None, "layout": None, "updated": None}
        return {"name": name, **self._store.get(name)}

    def _save(self, data: dict[str, Any]) -> dict[str, Any]:
        name = _name(data)
        if "layout" not in data:
            raise LayoutError("bad_request", "layout is needed")
        check_layout(data["layout"])
        return {"name": name, "updated": self._store.save(name, data["layout"])}

    def _rename(self, data: dict[str, Any]) -> dict[str, Any]:
        name, new_name = _name(data), _name(data, "new_name")
        self._store.rename(name, new_name)
        return {"name": new_name}

    def _delete(self, data: dict[str, Any]) -> dict[str, Any]:
        name = _name(data)
        self._store.delete(name)
        return {"name": name}

    def _default(self, data: dict[str, Any]) -> dict[str, Any]:
        if "name" not in data:
            raise LayoutError("bad_request", "name is needed, or null to clear the default")
        name = None if data["name"] is None else _name(data)
        self._store.set_default(name)
        return {"default": name}
