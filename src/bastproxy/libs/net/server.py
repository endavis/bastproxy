# Project: bastproxy
# Filename: libs/net/server.py
#
# File Description: creates the server for the proxy
#
# By: Bast
"""Module for creating a custom Telnet server for the proxy.

This module provides the `CustomTelnetServer` class, which extends the `TelnetServer`
class from the `telnetlib3` library to create a custom Telnet server. It includes a
method for advanced negotiation and a factory function for creating the server.

Key Components:
    - CustomTelnetServer: A class that extends `telnetlib3.TelnetServer`.
    - create_server: A factory function for creating the custom Telnet server.

Features:
    - CustomTelnetServer class with a method for advanced negotiation.
    - Factory function to create the server with the custom protocol.

Usage:
    - Instantiate the server using the `create_server` function with the desired
        arguments and keyword arguments.

Classes:
    - `CustomTelnetServer`: Represents a custom Telnet server with advanced negotiation.

Functions:
    - `create_server`: Creates the custom Telnet server with the specified protocol.
"""

# Standard Library
import asyncio
import zlib
from collections.abc import Callable, Coroutine
from typing import Any

# 3rd Party
import telnetlib3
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
    SE,
    WILL,
)

# Project
from bastproxy.libs.logger import get_logger
from bastproxy.libs.net.inflate import BoundedDecompressor
from bastproxy.libs.net.negotiation import RecordingTelnetWriter
from bastproxy.libs.net.protocols import PROTOCOLS

logger = get_logger(__name__)

#: Most bytes one received chunk from a client may inflate to, counted across every MCCP3
#: stream in that chunk (a client can end a stream and start another in the same read). An
#: asyncio socket read is at most 256 KiB, so 16 MiB allows 64 to 1 on a full read; the same
#: limit (#329).
MCCP3_MAX_INFLATED_CHUNK = 16 * 1024 * 1024

#: Most bytes a client link may inflate to, over its whole life, per compressed byte it sent.
#: Each read is bounded on its own above; this bound stops a client from repeating a
#: full-size read, one per read, so memory cannot grow far faster than the bytes received.
MCCP3_MAX_RATIO = 64

#: Inflated bytes a client link is allowed beyond ``MCCP3_MAX_RATIO``, so a short session
#: of very repetitive input is not cut off.
MCCP3_RATIO_SLACK = 1024 * 1024

_IAC_SE = IAC + SE


class CustomTelnetServer(telnetlib3.TelnetServer):
    """Represents a custom Telnet server with advanced negotiation.

    This class extends the `telnetlib3.TelnetServer` class to provide a custom Telnet
    server with advanced negotiation capabilities.

    """

    # class default for tests that build the protocol without __init__
    _mccp2_enabled: bool = False
    _mccp3_inflater: BoundedDecompressor | None = None
    mccp3_failed: bool = False
    #: What is left of ``MCCP3_MAX_INFLATED_CHUNK`` for the chunk being processed.
    _mccp3_budget: int = 0
    #: Compressed bytes inflated on this link so far, across every MCCP3 stream.
    _mccp3_in: int = 0
    #: What those bytes inflated to.
    _mccp3_out: int = 0
    #: True once the client has sent an ``SB NAWS``, so its rows and cols are real (#308).
    naws_reported: bool = False
    #: Called after each reported size; ``ClientConnection`` sets it to forward the size (#308).
    on_naws_cb: Callable[[], None] | None = None
    # the factory default in __init__ builds this writer (annotation only, no class attribute)
    writer: RecordingTelnetWriter

    def on_naws(self, rows: int, cols: int) -> None:
        """Store the client's window size, note it was reported and tell the connection (#308)."""
        super().on_naws(rows, cols)
        self.naws_reported = True
        if self.on_naws_cb is not None:
            try:
                self.on_naws_cb()
            except Exception:
                logger.exception("Could not pass on the client's window size")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the server, defaulting to the writer that records negotiation (#83)."""
        kwargs.setdefault("writer_factory_encoding", RecordingTelnetWriter)
        super().__init__(*args, **kwargs)

    def connection_made(self, transport: Any) -> None:
        """Build the writer, then let the protocol manager watch it for owned options (#566)."""
        super().connection_made(transport)
        PROTOCOLS.telopt.attach(self.writer)

    def _limit_hit(self) -> bool:
        """True once the writer closed the link for too many negotiation commands (#1114)."""
        return getattr(getattr(self, "writer", None), "negotiation_limit_hit", False) is True

    def connection_lost(self, exc: Exception | None) -> None:
        """Write the summaries of the negotiation repeated before login, then close (#1114)."""
        writer = getattr(self, "writer", None)
        if writer is not None:
            try:
                writer.flush_repeats()
            except Exception:
                logger.exception("Could not summarise the negotiation of a closed client link")
        super().connection_lost(exc)

    def begin_advanced_negotiation(self) -> None:
        """Begin advanced negotiation with a newly connected client.

        Replaces telnetlib3's implementation and does not call it. Sent here:

        - ``DO NAWS``, so the client reports its window size (telnetlib3 stores
          it as the ``rows`` and ``cols`` extra info, see ``ClientConnection``); the size feeds
          the window size forwarded to the MUD (#308).
        - ``WILL MXP``, so a client can take the MUD's MXP markup; a client without MXP gets the
          text with the markup stripped (#61).
        - ``WILL EOR``, so a client that agrees gets ``IAC EOR`` after each prompt instead of
          ``IAC GA``; a client that refuses still gets ``IAC GA`` unless it agreed to SGA (#272).
        - ``WILL GMCP``, ``WILL MSDP`` and ``WILL MSSP``, so a client can take the MUD's
          out-of-band data and status table from the proxy, which terminates these protocols on
          every link (ADR-0001, #59, #60). A client receives nothing until it answers ``DO``
          and has logged in.

        Deliberately not sent:

        - ``WILL <option>`` for each option a plugin owns for clients (``telopt.register``,
          #566): the client is offered it when it logs in (``TeloptManager.client_ready``, #703).

        - ``WILL BINARY`` (and so no ``DO BINARY`` from telnetlib3, which follows an accepted
          ``WILL BINARY``): plain telnet in BINARY mode sends Enter as a bare LF and echoes it
          locally without CR, so the next output line starts at the column the typed command
          ended at (#573). utf8 comes from ``force_binary=True`` (#63), not from BINARY. A
          client that asks for BINARY itself still gets it from telnetlib3's default handling.
        - ``WILL SGA``: with SGA enabled ``send_ga()`` sends no GA, and MUD
          clients use GA to find prompts. A client may still send ``DO SGA`` on its own, which
          telnetlib3 accepts and which then suppresses GA (#272).
        - ``DO CHARSET``: ``force_binary=True`` on the listeners already fixes
          the encoding (#63) and CHARSET could renegotiate it.

        Sent when the listener passes ``compression=True`` and the link is not TLS
        (the guard telnetlib3 uses): ``WILL MCCP2_COMPRESS`` and ``WILL MCCP3_COMPRESS``.
        MCCP2 starts when the client answers ``DO``. MCCP3 is accepted only after this offer
        (``always_will``); a client that agrees then sends ``SB MCCP3`` and compresses its
        stream, which ``data_received`` inflates with a bound (#329).

        telnetlib3 still sends ``DO NEW_ENVIRON`` and its own deferred
        ``WILL ECHO`` from its own code, outside this method.

        A client whose first reply comes after ``connect_maxwait`` is offered all of this
        late, from ``data_received`` through ``_advance_late`` (#1005). Such a client that
        agrees to TTYPE but never sends ``SB TTYPE IS`` gets no ``DO NEW_ENVIRON``; the proxy
        does not use a client's NEW_ENVIRON, so that is accepted.

        """
        self.writer.iac(DO, NAWS)
        self.writer.iac(WILL, GMCP)
        self.writer.iac(WILL, MSDP)
        self.writer.iac(WILL, MSSP)
        self.writer.iac(WILL, MXP)
        self.writer.iac(WILL, EOR)
        if self._mccp2_enabled and self.writer.get_extra_info("ssl_object") is None:
            self.writer.iac(WILL, MCCP2_COMPRESS)
            # redundant on telnetlib3 5.0.3, which accepts an offered MCCP3; kept explicit
            self.writer.always_will.add(MCCP3_COMPRESS)
            self.writer.iac(WILL, MCCP3_COMPRESS)

    def _mccp3_start(self) -> None:
        """Do nothing: telnetlib3 5.0.3 would inflate any ``SB MCCP3`` with no output limit.

        ``data_received`` inflates an agreed stream with its own bound instead.
        """
        logger.debug("telnetlib3 MCCP3 start ignored on a client link")

    def _mccp3_fail(self) -> None:
        """Close this client's link after a broken or over-limit MCCP3 stream (#329)."""
        self.mccp3_failed = True
        self._mccp3_inflater = None
        logger.error(
            "MCCP3 decompression error on a client link (a broken stream or output over an "
            "inflation limit), closing the connection to the client"
        )
        self.writer.close()

    def _feed_pieces(self, data: bytes) -> bytes:
        """Feed plain telnet bytes piece by piece, stopping where an MCCP3 stream starts.

        Pieces end after each ``IAC SE`` (and after a leading ``SE``, for an ``IAC`` and
        ``SE`` split across reads), so a parsed ``SB MCCP3`` is seen before the bytes behind
        it are read. Splitting is safe: telnetlib3 parses byte by byte. Returns the bytes
        after a started stream, which are compressed; otherwise ``b""``. A start requested
        while a stream is already open is cleared.
        """
        while data and not self.mccp3_failed and not self._limit_hit():
            if data[:1] == SE:
                end = 1
            else:
                found = data.find(_IAC_SE)
                end = len(data) if found == -1 else found + 2
            piece, data = data[:end], data[end:]
            super().data_received(piece)
            if not self.writer.mccp3_start_requested:
                continue
            self.writer.mccp3_start_requested = False
            if self._mccp3_inflater is not None:
                logger.debug("Ignored an SB MCCP3 inside an open MCCP3 stream")
                continue
            self._mccp3_inflater = BoundedDecompressor(
                zlib.decompressobj(), MCCP3_MAX_INFLATED_CHUNK
            )
            return data
        return b""

    def _feed_compressed(self, data: bytes) -> bytes:
        """Inflate bounded *data* of an open stream and feed it on; return bytes after its end.

        The output is limited by what is left of this read's budget and by the link's ratio
        limit (``MCCP3_MAX_RATIO`` times the compressed bytes received, plus
        ``MCCP3_RATIO_SLACK``), whichever is smaller.
        """
        inflater = self._mccp3_inflater
        if inflater is None:
            return data
        allowance = (
            MCCP3_MAX_RATIO * (self._mccp3_in + len(data)) + MCCP3_RATIO_SLACK - self._mccp3_out
        )
        try:
            out = inflater.decompress(data, min(self._mccp3_budget, allowance))
        except zlib.error:
            self._mccp3_fail()
            return b""
        self._mccp3_budget -= len(out)
        rest = b""
        ended = bool(inflater.eof)
        if ended:
            rest = bytes(inflater.unused_data)
        self._mccp3_in += len(data) - len(rest)
        self._mccp3_out += len(out)
        self._feed_pieces(out)
        if ended:
            self._mccp3_inflater = None
        return rest

    def data_received(self, data: bytes) -> None:
        """Process client data, inflating a client's MCCP3 stream when it was agreed (#329).

        MCCP3 starts only when the proxy offered it and the client agreed (see
        ``RecordingTelnetWriter._handle_sb_mccp3``); the stream can start mid-chunk. All that
        *data* inflates to, across every MCCP3 stream in it, is bounded by
        ``MCCP3_MAX_INFLATED_CHUNK``, so ending a stream and starting another in the same read
        does not raise the limit. Across reads, the link may inflate to no more than
        ``MCCP3_MAX_RATIO`` times the compressed bytes it sent, plus ``MCCP3_RATIO_SLACK``.
        A broken stream or one over either bound closes this client's
        link, and nothing more from it is processed. After a clean end the rest of the data is
        plain again.
        """
        self._mccp3_budget = MCCP3_MAX_INFLATED_CHUNK
        while data and not self.mccp3_failed and not self._limit_hit():
            if self._mccp3_inflater is None:
                data = self._feed_pieces(data)
            else:
                data = self._feed_compressed(data)
        self._advance_late()

    def _advance_late(self) -> None:
        """Start advanced negotiation for a client whose first reply came after the wait (#1005).

        telnetlib3 checks whether to start it only until ``connect_maxwait`` ends the wait for the
        shell, so a late ``WILL TTYPE`` would never reach ``begin_advanced_negotiation``. Before
        that, telnetlib3 sets ``_advanced`` itself on the chunk that qualifies, so this does
        nothing for a fast client. ``_advanced`` is a private telnetlib3 name (canary test).
        """
        if (
            self._advanced
            or self.mccp3_failed
            or self._limit_hit()
            or not self.negotiation_should_advance()
        ):
            return
        self._advanced = True
        asyncio.get_running_loop().call_soon(self.begin_advanced_negotiation)


def create_server(*args: Any, **kwargs: Any) -> Coroutine:
    """Create the custom Telnet server with the specified protocol.

    This factory function creates a custom Telnet server using the `CustomTelnetServer`
    class as the protocol factory. It accepts any arguments and keyword arguments
    supported by the `telnetlib3.create_server` function.

    Args:
        *args: Positional arguments to be passed to `telnetlib3.create_server`.
        **kwargs: Keyword arguments to be passed to `telnetlib3.create_server`.

    Returns:
        A coroutine that creates the custom Telnet server.

    Raises:
        Any exception raised by `telnetlib3.create_server`.

    """
    kwargs["protocol_factory"] = CustomTelnetServer
    return telnetlib3.create_server(*args, **kwargs)
