# Project: bastproxy
# Filename: plugins/core/web/libs/_server.py
#
# File Description: request dispatch and the asyncio connection handler
#
# By: Bast
"""The web application (request dispatch) and the listener."""

# Standard Library
import asyncio
import contextlib
import dataclasses
import functools
import html
import importlib.resources
import inspect
import json
import urllib.parse
from collections.abc import Awaitable, Callable, Iterable, Sequence
from http import HTTPStatus
from pathlib import Path
from typing import Any

from bastproxy.libs.auth import LOGIN_FAIL_DELAY
from bastproxy.libs.logger import get_logger

from . import _http
from ._auth import (
    DEFAULT_PASSWORD,
    DEFAULT_VIEW_PASSWORD,
    FormTokens,
    LoginLimiter,
    check_password,
    client_bucket,
    safe_next,
)
from ._client import read_client_file
from ._http import (
    CLIENT_CSP,
    HttpError,
    Request,
    Response,
    message_response,
    parse_head,
    read_form,
    read_head,
    redirect,
    serialize,
    text_response,
)
from ._render import (
    DATA_INDEX_PATH,
    render_data_index,
    render_index,
    render_login,
    render_page,
    render_table,
    render_table_page,
)
from ._store import CLIENT_SEGMENT, LoginTokens, PageStore, Route, RouteTable, SessionStore
from ._subscribe import topic_fields
from ._table import FILTER_PREFIX, TABLE_KEYS, parse_table_query
from ._tls import LOGGER_NAME, CertManager, is_loopback
from ._ws import (
    CLOSE_GOING_AWAY,
    PROTOCOL_VERSION,
    SocketConnection,
    SocketHub,
    envelope,
    handshake,
    is_upgrade,
    origin_of,
)

CANRELOAD = False

TLS_HANDSHAKE_TIMEOUT = 10
CLOSE_TIMEOUT = 5
PAGE_PREFIX = "/p/"
LOGIN_PREFIX = "/login/"
LOGIN_PATH = "/login"
LOGIN_COOKIE = "bplogin"
LOGIN_COOKIE_SECONDS = 600
SESSION_COOKIE = "bpsession"
TABLE_SCRIPT_PATH = "/static/table.js"
SOCKET_PATH = "/ws"
CLIENT_PREFIX = f"/{CLIENT_SEGMENT}/"
HANDLER_ERROR_STATUSES = (HTTPStatus.BAD_REQUEST, HTTPStatus.NOT_FOUND)


@functools.cache
def _table_script() -> bytes:
    """The one static script, read once from the package."""
    resource = importlib.resources.files("bastproxy.plugins.core.web") / "static" / "table.js"
    return resource.read_bytes()


class WebApp:
    """Turns a request into a response."""

    def __init__(
        self,
        pages: PageStore,
        *,
        routes: RouteTable | None = None,
        logins: LoginTokens | None = None,
        sessions: SessionStore | None = None,
        to_html: Callable[[str], str] = html.escape,
        login_command: Callable[[], str] = lambda: "the login command",
        secure_cookie: Callable[[], bool] = lambda: False,
        session_seconds: Callable[[], float] = lambda: 12 * 3600,
        client_dir: Callable[[], Path | None] = lambda: None,
        allowed_origins: Callable[[], Iterable[str]] = lambda: (),
        proxy_version: str = "",
        packages: Callable[[], list[dict[str, str]]] | None = None,
        passwords: Callable[[], tuple[str, str]] = lambda: (
            DEFAULT_PASSWORD,
            DEFAULT_VIEW_PASSWORD,
        ),
        password_command: Callable[[], str] = lambda: "the proxypw command",
        limiter: LoginLimiter | None = None,
        forms: FormTokens | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        fail_delay: float = LOGIN_FAIL_DELAY,
    ) -> None:
        self.pages = pages
        self.routes = routes if routes is not None else RouteTable()
        self.logins = logins if logins is not None else LoginTokens()
        self.sessions = sessions if sessions is not None else SessionStore()
        self._to_html = to_html
        self._login_command = login_command
        self._secure_cookie = secure_cookie
        self._session_seconds = session_seconds
        self._client_dir = client_dir
        self._allowed_origins = allowed_origins
        self._proxy_version = proxy_version
        self._packages = packages
        self._passwords = passwords
        self._password_command = password_command
        self.limiter = limiter if limiter is not None else LoginLimiter()
        self.forms = forms if forms is not None else FormTokens()
        self._sleep = sleep
        self._fail_delay = fail_delay

    def check_upgrade(self, request: Request) -> Response | None:
        """Check a socket upgrade request; None means it may go on, else the refusal.

        A request without a live session cookie is 401; one whose Origin is missing, repeated
        or not the proxy's own is 403.
        """
        if not self._has_session(request):
            return self._unauthorized()
        allowed = {
            origin
            for origin in (origin_of(url, strip_path=True) for url in self._allowed_origins())
            if origin is not None
        }
        origin = origin_of(request.headers.get("origin", ""))
        if origin is None or origin not in allowed:
            return message_response(HTTPStatus.FORBIDDEN, "the Origin is not allowed")
        return None

    def session_state(self, request: Request) -> bool | None:
        """Read the request's session once: None without a live session, else True if view-only."""
        return self.sessions.lookup(request.cookies.get(SESSION_COOKIE))

    def hello(self, connection_id: str, view_only: bool = False) -> dict[str, Any]:
        """The first message of a socket; it carries a connection id, never the session id.

        ``view_only`` tells the client whether its session may only look, so it can hide
        write actions instead of probing for them.
        """
        return envelope(
            "hello",
            protocol=PROTOCOL_VERSION,
            proxy=self._proxy_version,
            connection=connection_id,
            view_only=view_only,
            **topic_fields(self.routes, self._packages),
        )

    async def dispatch(self, request: Request) -> Response:
        """Answer one request.

        The order is: a method other than GET (405), a page token link, a login link, the
        index, the data index, a plugin route (these need a session, else 401), anything else
        (404).
        """
        path = request.path
        if path == LOGIN_PATH:
            if request.method == "GET":
                return self._login_form(request)
            if request.method == "POST":
                return await self._password_login(request)
            return message_response(HTTPStatus.METHOD_NOT_ALLOWED, extra=[("Allow", "GET, POST")])
        if request.method != "GET":
            return message_response(HTTPStatus.METHOD_NOT_ALLOWED, extra=[("Allow", "GET")])
        if path.startswith(PAGE_PREFIX):
            page = self.pages.get(path[len(PAGE_PREFIX) :])
            if page is not None:
                return Response(HTTPStatus.OK, "text/html; charset=utf-8", page.body)
        elif path.startswith(LOGIN_PREFIX):
            return self._login(path[len(LOGIN_PREFIX) :])
        elif path == TABLE_SCRIPT_PATH:
            return Response(HTTPStatus.OK, "text/javascript; charset=utf-8", _table_script())
        elif path.startswith(CLIENT_PREFIX):
            return await self._client(request, path[len(CLIENT_PREFIX) :])
        elif path == CLIENT_PREFIX.rstrip("/"):
            return self._client_root_redirect(request)
        elif path == "/":
            if not self._has_session(request):
                return self._root_unauthorized(request)
            return text_response(HTTPStatus.OK, render_index(self.routes.pages_by_owner()))
        elif path == DATA_INDEX_PATH:
            if not self._has_session(request):
                return self._unauthorized()
            return text_response(HTTPStatus.OK, render_data_index(self.routes.providers_by_owner()))
        elif (route := self.routes.match(path)) is not None:
            if not self._has_session(request):
                return self._unauthorized()
            return await self._call_handler(route, request)
        elif (index := self.routes.index_for_slash(path)) is not None:
            if not self._has_session(request):
                return self._unauthorized()
            location = index.path
            if request.query:
                location += "?" + urllib.parse.urlencode(request.query)
            return redirect(location)
        return message_response(HTTPStatus.NOT_FOUND)

    async def _client(self, request: Request, rest: str) -> Response:
        """Serve one file of the configured client bundle; every refusal is a 404."""
        base = self._client_dir()
        if base is None or not base.is_dir():
            return message_response(HTTPStatus.NOT_FOUND)
        if not self._has_session(request):
            return redirect(f"{LOGIN_PATH}?next={urllib.parse.quote(CLIENT_PREFIX + rest)}")
        found = await asyncio.to_thread(read_client_file, base, rest)
        if found is None:
            return message_response(HTTPStatus.NOT_FOUND)
        body, content_type = found
        return Response(HTTPStatus.OK, content_type, body, csp=CLIENT_CSP)

    def _client_root_redirect(self, request: Request) -> Response:
        """Answer the bare client prefix: to its trailing-slash form when a bundle is set."""
        base = self._client_dir()
        if base is None or not base.is_dir():
            return message_response(HTTPStatus.NOT_FOUND)
        location = CLIENT_PREFIX
        if request.query:
            location += "?" + urllib.parse.urlencode(request.query)
        return redirect(location)

    def _password_login_on(self) -> bool:
        """True when a real proxy password is set, so the login form can work."""
        full, _view = self._passwords()
        return bool(full) and full != DEFAULT_PASSWORD

    def _root_unauthorized(self, request: Request) -> Response:
        """The index without a session: the login form when it can work, else the 401 hint."""
        if self.transport_ok(request) and self._password_login_on():
            return redirect(f"{LOGIN_PATH}?next=/")
        text = (
            f"Not logged in. Run {self._login_command()} in your MUD client and open the link, "
            f"or set a password with {self._password_command()} and log in at {LOGIN_PATH}."
        )
        return message_response(HTTPStatus.UNAUTHORIZED, text)

    def _has_session(self, request: Request) -> bool:
        return self.sessions.is_valid(request.cookies.get(SESSION_COOKIE))

    def _unauthorized(self) -> Response:
        text = f"Not logged in. Run {self._login_command()} in your MUD client and open the link."
        return message_response(HTTPStatus.UNAUTHORIZED, text)

    def _login(self, token: str) -> Response:
        """Turn a login token into a session and a cookie, then go to the index."""
        view = self.logins.take(token)
        if view is None:
            return message_response(HTTPStatus.NOT_FOUND)
        return self._start_session(view, "/")

    def _start_session(
        self, view_only: bool, location: str, extra_cookies: Sequence[str] = ()
    ) -> Response:
        """Create a session and redirect to a location with its cookie (and any extra ones)."""
        lifetime = int(self._session_seconds())
        sid = self.sessions.create(lifetime, view_only=view_only)
        cookie = f"{SESSION_COOKIE}={sid}; HttpOnly; SameSite=Strict; Path=/; Max-Age={lifetime}"
        if self._secure_cookie():
            cookie += "; Secure"
        headers = [("Set-Cookie", cookie), *(("Set-Cookie", extra) for extra in extra_cookies)]
        return redirect(location, headers)

    def transport_ok(self, request: Request) -> bool:
        """True when a password may travel: TLS, or a peer on a loopback address.

        The peer is the socket address; X-Forwarded-For is never read.
        """
        return request.tls or is_loopback(request.client)

    def _login_cookie(self, value: str, max_age: int) -> str:
        cookie = f"{LOGIN_COOKIE}={value}; HttpOnly; SameSite=Strict; Path={LOGIN_PATH}"
        cookie += f"; Max-Age={max_age}"
        if self._secure_cookie():
            cookie += "; Secure"
        return cookie

    def _login_page(self, status: int, next_path: str, message: str = "") -> Response:
        """The login form with a fresh token pair; its cookie is set on the response."""
        cookie_value, field_value = self.forms.new()
        response = text_response(status, render_login(field_value, next_path, message))
        # a form POST under no-referrer sends `Origin: null`, which the CSRF check refuses;
        # same-origin gives the real Origin and still sends no referrer cross-origin (#914)
        response.referrer_policy = "same-origin"
        response.headers.append(
            ("Set-Cookie", self._login_cookie(cookie_value, LOGIN_COOKIE_SECONDS))
        )
        return response

    def _login_form(self, request: Request) -> Response:
        """Answer GET /login: the password form, over TLS or a loopback peer only."""
        if not self.transport_ok(request):
            return message_response(HTTPStatus.FORBIDDEN, "log in over TLS or from this machine")
        return self._login_page(HTTPStatus.OK, safe_next(request.query.get("next")))

    def _csrf_ok(self, request: Request) -> bool:
        """Check Sec-Fetch-Site and Origin; a missing header is allowed, a foreign one is not."""
        site = request.headers.get("sec-fetch-site")
        if site is not None and site not in ("same-origin", "none"):
            return False
        origin = request.headers.get("origin")
        if origin is None:
            return True
        allowed = {
            value
            for value in (origin_of(url, strip_path=True) for url in self._allowed_origins())
            if value is not None
        }
        normal = origin_of(origin)
        return normal is not None and normal in allowed

    async def _password_login(self, request: Request) -> Response:
        """Answer POST /login: the proxy password starts a full session, the view one view-only."""
        if not self.transport_ok(request):
            return message_response(HTTPStatus.FORBIDDEN, "log in over TLS or from this machine")
        if not self._csrf_ok(request):
            return message_response(
                HTTPStatus.FORBIDDEN, "the request did not come from the login form"
            )
        if not self.forms.verify(request.cookies.get(LOGIN_COOKIE), request.form.get("csrf")):
            return message_response(HTTPStatus.FORBIDDEN, "the login form expired; reload it")
        next_path = safe_next(request.form.get("next"))
        full, view = self._passwords()
        if not self._password_login_on():
            text = f"Password login is off. Set the proxy password with {self._password_command()}."
            return message_response(HTTPStatus.FORBIDDEN, text)
        logger = get_logger(LOGGER_NAME)
        address = client_bucket(request.client)
        # the only path to check_password: this client is not locked out, and the global
        # throttle (once active) gave this attempt a token
        if self.limiter.locked(address):
            return await self._failed(next_path)
        allowed = self.limiter.allow_check()
        if self.limiter.throttle_started():
            logger.warning("web login password checks are throttled after repeated failures")
        if not allowed:
            return message_response(
                HTTPStatus.TOO_MANY_REQUESTS,
                f"Too many failed logins. Try again later, or run {self._login_command()} "
                "in your MUD client and open the link.",
            )
        matched = check_password(request.form.get("password", ""), full, view)
        if matched is None:
            if self.limiter.fail(address):
                logger.warning(
                    "web login locked out %s for %d seconds", address, int(self.limiter.lockout)
                )
            else:
                logger.info("web login failed from %s", address)
            return await self._failed(next_path)
        self.limiter.succeed(address)
        return self._start_session(matched, next_path, [self._login_cookie("", 0)])

    async def _failed(self, next_path: str) -> Response:
        """The one answer to every failed login: the same page after the same delay."""
        await self._sleep(self._fail_delay)
        return self._login_page(HTTPStatus.UNAUTHORIZED, next_path, "Login failed.")

    async def _call_handler(self, route: Route, request: Request) -> Response:
        """Run a plugin handler (sync or async) under the timeout and build the response."""
        table = None
        if route.columns is not None:
            try:
                table = parse_table_query(request.query, route.columns)
            except HttpError as exc:
                return message_response(exc.status)
        routed = dataclasses.replace(request, subpath=route.subpath, table=table)
        try:
            async with asyncio.timeout(_http.HANDLER_TIMEOUT):
                result = route.handler(routed)
                if inspect.isawaitable(result):
                    result = await result
        except TimeoutError:
            get_logger(LOGGER_NAME).error("handler of %s timed out", route.path)
            return message_response(HTTPStatus.GATEWAY_TIMEOUT)
        except Exception:
            get_logger(LOGGER_NAME).error("handler of %s failed", route.path, exc_info=True)
            return message_response(HTTPStatus.INTERNAL_SERVER_ERROR)
        try:
            return self._convert(result, route, routed)
        except Exception:
            get_logger(LOGGER_NAME).error(
                "handler of %s returned an unusable response", route.path, exc_info=True
            )
            return message_response(HTTPStatus.INTERNAL_SERVER_ERROR)

    def _convert(self, result: Any, route: Route, request: Request) -> Response:
        """Turn a handler's dict into a response; anything else is a 500."""
        if isinstance(result, dict):
            kind = result.get("kind")
            if kind == "html":
                document = render_page(str(result["title"]), result["lines"], self._to_html)
                return text_response(HTTPStatus.OK, document)
            if kind == "table" and route.columns is not None and request.table is not None:
                table = render_table(
                    route.columns,
                    result["rows"],
                    query=request.table,
                    total=int(result["total"]),
                    base_path=route.path,
                    to_html=self._to_html,
                    extra={
                        key: value
                        for key, value in request.query.items()
                        if key not in TABLE_KEYS and not key.startswith(FILTER_PREFIX)
                    },
                )
                document = render_table_page(
                    str(result["title"]), result.get("lines", ""), table, self._to_html
                )
                return text_response(HTTPStatus.OK, document)
            if kind == "svg" and isinstance(result.get("svg"), str):
                return Response(
                    HTTPStatus.OK, "image/svg+xml; charset=utf-8", result["svg"].encode("utf-8")
                )
            if kind == "error" and result.get("status") in HANDLER_ERROR_STATUSES:
                return message_response(int(result["status"]), str(result.get("message", "")))
            if kind == "json":
                body = json.dumps(result["data"], default=str).encode("utf-8")
                return Response(HTTPStatus.OK, "application/json", body)
        get_logger(LOGGER_NAME).error("a handler returned %s, not a response dict", type(result))
        return message_response(HTTPStatus.INTERNAL_SERVER_ERROR)


class WebServer:
    """The asyncio listener: connection cap, optional TLS per connection, and dispatch."""

    def __init__(self) -> None:
        self.tls = False
        self.address = ""
        self.port = 0
        self._server: asyncio.Server | None = None
        self._closed: asyncio.Server | None = None
        self._cert: CertManager | None = None
        self._app: WebApp | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._socket_writers: set[asyncio.StreamWriter] = set()
        # connections whose request is not complete, with the address bucket of each
        self._pending: dict[asyncio.StreamWriter, str] = {}
        self.sockets = SocketHub()

    @property
    def running(self) -> bool:
        """True while the listener is accepting connections."""
        return self._server is not None and self._server.is_serving()

    async def start(
        self, host: str | Sequence[str], port: int, app: WebApp, cert: CertManager | None
    ) -> int:
        """Start listening and return the bound port (a port of 0 picks a free one).

        A list of hosts shares one port; with a port of 0 the port comes from the first socket.
        """
        self._app = app
        self._cert = cert
        self._server = await asyncio.start_server(
            self._on_connection, host, port, limit=_http.MAX_HEAD
        )
        self.tls = cert is not None
        bound: int = self._server.sockets[0].getsockname()[1]
        hosts = [host] if isinstance(host, str) else list(host)
        self.address = ", ".join(
            f"[{name}]:{bound}" if ":" in name else f"{name}:{bound}" for name in hosts
        )
        self.port = bound
        return bound

    def close(self) -> None:
        """Stop listening at once and abort the connections still open."""
        if self._server is not None:
            self._server.close()
            self._closed = self._server
            self._server = None
        self.sockets.close_all(CLOSE_GOING_AWAY, "server shutting down")
        for writer in list(self._writers):
            if writer in self._socket_writers:
                continue
            writer.transport.abort()
        self._writers.clear()
        self.tls = False
        self.address = ""
        self.port = 0

    async def wait_closed(self) -> None:
        """Wait until the listener closed by ``close`` is fully shut down."""
        if self._closed is not None:
            server, self._closed = self._closed, None
            await server.wait_closed()

    async def _on_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername")
        bucket = client_bucket(str(peer[0])) if peer else ""
        in_request = len(self._writers) - len(self._socket_writers)
        same_address = sum(1 for held in self._pending.values() if held == bucket)
        if in_request >= _http.MAX_CONNECTIONS or same_address >= _http.MAX_CONNECTIONS_PER_ADDRESS:
            writer.transport.abort()
            return
        self._writers.add(writer)
        self._pending[writer] = bucket
        try:
            if self._cert is not None:
                await writer.start_tls(
                    self._cert.current(), ssl_handshake_timeout=TLS_HANDSHAKE_TIMEOUT
                )
            response = await self._answer(reader, writer)
            if response is not None:
                writer.write(serialize(response))
                await writer.drain()
        except (OSError, asyncio.IncompleteReadError):
            # a handshake failure, a timeout, or a client that went away
            pass
        except Exception:
            get_logger(LOGGER_NAME).error("web request failed", exc_info=True)
        finally:
            self._writers.discard(writer)
            self._pending.pop(writer, None)
            self._socket_writers.discard(writer)
            writer.close()
            with contextlib.suppress(OSError):
                async with asyncio.timeout(CLOSE_TIMEOUT):
                    await writer.wait_closed()

    async def _answer(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> Response | None:
        """Read the request and answer it; None means a socket ran and the connection is done."""
        if self._app is None:
            return message_response(HTTPStatus.SERVICE_UNAVAILABLE)
        try:
            head = await read_head(reader)
            request = parse_head(head)
        except HttpError as exc:
            return message_response(exc.status)
        peer = writer.get_extra_info("peername")
        request = dataclasses.replace(
            request, client=str(peer[0]) if peer else "", tls=self._cert is not None
        )
        if request.method == "POST" and request.path == LOGIN_PATH:
            if not self._app.transport_ok(request):
                return message_response(
                    HTTPStatus.FORBIDDEN, "log in over TLS or from this machine"
                )
            try:
                form = await read_form(reader, request)
            except HttpError as exc:
                return message_response(exc.status)
            request = dataclasses.replace(request, form=form)
        # the request is complete: the connection no longer uses its address's share
        self._pending.pop(writer, None)
        if request.method == "GET" and request.path == SOCKET_PATH and is_upgrade(request):
            return await self._socket(self._app, head, request, reader, writer)
        return await self._app.dispatch(request)

    async def _socket(
        self,
        app: WebApp,
        head: bytes,
        request: Request,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> Response | None:
        """Upgrade a connection to a socket and serve it, or return the refusal."""
        refusal = app.check_upgrade(request)
        if refusal is not None:
            return refusal
        view_only = app.session_state(request)
        if view_only is None:
            return app._unauthorized()
        if len(self._socket_writers) >= _http.MAX_SOCKETS:
            return message_response(HTTPStatus.SERVICE_UNAVAILABLE)
        try:
            protocol, status = handshake(head)
        except ValueError:
            return message_response(HTTPStatus.BAD_REQUEST)
        if status != HTTPStatus.SWITCHING_PROTOCOLS:
            extra = [("Upgrade", "websocket")] if status == HTTPStatus.UPGRADE_REQUIRED else None
            return message_response(status, extra=extra)
        # counted as a socket from here on, so no other upgrade passes the cap meanwhile
        self._socket_writers.add(writer)
        for chunk in protocol.data_to_send():
            writer.write(chunk)
        await writer.drain()
        if self._server is None:
            return None  # the listener was closed while the upgrade was written
        connection = SocketConnection(
            protocol,
            reader,
            writer,
            self.sockets,
            request.cookies.get(SESSION_COOKIE),
            app.sessions.is_valid,
            lambda cid: app.hello(cid, view_only=view_only),
            view_only=view_only,
            resume=request.query.get("resume"),
        )
        self.sockets.add(connection)
        try:
            await connection.run()
        finally:
            self.sockets.discard(connection)
        return None
