# Project: bastproxy
# Filename: plugins/core/web/libs/_auth.py
#
# File Description: password login helpers for the web plugin
#
# By: Bast
"""Password login helpers: the failure limiter, the form token, and the password check."""

# Standard Library
import hashlib
import hmac
import re
import secrets
import urllib.parse

from bastproxy.libs.auth import (
    CHECK_BURST,
    CHECK_INTERVAL,
    DEFAULT_PASSWORD,
    DEFAULT_VIEW_PASSWORD,
    FAILURE_WINDOW,
    LOCKOUT_SECONDS,
    LOGIN_FAIL_DELAY,
    LOGIN_LIMITER,
    MAX_ADDRESSES,
    MAX_FAILURES,
    THROTTLE_THRESHOLD,
    LoginLimiter,
    check_password,
    client_bucket,
)

CANRELOAD = False

__all__ = [
    "CHECK_BURST",
    "CHECK_INTERVAL",
    "DEFAULT_PASSWORD",
    "DEFAULT_VIEW_PASSWORD",
    "FAILURE_WINDOW",
    "LOCKOUT_SECONDS",
    "LOGIN_FAIL_DELAY",
    "LOGIN_LIMITER",
    "MAX_ADDRESSES",
    "MAX_FAILURES",
    "THROTTLE_THRESHOLD",
    "LoginLimiter",
    "check_password",
    "client_bucket",
]

MAX_NEXT = 512

_NEXT_RE = re.compile(r"^[\x20-\x7e]+$")


class FormTokens:
    """Stateless double-submit tokens for the login form.

    The cookie holds a random value; the hidden field holds its HMAC under a per-process
    secret, so a cross-site page can neither read nor forge the pair.
    """

    def __init__(self) -> None:
        self._secret = secrets.token_bytes(32)

    def _sign(self, cookie: str) -> str:
        return hmac.new(self._secret, cookie.encode("utf-8"), hashlib.sha256).hexdigest()

    def new(self) -> tuple[str, str]:
        """Return a fresh (cookie value, form field value) pair."""
        cookie = secrets.token_urlsafe(32)
        return cookie, self._sign(cookie)

    def verify(self, cookie: str | None, field: str | None) -> bool:
        """True when the field is the signature of the cookie."""
        if not cookie or not field:
            return False
        return hmac.compare_digest(self._sign(cookie).encode("utf-8"), field.encode("utf-8"))


def safe_next(value: str | None) -> str:
    """Return a same-origin relative path to go to after login, else "/"."""
    if (
        not value
        or len(value) > MAX_NEXT
        or not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or not _NEXT_RE.match(value)
    ):
        return "/"
    parts = urllib.parse.urlsplit(value)
    if parts.scheme or parts.netloc:
        return "/"
    return value
