"""The web plugin's web.window.action.send api (#1103)."""

import logging
from typing import Any

import pytest

from bastproxy.libs import webview
from bastproxy.plugins.core.web.libs._window import window_action_message
from bastproxy.plugins.core.web.plugin._web import WebPlugin

from .test_web_plugin import stub as stub  # reason: reuse the fixture

OWNER = "plugins.test.caller"
TOPIC = "test.caller.win"


class Sink:
    def __init__(self) -> None:
        self.id = "c"
        self.view_only = False
        self.sent: list[dict[str, Any]] = []

    def send(self, message: dict[str, Any]) -> bool:
        self.sent.append(message)
        return True


@pytest.fixture
def sink(stub: Any) -> Sink:
    assert WebPlugin._api_web_provider_add(stub, OWNER, "win", lambda: []) == TOPIC
    sink = Sink()
    stub.server.sockets.add(sink)
    return sink


def act(stub: Any, *args: Any, owner: str = OWNER) -> bool:
    result: bool = WebPlugin._api_web_window_action(stub, owner, *args)
    return result


@pytest.mark.parametrize(
    ("action", "value"),
    [
        *[(a, None) for a in webview.WINDOW_ACTIONS_PLAIN],
        *[(a, None) for a in webview.WINDOW_ACTIONS_FLAG],
        ("shade", False),
        ("max_lines", 0),
        ("max_tabs", webview.MAX_WINDOW_TABS),
        ("position", "top_left"),
    ],
)
def test_each_action_returns_true_and_sends_exactly_that_message(
    stub: Any, sink: Sink, action: str, value: Any
) -> None:
    assert act(stub, TOPIC, action, value) is True
    assert sink.sent == [window_action_message(TOPIC, action, value)]


@pytest.mark.parametrize(
    ("owner", "topic", "action", "value", "why"),
    [
        ("plugins.other.plugin", TOPIC, "show", None, "calling plugin"),
        (OWNER, 5, "show", None, "calling plugin"),
        (OWNER, "test.caller.nope", "show", None, "calling plugin"),
        (OWNER, "test.other.win", "show", None, "calling plugin"),
        (OWNER, TOPIC, "explode", None, "action must be one of"),
        (OWNER, TOPIC, 3, None, "action must be one of"),
        (OWNER, TOPIC, "show", True, "takes no value"),
        (OWNER, TOPIC, "shade", "yes", "true, false or no value"),
        (OWNER, TOPIC, "max_lines", True, "whole number"),
        (OWNER, TOPIC, "max_lines", webview.MAX_WINDOW_LINES + 1, "whole number"),
        (OWNER, TOPIC, "max_tabs", None, "whole number"),
        (OWNER, TOPIC, "position", "middle", "position needs"),
    ],
)
def test_each_refusal_returns_false_sends_nothing_and_logs(
    stub: Any,
    sink: Sink,
    caplog: pytest.LogCaptureFixture,
    owner: str,
    topic: Any,
    action: Any,
    value: Any,
    why: str,
) -> None:
    with caplog.at_level(logging.ERROR):
        assert act(stub, topic, action, value, owner=owner) is False
    assert sink.sent == []
    assert any("window action" in r.getMessage() and why in r.getMessage() for r in caplog.records)


def test_another_plugins_topic_is_refused(
    stub: Any, sink: Sink, caplog: pytest.LogCaptureFixture
) -> None:
    stub.caller = "plugins.other.plugin"
    assert WebPlugin._api_web_provider_add(stub, "plugins.other.plugin", "mine", lambda: [])
    with caplog.at_level(logging.ERROR):
        assert act(stub, TOPIC, "show", owner="plugins.other.plugin") is False
    assert sink.sent == []


def test_true_with_no_socket_connected(stub: Any) -> None:
    assert WebPlugin._api_web_provider_add(stub, OWNER, "win", lambda: []) == TOPIC
    assert act(stub, TOPIC, "show") is True
