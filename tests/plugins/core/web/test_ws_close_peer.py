"""A socket whose transport is gone still closes cleanly (#949)."""

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

import pytest
from websockets.protocol import State
from websockets.server import ServerProtocol

from bastproxy.plugins.core.web.libs import _ws


class GoneWriter:
    """A writer whose transport answers get_extra_info until `gone` is set, then raises."""

    def __init__(self, gone: bool = False) -> None:
        self.gone = gone

    def get_extra_info(self, name: str) -> Any:
        if self.gone:
            raise AttributeError("'NoneType' object has no attribute '_get_extra_info'")
        return ("10.1.2.3", 4000) if name == "peername" else None

    def close(self) -> None:
        pass

    def is_closing(self) -> bool:
        return True


class OpenWriter(GoneWriter):
    """A writer that accepts a close handshake."""

    transport = SimpleNamespace(abort=lambda: None)

    def write(self, _data: bytes) -> None:
        pass


class RecordingHub(_ws.SocketHub):
    def __init__(self) -> None:
        super().__init__()
        self.closed_calls: list[_ws.SocketConnection] = []

    def closed(self, connection: _ws.SocketConnection) -> None:
        self.closed_calls.append(connection)


def _connection(writer: GoneWriter, hub: RecordingHub) -> _ws.SocketConnection:
    return _ws.SocketConnection(
        ServerProtocol(),
        asyncio.StreamReader(),
        writer,  # type: ignore[arg-type]
        hub,
        None,
        lambda _sid: True,
        lambda _id: {"type": "hello"},
    )


async def _run_until_closed(connection: _ws.SocketConnection) -> None:
    task = asyncio.create_task(connection.run())
    await asyncio.sleep(0)
    connection.reader.feed_eof()
    await asyncio.wait_for(task, 2)


async def test_close_uses_the_stored_peer(caplog: pytest.LogCaptureFixture) -> None:
    writer = GoneWriter()
    hub = RecordingHub()
    connection = _connection(writer, hub)
    writer.gone = True
    with caplog.at_level(logging.INFO):
        await _run_until_closed(connection)
    assert hub.closed_calls == [connection]
    assert any("10.1.2.3" in r.getMessage() for r in caplog.records)
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)


async def test_peer_gone_at_open_logs_a_dash(caplog: pytest.LogCaptureFixture) -> None:
    hub = RecordingHub()
    connection = _connection(GoneWriter(gone=True), hub)
    assert connection.peer is None
    with caplog.at_level(logging.INFO):
        await _run_until_closed(connection)
    assert hub.closed_calls == [connection]
    assert any("from -" in r.getMessage() for r in caplog.records)


async def test_failing_log_close_never_skips_cleanup(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    hub = RecordingHub()
    connection = _connection(GoneWriter(), hub)
    abort = asyncio.get_running_loop().call_later(60, lambda: None)
    connection._abort = abort

    def boom() -> None:
        raise RuntimeError("log failed")

    monkeypatch.setattr(connection, "_log_close", boom)
    with caplog.at_level(logging.INFO):
        await _run_until_closed(connection)
    assert hub.closed_calls == [connection]
    assert abort.cancelled()
    assert any("could not log the close" in r.getMessage() for r in caplog.records)


async def test_close_code_records_the_first_close_only() -> None:
    connection = _connection(OpenWriter(), RecordingHub())
    connection.protocol.state = State.OPEN
    assert connection.close_code is None
    connection.close(_ws.CLOSE_SESSION_ENDED, "session ended")
    connection.close(_ws.CLOSE_INTERNAL, "later")
    assert connection.close_code == _ws.CLOSE_SESSION_ENDED
    assert connection.listener_port is None
