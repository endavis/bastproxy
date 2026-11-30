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
import ipaddress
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
# past this many failures across all clients within the window, password checks are throttled
# globally: a token bucket of CHECK_BURST checks that refills one per CHECK_INTERVAL seconds
THROTTLE_THRESHOLD = 50
CHECK_BURST = 3
CHECK_INTERVAL = 10.0
MAX_NEXT = 512

_NEXT_RE = re.compile(r"^[\x20-\x7e]+$")


def client_bucket(address: str) -> str:
    """The limiter key of a client: an IPv4 address as is, an IPv6 address as its /64 network.

    An IPv4-mapped IPv6 address is keyed as the IPv4 address. A value that is not an address
    is returned unchanged.
    """
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return str(ip)


class LoginLimiter:
    """Failure counting: too many failures lock a client out and, overall, throttle checks.

    Per key (see ``client_bucket``), ``max_failures`` failures in ``window`` lock it out for
    ``lockout`` seconds. Across all keys, ``threshold`` failures within ``window`` start a
    throttle: ``allow_check`` then hands out at most ``burst`` password checks at once and
    one more per ``interval`` seconds, and refuses the rest. The throttle ends when the
    failures leave the window. Lockouts expire by themselves. At most ``cap`` keys with
    failures are kept, oldest dropped first; a key that is locked out is never dropped.
    """

    def __init__(
        self,
        *,
        max_failures: int = MAX_FAILURES,
        window: float = FAILURE_WINDOW,
        lockout: float = LOCKOUT_SECONDS,
        cap: int = MAX_ADDRESSES,
        threshold: int = THROTTLE_THRESHOLD,
        burst: int = CHECK_BURST,
        interval: float = CHECK_INTERVAL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_failures = max_failures
        self.window = window
        self.lockout = lockout
        self.cap = cap
        self.threshold = threshold
        self.burst = burst
        self.interval = interval
        self._clock = clock
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()
        self._locked: dict[str, float] = {}
        # old entries drop with the window; the bound keeps a flood from growing it
        self._global: deque[float] = deque(maxlen=max(threshold, 1))
        self._tokens = float(burst)
        self._refilled = 0.0
        self._throttling = False
        self._started = False

    def _prune(self, address: str) -> None:
        now = self._clock()
        until = self._locked.get(address)
        if until is not None and until <= now:
            del self._locked[address]
        failures = self._failures.get(address)
        if failures is not None:
            while failures and failures[0] <= now - self.window:
                failures.popleft()
            if not failures:
                del self._failures[address]

    def throttling(self) -> bool:
        """True while failures across all clients are at or past the threshold."""
        now = self._clock()
        while self._global and self._global[0] <= now - self.window:
            self._global.popleft()
        return len(self._global) >= self.threshold

    def allow_check(self) -> bool:
        """Take a password check; False means refuse the attempt without checking it.

        Always True below the threshold. Past it, a check needs a token from the bucket.
        """
        if not self.throttling():
            self._throttling = False
            return True
        now = self._clock()
        if not self._throttling:
            self._throttling = True
            self._started = True
            self._tokens = float(self.burst)
            self._refilled = now
        self._tokens = min(float(self.burst), self._tokens + (now - self._refilled) / self.interval)
        self._refilled = now
        if self._tokens >= 1.0:
            self._tokens -= 1.0
            return True
        return False

    def throttle_started(self) -> bool:
        """True once after a throttle begins, so the caller can log it."""
        started, self._started = self._started, False
        return started

    def locked(self, address: str) -> bool:
        """True while the address is locked out."""
        self._prune(address)
        return address in self._locked

    def fail(self, address: str) -> bool:
        """Count a failure; return True when it locks the address out."""
        self._prune(address)
        if address in self._locked:
            return False
        now = self._clock()
        self.throttling()
        self._global.append(now)
        started = False
        failures = self._failures.setdefault(address, deque())
        self._failures.move_to_end(address)
        failures.append(now)
        if len(failures) >= self.max_failures:
            # a locked key lives only in _locked, so dropping old failures never frees it
            del self._failures[address]
            self._locked[address] = now + self.lockout
            started = True
        while len(self._failures) > self.cap:
            self._failures.popitem(last=False)
        if len(self._locked) > self.cap:
            self._locked = {key: until for key, until in self._locked.items() if until > now}
        return started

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
