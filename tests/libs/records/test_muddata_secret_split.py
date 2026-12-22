"""A line with a secret argument, or typed with echo off, is not split on the separator (#1116).

The lines go through the real record pipeline. The commands plugin answers through its real
secret-offset lookup, built over stand-in command tables.
"""

from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import MagicMock

import pytest

from bastproxy.libs.api import API
from bastproxy.libs.records.rtypes.muddata import ProcessDataToMud
from bastproxy.libs.records.rtypes.networkdata import NetworkData, NetworkDataLine
from bastproxy.plugins.core.commands.libs import _command
from tests.plugins.core.commands.test_command_secret_offset import _make_command, _plugin

from .conftest import FakeConnection, StandIns

PW = "#bp.core.proxy.mudpw"

pytestmark = pytest.mark.usefixtures("split_regex")


@pytest.fixture(autouse=True)
def commands_api(plugin_stand_ins: StandIns, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Register the real secret-offset lookup and the prefix the way the commands plugin does."""
    monkeypatch.setattr(_command, "API", MagicMock())
    monkeypatch.setattr(_command, "CmdArgsRecord", lambda owner, data, **kw: dict(data))
    plugin = _plugin(
        {
            "mudpw": _make_command("mudpw", secret_args=True),
            "info": _make_command("info"),
            "literal": _make_command("literal"),
        }
    )
    funcs: dict[str, Callable[..., Any]] = {
        "plugins.core.commands:command.prefix.get": lambda: "#bp",
        "plugins.core.commands:command.secret.offset.get": plugin._api_command_secret_offset_get,
    }
    saved = {name: API._class_api.get(name) for name in funcs}
    api = API("test1116")
    for full_name, func in funcs.items():
        top, name = full_name.split(":")
        api.add(top, name, func, force=True, description="stand-in")
    plugin_stand_ins.connection = FakeConnection()
    try:
        yield
    finally:
        for full_name, item in saved.items():
            if item is None:
                API._class_api.pop(full_name, None)
            else:
                API._class_api[full_name] = item


def _split(text: str, *, mask_log: bool = False) -> list[str]:
    line = NetworkDataLine(text, originated="client")
    line.mask_log = mask_log
    message = NetworkData([line])
    ProcessDataToMud(message).seperate_commands()
    return [str(item.line) for item in message]


def test_a_secret_argument_takes_the_rest_of_the_line() -> None:
    assert _split(f"say one|{PW} a|b") == ["say one", f"{PW} a|b"]


def test_text_before_the_declaring_command_still_stacks() -> None:
    assert _split(f"say one|say two|{PW} a|b|c") == ["say one", "say two", f"{PW} a|b|c"]


def test_a_line_that_starts_with_the_declaring_command_is_whole() -> None:
    assert _split(f"{PW} a|say b") == [f"{PW} a|say b"]


def test_a_doubled_separator_in_the_argument_is_left_as_typed() -> None:
    assert _split(f"{PW} a||b|c") == [f"{PW} a||b|c"]


def test_ordinary_commands_stack_as_before() -> None:
    assert _split("say a|say b|say c") == ["say a", "say b", "say c"]
    assert _split("#bp.core.proxy.info|#bp.core.proxy.info") == [
        "#bp.core.proxy.info",
        "#bp.core.proxy.info",
    ]
    assert _split("#bp.core.proxy.literal x|say y") == ["#bp.core.proxy.literal x", "say y"]


def test_a_declaring_command_without_an_argument_still_stacks() -> None:
    assert _split(f"{PW}|say b") == [PW, "say b"]


def test_a_masked_line_is_not_split() -> None:
    assert _split("pass|word", mask_log=True) == ["pass|word"]
    assert _split(f"{PW} a|b", mask_log=True) == [f"{PW} a|b"]


def test_a_masked_line_reaches_the_mud_as_typed(plugin_stand_ins: StandIns) -> None:
    assert plugin_stand_ins.connection is not None
    line = NetworkDataLine("pa||ss|word", originated="client")
    line.mask_log = True
    ProcessDataToMud(NetworkData([line]))()
    assert [item.line for item in plugin_stand_ins.connection.sent] == ["pa||ss|word\r\n"]


def test_an_unmasked_line_still_collapses_a_doubled_separator(
    plugin_stand_ins: StandIns,
) -> None:
    assert plugin_stand_ins.connection is not None
    ProcessDataToMud(NetworkData([NetworkDataLine("say a||b", originated="client")]))()
    assert [item.line for item in plugin_stand_ins.connection.sent] == ["say a|b\r\n"]


def test_a_failing_lookup_splits_the_line_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> int | None:
        raise RuntimeError("lookup failed")

    api = API("test1116b")
    api.add(
        "plugins.core.commands",
        "command.secret.offset.get",
        broken,
        force=True,
        description="stand-in",
    )
    assert _split(f"say one|{PW} a|b") == ["say one", f"{PW} a", "b"]


def test_a_missing_lookup_splits_the_line_as_before() -> None:
    API._class_api.pop("plugins.core.commands:command.prefix.get", None)
    assert _split(f"say one|{PW} a|b") == ["say one", f"{PW} a", "b"]
