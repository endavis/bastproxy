"""Tests for keeping startup entries whose plugin is missing, and pruning them (#1072)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

from bastproxy.plugins.core.pluginm.plugin._pluginm import (
    PluginManager,
    _missing_startup_entries,
)

LOADER = "libs.plugins.loader"
PM_ID = "plugins.core.pluginm"
LOGGER_PATH = "bastproxy.plugins.core.pluginm.plugin._pluginm.get_logger"


def _startup_stub(
    initial: list[str],
    *,
    missing: tuple[str, ...] = (),
    loaded: tuple[str, ...] = (),
    dev: tuple[str, ...] = (),
) -> tuple[MagicMock, list[str], MagicMock]:
    store = list(initial)
    load_mock = MagicMock()
    funcs: dict[str, Any] = {
        "plugins.core.settings:setting.get": lambda *_a: store,
        "plugins.core.settings:setting.set": MagicMock(
            side_effect=lambda _o, _n, value: store.__setitem__(slice(None), value)
        ),
        f"{LOADER}:plugin.exists": lambda pid: pid not in missing,
        f"{LOADER}:plugin.is.loaded": lambda pid: pid in loaded,
        f"{LOADER}:plugin.info.get": lambda pid: MagicMock(is_dev=pid in dev),
        f"{LOADER}:plugin.load": load_mock,
    }
    stub = MagicMock()
    stub.plugin_id = PM_ID
    stub.api = lambda name: funcs[name]
    return stub, store, load_mock


def test_startup_keeps_missing_entry_in_position_and_warns() -> None:
    stub, store, load = _startup_stub(
        ["plugins.a", "plugins.gone", "plugins.b"], missing=("plugins.gone",)
    )
    with patch(LOGGER_PATH) as get_logger:
        PluginManager._load_other_plugins_after_core_and_client_plugins(stub)
    assert store == ["plugins.a", "plugins.gone", "plugins.b"]
    load.assert_called_once_with(["plugins.a", "plugins.b"])
    logger = get_logger.return_value
    logger.warning.assert_called_once()
    assert logger.warning.call_args.args[1] == "plugins.gone"
    logger.error.assert_not_called()


def test_startup_mixed_missing_repeat_loaded_and_dev() -> None:
    stub, store, load = _startup_stub(
        [
            "plugins.gone",
            "plugins.a",
            "plugins.up",
            "plugins.gone",
            "plugins.dev",
            "plugins.a",
            "plugins.b",
        ],
        missing=("plugins.gone",),
        loaded=("plugins.up",),
        dev=("plugins.dev",),
    )
    PluginManager._load_other_plugins_after_core_and_client_plugins(stub)
    assert store == ["plugins.gone", "plugins.a", "plugins.b"]
    load.assert_called_once_with(["plugins.a", "plugins.b"])


def test_startup_all_missing_keeps_all_and_loads_nothing() -> None:
    stub, store, load = _startup_stub(
        ["plugins.x", "plugins.y"], missing=("plugins.x", "plugins.y")
    )
    PluginManager._load_other_plugins_after_core_and_client_plugins(stub)
    assert store == ["plugins.x", "plugins.y"]
    load.assert_not_called()


def test_missing_startup_entries_dedups_in_order() -> None:
    gone = {"plugins.x", "plugins.y"}
    result = _missing_startup_entries(
        ["plugins.y", "plugins.a", "plugins.x", "plugins.y"], lambda pid: pid not in gone
    )
    assert result == ["plugins.y", "plugins.x"]


def test_missing_startup_entries_none_missing() -> None:
    assert _missing_startup_entries(["plugins.a"], lambda _pid: True) == []


def _prune_stub(
    initial: list[str], gone: tuple[str, ...], *, dry_run: bool
) -> tuple[MagicMock, list[str], MagicMock, list[str]]:
    store = list(initial)
    calls: list[str] = []
    set_mock = MagicMock(side_effect=lambda _o, _n, value: store.__setitem__(slice(None), value))

    def rescan() -> list[str]:
        calls.append("rescan")
        return []

    def exists(pid: str) -> bool:
        calls.append("exists")
        return pid not in gone

    funcs: dict[str, Any] = {
        "plugins.core.commands:command.current.args.get": lambda: {"dry_run": dry_run},
        f"{LOADER}:plugin.list.not.loaded": rescan,
        f"{LOADER}:plugin.exists": exists,
        "plugins.core.settings:setting.get": lambda *_a: store,
        "plugins.core.settings:setting.set": set_mock,
    }
    stub = MagicMock()
    stub.plugin_id = PM_ID
    stub.api = lambda name: funcs[name]
    return stub, store, set_mock, calls


def test_prune_removes_exactly_missing_in_order_with_one_set() -> None:
    stub, store, set_mock, _calls = _prune_stub(
        ["plugins.a", "plugins.x", "plugins.b", "plugins.y"],
        ("plugins.x", "plugins.y"),
        dry_run=False,
    )
    result = PluginManager._command_prune(stub)
    assert result.success
    assert store == ["plugins.a", "plugins.b"]
    set_mock.assert_called_once()
    assert result.message[1:] == ["   plugins.x", "   plugins.y"]


def test_prune_dry_run_lists_without_setting() -> None:
    stub, store, set_mock, _calls = _prune_stub(
        ["plugins.a", "plugins.x"], ("plugins.x",), dry_run=True
    )
    result = PluginManager._command_prune(stub)
    assert result.success
    assert store == ["plugins.a", "plugins.x"]
    set_mock.assert_not_called()
    assert result.message == [
        "These startup entries were not found and would be removed:",
        "   plugins.x",
    ]


def test_prune_nothing_missing() -> None:
    stub, store, set_mock, _calls = _prune_stub(["plugins.a"], (), dry_run=False)
    result = PluginManager._command_prune(stub)
    assert result.success
    assert store == ["plugins.a"]
    set_mock.assert_not_called()
    assert result.message == ["Every plugin in the startup list was found, nothing to prune"]


def test_prune_rescans_before_checking_exists() -> None:
    stub, _store, _set, calls = _prune_stub(["plugins.a"], (), dry_run=False)
    PluginManager._command_prune(stub)
    assert calls[0] == "rescan"
    assert "exists" in calls
