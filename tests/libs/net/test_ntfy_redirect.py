"""A redirect answer is an error and nothing is sent to the address it names (#1147)."""

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from bastproxy.libs.net.ntfy import NtfyError, publish_ntfy

TOKEN = "tk_redirect_secret_1147"
TOPIC = "redirect_topic_1147"


class Recorder(HTTPServer):
    """A loopback server that records each request line and header set it receives."""

    def __init__(self, handler: type[BaseHTTPRequestHandler]) -> None:
        super().__init__(("127.0.0.1", 0), handler)
        self.seen: list[tuple[str, str, dict[str, str]]] = []


class TargetHandler(BaseHTTPRequestHandler):
    def _record(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length:
            self.rfile.read(length)
        self.server.seen.append(  # type: ignore[attr-defined]
            (self.command, self.path, dict(self.headers.items()))
        )
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:
        self._record()

    def do_GET(self) -> None:
        self._record()

    def log_message(self, format: str, *args: Any) -> None:
        return


def make_redirector(status: int, location: str) -> type[BaseHTTPRequestHandler]:
    class RedirectHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length:
                self.rfile.read(length)
            self.server.seen.append((self.command, self.path, {}))  # type: ignore[attr-defined]
            self.send_response(status)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    return RedirectHandler


def serve(server: Recorder) -> threading.Thread:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


@pytest.fixture
def target() -> Iterator[Recorder]:
    server = Recorder(TargetHandler)
    thread = serve(server)
    yield server
    server.shutdown()
    server.server_close()
    thread.join(5)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirect_is_an_error_and_the_target_receives_nothing(
    target: Recorder, status: int
) -> None:
    location = f"http://localhost:{target.server_port}/after/{TOPIC}?x=1"
    first = Recorder(make_redirector(status, location))
    thread = serve(first)
    try:
        with pytest.raises(NtfyError) as info:
            publish_ntfy(
                f"http://127.0.0.1:{first.server_port}", TOPIC, "T", "Body", 3, [], token=TOKEN
            )
    finally:
        first.shutdown()
        first.server_close()
        thread.join(5)
    text = str(info.value)
    assert f"HTTP status {status}" in text
    assert "localhost" in text
    assert TOPIC not in text
    assert TOKEN not in text
    assert "/after" not in text
    assert "x=1" not in text
    assert [item[0] for item in first.seen] == ["POST"]
    assert target.seen == []


def test_location_with_credentials_names_only_the_host(target: Recorder) -> None:
    location = f"http://user:pw_1147@localhost:{target.server_port}/p"
    first = Recorder(make_redirector(302, location))
    thread = serve(first)
    try:
        with pytest.raises(NtfyError) as info:
            publish_ntfy(f"http://127.0.0.1:{first.server_port}", TOPIC, "", "Body", 3, [])
    finally:
        first.shutdown()
        first.server_close()
        thread.join(5)
    assert "pw_1147" not in str(info.value)
    assert "user" not in str(info.value)
    assert target.seen == []


def test_publish_without_redirect_still_succeeds(target: Recorder) -> None:
    publish_ntfy(f"http://127.0.0.1:{target.server_port}", TOPIC, "T", "Body", 3, ["a"])
    assert [(item[0], item[1]) for item in target.seen] == [("POST", f"/{TOPIC}")]
