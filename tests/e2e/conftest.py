"""Fixtures for the end-to-end tests (#1138).

``proxy`` is one proxy per pytest process (per worker under pytest-xdist), shared by every test
that does not need to start or stop one itself. ``fresh_proxy`` builds a proxy of its own, for a
test that shuts it down or restarts it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from .harness import FakeMud, Proxy, Reader, TelnetClient, make_proxy


@pytest.fixture(scope="session")
def proxy(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Proxy]:
    """A running proxy, its fake MUD and its throwaway home; stopped after the last test."""
    mud = FakeMud()
    instance = make_proxy(tmp_path_factory.mktemp("e2e-home"), mud)
    try:
        instance.start()
        yield instance
    finally:
        instance.stop()
        mud.close()


@pytest.fixture
def fresh_proxy(tmp_path: Path) -> Iterator[Callable[[], Proxy]]:
    """A factory for a proxy that is not shared; it is stopped when the test ends.

    The proxy is prepared but not started: the test starts it, and may stop and start it again.
    """
    made: list[tuple[Proxy, FakeMud]] = []

    def factory() -> Proxy:
        mud = FakeMud()
        instance = make_proxy(tmp_path / "home", mud)
        made.append((instance, mud))
        return instance

    try:
        yield factory
    finally:
        for instance, mud in made:
            instance.stop()
            mud.close()


@pytest.fixture
def linked(proxy: Proxy) -> Iterator[tuple[TelnetClient, Reader]]:
    """A logged-in telnet client and the proxy's connection to the fake MUD."""
    with proxy.telnet() as client:
        yield client, proxy.mud_connection(client)
