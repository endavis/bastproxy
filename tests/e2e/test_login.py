"""Logging in to the real proxy over telnet and the web (#1138)."""

from __future__ import annotations

import sys

import pytest

from .harness import Proxy, requires_posix

pytestmark = requires_posix

# MAX_FAILURES in libs/auth.py: wrong passwords in a row that lock an address out
MAX_FAILURES = 5
LOCKED_OUT = "Too many login attempts. Goodbye."


def test_the_right_password_logs_a_telnet_client_in(proxy: Proxy) -> None:
    with proxy.telnet(login=False) as client:
        start = client.line(proxy.password)
        client.wait_for("You are now logged in.", start)
        # a logged-in client runs a command
        start = client.line("#bp.core.proxy.info")
        client.wait_for("Mud Info", start)


def test_the_view_password_logs_a_telnet_client_in_view_only(proxy: Proxy) -> None:
    with proxy.telnet(login=False) as client:
        start = client.line(proxy.view_password)
        client.wait_for("You are now logged in as view only user.", start)


def test_a_wrong_password_is_refused_and_the_right_one_then_works(proxy: Proxy) -> None:
    with proxy.telnet(login=False) as client:
        start = client.line("not-the-password")
        client.wait_for("Invalid password. Please try again.", start)
        assert "logged in" not in client.text(start)
        start = client.line(proxy.password)
        client.wait_for("You are now logged in.", start)


@pytest.mark.skipif(
    sys.platform != "linux",
    reason="needs a second loopback source address (127.0.0.2), which only Linux answers "
    "without setup",
)
def test_a_client_is_locked_out_after_too_many_wrong_passwords(proxy: Proxy) -> None:
    source = "127.0.0.2"
    with proxy.telnet(login=False, source=source) as client:
        for attempt in range(1, MAX_FAILURES):
            start = client.line(f"wrong-{attempt}")
            client.wait_for("Invalid password. Please try again.", start)
        start = client.line("wrong-last")
        client.wait_for(LOCKED_OUT, start)
    # a new connection from that address is refused at once, with the right password too
    with proxy.telnet(login=False, source=source, prompt=False) as again:
        again.wait_for(LOCKED_OUT)
        assert "logged in" not in again.text()
    # another address is not affected
    with proxy.telnet() as other:
        assert "You are now logged in." in other.text()


def test_the_web_login_takes_the_right_password_and_refuses_a_wrong_one(proxy: Proxy) -> None:
    refused = proxy.web_login("not-the-password")
    assert refused is None
    web = proxy.web()
    try:
        assert web.view_only is False
    finally:
        web.close()
    view = proxy.web(proxy.view_password)
    try:
        assert view.view_only is True
    finally:
        view.close()
