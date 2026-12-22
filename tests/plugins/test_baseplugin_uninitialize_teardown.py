"""The base teardown runs even when an uninitialize hook raises (#1135)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

import pytest

from bastproxy.libs.plugins.loader import PluginLoader
from bastproxy.libs.plugins.plugininfo import PluginInfo
from bastproxy.plugins._baseplugin import RegisterPluginHook
from bastproxy.plugins._baseplugin._base import Plugin

PLUGIN_ID = "plugins.test.teardown"


class _Real(Plugin):
    """A real plugin (real hooks and base teardown), skipping __init__."""

    def __init__(
        self, calls: list[str], *, fail_save: bool = False, fail_hook: bool = True
    ) -> None:
        self.plugin_id = PLUGIN_ID
        self.is_reloading_f = False
        self.attributes_to_save_on_reload: list[str] = []
        self.can_reload_f = True
        self.fail_save = fail_save
        self.fail_hook = fail_hook
        self.calls = calls

        def api(name: str) -> Callable[..., Any]:
            def call(*args: Any, **kwargs: Any) -> None:
                del kwargs
                self.calls.append(f"{name} {args[0]}" if args else name)
                if self.fail_save and name == f"{PLUGIN_ID}:plugin.state.save":
                    raise RuntimeError("save failed")

            return call

        self.api = MagicMock(side_effect=api)

    @RegisterPluginHook("uninitialize", priority=10)
    def _phook_test_first(self) -> None:
        self.calls.append("first")

    @RegisterPluginHook("uninitialize", priority=20)
    def _phook_test_boom(self) -> None:
        if self.fail_hook:
            raise RuntimeError("uninitialize failed")

    @RegisterPluginHook("uninitialize", priority=30)
    def _phook_test_last(self) -> None:
        self.calls.append("last")


def test_base_teardown_runs_after_a_raising_hook(caplog: pytest.LogCaptureFixture) -> None:
    calls: list[str] = []
    plugin = _Real(calls)
    with caplog.at_level(logging.ERROR):
        failed = plugin.uninitialize()

    assert failed == ["_phook_test_boom"]
    assert calls[:2] == ["first", "last"]
    assert f"{PLUGIN_ID}:plugin.state.save" in calls
    assert "libs.api:api.toplevel.remove plugins.test.teardown" in calls
    assert calls[-1] == "libs.net.protocols:telopt.unregister.for.owner plugins.test.teardown"
    assert f"{PLUGIN_ID}: uninitialize hook _phook_test_boom failed" in caplog.text


def test_all_hooks_ok_returns_nothing_failed() -> None:
    plugin = _Real([], fail_hook=False)
    assert plugin.uninitialize() == []


def test_failing_save_does_not_skip_the_rest_of_the_teardown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[str] = []
    plugin = _Real(calls, fail_save=True)
    with caplog.at_level(logging.ERROR):
        failed = plugin.uninitialize()

    assert "_phook_base_unitialize_hook" in failed
    assert "libs.api:api.toplevel.remove plugins.test.teardown" in calls
    assert "save failed" in caplog.text


def _loader_for(plugin: _Real, info: PluginInfo) -> tuple[PluginLoader, dict[str, list[str]]]:
    settings: dict[str, list[str]] = {"pluginstoload": [PLUGIN_ID]}
    loader = PluginLoader.__new__(PluginLoader)
    loader.plugins_info = {PLUGIN_ID: info}
    loader.weak_references_to_modules = {}
    apis: dict[str, Callable[..., Any]] = {
        "plugins.core.settings:setting.get": lambda _owner, name: list(settings[name]),
        "plugins.core.settings:setting.set": lambda _owner, name, value: settings.update(
            {name: value}
        ),
    }
    loader.api = MagicMock(side_effect=lambda name: apis.get(name, MagicMock()))
    return loader, settings


def test_unload_with_a_raising_hook_leaves_the_loader_consistent(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[str] = []
    plugin = _Real(calls)
    info = PluginInfo(plugin_id=PLUGIN_ID)
    instance: Any = plugin
    info.runtime_info.plugin_instance = instance
    info.runtime_info.is_loaded = True
    loader, settings = _loader_for(plugin, info)

    with caplog.at_level(logging.ERROR):
        unloaded = loader._api_plugin_unload(PLUGIN_ID)

    assert unloaded is True
    assert f"{PLUGIN_ID}:plugin.state.save" in calls
    assert "libs.api:api.toplevel.remove plugins.test.teardown" in calls
    assert info.runtime_info.is_loaded is False
    assert info.runtime_info.plugin_instance is None
    assert settings["pluginstoload"] == []
    assert "uninitialize hooks failed" in caplog.text
    assert "_phook_test_boom" in caplog.text
