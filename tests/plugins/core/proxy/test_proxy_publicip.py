"""Tests for the public IP command, its info line and its setting (#990)."""

import asyncio
import datetime
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from bastproxy.libs.net.publicip import PublicIPError
from bastproxy.plugins.core.proxy.plugin import _proxy
from bastproxy.plugins.core.proxy.plugin._proxy import ProxyPlugin

WHEN = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)


def make_stub(url: str = "https://example.test/ip", refresh: bool = False) -> MagicMock:
    stub = MagicMock()
    stub.public_ip = None
    stub.mud_connection = None
    stub.api.proxy_start_time = None
    stub.public_ip_busy = False
    stub.public_ip_error = None
    stub.plugin_id = "plugins.core.proxy"
    stub.api.time_format = "%Y-%m-%d %H:%M:%S"
    stub.api.shutdown = False
    tasks: list[Any] = []
    stub.tasks = tasks

    def api(name: str) -> Any:
        if name == "plugins.core.commands:command.current.args.get":
            return lambda: {"refresh": refresh}
        if name == "plugins.core.settings:setting.get":
            return lambda plugin_id, setting: url
        if name == "plugins.core.commands:command.format":
            return lambda plugin_id, command: f"#bp.core.proxy.{command}"
        if name == "libs.asynch:task.add":
            return lambda coro, taskname: tasks.append(coro)
        return MagicMock()

    stub.api.side_effect = api
    stub._public_ip_text.side_effect = lambda: ProxyPlugin._public_ip_text(stub)
    stub._public_ip_task.side_effect = lambda url, client: ProxyPlugin._public_ip_task(
        stub, url, client
    )
    return stub


def run_lookup(stub: MagicMock, fetch: Any) -> list[Any]:
    """Run the command, then its task with ``fetch``; return what was sent to the client."""
    stub.public_ip_fetch = fetch
    sent: list[Any] = []
    with (
        patch.object(_proxy, "get_output_client", return_value="client1"),
        patch.object(_proxy, "SendDataDirectlyToClient") as send,
        patch.object(_proxy, "NetworkData", side_effect=lambda lines, owner_id: lines),
    ):
        send.side_effect = lambda data, clients: lambda: sent.append((data, clients))
        result = ProxyPlugin._command_publicip(stub)
        assert result.success is True
        assert len(stub.tasks) == 1
        asyncio.run(stub.tasks[0])
    return sent


def sent_text(sent: list[Any]) -> str:
    assert len(sent) == 1
    return " ".join(sent[0][0])


def test_lookup_success_caches_and_tells_client() -> None:
    stub = make_stub()
    seen: list[str] = []

    def fetch(url: str) -> str:
        seen.append(url)
        return "203.0.113.7"

    sent = run_lookup(stub, fetch)
    assert seen == ["https://example.test/ip"]
    assert stub.public_ip[0] == "203.0.113.7"
    assert stub.public_ip_busy is False
    assert sent[0][1] == ["client1"]
    assert "203.0.113.7" in sent_text(sent)


def test_command_reports_lookup_started() -> None:
    stub = make_stub()
    with patch.object(_proxy, "get_output_client", return_value="client1"):
        result = ProxyPlugin._command_publicip(stub)
    assert result.success is True
    assert "https://example.test/ip" in result.message[0]
    assert stub.public_ip_busy is True
    stub.tasks[0].close()


def test_cached_value_makes_no_lookup() -> None:
    stub = make_stub()
    stub.public_ip = ("203.0.113.7", WHEN)
    result = ProxyPlugin._command_publicip(stub)
    assert result.success is True
    assert "203.0.113.7" in result.message[0]
    assert "2026-01-02 03:04:05" in result.message[0]
    assert stub.tasks == []


def test_refresh_looks_up_again() -> None:
    stub = make_stub(refresh=True)
    stub.public_ip = ("203.0.113.7", WHEN)
    run_lookup(stub, lambda url: "198.51.100.9")
    assert stub.public_ip[0] == "198.51.100.9"
    assert stub.public_ip[1] != WHEN


@pytest.mark.parametrize(
    "error",
    [
        "x did not reply with an IP address",
        "x did not answer within 5 seconds",
        "x answered with HTTP status 500",
    ],
)
def test_failed_lookup_keeps_cache_and_tells_client(error: str) -> None:
    stub = make_stub(refresh=True)
    stub.public_ip = ("203.0.113.7", WHEN)

    def fetch(url: str) -> str:
        raise PublicIPError(error)

    sent = run_lookup(stub, fetch)
    assert stub.public_ip == ("203.0.113.7", WHEN)
    assert stub.public_ip_busy is False
    assert error in sent_text(sent)
    assert "failed" in sent_text(sent)


def test_disabled_setting_is_an_error_and_starts_nothing() -> None:
    stub = make_stub(url="", refresh=True)
    stub.public_ip = ("203.0.113.7", WHEN)
    result = ProxyPlugin._command_publicip(stub)
    assert result.success is False
    assert "publicipurl" in result.message[0]
    assert stub.tasks == []
    assert stub.public_ip == ("203.0.113.7", WHEN)


def test_second_lookup_while_one_runs_is_refused() -> None:
    stub = make_stub()
    stub.public_ip_busy = True
    result = ProxyPlugin._command_publicip(stub)
    assert result.success is False
    assert stub.tasks == []


def info_line(stub: MagicMock) -> str:
    """Return the Public IP info line, asserting that info makes no fetch and no task."""
    stub._public_ip_text.side_effect = None
    stub._public_ip_text.return_value = ProxyPlugin._public_ip_text(stub)
    result = ProxyPlugin._command_info(stub)
    stub.public_ip_fetch.assert_not_called()
    assert stub.tasks == []
    lines = [line for line in result.message if "Public IP" in line]
    assert len(lines) == 1
    return str(lines[0])


def test_info_line_looking_up_and_makes_no_fetch() -> None:
    stub = make_stub()
    assert ProxyPlugin._public_ip_text(stub) == "looking up…"
    assert "looking up…" in info_line(stub)


def test_info_line_looking_up_while_retry_runs_after_failure() -> None:
    stub = make_stub()
    stub.public_ip_error = "boom"
    stub.public_ip_busy = True
    assert ProxyPlugin._public_ip_text(stub) == "looking up…"


def test_info_line_lookup_failed_with_reason() -> None:
    stub = make_stub()
    stub.public_ip_error = "x did not answer within 5 seconds"
    expected = (
        "lookup failed: x did not answer within 5 seconds (#bp.core.proxy.publicip -r to retry)"
    )
    assert ProxyPlugin._public_ip_text(stub) == expected
    assert expected in info_line(stub)


def test_info_line_disabled_when_url_empty() -> None:
    stub = make_stub(url="")
    assert ProxyPlugin._public_ip_text(stub) == "disabled (publicipurl is empty)"
    assert "disabled (publicipurl is empty)" in info_line(stub)


def test_info_line_shows_cached_value() -> None:
    stub = make_stub()
    stub.public_ip = ("2001:db8::1", WHEN)
    stub._public_ip_text.side_effect = None
    stub._public_ip_text.return_value = ProxyPlugin._public_ip_text(stub)
    result = ProxyPlugin._command_info(stub)
    lines = [line for line in result.message if "Public IP" in line]
    assert len(lines) == 1
    assert "2001:db8::1" in lines[0]
    assert "2026-01-02 03:04:05" in lines[0]
    assert stub.tasks == []


def test_startup_handler_starts_background_lookup() -> None:
    stub = make_stub()
    ProxyPlugin._eventcb_proxy_ready(stub)
    assert stub.public_ip_busy is True
    assert len(stub.tasks) == 1
    sent = run_task(stub, lambda url: "203.0.113.7")
    assert sent == []
    assert stub.public_ip[0] == "203.0.113.7"
    assert stub.public_ip_busy is False


def run_task(stub: MagicMock, fetch: Any) -> list[Any]:
    stub.public_ip_fetch = fetch
    with (
        patch.object(_proxy, "get_output_client", return_value="client1"),
        patch.object(_proxy, "SendDataDirectlyToClient") as send,
    ):
        asyncio.run(stub.tasks[0])
    return list(send.call_args_list)


def test_startup_handler_does_nothing_when_url_empty() -> None:
    stub = make_stub(url="")
    ProxyPlugin._eventcb_proxy_ready(stub)
    assert stub.tasks == []
    assert stub.public_ip_busy is False


def test_startup_handler_does_nothing_when_busy() -> None:
    stub = make_stub()
    stub.public_ip_busy = True
    ProxyPlugin._eventcb_proxy_ready(stub)
    assert stub.tasks == []


def test_failure_is_stored_and_logged_once_then_cleared_on_success(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stub = make_stub()
    ProxyPlugin._eventcb_proxy_ready(stub)

    def fetch(url: str) -> str:
        raise PublicIPError("x answered with HTTP status 500")

    with caplog.at_level("WARNING"):
        run_task(stub, fetch)
    assert stub.public_ip_error == "x answered with HTTP status 500"
    assert stub.public_ip is None
    assert stub.public_ip_busy is False
    records = [r for r in caplog.records if "HTTP status 500" in r.getMessage()]
    assert len(records) == 1
    assert records[0].levelname == "WARNING"

    stub.tasks.clear()
    ProxyPlugin._eventcb_proxy_ready(stub)
    run_task(stub, lambda url: "203.0.113.7")
    assert stub.public_ip_error is None


def setting_changed(stub: MagicMock, setting: str, new: str) -> None:
    record = {
        "plugin": "plugins.core.proxy",
        "setting": setting,
        "old": "old",
        "new": new,
        "client_uuid": "c1",
    }
    inner = stub.api.side_effect

    def api(name: str) -> Any:
        if name == "plugins.core.events:event.current.record.get":
            return lambda: record
        return inner(name)

    stub.api.side_effect = api
    ProxyPlugin._eventcb_notice_setting_changed(stub)


def test_url_change_clears_cache() -> None:
    stub = make_stub()
    stub.public_ip = ("203.0.113.7", WHEN)
    stub.public_ip_error = "old failure"
    setting_changed(stub, "publicipurl", "https://other.test/ip")
    assert stub.public_ip is None
    assert stub.public_ip_error is None


def test_other_setting_or_empty_url_keeps_cache() -> None:
    stub = make_stub()
    stub.public_ip = ("203.0.113.7", WHEN)
    setting_changed(stub, "retained_trees", "5")
    setting_changed(stub, "publicipurl", "")
    assert stub.public_ip == ("203.0.113.7", WHEN)
