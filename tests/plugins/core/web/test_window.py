"""The window_action server message: builder, broadcast, schema and a live socket (#1103)."""

import copy
import json
from typing import Any

import pytest

from bastproxy.libs import webview
from bastproxy.plugins.core.web.libs._window import broadcast, window_action_message
from bastproxy.plugins.core.web.libs._ws import SocketHub
from bastproxy.plugins.core.web.plugin._web import WebPlugin

from .conftest import get_request, http_get
from .schema_check import errors, is_valid, load_schema
from .test_web_plugin import stub as stub  # reason: reuse the fixture
from .test_web_providers_plugin import _recv
from .test_web_routes_plugin import _open_socket

SCHEMA = load_schema()
DEFS: dict[str, Any] = SCHEMA["$defs"]
OWNER = "plugins.test.caller"
TOPIC = "test.caller.win"

# every action with a value it takes (None: no value)
SAMPLES: list[tuple[str, Any]] = [
    *[(a, None) for a in webview.WINDOW_ACTIONS_PLAIN],
    *[(a, None) for a in webview.WINDOW_ACTIONS_FLAG],
    *[(a, flag) for a in webview.WINDOW_ACTIONS_FLAG for flag in (True, False)],
    ("max_lines", 0),
    ("max_lines", webview.MAX_WINDOW_LINES),
    ("max_tabs", 0),
    ("max_tabs", webview.MAX_WINDOW_TABS),
    *[("position", p) for p in webview.WINDOW_POSITIONS],
]


class FakeConnection:
    def __init__(self, view_only: bool = False) -> None:
        self.id = "conn1"
        self.view_only = view_only
        self.sent: list[dict[str, Any]] = []

    def send(self, message: dict[str, Any]) -> bool:
        self.sent.append(message)
        return True


def wire(message: dict[str, Any]) -> Any:
    return json.loads(json.dumps(message))


def test_the_vocabulary_covers_every_action_once() -> None:
    assert len(set(webview.WINDOW_ACTIONS)) == len(webview.WINDOW_ACTIONS)
    assert {name for name, _ in SAMPLES} == set(webview.WINDOW_ACTIONS)


def test_the_message_leaves_value_out_only_for_none() -> None:
    assert window_action_message(TOPIC, "show") == {
        "v": 1,
        "type": "window_action",
        "topic": TOPIC,
        "action": "show",
    }
    assert window_action_message(TOPIC, "shade", False)["value"] is False
    assert window_action_message(TOPIC, "max_lines", 0)["value"] == 0
    assert "value" not in window_action_message(TOPIC, "shade")


@pytest.mark.parametrize(("action", "value"), SAMPLES)
def test_each_message_validates_against_the_socket_schema(action: str, value: Any) -> None:
    assert webview.window_action_problem(action, value) is None
    message = wire(window_action_message(TOPIC, action, value))
    assert errors(SCHEMA, message) == []


def test_the_schema_enums_and_bounds_equal_the_webview_constants() -> None:
    variants = DEFS["window_action"]["oneOf"]
    by_action: dict[str, dict[str, Any]] = {}
    for variant in variants:
        action = variant["properties"]["action"]
        for name in action.get("enum", [action.get("const")]):
            by_action[name] = variant["properties"].get("value", {})
    assert set(by_action) == set(webview.WINDOW_ACTIONS)
    assert set(DEFS["windowPosition"]["enum"]) == set(webview.WINDOW_POSITIONS)
    assert by_action["max_lines"]["maximum"] == webview.MAX_WINDOW_LINES
    assert by_action["max_tabs"]["maximum"] == webview.MAX_WINDOW_TABS
    assert by_action["max_lines"]["minimum"] == by_action["max_tabs"]["minimum"] == 0
    for name in webview.WINDOW_ACTIONS_PLAIN:
        assert "value" not in by_action[name]
    for name in webview.WINDOW_ACTIONS_FLAG:
        assert by_action[name] == {"type": "boolean"}
    required_value = {
        v["properties"]["action"].get("const") for v in variants if "value" in v["required"]
    }
    assert required_value == {"max_lines", "max_tabs", "position"}


BAD_MESSAGES: list[tuple[str, dict[str, Any]]] = [
    ("value on a plain action", window_action_message(TOPIC, "show", True)),
    ("flag not a bool", window_action_message(TOPIC, "shade", 1)),
    ("count without value", window_action_message(TOPIC, "max_lines")),
    ("count over", window_action_message(TOPIC, "max_lines", webview.MAX_WINDOW_LINES + 1)),
    ("tabs over", window_action_message(TOPIC, "max_tabs", webview.MAX_WINDOW_TABS + 1)),
    ("count negative", window_action_message(TOPIC, "max_tabs", -1)),
    ("count bool", window_action_message(TOPIC, "max_lines", True)),
    ("position without value", window_action_message(TOPIC, "position")),
    ("bad position", window_action_message(TOPIC, "position", "middle")),
    ("unknown action", window_action_message(TOPIC, "explode")),
    ("empty topic", window_action_message("", "show")),
    ("extra field", {**window_action_message(TOPIC, "show"), "extra": 1}),
    ("no topic", {"v": 1, "type": "window_action", "action": "show"}),
]


@pytest.mark.parametrize(("label", "message"), BAD_MESSAGES, ids=[m[0] for m in BAD_MESSAGES])
def test_the_socket_schema_refuses_a_bad_message(label: str, message: dict[str, Any]) -> None:
    assert not is_valid(SCHEMA, wire(copy.deepcopy(message)))


def test_broadcast_reaches_every_connection_and_counts() -> None:
    hub = SocketHub()
    assert broadcast(hub, window_action_message(TOPIC, "show")) == 0
    full, view = FakeConnection(), FakeConnection(view_only=True)
    hub.add(full)  # type: ignore[arg-type]
    hub.add(view)  # type: ignore[arg-type]
    message = window_action_message(TOPIC, "hide")
    assert broadcast(hub, message) == 2
    assert full.sent == [message]
    assert view.sent == [message]


async def _socket(stub: Any, *, view_only: bool = False) -> Any:
    if not stub.server.sockets.count() and not getattr(stub, "_window_started", False):
        await stub._restart(0)
        stub._window_started = True
    origin = f"http://127.0.0.1:{stub.port}"
    stub.settings["publicurl"] = origin
    token = stub.logins.issue(view_only=view_only)
    _, headers, _ = await http_get(stub.port, get_request(f"/login/{token}"))
    sid = str(headers["set-cookie"].split(";")[0].split("=", 1)[1])
    conn = await _open_socket(stub, sid, origin)
    assert (await _recv(conn))["type"] == "hello"
    return conn


async def test_a_full_and_a_view_only_socket_both_receive_the_message(stub: Any) -> None:
    assert WebPlugin._api_web_provider_add(stub, OWNER, "win", lambda: []) == TOPIC
    full = await _socket(stub)
    view = await _socket(stub, view_only=True)
    assert WebPlugin._api_web_window_action(stub, OWNER, TOPIC, "max_lines", 0) is True
    for conn in (full, view):
        message = await _recv(conn)
        assert message == window_action_message(TOPIC, "max_lines", 0)
        assert errors(SCHEMA, message) == []
        await conn.close()
