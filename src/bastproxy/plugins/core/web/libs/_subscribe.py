# Project: bastproxy
# Filename: plugins/core/web/libs/_subscribe.py
#
# File Description: topic subscriptions on the client socket
#
# By: Bast
"""Topic subscriptions: a client follows a data provider over the client socket."""

# Standard Library
import asyncio
from collections.abc import Callable, Iterable
from typing import Any

from bastproxy.libs.logger import get_logger
from bastproxy.libs.webview import ViewError, tab_ids

from . import _http
from ._store import ProviderListeners, RouteTable, run_snapshot, socket_fields
from ._tls import LOGGER_NAME
from ._ws import SocketConnection, SocketHub, envelope, error_message

# keep module identity across a reload of the plugin (other objects hold this class)
CANRELOAD = False

DEBOUNCE = 0.1


def package_list(packages: Callable[[], Any] | None) -> list[dict[str, str]]:
    """The plugin package versions for the client; empty when none or the lookup fails."""
    if packages is None:
        return []
    try:
        found: Any = packages()
    except Exception:
        get_logger(LOGGER_NAME).exception("could not list the plugin package versions")
        return []
    if not isinstance(found, list):
        get_logger(LOGGER_NAME).error("the plugin package versions are not a list: %r", type(found))
        return []
    return found


def topic_fields(routes: RouteTable, packages: Callable[[], Any] | None = None) -> dict[str, Any]:
    """The topic fields shared by ``hello`` and ``topics``: topics, hints and packages."""
    fields: dict[str, Any] = {"topics": routes.topics()}
    hints = routes.topic_hints()
    if hints:
        fields["topic_hints"] = hints
    found = package_list(packages)
    if found:
        fields["packages"] = found
    return fields


class Subscriptions:
    """Sends a provider's snapshot to the sockets that follow its topic, debounced.

    Which topics a socket follows lives on the socket (``SocketConnection.subscriptions``);
    this keeps only the per-topic timers and flush tasks.
    """

    def __init__(
        self,
        hub: SocketHub,
        routes: Callable[[], RouteTable],
        listeners: ProviderListeners,
        debounce: float = DEBOUNCE,
        prefix: Callable[[], str | None] = lambda: None,
    ) -> None:
        self._hub = hub
        self._routes = routes
        self._listeners = listeners
        self._debounce = debounce
        self._prefix = prefix
        self._timers: dict[str, asyncio.TimerHandle] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        # the tab ids of the last view sent for each view topic (#1066)
        self._tabs: dict[str, frozenset[str]] = {}
        hub.register("subscribe", self._subscribe)
        hub.register("unsubscribe", self._unsubscribe)
        listeners.add(self.changed)

    def close(self) -> None:
        """Stop listening, drop the handlers and cancel timers and flushes."""
        self._listeners.remove(self.changed)
        self._hub.unregister("subscribe")
        self._hub.unregister("unsubscribe")
        for timer in self._timers.values():
            timer.cancel()
        self._timers.clear()
        self._tabs.clear()
        for task in list(self._tasks):
            task.cancel()

    def _followers(self, topic: str) -> list[SocketConnection]:
        return [c for c in self._hub.connections() if topic in c.subscriptions]

    def changed(self, topic: str) -> None:
        """A provider's data changed: schedule one update for the topic."""
        if topic in self._timers or not self._followers(topic):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            get_logger(LOGGER_NAME).warning("no event loop to update subscribers of %s", topic)
            return
        self._timers[topic] = loop.call_later(self._debounce, self._fire, topic)

    def removed(self, topics: Iterable[str]) -> None:
        """Providers were removed: tell their subscribers and drop the subscriptions."""
        for topic in topics:
            timer = self._timers.pop(topic, None)
            if timer is not None:
                timer.cancel()
            self._tabs.pop(topic, None)
            self._drop(topic)

    def tabs_for(self, topic: str) -> frozenset[str] | None:
        """The tab ids of the last view sent for a view topic, or None when none was sent."""
        return self._tabs.get(topic)

    def _remember_tabs(self, topic: str, provider_kind: str, data: Any) -> None:
        """Keep the tab ids of a view just sent; a topic that is not a view keeps none."""
        if provider_kind == "view":
            self._tabs[topic] = tab_ids(data)

    def _drop(self, topic: str) -> None:
        for connection in self._followers(topic):
            connection.subscriptions.discard(topic)
            connection.send(
                error_message("topic_removed", f"the topic {topic} is gone", topic=topic)
            )

    def _fire(self, topic: str) -> None:
        self._timers.pop(topic, None)
        task = asyncio.get_running_loop().create_task(self._flush(topic), name="ws-flush")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @staticmethod
    def _log_failure(topic: str, owner: str, err: Exception) -> None:
        """Log a failed snapshot; a refused view gives its reason, anything else a traceback."""
        if isinstance(err, ViewError):
            get_logger(LOGGER_NAME).error("refused the view of %s (%s): %s", topic, owner, err)
        else:
            get_logger(LOGGER_NAME).error("snapshot of %s failed", topic, exc_info=err)

    async def _flush(self, topic: str) -> None:
        """Send the topic's snapshot to everyone who follows it."""
        if not self._followers(topic):
            return
        route = self._routes().provider_for_topic(topic)
        if route is None or route.provider is None or route.provider.snapshot is None:
            self._drop(topic)
            return
        try:
            async with asyncio.timeout(_http.HANDLER_TIMEOUT):
                data = await run_snapshot(route.provider.snapshot)
                fields = socket_fields(route.provider, data, self._prefix())
        except Exception as err:
            self._log_failure(topic, route.owner, err)
            message = error_message(
                "snapshot_failed", f"the snapshot of {topic} failed", topic=topic
            )
        else:
            self._remember_tabs(topic, route.provider.kind, data)
            message = envelope("update", topic=topic, **fields)
        for connection in self._followers(topic):
            connection.send(message)

    async def _subscribe(self, connection: SocketConnection, message: dict[str, Any]) -> None:
        topic = message.get("topic")
        if not isinstance(topic, str) or not topic:
            connection.send(
                error_message("bad_message", "subscribe needs a string topic", "subscribe")
            )
            return
        route = self._routes().provider_for_topic(topic)
        if route is None or route.provider is None or route.provider.snapshot is None:
            connection.send(
                error_message(
                    "unknown_topic", f"unknown topic {topic[:128]!r}", "subscribe", topic=topic
                )
            )
            return
        try:
            data = await run_snapshot(route.provider.snapshot)
            fields = socket_fields(route.provider, data, self._prefix())
        except TimeoutError:
            raise  # the generic handler timeout answers
        except Exception as err:
            self._log_failure(topic, route.owner, err)
            connection.send(
                error_message(
                    "snapshot_failed", f"the snapshot of {topic} failed", "subscribe", topic=topic
                )
            )
            return
        self._remember_tabs(topic, route.provider.kind, data)
        if connection.send(envelope("snapshot", topic=topic, **fields)):
            connection.subscriptions.add(topic)

    def _unsubscribe(self, connection: SocketConnection, message: dict[str, Any]) -> None:
        topic = message.get("topic")
        if isinstance(topic, str):
            connection.subscriptions.discard(topic)


class TopicAnnouncer:
    """Tells every connected socket the topic list when providers come or go.

    Several changes in one loop turn (a plugin adding many providers) send one message.
    """

    def __init__(
        self,
        hub: SocketHub,
        routes: Callable[[], RouteTable],
        packages: Callable[[], Any] | None = None,
    ) -> None:
        self._hub = hub
        self._routes = routes
        self._packages = packages
        self._pending: asyncio.Handle | None = None
        self._closed = False

    def close(self) -> None:
        """Cancel a pending announcement and send no more."""
        self._closed = True
        if self._pending is not None:
            self._pending.cancel()
            self._pending = None

    def changed(self) -> None:
        """The topic list changed: schedule one announcement."""
        if self._closed or self._pending is not None or self._hub.count() == 0:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            get_logger(LOGGER_NAME).debug("no event loop to announce the topics")
            return
        self._pending = loop.call_soon(self._send)

    def _send(self) -> None:
        self._pending = None
        message = envelope("topics", **topic_fields(self._routes(), self._packages))
        for connection in self._hub.connections():
            connection.send(message)
