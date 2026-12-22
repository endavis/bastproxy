"""The proxy's shutdown saves what it holds (#1138)."""

from __future__ import annotations

from collections.abc import Callable

from .harness import Proxy, requires_posix

pytestmark = requires_posix


def test_shutdown_saves_state_that_a_restart_then_has(
    fresh_proxy: Callable[[], Proxy],
) -> None:
    proxy = fresh_proxy()
    proxy.start()
    with proxy.telnet() as client:
        mud = proxy.mud_connection(client)
        start = client.line("#bp.client.aliases.add e2esave say saved")
        client.wait_for("alias e2esave set", start)
        mud_start = mud.mark()
        client.line("e2esave")
        mud.wait_for(b"say saved\r\n", mud_start)
        client.line("#bp.core.proxy.shutdown")
        assert proxy.wait_exit() == 0

    proxy.start()
    with proxy.telnet() as client:
        start = client.line("#bp.client.aliases.show e2esave")
        client.wait_for("total hits    : 1", start)
