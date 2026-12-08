"""The topic end to end: real route table and subscriptions, a stub plugin (#919)."""

import asyncio
from typing import Any

from bastproxy.plugins.core.web.libs._store import ProviderListeners, RouteTable
from bastproxy.plugins.core.web.libs._subscribe import Subscriptions
from bastproxy.plugins.core.web.libs._ws import SocketHub
from bastproxy.plugins.web.plugins.plugin._plugins import PluginsPlugin

from ._world import ALPHA
from .test_plugin import Stub

TOPIC = "web.plugins.state"
DEBOUNCE = 0.02


class FakeConnection:
    def __init__(self) -> None:
        self.subscriptions: set[str] = set()
        self.sent: list[dict[str, Any]] = []

    def send(self, message: dict[str, Any]) -> bool:
        self.sent.append(message)
        return True


class Wired(Stub):
    """The stub plugin with its provider in a real route table and its changes listened to."""

    def __init__(self) -> None:
        super().__init__()
        self.hub = SocketHub()
        self.routes = RouteTable()
        self.listeners = ProviderListeners()
        Subscriptions(self.hub, lambda: self.routes, self.listeners, DEBOUNCE)

    def api(self, name: str) -> Any:
        if name == "plugins.core.web:web.provider.add":
            return lambda owner, topic, snapshot: self.routes.add_provider(
                owner, topic, snapshot, None, "json", None, str
            )
        if name == "plugins.core.web:web.provider.changed.raise":
            return lambda owner, topic: self.listeners.notify(f"web.plugins.{topic}")
        return super().api(name)


async def follow(wired: Wired) -> FakeConnection:
    connection = FakeConnection()
    wired.hub.add(connection)  # type: ignore[arg-type]  # reason: a stand-in socket
    handler: Any = wired.hub.handlers["subscribe"]
    result = handler(connection, {"v": 1, "type": "subscribe", "topic": TOPIC})
    if asyncio.iscoroutine(result):
        await result
    return connection


async def settle() -> None:
    await asyncio.sleep(DEBOUNCE * 5)


async def test_the_snapshot_then_updates_on_setting_unload_and_load() -> None:
    wired = Wired()
    PluginsPlugin._phook_add_web(wired)
    connection = await follow(wired)
    first = connection.sent.pop()
    assert first["type"] == "snapshot"
    assert first["topic"] == TOPIC
    assert first["data"]["settings"][ALPHA]["count"] == 5

    wired.world.values[ALPHA]["count"] = 8
    wired.record = {"oldvalue": 5, "newvalue": 8}
    PluginsPlugin._eventcb_setting_modified(wired)  # type: ignore[arg-type]
    await settle()
    (update,) = connection.sent
    assert update["type"] == "update"
    assert update["data"]["settings"][ALPHA]["count"] == 8
    connection.sent.clear()

    wired.world.loaded.remove(ALPHA)
    wired.record = {"plugin_id": ALPHA}
    PluginsPlugin._eventcb_plugin_unloaded(wired)
    await settle()
    (update,) = connection.sent
    assert ALPHA not in [p["id"] for p in update["data"]["plugins"]]
    connection.sent.clear()

    wired.world.loaded.append(ALPHA)
    PluginsPlugin._eventcb_plugin_loaded(wired)
    await settle()
    (update,) = connection.sent
    assert ALPHA in [p["id"] for p in update["data"]["plugins"]]
