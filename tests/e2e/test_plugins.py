"""Reloading plugins through the real command (#1138)."""

from __future__ import annotations

import pytest

from .harness import Reader, TelnetClient, requires_posix

pytestmark = requires_posix


@pytest.mark.parametrize("plugin_id", ["plugins.client.aliases", "plugins.client.substitutes"])
def test_a_plugin_reloads_and_keeps_working(
    linked: tuple[TelnetClient, Reader], plugin_id: str
) -> None:
    client, mud = linked
    name = plugin_id.rsplit(".", 1)[1]
    start = client.line("#bp.client.aliases.add -o e2ereload say after reload")
    client.wait_for("alias e2ereload set", start)
    start = client.line(f"#bp.core.pluginm.reload {plugin_id}")
    client.wait_for(f"{plugin_id} reloaded", start)
    # the plugin answers a command again, and the alias it holds still expands
    start = client.line(f"#bp.client.{name}.list")
    client.wait_for("End Command", start)
    mud_start = mud.mark()
    client.line("e2ereload")
    mud.wait_for(b"say after reload\r\n", mud_start)
