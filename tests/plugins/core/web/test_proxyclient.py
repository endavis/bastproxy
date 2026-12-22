"""A client socket as a proxy client: output as spans, input to the MUD (#844)."""

import asyncio
import contextlib
import json
import logging
import types
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from bastproxy.libs.api import API
from bastproxy.libs.net.naws import WINDOW_SIZE
from bastproxy.libs.records import (
    LineType,
    NetworkData,
    NetworkDataLine,
    Originated,
    ProcessDataToClient,
    SendDataDirectlyToClient,
)
from bastproxy.plugins.core.clients.plugin._clients import ClientPlugin
from bastproxy.plugins.core.colors.plugin._colors import ColorsPlugin
from bastproxy.plugins.core.web.libs._proxyclient import (
    OUTPUT_QUEUE_LIMIT,
    OutputBuffer,
    SocketClient,
    SocketClients,
    output_payload,
    replay_messages,
)
from bastproxy.plugins.core.web.libs._ws import CLOSE_POLICY, MAX_MESSAGE, SocketHub


class FakeWriter:
    def __init__(self, peer: tuple[str, int] | None = ("10.1.2.3", 5555)) -> None:
        self.peer = peer

    def get_extra_info(self, name: str) -> Any:
        return self.peer if name == "peername" else None


class FakeSocket:
    """Stands in for SocketConnection: records what is sent to it."""

    def __init__(self, view_only: bool = False, peer: tuple[str, int] | None = ("1.2.3.4", 99)):
        self.view_only = view_only
        self.writer = FakeWriter(peer)
        self.peer = peer
        self.sent: list[dict[str, Any]] = []
        self.waited: list[dict[str, Any]] = []
        self.closed: list[tuple[int, str]] = []
        self.open = True

    def __hash__(self) -> int:
        return id(self)

    def send(self, message: dict[str, Any]) -> bool:
        self.sent.append(message)
        return True

    async def send_wait(self, message: dict[str, Any]) -> bool:
        if not self.open:
            return False
        self.waited.append(message)
        return True

    def close(self, code: int, reason: str) -> None:
        self.closed.append((code, reason))


class TelnetStandIn:
    """A telnet-like client: records the lines it is sent."""

    conn_type = "telnet"
    addr = "9.9.9.9"
    port = "23"
    view_only = False
    term_type = "xterm"
    connected_length = "1m"
    idle = "1s"
    lines_sent = 0
    lines_received = 0
    bytes_sent = 0
    bytes_received = 0

    def __init__(self, uuid: str = "telnet1") -> None:
        self.uuid = uuid
        self.connected = True
        self.state = {"logged in": False}
        self.lines: list[NetworkDataLine] = []

    def send_to(self, line: NetworkDataLine) -> None:
        self.lines.append(line)

    def telnet_options(self) -> tuple[list[str], list[str]]:
        return [], []


class Env:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.sent_to_mud: list[NetworkDataLine] = []
        self.echo_off = False
        self.secret_check_fails = False
        self.secret_text = ""  # the text the stand-in offset API reports as secret
        self.stub = types.SimpleNamespace(
            clients={}, plugin_id="plugins.core.clients", api=self._plugin_api
        )

    def _plugin_api(self, name: str) -> Callable[..., Any]:
        assert name == "plugins.core.events:event.raise"
        return self.event_raise

    def event_raise(self, name: str, **kwargs: Any) -> None:
        self.events.append((name, kwargs))
        if name.endswith("to_mud_data_modify"):
            self.sent_to_mud.extend(kwargs.get("data_list", []))

    def secret_offset(self, line: str, declared_only: bool = False) -> int | None:
        """Report where ``secret_text`` starts in the line, as the commands plugin would."""
        if self.secret_check_fails:
            raise RuntimeError(line)
        if not self.secret_text:
            return None
        found = line.find(self.secret_text)
        return found if found >= 0 else None

    @property
    def clients(self) -> dict[str, Any]:
        return dict(self.stub.clients)


@pytest.fixture
def env() -> Iterator[Env]:
    holder = Env()
    stub = holder.stub
    colors = types.SimpleNamespace()

    def bind(method: Callable[..., Any]) -> Callable[..., Any]:
        return lambda *a, **k: method(stub, *a, **k)

    mud = types.SimpleNamespace(echo_off=False, send_to=lambda line: None)

    def mud_get() -> Any:
        mud.echo_off = holder.echo_off
        return mud

    stand_ins: dict[str, Callable[..., Any]] = {
        "plugins.core.events:event.raise": holder.event_raise,
        "plugins.core.clients:client.add": bind(ClientPlugin._api_client_add),
        "plugins.core.clients:client.remove": bind(ClientPlugin._api_client_remove),
        "plugins.core.clients:client.send": bind(ClientPlugin._api_client_send),
        "plugins.core.clients:client.list": bind(ClientPlugin._api_client_list),
        "plugins.core.clients:client.is.logged.in": bind(ClientPlugin._api_client_is_logged_in),
        "plugins.core.clients:client.is.view.client": bind(ClientPlugin._api_is_client_view_client),
        "plugins.core.clients:client.logged.in.set": bind(ClientPlugin._api_client_logged_in_set),
        "plugins.core.clients:client.logged.in.set.view.only": bind(
            ClientPlugin._api_client_logged_in_set_view_only
        ),
        "plugins.core.clients:client.width.get": bind(ClientPlugin._api_client_width_get),
        "plugins.core.colors:ansicode.to.spans": lambda text: ColorsPlugin._api_ansicode_to_spans(
            colors, text
        ),
        "plugins.core.utils:timedelta.to.string": lambda a, b: "1s",
        "plugins.core.proxy:mud.connection.get": mud_get,
        "plugins.core.commands:command.prefix.get": lambda: "#bp",
        "plugins.core.commands:command.secret.offset.get": lambda line, declared_only=False: (
            holder.secret_offset(line, declared_only)
        ),
    }
    saved = {name: API._class_api.get(name) for name in stand_ins}
    api = API("test844")
    for full_name, func in stand_ins.items():
        top, name = full_name.split(":")
        api.add(top, name, func, force=True, description="stand-in")
    WINDOW_SIZE.reset()
    try:
        yield holder
    finally:
        WINDOW_SIZE.reset()
        for full_name, item in saved.items():
            if item is None:
                API._class_api.pop(full_name, None)
            else:
                API._class_api[full_name] = item


def _open(env: Env, *, view_only: bool = False) -> tuple[SocketClients, FakeSocket, SocketClient]:
    hub = SocketHub()
    sockets = SocketClients(hub)
    sock = FakeSocket(view_only=view_only)
    sockets.opened(sock)  # type: ignore[arg-type]
    client = sockets.client_for(sock)  # type: ignore[arg-type]
    assert client is not None
    return sockets, sock, client


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


def _line(text: str, **fields: Any) -> NetworkDataLine:
    line = NetworkDataLine(text, originated=Originated.MUD)
    for name, value in fields.items():
        setattr(line, name, value)
    return line


async def test_registration_logged_in_full(env: Env) -> None:
    sockets, _sock, client = _open(env)
    assert client.conn_type == "websocket"
    assert client.term_type == "websocket"
    assert (client.addr, client.port) == ("1.2.3.4", "99")
    assert env.clients[client.uuid] is client
    assert client.state["logged in"] is True
    assert client.view_only is False
    assert client.uuid in WINDOW_SIZE._clients
    sockets.close()


async def test_registration_sets_the_socket_client_id(env: Env) -> None:
    _sockets, sock, client = _open(env)
    assert sock.client_id == client.uuid  # type: ignore[attr-defined]


async def test_failed_registration_still_sets_the_client_id(env: Env) -> None:
    def boom(_client: Any) -> None:
        raise RuntimeError("no clients plugin")

    API("test939").add("plugins.core.clients", "client.add", boom, force=True, description="x")
    sockets = SocketClients(SocketHub())
    sock = FakeSocket()
    sockets.opened(sock)  # type: ignore[arg-type]
    assert isinstance(sock.client_id, str)  # type: ignore[attr-defined]
    assert sock.closed == [(1011, "could not register")]
    sockets.close()


async def test_registration_view_only_and_no_peer(env: Env) -> None:
    hub = SocketHub()
    sockets = SocketClients(hub)
    sock = FakeSocket(view_only=True, peer=None)
    sockets.opened(sock)  # type: ignore[arg-type]
    client = sockets.client_for(sock)  # type: ignore[arg-type]
    assert client is not None
    assert (client.addr, client.port) == ("-", "-")
    assert client.state["logged in"] is True
    assert client.view_only is True
    assert client.uuid not in WINDOW_SIZE._clients
    sockets.close()


async def test_closed_removes_the_client_and_stops_the_writer(env: Env) -> None:
    sockets, sock, client = _open(env)
    task = client.task
    assert task is not None
    sockets.closed(sock)  # type: ignore[arg-type]
    await _settle()
    assert env.clients == {}
    assert client.connected is False
    assert task.cancelled()
    assert sockets.client_for(sock) is None  # type: ignore[arg-type]
    assert client.uuid not in WINDOW_SIZE._clients


async def test_close_drops_all_and_unregisters(env: Env) -> None:
    hub = SocketHub()
    sockets = SocketClients(hub)
    first, second = FakeSocket(), FakeSocket()
    sockets.opened(first)  # type: ignore[arg-type]
    sockets.opened(second)  # type: ignore[arg-type]
    assert len(env.clients) == 2
    sockets.close()
    assert env.clients == {}
    assert "input" not in hub.handlers
    assert "cols" not in hub.handlers
    assert hub._listeners == []


async def test_registration_failure_closes_the_socket(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_client: Any) -> None:
        raise RuntimeError("no clients plugin")

    API("test844").add("plugins.core.clients", "client.add", boom, force=True, description="x")
    hub = SocketHub()
    sockets = SocketClients(hub)
    sock = FakeSocket()
    sockets.opened(sock)  # type: ignore[arg-type]
    assert sock.closed and sock.closed[0][0] == 1011
    assert sockets.client_for(sock) is None  # type: ignore[arg-type]
    sockets.close()


async def test_output_matches_telnet(env: Env) -> None:
    sockets, sock, client = _open(env)
    telnet = TelnetStandIn()
    env.stub.clients[telnet.uuid] = telnet
    telnet.state["logged in"] = True
    prompt = _line("hp> ", is_prompt=True)
    gagged = _line("secret", send=False)
    command = NetworkDataLine(b"\xff\xfb\x01", line_type=LineType.COMMAND_TELNET)
    lines = [
        _line("a MUD line"),
        _line("\x1b[31mred\x1b[0m text"),
        command,
        prompt,
        gagged,
    ]
    ProcessDataToClient(NetworkData(lines))()
    await _settle()
    telnet_io = [line for line in telnet.lines if line.is_io]
    assert [str(line.line).rstrip("\r\n") for line in telnet_io] == [
        "a MUD line",
        "\x1b[31mred\x1b[0m text",
        "hp> ",
    ]
    assert len(sock.waited) == len(telnet_io)
    colors = types.SimpleNamespace()
    for message, line in zip(sock.waited, telnet_io, strict=True):
        assert message["type"] == "output"
        assert message["v"] == 1
        assert message["spans"] == ColorsPlugin._api_ansicode_to_spans(
            colors, str(line.line).rstrip("\r\n")
        )
        assert message["record"] == line.uuid
        assert message["prompt"] is bool(line.is_prompt)
    assert [m["prompt"] for m in sock.waited] == [False, False, True]
    assert client.lines_sent == 3
    assert all(line.was_sent for line in telnet_io)
    sockets.close()


async def test_view_only_skips_internal_lines(env: Env) -> None:
    sockets, sock, _client = _open(env, view_only=True)
    internal = NetworkDataLine("from a command", preamble=False)
    SendDataDirectlyToClient(NetworkData([internal]))()
    ProcessDataToClient(NetworkData([_line("from the mud")]))()
    await _settle()
    assert [m["spans"][0]["text"] for m in sock.waited] == ["from the mud"]
    sockets.close()


async def test_targeting(env: Env) -> None:
    sockets, sock, client = _open(env)
    other = TelnetStandIn()
    other.state["logged in"] = True
    env.stub.clients[other.uuid] = other
    ProcessDataToClient(NetworkData([_line("only socket")]), clients=[client.uuid])()
    ProcessDataToClient(NetworkData([_line("not socket")]), exclude_clients=[client.uuid])()
    await _settle()
    assert [m["spans"][0]["text"] for m in sock.waited] == ["only socket"]
    assert [str(line.line).rstrip("\r\n") for line in other.lines] == ["not socket"]
    sockets.close()


async def test_output_queue_overflow_closes_the_socket(env: Env) -> None:
    sockets, sock, client = _open(env)
    assert client.task is not None
    client.task.cancel()
    await _settle()
    for index in range(OUTPUT_QUEUE_LIMIT):
        client.send_to(_line(f"l{index}"))
    assert sock.closed == []
    client.send_to(_line("one too many"))
    assert sock.closed == [(CLOSE_POLICY, "output queue full")]
    assert client.connected is False
    client.send_to(_line("ignored"))
    assert client.queue.qsize() == OUTPUT_QUEUE_LIMIT
    sockets.close()


async def test_send_to_ignores_non_io_and_wrong_types(env: Env) -> None:
    sockets, _sock, client = _open(env)
    assert client.task is not None
    client.task.cancel()
    client.send_to("not a line")
    client.send_to(NetworkDataLine(b"\xff", line_type=LineType.COMMAND_TELNET))
    assert client.queue.qsize() == 0
    sockets.close()


async def test_writer_stops_when_the_socket_closes(env: Env) -> None:
    sockets, sock, client = _open(env)
    sock.open = False
    client.send_to(_line("x"))
    assert client.task is not None
    await asyncio.wait_for(client.task, 1)
    assert client.lines_sent == 0
    sockets.close()


async def test_input_reaches_the_mud(env: Env) -> None:
    sockets, sock, client = _open(env)
    client.handle_input({"text": "#bp.core.web.status"})
    assert [str(line.line).rstrip("\r\n") for line in env.sent_to_mud] == ["#bp.core.web.status"]
    line = env.sent_to_mud[0]
    assert line.originated == Originated.CLIENT
    assert client.lines_received == 1
    assert sock.sent == []
    sockets.close()


async def test_input_lines_and_empty(env: Env) -> None:
    sockets, _sock, client = _open(env)
    client.handle_input({"text": "a\nb"})
    client.handle_input({"text": ""})
    assert [str(line.line).rstrip("\r\n") for line in env.sent_to_mud] == ["a", "b", ""]
    assert client.lines_received == 3
    sockets.close()


async def test_input_masks_the_log_while_the_mud_echo_is_off(env: Env) -> None:
    sockets, _sock, client = _open(env)
    env.echo_off = True
    client.handle_input({"text": "secret"})
    assert env.sent_to_mud[0].mask_log is True
    sockets.close()


async def test_input_must_be_text(env: Env) -> None:
    sockets, sock, client = _open(env)
    client.handle_input({"text": 5})
    client.handle_input({})
    assert [m["code"] for m in sock.sent] == ["bad_message", "bad_message"]
    assert env.sent_to_mud == []
    sockets.close()


async def test_view_only_input_is_refused(env: Env) -> None:
    sockets, sock, client = _open(env, view_only=True)
    client.handle_input({"text": "look"})
    assert sock.sent[0]["type"] == "error"
    assert sock.sent[0]["code"] == "view_only"
    assert sock.sent[0]["for"] == "input"
    assert env.sent_to_mud == []
    assert client.lines_received == 0
    sockets.close()


async def test_handlers_route_over_the_hub(env: Env) -> None:
    hub = SocketHub()
    sockets = SocketClients(hub)
    sock = FakeSocket()
    sockets.opened(sock)  # type: ignore[arg-type]
    hub.handlers["input"](sock, {"v": 1, "type": "input", "text": "go"})  # type: ignore[arg-type]
    hub.handlers["cols"](sock, {"v": 1, "type": "cols", "cols": 99})  # type: ignore[arg-type]
    stranger = FakeSocket()
    hub.handlers["input"](stranger, {"text": "x"})  # type: ignore[arg-type]
    hub.handlers["cols"](stranger, {"cols": 5})  # type: ignore[arg-type]
    assert [str(line.line).rstrip("\r\n") for line in env.sent_to_mud] == ["go"]
    client = sockets.client_for(sock)  # type: ignore[arg-type]
    assert client is not None
    assert client.cols == 99
    sockets.close()


async def test_cols_sets_the_width(env: Env) -> None:
    sockets, sock, client = _open(env)
    client.handle_cols({"cols": 120, "rows": 40})
    api = API("test844")
    assert api("plugins.core.clients:client.width.get")(client.uuid) == 120
    assert (client.cols, client.rows, client.naws_reported) == (120, 40, True)
    assert WINDOW_SIZE.target() == (120, 40)
    client.handle_cols({"cols": 100})
    assert (client.cols, client.rows) == (100, 25)
    assert sock.sent == []
    sockets.close()


@pytest.mark.parametrize(
    "message",
    [
        {"cols": 0},
        {"cols": 70000},
        {"cols": True},
        {"cols": "80"},
        {},
        {"cols": 80, "rows": 0},
        {"cols": 80, "rows": "x"},
        {"cols": 80, "rows": False},
    ],
)
async def test_cols_rejects_bad_values(env: Env, message: dict[str, Any]) -> None:
    sockets, sock, client = _open(env)
    client.handle_cols(message)
    assert sock.sent[0]["code"] == "bad_message"
    assert sock.sent[0]["for"] == "cols"
    assert client.naws_reported is False
    assert client.cols == 80
    sockets.close()


async def test_list_details_shows_the_type(env: Env) -> None:
    sockets, _sock, _client = _open(env)
    telnet = TelnetStandIn()
    env.stub.clients[telnet.uuid] = telnet
    stub = types.SimpleNamespace(
        clients=env.stub.clients,
        api=lambda name: lambda title: [f"== {title} =="],
    )
    text = "\n".join(ClientPlugin._api_client_list_details(stub))
    assert "Type                          : websocket" in text
    assert "Type                          : telnet" in text
    assert "Term Type                     : websocket" in text
    sockets.close()


async def test_client_properties(env: Env) -> None:
    sockets, _sock, client = _open(env)
    assert client.connected_length == "1s"
    assert client.idle == "1s"
    assert client.telnet_options() == ([], [])
    assert client.mxp_enabled is False
    sockets.close()


# --- replay of recent MUD output (#931) ---


def _payload(text: str) -> dict[str, Any]:
    return {"v": 1, "type": "output", "spans": [{"text": text}], "prompt": False, "record": text}


def _texts(messages: list[dict[str, Any]]) -> list[str]:
    return [m["spans"][0]["text"] for m in messages]


def _wire_buffer(env: Env, buffer: OutputBuffer) -> None:
    """Make the read event feed the buffer, as the web plugin's handler does."""

    def raise_event(name: str, **kwargs: Any) -> None:
        env.event_raise(name, **kwargs)
        if name == "ev_to_client_data_read":
            for line in kwargs["data_list"]:
                buffer.add_line(API("test931"), line)

    API("test931").add(
        "plugins.core.events", "event.raise", raise_event, force=True, description="x"
    )


def _open_with(buffer: OutputBuffer | None) -> tuple[SocketClients, FakeSocket, SocketClient]:
    sockets = SocketClients(SocketHub(), (lambda: buffer) if buffer is not None else None)
    sock = FakeSocket()
    sockets.opened(sock)  # type: ignore[arg-type]
    client = sockets.client_for(sock)  # type: ignore[arg-type]
    assert client is not None
    return sockets, sock, client


def test_buffer_limit_trim_and_resize() -> None:
    buffer = OutputBuffer(3)
    for text in "abcde":
        buffer.add(_payload(text))
    assert _texts(buffer.snapshot()) == ["c", "d", "e"]
    buffer.resize(5)
    buffer.add(_payload("f"))
    assert _texts(buffer.snapshot()) == ["c", "d", "e", "f"]
    buffer.resize(2)
    assert _texts(buffer.snapshot()) == ["e", "f"]
    buffer.resize(0)
    buffer.add(_payload("g"))
    assert len(buffer) == 0
    assert buffer.snapshot() == []
    assert OutputBuffer(0).size == 0


async def test_add_line_keeps_only_mud_io_lines(env: Env) -> None:
    buffer = OutputBuffer(10)
    api = API("test931")
    kept = _line("kept")
    buffer.add_line(api, kept)
    buffer.add_line(api, _line("gagged", send=False))
    buffer.add_line(api, NetworkDataLine("internal", preamble=False))
    buffer.add_line(api, NetworkDataLine("typed", originated=Originated.CLIENT))
    buffer.add_line(api, NetworkDataLine(b"\xff\xfb\x01", line_type=LineType.COMMAND_TELNET))
    assert buffer.snapshot() == [output_payload(api, kept)]
    assert buffer.snapshot()[0]["record"] == kept.uuid


async def test_add_line_survives_a_render_failure(env: Env) -> None:
    buffer = OutputBuffer(10)

    def boom(_text: str) -> None:
        raise RuntimeError("no colors")

    API("test931").add(
        "plugins.core.colors", "ansicode.to.spans", boom, force=True, description="x"
    )
    buffer.add_line(API("test931"), _line("x"))
    assert len(buffer) == 0


def test_replay_messages_empty_split_order_and_oversize() -> None:
    assert replay_messages([]) == []
    payloads = [_payload(f"{index:03d}" + "x" * 200) for index in range(40)]
    messages = replay_messages(payloads, budget=2000)
    assert len(messages) > 1
    assert all(m["type"] == "replay" and m["v"] == 1 for m in messages)
    assert all(len(json.dumps(m)) <= 2000 for m in messages)
    assert [line for m in messages for line in m["lines"]] == payloads
    huge = _payload("y" * 5000)
    messages = replay_messages([payloads[0], huge, payloads[1]], budget=2000)
    assert [m["lines"] for m in messages] == [[payloads[0]], [huge], [payloads[1]]]
    assert len(replay_messages(payloads)) == 1
    assert MAX_MESSAGE == 65536


async def test_replay_comes_before_live_output(env: Env) -> None:
    buffer = OutputBuffer(10)
    _wire_buffer(env, buffer)
    ProcessDataToClient(NetworkData([_line("old one"), _line("old two")]))()
    sockets, sock, _client = _open_with(buffer)
    ProcessDataToClient(NetworkData([_line("live")]))()
    await _settle()
    assert [m["type"] for m in sock.waited] == ["replay", "output"]
    assert _texts(sock.waited[0]["lines"]) == ["old one", "old two"]
    assert _texts(sock.waited[1:]) == ["live"]
    sockets.close()


async def test_replay_goes_to_a_view_only_client(env: Env) -> None:
    buffer = OutputBuffer(10)
    _wire_buffer(env, buffer)
    ProcessDataToClient(NetworkData([_line("old")]))()
    sockets = SocketClients(SocketHub(), lambda: buffer)
    sock = FakeSocket(view_only=True)
    sockets.opened(sock)  # type: ignore[arg-type]
    ProcessDataToClient(NetworkData([_line("live")]))()
    await _settle()
    assert [m["type"] for m in sock.waited] == ["replay", "output"]
    assert _texts(sock.waited[0]["lines"]) == ["old"]
    sockets.close()


async def test_no_gap_and_no_duplicate_around_registration(env: Env) -> None:
    buffer = OutputBuffer(10)
    _wire_buffer(env, buffer)
    ProcessDataToClient(NetworkData([_line("before")]))()
    original = ClientPlugin._api_client_logged_in_set

    def send_during_registration(stub: Any, uuid: str) -> Any:
        ProcessDataToClient(NetworkData([_line("during")]))()
        return original(stub, uuid)

    API("test931").add(
        "plugins.core.clients",
        "client.logged.in.set",
        lambda uuid: send_during_registration(env.stub, uuid),
        force=True,
        description="x",
    )
    sockets, sock, _client = _open_with(buffer)
    ProcessDataToClient(NetworkData([_line("after")]))()
    await _settle()
    replayed = [text for m in sock.waited if m["type"] == "replay" for text in _texts(m["lines"])]
    live = _texts([m for m in sock.waited if m["type"] == "output"])
    # "during" was sent before the client was logged in, so only the buffer has it
    assert replayed + live == ["before", "during", "after"]
    assert len(buffer) == 3
    sockets.close()


async def test_live_lines_queued_during_a_slow_replay_arrive_after_it(env: Env) -> None:
    buffer = OutputBuffer(10)
    buffer.add(_payload("old"))
    sockets, sock, client = _open_with(buffer)
    assert client.task is not None
    client.task.cancel()
    await _settle()
    client.send_to(_line("queued"))
    client.connected = True
    await asyncio.wait_for(_run_writer(client), 0.1)
    assert [m["type"] for m in sock.waited] == ["replay", "output"]
    sockets.close()


async def _run_writer(client: SocketClient) -> None:
    task = asyncio.create_task(client.write())
    await _settle()
    client.connected = False
    task.cancel()


async def test_replay_is_display_only(env: Env) -> None:
    buffer = OutputBuffer(10)
    buffer.add(_payload("old"))
    telnet = TelnetStandIn()
    env.stub.clients[telnet.uuid] = telnet
    sockets, sock, _client = _open_with(buffer)
    before = len(env.events)  # registration raises its own events
    await _settle()
    assert [m["type"] for m in sock.waited] == ["replay"]
    assert env.events[before:] == []
    assert env.sent_to_mud == []
    assert telnet.lines == []
    sockets.close()


async def test_no_buffer_or_size_zero_sends_no_replay(env: Env) -> None:
    sockets, sock, _client = _open_with(None)
    await _settle()
    assert sock.waited == []
    sockets.close()
    empty = OutputBuffer(0)
    empty.add(_payload("x"))
    sockets, sock, _client = _open_with(empty)
    await _settle()
    assert sock.waited == []
    sockets.close()


# ---- resume (#940)


def _buffer_of(*names: str) -> OutputBuffer:
    buffer = OutputBuffer(10)
    for name in names:
        buffer.add(_payload(name))
    return buffer


def test_after_returns_the_lines_following_a_record() -> None:
    buffer = _buffer_of("a", "b", "c")
    assert _texts(buffer.after("a") or []) == ["b", "c"]
    assert _texts(buffer.after("b") or []) == ["c"]
    assert buffer.after("c") == []
    assert buffer.after("zz") is None
    assert OutputBuffer(5).after("a") is None
    buffer.resize(2)
    assert buffer.after("a") is None


def _resume_open(
    buffer: OutputBuffer | None, resume: object
) -> tuple[SocketClients, FakeSocket, SocketClient]:
    sockets = SocketClients(SocketHub(), (lambda: buffer) if buffer is not None else None)
    sock = FakeSocket()
    sock.resume = resume  # type: ignore[attr-defined]
    sockets.opened(sock)  # type: ignore[arg-type]
    client = sockets.client_for(sock)  # type: ignore[arg-type]
    assert client is not None
    return sockets, sock, client


def _buffer_with_ids() -> OutputBuffer:
    buffer = OutputBuffer(10)
    for char in "123":
        payload = _payload(f"line {char}")
        payload["record"] = char * 32
        buffer.add(payload)
    return buffer


async def test_resume_with_a_known_id_replays_only_the_missed_lines(env: Env) -> None:
    sockets, sock, client = _resume_open(_buffer_with_ids(), "1" * 32)
    await _settle()
    assert [m["type"] for m in sock.waited] == ["replay"]
    assert _texts(sock.waited[0]["lines"]) == ["line 2", "line 3"]
    assert sock.waited[0]["resumed"] is True
    assert client.resuming is True
    sockets.close()


async def test_resume_with_the_newest_id_sends_an_empty_replay(env: Env) -> None:
    sockets, sock, _client = _resume_open(_buffer_with_ids(), "3" * 32)
    await _settle()
    assert [m["type"] for m in sock.waited] == ["replay"]
    assert sock.waited[0]["lines"] == []
    assert sock.waited[0]["resumed"] is True
    sockets.close()


async def test_resume_with_an_unknown_id_replays_everything_flagged(env: Env) -> None:
    sockets, sock, client = _resume_open(_buffer_with_ids(), "a" * 32)
    await _settle()
    assert _texts(sock.waited[0]["lines"]) == ["line 1", "line 2", "line 3"]
    assert sock.waited[0]["resumed"] is False
    assert client.resuming is False
    sockets.close()


async def test_resumed_flag_is_only_on_the_first_split_replay(env: Env, monkeypatch: Any) -> None:
    from bastproxy.plugins.core.web.libs import _proxyclient

    original = _proxyclient.replay_messages
    monkeypatch.setattr(
        _proxyclient, "replay_messages", lambda payloads: original(payloads, budget=400)
    )
    sockets, sock, _client = _resume_open(_buffer_with_ids(), "a" * 32)
    await _settle()
    assert len(sock.waited) > 1
    assert sock.waited[0]["resumed"] is False
    assert all("resumed" not in m for m in sock.waited[1:])
    sockets.close()


@pytest.mark.parametrize("value", ["xyz", "", "A" * 32, "1" * 33])
async def test_malformed_resume_is_a_fresh_login_with_a_flagged_replay(
    env: Env, value: str
) -> None:
    sockets, sock, client = _resume_open(_buffer_with_ids(), value)
    await _settle()
    assert len(sock.waited[0]["lines"]) == 3
    assert sock.waited[0]["resumed"] is False
    assert client.resuming is False
    sockets.close()


@pytest.mark.parametrize("buffer", [None, OutputBuffer(0)])
async def test_resume_without_a_buffer_sends_one_empty_replay(
    env: Env, buffer: OutputBuffer | None
) -> None:
    sockets, sock, _client = _resume_open(buffer, "1" * 32)
    await _settle()
    assert len(sock.waited) == 1
    assert sock.waited[0]["lines"] == []
    assert sock.waited[0]["resumed"] is False
    sockets.close()


async def test_resume_does_not_repeat_a_line_queued_during_registration(env: Env) -> None:
    buffer = OutputBuffer(10)
    _wire_buffer(env, buffer)
    first = _line("first")
    ProcessDataToClient(NetworkData([first]))()
    original = ClientPlugin._api_client_logged_in_set

    def send_during_registration(stub: Any, uuid: str) -> Any:
        ProcessDataToClient(NetworkData([_line("during")]))()
        return original(stub, uuid)

    API("test940").add(
        "plugins.core.clients",
        "client.logged.in.set",
        lambda uuid: send_during_registration(env.stub, uuid),
        force=True,
        description="x",
    )
    sockets, sock, _client = _resume_open(buffer, first.uuid)
    ProcessDataToClient(NetworkData([_line("after")]))()
    await _settle()
    replayed = [text for m in sock.waited if m["type"] == "replay" for text in _texts(m["lines"])]
    live = _texts([m for m in sock.waited if m["type"] == "output"])
    assert replayed + live == ["during", "after"]
    sockets.close()


async def test_no_resume_adds_no_field_and_no_empty_replay(env: Env) -> None:
    sockets, sock, client = _open_with(OutputBuffer(10))
    await _settle()
    assert sock.waited == []
    assert client.resuming is False
    assert client.resumed is None
    sockets.close()
    sockets, sock, _client = _open_with(_buffer_of("a"))
    await _settle()
    assert "resumed" not in sock.waited[0]
    sockets.close()


async def test_resume_is_logged_without_the_raw_value(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    sockets, _sock, _client = _resume_open(_buffer_with_ids(), "1" * 32)
    sockets.close()
    sockets, _sock, _client = _resume_open(_buffer_with_ids(), "evil\nvalue")
    sockets.close()
    assert "1" * 32 in caplog.text
    assert "malformed" in caplog.text
    assert "evil" not in caplog.text


def test_buffer_contains_only_kept_records() -> None:
    buffer = _buffer_with_ids()
    assert buffer.contains("2" * 32) is True
    assert buffer.contains("a" * 32) is False


async def test_resuming_is_set_only_for_an_id_found_in_the_buffer(env: Env) -> None:
    known = _resume_open(_buffer_with_ids(), "2" * 32)
    unknown = _resume_open(_buffer_with_ids(), "b" * 32)
    no_buffer = _resume_open(None, "2" * 32)
    assert known[2].resuming is True
    assert unknown[2].resuming is False
    assert no_buffer[2].resuming is False
    for sockets, _sock, _client in (known, unknown, no_buffer):
        sockets.close()


async def test_listener_port_comes_from_the_socket(env: Env) -> None:
    sockets = SocketClients(SocketHub())
    sock = FakeSocket()
    sock.listener_port = 9998  # type: ignore[attr-defined]
    sockets.opened(sock)  # type: ignore[arg-type]
    client = sockets.client_for(sock)  # type: ignore[arg-type]
    assert client is not None
    assert client.listener_port == 9998
    assert client.logged_out is False
    sockets.close()


@pytest.mark.parametrize(
    ("code", "expected"), [(4001, True), (1001, False), (1011, False), (None, False)]
)
async def test_logged_out_only_when_the_session_ended(
    env: Env, code: int | None, expected: bool
) -> None:
    sockets, sock, client = _open(env)
    sock.close_code = code  # type: ignore[attr-defined]
    sockets.closed(sock)  # type: ignore[arg-type]
    await _settle()
    assert client.logged_out is expected


# network data log (#1034) ---------------------------------------------------


class _Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


@contextlib.contextmanager
def _collect(client: SocketClient) -> Iterator[_Collect]:
    handler = _Collect()
    client.data_logger.addHandler(handler)
    client.data_logger.setLevel(logging.INFO)
    try:
        yield handler
    finally:
        client.data_logger.removeHandler(handler)


async def test_client_open_is_logged(env: Env) -> None:
    handler = _Collect()
    original = logging.Logger.info

    def spy(self: logging.Logger, msg: object, *args: Any, **kwargs: Any) -> None:
        if self.name.startswith("data.client."):
            handler.messages.append(str(msg) % args)
        original(self, msg, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(logging.Logger, "info", spy)
        sockets, _sock, _client = _open(env)
    assert handler.messages == [f"{'client_open':<12} : websocket 1.2.3.4:99"]
    sockets.close()


async def test_live_output_is_logged_as_client_write(env: Env) -> None:
    sockets, _sock, client = _open_with(None)
    assert client.task is not None
    client.task.cancel()
    await _settle()
    client.connected = True
    client.send_to(_line("hello"))
    with _collect(client) as handler:
        await asyncio.wait_for(_run_writer(client), 0.1)
    assert handler.messages == [f"{'client_write':<12} : hello"]
    sockets.close()


async def test_masked_output_is_logged_as_a_placeholder_only(env: Env) -> None:
    sockets, sock, client = _open_with(None)
    assert client.task is not None
    client.task.cancel()
    await _settle()
    client.connected = True
    client.send_to(_line("one-time-text", mask_log=True))
    with _collect(client) as handler:
        await asyncio.wait_for(_run_writer(client), 0.1)
    assert handler.messages == [f"{'client_write':<12} : <output not logged, 13 chars>"]
    # the client still gets the line
    assert any("one-time-text" in json.dumps(m) for m in sock.waited)
    sockets.close()


async def test_replay_is_not_logged_as_client_write(env: Env) -> None:
    buffer = OutputBuffer(10)
    buffer.add(_payload("old"))
    sockets, _sock, client = _open_with(buffer)
    assert client.task is not None
    client.task.cancel()
    await _settle()
    client.connected = True
    with _collect(client) as handler:
        await asyncio.wait_for(_run_writer(client), 0.1)
    assert handler.messages == []
    sockets.close()


async def test_a_failed_send_is_not_logged(env: Env) -> None:
    sockets, sock, client = _open_with(None)
    assert client.task is not None
    client.task.cancel()
    await _settle()
    sock.open = False
    client.connected = True
    client.send_to(_line("lost"))
    with _collect(client) as handler:
        await asyncio.wait_for(_run_writer(client), 0.1)
    assert handler.messages == []
    sockets.close()


async def test_input_is_logged_masked_while_echo_is_off(env: Env) -> None:
    sockets, _sock, client = _open(env)
    with _collect(client) as handler:
        client.handle_input({"text": "visible"})
        env.echo_off = True
        client.handle_input({"text": "madeupsecret"})
    assert len(handler.messages) == 2
    assert handler.messages[0].endswith("visible")
    assert "madeupsecret" not in handler.messages[1]
    sockets.close()


async def test_input_with_secret_text_is_logged_masked(env: Env) -> None:
    env.secret_text = "tk_WEB_do_not_log"
    sockets, _sock, client = _open(env)
    with _collect(client) as handler:
        client.handle_input({"text": "#bp.client.ntfy.set webtoken tk_WEB_do_not_log"})
    assert len(handler.messages) == 1
    assert "tk_WEB_do_not_log" not in handler.messages[0]
    assert handler.messages[0].endswith("#bp.client.ntfy.set webtoken ********")
    sockets.close()


async def test_input_is_logged_masked_when_the_secret_check_fails(env: Env) -> None:
    env.secret_check_fails = True
    sockets, _sock, client = _open(env)
    with _collect(client) as handler:
        client.handle_input({"text": "#bp.core.ssc.proxypw tk_WEB_do_not_log"})
    assert len(handler.messages) == 1
    assert "tk_WEB_do_not_log" not in handler.messages[0]
    assert handler.messages[0].endswith("<input not checked, 38 chars>")
    sockets.close()
