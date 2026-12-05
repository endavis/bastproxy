"""Tests for the address and client type formatting helpers (#928)."""

import pytest

from bastproxy.libs.net.address import (
    client_type_label,
    format_address,
    local_port,
    protocol_label,
)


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


class _Writer:
    def __init__(self, info: object = None, raises: bool = False) -> None:
        self.info = info
        self.raises = raises

    def get_extra_info(self, name: str) -> object:
        if self.raises:
            raise AttributeError("transport gone")
        return self.info if name == "sockname" else None


@pytest.mark.parametrize(
    ("writer", "expected"),
    [
        (_Writer(("127.0.0.1", 9999)), 9999),
        (_Writer(("::1", 9998, 0, 0)), 9998),
        (_Writer(None), None),
        (_Writer(("127.0.0.1",)), None),
        (_Writer(("127.0.0.1", "9999")), None),
        (_Writer(("127.0.0.1", True)), None),
        (_Writer(raises=True), None),
        (object(), None),
    ],
)
def test_local_port(writer: object, expected: int | None) -> None:
    assert local_port(writer) == expected


@pytest.mark.parametrize(
    ("conn_type", "port", "expected"),
    [
        ("telnet", 9999, "Telnet:9999"),
        ("websocket", 9998, "Web:9998"),
        ("telnet", None, "Telnet"),
        ("websocket", None, "Web"),
        ("other", 1, "other:1"),
        (None, None, "-"),
    ],
)
def test_protocol_label(conn_type: str | None, port: int | None, expected: str) -> None:
    assert protocol_label(conn_type, port) == expected
