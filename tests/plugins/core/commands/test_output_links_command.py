"""A command reply keeps the links of a linked line through formatting (#960)."""

from typing import Any
from unittest.mock import MagicMock

import pytest

from bastproxy.libs import argp
from bastproxy.libs.outputlink import LinkedText, OutputLink, link_line
from bastproxy.plugins.core.commands import CommandResult
from bastproxy.plugins.core.commands.libs import _command
from bastproxy.plugins.core.commands.libs._command import CommandClass

INDENT = 3


def test_format_return_message_keeps_the_anchors_of_a_linked_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values: dict[str, Any] = {
        "plugins.core.proxy:line.length.get": lambda: 50,
        "plugins.core.settings:setting.get": lambda _pid, key: key == "simple_output",
        "plugins.core.proxy:preamble.color.get": lambda: "@x",
        "plugins.core.commands:command.indent.get": lambda: 0,
        "plugins.core.commands:command.line.length.get": lambda: 50,
        "plugins.core.commands:output.indent.get": lambda: INDENT,
        "plugins.core.commands:command.format": lambda plugin_id, cmd: f"{plugin_id}.{cmd}",
        "plugins.core.utils:string.center.colored": lambda text, *_a, **_k: text,
    }
    api_cls = MagicMock()
    api_cls.return_value.side_effect = lambda name: values.get(name, MagicMock())
    monkeypatch.setattr(_command, "API", api_cls)
    monkeypatch.setattr(_command, "CmdArgsRecord", lambda owner, data, **kw: dict(data))
    linked = link_line("Go to ", OutputLink("room 12", "x.goto", ["12"]))
    parser = argp.ArgumentParser(add_help=False)
    parser.add_argument("-h", "--help", action="store_true")
    command = CommandClass(
        "plugins.test.a", "x", lambda: CommandResult(True, [linked]), parser, preamble=False
    )

    formatted = command.format_return_message([linked, "plain"])

    (reply,) = [line for line in formatted if str(line).strip() == "Go to room 12"]
    assert isinstance(reply, LinkedText)
    assert reply == " " * INDENT + str(linked)
    assert reply.links == linked.links
    (plain,) = [line for line in formatted if str(line).strip() == "plain"]
    assert not isinstance(plain, LinkedText)
