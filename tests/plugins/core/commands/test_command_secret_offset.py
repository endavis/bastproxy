"""Where the secret text starts in a typed line, and how a run hides it (#1115)."""

from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

import pytest

from bastproxy.libs import argp
from bastproxy.libs.commandsplit import build_command_split_regex
from bastproxy.libs.logger import TYPED_VALUE_MASK
from bastproxy.libs.plugins.loader import PluginIdMatch
from bastproxy.plugins.core.commands import CommandResult
from bastproxy.plugins.core.commands.libs import _command
from bastproxy.plugins.core.commands.libs._command import CommandClass
from bastproxy.plugins.core.commands.plugin._commands import CommandsPlugin
from bastproxy.plugins.core.fuzzy.plugin._fuzzy import FuzzyPlugin

PLUGIN = "plugins.core.proxy"
TYPED_TEXT = "tk_SECRET_do_not_log"


@pytest.fixture(autouse=True)
def _patch_command_module(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_command, "API", MagicMock())
    monkeypatch.setattr(_command, "CmdArgsRecord", lambda owner, data, **kw: dict(data))


def _make_command(name: str, secret_args: bool | str = False) -> CommandClass:
    parser = argp.ArgumentParser(add_help=False)
    parser.add_argument("value", nargs="?", default="")
    parser.add_argument("-h", "--help", action="store_true")
    return CommandClass(
        PLUGIN,
        name,
        lambda: CommandResult(True, ["done"]),
        parser,
        secret_args=secret_args,
    )


class _Api:
    command_split_regex: str | None = build_command_split_regex("|")

    def __init__(self, commands: dict[str, CommandClass]) -> None:
        self.commands = commands

    def __call__(self, name: str) -> Callable[..., Any]:
        table: dict[str, Callable[..., Any]] = {
            "plugins.core.settings:setting.get": lambda _pid, _key: "#bp",
            "libs.plugins.loader:plugin.id.match": self._match,
            "plugins.core.commands:command.data.get": lambda _pid: self.commands,
            "plugins.core.fuzzy:string.match.best": lambda item, items, scorer="ratio": (
                FuzzyPlugin._api_string_match_best(None, item, items, scorer=scorer)
            ),
        }
        return table[name]

    @staticmethod
    def _match(plugin_id: str, active_only: bool = True) -> PluginIdMatch:
        package, _, plugin = plugin_id.partition(".")
        if package not in ("core", "client"):
            return PluginIdMatch()
        if plugin == "proxy":
            return PluginIdMatch(f"plugins.{package}", f"plugins.{package}.{plugin}")
        return PluginIdMatch(f"plugins.{package}", "")


def _plugin(commands: dict[str, CommandClass] | None = None) -> CommandsPlugin:
    table = commands or {
        "proxypw": _make_command("proxypw", secret_args=True),
        "proxypwview": _make_command("proxypwview", secret_args=True),
        "mudpw": _make_command("mudpw", secret_args=True),
        "info": _make_command("info"),
    }
    plugin = object.__new__(CommandsPlugin)
    plugin.plugin_id = "plugins.core.commands"
    plugin.api = _Api(table)  # type: ignore[assignment]
    return plugin


def _offset(line: str, declared_only: bool = False) -> int | None:
    offset: int | None = _plugin()._api_command_secret_offset_get(line, declared_only)
    return offset


def _logged(line: str, declared_only: bool = False) -> str:
    offset = _offset(line, declared_only)
    return line if offset is None else f"{line[:offset]}{TYPED_VALUE_MASK}"


@pytest.mark.parametrize(
    "command_word",
    [
        "#bp.core.proxy.proxypw",
        "#bp.core.proxy.proxypwview",
        "#bp.core.proxy.mudpw",
        "#bp.core.proxy.proxy",  # an abbreviation
        "#bp.core.proxy.prxypw",  # a fuzzy form
        "#BP.CORE.proxy.proxypw",  # an upper-case prefix
        "#bp.plugins.core.proxy.proxypw",  # a leading plugins
        "#bp.core.prox.proxypw",  # a shortened plugin name is not the plugin: no command
        "   #bp.core.proxy.proxypw",  # leading whitespace
    ],
)
def test_the_secret_argument_is_masked_for_each_form(command_word: str) -> None:
    logged = _logged(f"{command_word} {TYPED_TEXT}")
    assert TYPED_TEXT not in logged
    assert logged.endswith(TYPED_VALUE_MASK)
    assert logged.lstrip().lower().startswith("#bp")


def test_a_tab_after_the_name_does_not_expose_the_argument() -> None:
    assert TYPED_TEXT not in _logged(f"#bp.core.proxy.proxypw\t{TYPED_TEXT}")


def test_a_longer_word_that_still_matches_does_not_expose_the_argument() -> None:
    for line in (f"#bp.core.proxy.proxypwx {TYPED_TEXT}", f"#bp.core.proxy.proxypw.x {TYPED_TEXT}"):
        assert TYPED_TEXT not in _logged(line)


def test_the_mask_follows_the_command_word_and_one_space() -> None:
    assert _logged(f"#bp.core.proxy.proxypw {TYPED_TEXT}") == "#bp.core.proxy.proxypw ********"


def test_a_declaring_command_with_no_argument_is_unchanged() -> None:
    assert _offset("#bp.core.proxy.proxypw") is None
    assert _offset("#bp.core.proxy.proxypw   ") is None


@pytest.mark.parametrize(
    "line",
    [
        "#bp.core.proxy.info",
        "#bp.core.proxy.info -h",
        "#bp.core.proxy",
        f"#bp.core.proxy {TYPED_TEXT}",  # a bare plugin shows its help
        "#bp",
        "#bp.",
        f"say {TYPED_TEXT}",
        "",
    ],
)
def test_lines_that_run_no_secret_command_are_logged_as_typed(line: str) -> None:
    assert _logged(line) == line


@pytest.mark.parametrize(
    "line",
    [
        f"#bp.zzz.proxy.proxypw {TYPED_TEXT}",  # no such package
        f"#bp.core.zzz.proxypw {TYPED_TEXT}",  # no such plugin
        f"#bp.core.proxy.zzzzzz {TYPED_TEXT}",  # no such command
    ],
)
def test_a_line_that_resolves_to_no_command_hides_its_arguments(line: str) -> None:
    logged = _logged(line)
    assert TYPED_TEXT not in logged
    assert logged == f"{line.split(' ')[0]} ********"


def test_declared_only_reports_only_a_declaring_command() -> None:
    assert _offset(f"#bp.zzz.proxy.proxypw {TYPED_TEXT}", declared_only=True) is None
    assert _offset(f"#bp.core.proxy.proxypw {TYPED_TEXT}", declared_only=True) == len(
        "#bp.core.proxy.proxypw "
    )


@pytest.mark.parametrize(
    ("line", "expected_prefix"),
    [
        (f"#bp.core.proxy.proxypw {TYPED_TEXT} | say hi", "#bp.core.proxy.proxypw "),
        (f"say hi | #bp.core.proxy.proxypw {TYPED_TEXT}", "say hi | #bp.core.proxy.proxypw "),
        (f"say a | #bp.core.proxy.mudpw {TYPED_TEXT} | say b", "say a | #bp.core.proxy.mudpw "),
        (
            f"say a|#bp.core.proxy.info|#bp.core.proxy.mudpw {TYPED_TEXT}",
            "say a|#bp.core.proxy.info|",
        ),
    ],
)
def test_a_declaring_command_in_any_segment_is_found(line: str, expected_prefix: str) -> None:
    logged = _logged(line)
    assert TYPED_TEXT not in logged
    assert logged.startswith(expected_prefix.split("#bp")[0])
    assert logged.endswith(TYPED_VALUE_MASK)


def test_a_doubled_separator_does_not_split() -> None:
    line = f"say a || #bp.core.proxy.proxypw {TYPED_TEXT}"
    assert _logged(line) == line


def test_with_no_separator_the_whole_line_is_one_segment() -> None:
    plugin = _plugin()
    plugin.api.command_split_regex = None
    line = f"say hi | #bp.core.proxy.proxypw {TYPED_TEXT}"
    assert plugin._api_command_secret_offset_get(line) is None


def test_the_resolver_and_find_command_pick_the_same_command() -> None:
    plugin = _plugin()
    for word in (
        "#bp.core.proxy.proxypw",
        "#bp.core.proxy.proxy",
        "#bp.core.proxy.prxypw",
        "#bp.plugins.core.proxy.mudpw",
        "#BP.core.proxy.proxypwview",
    ):
        found = CommandsPlugin.find_command(plugin, f"{word} x")
        from bastproxy.plugins.core.commands.plugin._commands import _resolve_command

        assert _resolve_command(plugin, f"{word} x").command is found.command


def test_a_command_with_secret_args_false_has_no_offset() -> None:
    assert _make_command("x").secret_offset("abc") is None
    assert _make_command("x", True).secret_offset("abc") == 0


def test_a_declared_api_gives_the_offset() -> None:
    command = _make_command("x", "plugins.t:offset")
    command.api = lambda name: lambda text: text.index("S")  # type: ignore[assignment]
    assert command.secret_offset("name Sval") == 5
    assert command.masked_args("name Sval") == f"name {TYPED_VALUE_MASK}"


def test_a_declared_api_that_answers_none_means_no_secret() -> None:
    command = _make_command("x", "plugins.t:offset")
    command.api = lambda name: lambda text: None  # type: ignore[assignment]
    assert command.masked_args("name val") == "name val"


@pytest.mark.parametrize("answer", [-1, 99, "3", True, 1.5])
def test_an_invalid_offset_hides_all_arguments(answer: Any) -> None:
    command = _make_command("x", "plugins.t:offset")
    command.api = lambda name: lambda text: answer  # type: ignore[assignment]
    assert command.secret_offset("abc def") == 0


def test_a_missing_declared_api_hides_all_arguments_and_logs_no_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    command = _make_command("x", "plugins.t:offset")

    def broken(name: str) -> Callable[..., Any]:
        def fail(text: str) -> int:
            raise RuntimeError(text)

        return fail

    command.api = broken  # type: ignore[assignment]
    assert command.secret_offset(TYPED_TEXT) == 0
    assert TYPED_TEXT not in caplog.text


def _run_with(command: CommandClass, arg_string: str, simple: bool) -> list[str]:
    settings = {"simple_output": simple, "include_date": False, "header_color": "@w"}
    api: Any = MagicMock()
    api.side_effect = lambda name: {
        "plugins.core.settings:setting.get": lambda _pid, key: settings[key],
        "plugins.core.proxy:line.length.get": lambda: 60,
        "plugins.core.proxy:preamble.color.get": lambda: "@w",
        "plugins.core.commands:command.indent.get": lambda: 0,
        "plugins.core.commands:command.line.length.get": lambda: 60,
        "plugins.core.commands:output.indent.get": lambda: 0,
        "plugins.core.commands:command.format": lambda pid, name: f"{pid}.{name}",
        "plugins.core.utils:string.center.colored": lambda text, *a, **k: text,
        "plugins.core.commands:command.current.set": lambda _c: None,
    }[name]
    command.api = api
    command.full_cmd = "#bp.core.proxy.proxypw"
    return command.run(arg_string, format=True).message


@pytest.mark.parametrize("simple", [True, False])
def test_the_reply_of_a_declaring_command_shows_the_mask(simple: bool) -> None:
    command = _make_command("proxypw", secret_args=True)
    command.function = lambda: CommandResult(True, ["done"])
    text = "\n".join(_run_with(command, TYPED_TEXT, simple))
    assert TYPED_TEXT not in text
    if not simple:
        assert f"#bp.core.proxy.proxypw {TYPED_VALUE_MASK}" in text


def test_the_reply_to_a_parse_error_does_not_repeat_the_words(
    caplog: pytest.LogCaptureFixture,
) -> None:
    command = _make_command("proxypw", secret_args=True)
    caplog.set_level("DEBUG")
    text = "\n".join(_run_with(command, f"{TYPED_TEXT} {TYPED_TEXT}", simple=False))
    assert TYPED_TEXT not in text
    assert TYPED_TEXT not in caplog.text


def test_an_unclosed_quote_reply_does_not_repeat_the_words(
    caplog: pytest.LogCaptureFixture,
) -> None:
    command = _make_command("proxypw", secret_args=True)
    caplog.set_level("DEBUG")
    text = "\n".join(_run_with(command, f'"{TYPED_TEXT}', simple=True))
    assert TYPED_TEXT not in text
    assert TYPED_TEXT not in caplog.text


def test_a_command_without_a_secret_shows_its_arguments() -> None:
    command = _make_command("info")
    text = "\n".join(_run_with(command, "visible", simple=False))
    assert "visible" in text
