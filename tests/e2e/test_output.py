"""What the MUD sends, and what the clients and the network data log get (#1138)."""

from __future__ import annotations

from .harness import (
    IAC_WILL_ECHO,
    IAC_WONT_ECHO,
    Proxy,
    Reader,
    TelnetClient,
    requires_posix,
    wait_until,
)

pytestmark = requires_posix


def test_a_mud_line_reaches_a_telnet_and_a_web_client(
    proxy: Proxy, linked: tuple[TelnetClient, Reader]
) -> None:
    client, mud = linked
    web = proxy.web()
    try:
        telnet_start = client.mark()
        web_start = web.stream.mark()
        mud.send(b"You see a \x1b[31mred\x1b[0m door.\r\n")
        client.wait_for("You see a red door.", telnet_start)
        web.stream.wait_for("You see a red door.", web_start)
        # the colour is kept: an escape sequence for telnet, a coloured span for the web
        assert b"\x1b[" in client.raw(telnet_start)
        spans = [
            span
            for message in web.messages
            if message.get("type") == "output"
            for span in message["spans"]  # type: ignore[attr-defined]
            if span["text"] == "red"
        ]
        assert spans
        assert spans[-1]["fg"] is not None
    finally:
        web.close()


def test_a_substitute_changes_the_line_a_client_gets(
    proxy: Proxy, linked: tuple[TelnetClient, Reader]
) -> None:
    client, mud = linked
    start = client.line("#bp.client.substitutes.add e2esub gold GOLD")
    client.wait_for("substitution e2esub set", start)
    web = proxy.web()
    try:
        telnet_start = client.mark()
        web_start = web.stream.mark()
        mud.send(b"You find gold coins.\r\n")
        mud.send(b"End of the substitute test.\r\n")
        telnet_end = client.wait_for("End of the substitute test.", telnet_start)
        web_end = web.stream.wait_for("End of the substitute test.", web_start)
        assert "You find GOLD coins." in client.text(telnet_start, telnet_end)
        assert "gold" not in client.text(telnet_start, telnet_end)
        assert "You find GOLD coins." in web.stream.text(web_start, web_end)
        assert "gold" not in web.stream.text(web_start, web_end)
    finally:
        web.close()


def test_a_line_typed_while_the_mud_has_echo_off_reaches_it_and_stays_out_of_the_log(
    proxy: Proxy, linked: tuple[TelnetClient, Reader]
) -> None:
    client, mud = linked
    secret = "e2e-secret-password"
    mud_start = mud.mark()
    mud.send(IAC_WILL_ECHO)
    try:
        wait_until(
            lambda: "negotiation_from_mud : WILL ECHO" in proxy.data_log_text()[-4000:],
            "the proxy to take the MUD's WILL ECHO",
        )
        client.line(secret)
        end = mud.wait_for(secret.encode(), mud_start)
        assert (secret + "\r\n").encode() in mud.raw(mud_start, end)
    finally:
        mud.send(IAC_WONT_ECHO)
    # the log is written as lines pass: a marker typed afterwards is logged after the secret
    marker = "e2e-after-echo-marker"
    wait_until(
        lambda: "negotiation_from_mud : WONT ECHO" in proxy.data_log_text()[-4000:],
        "the proxy to take the MUD's WONT ECHO",
    )
    client.line(marker)
    wait_until(lambda: marker in proxy.data_log_text(), "the marker in the network data log")
    log = proxy.data_log_text()
    assert secret not in log
    assert f"<input while echo is off, {len(secret)} chars>" in log
