"""Helpers that format a client's network address and connection type for logs."""

import ipaddress

_TYPE_LABELS: dict[str, str] = {"telnet": "telnet", "websocket": "web"}


def format_address(addr: object, port: object) -> str:
    """Format an address and port, bracketing IPv6 addresses.

    Args:
        addr: an IPv4 address, IPv6 address (optionally bracketed or with a
            zone id such as ``fe80::1%eth0``) or host name.
        port: the port.

    Returns:
        ``addr:port`` or ``[addr]:port`` for IPv6.

    """
    text = str(addr)
    if text.startswith("[") and text.endswith("]"):
        return f"{text}:{port}"
    if ":" in text:
        bare = text.split("%", 1)[0]
        try:
            ipaddress.IPv6Address(bare)
        except ValueError:
            return f"{text}:{port}"
        return f"[{text}]:{port}"
    return f"{text}:{port}"


def client_type_label(conn_type: str | None) -> str:
    """Return a short label for a client connection type.

    Args:
        conn_type: ``telnet``, ``websocket``, another value, or None.

    Returns:
        ``telnet`` or ``web`` for known types, the value itself for others,
        and ``-`` for None or an empty value.

    """
    if not conn_type:
        return "-"
    return _TYPE_LABELS.get(conn_type, conn_type)
