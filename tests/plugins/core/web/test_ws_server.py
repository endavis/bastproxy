"""The /ws endpoint on the listener: handshake refusals, messages, limits and closing (#842)."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidMessage, InvalidStatus

from bastproxy.plugins.core.web.libs import _ws
from bastproxy.plugins.core.web.libs._http import CSP, MAX_SOCKETS
from bastproxy.plugins.core.web.libs._server import WebApp, WebServer
from bastproxy.plugins.core.web.libs._store import PageStore, SessionStore

from .conftest import MakeCert, get_request, http_get, needs_openssl

OPEN_TIMEOUT = 5


class Env:
    """A listener with a session store and one logged-in session."""

    def __init__(self, server: WebServer, sessions: SessionStore, port: int) -> None:
        self.server = server
        self.sessions = sessions
        self.port = port
        self.sid = sessions.create(3600)

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def open(
        self, *, sid: str | None = "", origin: str | None = "", path: str = "/ws", **kwargs: Any
    ) -> ClientConnection:
        headers = {}
        cookie = self.sid if sid == "" else sid
        if cookie is not None:
            headers["Cookie"] = f"bpsession={cookie}"
        return await connect(
            f"ws://127.0.0.1:{self.port}{path}",
            origin=self.origin if origin == "" else origin,  # type: ignore[arg-type]
            additional_headers=headers,
            open_timeout=OPEN_TIMEOUT,
            **kwargs,
        )


@pytest.fixture
async def env() -> AsyncIterator[Env]:
    sessions = SessionStore()
    server = WebServer()
    holder: dict[str, Env] = {}
    app = WebApp(
        PageStore(),
        sessions=sessions,
        allowed_origins=lambda: [holder["env"].origin + "/"],
        proxy_version="9.9.9",
    )
    port = await server.start("127.0.0.1", 0, app, None)
    holder["env"] = Env(server, sessions, port)
    yield holder["env"]
    server.close()
    await server.wait_closed()


async def recv_json(conn: ClientConnection) -> dict[str, Any]:
    async with asyncio.timeout(OPEN_TIMEOUT):
        data = json.loads(await conn.recv())
    assert isinstance(data, dict)
    return data


async def closed_with(conn: ClientConnection) -> tuple[int, str]:
    async with asyncio.timeout(OPEN_TIMEOUT):
        with pytest.raises(ConnectionClosed):
            await conn.recv()
    assert conn.close_code is not None
    return conn.close_code, conn.close_reason or ""


async def wait_for(condition: Any) -> None:
    for _ in range(OPEN_TIMEOUT * 100):
        if condition():
            return
        await asyncio.sleep(0.01)
    pytest.fail("the condition did not become true")


async def refused(env: Env, **kwargs: Any) -> InvalidStatus:
    with pytest.raises(InvalidStatus) as info:
        await env.open(**kwargs)
    return info.value


async def test_hello_carries_a_connection_id_and_no_session_id(env: Env) -> None:
    async with await env.open() as conn:
        hello = await recv_json(conn)
        assert hello["v"] == 1
        assert hello["type"] == "hello"
        assert hello["protocol"] == 1
        assert hello["proxy"] == "9.9.9"
        assert isinstance(hello["connection"], str)
        assert hello["connection"] != env.sid
        assert env.sid not in json.dumps(hello)
        assert set(hello) == {
            "v",
            "type",
            "protocol",
            "proxy",
            "connection",
            "topics",
            "view_only",
        }
        assert hello["view_only"] is False
        assert hello["topics"] == []
        assert env.server.sockets.count() == 1
    await wait_for(lambda: env.server.sockets.count() == 0)


@pytest.mark.parametrize("sid", [None, "forged"])
async def test_no_or_forged_session_is_401(env: Env, sid: str | None) -> None:
    error = await refused(env, sid=sid)
    assert error.response.status_code == 401
    assert env.server.sockets.count() == 0


async def test_refused_responses_carry_the_security_headers(env: Env) -> None:
    error = await refused(env, origin="http://evil.example")
    headers = error.response.headers
    assert error.response.status_code == 403
    assert headers["Content-Security-Policy"] == CSP
    assert headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize("origin", ["http://evil.example", "null", None])
async def test_a_foreign_or_missing_origin_is_403(env: Env, origin: str | None) -> None:
    assert (await refused(env, origin=origin)).response.status_code == 403


async def test_the_origin_is_compared_normalised(env: Env) -> None:
    async with await env.open(origin=f"HTTP://127.0.0.1:{env.port}"):
        pass


async def test_a_repeated_origin_is_403(env: Env) -> None:
    raw = (
        f"GET /ws HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n"
        f"Cookie: bpsession={env.sid}\r\nOrigin: {env.origin}\r\nOrigin: {env.origin}\r\n\r\n"
    ).encode()
    assert (await http_get(env.port, raw))[0] == 403


def upgrade_request(env: Env, *, key: bool = True, connection: bool = True) -> bytes:
    lines = ["GET /ws HTTP/1.1", "Host: x", "Upgrade: websocket"]
    if connection:
        lines.append("Connection: Upgrade")
    if key:
        lines.append("Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==")
    lines += [
        "Sec-WebSocket-Version: 13",
        f"Cookie: bpsession={env.sid}",
        f"Origin: {env.origin}",
    ]
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


async def test_a_missing_key_is_400_and_a_missing_connection_header_is_426(env: Env) -> None:
    status, headers, _ = await http_get(env.port, upgrade_request(env, key=False))
    assert status == 400
    assert headers["content-security-policy"] == CSP
    status, headers, _ = await http_get(env.port, upgrade_request(env, connection=False))
    assert status == 426
    assert headers["upgrade"] == "websocket"


async def test_ws_without_an_upgrade_is_404(env: Env) -> None:
    assert (await http_get(env.port, get_request("/ws")))[0] == 404


async def test_pages_are_unchanged_with_a_socket_open(env: Env) -> None:
    async with await env.open() as conn:
        await recv_json(conn)
        raw = f"GET / HTTP/1.1\r\nCookie: bpsession={env.sid}\r\n\r\n".encode()
        status, headers, _ = await http_get(env.port, raw)
        assert status == 200
        assert headers["content-security-policy"] == CSP


async def test_unknown_type_gives_an_error_and_the_socket_stays_open(env: Env) -> None:
    async with await env.open() as conn:
        await recv_json(conn)
        await conn.send(json.dumps({"v": 1, "type": "nope"}))
        error = await recv_json(conn)
        assert error == {
            "v": 1,
            "type": "error",
            "code": "unknown_type",
            "message": "unknown message type 'nope'",
            "for": "nope",
        }
        await conn.send("{not json")
        assert (await recv_json(conn))["code"] == "bad_json"
        await conn.send(json.dumps({"v": 2, "type": "x"}))
        assert (await recv_json(conn))["code"] == "version"
        await conn.send("[]")
        assert (await recv_json(conn))["code"] == "bad_message"


async def test_sync_and_async_handlers_run_and_a_raising_one_gives_internal(env: Env) -> None:
    hub = env.server.sockets

    def sync(conn: _ws.SocketConnection, message: dict[str, Any]) -> None:
        conn.send({"v": 1, "type": "echo", "n": message["n"]})

    async def slow(conn: _ws.SocketConnection, message: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        conn.send({"v": 1, "type": "late"})

    def boom(conn: _ws.SocketConnection, message: dict[str, Any]) -> None:
        raise RuntimeError

    hub.register("sync", sync)
    hub.register("slow", slow)
    hub.register("boom", boom)
    async with await env.open() as conn:
        await recv_json(conn)
        await conn.send(json.dumps({"v": 1, "type": "sync", "n": 3}))
        assert await recv_json(conn) == {"v": 1, "type": "echo", "n": 3}
        await conn.send(json.dumps({"v": 1, "type": "slow"}))
        assert (await recv_json(conn))["type"] == "late"
        await conn.send(json.dumps({"v": 1, "type": "boom"}))
        error = await recv_json(conn)
        assert error["code"] == "internal"
        assert error["for"] == "boom"
        await conn.send(json.dumps({"v": 1, "type": "sync", "n": 4}))
        assert (await recv_json(conn))["n"] == 4


async def test_a_handler_that_times_out_gives_internal(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bastproxy.plugins.core.web.libs._http.HANDLER_TIMEOUT", 0.05)

    async def hang(conn: _ws.SocketConnection, message: dict[str, Any]) -> None:
        await asyncio.sleep(10)

    env.server.sockets.register("hang", hang)
    async with await env.open() as conn:
        await recv_json(conn)
        await conn.send(json.dumps({"v": 1, "type": "hang"}))
        assert (await recv_json(conn))["code"] == "internal"


async def test_a_binary_frame_closes_with_1003_and_the_listener_survives(env: Env) -> None:
    async with await env.open() as conn:
        await recv_json(conn)
        await conn.send(b"\x00")
        assert (await closed_with(conn))[0] == 1003
    assert (await http_get(env.port, get_request("/nothing")))[0] == 404


async def test_an_oversized_message_closes_with_1009(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_ws, "MAX_MESSAGE", 100)
    async with await env.open() as conn:
        await recv_json(conn)
        await conn.send("x" * 500)
        assert (await closed_with(conn))[0] == 1009
    assert (await http_get(env.port, get_request("/nothing")))[0] == 404


async def test_a_full_send_queue_closes_with_1008(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_ws, "SEND_QUEUE_LIMIT", 2)
    async with await env.open() as conn:
        await recv_json(conn)
        (server_side,) = list(env.server.sockets._connections)
        results = [server_side.send({"v": 1, "type": "x"}) for _ in range(10)]
        assert False in results
        code, reason = await closed_with(conn)
        assert (code, reason) == (1008, "send queue full")


async def test_no_traffic_closes_with_1011(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_ws, "PING_INTERVAL", 0.05)
    monkeypatch.setattr(_ws, "PING_TIMEOUT", 0.05)
    monkeypatch.setattr(_ws, "CLOSE_TIMEOUT", 0.1)  # the raw client never answers the close
    # a raw client never answers the pings (a websockets client would pong)
    reader, writer = await asyncio.open_connection("127.0.0.1", env.port)
    writer.write(upgrade_request(env))
    await writer.drain()
    async with asyncio.timeout(OPEN_TIMEOUT):
        data = await reader.read()
    writer.close()
    assert b"101 Switching Protocols" in data
    assert b"\x88" in data
    assert (1011).to_bytes(2, "big") + b"keepalive timeout" in data


async def test_an_ended_session_closes_with_4001(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_ws, "PING_INTERVAL", 0.05)
    async with await env.open() as conn:
        await recv_json(conn)
        env.sessions.clear()
        assert await closed_with(conn) == (4001, "session ended")


async def test_a_live_client_stays_connected_across_keepalive_ticks(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_ws, "PING_INTERVAL", 0.05)
    monkeypatch.setattr(_ws, "PING_TIMEOUT", 0.05)
    async with await env.open() as conn:
        await recv_json(conn)
        await asyncio.sleep(0.4)
        await conn.send(json.dumps({"v": 1, "type": "nope"}))
        assert (await recv_json(conn))["code"] == "unknown_type"


async def test_sockets_are_capped_apart_from_the_request_connections(env: Env) -> None:
    conns = [await env.open() for _ in range(MAX_SOCKETS)]
    try:
        for conn in conns:
            await recv_json(conn)
        with pytest.raises((OSError, ConnectionClosed, InvalidMessage, InvalidStatus)):
            await env.open()
    finally:
        for conn in conns:
            await conn.close()


async def test_server_close_sends_1001(env: Env) -> None:
    async with await env.open() as conn:
        await recv_json(conn)
        env.server.close()
        assert await closed_with(conn) == (1001, "server shutting down")


@needs_openssl
async def test_a_socket_over_tls(tmp_path: Any, make_cert: MakeCert) -> None:
    import ssl

    from bastproxy.plugins.core.web.libs._tls import CertManager

    certfile, keyfile = make_cert("localhost")
    manager = CertManager(certfile, keyfile)
    manager.load()
    sessions = SessionStore()
    sid = sessions.create(60)
    server = WebServer()
    app = WebApp(
        PageStore(),
        sessions=sessions,
        allowed_origins=lambda: ["https://localhost"],
        proxy_version="1",
    )
    port = await server.start("127.0.0.1", 0, app, manager)
    context = ssl.create_default_context(cafile=str(certfile))
    try:
        async with connect(
            f"wss://localhost:{port}/ws",
            origin="https://localhost",  # type: ignore[arg-type]
            additional_headers={"Cookie": f"bpsession={sid}"},
            ssl=context,
            open_timeout=OPEN_TIMEOUT,
        ) as conn:
            assert (await recv_json(conn))["type"] == "hello"
    finally:
        server.close()
        await server.wait_closed()


async def test_listeners_hear_the_open_after_hello_and_the_close(env: Env) -> None:
    hub = env.server.sockets
    seen: list[str] = []

    def opened(conn: _ws.SocketConnection) -> None:
        seen.append("open")

    def closed(conn: _ws.SocketConnection) -> None:
        seen.append("close")

    hub.add_listener(opened, closed)
    async with await env.open() as conn:
        assert (await recv_json(conn))["type"] == "hello"
        assert seen == ["open"]
    await wait_for(lambda: len(seen) == 2)
    assert seen == ["open", "close"]


async def test_hello_is_queued_before_the_open_listener_runs(env: Env) -> None:
    sizes: list[int] = []
    env.server.sockets.add_listener(
        lambda conn: sizes.append(conn._queue.qsize()), lambda conn: None
    )
    async with await env.open() as conn:
        await recv_json(conn)
    assert sizes == [1]  # hello is queued and the send loop has not started


async def test_a_raising_listener_does_not_harm_the_socket(env: Env) -> None:
    def boom(conn: _ws.SocketConnection) -> None:
        raise RuntimeError

    env.server.sockets.add_listener(boom, boom)
    async with await env.open() as conn:
        assert (await recv_json(conn))["type"] == "hello"
        env.server.sockets.register("ping", lambda c, m: c.send({"v": 1, "type": "pong"}))
        await conn.send(json.dumps({"v": 1, "type": "ping"}))
        assert (await recv_json(conn))["type"] == "pong"


@pytest.mark.parametrize("view_only", [False, True])
async def test_the_socket_knows_whether_its_session_is_view_only(env: Env, view_only: bool) -> None:
    sid = env.sessions.create(3600, view_only=view_only)
    async with await env.open(sid=sid) as conn:
        await recv_json(conn)
        (server_side,) = list(env.server.sockets._connections)
        assert server_side.view_only is view_only


def _gate_drain(server_side: _ws.SocketConnection) -> asyncio.Event:
    """Make the send loop stop after its first message until the returned event is set."""
    gate = asyncio.Event()
    real = server_side.writer.drain

    async def drain() -> None:
        await gate.wait()
        await real()

    server_side.writer.drain = drain  # type: ignore[method-assign]
    return gate


async def test_send_wait_waits_for_the_queue_to_drain(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_ws, "OUTPUT_SHARE", 3)
    async with await env.open() as conn:
        await recv_json(conn)
        (server_side,) = list(env.server.sockets._connections)
        gate = _gate_drain(server_side)
        for _ in range(5):
            assert server_side.send({"v": 1, "type": "fill"})
        waiter = asyncio.create_task(server_side.send_wait({"v": 1, "type": "late"}))
        await asyncio.sleep(0.05)
        assert not waiter.done()
        gate.set()
        assert await asyncio.wait_for(waiter, OPEN_TIMEOUT) is True
        types = [(await recv_json(conn))["type"] for _ in range(6)]
        assert types == ["fill"] * 5 + ["late"]


async def test_send_wait_returns_false_for_a_closed_socket(env: Env) -> None:
    async with await env.open() as conn:
        await recv_json(conn)
        (server_side,) = list(env.server.sockets._connections)
        server_side.close(1000, "bye")
        assert await server_side.send_wait({"v": 1, "type": "x"}) is False
        await closed_with(conn)


async def test_send_wait_wakes_when_the_socket_closes_while_waiting(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_ws, "OUTPUT_SHARE", 2)
    async with await env.open() as conn:
        await recv_json(conn)
        (server_side,) = list(env.server.sockets._connections)
        _gate_drain(server_side)
        for _ in range(5):
            server_side.send({"v": 1, "type": "fill"})
        waiter = asyncio.create_task(server_side.send_wait({"v": 1, "type": "late"}))
        await asyncio.sleep(0.05)
        assert not waiter.done()
        server_side.close(1000, "bye")
        assert await asyncio.wait_for(waiter, OPEN_TIMEOUT) is False


@pytest.mark.parametrize("view_only", [True, False])
async def test_a_socket_takes_its_view_only_flag_from_the_read_before_the_handshake(
    view_only: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session is read once before the handshake is written; the socket keeps that state."""
    now = [0.0]
    sessions = SessionStore(clock=lambda: now[0])
    server = WebServer()
    origin = ""
    app = WebApp(
        PageStore(),
        sessions=sessions,
        allowed_origins=lambda: [origin + "/"],
        proxy_version="9.9.9",
    )
    port = await server.start("127.0.0.1", 0, app, None)
    origin = f"http://127.0.0.1:{port}"
    sid = sessions.create(10, view_only=view_only)
    opened: list[_ws.SocketConnection] = []
    seen = asyncio.Event()

    def on_open(connection: _ws.SocketConnection) -> None:
        opened.append(connection)
        seen.set()

    server.sockets.add_listener(on_open, lambda _connection: None)
    original = asyncio.StreamWriter.drain
    state = {"drains": 0}

    async def drain(self: asyncio.StreamWriter) -> None:
        if state["drains"] == 0:
            now[0] = 100.0  # the session's lifetime passes while the handshake drains
        state["drains"] += 1
        await original(self)

    monkeypatch.setattr(asyncio.StreamWriter, "drain", drain)
    try:
        async with await connect(
            f"ws://127.0.0.1:{port}/ws",
            origin=origin,  # type: ignore[arg-type]
            additional_headers={"Cookie": f"bpsession={sid}"},
            open_timeout=OPEN_TIMEOUT,
        ):
            async with asyncio.timeout(OPEN_TIMEOUT):
                await seen.wait()
        assert opened[0].view_only is view_only
    finally:
        server.close()
        await server.wait_closed()


# --- the close log line (#939) -------------------------------------------------------------


def close_lines(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.name == "plugins.core.web" and " (web) socket " in r.getMessage()
    ]


async def close_line(caplog: pytest.LogCaptureFixture) -> logging.LogRecord:
    await wait_for(lambda: close_lines(caplog))
    await asyncio.sleep(0.05)
    (record,) = close_lines(caplog)
    return record


async def raw_open(env: Env) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection("127.0.0.1", env.port)
    writer.write(upgrade_request(env))
    await writer.drain()
    async with asyncio.timeout(OPEN_TIMEOUT):
        await reader.readuntil(b"\r\n\r\n")
    return reader, writer


async def test_close_log_keepalive_timeout_is_a_warning(
    env: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="plugins.core.web")
    monkeypatch.setattr(_ws, "PING_INTERVAL", 0.05)
    monkeypatch.setattr(_ws, "PING_TIMEOUT", 0.05)
    monkeypatch.setattr(_ws, "CLOSE_TIMEOUT", 0.1)
    _reader, writer = await raw_open(env)
    record = await close_line(caplog)
    writer.close()
    text = record.getMessage()
    assert record.levelno == logging.WARNING
    assert "closed by the proxy" in text
    assert "code 1011 'keepalive timeout'" in text
    assert "no frame received for" in text
    assert "no close reply" in text
    assert "127.0.0.1:" in text
    assert env.sid not in caplog.text


async def test_close_log_session_ended_is_info(
    env: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="plugins.core.web")
    monkeypatch.setattr(_ws, "PING_INTERVAL", 0.05)
    async with await env.open() as conn:
        await recv_json(conn)
        env.sessions.clear()
        await closed_with(conn)
    record = await close_line(caplog)
    assert record.levelno == logging.INFO
    assert "closed by the proxy" in record.getMessage()
    assert "code 4001 'session ended'" in record.getMessage()
    assert "no close reply" not in record.getMessage()
    assert env.sid not in caplog.text


async def test_close_log_send_queue_full_is_a_warning(
    env: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="plugins.core.web")
    monkeypatch.setattr(_ws, "SEND_QUEUE_LIMIT", 2)
    async with await env.open() as conn:
        await recv_json(conn)
        (server_side,) = list(env.server.sockets._connections)
        for _ in range(10):
            server_side.send({"v": 1, "type": "x"})
        await closed_with(conn)
    record = await close_line(caplog)
    assert record.levelno == logging.WARNING
    assert "code 1008 'send queue full'" in record.getMessage()


@pytest.mark.parametrize(
    ("code", "reason"), [(1008, "output queue full"), (1011, "could not register")]
)
async def test_close_log_proxy_side_closes_are_warnings(
    env: Env, caplog: pytest.LogCaptureFixture, code: int, reason: str
) -> None:
    caplog.set_level(logging.INFO, logger="plugins.core.web")
    async with await env.open() as conn:
        await recv_json(conn)
        (server_side,) = list(env.server.sockets._connections)
        server_side.close(code, reason)
        await closed_with(conn)
    record = await close_line(caplog)
    assert record.levelno == logging.WARNING
    assert f"code {code} {reason!r}" in record.getMessage()


async def test_close_log_binary_frame_1003(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="plugins.core.web")
    async with await env.open() as conn:
        await recv_json(conn)
        await conn.send(b"\x00")
        await closed_with(conn)
    record = await close_line(caplog)
    assert record.levelno == logging.WARNING
    assert "code 1003" in record.getMessage()


async def test_close_log_non_utf8_text_1007(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="plugins.core.web")
    reader, writer = await raw_open(env)
    writer.write(b"\x81\x81\x00\x00\x00\x00\xff")
    await writer.drain()
    record = await close_line(caplog)
    writer.close()
    assert record.levelno == logging.WARNING
    assert "code 1007" in record.getMessage()
    del reader


async def test_close_log_oversized_message_1009(
    env: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="plugins.core.web")
    monkeypatch.setattr(_ws, "MAX_MESSAGE", 100)
    async with await env.open() as conn:
        await recv_json(conn)
        await conn.send("x" * 500)
        await closed_with(conn)
    record = await close_line(caplog)
    assert record.levelno == logging.WARNING
    assert "code 1009" in record.getMessage()


async def test_close_log_shutdown_is_info(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="plugins.core.web")
    async with await env.open() as conn:
        await recv_json(conn)
        env.server.sockets.close_all(1001, "server shutting down")
        await closed_with(conn)
    record = await close_line(caplog)
    assert record.levelno == logging.INFO
    assert "closed by the proxy" in record.getMessage()
    assert "code 1001 'server shutting down'" in record.getMessage()


async def test_close_log_browser_close_is_info(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="plugins.core.web")
    conn = await env.open()
    await recv_json(conn)
    await conn.close(1000, "made-up reason")
    record = await close_line(caplog)
    assert record.levelno == logging.INFO
    assert "closed by the browser" in record.getMessage()
    assert "code 1000 'made-up reason'" in record.getMessage()
    assert " open " in record.getMessage()
    assert env.sid not in caplog.text


async def test_close_log_drop_without_close_frame(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="plugins.core.web")
    _reader, writer = await raw_open(env)
    await wait_for(lambda: env.server.sockets.count() == 1)
    writer.transport.abort()
    record = await close_line(caplog)
    assert record.levelno == logging.INFO
    assert "dropped without a close frame (1006)" in record.getMessage()


async def test_close_log_names_the_client_id_when_set(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="plugins.core.web")
    async with await env.open() as conn:
        await recv_json(conn)
        (server_side,) = list(env.server.sockets._connections)
        server_side.client_id = "abc123"
        connection_id = server_side.id
        await conn.close()
    text = (await close_line(caplog)).getMessage()
    assert text.startswith("Client abc123 (web) socket")
    assert connection_id not in text


async def test_close_log_falls_back_to_the_connection_id(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="plugins.core.web")
    async with await env.open() as conn:
        hello = await recv_json(conn)
        await conn.close()
    text = (await close_line(caplog)).getMessage()
    assert text.startswith(f"Client {hello['connection']} (web) socket")


async def test_resume_query_reaches_the_connection(env: Env) -> None:
    seen: list[str | None] = []
    env.server.sockets.add_listener(lambda conn: seen.append(conn.resume), lambda conn: None)
    async with await env.open(path=f"/ws?resume={'a' * 32}") as conn:
        await recv_json(conn)
    async with await env.open() as conn:
        await recv_json(conn)
    assert seen == ["a" * 32, None]
