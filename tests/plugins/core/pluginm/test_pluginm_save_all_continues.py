"""plugin.state.save.all saves every plugin even when one save fails (#1133)."""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import MagicMock

import pytest

from bastproxy.plugins._baseplugin import RegisterPluginHook
from bastproxy.plugins._baseplugin._base import Plugin
from bastproxy.plugins.core.pluginm.plugin._pluginm import PluginManager

PM_ID = "plugins.core.pluginm"


class _Saver(Plugin):
    """A real plugin (real hook machinery and plugin.state.save), skipping __init__."""

    def __init__(self, plugin_id: str, fail: bool = False) -> None:
        self.plugin_id = plugin_id
        self.fail = fail
        self.saved = 0
        self.api = MagicMock()

    @RegisterPluginHook("save", priority=50)
    def _phook_test_save(self) -> None:
        if self.fail:
            raise RuntimeError("save hook failed")
        self.saved += 1


def _manager(plugins: dict[str, _Saver]) -> Any:
    def api(name: str) -> Any:
        if name == "libs.plugins.loader:plugin.list.loaded":
            return lambda: list(plugins)
        plugin_id, _, api_name = name.partition(":")
        if api_name == "plugin.state.save" and plugin_id in plugins:
            return plugins[plugin_id]._api_plugin_state_save
        return MagicMock()

    manager: Any = PluginManager.__new__(PluginManager)
    manager.plugin_id = PM_ID
    manager.api = api
    return manager


def test_later_plugins_are_saved_after_one_fails(caplog: pytest.LogCaptureFixture) -> None:
    plugins = {
        "plugins.test.first": _Saver("plugins.test.first"),
        "plugins.test.second": _Saver("plugins.test.second", fail=True),
        "plugins.test.third": _Saver("plugins.test.third"),
    }
    manager = _manager(plugins)
    with caplog.at_level(logging.ERROR):
        manager._api_plugin_state_save_all()

    assert plugins["plugins.test.first"].saved == 1
    assert plugins["plugins.test.third"].saved == 1
    text = caplog.text
    assert "saving the state of plugins.test.second failed" in text
    assert "saving the state failed for 1 plugin(s): plugins.test.second" in text
    assert "plugins.test.third" not in text


def test_all_failures_are_reported_together(caplog: pytest.LogCaptureFixture) -> None:
    plugins = {
        "plugins.test.a": _Saver("plugins.test.a", fail=True),
        "plugins.test.b": _Saver("plugins.test.b", fail=True),
    }
    with caplog.at_level(logging.ERROR):
        _manager(plugins)._api_plugin_state_save_all()
    assert "failed for 2 plugin(s): plugins.test.a, plugins.test.b" in caplog.text
