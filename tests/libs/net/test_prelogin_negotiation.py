"""Tests for the bound and the repeat summaries on client negotiation before login (#1114)."""

import asyncio
import collections
import logging
from collections.abc import Callable, Iterator
from contextlib import suppress
from typing import Any
from unittest.mock import MagicMock

import pytest
from telnetlib3.telopt import DO, GMCP, IAC, NAWS, SB, SE, TTYPE, WONT

from bastproxy.libs.net.negotiation import PRELOGIN_NEGOTIATION_MAX, RecordingTelnetWriter
from bastproxy.libs.records import RMANAGER, TelnetNegotiation
from bastproxy.libs.records.enums import Direction
from tests.libs.net.clients import ScriptedClient, proxy_server, wait_until

IS = b"\x00"
SEND = b"\x01"
OPT = b"\x5a"  # an option the proxy does not use: a DO for it is answered WONT


@pytest.fixture(autouse=True)
def isolated_manager(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Give each test an empty record store."""
    monkeypatch.setattr(RMANAGER, "record_instances", {})
    monkeypatch.setattr(RMANAGER, "records", {})
    yield


class _Hooks:
    """Stub hooks: nothing is claimed; ``logged_in`` says whether the client logged in."""

    def __init__(self) -> None:
        self.logged_in = False

    def claims(self, _opt: int, *, server: bool) -> bool:
        return False

    def client_logged_in(self, _writer: Any) -> bool:
        return self.logged_in

    def on_enabled(self, _writer: Any, _opt: int, _enabled: bool) -> None:
        return None

    def on_subnegotiation(self, _writer: Any, _opt: int, _payload: bytes) -> None:
        return None


class _Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


def _writer() -> tuple[RecordingTelnetWriter, _Hooks]:
    hooks = _Hooks()
    writer = RecordingTelnetWriter(
        MagicMock(), MagicMock(), fn_encoding=lambda **_k: "utf8", server=True
    )
    writer.telopt_hooks = hooks
    writer.is_closing = lambda: False  # type: ignore[method-assign]
    writer.close = MagicMock()  # type: ignore[method-assign]
    return writer, hooks


def _records(link: str | None = None) -> list[TelnetNegotiation]:
    recs: list[TelnetNegotiation] = list(RMANAGER.records.get("TelnetNegotiation", {}).values())
    return [r for r in recs if link is None or r.link == link]


@pytest.fixture
def netlog() -> Iterator[Callable[[str], _Collect]]:
    """Attach a collecting handler to a named data logger."""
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


# one writer ----------------------------------------------------------------------


def test_a_normal_negotiation_is_recorded_command_by_command() -> None:
    writer, _hooks = _writer()
    writer.handle_will(TTYPE)
    writer.handle_will(NAWS)
    writer.handle_subnegotiation(collections.deque([TTYPE, IS, b"xterm"]))
    writer.handle_subnegotiation(collections.deque([NAWS, b"\x00P\x00\x18"]))
    received = [(r.command, r.option) for r in _records() if r.direction == Direction.RECEIVED]
    assert received == [("WILL", "TTYPE"), ("WILL", "NAWS"), ("SB", "TTYPE"), ("SB", "NAWS")]
    assert all(r.count == 1 for r in _records())
    before = len(_records())
    writer.flush_repeats()
    assert len(_records()) == before


def test_a_repeat_is_counted_and_summarised_once(netlog: Callable[[str], _Collect]) -> None:
    writer, _hooks = _writer()
    writer.link_id = "link1"
    handler = netlog("data.client.link1")
    for _ in range(5):
        writer.handle_do(OPT)
    do_records = [r for r in _records() if r.direction == Direction.RECEIVED]
    assert len(do_records) == 1
    assert len(handler.lines) == 2  # the DO, and the one WONT sent as its answer
    writer.flush_repeats()
    summaries = [r for r in _records() if r.count > 1]
    assert sorted((str(r.direction), r.command, r.count) for r in summaries) == [
        ("received", "DO", 5),
        ("sent", "WONT", 5),
    ]
    assert any("(5 times before login)" in line for line in handler.lines)
    assert len(handler.lines) == 4
    writer.flush_repeats()
    assert len(_records()) == 4


def test_a_repeat_is_still_answered() -> None:
    writer, _hooks = _writer()
    for _ in range(3):
        writer.handle_do(OPT)
    assert writer._transport.write.call_count == 3  # type: ignore[attr-defined]


def test_a_sent_command_that_is_not_a_reply_is_recorded() -> None:
    writer, _hooks = _writer()
    writer.handle_do(OPT)
    writer.handle_do(OPT)
    writer.send_iac(IAC + WONT + OPT)
    writer.send_iac(IAC + WONT + OPT)
    sent = [r for r in _records() if r.direction == Direction.SENT]
    assert len(sent) == 3  # first reply, then two sends outside any received command


def test_sb_ttype_is_never_summarised() -> None:
    writer, _hooks = _writer()
    for name in (b"XTERM", b"XTERM-256COLOR", b"MTTS 137", b"MTTS 137"):
        writer.handle_subnegotiation(collections.deque([TTYPE, IS, name]))
    for _ in range(3):
        writer.send_iac(IAC + SB + TTYPE + SEND + IAC + SE)
    recs = _records()
    assert len([r for r in recs if r.direction == Direction.RECEIVED]) == 4
    assert len([r for r in recs if r.direction == Direction.SENT]) == 3
    writer.flush_repeats()
    assert len(_records()) == 7


def test_a_repeated_gmcp_login_is_summarised_redacted(netlog: Callable[[str], _Collect]) -> None:
    writer, _hooks = _writer()
    writer.link_id = "link2"
    handler = netlog("data.client.link2")
    body = b'Char.Login {"name": "madeupname", "credential": "madeupsecret"}'
    for _ in range(3):
        writer.handle_subnegotiation(collections.deque([GMCP, body]))
    writer.flush_repeats()
    assert "madeupsecret" not in " ".join(handler.lines)
    for rec in _records():
        assert b"madeupsecret" not in rec.data
        assert b"madeupsecret" not in rec.raw
    assert [r.count for r in _records()] == [1, 3]


def test_the_201st_command_closes_the_link_once(caplog: pytest.LogCaptureFixture) -> None:
    writer, _hooks = _writer()
    with caplog.at_level(logging.WARNING, logger="bastproxy.libs.net.negotiation"):
        for _ in range(PRELOGIN_NEGOTIATION_MAX):
            writer.handle_do(OPT)
        writer.close.assert_not_called()  # type: ignore[attr-defined]
        before = len(_records())
        for _ in range(50):
            writer.handle_do(OPT)
    assert writer.negotiation_limit_hit is True
    writer.close.assert_called_once()  # type: ignore[attr-defined]
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1
    assert len(_records()) == before
    assert writer._transport.write.call_count == PRELOGIN_NEGOTIATION_MAX  # type: ignore[attr-defined]


def test_a_dropped_subnegotiation_counts_toward_the_limit() -> None:
    writer, _hooks = _writer()
    for _ in range(PRELOGIN_NEGOTIATION_MAX):
        writer.handle_subnegotiation(collections.deque([b"\x66", b"data"]))
    assert writer.negotiation_limit_hit is False
    assert _records() == []
    writer.handle_subnegotiation(collections.deque([b"\x66", b"data"]))
    assert writer.negotiation_limit_hit is True


def test_there_is_no_limit_after_login() -> None:
    writer, hooks = _writer()
    hooks.logged_in = True
    for _ in range(PRELOGIN_NEGOTIATION_MAX * 2):
        writer.handle_do(OPT)
    assert writer.negotiation_limit_hit is False
    writer.close.assert_not_called()  # type: ignore[attr-defined]
    assert len(_records()) == PRELOGIN_NEGOTIATION_MAX * 4  # every DO and every WONT


def test_the_mud_link_has_no_limit() -> None:
    writer = RecordingTelnetWriter(
        MagicMock(), MagicMock(), fn_encoding=lambda **_k: "utf8", client=True
    )
    writer.is_closing = lambda: False  # type: ignore[method-assign]
    for _ in range(PRELOGIN_NEGOTIATION_MAX * 2):
        writer.handle_will(OPT)
    assert writer.negotiation_limit_hit is False
    assert len(_records()) >= PRELOGIN_NEGOTIATION_MAX * 2


# the real listener -----------------------------------------------------------------


def _do(count: int) -> bytes:
    return (IAC + DO + OPT) * count


async def _closed(client: ScriptedClient) -> None:
    """Wait until the server closed its end of this client's connection."""
    assert client._task is not None
    await wait_until(client._task.done)


async def _close(client: ScriptedClient) -> None:
    """Close a client whose connection the server may have reset."""
    with suppress(ConnectionResetError):
        await client.close()


async def test_normal_negotiation_through_the_listener_is_unchanged() -> None:
    async with proxy_server(connections=True) as proxy:
        client = await proxy.connect(agree={NAWS})
        client.send(IAC + SB + TTYPE + IS + b"xterm" + IAC + SE)
        client.send(IAC + SB + NAWS + b"\x00P\x00\x18" + IAC + SE)
        await wait_until(lambda: proxy.writers[0].get_extra_info("cols") == 80)
        link = proxy.writers[0].link_id
        recs = _records(link)
        assert recs
        assert all(r.count == 1 for r in recs)
        assert any(r.command == "SB" and r.option == "TTYPE" for r in recs)
        assert proxy.writers[0].negotiation_limit_hit is False
        await client.close()


async def test_repeats_are_summarised_when_the_client_logs_in() -> None:
    async with proxy_server(connections=True) as proxy:
        client = await proxy.connect()
        writer = proxy.writers[0]
        base = writer._prelogin_count
        client.send(_do(30))
        await wait_until(lambda: writer._prelogin_count >= base + 30)
        await wait_until(lambda: len(client.commands) >= 30)
        link = writer.link_id
        assert not [r for r in _records(link) if r.count > 1]
        conn = proxy.connections[0]
        conn.state["logged in"] = True
        conn._client_ready()
        summaries = [r for r in _records(link) if r.count > 1]
        assert sorted((str(r.direction), r.command, r.count) for r in summaries) == [
            ("received", "DO", 30),
            ("sent", "WONT", 30),
        ]
        proxy.logout(0)
        await client.close()


async def test_repeats_are_summarised_when_the_link_closes() -> None:
    async with proxy_server(connections=True) as proxy:
        client = await proxy.connect()
        writer = proxy.writers[0]
        base = writer._prelogin_count
        client.send(_do(10))
        await wait_until(lambda: writer._prelogin_count >= base + 10)
        link = writer.link_id
        await client.close()
        await wait_until(lambda: any(r.count > 1 for r in _records(link)))
        assert sorted(r.count for r in _records(link) if r.count > 1) == [10, 10]


async def test_exactly_the_limit_is_accepted_and_one_more_closes() -> None:
    async with proxy_server(connections=True) as proxy:
        client = await proxy.connect()
        writer = proxy.writers[0]
        room = PRELOGIN_NEGOTIATION_MAX - writer._prelogin_count
        client.send(_do(room))
        await wait_until(lambda: writer._prelogin_count == PRELOGIN_NEGOTIATION_MAX)
        await asyncio.sleep(0.2)
        assert writer.negotiation_limit_hit is False
        assert not writer.is_closing()
        client.send(_do(1))
        await wait_until(lambda: writer.negotiation_limit_hit)
        await _closed(client)
        assert writer.is_closing()
        await _close(client)


async def test_bytes_behind_the_limit_in_the_same_chunk_are_ignored() -> None:
    async with proxy_server(connections=True) as proxy:
        client = await proxy.connect()
        writer = proxy.writers[0]
        room = PRELOGIN_NEGOTIATION_MAX - writer._prelogin_count
        client.send(_do(room + 1 + 50))
        await wait_until(lambda: writer.negotiation_limit_hit)
        await _closed(client)
        assert writer._prelogin_count == PRELOGIN_NEGOTIATION_MAX + 1
        replies = [c for c in client.commands if c == (WONT, OPT)]
        assert len(replies) <= room
        await _close(client)


async def test_a_link_closed_before_its_connection_exists_ends_cleanly() -> None:
    async with proxy_server(connections=True) as proxy:
        client = ScriptedClient()
        await client.connect(proxy.port)
        client.send(_do(PRELOGIN_NEGOTIATION_MAX + 20))
        await _closed(client)
        await _close(client)
        await wait_until(lambda: not proxy.connections or proxy.writers[0].is_closing())


async def test_another_client_is_unaffected() -> None:
    async with proxy_server(connections=True) as proxy:
        busy = await proxy.connect()
        other = await proxy.connect(agree={NAWS})
        busy.send(_do(PRELOGIN_NEGOTIATION_MAX + 5))
        await _closed(busy)
        assert proxy.writers[1].negotiation_limit_hit is False
        assert not proxy.writers[1].is_closing()
        other.send(IAC + SB + NAWS + b"\x00P\x00\x18" + IAC + SE)
        await wait_until(lambda: proxy.writers[1].get_extra_info("cols") == 80)
        await _close(busy)
        await other.close()


async def test_a_client_at_the_password_prompt_is_closed_without_a_task_left() -> None:
    async with proxy_server(connections=True) as proxy:
        client = await proxy.connect()
        writer = proxy.writers[0]
        proxy.queues[0].put_nowait("Password: ")
        await wait_until(lambda: b"Password" in bytes(client.text))
        before = {t for t in asyncio.all_tasks() if not t.done()}
        client.send(_do(PRELOGIN_NEGOTIATION_MAX + 5))
        await _closed(client)
        assert writer.is_closing()
        await asyncio.sleep(0.1)
        proxy.queues[0].put_nowait(None)
        await asyncio.sleep(0.1)
        left = {t for t in asyncio.all_tasks() if not t.done()} - before
        assert not [t for t in left if "negotiation" in repr(t)]
        await _close(client)
