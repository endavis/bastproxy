"""Connection limits on a real listener: per address, in all, and for sockets (#1149)."""

import asyncio
import contextlib
import sys
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from bastproxy.plugins.core.web.libs import _http
from bastproxy.plugins.core.web.libs._http import (
    MAX_CONNECTIONS,
    MAX_CONNECTIONS_PER_ADDRESS,
    MAX_SOCKETS,
)
from bastproxy.plugins.core.web.libs._server import WebApp, WebServer
from bastproxy.plugins.core.web.libs._store import PageStore, SessionStore

from .conftest import get_request, http_get

# Linux and Windows answer on all of 127.0.0.0/8; macOS sets up 127.0.0.1 alone.
needs_loopback_range = pytest.mark.skipif(
    sys.platform == "darwin",
    reason="connects from 127.0.0.2 and up, which macOS does not set up",
)

Conn = tuple[asyncio.StreamReader, asyncio.StreamWriter]


class Listener:
    """A listener on 127.0.0.1 with one logged-in session."""

    def __init__(self, server: WebServer, app: WebApp, sessions: SessionStore, port: int) -> None:
        self.server = server
        self.app = app
        self.sessions = sessions
        self.port = port
        self.sid = sessions.create(3600)
        self.held: list[Conn] = []

    async def hold(self, source: str = "127.0.0.1") -> Conn:
        """Open a connection that sends nothing, from the given local address."""
        conn = await asyncio.open_connection("127.0.0.1", self.port, local_addr=(source, 0))
        self.held.append(conn)
        return conn

    async def refused(self, source: str) -> bool:
        """True when a new connection from ``source`` is closed by the server at once."""
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", self.port, local_addr=(source, 0)
        )
        try:
            return await asyncio.wait_for(reader.read(), 2) == b""
        finally:
            writer.close()

    async def served(self, source: str) -> bool:
        """True when a request from ``source`` gets an answer."""
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", self.port, local_addr=(source, 0)
        )
        try:
            writer.write(get_request("/p/unknown"))
            await writer.drain()
            return (await asyncio.wait_for(reader.read(), 2)).startswith(b"HTTP/1.1 404")
        finally:
            writer.close()

    async def socket(self) -> Any:
        return await connect(
            f"ws://127.0.0.1:{self.port}/ws",
            origin=f"http://127.0.0.1:{self.port}",  # type: ignore[arg-type]
            additional_headers={"Cookie": f"bpsession={self.sid}"},
            open_timeout=5,
        )


async def settle(condition: Callable[[], bool], limit: float = 3.0) -> None:
    """Wait until ``condition`` holds."""
    loop = asyncio.get_running_loop()
    end = loop.time() + limit
    while not condition():
        assert loop.time() < end, "the condition did not hold in time"
        await asyncio.sleep(0.01)


@pytest.fixture
async def listener() -> AsyncIterator[Listener]:
    sessions = SessionStore()
    holder: dict[str, Listener] = {}
    app = WebApp(
        PageStore(),
        sessions=sessions,
        allowed_origins=lambda: [f"http://127.0.0.1:{holder['l'].port}/"],
        proxy_version="9.9.9",
    )
    server = WebServer()
    port = await server.start("127.0.0.1", 0, app, None)
    holder["l"] = Listener(server, app, sessions, port)
    yield holder["l"]
    for _, writer in holder["l"].held:
        writer.close()
    server.close()
    await server.wait_closed()


@needs_loopback_range
async def test_one_address_at_its_share_does_not_stop_another(listener: Listener) -> None:
    for _ in range(MAX_CONNECTIONS_PER_ADDRESS):
        await listener.hold("127.0.0.1")
    await settle(lambda: len(listener.server._pending) == MAX_CONNECTIONS_PER_ADDRESS)
    assert await listener.refused("127.0.0.1")
    assert await listener.served("127.0.0.2")


@needs_loopback_range
async def test_the_total_is_shared_between_addresses(listener: Listener) -> None:
    sources = [f"127.0.0.{n}" for n in range(2, 2 + MAX_CONNECTIONS // MAX_CONNECTIONS_PER_ADDRESS)]
    for source in sources:
        for _ in range(MAX_CONNECTIONS_PER_ADDRESS):
            await listener.hold(source)
    await settle(lambda: len(listener.server._pending) == MAX_CONNECTIONS)
    assert await listener.refused("127.0.0.100")


async def test_a_slot_is_released_when_the_request_is_complete(listener: Listener) -> None:
    release = asyncio.Event()

    async def slow_dispatch(request: Any) -> Any:
        await release.wait()
        return await original(request)

    original = listener.app.dispatch
    listener.app.dispatch = slow_dispatch  # type: ignore[method-assign]
    for _ in range(MAX_CONNECTIONS_PER_ADDRESS - 1):
        await listener.hold()
    reader, writer = await listener.hold()
    await settle(lambda: len(listener.server._pending) == MAX_CONNECTIONS_PER_ADDRESS)
    writer.write(get_request("/p/unknown"))
    await writer.drain()
    # the request is complete and its answer is still held back: the share has a free slot
    await settle(lambda: len(listener.server._pending) == MAX_CONNECTIONS_PER_ADDRESS - 1)
    assert len(listener.server._writers) == MAX_CONNECTIONS_PER_ADDRESS
    extra = await listener.hold()
    await settle(lambda: len(listener.server._pending) == MAX_CONNECTIONS_PER_ADDRESS)
    release.set()
    assert (await asyncio.wait_for(reader.read(), 2)).startswith(b"HTTP/1.1 404")
    del extra


async def test_slots_are_released_on_timeout(
    listener: Listener, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_http, "READ_TIMEOUT", 0.2)
    for _ in range(MAX_CONNECTIONS_PER_ADDRESS):
        await listener.hold()
    await settle(lambda: len(listener.server._pending) == MAX_CONNECTIONS_PER_ADDRESS)
    await settle(lambda: not listener.server._pending)
    assert await listener.served("127.0.0.1")


async def test_slots_are_released_when_the_peer_aborts(listener: Listener) -> None:
    for _ in range(MAX_CONNECTIONS_PER_ADDRESS):
        await listener.hold()
    await settle(lambda: len(listener.server._pending) == MAX_CONNECTIONS_PER_ADDRESS)
    for _, writer in listener.held:
        writer.transport.abort()
    await settle(lambda: not listener.server._pending and not listener.server._writers)
    assert await listener.served("127.0.0.1")


@needs_loopback_range
async def test_sockets_do_not_use_request_slots(listener: Listener) -> None:
    sockets = [await listener.socket() for _ in range(MAX_CONNECTIONS_PER_ADDRESS + 1)]
    try:
        await settle(lambda: len(listener.server._socket_writers) == len(sockets))
        assert not listener.server._pending
        for _ in range(MAX_CONNECTIONS_PER_ADDRESS):
            await listener.hold()
        await settle(lambda: len(listener.server._pending) == MAX_CONNECTIONS_PER_ADDRESS)
        assert await listener.refused("127.0.0.1")
        assert await listener.served("127.0.0.2")
    finally:
        for conn in sockets:
            await conn.close()


async def test_the_socket_cap_refuses_the_next_upgrade(listener: Listener) -> None:
    sockets: list[Any] = []
    try:
        for _ in range(MAX_SOCKETS):
            sockets.append(await listener.socket())
        await settle(lambda: len(listener.server._socket_writers) == MAX_SOCKETS)
        with pytest.raises(InvalidStatus) as excinfo:
            await listener.socket()
        assert excinfo.value.response.status_code == 503
        # a plain request is still served while the sockets stay open
        status, _, _ = await http_get(listener.port, get_request("/p/unknown"))
        assert status == 404
        # a closed socket frees its place
        await sockets.pop().close()
        await settle(lambda: len(listener.server._socket_writers) == MAX_SOCKETS - 1)
        sockets.append(await listener.socket())
    finally:
        for conn in sockets:
            with contextlib.suppress(Exception):
                await conn.close()
