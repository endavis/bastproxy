"""The password check shared by the telnet and web logins (#1112)."""

import hmac
from typing import Any

import pytest

from bastproxy.libs import auth
from bastproxy.libs.auth import (
    DEFAULT_PASSWORD,
    DEFAULT_VIEW_PASSWORD,
    check_password,
    is_loopback_address,
)


def test_real_passwords_match() -> None:
    assert check_password("full1", "full1", "view1") is False
    assert check_password("view1", "full1", "view1") is True


@pytest.mark.parametrize("submitted", ["wrong", "", " full1"])
def test_wrong_or_empty_input_does_not_match(submitted: str) -> None:
    assert check_password(submitted, "full1", "view1") is None


def test_empty_stored_passwords_never_match() -> None:
    assert check_password("", "", "") is None
    assert check_password("", "full1", "") is None
    assert check_password("", "", "view1") is None
    assert check_password("x", "", "") is None


def test_default_full_password_needs_permission() -> None:
    assert check_password(DEFAULT_PASSWORD, DEFAULT_PASSWORD, "view1") is None
    assert (
        check_password(DEFAULT_PASSWORD, DEFAULT_PASSWORD, "view1", allow_default_full=True)
        is False
    )


def test_default_view_password_never_matches() -> None:
    assert check_password(DEFAULT_VIEW_PASSWORD, "full1", DEFAULT_VIEW_PASSWORD) is None
    assert (
        check_password(
            DEFAULT_VIEW_PASSWORD, "full1", DEFAULT_VIEW_PASSWORD, allow_default_full=True
        )
        is None
    )


def test_both_candidates_are_compared_as_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, Any]] = []
    real = hmac.compare_digest

    def spy(a: Any, b: Any) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(auth.hmac, "compare_digest", spy)
    assert check_password("full1", "full1", "view1") is False
    assert calls == [(b"full1", b"full1"), (b"full1", b"view1")]


@pytest.mark.parametrize("addr", ["127.0.0.1", "127.1.2.3", "::1", "::ffff:127.0.0.1"])
def test_loopback_addresses(addr: str) -> None:
    assert is_loopback_address(addr) is True


@pytest.mark.parametrize(
    "addr", ["203.0.113.7", "::ffff:203.0.113.7", "2001:db8::1", "localhost", "", None, 5]
)
def test_not_loopback_addresses(addr: object) -> None:
    assert is_loopback_address(addr) is False


def test_the_shared_limiter_is_one_instance_with_the_web_rules() -> None:
    assert isinstance(auth.LOGIN_LIMITER, auth.LoginLimiter)
    assert auth.LOGIN_LIMITER.max_failures == 5
    assert auth.LOGIN_LIMITER.window == 15 * 60
    assert auth.LOGIN_LIMITER.lockout == 15 * 60
    assert auth.LOGIN_FAIL_DELAY == 1.0


def test_the_web_module_reexports_the_same_objects() -> None:
    from bastproxy.plugins.core.web.libs import _auth

    assert _auth.LOGIN_LIMITER is auth.LOGIN_LIMITER
    assert _auth.LoginLimiter is auth.LoginLimiter
    assert _auth.client_bucket is auth.client_bucket
    assert _auth.LOGIN_FAIL_DELAY == auth.LOGIN_FAIL_DELAY


def test_reset_clears_failures_lockouts_and_throttle_state() -> None:
    limiter = auth.LoginLimiter(threshold=2, burst=1)
    for _ in range(5):
        limiter.fail("203.0.113.7")
    limiter.fail("198.51.100.1")
    assert limiter.locked("203.0.113.7")
    assert limiter.throttling()
    assert limiter.allow_check()
    assert not limiter.allow_check()
    limiter.reset()
    assert not limiter.locked("203.0.113.7")
    assert not limiter.throttling()
    assert limiter.allow_check()
    assert not limiter.throttle_started()
    # one failure after a reset starts from zero
    assert limiter.fail("198.51.100.1") is False


def test_the_shared_limiter_is_reset_between_tests_in_this_module() -> None:
    auth.LOGIN_LIMITER.reset()
    for _ in range(5):
        auth.LOGIN_LIMITER.fail("192.0.2.9")
    assert auth.LOGIN_LIMITER.locked("192.0.2.9")
    auth.LOGIN_LIMITER.reset()
    assert not auth.LOGIN_LIMITER.locked("192.0.2.9")
