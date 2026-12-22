"""What a client types, and what reaches the MUD (#1138)."""

from __future__ import annotations

import pytest

from .harness import Reader, TelnetClient, requires_posix, strip_telnet

pytestmark = requires_posix


def reaches_mud(client: TelnetClient, mud: Reader, typed: str, marker: str) -> bytes:
    """Type ``typed`` and then ``marker``; return what the MUD got up to the marker's end."""
    start = mud.mark()
    client.line(typed)
    client.line(marker)
    end = mud.wait_for(marker.encode(), start)
    return strip_telnet(mud.raw(start, end))


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("look", b"look\r\n"),
        # @ colour codes apply to text shown to clients, never to what is typed (#1124)
        ("say @R red", b"say @R red\r\n"),
        ("say a@b.com", b"say a@b.com\r\n"),
        ("say @@ and @x123", b"say @@ and @x123\r\n"),
        # a doubled command separator is one separator in the text for the MUD
        ("say a||b", b"say a|b\r\n"),
    ],
)
def test_typed_text_reaches_the_mud_as_documented(
    linked: tuple[TelnetClient, Reader], typed: str, expected: bytes
) -> None:
    client, mud = linked
    got = reaches_mud(client, mud, typed, "end-of-input-marker")
    assert got == expected + b"end-of-input-marker\r\n"


def test_a_single_separator_sends_two_commands(linked: tuple[TelnetClient, Reader]) -> None:
    client, mud = linked
    got = reaches_mud(client, mud, "north|south", "end-of-split-marker")
    assert got == b"north\r\nsouth\r\nend-of-split-marker\r\n"


def test_an_alias_expands_through_the_real_plugins(linked: tuple[TelnetClient, Reader]) -> None:
    client, mud = linked
    start = client.line("#bp.client.aliases.add e2eal say alias works")
    client.wait_for("alias e2eal set", start)
    got = reaches_mud(client, mud, "e2eal", "end-of-alias-marker")
    assert got == b"say alias works\r\nend-of-alias-marker\r\n"
