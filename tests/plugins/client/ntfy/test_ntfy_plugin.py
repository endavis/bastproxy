"""Tests for the ntfy plugin: settings, backend registration, send and test command (#591)."""

import asyncio
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from bastproxy.libs.net.ntfy import NtfyError
from bastproxy.plugins.client.ntfy.plugin import _ntfy
from bastproxy.plugins.client.ntfy.plugin._ntfy import NtfyPlugin

from .conftest import TOKEN, make_stub, run_test_command


def test_after_load_adds_settings_and_registers() -> None:
    stub = make_stub()
    added: dict[str, dict[str, object]] = {}
    registered: list[tuple[str, object]] = []

    def api(name: str) -> object:
        if name == "plugins.core.settings:setting.add":

            def add(
                plugin_id: str,
                setting: str,
                default: object,
                stype: object,
                help: str,
                **kw: object,
            ) -> None:
                added[setting] = {"default": default, **kw}

            return add
        if name == "plugins.core.notify:backend.register":
            return lambda owner, send: registered.append((owner, send))
        return MagicMock()

    stub.api.side_effect = api
    NtfyPlugin._phook_initialize(stub)
    assert set(added) == {"server", "topic", "token", "priority"}
    assert added["server"]["default"] == "https://ntfy.sh"
    assert added["topic"]["default"] == ""
    assert added["priority"]["default"] == 3
    assert added["token"].get("secret") is True
    assert added["topic"].get("secret") is True
    assert not any(added[n].get("secret") for n in ("server", "priority"))
    validator: Any = added["priority"]["validator"]
    assert validator(6) and not validator(5)
    assert registered == [("plugins.client.ntfy", stub._send)]


def test_send_uses_settings_and_priority_fallback() -> None:
    stub = make_stub(token=TOKEN, priority=4)
    NtfyPlugin._send(stub, "T", "M", None, ["x"])
    stub.publish.assert_called_once_with(
        "https://ntfy.example.test", "my_topic", "T", "M", 4, ["x"], TOKEN
    )
    stub.publish.reset_mock()
    NtfyPlugin._send(stub, "T", "M", 2, [])
    assert stub.publish.call_args.args[4] == 2


def test_test_command_without_topic() -> None:
    stub = make_stub(topic="")
    result = NtfyPlugin._command_test(stub)
    assert result.success is False
    assert result.message == ["The topic setting is not set: #bp.client.ntfy.set topic <name>"]
    assert stub.tasks == []


def test_test_command_success() -> None:
    stub = make_stub()
    result, sent = run_test_command(stub)
    assert result.success is True
    assert "ntfy.example.test" in result.message[0]
    assert sent == ["ntfy test notification sent"]
    assert stub.test_busy is False
    stub.publish.assert_called_once()


def test_test_command_failure_reported_and_busy_cleared() -> None:
    stub = make_stub()
    stub.publish.side_effect = NtfyError(
        "the ntfy server ntfy.example.test answered with HTTP status 403"
    )
    with patch.object(_ntfy, "log_to") as log:
        result, sent = run_test_command(stub)
    assert result.success is True
    assert sent == [
        "ntfy test failed: the ntfy server ntfy.example.test answered with HTTP status 403"
    ]
    assert stub.test_busy is False
    log.assert_called_once()


def test_test_command_busy_refuses() -> None:
    stub = make_stub()
    stub.test_busy = True
    result = NtfyPlugin._command_test(stub)
    assert result.success is False
    assert stub.tasks == []


def test_test_command_skips_client_on_shutdown() -> None:
    stub = make_stub()
    stub.api.shutdown = True
    result, sent = run_test_command(stub)
    assert result.success is True
    assert sent == []
    assert stub.test_busy is False


def test_test_task_clears_busy_even_on_cancel() -> None:
    stub = make_stub()
    stub.test_busy = True
    stub.publish.side_effect = KeyboardInterrupt  # not an Exception: propagates, busy still cleared
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(NtfyPlugin._test_task(stub, None))
    assert stub.test_busy is False
