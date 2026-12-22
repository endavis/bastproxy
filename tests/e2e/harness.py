"""A real proxy, a fake MUD and clients that wait on what they receive (#1138).

The proxy runs as a subprocess of this checkout on a throwaway ``BASTPROXY_HOME`` with its own
loopback ports and made-up passwords. Nothing here sleeps for a fixed time and nothing waits
for quiet: a ``wait_for`` returns the moment its text arrives or fails at its deadline, and a
test proves "nothing arrived" by sending a marker afterwards and checking what came before it.

The only polling is of things that offer nothing to wait on: the proxy's start (a port that
accepts, then the login page) and the network data log file. Both poll with a short pause
under a deadline.

This module imports nothing from ``bastproxy``: it only starts the proxy and talks to it.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import socket
import subprocess  # nosec B404  # starts the proxy under test with list arguments
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from urllib.parse import urlencode

import pytest
from websockets.sync.client import ClientConnection, connect
from websockets.typing import Origin

REPO_ROOT = Path(__file__).resolve().parents[2]
RESERVED_PORTS = frozenset({9998, 9999})
WAIT = 10.0  # seconds a test waits for text that must arrive
START_TIMEOUT = 90.0
STOP_TIMEOUT = 20.0
POLL = 0.05

IAC = b"\xff"
WILL = b"\xfb"
WONT = b"\xfc"
ECHO = b"\x01"
IAC_WILL_ECHO = IAC + WILL + ECHO
IAC_WONT_ECHO = IAC + WONT + ECHO

# the proxy installs SIGHUP handlers on its event loop, which Windows does not have
requires_posix = pytest.mark.skipif(
    sys.platform == "win32",
    reason="the proxy installs SIGHUP/SIGTERM event loop signal handlers, which Windows lacks",
)

_TELNET_COMMAND = re.compile(rb"\xff\xfa.*?\xff\xf0|\xff[\xfb-\xfe].|\xff[\xf1-\xf9]", re.DOTALL)
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def strip_telnet(data: bytes) -> bytes:
    """Remove telnet commands and subnegotiations from ``data``."""
    return _TELNET_COMMAND.sub(b"", data)


def plain(data: bytes) -> str:
    """The text of ``data`` with telnet commands and colour sequences removed."""
    return _ANSI.sub("", strip_telnet(data).decode("latin-1"))


def free_port(exclude: frozenset[int] = frozenset()) -> int:
    """Return a free loopback TCP port that is not reserved and not in ``exclude``."""
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        if port not in RESERVED_PORTS | exclude:
            return port


def wait_until(check: Callable[[], bool], what: str, timeout: float = WAIT) -> None:
    """Poll ``check`` until it is true; fail with ``what`` at the deadline."""
    deadline = time.monotonic() + timeout
    pause = threading.Event()
    while not check():
        if time.monotonic() >= deadline:
            pytest.fail(f"timed out after {timeout:.0f}s waiting for {what}")
        pause.wait(POLL)


class Stream:
    """Bytes received on one connection, with a wait that wakes when more arrive."""

    def __init__(self) -> None:
        self._data = bytearray()
        self._changed = threading.Condition()
        self.closed = False

    def add(self, part: bytes) -> None:
        with self._changed:
            self._data.extend(part)
            self._changed.notify_all()

    def close_stream(self) -> None:
        with self._changed:
            self.closed = True
            self._changed.notify_all()

    def mark(self) -> int:
        """The position after everything received so far."""
        with self._changed:
            return len(self._data)

    def raw(self, since: int = 0, until: int | None = None) -> bytes:
        """Everything received from ``since`` to ``until``, telnet commands included."""
        with self._changed:
            return bytes(self._data[since:until])

    def text(self, since: int = 0, until: int | None = None) -> str:
        """What was received from ``since`` to ``until`` as plain text."""
        return plain(self.raw(since, until))

    def wait_for(self, expected: str | bytes, since: int = 0, timeout: float = WAIT) -> int:
        """Wait until ``expected`` has arrived after ``since``; return the position then.

        Text is matched against the plain text (no telnet commands, no colours), bytes against
        the received bytes with the telnet commands removed. The returned position is the end of
        everything received when the match was seen, so ``raw(since)`` up to it holds the match.
        """
        deadline = time.monotonic() + timeout
        with self._changed:
            while True:
                data = bytes(self._data[since:])
                if isinstance(expected, str):
                    found = expected in plain(data)
                else:
                    found = expected in strip_telnet(data)
                if found:
                    return len(self._data)
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self.closed:
                    pytest.fail(
                        f"timed out after {timeout:.0f}s waiting for {expected!r}; "
                        f"received {data[-600:]!r}"
                    )
                self._changed.wait(remaining)


class Reader(Stream):
    """A socket whose incoming bytes are collected by a thread."""

    def __init__(self, sock: socket.socket) -> None:
        super().__init__()
        self.sock = sock
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        try:
            while part := self.sock.recv(65536):
                self.add(part)
        except OSError:
            pass
        finally:
            self.close_stream()

    def send(self, data: bytes) -> None:
        """Send raw bytes."""
        self.sock.sendall(data)

    def close(self) -> None:
        """Close the socket."""
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()


class TelnetClient(Reader):
    """A raw telnet client; it never answers the proxy's negotiation."""

    def line(self, text: str) -> int:
        """Send ``text`` and a line end; return the position before it, for ``wait_for``."""
        start = self.mark()
        self.send(text.encode("latin-1") + b"\r\n")
        return start

    def command(self, text: str, expect: str, timeout: float = WAIT) -> str:
        """Send ``text``, wait for ``expect`` in the reply and return the reply so far."""
        start = self.line(text)
        self.wait_for(expect, start, timeout)
        return self.text(start)

    def __enter__(self) -> TelnetClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


class FakeMud:
    """A loopback server standing in for the MUD: it keeps every byte it gets."""

    def __init__(self) -> None:
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = int(self.server.getsockname()[1])
        self._lock = threading.Condition()
        self._connections: list[Reader] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                sock, _ = self.server.accept()
            except OSError:
                return
            reader = Reader(sock)
            with self._lock:
                self._connections.append(reader)
                self._lock.notify_all()

    def wait_for_connection(self, count: int = 1, timeout: float = WAIT) -> Reader:
        """Wait until ``count`` connections have been made; return the newest."""
        deadline = time.monotonic() + timeout
        with self._lock:
            while len(self._connections) < count:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    pytest.fail(f"the proxy never made connection {count} to the fake MUD")
                self._lock.wait(remaining)
            return self._connections[-1]

    @property
    def connections(self) -> int:
        """How many connections the proxy has made."""
        with self._lock:
            return len(self._connections)

    def current(self) -> Reader | None:
        """The newest connection that is still open, or None."""
        with self._lock:
            for reader in reversed(self._connections):
                if not reader.closed:
                    return reader
        return None

    def close(self) -> None:
        """Stop listening and close every connection."""
        self.server.close()
        with self._lock:
            for reader in self._connections:
                reader.close()


class WebClient:
    """A web client: a password login, then the socket, collecting the output text."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.origin = f"http://127.0.0.1:{port}"
        self._socket: ClientConnection | None = None
        self._stack = contextlib.ExitStack()
        self.stream = Stream()
        self.messages: list[dict[str, object]] = []
        self.view_only: bool | None = None

    def _http(
        self, method: str, path: str, body: str = "", cookie: str = ""
    ) -> http.client.HTTPResponse:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=WAIT)
        headers = {"Content-Type": "application/x-www-form-urlencoded"} if body else {}
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, path, body or None, headers)
        return conn.getresponse()

    def login(self, password: str) -> str | None:
        """Post the login form; return the session cookie value, or None for a refusal."""
        page = self._http("GET", "/login")
        html = page.read().decode()
        cookie = _cookie(page, "bplogin")
        token = re.search(r"name='csrf' value='([^']+)'", html)
        assert cookie and token, "the login page has no token"
        form = urlencode({"password": password, "csrf": token.group(1)})
        response = self._http("POST", "/login", form, f"bplogin={cookie}")
        response.read()
        return _cookie(response, "bpsession")

    def open(self, session: str) -> None:
        """Open the socket with ``session`` and start collecting messages."""
        self._socket = self._stack.enter_context(
            connect(
                f"ws://127.0.0.1:{self.port}/ws",
                origin=Origin(self.origin),
                additional_headers={"Cookie": f"bpsession={session}"},
                open_timeout=WAIT,
            )
        )
        threading.Thread(target=self._run, daemon=True).start()
        self.stream.wait_for("hello")

    def _run(self) -> None:
        assert self._socket is not None
        try:
            while True:
                raw = self._socket.recv()
                message = json.loads(raw)
                self.messages.append(message)
                if message.get("type") == "hello":
                    self.view_only = bool(message.get("view_only"))
                    self.stream.add(b"hello\n")
                elif message.get("type") == "output":
                    spans = message.get("spans")
                    text = (
                        "".join(str(s.get("text", "")) for s in spans)
                        if isinstance(spans, list)
                        else ""
                    )
                    self.stream.add(text.encode("latin-1", "replace") + b"\n")
        except Exception:  # a closed socket ends the thread
            pass
        finally:
            self.stream.close_stream()

    def send(self, message: dict[str, object]) -> None:
        """Send one message to the proxy."""
        assert self._socket is not None
        self._socket.send(json.dumps({"v": 1, **message}))

    def close(self) -> None:
        """Close the socket."""
        self._stack.close()


def _cookie(response: http.client.HTTPResponse, name: str) -> str | None:
    for key, value in response.getheaders():
        if key.lower() == "set-cookie" and value.startswith(f"{name}="):
            return value.split(";", 1)[0].split("=", 1)[1] or None
    return None


@dataclass
class Proxy:
    """A running proxy and what a test needs to reach it."""

    home: Path
    telnet_port: int
    web_port: int
    password: str
    view_password: str
    mud: FakeMud
    process: subprocess.Popen[bytes] | None = None
    _clients: list[Reader] = field(default_factory=list)

    @property
    def data_log(self) -> Path:
        """The network data log."""
        return self.home / "data" / "logs" / "networkdata" / "networkdata.log"

    def data_log_text(self) -> str:
        """What the network data log holds now."""
        try:
            return self.data_log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def telnet(
        self, login: bool = True, source: str | None = None, prompt: bool = True
    ) -> TelnetClient:
        """Connect a telnet client, optionally from a loopback ``source`` address, and log in.

        ``prompt`` is False for a connection the proxy is expected to refuse before its prompt.
        """
        sock = socket.create_connection(
            ("127.0.0.1", self.telnet_port), WAIT, (source, 0) if source else None
        )
        sock.settimeout(None)
        client = TelnetClient(sock)
        self._clients.append(client)
        if login or prompt:
            client.wait_for("Please enter your password.")
        if login:
            start = client.line(self.password)
            client.wait_for("You are now logged in.", start)
        return client

    def web_login(self, password: str) -> str | None:
        """Post the web login form; return the session cookie, or None when it is refused."""
        return WebClient(self.web_port).login(password)

    def web(self, password: str | None = None) -> WebClient:
        """Log a web client in and open its socket."""
        client = WebClient(self.web_port)
        session = client.login(self.password if password is None else password)
        assert session, "the web login was refused"
        client.open(session)
        return client

    def mud_connection(self, client: TelnetClient) -> Reader:
        """Connect the proxy to the fake MUD, if it is not already, and return the connection."""
        if (current := self.mud.current()) is not None:
            return current
        wanted = self.mud.connections + 1
        start = client.line("#bp.core.proxy.connect")
        mud = self.mud.wait_for_connection(wanted)
        # the proxy reads the MUD once it counts as connected; a line it shows proves that
        mud.send(b"The fake MUD is ready.\r\n")
        client.wait_for("The fake MUD is ready.", start)
        return mud

    def alive(self) -> bool:
        """True while the proxy process runs."""
        return self.process is not None and self.process.poll() is None

    def wait_exit(self, timeout: float = STOP_TIMEOUT) -> int:
        """Wait for the proxy to exit and return its exit code."""
        assert self.process is not None
        try:
            return self.process.wait(timeout)
        except subprocess.TimeoutExpired:
            pytest.fail(f"the proxy did not exit within {timeout:.0f}s; see {self.console_log}")

    @property
    def console_log(self) -> Path:
        """The proxy's console output."""
        return self.home / "proxy-console.log"

    def start(self) -> None:
        """Start the proxy process and wait until it answers."""
        env = {k: v for k, v in os.environ.items() if k not in {"PYTEST_CURRENT_TEST"}}
        env["BASTPROXY_HOME"] = str(self.home)
        env["PYTHONPATH"] = os.pathsep.join(
            [str(REPO_ROOT / "src"), *([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])]
        )
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        with self.console_log.open("ab") as console:
            self.process = subprocess.Popen(  # nosec B603  # fixed arguments, our own interpreter
                [
                    sys.executable,
                    "-m",
                    "bastproxy",
                    "--port",
                    str(self.telnet_port),
                    "--IPv4-address",
                    "127.0.0.1",
                    "--quiet",
                ],
                env=env,
                cwd=self.home,
                stdin=subprocess.DEVNULL,
                stdout=console,
                stderr=subprocess.STDOUT,
            )
        self._wait_ready()

    def _wait_ready(self) -> None:
        def ready() -> bool:
            if self.process is not None and self.process.poll() is not None:
                pytest.fail(
                    f"the proxy exited with code {self.process.returncode} while starting:\n"
                    + self.console_log.read_text(errors="replace")[-3000:]
                )
            try:
                conn = http.client.HTTPConnection("127.0.0.1", self.web_port, timeout=2)
                conn.request("GET", "/login")
                if conn.getresponse().status != 200:
                    return False
                # the telnet listener opens after the plugins load, later than the web page
                socket.create_connection(("127.0.0.1", self.telnet_port), 2).close()
                return True
            except OSError:
                return False

        wait_until(ready, "the proxy's login page and telnet port", START_TIMEOUT)

    def stop(self) -> None:
        """Stop the proxy with its normal shutdown (SIGTERM) and close the clients."""
        for client in self._clients:
            client.close()
        self._clients.clear()
        process = self.process
        if process is None or process.poll() is not None:
            return
        process.terminate()  # the proxy's SIGTERM handler runs its normal shutdown
        try:
            process.wait(STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            process.kill()  # only the process this fixture started
            process.wait()
            pytest.fail(
                f"the proxy ignored SIGTERM for {STOP_TIMEOUT:.0f}s; see {self.console_log}"
            )


def write_setting_values(home: Path, plugin_id: str, values: dict[str, object]) -> None:
    """Write a plugin's saved settings, as the proxy reads them at start."""
    folder = home / "data" / "plugins" / plugin_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "settingvalues.txt").write_text(
        json.dumps({"_version": 1, **values}), encoding="utf-8"
    )


def write_secret(home: Path, plugin_id: str, name: str, value: str) -> None:
    """Write a secret setting file (mode 0600)."""
    folder = home / "data" / "plugins" / plugin_id
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(value)


def make_proxy(home: Path, mud: FakeMud) -> Proxy:
    """Prepare ``home`` for a proxy that reaches ``mud``; the caller starts it."""
    home.mkdir(parents=True, exist_ok=True)
    telnet_port = free_port()
    web_port = free_port(frozenset({telnet_port}))
    proxy = Proxy(
        home=home,
        telnet_port=telnet_port,
        web_port=web_port,
        password="e2e-full-password",
        view_password="e2e-view-password",
        mud=mud,
    )
    write_setting_values(
        home,
        "plugins.core.web",
        {"enabled": True, "port": web_port, "bindaddress": "127.0.0.1", "persistsessions": False},
    )
    write_setting_values(home, "plugins.core.proxy", {"mudhost": "127.0.0.1", "mudport": mud.port})
    write_secret(home, "plugins.core.proxy", "proxypw", proxy.password)
    write_secret(home, "plugins.core.proxy", "proxypwview", proxy.view_password)
    return proxy
