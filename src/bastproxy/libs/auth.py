# Project: bastproxy
# Filename: libs/auth.py
#
# File Description: the password check shared by the telnet and web logins
#
# By: Bast
"""The password rules shared by the telnet and the web login.

A stored password that is empty never matches. The default view password never matches. The
default full password matches only when the caller allows it, which the telnet login does for a
peer on the machine the proxy runs on.
"""

import hmac
import ipaddress

# the shipped defaults of plugins/core/proxy/plugin/_proxy.py (the ssc "proxypw" and
# "proxypwview" settings)
DEFAULT_PASSWORD = "defaultpass"  # nosec B105  # the shipped placeholder
DEFAULT_VIEW_PASSWORD = "defaultviewpass"  # nosec B105  # the shipped placeholder


def is_loopback_address(addr: object) -> bool:
    """Return True when addr is an IP literal on the loopback range.

    An IPv4-mapped IPv6 address is tested as its IPv4 address. A host name, an empty value
    or a value that is not an IP literal is not loopback.
    """
    text = str(addr).split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped.is_loopback
    return ip.is_loopback


def _same(submitted: bytes, expected: str) -> bool:
    return hmac.compare_digest(submitted, expected.encode("utf-8"))


def check_password(
    submitted: str, full: str, view: str, *, allow_default_full: bool = False
) -> bool | None:
    """Compare a submitted password with the full and view passwords.

    Returns None for no match, False for the full password and True for the view password.
    Both candidates are always compared, in constant time. An empty stored password is not a
    candidate, the default full password is a candidate only with ``allow_default_full``, and
    the default view password is never a candidate.
    """
    data = submitted.encode("utf-8")
    full_ok = bool(full) and (full != DEFAULT_PASSWORD or allow_default_full)
    view_ok = bool(view) and view != DEFAULT_VIEW_PASSWORD
    full_match = _same(data, full) and full_ok
    view_match = _same(data, view) and view_ok
    if full_match:
        return False
    if view_match:
        return True
    return None
