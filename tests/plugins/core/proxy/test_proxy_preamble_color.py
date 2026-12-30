"""Tests for the preamble color API of the proxy plugin."""

from types import SimpleNamespace
from typing import Any

import pytest

from bastproxy.plugins.core.proxy.plugin._proxy import ProxyPlugin

SETTINGS = {"preamblecolor": "@C", "preambleerrorcolor": "@R"}


@pytest.mark.parametrize(("error", "expected"), [(False, "@C"), (True, "@R")])
def test_preamble_color_reads_the_matching_setting(error: bool, expected: str) -> None:
    asked: list[str] = []

    def setting_get(plugin_id: str, setting: str) -> str:
        asked.append(plugin_id)
        return SETTINGS[setting]

    stub: Any = SimpleNamespace(
        plugin_id="plugins.core.proxy",
        api={"plugins.core.settings:setting.get": setting_get}.__getitem__,
    )
    assert ProxyPlugin._api_preamble_color_get(stub, error) == expected
    assert asked == ["plugins.core.proxy"]
