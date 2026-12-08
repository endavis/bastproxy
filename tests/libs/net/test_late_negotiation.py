"""A client replying after ``connect_maxwait`` is still offered the options (#1005)."""

import asyncio
import time

import telnetlib3.server_base
from telnetlib3.telopt import (
    DO,
    EOR,
    GMCP,
    IAC,
    MCCP2_COMPRESS,
    MCCP3_COMPRESS,
    MSDP,
    MSSP,
    MXP,
    NAWS,
    WILL,
)

from tests.libs.net.clients import proxy_server, sb_frame, wait_until

MAXWAIT = 0.5
LATE = 0.8
OFFERS = (
    IAC + DO + NAWS,
    IAC + WILL + GMCP,
    IAC + WILL + MSDP,
    IAC + WILL + MSSP,
    IAC + WILL + MXP,
    IAC + WILL + EOR,
    IAC + WILL + MCCP2_COMPRESS,
    IAC + WILL + MCCP3_COMPRESS,
)


def test_base_server_still_has_advanced() -> None:
    """Canary: ``_advance_late`` relies on telnetlib3's private ``_advanced`` flag."""
    assert hasattr(telnetlib3.server_base.BaseServer, "_advanced")


async def test_late_first_reply_still_gets_offers() -> None:
    async with proxy_server(connect_maxwait=MAXWAIT) as proxy:
        client = await proxy.connect({NAWS}, first_reply_delay=LATE)
        await client.wait_for(lambda: IAC + DO + NAWS in client.raw)
        await client.wait_for(lambda: IAC + WILL + MCCP3_COMPRESS in client.raw)
        client.send(sb_frame(NAWS, b"\x00\x64\x00\x28"))
        await client.wait_for(lambda: bool(proxy.protocol_of(0).get_extra_info("cols")))
        await asyncio.sleep(0.3)
        raw = bytes(client.raw)
        cols = proxy.protocol_of(0).get_extra_info("cols")
        await client.close()
    for offer in OFFERS:
        assert raw.count(offer) == 1, offer
    assert cols == 100


async def test_fast_client_gets_each_offer_once() -> None:
    async with proxy_server(connect_maxwait=MAXWAIT) as proxy:
        client = await proxy.connect({NAWS})
        await asyncio.sleep(0.3)
        raw = bytes(client.raw)
        await client.close()
    for offer in OFFERS:
        assert raw.count(offer) == 1, offer


async def test_raw_tcp_client_shell_starts_at_maxwait_without_offers() -> None:
    async with proxy_server(connect_maxwait=MAXWAIT) as proxy:
        start = time.monotonic()
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        try:
            await wait_until(lambda: bool(proxy.writers))
            elapsed = time.monotonic() - start
            await asyncio.sleep(0.3)
            advanced = proxy.protocol_of(0)._advanced
        finally:
            writer.close()
            del reader
    assert elapsed < 1.0
    assert advanced is False
