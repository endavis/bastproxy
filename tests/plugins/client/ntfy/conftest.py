"""Shared stand-ins for the ntfy plugin tests (#591)."""

import asyncio
from typing import Any
from unittest.mock import MagicMock, patch

from bastproxy.plugins.client.ntfy.plugin import _ntfy
from bastproxy.plugins.client.ntfy.plugin._ntfy import NtfyPlugin

TOKEN = "tk_SECRET_591_do_not_leak"


def make_stub(**settings: Any) -> MagicMock:
    """A stand-in NtfyPlugin with settings and a task list."""
    values: dict[str, Any] = {
        "server": "https://ntfy.example.test",
        "topic": "my_topic",
        "token": "",
        "priority": 3,
    }
    values.update(settings)
    stub = MagicMock()
    stub.plugin_id = "plugins.client.ntfy"
    stub.api.shutdown = False
    stub.test_busy = False
    stub.publish = MagicMock()
    stub.settings = values
    tasks: list[Any] = []
    stub.tasks = tasks

    def api(name: str) -> Any:
        if name == "plugins.core.settings:setting.get":
            return lambda plugin_id, setting: values[setting]
        if name == "plugins.core.commands:command.format":
            return lambda plugin_id, command: f"#bp.client.ntfy.{command}"
        if name == "libs.asynch:task.add":
            return lambda coro, taskname: tasks.append(coro)
        return MagicMock()

    stub.api.side_effect = api
    stub._setting.side_effect = lambda name: NtfyPlugin._setting(stub, name)
    stub._send.side_effect = lambda *a: NtfyPlugin._send(stub, *a)
    stub._test_task.side_effect = lambda client: NtfyPlugin._test_task(stub, client)
    return stub


def run_test_command(stub: MagicMock) -> tuple[Any, list[str]]:
    """Run the test command and its task; return the result and the text sent to the client."""
    sent: list[str] = []
    with (
        patch.object(_ntfy, "get_output_client", return_value="client1"),
        patch.object(_ntfy, "SendDataDirectlyToClient") as send,
        patch.object(_ntfy, "NetworkData", side_effect=lambda lines, owner_id: lines),
    ):
        send.side_effect = lambda data, clients: lambda: sent.extend(data)
        result = NtfyPlugin._command_test(stub)
        for task in stub.tasks:
            asyncio.run(task)
    return result, sent
