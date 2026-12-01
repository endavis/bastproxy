# Project: bastproxy
# Filename: tests/plugins/web/test_web_package.py
#
# File Description: Tests for the bundled plugins.web package (issue #916)
#
# By: Bast
"""Tests that the empty ``plugins.web`` package is discovered and harmless (issue #916)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from bastproxy.libs.plugins import imputils
from bastproxy.plugins.core.pluginm.plugin._pluginm import _package_description

PLUGINS_DIR = Path(__file__).resolve().parents[3] / "src" / "bastproxy" / "plugins"


def test_web_package_is_discovered_without_errors() -> None:
    """The bundled scan lists the package and reports no error, with or without plugins in it."""
    result = imputils.find_packages_and_plugins(PLUGINS_DIR, "bastproxy.plugins.", include={"web"})
    assert "bastproxy.plugins.web" in [p["package_id"] for p in result.packages]
    assert result.errors == {}


def test_web_package_has_a_description() -> None:
    """The package description is what the plugin manager lists for a web plugin."""
    info = cast("Any", SimpleNamespace(package_import_location="bastproxy.plugins.web.example"))
    assert _package_description(info) == "Plugins that add optional web client features"


def test_core_web_plugin_stays_where_it_is() -> None:
    """The full bundled scan still yields ``plugins.core.web``, so its plugin ID is unchanged."""
    result = imputils.find_packages_and_plugins(PLUGINS_DIR, "bastproxy.plugins.")
    locations = [p["package_import_location"] for p in result.plugins]
    assert "bastproxy.plugins.core.web" in locations
