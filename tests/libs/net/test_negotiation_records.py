"""Tests for the telnet negotiation records made on the MUD and client links (#83)."""

import asyncio
import collections
import logging
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import MagicMock

import pytest
from telnetlib3 import open_connection
from telnetlib3.telopt import (
    BINARY,
    DO,
    DONT,
    ECHO,
    GMCP,
    IAC,
    NAWS,
    NEW_ENVIRON,
    SB,
    SE,
    TTYPE,
    WILL,
    WONT,
)

from bastproxy.libs.net import negotiation as neg_mod
from bastproxy.libs.net.client import ClientConnection
from bastproxy.libs.net.mud import MudTelnetClient
from bastproxy.libs.net.negotiation import RecordingTelnetWriter, parse_iac
from bastproxy.libs.net.server import CustomTelnetServer, create_server
from bastproxy.libs.records import RMANAGER, TelnetNegotiation
from bastproxy.libs.records.enums import Direction

IS = b"\x00"
SEND = b"\x01"
TIMEOUT = 5


@pytest.fixture(autouse=True)
def isolated_manager(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Give each test an empty record store."""
    monkeypatch.setattr(RMANAGER, "record_instances", {})
    monkeypatch.setattr(RMANAGER, "records", {})
    yield


def _records(link: str | None = None) -> list[TelnetNegotiation]:
    recs: list[TelnetNegotiation] = list(RMANAGER.records.get("TelnetNegotiation", {}).values())
    return [r for r in recs if link is None or r.link == link]


def _seen(link: str | None = None) -> set[tuple[str, str, str, bytes]]:
    return {(str(r.direction), r.command, r.option, r.data) for r in _records(link)}


# parse_iac ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("verb", "name"), [(DO, "DO"), (DONT, "DONT"), (WILL, "WILL"), (WONT, "WONT")]
)
def test_parse_each_verb(verb: bytes, name: str) -> None:
    assert parse_iac(IAC + verb + TTYPE) == [(name, TTYPE, b"", IAC + verb + TTYPE)]


def test_parse_several() -> None:
    buf = IAC + DO + NAWS + b"text" + IAC + WILL + BINARY
    assert [(c, o) for c, o, _d, _r in parse_iac(buf)] == [("DO", NAWS), ("WILL", BINARY)]


def test_parse_sb_unescapes_iac() -> None:
    raw = IAC + SB + NAWS + b"\x00" + IAC + IAC + IAC + SE
    assert parse_iac(raw) == [("SB", NAWS, b"\x00\xff", raw)]


def test_parse_sb_without_se_gives_partial() -> None:
    assert parse_iac(IAC + SB + TTYPE + IS + b"xt") == [
        ("SB", TTYPE, IS + b"xt", IAC + SB + TTYPE + IS + b"xt")
    ]


def test_parse_ignores_noise() -> None:
    assert parse_iac(IAC + SE) == []
    assert parse_iac(IAC + b"\xf9" + b"data" + IAC + b"\xef") == []
    assert parse_iac(b"") == []
    assert parse_iac(IAC + DO) == []


# MUD link ----------------------------------------------------------------


async def test_mud_link_records() -> None:
    async def handler(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        w.write(IAC + DO + TTYPE + IAC + SB + TTYPE + SEND + IAC + SE + IAC + WILL + GMCP)
        await w.drain()
        await asyncio.sleep(0.5)
        w.close()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        _reader, writer = await asyncio.wait_for(
            open_connection(
                "127.0.0.1",
                port,
                client_factory=MudTelnetClient,
                compression=False,
                connect_maxwait=0.5,
                encoding="utf8",
            ),
            TIMEOUT,
        )
        await asyncio.sleep(0.3)
        assert isinstance(writer, RecordingTelnetWriter)
        writer.close()
    finally:
        server.close()
        await server.wait_closed()
    seen = _seen("mud")
    assert ("received", "DO", "TTYPE", b"") in seen
    assert ("sent", "WILL", "TTYPE", b"") in seen
    assert ("received", "SB", "TTYPE", SEND) in seen
    assert any(
        d == "sent" and c == "SB" and o == "TTYPE" and p.startswith(IS) for d, c, o, p in seen
    )
    assert ("received", "WILL", "GMCP", b"") in seen
    assert ("sent", "DO", "GMCP", b"") in seen
    assert {r.link for r in _records()} == {"mud"}


# Client links ------------------------------------------------------------


async def _serve_clients(clients: int, script: Any) -> tuple[list[str], list[tuple[Any, bytes]]]:
    """Run a server and `clients` scripted raw clients; return writer link ids and raw data."""
    link_ids: list[str] = []
    done = asyncio.Event()

    async def shell(_reader: Any, writer: Any) -> None:
        link_ids.append(writer.link_id)
        writer.iac(WILL, ECHO)
        if len(link_ids) == clients:
            done.set()
        await asyncio.sleep(0.3)
        writer.close()

    srv = await create_server(
        host="127.0.0.1",
        port=0,
        shell=shell,
        encoding="utf8",
        compression=False,
        force_binary=True,
        connect_maxwait=0.3,
    )
    port = srv.sockets[0].getsockname()[1]
    raws: list[tuple[Any, bytes]] = []

    async def one() -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        buf = b""
        for _ in range(8):
            try:
                chunk = await asyncio.wait_for(reader.read(4096), 0.15)
            except TimeoutError:
                continue
            if not chunk:
                break
            buf += chunk
            writer.write(script(chunk))
            await writer.drain()
        raws.append((None, buf))
        writer.close()

    try:
        await asyncio.wait_for(asyncio.gather(*(one() for _ in range(clients))), TIMEOUT)
        await asyncio.wait_for(done.wait(), TIMEOUT)
    finally:
        srv.close()
        await srv.wait_closed()
    return link_ids, raws


def _client_script(chunk: bytes) -> bytes:
    out = b""
    if IAC + DO + TTYPE in chunk:
        out += IAC + WILL + TTYPE
    if IAC + DO + NAWS in chunk:
        out += IAC + WILL + NAWS + IAC + SB + NAWS + b"\x00\x50\x00\x18" + IAC + SE
    if IAC + SB + TTYPE + SEND in chunk:
        out += IAC + SB + TTYPE + IS + b"xterm" + IAC + SE
    if IAC + DO + NEW_ENVIRON in chunk:
        out += IAC + WONT + NEW_ENVIRON
    return out


async def test_client_link_records() -> None:
    link_ids, _ = await _serve_clients(1, _client_script)
    seen = _seen(link_ids[0])
    assert ("sent", "DO", "NAWS", b"") in seen
    assert ("sent", "WILL", "BINARY", b"") not in seen
    assert ("sent", "DO", "NEW_ENVIRON", b"") in seen
    assert ("sent", "SB", "TTYPE", SEND) in seen
    assert ("received", "WILL", "TTYPE", b"") in seen
    assert ("received", "SB", "TTYPE", IS + b"xterm") in seen
    assert ("received", "SB", "NAWS", b"\x00\x50\x00\x18") in seen
    assert ("sent", "WILL", "ECHO", b"") in seen
    assert {r.link for r in _records()} == {link_ids[0]}


async def test_concurrent_clients_have_distinct_links() -> None:
    link_ids, _ = await _serve_clients(2, _client_script)
    assert len(set(link_ids)) == 2
    assert {r.link for r in _records()} == set(link_ids)
    for link in link_ids:
        assert ("sent", "DO", "NAWS", b"") in _seen(link)


# ClientConnection ----------------------------------------------------------


def test_client_connection_adopts_link_id() -> None:
    writer = MagicMock()
    writer.link_id = "a" * 32
    conn = ClientConnection("h", "1", "telnet", MagicMock(), writer)
    assert conn.uuid == "a" * 32


def test_client_connection_mock_writer_gets_hex_uuid() -> None:
    conn = ClientConnection("h", "1", "telnet", MagicMock(), MagicMock())
    assert isinstance(conn.uuid, str)
    assert len(conn.uuid) == 32
    int(conn.uuid, 16)


# Robustness and wiring -----------------------------------------------------


async def test_record_failure_does_not_break_negotiation(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(*_a: Any, **_k: Any) -> None:
        msg = "records broke"
        raise RuntimeError(msg)

    monkeypatch.setattr(neg_mod, "TelnetNegotiation", boom)
    with caplog.at_level(logging.ERROR):
        link_ids, raws = await _serve_clients(1, _client_script)
    assert link_ids
    assert IAC + DO + NAWS in raws[0][1]
    assert any("Could not record" in r.getMessage() for r in caplog.records)


def test_mud_client_uses_recording_writer() -> None:
    assert MudTelnetClient._writer_factory_encoding is RecordingTelnetWriter


async def test_server_defaults_to_recording_writer() -> None:
    assert CustomTelnetServer()._writer_factory_encoding is RecordingTelnetWriter


async def test_explicit_writer_factory_wins() -> None:
    class Other(RecordingTelnetWriter):
        pass

    server = CustomTelnetServer(writer_factory_encoding=Other)
    assert server._writer_factory_encoding is Other


# dont_callback (#547) -------------------------------------------------------


def _writer() -> RecordingTelnetWriter:
    return RecordingTelnetWriter(
        MagicMock(), MagicMock(), fn_encoding=lambda **_k: "utf8", client=True
    )


def test_handle_dont_calls_the_callback_and_records() -> None:
    writer = _writer()
    seen: list[bytes] = []
    writer.dont_callback = seen.append
    writer.handle_dont(TTYPE)
    assert seen == [TTYPE]
    assert [r.command for r in _records()] == ["DONT"]


def test_dont_callback_failure_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    writer = _writer()

    def boom(_opt: bytes) -> None:
        msg = "callback broke"
        raise RuntimeError(msg)

    writer.dont_callback = boom
    with caplog.at_level(logging.ERROR):
        writer.handle_dont(TTYPE)
    assert any("Could not handle DONT" in r.getMessage() for r in caplog.records)


def test_handle_dont_without_a_callback_is_a_noop() -> None:
    writer = _writer()
    assert writer.dont_callback is None
    writer.handle_dont(TTYPE)


# unowned option subnegotiations (#586) ----------------------------------------


def test_unowned_aardwolf_sb_is_dropped_before_telnetlib3(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    writer = _writer()
    writer.remote_option[b"\x66"] = True
    spy = MagicMock()
    monkeypatch.setattr(writer, "_handle_sb_aardwolf", spy, raising=False)
    with caplog.at_level(logging.DEBUG, logger="bastproxy.libs.net.negotiation"):
        writer.handle_subnegotiation(collections.deque([b"\x66", b"\x05", b"\x01"]))
    spy.assert_not_called()
    assert writer.aardwolf_data == []
    assert any("is not owned by a plugin" in r.getMessage() for r in caplog.records)
    assert [r.command for r in _records()] == ["SB"]


def test_unowned_unknown_option_sb_is_dropped_without_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    writer = _writer()
    with caplog.at_level(logging.DEBUG, logger="bastproxy.libs.net.negotiation"):
        writer.handle_subnegotiation(collections.deque([bytes([150]), b"\x01"]))
    assert any("is not owned by a plugin" in r.getMessage() for r in caplog.records)


def test_builtin_option_sb_still_reaches_telnetlib3(monkeypatch: pytest.MonkeyPatch) -> None:
    writer = _writer()
    writer.remote_option[GMCP] = True
    spy = MagicMock()
    monkeypatch.setattr(writer, "_handle_sb_gmcp", spy, raising=False)
    writer.handle_subnegotiation(collections.deque([GMCP, b"x"]))
    spy.assert_called_once()


# options negotiated only after login (#703) --------------------------------------


class _Hooks:
    """Stub hooks: option 102 is claimed for clients; ``logged_in`` says whether they logged in."""

    def __init__(self, logged_in: bool, *, claimed: bool = True, fail: bool = False) -> None:
        self.logged_in = logged_in
        self.claimed = claimed
        self.fail = fail
        self.sbs: list[tuple[int, bytes]] = []

    def claims(self, opt: int, *, server: bool) -> bool:
        return self.claimed and server and opt == 102

    def client_logged_in(self, _writer: Any) -> bool:
        if self.fail:
            msg = "hooks broke"
            raise RuntimeError(msg)
        return self.logged_in

    def on_enabled(self, _writer: Any, _opt: int, _enabled: bool) -> None:
        return None

    def on_subnegotiation(self, _writer: Any, opt: int, payload: bytes) -> None:
        self.sbs.append((opt, payload))


def _server_writer(hooks: _Hooks | None) -> RecordingTelnetWriter:
    writer = RecordingTelnetWriter(
        MagicMock(), MagicMock(), fn_encoding=lambda **_k: "utf8", server=True
    )
    writer.telopt_hooks = hooks
    writer.send_iac = MagicMock()  # type: ignore[method-assign]
    writer.is_closing = lambda: False  # type: ignore[method-assign]
    return writer


@pytest.mark.parametrize("opt", [b"\x5a", b"\x66", b"\xc8"])
def test_do_for_a_claimable_option_before_login_gets_wont(opt: bytes) -> None:
    writer = _server_writer(_Hooks(logged_in=False))
    assert writer.handle_do(opt) is False
    writer.send_iac.assert_called_once_with(IAC + WONT + opt)  # type: ignore[attr-defined]
    assert writer.local_option.enabled(opt) is False


@pytest.mark.parametrize("opt", [b"\x5a", b"\x66", b"\xc8"])
def test_do_for_an_unclaimed_option_after_login_gets_wont(opt: bytes) -> None:
    writer = _server_writer(_Hooks(logged_in=True, claimed=False))
    assert writer.handle_do(opt) is False
    writer.send_iac.assert_called_once_with(IAC + WONT + opt)  # type: ignore[attr-defined]


def test_do_for_a_claimed_option_after_login_is_accepted() -> None:
    writer = _server_writer(_Hooks(logged_in=True))
    assert writer.handle_do(b"\x66") is True
    writer.send_iac.assert_called_once_with(IAC + WILL + b"\x66")  # type: ignore[attr-defined]
    assert writer.local_option.enabled(b"\x66") is True


def test_do_without_hooks_or_with_failing_hooks_counts_as_not_logged_in() -> None:
    for hooks in (None, _Hooks(logged_in=True, fail=True)):
        writer = _server_writer(hooks)
        assert writer.handle_do(b"\x66") is False
        assert writer.local_option.enabled(b"\x66") is False


def test_a_claimable_sb_before_login_is_dropped_before_the_record(
    caplog: pytest.LogCaptureFixture,
) -> None:
    hooks = _Hooks(logged_in=False)
    writer = _server_writer(hooks)
    writer.local_option[b"\x66"] = True
    buf = collections.deque([b"\x66", b"\x07", b"\x01"])
    with caplog.at_level(logging.DEBUG, logger="bastproxy.libs.net.negotiation"):
        writer.handle_subnegotiation(buf)
    assert _records() == []
    assert hooks.sbs == []
    assert not buf
    assert any("before the client logged in" in r.getMessage() for r in caplog.records)


def test_a_claimed_sb_after_login_is_dispatched() -> None:
    hooks = _Hooks(logged_in=True)
    writer = _server_writer(hooks)
    writer.local_option[b"\x66"] = True
    writer.handle_subnegotiation(collections.deque([b"\x66", b"\x07", b"\x01"]))
    assert hooks.sbs == [(102, b"\x07\x01")]
    assert [r.command for r in _records()] == ["SB"]


def test_a_builtin_sb_before_login_still_reaches_telnetlib3(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer = _server_writer(_Hooks(logged_in=False))
    spy = MagicMock()
    monkeypatch.setattr(writer, "_handle_sb_naws", spy, raising=False)
    writer.handle_subnegotiation(collections.deque([NAWS, b"\x00\x50\x00\x18"]))
    assert [r.command for r in _records()] == ["SB"]


# a client's WILL for a claimable option (#705) -----------------------------------


@pytest.mark.parametrize("opt", [b"\x5a", b"\x66", b"\xc8"])
@pytest.mark.parametrize("logged_in", [False, True])
@pytest.mark.parametrize("claimed", [False, True])
def test_will_for_a_claimable_option_gets_dont(opt: bytes, logged_in: bool, claimed: bool) -> None:
    writer = _server_writer(_Hooks(logged_in=logged_in, claimed=claimed))
    writer.handle_will(opt)
    writer.send_iac.assert_called_once_with(IAC + DONT + opt)  # type: ignore[attr-defined]
    assert writer.remote_option.enabled(opt) is False
    assert writer.remote_option.get(opt) is False


def test_a_repeated_will_for_a_refused_option_is_refused_again() -> None:
    writer = _server_writer(_Hooks(logged_in=True))
    writer.handle_will(b"\x66")
    writer.handle_will(b"\x66")
    assert writer.send_iac.call_args_list == [  # type: ignore[attr-defined]
        ((IAC + DONT + b"\x66",),),
        ((IAC + DONT + b"\x66",),),
    ]
    assert writer.remote_option.get(b"\x66") is False


def test_will_on_a_closing_link_is_not_answered() -> None:
    writer = _server_writer(_Hooks(logged_in=True))
    writer.is_closing = lambda: True  # type: ignore[method-assign]
    writer.handle_will(b"\x66")
    writer.send_iac.assert_not_called()  # type: ignore[attr-defined]
    assert writer.remote_option.enabled(b"\x66") is False


def test_will_for_a_builtin_option_still_goes_to_telnetlib3() -> None:
    writer = _server_writer(_Hooks(logged_in=True))
    writer.handle_will(NAWS)
    writer.send_iac.assert_called_once_with(IAC + DO + NAWS)  # type: ignore[attr-defined]
    assert writer.remote_option.enabled(NAWS) is True


# network data log (#1034) -------------------------------------------------


class _Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def netlog() -> Iterator[Callable[[str], _Collect]]:
    """Attach a collecting handler to a named data logger (it does not propagate in a run)."""
    attached: list[tuple[logging.Logger, _Collect, int]] = []

    def attach(name: str) -> _Collect:
        target = logging.getLogger(name)
        handler = _Collect()
        attached.append((target, handler, target.level))
        target.addHandler(handler)
        target.setLevel(logging.INFO)
        return handler

    yield attach
    for target, handler, level in attached:
        target.removeHandler(handler)
        target.setLevel(level)


def _lines(handler: _Collect) -> list[str]:
    return [r.getMessage() for r in handler.records]


def _link_writer(link: str) -> RecordingTelnetWriter:
    writer = _writer()
    writer.link_id = link
    return writer


@pytest.mark.parametrize(
    ("direction", "name"),
    [(Direction.RECEIVED, "gmcp_from_mud"), (Direction.SENT, "gmcp_to_mud")],
)
def test_gmcp_on_the_mud_link_is_logged(
    netlog: Callable[[str], _Collect], direction: Direction, name: str
) -> None:
    handler = netlog("data.mud")
    payload = b'Test.Pkg {"a": 1}'
    _writer()._record(direction, "SB", GMCP, payload, b"")
    assert _lines(handler) == [f'{name:<12} : Test.Pkg {{"a": 1}}']
    assert handler.records[0].gmcp_package == "Test.Pkg"  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("direction", "name"),
    [(Direction.RECEIVED, "gmcp_from_client"), (Direction.SENT, "gmcp_to_client")],
)
def test_gmcp_on_a_client_link_is_logged(
    netlog: Callable[[str], _Collect], direction: Direction, name: str
) -> None:
    handler = netlog("data.client.abc123")
    mud = netlog("data.mud")
    _link_writer("abc123")._record(direction, "SB", GMCP, b"Test.Pkg 1", b"")
    assert _lines(handler) == [f"{name:<12} : Test.Pkg 1"]
    assert mud.records == []


def test_gmcp_login_is_logged_redacted(netlog: Callable[[str], _Collect]) -> None:
    handler = netlog("data.mud")
    body = b'Char.Login {"name": "madeupname", "credential": "madeupsecret"}'
    _writer()._record(Direction.SENT, "SB", GMCP, body, b"")
    assert len(handler.records) == 1
    text = handler.records[0].getMessage()
    assert "madeupsecret" not in text
    assert "madeupname" not in text
    assert "REDACTED" in text.upper()


@pytest.mark.parametrize(
    ("command", "option", "text"),
    [
        ("WILL", GMCP, "WILL GMCP"),
        ("WONT", GMCP, "WONT GMCP"),
        ("DO", ECHO, "DO ECHO"),
        ("DONT", ECHO, "DONT ECHO"),
    ],
)
def test_each_verb_is_logged(
    netlog: Callable[[str], _Collect], command: str, option: bytes, text: str
) -> None:
    handler = netlog("data.mud")
    _writer()._record(Direction.RECEIVED, command, option, b"", b"")
    _writer()._record(Direction.SENT, command, option, b"", b"")
    assert _lines(handler) == [
        f"{'negotiation_from_mud':<12} : {text}",
        f"{'negotiation_to_mud':<12} : {text}",
    ]
    assert not hasattr(handler.records[0], "gmcp_package")


def test_negotiation_on_a_client_link(netlog: Callable[[str], _Collect]) -> None:
    handler = netlog("data.client.link9")
    _link_writer("link9")._record(Direction.SENT, "DO", NAWS, b"", b"")
    _link_writer("link9")._record(Direction.RECEIVED, "WILL", NAWS, b"", b"")
    assert _lines(handler) == [
        f"{'negotiation_to_client':<12} : DO NAWS",
        f"{'negotiation_from_client':<12} : WILL NAWS",
    ]


def test_other_sb_is_logged_and_truncated(netlog: Callable[[str], _Collect]) -> None:
    handler = netlog("data.mud")
    writer = _writer()
    writer._record(Direction.RECEIVED, "SB", TTYPE, IS + b"xterm", b"")
    writer._record(Direction.RECEIVED, "SB", TTYPE, b"A" * 300, b"")
    short, long = _lines(handler)
    assert short.endswith(f"SB TTYPE {(IS + b'xterm')!r}")
    assert long.endswith(f"{(b'A' * 200)!r} ...")
    assert "A" * 201 not in long


def test_gmcp_with_bad_utf8_is_logged(netlog: Callable[[str], _Collect]) -> None:
    handler = netlog("data.mud")
    _writer()._record(Direction.RECEIVED, "SB", GMCP, b"Test.Pkg \xff", b"")
    assert _lines(handler)[0].endswith("Test.Pkg �")


def test_go_ahead_and_nop_never_reach_the_log(netlog: Callable[[str], _Collect]) -> None:
    handler = netlog("data.mud")
    writer = _writer()
    for command, option, data, raw in parse_iac(IAC + b"\xf9" + IAC + b"\xf1"):
        writer._record(Direction.RECEIVED, command, option, data, raw)
    assert handler.records == []


def test_a_logging_failure_does_not_break_negotiation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(_name: str | None = None) -> logging.Logger:
        raise RuntimeError("no logger")

    monkeypatch.setattr(neg_mod, "logging", MagicMock(getLogger=boom))
    writer = _writer()
    writer._record(Direction.RECEIVED, "DO", ECHO, b"", IAC + DO + ECHO)
    assert ("received", "DO", "ECHO", b"") in _seen()
