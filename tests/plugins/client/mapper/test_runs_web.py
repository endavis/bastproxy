"""The ``run`` provider over the real ``Subscriptions`` of the web plugin (#1224)."""

import asyncio
from typing import Any

import pytest

from bastproxy.plugins.client.mapper.libs._runs import Runs
from bastproxy.plugins.client.mapper.plugin._mapper import MapperPlugin
from bastproxy.plugins.core.web.libs._store import ProviderListeners, RouteTable
from bastproxy.plugins.core.web.libs._subscribe import Subscriptions
from bastproxy.plugins.core.web.libs._ws import SocketHub

from .conftest import OWNER, Harness

TOPIC = "client.mapper.run"
DEBOUNCE = 0.02


class FakeConnection:
    """Stands in for a socket: records what is sent."""

    def __init__(self, *, view_only: bool = False) -> None:
        self.subscriptions: set[str] = set()
        self.sent: list[dict[str, Any]] = []
        self.view_only = view_only

    def send(self, message: dict[str, Any]) -> bool:
        self.sent.append(message)
        return True


class Env:
    """The mapper's providers in a real route table, with subscriptions on top."""

    def __init__(self, harness: Harness) -> None:
        self.plugin = harness.plugin
        self.hub = SocketHub()
        self.routes = RouteTable()
        self.listeners = ProviderListeners()
        self.subs = Subscriptions(self.hub, lambda: self.routes, self.listeners, DEBOUNCE)
        table = self.plugin.api.table
        table["plugins.core.web:web.provider.add"] = self._add_provider
        table["plugins.core.web:web.provider.changed.raise"] = self._changed
        self.load()

    def load(self) -> None:
        MapperPlugin._phook_add_web_providers(self.plugin)

    def _add_provider(self, owner: str, name: str, snapshot: Any) -> Any:
        return self.routes.add_provider(owner, name, snapshot, None, "json", None, lambda s: s)

    def _changed(self, owner: str, name: str) -> bool:
        route = self.routes.provider(owner, name)
        assert route is not None
        assert route.provider is not None
        self.listeners.notify(route.provider.topic)
        return True

    def connect(self, *, view_only: bool = False) -> FakeConnection:
        connection = FakeConnection(view_only=view_only)
        self.hub.add(connection)  # type: ignore[arg-type]  # reason: a stand-in socket
        return connection

    async def subscribe(self, connection: FakeConnection) -> None:
        handler: Any = self.hub.handlers["subscribe"]
        result = handler(connection, {"v": 1, "type": "subscribe", "topic": TOPIC})
        if asyncio.iscoroutine(result):
            await result

    def run(self) -> None:
        """A run starts, as a goto would start one."""
        self.plugin._run_started()

    @staticmethod
    async def settle() -> None:
        await asyncio.sleep(DEBOUNCE * 5)


@pytest.fixture
def env(harness: Harness) -> Env:
    return Env(harness)


def _kinds(connection: FakeConnection) -> list[str]:
    return [m["type"] for m in connection.sent]


async def test_before_any_run_the_snapshot_is_null_and_a_run_sends_one_update(env: Env) -> None:
    connection = env.connect()
    await env.subscribe(connection)
    assert connection.sent == [{"v": 1, "type": "snapshot", "topic": TOPIC, "data": None}]
    connection.sent.clear()
    env.run()
    await env.settle()
    assert _kinds(connection) == ["update"]
    assert set(connection.sent[0]["data"]) == {"id"}
    assert connection.sent[0]["data"]["id"] == env.plugin.runs.id


async def test_a_new_connection_after_a_run_gets_a_snapshot_and_no_update(env: Env) -> None:
    env.run()
    await env.settle()
    connection = env.connect()
    await env.subscribe(connection)
    await env.settle()
    assert _kinds(connection) == ["snapshot"]
    assert connection.sent[0]["data"] == {"id": env.plugin.runs.id}


async def test_subscribing_while_the_timer_runs_repeats_the_same_id(env: Env) -> None:
    first = env.connect()
    await env.subscribe(first)
    first.sent.clear()
    env.run()
    late = env.connect()
    await env.subscribe(late)
    await env.settle()
    assert _kinds(late) == ["snapshot", "update"]
    assert late.sent[0]["data"] == late.sent[1]["data"]


async def test_two_runs_inside_the_debounce_send_one_update_with_the_newest_id(env: Env) -> None:
    connection = env.connect()
    await env.subscribe(connection)
    connection.sent.clear()
    env.run()
    first = env.plugin.runs.id
    env.run()
    await env.settle()
    assert _kinds(connection) == ["update"]
    assert connection.sent[0]["data"]["id"] == env.plugin.runs.id
    assert env.plugin.runs.id != first


async def test_a_view_only_connection_gets_the_same_messages(env: Env) -> None:
    full, view = env.connect(), env.connect(view_only=True)
    for connection in (full, view):
        await env.subscribe(connection)
    env.run()
    await env.settle()
    assert view.sent == full.sent
    assert _kinds(view) == ["snapshot", "update"]


async def test_a_game_report_is_sent_like_a_mapper_run(env: Env) -> None:
    connection = env.connect()
    await env.subscribe(connection)
    connection.sent.clear()
    assert env.plugin._api_character_running_set("plugins.test.game", True) is True
    await env.settle()
    assert _kinds(connection) == ["update"]


async def test_removed_and_added_again_gives_topic_removed_then_a_null_snapshot(env: Env) -> None:
    env.run()
    connection = env.connect()
    await env.subscribe(connection)
    connection.sent.clear()
    env.routes.remove(OWNER)
    env.subs.removed([TOPIC])
    assert [(m["type"], m["code"]) for m in connection.sent] == [("error", "topic_removed")]
    assert connection.subscriptions == set()
    env.plugin.runs = Runs()
    env.load()
    connection.sent.clear()
    await env.subscribe(connection)
    assert connection.sent == [{"v": 1, "type": "snapshot", "topic": TOPIC, "data": None}]
