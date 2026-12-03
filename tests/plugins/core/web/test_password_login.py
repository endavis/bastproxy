"""Password login at /login (#909). Passwords here are made up."""

import asyncio
import dataclasses
import hmac
import logging
import re
from pathlib import Path
from typing import Any

import pytest

from bastproxy.plugins.core.web.libs import _server
from bastproxy.plugins.core.web.libs._auth import LoginLimiter
from bastproxy.plugins.core.web.libs._http import CSP, Request, serialize
from bastproxy.plugins.core.web.libs._server import WebApp, WebServer
from bastproxy.plugins.core.web.libs._store import PageStore

from .conftest import http_get, to_html

FULL = "s3cret-full"
VIEW = "s3cret-view"
ORIGIN = "http://proxy.test:9"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Login:
    """An app with known passwords, a fake clock and a recorded delay."""

    def __init__(self, full: str = FULL, view: str = VIEW) -> None:
        self.clock = Clock()
        self.delays: list[float] = []
        self.passwords = (full, view)
        self.app = WebApp(
            PageStore(),
            to_html=to_html,
            passwords=lambda: self.passwords,
            password_command=lambda: "#bp.core.proxy.proxypw",
            limiter=LoginLimiter(clock=self.clock),
            sleep=self._sleep,
            allowed_origins=lambda: [ORIGIN],
            client_dir=lambda: None,
        )

    async def _sleep(self, seconds: float) -> None:
        self.delays.append(seconds)

    def pair(self) -> tuple[str, str]:
        return self.app.forms.new()

    async def post(
        self,
        password: str,
        *,
        client: str = "127.0.0.1",
        tls: bool = False,
        token: tuple[str | None, str | None] | None = None,
        headers: dict[str, str] | None = None,
        next_path: str | None = None,
        fields: dict[str, str] | None = None,
    ) -> Any:
        cookie, field = token if token is not None else self.pair()
        form = {"password": password, "csrf": field or ""}
        if next_path is not None:
            form["next"] = next_path
        form.update(fields or {})
        if field is None:
            del form["csrf"]
        request = Request(
            "POST",
            "/login",
            cookies={"bplogin": cookie} if cookie is not None else {},
            headers=headers or {},
            form=form,
            client=client,
            tls=tls,
        )
        return await self.app.dispatch(request)


def session_of(response: Any) -> str:
    cookies = [v for k, v in response.headers if k == "Set-Cookie" and v.startswith("bpsession=")]
    assert len(cookies) == 1
    return str(cookies[0].split(";")[0].split("=", 1)[1])


def fresh(body: bytes) -> bytes:
    """A form body with its per-render token removed, for comparing two of them."""
    return re.sub(rb"name='csrf' value='[0-9a-f]+'", b"", body)


async def test_the_proxy_password_starts_a_full_session() -> None:
    login = Login()
    response = await login.post(FULL, next_path="/webclient/")
    assert response.status == 303
    assert ("Location", "/webclient/") in response.headers
    assert login.app.sessions.lookup(session_of(response)) is False
    assert login.delays == []


async def test_the_view_password_starts_a_view_only_session() -> None:
    login = Login()
    response = await login.post(VIEW)
    assert response.status == 303
    assert ("Location", "/") in response.headers
    assert login.app.sessions.lookup(session_of(response)) is True


async def test_a_good_login_clears_the_login_cookie() -> None:
    response = await Login().post(FULL)
    clear = [v for k, v in response.headers if v.startswith("bplogin=")]
    assert clear
    assert "Max-Age=0" in clear[0]


async def test_a_wrong_password_is_a_delayed_401_without_a_session() -> None:
    login = Login()
    response = await login.post("nope")
    assert response.status == 401
    assert b"Login failed." in response.body
    assert login.delays == [1.0]
    assert not any(v.startswith("bpsession=") for k, v in response.headers if k == "Set-Cookie")
    assert login.app.sessions.lookup(None) is None


async def test_both_passwords_are_compared_with_compare_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Any] = []
    real = hmac.compare_digest

    def spy(a: Any, b: Any) -> bool:
        calls.append((a, b))
        return bool(real(a, b))

    monkeypatch.setattr("bastproxy.plugins.core.web.libs._auth.hmac.compare_digest", spy)
    await Login().post(FULL)
    # one for the form token, two for the passwords
    assert len(calls) == 3


async def test_a_plain_post_from_off_loopback_is_403_and_never_checks_the_password() -> None:
    login = Login()
    response = await login.post(FULL, client="10.1.2.3")
    assert response.status == 403
    assert login.app.limiter._failures == {}


async def test_a_post_over_tls_from_anywhere_is_accepted() -> None:
    response = await Login().post(FULL, client="10.1.2.3", tls=True)
    assert response.status == 303


async def test_the_form_is_refused_off_loopback_without_tls() -> None:
    login = Login()
    request = Request("GET", "/login", client="10.1.2.3")
    assert (await login.app.dispatch(request)).status == 403
    assert (await login.app.dispatch(dataclasses.replace(request, tls=True))).status == 200


async def test_the_body_of_an_off_loopback_plain_post_is_not_read() -> None:
    app = WebApp(PageStore(), passwords=lambda: (FULL, VIEW))
    server = WebServer()
    server._app = app
    reader = asyncio.StreamReader()
    body = b"password=x&csrf=y"
    reader.feed_data(
        b"POST /login HTTP/1.1\r\nHost: x\r\nContent-Type: application/x-www-form-urlencoded\r\n"
        b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
    )

    class Writer:
        def get_extra_info(self, name: str) -> Any:
            return ("10.1.2.3", 4000) if name == "peername" else None

    response = await server._answer(reader, Writer())  # type: ignore[arg-type]
    assert response is not None
    assert response.status == 403
    reader.feed_eof()
    assert await reader.read() == body


# ---- the lockout ----


async def test_five_failures_lock_the_address_and_a_good_password_then_fails_too() -> None:
    login = Login()
    bodies = [(await login.post("bad")).body for _ in range(5)]
    assert login.app.limiter.locked("127.0.0.1")
    locked = await login.post(FULL)
    assert locked.status == 401
    assert fresh(locked.body) == fresh(bodies[0])
    assert {fresh(body) for body in bodies} == {fresh(bodies[0])}
    assert login.delays == [1.0] * 6


async def test_the_lockout_expires() -> None:
    login = Login()
    for _ in range(5):
        await login.post("bad")
    login.clock.now = 15 * 60
    assert (await login.post(FULL)).status == 303


async def test_another_address_is_not_locked() -> None:
    login = Login()
    for _ in range(5):
        await login.post("bad")
    assert (await login.post(FULL, client="::1")).status == 303


async def test_a_lockout_is_logged_with_the_address_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    login = Login()
    for _ in range(5):
        await login.post("hunter2-guess")
    await login.post(FULL)
    text = caplog.text
    assert "web login failed from 127.0.0.1" in text
    assert "web login locked out 127.0.0.1 for 900 seconds" in text
    for secret in (FULL, VIEW, "hunter2-guess"):
        assert secret not in text


async def test_an_ipv6_64_shares_one_bucket() -> None:
    login = Login()
    for number in range(5):
        await login.post("bad", client=f"2001:db8:1:2::{number + 1:x}", tls=True)
    assert (await login.post(FULL, client="2001:db8:1:2:ffff::9", tls=True)).status == 401
    assert (await login.post(FULL, client="2001:db8:1:3::1", tls=True)).status == 303


class CheckSpy:
    """Counts the calls that reach check_password."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls = 0
        real = _server.check_password

        def spy(*args: Any, **kwargs: Any) -> Any:
            self.calls += 1
            return real(*args, **kwargs)

        monkeypatch.setattr(_server, "check_password", spy)


def peer(number: int) -> str:
    return f"10.0.{number // 250}.{number % 250 + 1}"


async def throttled(login: Login) -> None:
    """Make failures from distinct clients until the global throttle is on."""
    login.app.limiter.threshold = 3
    for number in range(3):
        await login.post("bad", client=peer(number), tls=True)
    assert login.app.limiter.throttling()


async def test_below_the_threshold_nothing_is_throttled(monkeypatch: pytest.MonkeyPatch) -> None:
    spy = CheckSpy(monkeypatch)
    login = Login()
    for number in range(20):
        assert (await login.post("bad", client=peer(number), tls=True)).status == 401
    assert (await login.post(FULL, client=peer(99), tls=True)).status == 303
    assert spy.calls == 21


async def test_attempts_beyond_the_bucket_get_429_and_are_not_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    login = Login()
    await throttled(login)
    spy = CheckSpy(monkeypatch)
    results = await asyncio.gather(
        *(login.post("bad", client=peer(100 + n), tls=True) for n in range(10))
    )
    statuses = sorted(int(r.status) for r in results)
    assert statuses == [401] * 3 + [429] * 7
    assert spy.calls == 3


async def test_a_refused_attempt_counts_no_failure_and_waits_for_nothing() -> None:
    login = Login()
    await throttled(login)
    for _ in range(3):
        await login.post("bad", client=peer(50), tls=True)
    failures = len(login.app.limiter._failures.get(peer(50), ()))
    delays = len(login.delays)
    for _ in range(10):
        assert (await login.post("bad", client=peer(50), tls=True)).status == 429
    assert len(login.app.limiter._failures.get(peer(50), ())) == failures
    assert len(login.delays) == delays


async def test_a_correct_password_with_a_token_logs_in_and_without_one_gets_429() -> None:
    login = Login()
    await throttled(login)
    assert (await login.post(FULL, client=peer(60), tls=True)).status == 303
    for number in range(2):
        await login.post("bad", client=peer(61 + number), tls=True)
    refused = await login.post(FULL, client=peer(70), tls=True)
    assert refused.status == 429
    assert FULL.encode() not in refused.body


async def test_tokens_refill_with_time() -> None:
    login = Login()
    await throttled(login)
    for number in range(3):
        await login.post("bad", client=peer(80 + number), tls=True)
    assert (await login.post(FULL, client=peer(90), tls=True)).status == 429
    login.clock.now += 10.0
    assert (await login.post(FULL, client=peer(90), tls=True)).status == 303


async def test_the_throttle_expires_with_the_window() -> None:
    login = Login()
    await throttled(login)
    for number in range(3):
        await login.post("bad", client=peer(80 + number), tls=True)
    login.clock.now = 15 * 60
    # below the threshold again: failures are checked and a correct password logs in
    for number in range(2):
        assert (await login.post("bad", client=peer(120 + number), tls=True)).status == 401
    assert (await login.post(FULL, client=peer(130), tls=True)).status == 303


async def test_the_per_client_lockout_still_applies_and_skips_the_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    login = Login()
    for _ in range(5):
        await login.post("bad", client=peer(7), tls=True)
    spy = CheckSpy(monkeypatch)
    locked = await login.post(FULL, client=peer(7), tls=True)
    assert locked.status == 401
    assert spy.calls == 0
    assert (await login.post(FULL, client=peer(8), tls=True)).status == 303


async def test_a_flood_never_reaches_check_password_more_than_the_bucket_allows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    login = Login()
    await throttled(login)
    spy = CheckSpy(monkeypatch)
    results = await asyncio.gather(
        *(login.post("bad", client=peer(200 + n), tls=True) for n in range(300))
    )
    assert spy.calls == 3
    assert sum(1 for r in results if r.status == 429) == 297


async def test_the_start_of_the_throttle_is_logged_once_without_address_or_password(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    login = Login()
    await throttled(login)
    for number in range(6):
        await login.post("bad", client=peer(140 + number), tls=True)
    lines = [r.getMessage() for r in caplog.records if "throttled" in r.getMessage()]
    assert lines == ["web login password checks are throttled after repeated failures"]
    assert "bad" not in lines[0]


# ---- CSRF ----


@pytest.mark.parametrize(
    "headers",
    [
        {"origin": "http://evil.example"},
        {"origin": "null"},
        {"origin": "http://proxy.test:9, http://proxy.test:9"},
        {"sec-fetch-site": "cross-site"},
        {"sec-fetch-site": "same-site"},
        {"sec-fetch-site": "same-origin", "origin": "http://evil.example"},
    ],
)
async def test_a_cross_site_post_is_403_and_not_counted(headers: dict[str, str]) -> None:
    login = Login()
    response = await login.post(FULL, headers=headers)
    assert response.status == 403
    assert login.delays == []
    assert login.app.limiter._failures == {}


async def test_a_same_origin_post_is_accepted() -> None:
    for headers in ({"origin": ORIGIN}, {"sec-fetch-site": "same-origin", "origin": ORIGIN}):
        assert (await Login().post(FULL, headers=headers)).status == 303
    assert (await Login().post(FULL, headers={"sec-fetch-site": "none"})).status == 303


async def test_a_missing_or_mismatched_form_token_is_403_and_not_counted() -> None:
    login = Login()
    cookie, field = login.pair()
    other_cookie, other_field = login.pair()
    for token in (
        (None, field),
        (cookie, None),
        (cookie, other_field),
        (other_cookie, field),
        (cookie, "x"),
    ):
        response = await login.post(FULL, token=token)
        assert response.status == 403
    assert login.delays == []
    assert login.app.limiter._failures == {}


# ---- default and empty passwords ----


@pytest.mark.parametrize("full", ["defaultpass", ""])
async def test_login_is_refused_while_the_proxy_password_is_the_default(full: str) -> None:
    login = Login(full=full)
    response = await login.post(full)
    assert response.status == 403
    assert b"#bp.core.proxy.proxypw" in response.body
    assert login.delays == []
    assert login.app.limiter._failures == {}
    assert (await login.post("defaultpass")).status == 403


async def test_the_default_view_password_does_not_log_in() -> None:
    login = Login(view="defaultviewpass")
    assert (await login.post("defaultviewpass")).status == 401
    assert (await login.post(FULL)).status == 303


async def test_the_app_default_passwords_refuse_a_login() -> None:
    app = WebApp(PageStore())
    cookie, field = app.forms.new()
    request = Request(
        "POST",
        "/login",
        cookies={"bplogin": cookie},
        form={"password": "defaultpass", "csrf": field},
        client="127.0.0.1",
    )
    assert (await app.dispatch(request)).status == 403


# ---- the form, methods and redirects ----


async def test_the_form_has_the_policy_a_cookie_and_no_script() -> None:
    login = Login()
    response = await login.app.dispatch(
        Request("GET", "/login", query={"next": "/webclient/"}, client="127.0.0.1")
    )
    assert response.status == 200
    assert response.csp == CSP
    assert b"<script" not in response.body
    assert b"name='csrf'" in response.body
    assert b"value='/webclient/'" in response.body
    assert b"autocomplete='current-password'" in response.body
    cookie = dict(response.headers)["Set-Cookie"]
    assert cookie.startswith("bplogin=")
    for part in ("HttpOnly", "SameSite=Strict", "Path=/login", "Max-Age=600"):
        assert part in cookie
    assert "Secure" not in cookie


async def test_the_form_cookie_is_secure_when_the_session_cookie_is() -> None:
    app = WebApp(PageStore(), secure_cookie=lambda: True)
    response = await app.dispatch(Request("GET", "/login", client="127.0.0.1"))
    assert "; Secure" in dict(response.headers)["Set-Cookie"]


async def test_a_hostile_next_is_not_echoed_into_the_form() -> None:
    login = Login()
    request = Request("GET", "/login", query={"next": "//evil.example"}, client="127.0.0.1")
    response = await login.app.dispatch(request)
    assert b"evil.example" not in response.body
    posted = await login.post(FULL, next_path="https://evil.example/")
    assert ("Location", "/") in posted.headers


@pytest.mark.parametrize("method", ["PUT", "DELETE", "PATCH", "HEAD"])
async def test_other_methods_on_login_are_405_allow_get_post(method: str) -> None:
    response = await Login().app.dispatch(Request(method, "/login", client="127.0.0.1"))
    assert response.status == 405
    assert ("Allow", "GET, POST") in response.headers


async def test_a_post_elsewhere_is_still_405_allow_get() -> None:
    response = await Login().app.dispatch(Request("POST", "/login/x", client="127.0.0.1"))
    assert response.status == 405
    assert ("Allow", "GET") in response.headers


async def test_the_login_link_paths_are_unchanged() -> None:
    login = Login()
    assert (await login.app.dispatch(Request("GET", "/login/", client="127.0.0.1"))).status == 404
    token = login.app.logins.issue()
    response = await login.app.dispatch(Request("GET", f"/login/{token}"))
    assert response.status == 303
    assert ("Location", "/") in response.headers


async def test_a_wrong_password_form_carries_a_fresh_token() -> None:
    login = Login()
    first = await login.post("bad")
    second = await login.post("bad")
    tokens = {dict(r.headers)["Set-Cookie"].split(";")[0] for r in (first, second)}
    assert len(tokens) == 2


# ---- over a real listener ----


async def test_a_full_login_over_a_real_listener() -> None:
    login = Login()
    server = WebServer()
    port = await server.start("127.0.0.1", 0, login.app, None)
    try:
        status, headers, body = await http_get(
            port, b"GET /login?next=/webclient/ HTTP/1.1\r\nHost: x\r\n\r\n"
        )
        assert status == 200
        cookie = headers["set-cookie"].split(";")[0]
        field = re.search(rb"name='csrf' value='([0-9a-f]+)'", body)
        assert field is not None
        payload = f"password={FULL}&csrf={field.group(1).decode()}&next=%2Fwebclient%2F".encode()
        raw = (
            b"POST /login HTTP/1.1\r\nHost: x\r\n"
            b"Content-Type: application/x-www-form-urlencoded\r\n"
            + f"Cookie: {cookie}\r\nContent-Length: {len(payload)}\r\n\r\n".encode()
            + payload
        )
        status, headers, _ = await http_get(port, raw)
        assert status == 303
        assert headers["location"] == "/webclient/"
        assert len(login.app.sessions._sessions) == 1
        # a body that is not a form
        bad = b"POST /login HTTP/1.1\r\nHost: x\r\nContent-Length: 3\r\n\r\nabc"
        assert (await http_get(port, bad))[0] == 415
        none = b"POST /login HTTP/1.1\r\nHost: x\r\n\r\n"
        assert (await http_get(port, none))[0] == 411
    finally:
        server.close()
        await server.wait_closed()


# ---- the referrer policy of the login form (#914) ----


def referrer_of(response: Any) -> str:
    head = serialize(response).decode("latin-1").split("\r\n\r\n")[0]
    headers = dict(line.split(": ", 1) for line in head.split("\r\n")[1:])
    return headers["Referrer-Policy"]


async def test_the_login_form_has_the_same_origin_referrer_policy() -> None:
    login = Login()
    response = await login.app.dispatch(Request("GET", "/login", client="127.0.0.1"))
    assert response.status == 200
    assert response.referrer_policy == "same-origin"
    assert referrer_of(response) == "same-origin"


async def test_a_wrong_password_form_has_the_same_origin_referrer_policy() -> None:
    response = await Login().post("bad")
    assert response.status == 401
    assert referrer_of(response) == "same-origin"


async def test_other_login_responses_keep_no_referrer(tmp_path: Path) -> None:
    login = Login()
    login.app._client_dir = lambda: tmp_path
    good = await login.post(FULL, headers={"origin": ORIGIN})
    assert good.status == 303
    assert referrer_of(good) == "no-referrer"
    for path in ("/", "/p/unknown"):
        response = await login.app.dispatch(Request("GET", path, client="127.0.0.1"))
        assert referrer_of(response) == "no-referrer"
    redirect = await login.app.dispatch(Request("GET", "/webclient/", client="127.0.0.1"))
    assert redirect.status == 303
    assert referrer_of(redirect) == "no-referrer"


async def test_the_form_post_needs_the_real_origin_not_null() -> None:
    login = Login()
    assert (await login.post(FULL, headers={"origin": "null"})).status == 403
    assert (await login.post(FULL, headers={"origin": ORIGIN})).status == 303


async def test_the_referrer_policy_over_a_real_listener() -> None:
    login = Login()
    server = WebServer()
    port = await server.start("127.0.0.1", 0, login.app, None)
    try:
        for path, expected in (("/login", "same-origin"), ("/p/unknown", "no-referrer")):
            raw = f"GET {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode()
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(raw)
            await writer.drain()
            data = await reader.read()
            writer.close()
            assert f"Referrer-Policy: {expected}\r\n".encode() in data
    finally:
        server.close()
        await server.wait_closed()


# --- the index without a session (#943) ---


async def test_the_root_without_a_session_leads_to_the_login_form() -> None:
    login = Login()
    response = await login.app.dispatch(Request("GET", "/", client="127.0.0.1"))
    assert response.status == 303
    assert ("Location", "/login?next=/") in response.headers


async def test_the_root_leads_to_the_form_off_loopback_over_tls() -> None:
    login = Login()
    request = Request("GET", "/", client="10.1.2.3", tls=True)
    response = await login.app.dispatch(request)
    assert response.status == 303
    assert ("Location", "/login?next=/") in response.headers


async def test_the_root_off_loopback_without_tls_is_401_naming_both_commands() -> None:
    login = Login()
    response = await login.app.dispatch(Request("GET", "/", client="10.1.2.3"))
    assert response.status == 401
    assert b"the login command" in response.body
    assert b"#bp.core.proxy.proxypw" in response.body


@pytest.mark.parametrize("full", [_server.DEFAULT_PASSWORD, ""])
async def test_the_root_with_no_real_password_is_401_naming_both_commands(full: str) -> None:
    login = Login(full=full)
    response = await login.app.dispatch(Request("GET", "/", client="127.0.0.1"))
    assert response.status == 401
    assert b"the login command" in response.body
    assert b"#bp.core.proxy.proxypw" in response.body


@pytest.mark.parametrize("path", ["/data/", "/test/web/page"])
async def test_other_routes_without_a_session_keep_the_old_401(path: str) -> None:
    login = Login()
    login.app.routes.add("plugins.test.web", "page", lambda: "ok", "Page")
    response = await login.app.dispatch(Request("GET", path, client="127.0.0.1"))
    assert response.status == 401
    assert b"open the link." in response.body
    assert b"proxypw" not in response.body
