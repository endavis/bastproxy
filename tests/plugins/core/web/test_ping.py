"""Socket ping and pong: the reply, bad ids, the per-connection rate limit and close (#1090)."""

import asyncio
import logging
from typing import Any

import pytest

from bastproxy.libs.logger import set_threshold
from bastproxy.plugins.core.web.libs._ping import PING_BURST, PING_REFILL, Pings
from bastproxy.plugins.core.web.libs._tls import LOGGER_NAME
from bastproxy.plugins.core.web.libs._ws import SocketHub

from .schema_check import errors, load_schema


class FakeConnection:
    def __init__(self, view_only: bool = False) -> None:
        self.id = "conn1"
        self.sent: list[dict[str, Any]] = []
        self.view_only = view_only

    def send(self, message: dict[str, Any]) -> bool:
        self.sent.append(message)
        return True


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class Env:
    def __init__(self) -> None:
        self.hub = SocketHub()
        self.clock = Clock()
        self.pings = Pings(self.hub, self.clock)

    async def ping(self, connection: FakeConnection, **fields: Any) -> None:
        handler: Any = self.hub.handlers["ping"]
        result = handler(connection, {"v": 1, "type": "ping", **fields})
        if asyncio.iscoroutine(result):
            await result


@pytest.fixture
def env() -> Env:
    return Env()


@pytest.mark.parametrize("ping_id", ["abc", 7, 0, "x" * 64])
async def test_a_ping_gets_one_pong_with_the_same_id(env: Env, ping_id: Any) -> None:
    connection = FakeConnection()
    await env.ping(connection, id=ping_id)
    assert connection.sent == [{"v": 1, "type": "pong", "id": ping_id}]
    assert not errors(load_schema(), connection.sent[0])


@pytest.mark.parametrize("bad", [None, "", "x" * 65, True, False, [1], {"a": 1}, 1.5])
async def test_a_bad_id_gets_one_bad_message_and_no_pong(env: Env, bad: Any) -> None:
    connection = FakeConnection()
    await env.ping(connection, id=bad)
    assert [m["type"] for m in connection.sent] == ["error"]
    assert connection.sent[0]["code"] == "bad_message"
    assert connection.sent[0]["for"] == "ping"


async def test_a_ping_without_an_id_is_refused(env: Env) -> None:
    connection = FakeConnection()
    await env.ping(connection)
    assert [m["code"] for m in connection.sent] == ["bad_message"]


async def test_the_burst_is_answered_and_the_next_ping_is_dropped(env: Env) -> None:
    connection = FakeConnection()
    for n in range(PING_BURST + 1):
        await env.ping(connection, id=n)
    assert [m["id"] for m in connection.sent] == list(range(PING_BURST))


async def test_one_more_ping_is_answered_after_the_refill_time(env: Env) -> None:
    connection = FakeConnection()
    for n in range(PING_BURST + 1):
        await env.ping(connection, id=n)
    env.clock.now += PING_REFILL
    await env.ping(connection, id="late")
    await env.ping(connection, id="dropped")
    assert connection.sent[-1]["id"] == "late"
    assert len(connection.sent) == PING_BURST + 1


async def test_the_bucket_never_holds_more_than_the_burst(env: Env) -> None:
    connection = FakeConnection()
    await env.ping(connection, id="first")
    env.clock.now += PING_REFILL * 1000
    for n in range(PING_BURST + 3):
        await env.ping(connection, id=n)
    assert len(connection.sent) == 1 + PING_BURST


async def test_a_clock_that_goes_back_does_not_grant_tokens(env: Env) -> None:
    connection = FakeConnection()
    for n in range(PING_BURST):
        await env.ping(connection, id=n)
    env.clock.now -= 50
    await env.ping(connection, id="back")
    assert len(connection.sent) == PING_BURST


async def test_buckets_are_per_connection(env: Env) -> None:
    first, second = FakeConnection(), FakeConnection()
    for n in range(PING_BURST + 2):
        await env.ping(first, id=n)
    await env.ping(second, id="mine")
    assert len(first.sent) == PING_BURST
    assert second.sent == [{"v": 1, "type": "pong", "id": "mine"}]


async def test_a_view_only_connection_gets_its_pong(env: Env) -> None:
    connection = FakeConnection(view_only=True)
    await env.ping(connection, id="v")
    assert connection.sent == [{"v": 1, "type": "pong", "id": "v"}]


async def test_a_dropped_ping_is_logged_once(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    connection = FakeConnection()
    set_threshold(LOGGER_NAME, logging.DEBUG)
    try:
        with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
            for n in range(PING_BURST + 4):
                await env.ping(connection, id=n)
    finally:
        set_threshold(LOGGER_NAME, None)
    assert sum("over the limit" in r.getMessage() for r in caplog.records) == 1


def test_close_unregisters_ping_and_another_can_be_built() -> None:
    hub = SocketHub()
    pings = Pings(hub)
    assert "ping" in hub.handlers
    pings.close()
    assert "ping" not in hub.handlers
    Pings(hub)
    assert "ping" in hub.handlers
