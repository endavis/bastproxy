"""Tests for the client type and IPv6 address in client log lines (#928)."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from bastproxy.plugins.core.clients.plugin._clients import ClientPlugin

PID = "plugins.core.clients"
MODULE = "bastproxy.plugins.core.clients.plugin._clients"


def _client(addr: str, conn_type: str | None, **kwargs: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "uuid": "abc123",
        "addr": addr,
        "port": 4242,
        "view_only": False,
        "state": {"logged in": False},
        "term_type": "xterm",
        "connected_length": "1m",
        "idle": "7s",
        "lines_sent": 1,
        "lines_received": 1,
        "bytes_sent": 1,
        "bytes_received": 1,
        "telnet_options": lambda: ([], []),
    }
    if conn_type is not None:
        values["conn_type"] = conn_type
    values.update(kwargs)
    return SimpleNamespace(**values)


def _stub(client: SimpleNamespace) -> MagicMock:
    stub = MagicMock()
    stub.plugin_id = PID
    stub.clients = {client.uuid: client}

    def api(name: str) -> Any:
        if "header" in name:
            return lambda title: [f"== {title} =="]
        return lambda *a, **k: None

    stub.api = api
    return stub


def _logged(call: Any) -> str:
    args = call.args
    return str(args[0]) % tuple(args[1:])


CASES = [
    ("10.0.0.5", "telnet", "telnet", "10.0.0.5:4242"),
    ("10.0.0.5", "websocket", "web", "10.0.0.5:4242"),
    ("2001:db8::7", "telnet", "telnet", "[2001:db8::7]:4242"),
    ("2001:db8::7", "websocket", "web", "[2001:db8::7]:4242"),
]


@pytest.mark.parametrize(("addr", "conn_type", "label", "shown"), CASES)
def test_login_log_line(addr: str, conn_type: str, label: str, shown: str) -> None:
    client = _client(addr, conn_type)
    with patch(f"{MODULE}.get_logger") as get_logger:
        ClientPlugin._api_client_logged_in_set(_stub(client), "abc123")
    line = _logged(get_logger.return_value.warning.call_args)
    assert line == f"Client abc123 ({label}) logged in from {shown}"


@pytest.mark.parametrize(("addr", "conn_type", "label", "shown"), CASES)
def test_view_only_login_log_line(addr: str, conn_type: str, label: str, shown: str) -> None:
    client = _client(addr, conn_type)
    with patch(f"{MODULE}.get_logger") as get_logger:
        ClientPlugin._api_client_logged_in_set_view_only(_stub(client), "abc123")
    line = _logged(get_logger.return_value.warning.call_args)
    assert line == f"View Client abc123 ({label}) logged in from {shown}"


@pytest.mark.parametrize(("addr", "conn_type", "label", "shown"), CASES)
def test_disconnect_log_line(addr: str, conn_type: str, label: str, shown: str) -> None:
    client = _client(addr, conn_type)
    with patch(f"{MODULE}.get_logger") as get_logger:
        ClientPlugin._api_client_remove(_stub(client), client)
    line = _logged(get_logger.return_value.warning.call_args)
    assert line == f"Client abc123 ({label}) disconnected {shown}"


def test_missing_conn_type_logs_a_dash() -> None:
    client = _client("10.0.0.5", None)
    with patch(f"{MODULE}.get_logger") as get_logger:
        ClientPlugin._api_client_logged_in_set(_stub(client), "abc123")
    assert "(-)" in _logged(get_logger.return_value.warning.call_args)


def test_details_header_brackets_ipv6_and_type_row_stays_raw() -> None:
    client = _client("2001:db8::7", "websocket")
    lines = ClientPlugin._api_client_list_details(_stub(client))
    assert lines[0] == "== Client [2001:db8::7]:4242 =="
    assert any(line.startswith("Type") and line.endswith(": websocket") for line in lines)


@pytest.mark.parametrize(("flag", "expected"), [(True, True), (False, False), (None, False)])
def test_remove_passes_logged_out_in_the_event(flag: bool | None, expected: bool) -> None:
    extra = {} if flag is None else {"logged_out": flag}
    client = _client("10.0.0.5", "websocket", **extra)
    stub = _stub(client)
    raised: list[tuple[str, dict[str, Any]]] = []
    base = stub.api

    def api(name: str) -> Any:
        if name == "plugins.core.events:event.raise":
            return lambda event, event_args: raised.append((event, event_args))
        return base(name)

    stub.api = api
    with patch(f"{MODULE}.get_logger"):
        ClientPlugin._api_client_remove(stub, client)

    assert raised == [
        (f"ev_{PID}_client_disconnected", {"client_uuid": "abc123", "logged_out": expected})
    ]
