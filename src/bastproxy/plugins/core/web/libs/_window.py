# Project: bastproxy
# Filename: plugins/core/web/libs/_window.py
#
# File Description: the window_action server message
#
# By: Bast
"""Window actions: a plugin shows, hides or sets an option on its window in connected clients.

A window action is an event, not state, so it is a socket message and not a view field. It goes
to every open socket, view-only ones included: it changes only that client's display.
"""

# Standard Library
from typing import Any

from ._ws import SocketHub, envelope

# keep module identity across a reload of the plugin (other objects hold these functions)
CANRELOAD = False


def window_action_message(topic: str, action: str, value: object = None) -> dict[str, Any]:
    """The ``window_action`` message; ``value`` is left out only when it is None."""
    if value is None:
        return envelope("window_action", topic=topic, action=action)
    return envelope("window_action", topic=topic, action=action, value=value)


def broadcast(hub: SocketHub, message: dict[str, Any]) -> int:
    """Send a message to every open socket and return how many got it."""
    count = 0
    for connection in hub.connections():
        connection.send(message)
        count += 1
    return count
