"""Tests for the address and client type formatting helpers (#928)."""

import pytest

from bastproxy.libs.net.address import client_type_label, format_address


@pytest.mark.parametrize(
    ("addr", "expected"),
    [
        ("10.0.0.5", "10.0.0.5:4242"),
        ("example.com", "example.com:4242"),
        ("::1", "[::1]:4242"),
        ("2001:db8::7", "[2001:db8::7]:4242"),
        ("fe80::1%eth0", "[fe80::1%eth0]:4242"),
        ("[2001:db8::7]", "[2001:db8::7]:4242"),
    ],
)
def test_format_address(addr: str, expected: str) -> None:
    assert format_address(addr, 4242) == expected


@pytest.mark.parametrize(
    ("conn_type", "expected"),
    [
        ("telnet", "telnet"),
        ("websocket", "web"),
        ("other", "other"),
        (None, "-"),
        ("", "-"),
    ],
)
def test_client_type_label(conn_type: str | None, expected: str) -> None:
    assert client_type_label(conn_type) == expected
