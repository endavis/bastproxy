# Project: bastproxy
# Filename: plugins/core/web/libs/_tabselect.py
#
# File Description: a client tells the proxy which tab of a view the user selected
#
# By: Bast
"""Tab selection: a web client reports the tab the user opened in a view (#1066).

Core checks the report against the last view it sent for the topic and passes it on
through ``notify``, without reading anything MUD specific.
"""

# Standard Library
from collections.abc import Callable
from typing import Any

from bastproxy.libs.webview import TAB_ID_RE

from ._store import RouteTable
from ._subscribe import Subscriptions
from ._ws import SocketConnection, SocketHub, error_message

# keep module identity across a reload of the plugin (other objects hold this class)
CANRELOAD = False

MAX_TAB_TOPIC = 256

# (owner, provider name, topic, tab, the reporting connection) -> None
TabNotify = Callable[[str, str, str, str, SocketConnection], None]


class TabSelections:
    """Handles the ``tab_selected`` message: checks it and calls ``notify``; no reply."""

    def __init__(
        self,
        hub: SocketHub,
        routes: Callable[[], RouteTable],
        subscriptions: Callable[[], Subscriptions],
        notify: TabNotify,
    ) -> None:
        self._hub = hub
        self._routes = routes
        self._subscriptions = subscriptions
        self._notify = notify
        hub.register("tab_selected", self._tab_selected)

    def close(self) -> None:
        """Drop the handler."""
        self._hub.unregister("tab_selected")

    def _tab_selected(self, connection: SocketConnection, message: dict[str, Any]) -> None:
        topic = message.get("topic")
        tab = message.get("tab")
        if (
            not isinstance(topic, str)
            or not 0 < len(topic) <= MAX_TAB_TOPIC
            or not isinstance(tab, str)
            or TAB_ID_RE.fullmatch(tab) is None
        ):
            connection.send(
                error_message(
                    "bad_message",
                    "tab_selected needs a string topic and a tab id",
                    "tab_selected",
                )
            )
            return
        route = self._routes().provider_for_topic(topic)
        if (
            route is None
            or route.provider is None
            or route.provider.kind != "view"
            or topic not in connection.subscriptions
        ):
            connection.send(
                error_message(
                    "unknown_topic",
                    f"unknown view topic {topic[:128]!r}",
                    "tab_selected",
                    topic=topic,
                )
            )
            return
        known = self._subscriptions().tabs_for(topic)
        if known is None or tab not in known:
            connection.send(
                error_message(
                    "unknown_tab",
                    f"the view {topic} has no tab {tab!r}",
                    "tab_selected",
                    topic=topic,
                )
            )
            return
        self._notify(route.owner, route.provider.name, topic, tab, connection)
