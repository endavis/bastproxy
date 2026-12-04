# Project: bastproxy
# Filename: plugins/core/web/libs/_request.py
#
# File Description: named requests that plugins add to the client socket
#
# By: Bast
"""Socket requests: a plugin adds named handlers, a client calls them with ``request``.

Core checks the envelope and the view-only rule and passes the payload on without reading it.
"""

# Standard Library
import asyncio
import inspect
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from bastproxy.libs.logger import get_logger

from ._call import valid_id
from ._store import RouteTable
from ._tls import LOGGER_NAME
from ._ws import SocketConnection, SocketHub, envelope, error_message

# keep module identity across a reload of the plugin (other objects hold these classes)
CANRELOAD = False

# below the hub's handler timeout, so a slow handler is answered instead of cut off
REQUEST_TIMEOUT = 25.0
MAX_REQUEST_NAME = 128
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

# (data, {"view_only": bool, "connection": str}) -> {"ok": ...} or an awaitable of it
RequestHandler = Callable[[dict[str, Any], dict[str, Any]], Any]


@dataclass(frozen=True)
class Registration:
    """One named request: who added it, its handler and whether a view-only session may use it."""

    owner: str
    name: str
    handler: RequestHandler
    view_only: bool


class RequestTable:
    """The requests plugins added, by full name."""

    def __init__(self) -> None:
        self._items: dict[str, Registration] = {}

    def add(self, owner: str, name: str, handler: object, *, view_only: bool = False) -> str:
        """Add a request and return its full name, the owner's path with dots plus ``name``.

        ``plugins.web.layouts`` adding ``save`` gives ``web.layouts.save``. Adding a name the
        same owner already has replaces it.

        Raises:
            ValueError: The handler is not callable, the name is invalid, the full name is
                too long, or another owner has the full name.
        """
        if not callable(handler):
            msg = f"the handler for {name!r} is not callable: {handler!r}"
            raise ValueError(msg)
        if not NAME_RE.fullmatch(name):
            msg = f"invalid request name {name!r}: use lower case letters, digits, _ and -"
            raise ValueError(msg)
        full = f"{RouteTable.prefix_for(owner).replace('/', '.')}.{name}"
        if len(full) > MAX_REQUEST_NAME:
            msg = f"the request name {full!r} is longer than {MAX_REQUEST_NAME} characters"
            raise ValueError(msg)
        existing = self._items.get(full)
        if existing is not None and existing.owner != owner:
            msg = f"{full} is already served by {existing.owner}"
            raise ValueError(msg)
        self._items[full] = Registration(owner, full, handler, view_only)
        return full

    def get(self, full_name: str) -> Registration | None:
        """The request with this full name, or None."""
        return self._items.get(full_name)

    def remove(self, owner: str) -> int:
        """Remove every request of an owner and return how many there were."""
        names = [name for name, item in self._items.items() if item.owner == owner]
        for name in names:
            del self._items[name]
        return len(names)

    def names(self) -> list[str]:
        """The full names, sorted."""
        return sorted(self._items)


class Requests:
    """Handles the ``request`` message: runs the named handler and sends a ``response``."""

    def __init__(
        self,
        hub: SocketHub,
        table: Callable[[], RequestTable],
        timeout: float = REQUEST_TIMEOUT,
    ) -> None:
        self._hub = hub
        self._table = table
        self._timeout = timeout
        hub.register("request", self._request)

    def close(self) -> None:
        """Drop the handler."""
        self._hub.unregister("request")

    @staticmethod
    def _failure(request_id: Any, name: str, code: str, text: str) -> dict[str, Any]:
        return envelope("response", id=request_id, name=name, ok=False, code=code, message=text)

    async def _request(self, connection: SocketConnection, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        if not valid_id(request_id):
            connection.send(
                error_message(
                    "bad_message",
                    "request needs an id, a string of up to 64 characters or an integer",
                    "request",
                )
            )
            return
        name = message.get("name")
        if not isinstance(name, str) or not 0 < len(name) <= MAX_REQUEST_NAME:
            connection.send(
                error_message("bad_message", "request needs a name", "request", id=request_id)
            )
            return
        data = message.get("data", {})
        if not isinstance(data, dict):
            connection.send(
                error_message("bad_message", "data must be an object", "request", id=request_id)
            )
            return
        registration = self._table().get(name)
        if registration is None:
            connection.send(
                error_message(
                    "unknown_request", f"unknown request {name!r}", "request", id=request_id
                )
            )
            return
        if connection.view_only and not registration.view_only:
            connection.send(
                error_message(
                    "view_only", "this session cannot make this request", "request", id=request_id
                )
            )
            return
        context = {"view_only": connection.view_only, "connection": connection.id}
        try:
            async with asyncio.timeout(self._timeout):
                result = registration.handler(data, context)
                if inspect.isawaitable(result):
                    result = await result
        except TimeoutError:
            connection.send(self._failure(request_id, name, "timeout", "the request took too long"))
            return
        except Exception:
            get_logger(LOGGER_NAME).error("request %s failed", name, exc_info=True)
            connection.send(self._failure(request_id, name, "error", "the request failed"))
            return
        connection.send(self._reply(request_id, name, result))

    def _reply(self, request_id: Any, name: str, result: Any) -> dict[str, Any]:
        """The response for a handler's return value; a malformed value is an error."""
        if isinstance(result, dict) and result.get("ok") is True:
            return envelope("response", id=request_id, name=name, ok=True, data=result.get("data"))
        if (
            isinstance(result, dict)
            and result.get("ok") is False
            and isinstance(result.get("code"), str)
            and result["code"]
            and isinstance(result.get("message"), str)
        ):
            return self._failure(request_id, name, result["code"], result["message"])
        get_logger(LOGGER_NAME).error("request %s returned a malformed result", name)
        return self._failure(request_id, name, "error", "the request failed")
