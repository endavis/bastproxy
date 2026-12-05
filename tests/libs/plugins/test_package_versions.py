"""Tests for the plugin loader's package version list (#970)."""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

import pytest

from bastproxy.libs import packageversion
from bastproxy.libs.plugins.loader import PluginLoader
from bastproxy.libs.plugins.plugininfo import PluginInfo
from tests.libs.plugins.test_installed_plugins import _ep
from tests.libs.plugins.test_installed_plugins import _loader as _installed_loader
from tests.libs.plugins.test_user_plugins import (
    _clean_modules,
    _loader,
    _write_plugin,
)


@pytest.fixture(autouse=True)
def clean_modules() -> Iterator[None]:
    """Remove the throwaway modules before and after each test."""
    _clean_modules()
    for name in [n for n in sys.modules if n.split(".")[0] == "zzinst970"]:
        del sys.modules[name]
    yield
    _clean_modules()
    for name in [n for n in sys.modules if n.split(".")[0] == "zzinst970"]:
        del sys.modules[name]


def _register(loader: PluginLoader, source: str, loaded: bool = True) -> None:
    """Fill ``plugins_info`` from discovery, marking each plugin of ``source`` loaded."""
    for found in loader._discover_plugins().plugins:
        info = PluginInfo(plugin_id=found["plugin_id"])
        info.package_import_location = found["package_import_location"]
        info.runtime_info.is_loaded = loaded and found["source"] == source
        loader.plugins_info[info.plugin_id] = info


def _set_init(root: Path, package: str, text: str) -> None:
    (root / package / "__init__.py").write_text(text, encoding="utf-8")


def test_a_user_package_with_a_version_is_listed(tmp_path: Path) -> None:
    _write_plugin(tmp_path, "zz824own", "zzp")
    _set_init(
        tmp_path,
        "zz824own",
        '__version__ = "2.5"\n__title__ = "Zed"\n__url__ = "https://example.com/zed"\n',
    )
    loader = _loader(tmp_path)
    _register(loader, "user")
    assert loader._api_package_version_list() == [
        {"name": "Zed", "version": "2.5", "url": "https://example.com/zed"}
    ]


def test_a_package_without_a_version_is_not_listed(tmp_path: Path) -> None:
    _write_plugin(tmp_path, "zz824own", "zzp")
    loader = _loader(tmp_path)
    _register(loader, "user")
    assert loader._api_package_version_list() == []


def test_an_unloaded_package_is_not_listed(tmp_path: Path) -> None:
    _write_plugin(tmp_path, "zz824own", "zzp")
    _set_init(tmp_path, "zz824own", '__version__ = "1"\n')
    loader = _loader(tmp_path)
    _register(loader, "user", loaded=False)
    assert loader._api_package_version_list() == []


def test_a_package_kept_under_the_userplugins_root_is_not_listed(tmp_path: Path) -> None:
    _write_plugin(tmp_path, "not-an-identifier", "zzp")
    _set_init(tmp_path, "not-an-identifier", '__version__ = "1"\n')
    loader = _loader(tmp_path)
    _register(loader, "user")
    assert loader._top_level_package_names() == []
    assert loader._api_package_version_list() == []


def test_bundled_plugins_are_not_listed(tmp_path: Path) -> None:
    loader = _loader(tmp_path / "user")
    info = PluginInfo(plugin_id="plugins.core.zzbundled")
    info.package_import_location = "bastproxy.plugins.core.zzbundled"
    info.runtime_info.is_loaded = True
    loader.plugins_info = {info.plugin_id: info}
    assert loader._api_package_version_list() == []


def test_an_installed_package_is_listed_and_sorted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = tmp_path / "site"
    _write_plugin(site, "zzinst970", "zzp")
    _set_init(site, "zzinst970", '__version__ = "4.0"\n')
    _write_plugin(tmp_path / "user", "zz824own", "zzq")
    _set_init(tmp_path / "user", "zz824own", '__version__ = "1.0"\n__title__ = "Zeta"\n')
    monkeypatch.syspath_prepend(str(site))
    loader = _installed_loader(tmp_path / "user", [_ep("zzinst", "zzinst970")])
    for found in loader._discover_plugins().plugins:
        info = PluginInfo(plugin_id=found["plugin_id"])
        info.package_import_location = found["package_import_location"]
        info.runtime_info.is_loaded = True
        loader.plugins_info[info.plugin_id] = info
    sys.modules.pop("zzinst970", None)
    __import__("zzinst970")
    assert loader._api_package_version_list() == [
        {"name": "Zeta", "version": "1.0"},
        {"name": "zzinst970", "version": "4.0"},
    ]


def test_warming_runs_the_lookup_and_logs_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    loader = _loader(tmp_path)
    seen: list[list[str]] = []

    def record(names: Iterable[str]) -> list[dict[str, str]]:
        seen.append(list(names))
        return []

    monkeypatch.setattr(packageversion, "package_entries", record)
    loader._warm_package_versions()
    assert seen == [[]]

    def boom(names: object) -> list[dict[str, str]]:
        raise RuntimeError("bad")

    monkeypatch.setattr(packageversion, "package_entries", boom)
    with caplog.at_level(logging.ERROR):
        loader._warm_package_versions()
    assert [r for r in caplog.records if "package versions" in r.getMessage()]


def test_loading_plugins_warms_the_package_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loader = _loader(tmp_path)
    calls: list[int] = []
    monkeypatch.setattr(PluginLoader, "_warm_package_versions", lambda self: calls.append(1))
    loader._api_plugin_load([])
    assert calls == [1]
