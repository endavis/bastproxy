"""The telnet and web logins share one failure counter (#1113). Passwords here are made up."""

from collections.abc import Iterator
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from bastproxy.libs.auth import LOGIN_LIMITER, LoginLimiter
from bastproxy.libs.net.client import ClientConnection

from .test_password_login import FULL, Login

ADDR = "203.0.113.7"


@pytest.fixture
def shared(monkeypatch: pytest.MonkeyPatch) -> Iterator[Login]:
    """A web login app and the telnet connections on one limiter with a fake clock."""
    login = Login()
    limiter = LoginLimiter(clock=login.clock)
    login.app.limiter = limiter
    monkeypatch.setattr(ClientConnection, "login_limiter", limiter)
    monkeypatch.setattr(ClientConnection, "login_fail_delay", 0.0)
    LOGIN_LIMITER.reset()
    yield login
    LOGIN_LIMITER.reset()


def _telnet(
    monkeypatch: pytest.MonkeyPatch, addr: str = ADDR
) -> tuple[ClientConnection, list[str]]:
    """A connection with a fake API; the second value collects what it would send."""
    from bastproxy.libs.net import client as client_mod

    out: list[str] = []

    def api(name: str) -> Any:
        values = {
            "plugins.core.proxy:ssc.proxypw.get": FULL,
            "plugins.core.proxy:ssc.proxypwview.get": "s3cret-view",
        }
        return lambda *args, **kwargs: values.get(name)

    class _Send:
        def __init__(self, data: Any, clients: list[str] | None = None) -> None:
            out.extend(str(line.line) for line in data)

        def __call__(self) -> None:
            return None

    monkeypatch.setattr(client_mod, "API", lambda owner_id: api)
    monkeypatch.setattr(client_mod, "SendDataDirectlyToClient", _Send)
    writer = MagicMock()
    writer.protocol = None
    writer.get_extra_info.return_value = (addr, 5555)
    return ClientConnection(addr, "5555", "telnet", MagicMock(), writer), out


async def test_telnet_and_web_failures_add_up(
    shared: Login, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn, _ = _telnet(monkeypatch)
    for _ in range(3):
        conn.process_data_from_not_logged_in_client("nope")
    for _ in range(2):
        assert (await shared.post("nope", client=ADDR, tls=True)).status == 401
    assert shared.app.limiter.locked(ADDR)
    assert (await shared.post(FULL, client=ADDR, tls=True)).status == 401
    again, out = _telnet(monkeypatch)
    again.process_data_from_not_logged_in_client(FULL)
    assert out == ["Too many login attempts. Goodbye."]


async def test_a_web_lockout_refuses_a_telnet_connect(
    shared: Login, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bastproxy.libs.net.client import register_client

    for _ in range(5):
        await shared.post("nope", client=ADDR, tls=True)
    conn, _ = _telnet(monkeypatch)
    writer = cast(MagicMock, conn.writer)
    writer.drain = AsyncMock()
    assert await register_client(conn) is False
    assert writer.write.call_args.args == ("Too many login attempts. Goodbye.\r\n",)


async def test_a_telnet_lockout_makes_the_web_login_answer_401(
    shared: Login, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn, _ = _telnet(monkeypatch)
    for _ in range(5):
        conn.process_data_from_not_logged_in_client("nope")
    assert conn.login_refused
    assert (await shared.post(FULL, client=ADDR, tls=True)).status == 401


async def test_a_good_web_login_clears_the_telnet_failures(
    shared: Login, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn, _ = _telnet(monkeypatch)
    for _ in range(4):
        conn.process_data_from_not_logged_in_client("nope")
    assert (await shared.post(FULL, client=ADDR, tls=True)).status == 303
    for _ in range(4):
        conn.process_data_from_not_logged_in_client("nope")
    assert not conn.login_refused
