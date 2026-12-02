"""Tests for the notices the proxy sends the other clients about a client's actions (#934)."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from bastproxy.plugins.core.proxy.plugin import _proxy
from bastproxy.plugins.core.proxy.plugin._proxy import ProxyPlugin

PID = "plugins.core.proxy"


class _Sent:
    """Capture the SendDataDirectlyToClient calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], list[str]]] = []

    def __call__(self, message: Any, clients: list[str] | None = None) -> MagicMock:
        self.calls.append(([str(line) for line in message], list(clients or [])))
        return MagicMock()


def _make(
    *,
    notices: bool = True,
    shutdown: bool = False,
    clients: dict[str, str] | None = None,
    record: dict[str, Any] | None = None,
) -> MagicMock:
    """Build a stub; clients maps uuid to one of "full", "view", "pending"."""
    stub = MagicMock()
    stub.plugin_id = PID
    stub.client_labels = {}
    states = clients or {}
    conns = {
        uuid: SimpleNamespace(conn_type="websocket", addr="::1", port=5000 + i)
        for i, uuid in enumerate(states)
    }

    def api(name: str) -> Any:
        if name == "plugins.core.settings:setting.get":
            return lambda _pid, _name: notices
        if name == "plugins.core.clients:client.list":
            return lambda uuid_only=False: list(states)
        if name == "plugins.core.clients:client.is.logged.in":
            return lambda uuid: states[uuid] != "pending"
        if name == "plugins.core.clients:client.is.view.client":
            return lambda uuid: states[uuid] == "view"
        if name == "plugins.core.clients:client.get":
            return lambda uuid: conns.get(uuid)
        if name == "plugins.core.events:event.current.record.get":
            return lambda: record
        raise AssertionError(name)

    stub.api = api
    stub.api.shutdown = shutdown
    stub._client_label = lambda uuid: ProxyPlugin._client_label(stub, uuid)
    stub._notify_clients = lambda text, actor=None: ProxyPlugin._notify_clients(stub, text, actor)
    stub._notify_actor = lambda action: ProxyPlugin._notify_actor(stub, action)
    return stub


@pytest.fixture
def sent() -> Any:
    capture = _Sent()
    with patch.object(_proxy, "SendDataDirectlyToClient", capture):
        yield capture


def test_notice_excludes_actor_view_and_pending_clients(sent: _Sent) -> None:
    stub = _make(clients={"a": "full", "b": "full", "v": "view", "p": "pending"})

    ProxyPlugin._notify_clients(stub, "hello", "a")

    assert len(sent.calls) == 1
    assert sent.calls[0][1] == ["b"]


def test_no_targets_sends_nothing(sent: _Sent) -> None:
    stub = _make(clients={"a": "full", "v": "view"})

    ProxyPlugin._notify_clients(stub, "hello", "a")

    assert sent.calls == []


def test_setting_off_sends_nothing(sent: _Sent) -> None:
    stub = _make(notices=False, clients={"a": "full", "b": "full"})

    ProxyPlugin._notify_clients(stub, "hello", "a")

    assert sent.calls == []


def test_shutdown_sends_nothing(sent: _Sent) -> None:
    stub = _make(shutdown=True, clients={"a": "full", "b": "full"})

    ProxyPlugin._notify_clients(stub, "hello", "a")

    assert sent.calls == []


def test_notices_setting_is_registered() -> None:
    stub = MagicMock()
    stub.plugin_id = PID
    adds: list[tuple[Any, ...]] = []

    def api(name: str) -> Any:
        if name == "plugins.core.settings:setting.add":
            return lambda *a, **k: adds.append(a)
        return MagicMock()

    stub.api.side_effect = api
    ProxyPlugin._phook_initialize(stub)

    assert any(a[1] == "clientnotices" and a[2] is True and a[3] is bool for a in adds)


def test_login_announces_ipv6_web_client_and_stores_label(sent: _Sent) -> None:
    stub = _make(clients={"a": "full", "b": "full"}, record={"client_uuid": "a"})

    ProxyPlugin._eventcb_notice_client_logged_in(stub)

    assert stub.client_labels == {"a": "web [::1]:5000"}
    assert sent.calls == [(["Client web [::1]:5000 logged in"], ["b"])]


def test_login_labels_an_ipv4_telnet_client(sent: _Sent) -> None:
    stub = _make(clients={"a": "full", "b": "full"}, record={"client_uuid": "a"})
    conn = SimpleNamespace(conn_type="telnet", addr="10.0.0.1", port=23)
    original = stub.api

    def api(name: str) -> Any:
        if name == "plugins.core.clients:client.get":
            return lambda _uuid: conn
        return original(name)

    api.shutdown = False  # type: ignore[attr-defined]
    stub.api = api

    ProxyPlugin._eventcb_notice_client_logged_in(stub)

    assert sent.calls == [(["Client telnet 10.0.0.1:23 logged in"], ["b"])]


def test_view_only_login_is_silent(sent: _Sent) -> None:
    # a view client logs in through the view-only event, which the proxy does not listen to
    registrations = ProxyPlugin._eventcb_notice_client_logged_in.event_registration
    assert [r["event_name"] for r in registrations] == ["ev_plugins.core.clients_client_logged_in"]
    assert sent.calls == []


def test_disconnect_announces_stored_label(sent: _Sent) -> None:
    stub = _make(clients={"b": "full"}, record={"client_uuid": "a"})
    stub.client_labels = {"a": "web 1.2.3.4:5"}

    ProxyPlugin._eventcb_notice_client_disconnected(stub)

    assert sent.calls == [(["Client web 1.2.3.4:5 disconnected"], ["b"])]
    assert stub.client_labels == {}


def test_disconnect_of_unlabelled_client_is_silent(sent: _Sent) -> None:
    stub = _make(clients={"b": "full"}, record={"client_uuid": "v"})

    ProxyPlugin._eventcb_notice_client_disconnected(stub)

    assert sent.calls == []


def test_setting_change_notice_names_actor_and_values(sent: _Sent) -> None:
    record = {
        "client_uuid": "a",
        "plugin": "plugins.core.proxy",
        "setting": "linelen",
        "old": "80",
        "new": "100",
    }
    stub = _make(clients={"a": "full", "b": "full"}, record=record)
    stub.client_labels = {"a": "telnet 1.2.3.4:5"}

    ProxyPlugin._eventcb_notice_setting_changed(stub)

    assert sent.calls == [
        (["Client telnet 1.2.3.4:5 changed plugins.core.proxy linelen from 80 to 100"], ["b"])
    ]


def test_setting_change_without_known_actor_uses_generic_name(sent: _Sent) -> None:
    record = {"client_uuid": None, "plugin": "p", "setting": "s", "old": "1", "new": "2"}
    stub = _make(clients={"b": "full"}, record=record)

    ProxyPlugin._eventcb_notice_setting_changed(stub)

    assert sent.calls == [(["A client changed p s from 1 to 2"], ["b"])]


def _command_stub(
    sent_stub: MagicMock, connection: Any, settings: dict[str, Any] | None = None
) -> MagicMock:
    values = settings if settings is not None else {"mudhost": "h", "mudport": 1}
    sent_stub.mud_connection = connection
    base = sent_stub.api

    def api(name: str) -> Any:
        if name == "plugins.core.settings:setting.get":
            return lambda pid, setting: values.get(setting, True)
        if name in ("libs.asynch:task.add", "plugins.core.commands:command.format"):
            return MagicMock()
        return base(name)

    api.shutdown = False  # type: ignore[attr-defined]
    sent_stub.api = api
    return sent_stub


def test_disconnect_command_notifies_others(sent: _Sent) -> None:
    stub = _make(clients={"a": "full", "b": "full"})
    stub.client_labels = {"a": "telnet 1.2.3.4:5"}
    connection = MagicMock(connected=True)
    _command_stub(stub, connection)

    with patch.object(_proxy, "get_output_client", return_value="a"):
        result = ProxyPlugin._command_disconnect(stub)

    assert result.success
    assert sent.calls == [(["Client telnet 1.2.3.4:5 disconnected the proxy from the mud"], ["b"])]


def test_disconnect_command_refusal_sends_nothing(sent: _Sent) -> None:
    stub = _make(clients={"a": "full", "b": "full"})
    _command_stub(stub, None)

    with patch.object(_proxy, "get_output_client", return_value="a"):
        ProxyPlugin._command_disconnect(stub)

    assert sent.calls == []


def test_connect_command_notifies_others(sent: _Sent) -> None:
    stub = _make(clients={"a": "full", "b": "full"})
    stub.client_labels = {"a": "telnet 1.2.3.4:5"}
    _command_stub(stub, None)

    with (
        patch.object(_proxy, "get_output_client", return_value="a"),
        patch.object(_proxy, "MudConnection"),
    ):
        result = ProxyPlugin._command_connect(stub)

    assert result.success
    assert sent.calls == [(["Client telnet 1.2.3.4:5 is connecting the proxy to the mud"], ["b"])]


@pytest.mark.parametrize("case", ["already_connected", "connecting", "missing_settings"])
def test_connect_command_refusals_send_nothing(sent: _Sent, case: str) -> None:
    stub = _make(clients={"a": "full", "b": "full"})
    settings = {"mudhost": "", "mudport": 0} if case == "missing_settings" else None
    connection = {
        "already_connected": MagicMock(connected=True),
        "connecting": MagicMock(connected=False, connecting=True),
        "missing_settings": None,
    }[case]
    _command_stub(stub, connection, settings)

    with patch.object(_proxy, "get_output_client", return_value="a"):
        ProxyPlugin._command_connect(stub)

    assert sent.calls == []


def test_connect_without_a_client_sends_nothing(sent: _Sent) -> None:
    stub = _make(clients={"b": "full"})
    _command_stub(stub, None)

    with (
        patch.object(_proxy, "get_output_client", return_value=None),
        patch.object(_proxy, "MudConnection"),
    ):
        ProxyPlugin._command_connect(stub)

    assert sent.calls == []


def test_setup_block_goes_only_to_the_client_that_logged_in(sent: _Sent) -> None:
    stub = _make(clients={"a": "full", "b": "full"}, record={"client_uuid": "a"})
    stub.mud_connection = None
    base_api = stub.api

    def api(name: str) -> Any:
        if name == "plugins.core.settings:setting.get":
            return lambda _pid, setting: "host" if setting == "mudhost" else 1
        if name.endswith(":ssc.proxypw.get") or name.endswith(":ssc.proxypwview.get"):
            return lambda quiet=False: "custom"
        if name.endswith(("preamble.color.get", "preamble.get", "command.format")):
            return lambda *_a, **_k: "x"
        return base_api(name)

    stub.api = api

    ProxyPlugin._eventcb_client_logged_in(stub)

    assert len(sent.calls) == 1
    assert sent.calls[0][1] == ["a"]


def _resuming(stub: MagicMock, uuid: str) -> None:
    original = stub.api

    def api(name: str) -> Any:
        if name == "plugins.core.clients:client.get":
            return lambda _uuid: SimpleNamespace(
                conn_type="websocket", addr="::1", port=5000, resuming=_uuid == uuid
            )
        return original(name)

    api.shutdown = False  # type: ignore[attr-defined]
    stub.api = api


def test_resuming_client_gets_no_setup_block(sent: _Sent) -> None:
    stub = _make(clients={"a": "full", "b": "full"}, record={"client_uuid": "a"})
    stub.mud_connection = None
    _resuming(stub, "a")

    ProxyPlugin._eventcb_client_logged_in(stub)

    assert sent.calls == []


def test_resuming_client_is_not_announced_but_its_disconnect_is(sent: _Sent) -> None:
    stub = _make(clients={"a": "full", "b": "full"}, record={"client_uuid": "a"})
    _resuming(stub, "a")

    ProxyPlugin._eventcb_notice_client_logged_in(stub)

    assert sent.calls == []
    assert stub.client_labels == {"a": "web [::1]:5000"}
    ProxyPlugin._eventcb_notice_client_disconnected(stub)
    assert sent.calls == [(["Client web [::1]:5000 disconnected"], ["b"])]


def test_unknown_resume_id_client_gets_the_setup_block(sent: _Sent) -> None:
    stub = _make(clients={"a": "full", "b": "full"}, record={"client_uuid": "a"})
    stub.mud_connection = None
    base_api = stub.api

    def api(name: str) -> Any:
        if name == "plugins.core.settings:setting.get":
            return lambda _pid, setting: "host" if setting == "mudhost" else 1
        if name.endswith(":ssc.proxypw.get") or name.endswith(":ssc.proxypwview.get"):
            return lambda quiet=False: "custom"
        if name.endswith(("preamble.color.get", "preamble.get", "command.format")):
            return lambda *_a, **_k: "x"
        return base_api(name)

    stub.api = api
    _resuming(stub, "nobody")

    ProxyPlugin._eventcb_client_logged_in(stub)

    assert len(sent.calls) == 1
    assert sent.calls[0][1] == ["a"]


def test_unknown_resume_id_client_is_announced_to_the_others(sent: _Sent) -> None:
    stub = _make(clients={"a": "full", "b": "full"}, record={"client_uuid": "a"})
    _resuming(stub, "nobody")

    ProxyPlugin._eventcb_notice_client_logged_in(stub)

    assert sent.calls == [(["Client web [::1]:5000 logged in"], ["b"])]
