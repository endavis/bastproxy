"""Tests for ClientConnection login, writing, registration and cleanup (#310)."""

import asyncio
import logging
from collections.abc import Callable
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from telnetlib3.telopt import ECHO, GA, IAC, WILL, WONT

from bastproxy.libs.net import client as client_mod
from bastproxy.libs.net.client import (
    ClientConnection,
    client_telnet_handler,
    register_client,
    unregister_client,
)
from bastproxy.libs.net.server import create_server
from bastproxy.libs.records import NetworkDataLine
from bastproxy.libs.records.enums import LineType

TIMEOUT = 5


async def until(cond: Callable[[], bool]) -> None:
    """Wait for ``cond`` to hold, failing the test after TIMEOUT seconds."""
    for _ in range(int(TIMEOUT / 0.01)):
        if cond():
            return
        await asyncio.sleep(0.01)
    pytest.fail("condition not reached in time")


class FakeApi:
    """Records calls to API functions and returns canned values."""

    def __init__(self, values: dict[str, Any] | None = None) -> None:
        self.values = values or {}
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def __call__(self, name: str) -> Callable[..., Any]:
        def func(*args: Any, **_kwargs: Any) -> Any:
            self.calls.append((name, args))
            return self.values.get(name)

        return func

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


@pytest.fixture
def fake_api(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    api = FakeApi(
        {
            "plugins.core.proxy:ssc.proxypw.get": "secret",
            "plugins.core.proxy:ssc.proxypwview.get": "viewpw",
            "plugins.core.clients:client.is.banned": False,
            "plugins.core.commands:command.format": "#bp.core.proxy.proxypw",
        }
    )
    monkeypatch.setattr(client_mod, "API", lambda owner_id: api)
    return api


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Capture the text of everything sent through SendDataDirectlyToClient."""
    out: list[list[str]] = []

    class _Send:
        def __init__(self, data: Any, clients: list[str] | None = None) -> None:
            out.append([str(line.line) for line in data])

        def __call__(self) -> None:
            return None

    monkeypatch.setattr(client_mod, "SendDataDirectlyToClient", _Send)
    return out


def _writer() -> MagicMock:
    writer = MagicMock()
    writer.protocol = None
    writer.connection_closed = False
    writer.drain = AsyncMock()
    writer.get_extra_info.return_value = ("127.0.0.1", 5555)
    return writer


def _conn(addr: str = "127.0.0.1") -> tuple[ClientConnection, MagicMock]:
    writer = _writer()
    return ClientConnection(addr, "5555", "telnet", MagicMock(), writer), writer


SETUP_MESSAGE = (
    "This proxy has no password set. Set it with #bp.core.proxy.proxypw "
    "from the machine the proxy runs on."
)
REMOTE = "203.0.113.7"


def _use_passwords(fake_api: FakeApi, full: str, view: str) -> None:
    fake_api.values["plugins.core.proxy:ssc.proxypw.get"] = full
    fake_api.values["plugins.core.proxy:ssc.proxypwview.get"] = view


@pytest.mark.parametrize("addr", ["127.0.0.1", "::1"])
def test_default_password_logs_in_from_loopback(
    fake_api: FakeApi, sent: list[list[str]], addr: str
) -> None:
    _use_passwords(fake_api, "defaultpass", "defaultviewpass")
    conn, _ = _conn(addr)
    conn.process_data_from_not_logged_in_client("defaultpass\r\n")
    assert sent == [["You are now logged in."]]
    assert "plugins.core.clients:client.logged.in.set" in fake_api.names()


def test_default_password_from_remote_gets_setup_message(
    fake_api: FakeApi, sent: list[list[str]]
) -> None:
    _use_passwords(fake_api, "defaultpass", "defaultviewpass")
    conn, _ = _conn(REMOTE)
    conn.process_data_from_not_logged_in_client("defaultpass\r\n")
    assert sent == [[SETUP_MESSAGE]]
    assert "plugins.core.clients:client.logged.in.set" not in fake_api.names()
    assert conn.login_attempts == 1


@pytest.mark.parametrize("addr", ["127.0.0.1", REMOTE])
def test_default_view_password_is_refused(
    fake_api: FakeApi, sent: list[list[str]], addr: str
) -> None:
    _use_passwords(fake_api, "secret", "defaultviewpass")
    conn, _ = _conn(addr)
    conn.process_data_from_not_logged_in_client("defaultviewpass\r\n")
    assert sent == [["Invalid password. Please try again."]]
    assert "plugins.core.clients:client.logged.in.set.view.only" not in fake_api.names()


@pytest.mark.parametrize("line", ["\r\n", "   \r\n"])
def test_empty_stored_passwords_refuse_blank_lines(
    fake_api: FakeApi, sent: list[list[str]], line: str
) -> None:
    _use_passwords(fake_api, "", "")
    conn, _ = _conn()
    conn.process_data_from_not_logged_in_client(line)
    assert sent == [["Invalid password. Please try again."]]
    assert not any(n.startswith("plugins.core.clients:client.logged") for n in fake_api.names())


def test_set_password_is_accepted_from_remote(fake_api: FakeApi, sent: list[list[str]]) -> None:
    conn, _ = _conn(REMOTE)
    conn.process_data_from_not_logged_in_client("secret\r\n")
    assert sent == [["You are now logged in."]]


def test_wrong_password_from_remote_with_set_password(
    fake_api: FakeApi, sent: list[list[str]]
) -> None:
    conn, _ = _conn(REMOTE)
    conn.process_data_from_not_logged_in_client("nope\r\n")
    assert sent == [["Invalid password. Please try again."]]


@pytest.mark.parametrize(
    ("peer", "password", "expected"),
    [
        ("127.0.0.1", "defaultpass", "You are now logged in."),
        (REMOTE, "defaultpass", SETUP_MESSAGE),
        ("127.0.0.1", "defaultviewpass", "Invalid password. Please try again."),
    ],
)
async def test_listener_applies_the_shared_password_rules(
    fake_api: FakeApi,
    sent: list[list[str]],
    peer: str,
    password: str,
    expected: str,
) -> None:
    """A real listener applies the loopback rule to the peer address of the socket."""
    _use_passwords(fake_api, "defaultpass", "defaultviewpass")

    class _PeerWriter:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def get_extra_info(self, name: str, default: Any = None) -> Any:
            if name == "peername":
                return (peer, 40000)
            return self._inner.get_extra_info(name, default)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

    async def shell(reader: Any, writer: Any) -> None:
        await client_telnet_handler(reader, cast(Any, _PeerWriter(writer)))

    srv = await create_server(
        host="127.0.0.1",
        port=0,
        shell=shell,
        encoding="utf8",
        compression=False,
        force_binary=True,
        encoding_errors="replace",
        connect_maxwait=0.2,
    )
    port = srv.sockets[0].getsockname()[1]
    _, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        await until(lambda: bool(sent))
        writer.write(f"{password}\r\n".encode())
        await writer.drain()
        await until(lambda: [expected] in sent)
        logged_in = "plugins.core.clients:client.logged.in.set" in fake_api.names()
        assert logged_in is (expected == "You are now logged in.")
    finally:
        writer.close()
        srv.close()
        await srv.wait_closed()


def test_login_with_main_password(fake_api: FakeApi, sent: list[list[str]]) -> None:
    conn, writer = _conn()
    conn.process_data_from_not_logged_in_client("secret\r\n")
    assert writer.iac.call_args_list == [((WONT, ECHO),)]
    assert sent == [["You are now logged in."]]
    assert "plugins.core.clients:client.logged.in.set" in fake_api.names()


def test_login_with_view_only_password(fake_api: FakeApi, sent: list[list[str]]) -> None:
    conn, writer = _conn()
    conn.process_data_from_not_logged_in_client("viewpw\r\n")
    assert writer.iac.call_args_list == [((WONT, ECHO),)]
    assert sent == [["You are now logged in as view only user."]]
    assert fake_api.names()[-1] == "plugins.core.clients:client.logged.in.set.view.only"


def test_wrong_password_counts_attempts_then_bans(fake_api: FakeApi, sent: list[list[str]]) -> None:
    conn, writer = _conn()
    conn.login_attempts = 1
    conn.process_data_from_not_logged_in_client("nope")
    conn.process_data_from_not_logged_in_client("nope")
    assert conn.login_attempts == 3
    assert sent == [["Invalid password. Please try again."]] * 2
    assert "plugins.core.clients:client.banned.add" not in fake_api.names()

    conn.process_data_from_not_logged_in_client("nope")
    assert sent[-1] == ["Too many login attempts. Goodbye."]
    assert fake_api.calls[-1] == ("plugins.core.clients:client.banned.add", (conn.uuid,))
    writer.iac.assert_not_called()


def test_view_only_client_cannot_enter_commands(fake_api: FakeApi, sent: list[list[str]]) -> None:
    conn, _ = _conn()
    conn.process_data_from_view_only_client("look\r\n")
    assert sent == [["As a view only user, you cannot enter commands"]]


async def test_client_write_io_prompt_and_telnet_command(fake_api: FakeApi) -> None:
    conn, writer = _conn()
    writer.send_ga.return_value = True
    io_line = NetworkDataLine("hello\r\n")
    empty = NetworkDataLine("")
    prompt = NetworkDataLine("prompt> ")
    prompt.is_prompt = True
    cmd = NetworkDataLine(IAC + GA, line_type=LineType.COMMAND_TELNET)
    for line in (io_line, empty, prompt, cmd):
        conn.send_queue.put_nowait(line)

    task = asyncio.create_task(conn.client_write())
    try:
        await until(lambda: cmd.was_sent)
    finally:
        conn.connected = False
        task.cancel()

    assert [c.args for c in writer.write.call_args_list] == [("hello\r\n",), ("prompt> ",)]
    writer.send_iac.assert_called_once_with(IAC + GA)
    writer.send_ga.assert_called_once_with()
    assert io_line.was_sent
    assert not empty.was_sent
    assert prompt.was_sent


async def test_client_write_stops_when_disconnected(fake_api: FakeApi) -> None:
    conn, _ = _conn()
    conn.connected = False
    await asyncio.wait_for(conn.client_write(), TIMEOUT)


async def test_send_to_queues_only_network_data_lines(
    fake_api: FakeApi, caplog: pytest.LogCaptureFixture
) -> None:
    conn, _ = _conn()
    good = NetworkDataLine("x")
    conn.send_to(good)
    conn.send_to("not a line")
    await asyncio.sleep(0)
    assert conn.send_queue.qsize() == 1
    assert conn.send_queue.get_nowait() is good

    conn.connected = False
    conn.send_to(good)
    await asyncio.sleep(0)
    assert conn.send_queue.empty()


async def test_register_client_success_and_banned(fake_api: FakeApi) -> None:
    conn, writer = _conn()
    assert await register_client(conn) is True
    assert fake_api.calls[-1] == ("plugins.core.clients:client.add", (conn,))
    assert conn.connected

    fake_api.values["plugins.core.clients:client.is.banned"] = True
    assert await register_client(conn) is False
    assert conn.connected is False
    writer.write.assert_called_with("You are banned from this proxy. Goodbye.\r\n")


async def test_unregister_client_marks_disconnected_and_removes(fake_api: FakeApi) -> None:
    conn, _ = _conn()
    await unregister_client(conn)
    assert conn.connected is False
    assert fake_api.calls[-1] == ("plugins.core.clients:client.remove", (conn,))
    # a second call on an already disconnected client still removes it
    await unregister_client(conn)
    assert fake_api.names().count("plugins.core.clients:client.remove") == 2


async def test_client_telnet_handler_full_lifecycle(
    fake_api: FakeApi, sent: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real client connects, logs in, receives data and disconnects."""
    connections: list[ClientConnection] = []
    base = FakeApi.__call__

    def tracking(self: FakeApi, name: str) -> Callable[..., Any]:
        func = base(self, name)
        if name == "plugins.core.clients:client.add":

            def add(conn: ClientConnection) -> None:
                connections.append(conn)
                func(conn)

            return add
        return func

    monkeypatch.setattr(FakeApi, "__call__", tracking)
    done = asyncio.Event()
    real_handler = client_telnet_handler

    async def shell(reader: Any, writer: Any) -> None:
        try:
            await real_handler(reader, writer)
        finally:
            done.set()

    srv = await create_server(
        host="127.0.0.1",
        port=0,
        shell=shell,
        encoding="utf8",
        compression=False,
        force_binary=True,
        encoding_errors="replace",
        connect_maxwait=0.2,
    )
    port = srv.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        wait_for = until

        await wait_for(lambda: bool(connections) and bool(sent))
        assert sent[0] == ["Welcome to Bastproxy.", "Please enter your password."]
        conn = connections[0]
        assert conn.login_attempts == 1

        writer.write(b"secret\r\n")
        await writer.drain()
        await wait_for(lambda: "plugins.core.clients:client.logged.in.set" in fake_api.names())

        # logged in: a normal line is handed to ProcessDataToMud, a view-only one is refused
        conn.view_only = True
        conn.state["logged in"] = True
        writer.write(b"look\r\n")
        await writer.drain()
        await wait_for(lambda: ["As a view only user, you cannot enter commands"] in sent)

        # data and a telnet command queued for the client reach the wire
        conn.send_to(NetworkDataLine("hello client\r\n"))
        conn.send_to(NetworkDataLine(IAC + b"\xf1", line_type=LineType.COMMAND_TELNET))
        buf = b""
        async with asyncio.timeout(TIMEOUT):
            while b"hello client" not in buf or (IAC + b"\xf1") not in buf:
                chunk = await reader.read(4096)
                assert chunk, f"hello client and IAC GA not seen before EOF; got: {buf!r}"
                buf += chunk
        assert IAC + WILL + ECHO in buf

        # the client hangs up: handler unregisters and the writer is closed
        writer.close()
        # the handler ends with a fixed one second sleep after it has unregistered, so wait for
        # the unregistration itself
        await wait_for(lambda: fake_api.calls[-1][0] == "plugins.core.clients:client.remove")
        assert conn.connected is False
        assert fake_api.calls[-1][0] == "plugins.core.clients:client.remove"
    finally:
        writer.close()
        srv.close()
        await srv.wait_closed()


async def test_raw_client_gets_login_prompt_after_maxwait(
    fake_api: FakeApi, sent: list[list[str]]
) -> None:
    """A raw TCP client that never negotiates still gets the login prompt (#1005)."""
    srv = await create_server(
        host="127.0.0.1",
        port=0,
        shell=client_telnet_handler,
        encoding="utf8",
        compression=True,
        force_binary=True,
        encoding_errors="replace",
        connect_maxwait=0.5,
    )
    port = srv.sockets[0].getsockname()[1]
    loop = asyncio.get_running_loop()
    start = loop.time()
    _reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        await until(lambda: bool(sent))
        assert loop.time() - start < 2.0
        assert sent[0] == ["Welcome to Bastproxy.", "Please enter your password."]
    finally:
        writer.close()
        srv.close()
        await srv.wait_closed()


async def test_client_telnet_handler_banned_client_is_closed(
    fake_api: FakeApi, sent: list[list[str]]
) -> None:
    fake_api.values["plugins.core.clients:client.is.banned"] = True
    done = asyncio.Event()

    async def shell(reader: Any, writer: Any) -> None:
        try:
            await client_telnet_handler(reader, writer)
        finally:
            done.set()

    srv = await create_server(
        host="127.0.0.1",
        port=0,
        shell=shell,
        encoding="utf8",
        compression=False,
        force_binary=True,
        connect_maxwait=0.2,
    )
    port = srv.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        data = b""
        async with asyncio.timeout(TIMEOUT):
            while b"banned" not in data:
                chunk = await reader.read(4096)
                assert chunk, f"'banned' not seen before EOF; got: {data!r}"
                data += chunk
        # the handler closes the link right after refusing the client, then sleeps one second
        async with asyncio.timeout(TIMEOUT):
            while await reader.read(4096):
                pass
        assert "plugins.core.clients:client.add" not in fake_api.names()
        assert sent == []
    finally:
        writer.close()
        srv.close()
        await srv.wait_closed()


async def _read_lines(conn: ClientConnection, lines: list[str]) -> None:
    conn.reader.readline = AsyncMock(side_effect=[*lines, ""])  # type: ignore[method-assign]
    await conn.client_read()


async def test_client_read_logs_placeholder_before_login(
    fake_api: FakeApi, sent: list[list[str]], caplog: pytest.LogCaptureFixture
) -> None:
    conn, _ = _conn()
    caplog.set_level(logging.DEBUG)
    await _read_lines(conn, ["abc123xyz\r\n"])
    messages = [r.getMessage() for r in caplog.records]
    assert all("abc123xyz" not in m for m in messages)
    assert any("<input before login, 11 chars>" in m for m in messages)
    assert f"data.client.{conn.uuid}" in {r.name for r in caplog.records}


async def test_client_read_logs_line_after_login(
    fake_api: FakeApi, sent: list[list[str]], caplog: pytest.LogCaptureFixture
) -> None:
    conn, _ = _conn()
    conn.state["logged in"] = True
    conn.view_only = True
    caplog.set_level(logging.DEBUG)
    await _read_lines(conn, ["look\r\n"])
    data = [r.getMessage() for r in caplog.records if r.name == f"data.client.{conn.uuid}"]
    assert any("look" in m for m in data)
    assert all("input before login" not in r.getMessage() for r in caplog.records)


class _EchoMud:
    """Stand-in for the MUD connection with a switchable echo state."""

    def __init__(self, echo_off: bool) -> None:
        self.echo_off = echo_off


async def _logged_in_read(
    fake_api: FakeApi,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    echo_off: bool,
) -> tuple[ClientConnection, list[NetworkDataLine]]:
    fake_api.values["plugins.core.proxy:mud.connection.get"] = _EchoMud(echo_off)
    taken: list[NetworkDataLine] = []

    def fake_process(data: Any, **_kwargs: Any) -> Callable[[], None]:
        taken.extend(data)
        # what the event and record logging prints for the line
        logging.getLogger("event.test").debug("event data %s", {"line": data[0]})
        return lambda: None

    monkeypatch.setattr(client_mod, "ProcessDataToMud", fake_process)
    conn, _ = _conn()
    conn.state["logged in"] = True
    caplog.set_level(logging.DEBUG)
    await _read_lines(conn, ["typed line\r\n"])
    return conn, taken


async def test_client_read_masks_logged_in_line_while_mud_echo_off(
    fake_api: FakeApi,
    sent: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    conn, taken = await _logged_in_read(fake_api, monkeypatch, caplog, echo_off=True)
    assert all("typed line" not in r.getMessage() for r in caplog.records)
    assert all("typed line" not in str(r.args) for r in caplog.records)
    data = [r.getMessage() for r in caplog.records if r.name == f"data.client.{conn.uuid}"]
    assert any("<input while echo is off, 10 chars>" in m for m in data)
    # the data sent on is unchanged
    assert [line.line for line in taken] == ["typed line"]


async def test_client_read_logs_logged_in_line_while_mud_echo_on(
    fake_api: FakeApi,
    sent: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    conn, _ = await _logged_in_read(fake_api, monkeypatch, caplog, echo_off=False)
    data = [r.getMessage() for r in caplog.records if r.name == f"data.client.{conn.uuid}"]
    assert any("typed line" in m for m in data)
    assert any("typed line" in r.getMessage() for r in caplog.records if r.name == "event.test")
    assert all("echo is off" not in r.getMessage() for r in caplog.records)


def test_listener_port_comes_from_the_writer_sockname() -> None:
    writer = _writer()
    writer.get_extra_info.return_value = ("127.0.0.1", 9999)
    conn = ClientConnection("127.0.0.1", "5555", "telnet", MagicMock(), writer)
    assert conn.listener_port == 9999


def test_listener_port_is_none_without_a_sockname() -> None:
    writer = _writer()
    writer.get_extra_info.return_value = None
    conn = ClientConnection("127.0.0.1", "5555", "telnet", MagicMock(), writer)
    assert conn.listener_port is None


def test_client_open_is_logged(fake_api: FakeApi) -> None:
    seen: list[str] = []

    class _Handler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record.getMessage())

    writer = _writer()
    writer.link_id = "openlink1"
    target = logging.getLogger("data.client.openlink1")
    handler = _Handler()
    target.addHandler(handler)
    target.setLevel(logging.INFO)
    try:
        ClientConnection("127.0.0.1", "5555", "telnet", MagicMock(), writer)
    finally:
        target.removeHandler(handler)
    assert seen == [f"{'client_open':<12} : telnet 127.0.0.1:5555"]


async def test_client_read_masks_the_value_of_a_secret_setting(
    fake_api: FakeApi,
    sent: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from bastproxy.libs.logger import register_secret_setting

    register_secret_setting("clienttoken")
    fake_api.values["plugins.core.proxy:mud.connection.get"] = _EchoMud(False)
    monkeypatch.setattr(client_mod, "ProcessDataToMud", lambda *_a, **_k: lambda: None)
    conn, _ = _conn()
    conn.state["logged in"] = True
    caplog.set_level(logging.DEBUG)
    await _read_lines(conn, ["#bp.client.ntfy.set clienttoken tk_CLIENT_do_not_log\r\n"])
    assert all("tk_CLIENT_do_not_log" not in r.getMessage() for r in caplog.records)
    data = [r.getMessage() for r in caplog.records if r.name == f"data.client.{conn.uuid}"]
    assert any("clienttoken ********" in m for m in data)
