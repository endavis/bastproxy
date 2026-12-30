"""Tests for the Settings mixin on BasePlugin (#131)."""

import importlib.util
from collections.abc import Callable
from functools import partial
from typing import Any
from unittest.mock import MagicMock

import bastproxy.plugins._baseplugin as baseplugin_pkg
from bastproxy.libs.plugins.plugininfo import PluginInfo
from bastproxy.plugins._baseplugin import BasePlugin
from bastproxy.plugins._baseplugin.libs._commands import Commands
from bastproxy.plugins._baseplugin.libs._settings import Settings
from bastproxy.plugins.core.commands import CommandResult
from bastproxy.plugins.core.commands.plugin._commands import CommandsPlugin
from bastproxy.plugins.core.events.plugin._events import EventsPlugin

INIT_API = "plugins.core.settings:setting.initialize.for.plugin"


class _Stub(BasePlugin):
    """A BasePlugin that skips __init__."""

    def __init__(self, apis: dict[str, Callable[..., Any]]) -> None:
        self.plugin_id = "plugins.test.stub"
        self.api = MagicMock(side_effect=lambda name: apis.get(name, MagicMock()))


def test_methods_defined_on_settings_mixin() -> None:
    assert Settings in BasePlugin.__mro__
    assert BasePlugin._command_settings_plugin_set.__qualname__.startswith("Settings.")
    assert BasePlugin._phook_settings_post_initialize.__qualname__.startswith("Settings.")


def test_command_help_not_clobbered() -> None:
    assert BasePlugin._command_help is Commands._command_help


def test_hook_registered_at_priority_75() -> None:
    hooks = _Stub({})._api_plugin_hook_list()["after_load"]
    assert [f.__name__ for f in hooks[75]] == ["_phook_settings_post_initialize"]
    assert {1, 50, 90, 91} <= set(hooks)


def test_set_command_data() -> None:
    command = BasePlugin._command_settings_plugin_set.command_data.command
    assert command["name"] == "set"
    assert command["kwargs"]["group"] == "Base"
    assert command["kwargs"]["show_in_history"] is False


def test_hook_initializes_settings() -> None:
    init = MagicMock()
    stub: Any = _Stub({"libs.api:api.exists": lambda _n: True, INIT_API: init})
    stub._phook_settings_post_initialize()
    init.assert_called_once_with("plugins.test.stub")
    assert stub.reset_f is False


def test_hook_without_settings_plugin_is_a_noop() -> None:
    init = MagicMock()
    stub: Any = _Stub({"libs.api:api.exists": lambda _n: False, INIT_API: init})
    stub._phook_settings_post_initialize()
    init.assert_not_called()
    assert stub.reset_f is False


class _Args(dict):
    arg_string = ""

    def __init__(self, name: str, value: str | None = "") -> None:
        super().__init__(name=name, value=value)
        self.arg_string = f"{name} 5"


def test_set_list_returns_formatted_settings() -> None:
    for name in ("", "list"):
        stub = _Stub(
            {
                "plugins.core.commands:command.current.args.get": partial(_Args, name),
                "plugins.core.settings:setting.list.formatted": lambda pid: f"fmt {pid}",
            }
        )
        assert stub._command_settings_plugin_set() == CommandResult(True, "fmt plugins.test.stub")


def test_set_with_name_calls_change_from_user() -> None:
    for result in ((True, ["done"]), (False, ["failed"])):
        change = MagicMock(return_value=result)
        stub: Any = _Stub(
            {
                "plugins.core.commands:command.current.args.get": lambda: _Args("foo", "5"),
                "plugins.core.settings:setting.set.from.user": change,
            }
        )
        assert stub._command_settings_plugin_set() == CommandResult(*result)
        change.assert_called_once_with("foo", "5", "plugins.test.stub")
        requested = [c.args[0] for c in stub.api.call_args_list]
        assert "plugins.core.commands:command.run" not in requested


def test_set_default_flag_passes_reset() -> None:
    change = MagicMock(return_value=(True, ["done"]))
    args = _Args("foo", None)
    args["default"] = True
    stub: Any = _Stub(
        {
            "plugins.core.commands:command.current.args.get": lambda: args,
            "plugins.core.settings:setting.set.from.user": change,
        }
    )
    assert stub._command_settings_plugin_set() == CommandResult(True, ["done"])
    change.assert_called_once_with("foo", None, "plugins.test.stub", reset=True)


def test_set_empty_string_passes_through() -> None:
    change = MagicMock(return_value=(True, ["done"]))
    stub: Any = _Stub(
        {
            "plugins.core.commands:command.current.args.get": lambda: _Args("foo", ""),
            "plugins.core.settings:setting.set.from.user": change,
        }
    )
    stub._command_settings_plugin_set()
    change.assert_called_once_with("foo", "", "plugins.test.stub")


def _parse(func: Any, line: list[str]) -> Any:
    from bastproxy.libs import argp

    parser = argp.ArgumentParser(allow_abbrev=False, add_help=False)
    for arg in func.command_data.arguments:
        parser.add_argument(*arg["args"], **arg["kwargs"])
    return parser.parse_args(line)


def test_set_and_pset_declare_default_flag_and_optional_value() -> None:
    from bastproxy.plugins.core.settings.plugin._settings import SettingsPlugin

    for func in (
        Settings._command_settings_plugin_set,
        SettingsPlugin._command_settings_plugin_sets,
    ):
        assert _parse(func, ["foo"]).value is None
        assert _parse(func, ["foo", ""]).value == ""
        assert _parse(func, ["foo", "default"]).value == "default"
        assert _parse(func, ["foo", "default"]).default is False
        flagged = _parse(func, ["foo", "--default"])
        assert flagged.default is True
        assert flagged.value is None


def test_patch_machinery_removed() -> None:
    assert "patch" not in baseplugin_pkg.__all__
    assert not hasattr(baseplugin_pkg, "patch")
    assert importlib.util.find_spec("bastproxy.plugins._baseplugin._patch") is None
    assert not hasattr(PluginInfo("plugins.x"), "has_been_reloaded")
    assert not hasattr(EventsPlugin, "_eventcb_baseplugin_patched")
    assert not hasattr(CommandsPlugin, "_eventcb_commands_baseplugin_patched")
