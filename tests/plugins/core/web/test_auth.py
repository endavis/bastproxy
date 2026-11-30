"""The password login helpers: limiter, form token, next path and password check (#909)."""

import hmac
from typing import Any

import pytest

from bastproxy.plugins.core.web.libs import _auth
from bastproxy.plugins.core.web.libs._auth import (
    FormTokens,
    LoginLimiter,
    check_password,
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
