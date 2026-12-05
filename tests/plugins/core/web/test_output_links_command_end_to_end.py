"""A command's linked line reaches the web client as a link, the way a client runs it (#963)."""

from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

import pytest

from bastproxy.libs import argp
from bastproxy.libs.api import API
from bastproxy.libs.outputlink import OutputLink, link_line
from bastproxy.libs.records import NetworkData, NetworkDataLine
from bastproxy.plugins.core.commands import CommandResult
from bastproxy.plugins.core.commands.libs import _command
from bastproxy.plugins.core.commands.libs._command import CommandClass
from bastproxy.plugins.core.commands.plugin import _commands
from bastproxy.plugins.core.commands.plugin._commands import CommandLookup, CommandsPlugin
from bastproxy.plugins.core.web.libs._proxyclient import output_payload

from .test_output_links import env  # noqa: F401 # the fixture, used by name
from .test_proxyclient import env as base_env  # noqa: F401 # the fixture env builds on

pytestmark = pytest.mark.usefixtures("env")

PID = "plugins.test.made"
GREET = {"command": "test.made.greet", "args": ["Ann"]}


def _command_api(simple: bool) -> Callable[[str], Callable[..., Any]]:
    values: dict[str, Any] = {
        "plugins.core.settings:setting.get": lambda _pid, key: {
            "simple_output": simple,
            "include_date": False,
            "header_color": "@B",
        }[key],
        "plugins.core.proxy:line.length.get": lambda: 60,
        "plugins.core.proxy:preamble.color.get": lambda: "@x",
        "plugins.core.commands:command.indent.get": lambda: 2,
        "plugins.core.commands:command.line.length.get": lambda: 50,
        "plugins.core.commands:output.indent.get": lambda: 3,
        "plugins.core.commands:command.format": lambda plugin_id, cmd: f"{plugin_id}.{cmd}",
        "plugins.core.utils:string.center.colored": lambda text, *_a, **_k: text,
    }
    return lambda name: values.get(name, MagicMock())


def _greet_line() -> Any:
    return link_line("Click to greet ", OutputLink("@GAnn@w", "test.made.greet", ["Ann"]))


def _run_as_a_client(monkeypatch: pytest.MonkeyPatch, simple: bool) -> list[NetworkDataLine]:
    """Run a command that returns a linked line through the client input path."""
    api_cls = MagicMock()
    api_cls.return_value.side_effect = _command_api(simple)
    monkeypatch.setattr(_command, "API", api_cls)
    monkeypatch.setattr(_command, "CmdArgsRecord", lambda owner, data, **kw: dict(data))
    parser = argp.ArgumentParser(add_help=False)
    parser.add_argument("-h", "--help", action="store_true")
    command = CommandClass(
        PID, "links", lambda: CommandResult(True, [_greet_line(), "plain"]), parser
    )
    sender = MagicMock()
    monkeypatch.setattr(_commands, "SendDataDirectlyToClient", sender)
    record: Any = MagicMock()
    record.__getitem__.side_effect = lambda key: {
        "client_id": "c1",
        "showinhistory": True,
        "line": MagicMock(line="#bp.test.made.links"),
    }[key]
    stub = MagicMock()
    stub.plugin_id = "plugins.core.commands"
    stub.api = lambda name: lambda: record
    stub.find_command.return_value = CommandLookup(command, "", True, "", [])

    CommandsPlugin.run_internal_command_from_event(stub)

    sent = sender.call_args_list[-1].args[0]
    assert isinstance(sent, NetworkData)
    return list(sent)


@pytest.mark.parametrize("simple", [False, True], ids=["default format", "simple_output"])
def test_a_command_link_reaches_the_web_payload(
    monkeypatch: pytest.MonkeyPatch, simple: bool
) -> None:
    lines = _run_as_a_client(monkeypatch, simple)

    (linked,) = [line for line in lines if "Click to greet" in str(line.line)]
    assert linked.internal
    assert linked.links
    linked.format()
    spans = output_payload(API("test963"), linked)["spans"]
    assert [s["link"] for s in spans if "link" in s] == [
        {**GREET, "hint": "#bp.test.made.greet Ann"}
    ]
    assert [s["text"] for s in spans if "link" in s] == ["Ann"]
    (plain,) = [line for line in lines if str(line.line).strip() == "plain"]
    assert not plain.links
