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


def local_port(writer: object) -> int | None:
    """Return the local (listener) port of a writer, or None when it cannot say.

    Args:
        writer: a stream writer whose ``get_extra_info("sockname")`` names the local socket.

    Returns:
        The port, or None for a writer without a usable socket name.

    """
    try:
        sockname = writer.get_extra_info("sockname")  # type: ignore[attr-defined]
    except Exception:
        return None
    if not isinstance(sockname, tuple | list) or len(sockname) < 2:
        return None
    port = sockname[1]
    if isinstance(port, bool) or not isinstance(port, int):
        return None
    return port


def protocol_label(conn_type: str | None, listener_port: int | None) -> str:
    """Return ``Telnet:9999`` or ``Web:9998`` for a client, just the protocol if no port.

    Args:
        conn_type: ``telnet``, ``websocket``, another value, or None.
        listener_port: the local port the client connected to, if known.

    Returns:
        The protocol name with the listener port when known.

    """
    names = {"telnet": "Telnet", "websocket": "Web"}
    name = names.get(conn_type or "", conn_type or "-")
    if isinstance(listener_port, int) and not isinstance(listener_port, bool):
        return f"{name}:{listener_port}"
    return name
