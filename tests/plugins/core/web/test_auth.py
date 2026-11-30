"""The password login helpers: limiter, form token, next path and password check (#909)."""

import hmac
from typing import Any

import pytest

from bastproxy.plugins.core.web.libs import _auth
from bastproxy.plugins.core.web.libs._auth import (
    FormTokens,
    LoginLimiter,
    check_password,
    client_bucket,
    safe_next,
)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def make() -> tuple[LoginLimiter, Clock]:
    clock = Clock()
    return LoginLimiter(clock=clock), clock


def test_five_failures_lock_the_address_out_for_fifteen_minutes() -> None:
    limiter, clock = make()
    assert [limiter.fail("a") for _ in range(5)] == [False, False, False, False, True]
    assert limiter.locked("a")
    assert not limiter.locked("b")
    clock.now = 15 * 60 - 1
    assert limiter.locked("a")
    clock.now = 15 * 60
    assert not limiter.locked("a")


def test_failures_outside_the_window_do_not_add_up() -> None:
    limiter, clock = make()
    for _ in range(4):
        limiter.fail("a")
    clock.now = 15 * 60 + 1
    assert limiter.fail("a") is False
    assert not limiter.locked("a")


def test_a_good_login_clears_the_failures() -> None:
    limiter, _ = make()
    for _ in range(4):
        limiter.fail("a")
    limiter.succeed("a")
    assert limiter.fail("a") is False


def test_the_address_table_is_capped() -> None:
    limiter = LoginLimiter(cap=3)
    for name in "abcd":
        limiter.fail(name)
    assert len(limiter._failures) == 3
    assert "a" not in limiter._failures


def test_cap_overflow_keeps_an_active_lockout() -> None:
    limiter = LoginLimiter(cap=3, threshold=10_000)
    for _ in range(5):
        limiter.fail("victim")
    assert limiter.locked("victim")
    for number in range(50):
        limiter.fail(f"other-{number}")
    assert limiter.locked("victim")
    assert len(limiter._failures) <= 3


def test_locked_entries_are_dropped_only_after_they_expire() -> None:
    limiter, clock = make()
    limiter.cap = 2
    limiter.threshold = 10_000
    for name in ("a", "b", "c"):
        for _ in range(5):
            limiter.fail(name)
    assert all(limiter.locked(name) for name in "abc")
    clock.now = 15 * 60
    limiter.fail("d")
    assert not any(limiter.locked(name) for name in "abc")
    assert len(limiter._locked) <= 1


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("127.0.0.1", "127.0.0.1"),
        ("2001:db8:1:2:aaaa:bbbb:cccc:dddd", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:1111:2222:3333:4444", "2001:db8:1:2::/64"),
        ("2001:db8:1:3::1", "2001:db8:1:3::/64"),
        ("::ffff:192.0.2.7", "192.0.2.7"),
        ("not-an-address", "not-an-address"),
    ],
)
def test_client_bucket(address: str, expected: str) -> None:
    assert client_bucket(address) == expected


def trip(limiter: LoginLimiter, count: int = 10) -> None:
    for number in range(count):
        limiter.fail(f"addr-{number}")


def test_below_the_threshold_every_check_is_allowed() -> None:
    limiter, _ = make()
    limiter.threshold = 10
    trip(limiter, 9)
    assert not limiter.throttling()
    assert all(limiter.allow_check() for _ in range(100))
    assert limiter.throttle_started() is False


def test_past_the_threshold_checks_need_tokens_that_refill() -> None:
    limiter, clock = make()
    limiter.threshold = 10
    trip(limiter)
    assert limiter.throttling()
    assert [limiter.allow_check() for _ in range(5)] == [True, True, True, False, False]
    assert limiter.throttle_started() is True
    assert limiter.throttle_started() is False
    clock.now = 9.9
    assert limiter.allow_check() is False
    clock.now = 10.0
    assert limiter.allow_check() is True
    assert limiter.allow_check() is False


def test_the_throttle_ends_with_the_window() -> None:
    limiter, clock = make()
    limiter.threshold = 10
    trip(limiter)
    assert [limiter.allow_check() for _ in range(4)] == [True, True, True, False]
    clock.now = 15 * 60
    assert not limiter.throttling()
    assert all(limiter.allow_check() for _ in range(10))


def test_the_failure_history_is_bounded() -> None:
    limiter, _ = make()
    for number in range(5000):
        limiter.fail(f"addr-{number}")
    assert len(limiter._global) <= 50
    assert limiter.throttling()


def test_a_form_token_verifies_only_its_own_pair() -> None:
    forms = FormTokens()
    cookie, field = forms.new()
    other_cookie, other_field = forms.new()
    assert forms.verify(cookie, field)
    assert not forms.verify(cookie, other_field)
    assert not forms.verify(other_cookie, field)
    assert not forms.verify(None, field)
    assert not forms.verify(cookie, None)
    assert not forms.verify("", "")
    assert not FormTokens().verify(cookie, field)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("/webclient/", "/webclient/"),
        ("/p/abc?x=1", "/p/abc?x=1"),
        (None, "/"),
        ("", "/"),
        ("//evil.example", "/"),
        ("https://evil.example/", "/"),
        ("evil", "/"),
        ("/\\evil.example", "/"),
        ("/a\r\nSet-Cookie: x=y", "/"),
        ("/a\x00b", "/"),
        ("/café", "/"),
        ("/" + "a" * 600, "/"),
        ("/ok" + "a" * 100, "/ok" + "a" * 100),
    ],
)
def test_safe_next(value: str | None, expected: str) -> None:
    assert safe_next(value) == expected


def test_check_password() -> None:
    assert check_password("s3cret-full", "s3cret-full", "s3cret-view") is False
    assert check_password("s3cret-view", "s3cret-full", "s3cret-view") is True
    assert check_password("nope", "s3cret-full", "s3cret-view") is None
    assert check_password("", "s3cret-full", "s3cret-view") is None


def test_the_default_or_empty_view_password_is_not_a_candidate() -> None:
    assert check_password("defaultviewpass", "s3cret-full", "defaultviewpass") is None
    assert check_password("", "s3cret-full", "") is None
    assert check_password("", "", "s3cret-view") is None


def test_both_candidates_are_compared_in_constant_time(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, Any]] = []
    real = hmac.compare_digest

    def spy(a: Any, b: Any) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(_auth.hmac, "compare_digest", spy)
    check_password("s3cret-full", "s3cret-full", "s3cret-view")
    assert len(calls) == 2
    assert all(isinstance(a, bytes) for a, _ in calls)
