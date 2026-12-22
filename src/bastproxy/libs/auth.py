# Project: bastproxy
# Filename: libs/auth.py
#
# File Description: the password check shared by the telnet and web logins
#
# By: Bast
"""The password rules and the failure limiter shared by the telnet and the web login.

A stored password that is empty never matches. The default view password never matches. The
default full password matches only when the caller allows it, which the telnet login does for a
peer on the machine the proxy runs on.

``LOGIN_LIMITER`` is the one failure counter both logins use. It lives in this module, which a
plugin reload does not unload, so its counts outlive a reload and exist when the web plugin is
disabled.
"""

import hmac
import ipaddress
import time
from collections import OrderedDict, deque
from collections.abc import Callable

# the shipped defaults of plugins/core/proxy/plugin/_proxy.py (the ssc "proxypw" and
# "proxypwview" settings)
DEFAULT_PASSWORD = "defaultpass"  # nosec B105  # the shipped placeholder
DEFAULT_VIEW_PASSWORD = "defaultviewpass"  # nosec B105  # the shipped placeholder

MAX_FAILURES = 5
FAILURE_WINDOW = 15 * 60
LOCKOUT_SECONDS = 15 * 60
MAX_ADDRESSES = 1000
# past this many failures across all clients within the window, password checks are throttled
# globally: a token bucket of CHECK_BURST checks that refills one per CHECK_INTERVAL seconds
THROTTLE_THRESHOLD = 50
CHECK_BURST = 3
CHECK_INTERVAL = 10.0
# pause before the next telnet or web password line after a wrong password
LOGIN_FAIL_DELAY = 1.0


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
        self._global: deque[float] = deque(maxlen=max(threshold, 1))
        self._tokens = float(burst)
        self._refilled = 0.0
        self._throttling = False
        self._started = False
        self.reset()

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

    def reset(self) -> None:
        """Forget all failures, lockouts and throttle state."""
        self._failures.clear()
        self._locked.clear()
        # old entries drop with the window; the bound keeps a flood from growing it
        self._global = deque(maxlen=max(self.threshold, 1))
        self._tokens = float(self.burst)
        self._refilled = 0.0
        self._throttling = False
        self._started = False


LOGIN_LIMITER = LoginLimiter()
