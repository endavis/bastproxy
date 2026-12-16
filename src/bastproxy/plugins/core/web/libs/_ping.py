# Project: bastproxy
# Filename: plugins/core/web/libs/_ping.py
#
# File Description: the ping/pong heartbeat of the client socket
#
# By: Bast
"""Socket heartbeat: a client sends ``ping`` with an id and gets one ``pong`` with the same id.

The reply is sent at once and nothing else is sent. A connection may ping at most ``PING_BURST``
times at once and then one per ``PING_REFILL`` seconds; a ping over the limit is dropped without
a reply.
"""

# Standard Library
import time
import weakref
from collections.abc import Callable
from typing import Any

from bastproxy.libs.logger import get_logger

from ._call import valid_id
from ._tls import LOGGER_NAME
from ._ws import SocketConnection, SocketHub, envelope, error_message

# keep module identity across a reload of the plugin (other objects hold these classes)
CANRELOAD = False

# pings a connection may send at once, and the seconds it takes to earn one more
PING_BURST = 5
PING_REFILL = 1.0


class _Bucket:
    """A token bucket: ``PING_BURST`` tokens at most, one more every ``PING_REFILL`` seconds."""

    def __init__(self, now: float) -> None:
        self.tokens = float(PING_BURST)
        self.stamp = now
        self.warned = False

    def allow(self, now: float) -> bool:
        """Take a token and return True, or return False when none is left."""
        elapsed = max(0.0, now - self.stamp)
        self.stamp = now
        self.tokens = min(float(PING_BURST), self.tokens + elapsed / PING_REFILL)
        if self.tokens >= 1.0:
            self.tokens -= 1.0
            return True
        return False


class Pings:
    """Handles the ``ping`` message: answers with a ``pong`` carrying the same id."""

    def __init__(self, hub: SocketHub, clock: Callable[[], float] = time.monotonic) -> None:
        self._hub = hub
        self._clock = clock
        self._buckets: weakref.WeakKeyDictionary[Any, _Bucket] = weakref.WeakKeyDictionary()
        hub.register("ping", self._ping)

    def close(self) -> None:
        """Drop the handler."""
        self._hub.unregister("ping")

    async def _ping(self, connection: SocketConnection, message: dict[str, Any]) -> None:
        ping_id = message.get("id")
        if not valid_id(ping_id):
            connection.send(
                error_message(
                    "bad_message",
                    "ping needs an id, a string of up to 64 characters or an integer",
                    "ping",
                )
            )
            return
        now = self._clock()
        bucket = self._buckets.get(connection)
        if bucket is None:
            bucket = self._buckets[connection] = _Bucket(now)
        if not bucket.allow(now):
            if not bucket.warned:
                bucket.warned = True
                get_logger(LOGGER_NAME).debug(
                    "dropping pings from %s over the limit", connection.id
                )
            return
        connection.send(envelope("pong", id=ping_id))
