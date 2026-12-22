# Project: bastproxy
# Filename: tests/plugins/client/mapper/test_mapper_reload.py
#
# File Description: Reloading the mapper reloads the plugins that depend on it
#
# By: Bast
"""Tests that a mapper reload reloads its dependents with the real loader (#1134)."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from bastproxy.libs.plugins.loader import PluginLoader
from bastproxy.plugins.client.mapper.plugin._mapper import MapperPlugin

from ....libs.plugins.test_plugin_dependencies import RECORDER, ROOT_PKG, _build_loader

MAPPER = f"{ROOT_PKG}.test.mapper"
GAME = f"{ROOT_PKG}.test.game"
STRAY = f"{ROOT_PKG}.test.stray"

_MAPPER_CODE = f"""\
import {RECORDER} as rec
from bastproxy.plugins.client.mapper.plugin._mapper import MapperPlugin


class Plugin:
    can_reload_f = True

    def __init__(self, plugin_id, plugin_info):
        self.info = plugin_info
        # the flag comes from the real mapper's init hook
        real = object.__new__(MapperPlugin)
        MapperPlugin._phook_init_plugin(real)
        self.reload_dependents_f = real.reload_dependents_f
        self.requirement_callbacks = {{}}

    def restore_reload_cache(self):
        pass

    def initialize(self):
        rec.mapper = self
        self.info.runtime_info.is_loaded = True

    def uninitialize(self):
        pass
"""

_REGISTERING_CODE = f"""\
import {RECORDER} as rec


class Plugin:
    can_reload_f = True
    reload_dependents_f = False

    def __init__(self, plugin_id, plugin_info):
        self.info = plugin_info

    def restore_reload_cache(self):
        pass

    def initialize(self):
        rec.mapper.requirement_callbacks[self.info.plugin_id] = lambda requirement, exit_: True
        rec.registrations.append(self.info.plugin_id)
        self.info.runtime_info.is_loaded = True

    def uninitialize(self):
        pass
"""


def _write(root: Path, name: str, code: str, deps: list[str]) -> None:
    plugin_dir = root / ROOT_PKG / "test" / name
    (plugin_dir / "plugin").mkdir(parents=True, exist_ok=True)
    (root / ROOT_PKG / "__init__.py").write_text("")
    (root / ROOT_PKG / "test" / "__init__.py").write_text("")
    (root / f"{RECORDER}.py").write_text("mapper = None\nregistrations = []\n")
    (plugin_dir / "__init__.py").write_text(
        f'PLUGIN_NAME = "{name}"\nPLUGIN_PURPOSE = "repro"\nPLUGIN_AUTHOR = "Bast"\n'
        f"PLUGIN_VERSION = 1\nPLUGIN_DEPENDENCIES = {deps!r}\n"
    )
    (plugin_dir / "plugin" / "__init__.py").write_text(
        "from ._plugin import Plugin\n\n__all__ = ['Plugin']\n"
    )
    (plugin_dir / "plugin" / "_plugin.py").write_text(code)


@pytest.fixture
def loader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[PluginLoader]:
    """A real loader over a stand-in mapper, a dependent game plugin and a stray plugin."""
    sys.modules.pop(RECORDER, None)
    _write(tmp_path, "mapper", _MAPPER_CODE, [])
    _write(tmp_path, "game", _REGISTERING_CODE, [MAPPER])
    # registers with the mapper through its API but does not declare the dependency
    _write(tmp_path, "stray", _REGISTERING_CODE, [])
    built = _build_loader(tmp_path, monkeypatch)
    yield built
    for name in [
        n for n in sys.modules if n in (ROOT_PKG, RECORDER) or n.startswith(f"{ROOT_PKG}.")
    ]:
        del sys.modules[name]


def _rec() -> Any:
    return sys.modules[RECORDER]


def _instance(loader: PluginLoader, plugin_id: str) -> Any:
    return loader.plugins_info[plugin_id].runtime_info.plugin_instance


def test_mapper_sets_reload_dependents() -> None:
    """The real mapper's init hook sets the flag."""
    real: Any = object.__new__(MapperPlugin)
    MapperPlugin._phook_init_plugin(real)
    assert real.reload_dependents_f is True


def test_dependent_registers_again_after_a_mapper_reload(loader: PluginLoader) -> None:
    """A plugin that declares the mapper is reloaded with it and registers its callback again."""
    assert loader._api_plugin_load([MAPPER, GAME])["bad_plugins"] == []
    old_game = _instance(loader, GAME)
    assert list(_rec().mapper.requirement_callbacks) == [GAME]

    assert loader._api_plugin_reload(MAPPER) is True

    assert _instance(loader, GAME) is not old_game
    assert list(_rec().mapper.requirement_callbacks) == [GAME]
    assert _rec().registrations == [GAME, GAME]


def test_plugin_not_declaring_the_mapper_is_not_reloaded(loader: PluginLoader) -> None:
    """Dependents are found through PLUGIN_DEPENDENCIES only (documented in the developer guide)."""
    assert loader._api_plugin_load([MAPPER, STRAY])["bad_plugins"] == []
    assert loader._api_plugin_reload(MAPPER) is True
    assert _rec().mapper.requirement_callbacks == {}
    assert _rec().registrations == [STRAY]


def test_reload_is_refused_when_a_dependent_cannot_reload(loader: PluginLoader) -> None:
    """The loader's all-or-nothing rule holds for the mapper's dependents."""
    assert loader._api_plugin_load([MAPPER, GAME])["bad_plugins"] == []
    _instance(loader, GAME).can_reload_f = False
    mapper = _instance(loader, MAPPER)
    assert loader._api_plugin_reload(MAPPER) is False
    assert _instance(loader, MAPPER) is mapper
