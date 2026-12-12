"""The tab_selected socket message: checks and the notify call (#1066)."""

from typing import Any

import pytest

from bastproxy.plugins.core.web.libs._store import ProviderListeners, RouteTable
from bastproxy.plugins.core.web.libs._subscribe import Subscriptions
from bastproxy.plugins.core.web.libs._tabselect import TabSelections
from bastproxy.plugins.core.web.libs._ws import SocketHub

OWNER = "plugins.test.caller"
VIEW = "test.caller.tabbed"
JSON = "test.caller.plain"


class FakeConnection:
    """Stands in for a socket: records what is sent."""

    def __init__(self, *, view_only: bool = False) -> None:
        self.subscriptions: set[str] = set()
        self.sent: list[dict[str, Any]] = []
        self.view_only = view_only
        self.id = "conn"
        self.client_id: str | None = "client"

    def send(self, message: dict[str, Any]) -> bool:
        self.sent.append(message)
        return True


def tabs_view(*ids: str) -> dict[str, Any]:
    tabs = [{"type": "tab", "id": i, "label": i, "body": []} for i in ids]
    return {"v": 1, "type": "view", "body": [{"type": "tabs", "tabs": tabs}]}


class Env:
    def __init__(self) -> None:
        self.hub = SocketHub()
        self.routes = RouteTable()
        self.subs = Subscriptions(self.hub, lambda: self.routes, ProviderListeners())
        self.notes: list[tuple[Any, ...]] = []
        self.fail = False
        self.selections = TabSelections(
            self.hub, lambda: self.routes, lambda: self.subs, self.notify
        )
        self.routes.add_provider(
            OWNER, "tabbed", lambda: tabs_view("one", "two"), None, "view", None, str
        )
        self.routes.add_provider(OWNER, "plain", lambda: {"a": 1}, None, "json", None, str)

    def notify(self, *args: Any) -> None:
        if self.fail:
            msg = "boom"
            raise RuntimeError(msg)
        self.notes.append(args)

    async def follow(self, connection: FakeConnection, topic: str = VIEW) -> None:
        sock: Any = connection
        self.hub.add(sock)
        await self.hub.handlers["subscribe"](sock, {"v": 1, "type": "subscribe", "topic": topic})
        connection.sent.clear()

    def select(self, connection: FakeConnection, **fields: Any) -> None:
        message = {"v": 1, "type": "tab_selected", **fields}
        sock: Any = connection
        self.hub.handlers["tab_selected"](sock, message)


@pytest.fixture
def env() -> Env:
    return Env()


async def test_a_valid_report_notifies_once_with_the_payload(env: Env) -> None:
    connection = FakeConnection()
    await env.follow(connection)
    env.select(connection, topic=VIEW, tab="two")
    assert connection.sent == []
    assert env.notes == [(OWNER, "tabbed", VIEW, "two", connection)]


async def test_a_view_only_session_may_report(env: Env) -> None:
    connection = FakeConnection(view_only=True)
    await env.follow(connection)
    env.select(connection, topic=VIEW, tab="one")
    assert len(env.notes) == 1


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"topic": VIEW},
        {"tab": "one"},
        {"topic": 5, "tab": "one"},
        {"topic": "", "tab": "one"},
        {"topic": "x" * 257, "tab": "one"},
        {"topic": VIEW, "tab": 5},
        {"topic": VIEW, "tab": ""},
        {"topic": VIEW, "tab": "One"},
        {"topic": VIEW, "tab": "a b"},
    ],
)
async def test_a_malformed_report_is_a_bad_message(env: Env, fields: dict[str, Any]) -> None:
    connection = FakeConnection()
    await env.follow(connection)
    env.select(connection, **fields)
    assert [(m["code"], m["for"]) for m in connection.sent] == [("bad_message", "tab_selected")]
    assert env.notes == []


async def test_an_unknown_topic_is_refused(env: Env) -> None:
    connection = FakeConnection()
    await env.follow(connection)
    env.select(connection, topic="no.such", tab="one")
    assert [(m["code"], m["topic"]) for m in connection.sent] == [("unknown_topic", "no.such")]
    assert env.notes == []


async def test_a_topic_that_is_not_a_view_is_refused(env: Env) -> None:
    connection = FakeConnection()
    await env.follow(connection, JSON)
    env.select(connection, topic=JSON, tab="one")
    assert [m["code"] for m in connection.sent] == ["unknown_topic"]
    assert env.notes == []


async def test_a_view_the_socket_does_not_follow_is_refused(env: Env) -> None:
    connection = FakeConnection()
    env.hub.add(connection)  # type: ignore[arg-type]  # reason: a stand-in socket
    env.select(connection, topic=VIEW, tab="one")
    assert [m["code"] for m in connection.sent] == ["unknown_topic"]
    assert env.notes == []


async def test_a_tab_that_is_not_in_the_view_is_refused(env: Env) -> None:
    connection = FakeConnection()
    await env.follow(connection)
    env.select(connection, topic=VIEW, tab="nope")
    assert [(m["code"], m["for"], m["topic"]) for m in connection.sent] == [
        ("unknown_tab", "tab_selected", VIEW)
    ]
    assert env.notes == []


async def test_an_error_goes_only_to_the_reporting_socket(env: Env) -> None:
    first, second = FakeConnection(), FakeConnection()
    await env.follow(first)
    await env.follow(second)
    env.select(first, topic=VIEW, tab="nope")
    assert len(first.sent) == 1
    assert second.sent == []


async def test_two_clients_each_raise_their_own_report(env: Env) -> None:
    first, second = FakeConnection(), FakeConnection()
    await env.follow(first)
    await env.follow(second)
    env.select(first, topic=VIEW, tab="one")
    env.select(second, topic=VIEW, tab="two")
    assert [(n[3], n[4]) for n in env.notes] == [("one", first), ("two", second)]


async def test_a_notify_that_raises_reaches_the_hub_which_answers_internal(env: Env) -> None:
    connection = FakeConnection()
    await env.follow(connection)
    env.fail = True
    message = {"v": 1, "type": "tab_selected", "topic": VIEW, "tab": "one"}
    with pytest.raises(RuntimeError):
        env.hub.handlers["tab_selected"](connection, message)  # type: ignore[arg-type]


def test_close_unregisters_the_handler(env: Env) -> None:
    assert "tab_selected" in env.hub.handlers
    env.selections.close()
    assert "tab_selected" not in env.hub.handlers
    env.subs.close()
