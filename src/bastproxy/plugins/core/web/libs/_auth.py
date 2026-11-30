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
import time
import urllib.parse
from collections import OrderedDict, deque
from collections.abc import Callable

CANRELOAD = False

# the shipped defaults of plugins/core/proxy/plugin/_proxy.py (the ssc "proxypw" and
# "proxypwview" settings); a login with either one is refused
DEFAULT_PASSWORD = "defaultpass"  # nosec B105  # the shipped placeholder, refused as a login
DEFAULT_VIEW_PASSWORD = "defaultviewpass"  # nosec B105  # the shipped placeholder, refused as a login

MAX_FAILURES = 5
FAILURE_WINDOW = 15 * 60
LOCKOUT_SECONDS = 15 * 60
MAX_ADDRESSES = 1000
MAX_NEXT = 512

_NEXT_RE = re.compile(r"^[\x20-\x7e]+$")


class LoginLimiter:
    """Per-address failure counting: too many failures in a window lock the address out.

    A lockout expires by itself. At most ``cap`` addresses are kept, oldest dropped first.
    """

    def __init__(
        self,
        *,
        max_failures: int = MAX_FAILURES,
        window: float = FAILURE_WINDOW,
        lockout: float = LOCKOUT_SECONDS,
        cap: int = MAX_ADDRESSES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_failures = max_failures
        self.window = window
        self.lockout = lockout
        self.cap = cap
        self._clock = clock
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()
        self._locked: dict[str, float] = {}

    def _prune(self, address: str) -> None:
        now = self._clock()
        until = self._locked.get(address)
        if until is not None and until <= now:
            del self._locked[address]
            self._failures.pop(address, None)
        failures = self._failures.get(address)
        if failures is not None:
            while failures and failures[0] <= now - self.window:
                failures.popleft()
            if not failures:
                del self._failures[address]

    def locked(self, address: str) -> bool:
        """True while the address is locked out."""
        self._prune(address)
        return address in self._locked

    def fail(self, address: str) -> bool:
        """Count a failure; return True when it locks the address out."""
        self._prune(address)
        if address in self._locked:
            return False
        failures = self._failures.setdefault(address, deque())
        self._failures.move_to_end(address)
        failures.append(self._clock())
        locked = len(failures) >= self.max_failures
        if locked:
            self._locked[address] = self._clock() + self.lockout
        while len(self._failures) > self.cap:
            dropped, _ = self._failures.popitem(last=False)
            self._locked.pop(dropped, None)
        return locked

    def succeed(self, address: str) -> None:
        """Forget the failures of an address after a good login."""
        self._failures.pop(address, None)
        self._locked.pop(address, None)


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


def _same(submitted: bytes, expected: str) -> bool:
    return hmac.compare_digest(submitted, expected.encode("utf-8"))


def check_password(submitted: str, full: str, view: str) -> bool | None:
    """Compare a submitted password with the full and view passwords.

    Returns None for no match, else True when the match is the view password. Both candidates
    are always compared, in constant time. A view password that is the default or empty is
    not a candidate.
    """
    data = submitted.encode("utf-8")
    full_match = _same(data, full) and bool(full)
    view_ok = bool(view) and view != DEFAULT_VIEW_PASSWORD
    view_match = _same(data, view) and view_ok
    if full_match:
        return False
    if view_match:
        return True
    return None
