"""The JSON Schema of the client socket messages, checked against what the proxy sends (#870)."""

import ast
import asyncio
import json
import types
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.client import ClientConnection, connect

from bastproxy.libs.api import API
from bastproxy.libs.records import NetworkDataLine, Originated
from bastproxy.plugins.core.colors.plugin._colors import ColorsPlugin
from bastproxy.plugins.core.commands.plugin._commands import CALL_REASONS
from bastproxy.plugins.core.web.libs import _proxyclient, _ws
from bastproxy.plugins.core.web.libs._call import MAX_COMMAND_LENGTH, MAX_ID_LENGTH, Calls
from bastproxy.plugins.core.web.libs._ping import Pings
from bastproxy.plugins.core.web.libs._proxyclient import MAX_DIMENSION, SocketClient, SocketClients
from bastproxy.plugins.core.web.libs._request import Requests, RequestTable
from bastproxy.plugins.core.web.libs._server import WebApp, WebServer
from bastproxy.plugins.core.web.libs._store import (
    PROVIDER_HINT_KEYS,
    PageStore,
    ProviderListeners,
    RouteTable,
    SessionStore,
)
from bastproxy.plugins.core.web.libs._subscribe import Subscriptions
from bastproxy.plugins.core.web.libs._tabselect import TabSelections
from tests.mutmut_marker import skip_under_mutmut

from .schema_check import errors, is_valid, load_schema

SCHEMA = load_schema()
DEFS: dict[str, Any] = SCHEMA["$defs"]
LIBS = Path(_ws.__file__).parent
SERVER_TYPES = {
    "hello",
    "topics",
    "output",
    "replay",
    "snapshot",
    "update",
    "result",
    "response",
    "error",
    "pong",
    "window_action",
}
CLIENT_TYPES = {
    "input",
    "cols",
    "subscribe",
    "unsubscribe",
    "call",
    "request",
    "tab_selected",
    "ping",
}
OWNER = "plugins.test.caller"
TOPIC = "test.caller.mobs"
OPEN_TIMEOUT = 5


def wire(message: dict[str, Any]) -> Any:
    """A message as the client receives it: through json, as the socket sends it."""
    return json.loads(json.dumps(message, default=str))


def valid(message: Any) -> bool:
    return is_valid(SCHEMA, message)


def assert_valid(message: Any) -> None:
    assert not errors(SCHEMA, message), (message, errors(SCHEMA, message))


def type_names(def_name: str) -> set[str]:
    """The message types listed by a root-level ``oneOf`` def (``serverMessage``)."""
    names: set[str] = set()
    for option in DEFS[def_name]["oneOf"]:
        target = DEFS[option["$ref"].rsplit("/", 1)[1]]
        variants = target.get("oneOf", [target])
        names |= {variant["properties"]["type"]["const"] for variant in variants}
    return names


def literal_calls(function: str) -> list[ast.Call]:
    """Every call of ``function`` with a literal string first argument in the web libs."""
    found: list[ast.Call] = []
    for path in LIBS.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == function
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                found.append(node)
    return found


def enum_values(def_name: str) -> set[Any]:
    definition = DEFS[def_name]
    if "enum" in definition:
        return set(definition["enum"])
    return {option["const"] for option in definition["oneOf"]}


# ---- the schema itself


def test_the_schema_is_draft_2020_12_and_a_closed_set_of_messages() -> None:
    assert SCHEMA["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert SCHEMA["oneOf"] == [
        {"$ref": "#/$defs/serverMessage"},
        {"$ref": "#/$defs/clientMessage"},
    ]


def test_every_message_type_is_present_in_both_directions() -> None:
    assert type_names("serverMessage") == SERVER_TYPES
    assert type_names("clientMessage") == CLIENT_TYPES
    for name in SERVER_TYPES | CLIENT_TYPES:
        assert name in DEFS


def test_every_message_is_closed_and_carries_the_version() -> None:
    for name in SERVER_TYPES | CLIENT_TYPES:
        definition = DEFS[name]
        for variant in definition.get("oneOf", [definition]):
            assert variant["additionalProperties"] is False
            assert variant["properties"]["v"] == {"$ref": "#/$defs/version"}
            assert {"v", "type"} <= set(variant["required"])
    assert DEFS["version"]["const"] == 1


def test_client_types_equal_the_registered_handlers() -> None:
    hub = _ws.SocketHub()
    SocketClients(hub)
    subscriptions = Subscriptions(hub, RouteTable, ProviderListeners())
    Calls(hub, lambda command, arguments: None, lambda text: [])
    Requests(hub, RequestTable)
    Pings(hub)
    TabSelections(hub, RouteTable, lambda: subscriptions, lambda *_a: None)
    assert set(hub.handlers) == CLIENT_TYPES == type_names("clientMessage")


@skip_under_mutmut
def test_server_types_equal_the_literal_types_the_code_builds() -> None:
    built = {str(call.args[0].value) for call in literal_calls("envelope")}  # type: ignore[attr-defined]
    if literal_calls("error_message"):
        built.add("error")
    assert built == SERVER_TYPES == type_names("serverMessage")


@skip_under_mutmut
def test_error_codes_equal_the_codes_the_code_uses() -> None:
    used = {str(call.args[0].value) for call in literal_calls("error_message")}  # type: ignore[attr-defined]
    assert used == enum_values("errorCode")


def test_close_codes_equal_the_codes_the_code_defines() -> None:
    defined = {
        value
        for name, value in vars(_ws).items()
        if name.startswith("CLOSE_") and name != "CLOSE_TIMEOUT"
    }
    assert defined | {1009} == enum_values("closeCode")
    assert _ws.MAX_MESSAGE == 65536
    for option in DEFS["closeCode"]["oneOf"]:
        assert option["description"]


def test_call_reasons_equal_the_commands_reasons_and_timeout() -> None:
    assert enum_values("callReason") == set(CALL_REASONS) | {"timeout"}


def test_limits_equal_the_code() -> None:
    call = DEFS["call"]["properties"]
    assert call["command"]["maxLength"] == MAX_COMMAND_LENGTH
    assert DEFS["callId"]["oneOf"][0]["maxLength"] == MAX_ID_LENGTH
    cols = DEFS["cols"]["properties"]
    assert cols["cols"]["maximum"] == cols["rows"]["maximum"] == MAX_DIMENSION
    assert cols["cols"]["minimum"] == cols["rows"]["minimum"] == 1


def referenced(node: Any) -> set[str]:
    if isinstance(node, dict):
        names = {node["$ref"].rsplit("/", 1)[1]} if "$ref" in node else set()
        for key, value in node.items():
            if key != "$defs":
                names |= referenced(value)
        return names
    if isinstance(node, list):
        return set().union(*(referenced(item) for item in node)) if node else set()
    return set()


def test_every_def_is_used() -> None:
    used = referenced(SCHEMA)
    for definition in DEFS.values():
        used |= referenced(definition)
    # the close codes describe the socket, not a message field
    assert set(DEFS) - used == {"closeCode"}


# ---- messages the proxy builds


class FakeConnection:
    """Stands in for a socket: records what is sent."""

    def __init__(self, view_only: bool = False) -> None:
        self.subscriptions: set[str] = set()
        self.sent: list[dict[str, Any]] = []
        self.view_only = view_only
        self.writer = types.SimpleNamespace(get_extra_info=lambda name: ("1.2.3.4", 99))

    def __hash__(self) -> int:
        return id(self)

    def send(self, message: dict[str, Any]) -> bool:
        self.sent.append(message)
        return True

    async def send_wait(self, message: dict[str, Any]) -> bool:
        return self.send(message)

    def close(self, code: int, reason: str) -> None:
        pass


async def run_handler(hub: _ws.SocketHub, connection: Any, message: dict[str, Any]) -> None:
    result = hub.handlers[message["type"]](connection, message)
    if asyncio.iscoroutine(result):
        await result


class Live:
    """A listener with one session, for messages that cross a real socket."""

    def __init__(self, server: WebServer, sessions: SessionStore, port: int) -> None:
        self.server = server
        self.port = port
        self.sid = sessions.create(3600)

    async def open(self) -> ClientConnection:
        return await connect(
            f"ws://127.0.0.1:{self.port}/ws",
            origin=f"http://127.0.0.1:{self.port}",  # type: ignore[arg-type]
            additional_headers={"Cookie": f"bpsession={self.sid}"},
            open_timeout=OPEN_TIMEOUT,
        )


@pytest.fixture
async def live() -> AsyncIterator[Live]:
    sessions = SessionStore()
    server = WebServer()
    holder: dict[str, Live] = {}
    app = WebApp(
        PageStore(),
        sessions=sessions,
        allowed_origins=lambda: [f"http://127.0.0.1:{holder['live'].port}/"],
        proxy_version="9.9.9",
    )
    app.routes.add_provider(OWNER, "mobs", lambda: [["Orc", 5]], None, "json", None, str)
    port = await server.start("127.0.0.1", 0, app, None)
    holder["live"] = Live(server, sessions, port)
    yield holder["live"]
    server.close()
    await server.wait_closed()


async def receive(conn: ClientConnection) -> dict[str, Any]:
    async with asyncio.timeout(OPEN_TIMEOUT):
        message = json.loads(await conn.recv())
    assert isinstance(message, dict)
    return message


async def test_a_live_socket_sends_valid_hello_and_error_messages(live: Live) -> None:
    async with await live.open() as conn:
        hello = await receive(conn)
        assert hello["type"] == "hello"
        assert hello["topics"] == [TOPIC]
        assert_valid(hello)
        for text in (
            "{not json",
            "[]",
            json.dumps({"v": 2, "type": "x"}),
            json.dumps({"v": 1}),
            json.dumps({"v": 1, "type": "nope"}),
        ):
            await conn.send(text)
            error = await receive(conn)
            assert error["type"] == "error"
            assert_valid(error)


async def test_a_live_socket_answers_a_ping_with_a_valid_pong(live: Live) -> None:
    Pings(live.server.sockets)
    async with await live.open() as conn:
        await receive(conn)
        for ping_id in ("p1", 7):
            ping = {"v": 1, "type": "ping", "id": ping_id}
            assert_valid(ping)
            await conn.send(json.dumps(ping))
            pong = await receive(conn)
            assert pong == {"v": 1, "type": "pong", "id": ping_id}
            assert_valid(pong)
        await conn.send(json.dumps({"v": 1, "type": "ping"}))
        error = await receive(conn)
        assert error["type"] == "error"
        assert error["code"] == "bad_message"
        assert error["for"] == "ping"
        assert_valid(error)


async def test_a_live_socket_accepts_the_sample_client_messages(live: Live) -> None:
    hub = live.server.sockets
    seen: list[str] = []
    both = asyncio.Event()

    def handle(conn: Any, message: dict[str, Any]) -> None:
        seen.append(message["type"])
        if len(seen) == 2:
            both.set()

    for kind in ("input", "cols"):
        hub.register(kind, handle)
    async with await live.open() as conn:
        await receive(conn)
        for message in (
            {"v": 1, "type": "input", "text": "look"},
            {"v": 1, "type": "cols", "cols": 80, "rows": 24},
        ):
            assert_valid(message)
            await conn.send(json.dumps(message))
        async with asyncio.timeout(OPEN_TIMEOUT):
            await both.wait()
        assert seen == ["input", "cols"]


class SubEnv:
    def __init__(self) -> None:
        self.hub = _ws.SocketHub()
        self.routes = RouteTable()
        self.listeners = ProviderListeners()
        self.data: Any = [["Orc", 5]]
        self.subs = Subscriptions(self.hub, lambda: self.routes, self.listeners, 0.02)
        self.routes.add_provider(OWNER, "mobs", self.snapshot, None, "json", None, str)

    def snapshot(self) -> Any:
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


async def test_subscription_messages_are_valid() -> None:
    env = SubEnv()
    connection = FakeConnection()
    env.hub.add(connection)  # type: ignore[arg-type]
    subscribe = {"v": 1, "type": "subscribe", "topic": TOPIC}
    assert_valid(subscribe)
    await run_handler(env.hub, connection, subscribe)
    env.data = {"nested": [1, 2.5, None, "x"]}
    env.listeners.notify(TOPIC)
    await asyncio.sleep(0.1)
    env.data = RuntimeError("boom")
    env.listeners.notify(TOPIC)
    await asyncio.sleep(0.1)
    env.subs.removed([TOPIC])
    for message in (
        {"v": 1, "type": "subscribe"},
        {"v": 1, "type": "subscribe", "topic": "no.such"},
    ):
        await run_handler(env.hub, connection, message)
    kinds = [(m["type"], m.get("code")) for m in connection.sent]
    assert kinds == [
        ("snapshot", None),
        ("update", None),
        ("error", "snapshot_failed"),
        ("error", "topic_removed"),
        ("error", "bad_message"),
        ("error", "unknown_topic"),
    ]
    for message in connection.sent:
        assert_valid(wire(message))
    unsubscribe = {"v": 1, "type": "unsubscribe", "topic": TOPIC}
    assert_valid(unsubscribe)
    await run_handler(env.hub, connection, unsubscribe)
    env.subs.close()


async def test_tab_selected_and_its_errors_are_valid() -> None:
    env = SubEnv()
    env.routes.add_provider(
        OWNER,
        "tabbed",
        lambda: {"v": 1, "type": "view", "body": []},
        None,
        "view",
        None,
        str,
    )
    selections = TabSelections(env.hub, lambda: env.routes, lambda: env.subs, lambda *_a: None)
    connection = FakeConnection()
    env.hub.add(connection)  # type: ignore[arg-type]
    topic = "test.caller.tabbed"
    await run_handler(env.hub, connection, {"v": 1, "type": "subscribe", "topic": topic})
    connection.sent.clear()
    good = {"v": 1, "type": "tab_selected", "topic": topic, "tab": "one-2_x"}
    assert_valid(good)
    for message in (
        {"v": 1, "type": "tab_selected", "topic": topic},
        {"v": 1, "type": "tab_selected", "topic": "no.such", "tab": "a"},
        good,
    ):
        await run_handler(env.hub, connection, message)
    assert [m["code"] for m in connection.sent] == ["bad_message", "unknown_topic", "unknown_tab"]
    for message in connection.sent:
        assert_valid(wire(message))
        assert message["for"] == "tab_selected"
    selections.close()
    env.subs.close()


class CallEnv:
    def __init__(self) -> None:
        self.hub = _ws.SocketHub()
        self.reply: Any = {"ok": True, "reason": "", "lines": ["a@Rb", "c"], "data": {"n": 1}}
        self.calls = Calls(self.hub, lambda c, a: self.reply, self.spans, timeout=0.05)

    @staticmethod
    def spans(text: str) -> list[dict[str, Any]]:
        return [{"text": text, "fg": None, "bg": 9, "bold": False}]


@pytest.mark.parametrize("reason", sorted(set(CALL_REASONS) | {"timeout"}))
async def test_call_results_are_valid_for_every_reason(reason: str) -> None:
    env = CallEnv()
    connection = FakeConnection()
    if reason == "timeout":

        async def slow(command: str, arguments: str) -> Any:
            await asyncio.sleep(1)

        env.calls._runner = slow
    else:
        env.reply = {"ok": False, "reason": reason, "lines": ["x"], "data": None}
    call = {"v": 1, "type": "call", "id": "c1", "command": "core.web.status", "args": "-x"}
    assert_valid(call)
    await run_handler(env.hub, connection, call)
    result = wire(connection.sent[0])
    assert result["reason"] == reason
    assert_valid(result)


async def test_call_ok_results_and_refusals_are_valid() -> None:
    env = CallEnv()
    connection = FakeConnection()
    calls = [
        {"v": 1, "type": "call", "id": 7, "command": "c"},
        {"v": 1, "type": "call", "id": "x" * MAX_ID_LENGTH, "command": "c", "args": ["a", "b c"]},
        {"v": 1, "type": "call", "id": "n", "command": "c", "args": None},
    ]
    for call in calls:
        assert_valid(call)
        await run_handler(env.hub, connection, call)
    assert [m["ok"] for m in connection.sent] == [True, True, True]
    bad = [
        {"v": 1, "type": "call", "command": "c"},
        {"v": 1, "type": "call", "id": "1", "command": ""},
        {"v": 1, "type": "call", "id": "1", "command": "c", "args": 5},
    ]
    for call in bad:
        await run_handler(env.hub, connection, call)
    view_only = FakeConnection(view_only=True)
    await run_handler(env.hub, view_only, calls[0])
    assert view_only.sent[0]["id"] == 7
    for message in [*connection.sent, *view_only.sent]:
        assert_valid(wire(message))
    assert [m["code"] for m in connection.sent[3:]] == ["bad_message"] * 3
    assert view_only.sent[0]["code"] == "view_only"


@pytest.fixture
def colors_api() -> Iterator[None]:
    name = "plugins.core.colors:ansicode.to.spans"
    saved = API._class_api.get(name)
    colors = types.SimpleNamespace()
    API("test870").add(
        "plugins.core.colors",
        "ansicode.to.spans",
        lambda text: ColorsPlugin._api_ansicode_to_spans(colors, text),
        force=True,
        description="stand-in",
    )
    try:
        yield
    finally:
        if saved is None:
            API._class_api.pop(name, None)
        else:
            API._class_api[name] = saved


def socket_client(view_only: bool = False) -> tuple[SocketClient, FakeConnection]:
    sock = FakeConnection(view_only=view_only)
    return SocketClient(sock, "1.2.3.4", "99"), sock  # type: ignore[arg-type]


@pytest.mark.usefixtures("colors_api")
def test_output_messages_are_valid() -> None:
    client, _sock = socket_client()
    lines = [
        NetworkDataLine("a MUD line", originated=Originated.MUD),
        NetworkDataLine(
            "\x1b[1;31mred\x1b[0m and \x1b[38;5;200mpink\x1b[0m", originated=Originated.MUD
        ),
        NetworkDataLine("", originated=Originated.MUD),
        NetworkDataLine("one\r\ntwo", originated=Originated.MUD),
    ]
    prompt = NetworkDataLine("hp> ", originated=Originated.MUD)
    prompt.is_prompt = True
    for line in [*lines, prompt]:
        message = wire(client.output_message(line))
        assert_valid(message)
        assert message["record"] == line.uuid
    assert wire(client.output_message(prompt))["prompt"] is True


def test_input_and_cols_messages_are_accepted_and_refused_like_the_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sock = socket_client()
    sent_lines: list[Any] = []
    monkeypatch.setattr(SocketClient, "_mud_echo_off", lambda self: False)
    monkeypatch.setattr(
        _proxyclient, "ProcessDataToMud", lambda data, client_id: lambda: sent_lines.append(data)
    )
    for message in (
        {"v": 1, "type": "input", "text": "look"},
        {"v": 1, "type": "input", "text": ""},
        {"v": 1, "type": "cols", "cols": 1},
        {"v": 1, "type": "cols", "cols": 65535, "rows": 65535},
    ):
        assert_valid(message)
    client.handle_input({"v": 1, "type": "input", "text": "a\nb"})
    assert len(sent_lines) == 2
    client.handle_cols({"v": 1, "type": "cols", "cols": 120, "rows": 40})
    assert (client.cols, client.rows) == (120, 40)
    assert sock.sent == []
    client.handle_input({"v": 1, "type": "input", "text": 5})
    client.handle_cols({"v": 1, "type": "cols", "cols": 0})
    only, only_sock = socket_client(view_only=True)
    only.handle_input({"v": 1, "type": "input", "text": "look"})
    assert [m["code"] for m in sock.sent + only_sock.sent] == [
        "bad_message",
        "bad_message",
        "view_only",
    ]
    for message in sock.sent + only_sock.sent:
        assert_valid(wire(message))
    assert only_sock.sent[0]["message"] == "this session is view only"


# ---- malformed messages


MALFORMED_CLIENT: list[tuple[str, dict[str, Any]]] = [
    ("no version", {"type": "input", "text": "x"}),
    ("version 2", {"v": 2, "type": "input", "text": "x"}),
    ("version true", {"v": True, "type": "input", "text": "x"}),
    ("version 1.0", {"v": 1.0, "type": "input", "text": "x"}),
    ("no type", {"v": 1, "text": "x"}),
    ("unknown type", {"v": 1, "type": "nope"}),
    ("input without text", {"v": 1, "type": "input"}),
    ("input text number", {"v": 1, "type": "input", "text": 5}),
    ("tab_selected without tab", {"v": 1, "type": "tab_selected", "topic": "t"}),
    ("tab_selected without topic", {"v": 1, "type": "tab_selected", "tab": "a"}),
    ("tab_selected empty topic", {"v": 1, "type": "tab_selected", "topic": "", "tab": "a"}),
    ("tab_selected empty tab", {"v": 1, "type": "tab_selected", "topic": "t", "tab": ""}),
    ("tab_selected tab number", {"v": 1, "type": "tab_selected", "topic": "t", "tab": 1}),
    ("cols without cols", {"v": 1, "type": "cols", "rows": 5}),
    ("cols zero", {"v": 1, "type": "cols", "cols": 0}),
    ("cols too big", {"v": 1, "type": "cols", "cols": 65536}),
    ("cols bool", {"v": 1, "type": "cols", "cols": True}),
    ("cols string", {"v": 1, "type": "cols", "cols": "80"}),
    ("rows zero", {"v": 1, "type": "cols", "cols": 80, "rows": 0}),
    ("subscribe without topic", {"v": 1, "type": "subscribe"}),
    ("subscribe empty topic", {"v": 1, "type": "subscribe", "topic": ""}),
    ("subscribe topic number", {"v": 1, "type": "subscribe", "topic": 3}),
    ("call without id", {"v": 1, "type": "call", "command": "c"}),
    ("call empty id", {"v": 1, "type": "call", "id": "", "command": "c"}),
    ("call long id", {"v": 1, "type": "call", "id": "x" * 65, "command": "c"}),
    ("call bool id", {"v": 1, "type": "call", "id": True, "command": "c"}),
    ("call without command", {"v": 1, "type": "call", "id": "1"}),
    ("call empty command", {"v": 1, "type": "call", "id": "1", "command": ""}),
    ("call long command", {"v": 1, "type": "call", "id": "1", "command": "c" * 257}),
    ("call args number", {"v": 1, "type": "call", "id": "1", "command": "c", "args": 5}),
    ("call args mixed list", {"v": 1, "type": "call", "id": "1", "command": "c", "args": ["a", 1]}),
    ("ping without id", {"v": 1, "type": "ping"}),
    ("ping empty id", {"v": 1, "type": "ping", "id": ""}),
    ("ping long id", {"v": 1, "type": "ping", "id": "x" * 65}),
    ("ping bool id", {"v": 1, "type": "ping", "id": True}),
    ("ping list id", {"v": 1, "type": "ping", "id": [1]}),
]

# the schema is stricter than the server here: the server ignores extra fields
EXTRA_FIELDS: list[dict[str, Any]] = [
    {"v": 1, "type": "input", "text": "x", "extra": 1},
    {"v": 1, "type": "cols", "cols": 80, "extra": 1},
    {"v": 1, "type": "subscribe", "topic": TOPIC, "extra": 1},
    {"v": 1, "type": "unsubscribe", "topic": TOPIC, "extra": 1},
    {"v": 1, "type": "call", "id": "1", "command": "c", "extra": 1},
    {"v": 1, "type": "ping", "id": "1", "extra": 1},
]


@pytest.mark.parametrize(
    ("label", "message"), MALFORMED_CLIENT, ids=[c[0] for c in MALFORMED_CLIENT]
)
def test_malformed_client_messages_fail_the_schema(label: str, message: dict[str, Any]) -> None:
    assert not valid(message), label


@pytest.mark.parametrize("message", EXTRA_FIELDS)
def test_extra_fields_fail_the_schema_but_not_the_server(message: dict[str, Any]) -> None:
    assert not valid(message)
    assert _ws.parse_message(json.dumps(message)) == (message, None)


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        "[]",
        '"x"',
        "null",
        '{"v": 2, "type": "x"}',
        '{"v": true, "type": "x"}',
        '{"v": 1}',
        '{"v": 1, "type": ""}',
    ],
)
def test_the_server_refuses_malformed_envelopes(text: str) -> None:
    message, error = _ws.parse_message(text)
    assert message is None
    assert error is not None
    assert_valid(wire(error))
    if text.startswith("{not"):
        return  # not json at all, so there is nothing to validate
    assert not valid(json.loads(text))


async def test_the_server_refuses_the_malformed_handler_messages() -> None:
    sub = SubEnv()
    call = CallEnv()
    clients_hub = _ws.SocketHub()
    SocketClients(clients_hub)
    ping_hub = _ws.SocketHub()
    Pings(ping_hub)
    refused = 0
    for label, message in MALFORMED_CLIENT:
        kind = message.get("type")
        if type(message.get("v")) is not int or message["v"] != 1 or kind not in CLIENT_TYPES:
            continue
        for hub in (sub.hub, call.hub, clients_hub, ping_hub):
            if kind in hub.handlers:
                connection = FakeConnection()
                if kind in {"input", "cols"}:
                    client, connection = socket_client()
                    getattr(client, f"handle_{kind}")(message)
                else:
                    await run_handler(hub, connection, message)
                assert [m["type"] for m in connection.sent] == ["error"], label
                assert connection.sent[0]["code"] == "bad_message", label
                refused += 1
    assert refused >= 15


@pytest.mark.parametrize(
    "message",
    [
        {"v": 1, "type": "topics"},
        {"v": 1, "type": "topics", "topics": "a.b"},
        {"v": 1, "type": "topics", "topics": [1]},
        {"v": 1, "type": "topics", "topics": [], "extra": 1},
        {"v": 1, "type": "topics", "topics": [], "packages": [{"name": "p"}]},
        {"v": 2, "type": "topics", "topics": []},
        {"type": "topics", "topics": []},
        {"v": 1, "type": "hello", "protocol": 1, "proxy": "1", "connection": "c"},
        {"v": 1, "type": "hello", "protocol": 2, "proxy": "1", "connection": "c", "topics": []},
        {"v": 1, "type": "output", "spans": [{"text": "x"}], "prompt": False, "record": "r"},
        {"v": 1, "type": "output", "spans": [], "prompt": 0, "record": "r"},
        {
            "v": 1,
            "type": "output",
            "spans": [{"text": "x", "fg": 256, "bg": None, "bold": False}],
            "prompt": False,
            "record": "r",
        },
        {"v": 1, "type": "snapshot", "topic": "t"},
        {"v": 1, "type": "update", "data": 1},
        {"v": 1, "type": "result", "id": "1", "ok": False, "reply": {"lines": [], "data": None}},
        {
            "v": 1,
            "type": "result",
            "id": "1",
            "ok": True,
            "reason": "failed",
            "reply": {"lines": [], "data": None},
        },
        {
            "v": 1,
            "type": "result",
            "id": "1",
            "ok": False,
            "reason": "nope",
            "reply": {"lines": [], "data": None},
        },
        {
            "v": 1,
            "type": "result",
            "id": "1",
            "ok": True,
            "reply": {"lines": [{"text": "x"}], "data": None},
        },
        {"v": 1, "type": "error", "code": "nope", "message": "m"},
        {"v": 1, "type": "error", "code": "bad_json"},
        {"v": 2, "type": "error", "code": "bad_json", "message": "m"},
        {"type": "error", "code": "view_only", "message": "m"},
        {"v": 1, "type": "pong"},
        {"v": 1, "type": "pong", "id": ""},
        {"v": 1, "type": "pong", "id": True},
        {"v": 1, "type": "pong", "id": "1", "extra": 1},
        {"v": 2, "type": "pong", "id": "1"},
    ],
)
def test_malformed_server_messages_fail_the_schema(message: dict[str, Any]) -> None:
    assert not valid(message)


def test_a_valid_sample_of_each_server_type_passes() -> None:
    span = {"text": "x", "fg": 1, "bg": None, "bold": True}
    samples: list[dict[str, Any]] = [
        {
            "v": 1,
            "type": "hello",
            "protocol": 1,
            "proxy": "1",
            "connection": "c",
            "topics": ["a.b"],
            "view_only": False,
        },
        {"v": 1, "type": "topics", "topics": ["a.b"]},
        {
            "v": 1,
            "type": "topics",
            "topics": [],
            "topic_hints": {"a.b": {"title": "AB"}},
            "packages": [{"name": "p", "version": "1"}],
        },
        {"v": 1, "type": "output", "spans": [span], "prompt": True, "record": "r"},
        {"v": 1, "type": "snapshot", "topic": "t", "data": None},
        {"v": 1, "type": "update", "topic": "t", "data": [1, {"a": 2}]},
        {"v": 1, "type": "snapshot", "topic": "t", "data": None, "unavailable": "No database."},
        {"v": 1, "type": "update", "topic": "t", "data": None, "unavailable": "Gone."},
        {"v": 1, "type": "result", "id": 1, "ok": True, "reply": {"lines": [[span]], "data": 3}},
        {
            "v": 1,
            "type": "result",
            "id": "1",
            "ok": False,
            "reason": "error",
            "reply": {"lines": [], "data": None},
        },
        {"v": 1, "type": "error", "code": "view_only", "message": "m", "for": "call", "id": 4},
        {"v": 1, "type": "error", "code": "topic_removed", "message": "m", "topic": "t"},
    ]
    for sample in samples:
        assert_valid(sample)


@pytest.mark.parametrize("kind", ["snapshot", "update"])
@pytest.mark.parametrize("unavailable", ["", 3, None, ["m"]])
def test_a_bad_unavailable_fails_the_schema(kind: str, unavailable: Any) -> None:
    assert not valid({"v": 1, "type": kind, "topic": "t", "data": None, "unavailable": unavailable})


async def test_unavailable_table_messages_are_valid() -> None:
    env = SubEnv()
    env.routes.add_provider(
        OWNER, "grid", env.snapshot, [{"name": "a", "label": "A"}], "table", None, str
    )
    connection = FakeConnection()
    env.hub.add(connection)  # type: ignore[arg-type]
    topic = "test.caller.grid"
    env.data = {"unavailable": "No database."}
    await run_handler(env.hub, connection, {"v": 1, "type": "subscribe", "topic": topic})
    env.listeners.notify(topic)
    await asyncio.sleep(0.1)
    assert [m["type"] for m in connection.sent] == ["snapshot", "update"]
    for message in connection.sent:
        assert message["unavailable"] == "No database."
        assert_valid(wire(message))


HINTED_HELLO: dict[str, Any] = {
    "v": 1,
    "type": "hello",
    "protocol": 1,
    "proxy": "1",
    "connection": "c",
    "topics": ["a.b"],
    "view_only": False,
    "topic_hints": {
        "a.b": {
            "title": "T",
            "fields": [{"name": "n", "label": "N"}],
            "countdown": ["n"],
            "open_on_change": True,
            "empty": "none",
        }
    },
}


def test_a_hello_with_topic_hints_is_valid() -> None:
    assert_valid(HINTED_HELLO)
    assert_valid({**HINTED_HELLO, "topic_hints": {}})


@pytest.mark.parametrize(
    "hints",
    [
        [],
        {"a.b": []},
        {"a.b": {"colour": "red"}},
        {"a.b": {"title": 5}},
        {"a.b": {"fields": [{"name": "n"}]}},
        {"a.b": {"fields": [{"name": "n", "label": "N", "x": 1}]}},
        {"a.b": {"countdown": "n"}},
        {"a.b": {"open_on_change": "yes"}},
        {"a.b": {"empty": 1}},
    ],
)
def test_a_malformed_topic_hints_is_invalid(hints: Any) -> None:
    assert not valid({**HINTED_HELLO, "topic_hints": hints})


async def test_a_live_hello_with_topic_hints_is_valid(live: Live) -> None:
    app = live.server._app
    assert app is not None
    app.routes.add_provider(
        OWNER, "hinted", lambda: [], None, "json", None, str, hints={"empty": "none"}
    )
    async with await live.open() as conn:
        hello = await receive(conn)
    assert hello["topic_hints"] == {"test.caller.hinted": {"empty": "none"}}
    assert_valid(hello)


# ---- hello view_only (#956)


def test_hello_view_only_is_true_for_a_view_only_session_and_false_otherwise() -> None:
    app = WebApp(PageStore(), sessions=SessionStore(), proxy_version="1")
    assert app.hello("c", view_only=True)["view_only"] is True
    assert app.hello("c", view_only=False)["view_only"] is False
    assert app.hello("c")["view_only"] is False


def test_the_schema_accepts_hello_view_only_true_and_false() -> None:
    assert_valid({**HINTED_HELLO, "view_only": True})
    assert_valid({**HINTED_HELLO, "view_only": False})


def test_a_hello_without_view_only_or_with_a_non_boolean_is_invalid() -> None:
    without = {k: v for k, v in HINTED_HELLO.items() if k != "view_only"}
    assert not valid(without)
    assert not valid({**HINTED_HELLO, "view_only": "yes"})


async def test_a_live_hello_reports_view_only_per_session(live: Live) -> None:
    async with await live.open() as conn:
        full = await receive(conn)
    assert full["view_only"] is False
    assert_valid(full)
    app = live.server._app
    assert app is not None
    live.sid = app.sessions.create(3600, view_only=True)
    async with await live.open() as conn:
        view = await receive(conn)
    assert view["view_only"] is True
    assert_valid(view)


# ---- replay messages (#931)

REPLAY_LINE = {"v": 1, "type": "output", "spans": [], "prompt": False, "record": "r"}


def test_replay_messages_are_valid() -> None:
    from bastproxy.plugins.core.web.libs._proxyclient import replay_messages

    for message in replay_messages([REPLAY_LINE, REPLAY_LINE]):
        assert_valid(wire(message))
    assert_valid({"v": 1, "type": "replay", "lines": []})


@pytest.mark.parametrize(
    "message",
    [
        {"v": 1, "type": "replay"},
        {"v": 1, "type": "replay", "lines": "x"},
        {"v": 1, "type": "replay", "lines": [{"v": 1, "type": "output"}]},
        {"v": 1, "type": "replay", "lines": [], "extra": 1},
        {"v": 2, "type": "replay", "lines": []},
    ],
)
def test_malformed_replay_messages_fail_the_schema(message: dict[str, Any]) -> None:
    assert not valid(message)


# ---- resumed flag (#940)


@pytest.mark.parametrize("resumed", [True, False])
def test_replay_resumed_flag_is_valid(resumed: bool) -> None:
    assert_valid({"v": 1, "type": "replay", "lines": [REPLAY_LINE], "resumed": resumed})
    assert_valid({"v": 1, "type": "replay", "lines": [], "resumed": resumed})


def test_replay_resumed_must_be_boolean() -> None:
    assert not valid({"v": 1, "type": "replay", "lines": [], "resumed": "yes"})


async def test_resumed_client_messages_are_valid() -> None:
    from bastproxy.plugins.core.web.libs._proxyclient import SocketClient

    class Sock:
        view_only = False

        def __init__(self) -> None:
            self.waited: list[dict[str, Any]] = []

        async def send_wait(self, message: dict[str, Any]) -> bool:
            self.waited.append(message)
            return False

    sock = Sock()
    client = SocketClient(sock, "1.2.3.4", "5")  # type: ignore[arg-type]
    client.resumed = True
    await client.write()
    assert sock.waited
    for message in sock.waited:
        assert_valid(wire(message))


PACKAGES_HELLO: dict[str, Any] = {
    "v": 1,
    "type": "hello",
    "protocol": 1,
    "proxy": "1",
    "connection": "c",
    "topics": [],
    "view_only": False,
}


def test_a_hello_with_packages_is_valid() -> None:
    assert_valid({**PACKAGES_HELLO, "packages": [{"name": "zzpkg970", "version": "1.2"}]})
    assert_valid(
        {
            **PACKAGES_HELLO,
            "packages": [{"name": "zzpkg970", "version": "1.2", "url": "https://example.com"}],
        }
    )


@pytest.mark.parametrize(
    "package",
    [
        {"name": "n"},
        {"version": "1"},
        {"name": "", "version": "1"},
        {"name": "n", "version": ""},
        {"name": "n" * 101, "version": "1"},
        {"name": "n", "version": "1" * 101},
        {"name": "n", "version": "1", "url": "https://" + "a" * 300},
        {"name": "n", "version": "1", "extra": 1},
        {"name": 1, "version": "1"},
    ],
)
def test_a_bad_package_fails_the_schema(package: dict[str, Any]) -> None:
    assert not valid({**PACKAGES_HELLO, "packages": [package]})


def test_packages_must_be_a_list() -> None:
    assert not valid({**PACKAGES_HELLO, "packages": {"name": "n", "version": "1"}})


def test_webapp_hello_adds_packages_only_when_there_are_some() -> None:
    package = {"name": "zzpkg970", "version": "1.2"}
    with_packages = WebApp(PageStore(), proxy_version="1", packages=lambda: [package])
    hello = wire(with_packages.hello("c"))
    assert hello["packages"] == [package]
    assert_valid(hello)
    empties: tuple[Any, ...] = (None, lambda: [])
    for packages in empties:
        hello = wire(WebApp(PageStore(), proxy_version="1", packages=packages).hello("c"))
        assert "packages" not in hello
        assert_valid(hello)


def test_webapp_hello_survives_a_bad_package_callable(caplog: pytest.LogCaptureFixture) -> None:
    def boom() -> list[dict[str, str]]:
        raise RuntimeError("bad")

    for packages in (boom, lambda: None, lambda: "x"):
        app = WebApp(PageStore(), proxy_version="1", packages=packages)  # type: ignore[arg-type]
        assert "packages" not in app.hello("c")


async def test_a_live_announcer_message_is_valid(live: Live) -> None:
    from bastproxy.plugins.core.web.libs._subscribe import TopicAnnouncer

    app_hub = live.server.sockets
    routes = RouteTable()
    routes.add_provider(
        OWNER, "hinted", lambda: [], None, "json", None, str, title="Hinted", hints={"empty": "x"}
    )
    announcer = TopicAnnouncer(app_hub, lambda: routes, lambda: [{"name": "p", "version": "1"}])
    async with await live.open() as conn:
        await receive(conn)
        announcer.changed()
        message = await receive(conn)
    assert message["type"] == "topics"
    assert message["topics"] == ["test.caller.hinted"]
    assert message["packages"] == [{"name": "p", "version": "1"}]
    assert_valid(message)


# ---- provider hint open_on_first_view (#1101)


def test_the_schema_hint_properties_match_the_provider_hint_keys() -> None:
    properties = SCHEMA["$defs"]["providerHints"]["properties"]
    assert set(properties) == set(PROVIDER_HINT_KEYS)


@pytest.mark.parametrize(
    "hints",
    [
        {"open_on_first_view": True},
        {"open_on_first_view": False},
        {"open_on_change": True, "open_on_first_view": False},
        {"open_on_change": False, "open_on_first_view": True},
        {"open_on_change": False, "open_on_first_view": False},
    ],
)
def test_the_schema_accepts_open_on_first_view(hints: dict[str, bool]) -> None:
    assert_valid({**HINTED_HELLO, "topic_hints": {"a.b": hints}})


@pytest.mark.parametrize(
    "hints",
    [
        {"open_on_first_view": "yes"},
        {"open_on_first_view": 1},
        {"open_on_change": True, "open_on_first_view": True},
    ],
)
def test_the_schema_refuses_a_bad_open_on_first_view(hints: dict[str, Any]) -> None:
    assert not valid({**HINTED_HELLO, "topic_hints": {"a.b": hints}})
