# Project: bastproxy
# Filename: plugins/core/web/libs/_proxyclient.py
#
# File Description: a client socket as a proxy client: MUD output as spans, input to the MUD
#
# By: Bast
"""A client socket is a proxy client, so it gets the MUD's output and its input reaches the MUD."""

# Standard Library
import asyncio
import datetime
import json
import logging
import re
from collections import deque
from collections.abc import Callable
from typing import Any, cast
from uuid import uuid4

from bastproxy.libs.api import API
from bastproxy.libs.logger import (
    echo_off_placeholder,
    get_logger,
    masked_output_placeholder,
)
from bastproxy.libs.net import mxp
from bastproxy.libs.net.naws import DEFAULT_ROWS, WINDOW_SIZE
from bastproxy.libs.outputlink import apply_links
from bastproxy.libs.records import (
    NetworkData,
    NetworkDataLine,
    Originated,
    ProcessDataToMud,
)
from bastproxy.libs.typedline import typed_line_for_log

from ._tls import LOGGER_NAME
from ._ws import (
    CLOSE_INTERNAL,
    CLOSE_POLICY,
    CLOSE_SESSION_ENDED,
    MAX_MESSAGE,
    SocketConnection,
    SocketHub,
    envelope,
    error_message,
)

# keep module identity across a reload of the plugin (other objects hold these classes)
CANRELOAD = False

OUTPUT_QUEUE_LIMIT = 5000
MAX_DIMENSION = 65535
CONN_TYPE = "websocket"
RECORD_ID = re.compile(r"[0-9a-f]{32}")


def _visible(api: Any, raw: str) -> str:
    """The text a client sees for ``raw`` (text with colour codes): the span texts joined."""
    ansi = api("plugins.core.colors:colorcode.to.ansicode")(raw)
    spans = api("plugins.core.colors:ansicode.to.spans")(ansi)
    return "".join(str(span["text"]) for span in spans)


def link_prefix(api: Any) -> str | None:
    """The command prefix links are run with, or None when the commands plugin has none."""
    prefix_api = "plugins.core.commands:command.prefix.get"
    if not api("libs.api:api.exists")(prefix_api):
        return None
    prefix = api(prefix_api)()
    return prefix if isinstance(prefix, str) and prefix else None


def output_payload(api: Any, line: NetworkDataLine) -> dict[str, Any]:
    """The ``output`` message for a line: its text as colour spans.

    A line the proxy made may carry links (#960); they become the ``link`` of the spans. A line
    from the MUD never gets one, whatever its ``links`` hold. Each link also carries a ``hint``,
    the command line MXP would send for it, when the command prefix is known (#976).
    """
    text = cast(str, mxp.render_for_client(line, False)).rstrip("\r\n")
    spans = api("plugins.core.colors:ansicode.to.spans")(text)
    if line.internal and line.links:
        spans = apply_links(spans, line.links, lambda raw: _visible(api, raw), link_prefix(api))
    return envelope("output", spans=spans, prompt=bool(line.is_prompt), record=line.uuid)


class OutputBuffer:
    """The newest rendered MUD output lines, kept to replay to a client that connects.

    Only MUD output (``line.frommud and line.is_io``) is kept: internal lines such as a
    command reply are often sent to one client, and replaying them to another would leak them.
    """

    def __init__(self, size: int = 0) -> None:
        self._size = max(0, size)
        self._lines: deque[dict[str, Any]] = deque(maxlen=self._size)

    def __len__(self) -> int:
        return len(self._lines)

    @property
    def size(self) -> int:
        """How many lines the buffer keeps."""
        return self._size

    def resize(self, size: int) -> None:
        """Change the limit at once, keeping the newest lines; 0 empties the buffer."""
        self._size = max(0, size)
        self._lines = deque(self._lines, maxlen=self._size)

    def add(self, payload: dict[str, Any]) -> None:
        """Keep one rendered ``output`` payload, dropping the oldest past the limit."""
        if self._size:
            self._lines.append(payload)

    def add_line(self, api: Any, line: NetworkDataLine) -> None:
        """Keep a line when it is MUD output that is sent to clients."""
        if not self._size or not (line.frommud and line.is_io and line.send):
            return
        try:
            self.add(output_payload(api, line))
        except Exception:
            get_logger(LOGGER_NAME).error("could not render a line for replay", exc_info=True)

    def snapshot(self) -> list[dict[str, Any]]:
        """The kept payloads, oldest first."""
        return list(self._lines)

    def contains(self, record: str) -> bool:
        """Whether a kept payload has this record id."""
        return any(payload.get("record") == record for payload in self._lines)

    def after(self, record: str) -> list[dict[str, Any]] | None:
        """The payloads after the one with this record id, oldest first; None when it is gone."""
        kept: list[dict[str, Any]] = []
        for payload in reversed(self._lines):
            if payload.get("record") == record:
                kept.reverse()
                return kept
            kept.append(payload)
        return None


def replay_messages(
    payloads: list[dict[str, Any]], budget: int = MAX_MESSAGE
) -> list[dict[str, Any]]:
    """Split payloads into ``replay`` messages of at most ``budget`` bytes, oldest first.

    A payload that is larger than the budget alone gets its own message.
    """
    overhead = len(json.dumps(envelope("replay", lines=[]), default=str))
    messages: list[dict[str, Any]] = []
    chunk: list[dict[str, Any]] = []
    used = overhead
    for payload in payloads:
        size = len(json.dumps(payload, default=str)) + 2  # the ", " between items
        if chunk and used + size > budget:
            messages.append(envelope("replay", lines=chunk))
            chunk = []
            used = overhead
        chunk.append(payload)
        used += size
    if chunk:
        messages.append(envelope("replay", lines=chunk))
    return messages


def _dimension(value: object) -> int | None:
    """The value as a window size, or None when it is not an integer from 1 to 65535."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 1 <= value <= MAX_DIMENSION else None


class SocketClient:
    """The proxy-client face of one client socket.

    It offers what the clients plugin and the record classes read from a telnet
    ``ClientConnection``: an id, an address, the login state, ``send_to``, a window size.
    """

    def __init__(self, socket: SocketConnection, addr: str, port: str) -> None:
        self.uuid = uuid4().hex
        self.socket = socket
        self.addr = addr
        self.port = port
        self.api = API(owner_id=f"plugins.core.web:socket:{self.uuid}")
        self.conn_type = CONN_TYPE
        self.listener_port: int | None = getattr(socket, "listener_port", None)
        # True when the session ended (close code 4001), set before the client is removed
        self.logged_out = False
        self.connected = True
        self.state: dict[str, bool] = {"logged in": False}
        self.view_only = socket.view_only
        self.connected_time = datetime.datetime.now(datetime.UTC)
        self._last_input = self.connected_time
        self.naws_reported = False
        self.cols = 80
        self.rows = DEFAULT_ROWS
        self.resuming = False
        self.resumed: bool | None = None
        self.lines_sent = 0
        self.lines_received = 0
        self.bytes_sent = 0
        self.bytes_received = 0
        self.mxp_enabled = False
        self.data_logger = logging.getLogger(f"data.client.{self.uuid}")
        self.data_logger.info("%-12s : %s", "client_open", f"{self.conn_type} {addr}:{port}")
        self.queue: asyncio.Queue[NetworkDataLine] = asyncio.Queue(OUTPUT_QUEUE_LIMIT)
        self.task: asyncio.Task[None] | None = None
        # the buffered output sent before the live lines
        self.replay: list[dict[str, Any]] = []

    @property
    def term_type(self) -> str:
        """The terminal type shown in the client list."""
        return CONN_TYPE

    @property
    def connected_length(self) -> str:
        """How long the socket has been connected, in a human-readable format."""
        return cast(
            str,
            self.api("plugins.core.utils:timedelta.to.string")(
                self.connected_time, datetime.datetime.now(datetime.UTC)
            ),
        )

    @property
    def idle(self) -> str:
        """How long since the socket last sent input, in a human-readable format."""
        return cast(
            str,
            self.api("plugins.core.utils:timedelta.to.string")(
                self._last_input, datetime.datetime.now(datetime.UTC)
            ),
        )

    def telnet_options(self) -> tuple[list[str], list[str]]:
        """A socket negotiates no telnet options."""
        return [], []

    def send_to(self, data: object) -> None:
        """Queue a line for the writer; a full queue closes the socket (1008)."""
        if not self.connected:
            return
        if not isinstance(data, NetworkDataLine):
            get_logger(LOGGER_NAME).error(
                "socket client %s got a type that is not NetworkDataLine: %s",
                self.uuid,
                type(data),
            )
            return
        if not data.is_io:
            return
        try:
            self.queue.put_nowait(data)
        except asyncio.QueueFull:
            self.connected = False
            self.socket.close(CLOSE_POLICY, "output queue full")

    def output_message(self, line: NetworkDataLine) -> dict[str, Any]:
        """The ``output`` message for a line: its text as colour spans."""
        return output_payload(self.api, line)

    async def write(self) -> None:
        """Send the replay, then queued lines, to the socket until it is closed."""
        messages = replay_messages(self.replay)
        if self.resumed is not None:
            if not messages:
                messages = [envelope("replay", lines=[])]
            messages[0]["resumed"] = self.resumed
        for message in messages:
            if not await self.socket.send_wait(message):
                return
        replayed = {str(payload["record"]) for payload in self.replay}
        self.replay = []
        while self.connected:
            line = await self.queue.get()
            if line.uuid in replayed:
                continue
            try:
                message = self.output_message(line)
            except Exception:
                get_logger(LOGGER_NAME).error(
                    "could not render a line for socket client %s", self.uuid, exc_info=True
                )
                continue
            if not await self.socket.send_wait(message):
                return
            line.was_sent = True
            self.lines_sent += 1
            self.data_logger.info(
                "%-12s : %s",
                "client_write",
                masked_output_placeholder(line.line) if line.mask_log else line.line,
            )

    def _mud_echo_off(self) -> bool:
        mud_connection = self.api("plugins.core.proxy:mud.connection.get")()
        return bool(mud_connection and mud_connection.echo_off)

    def handle_input(self, message: dict[str, Any]) -> None:
        """Send the text of an ``input`` message to the MUD, one line at a time."""
        text = message.get("text")
        if not isinstance(text, str):
            self.socket.send(error_message("bad_message", "text must be a string", "input"))
            return
        if self.view_only:
            self.socket.send(error_message("view_only", "this session is view only", "input"))
            return
        self._last_input = datetime.datetime.now(datetime.UTC)
        echo_off = self._mud_echo_off()
        for part in text.splitlines() or [""]:
            self.lines_received += 1
            self.data_logger.info(
                "%-12s : %s",
                "client_read",
                echo_off_placeholder(part) if echo_off else typed_line_for_log(self.api, part),
            )
            WINDOW_SIZE.client_input(self)
            line = NetworkDataLine(part, originated=Originated.CLIENT)
            line.mask_log = echo_off
            ProcessDataToMud(
                NetworkData(line, owner_id=f"client:{self.uuid}"), client_id=self.uuid
            )()

    def handle_cols(self, message: dict[str, Any]) -> None:
        """Take the window size from a ``cols`` message."""
        cols = _dimension(message.get("cols"))
        rows = _dimension(message["rows"]) if "rows" in message else DEFAULT_ROWS
        if cols is None or rows is None:
            self.socket.send(
                error_message(
                    "bad_message", f"cols and rows are integers from 1 to {MAX_DIMENSION}", "cols"
                )
            )
            return
        self.cols = cols
        self.rows = rows
        self.naws_reported = True
        WINDOW_SIZE.client_resized(self)


class SocketClients:
    """Makes each open client socket a registered proxy client."""

    def __init__(
        self, hub: SocketHub, buffer: Callable[[], OutputBuffer | None] | None = None
    ) -> None:
        self._hub = hub
        self._buffer = buffer
        self._clients: dict[SocketConnection, SocketClient] = {}
        hub.register("input", self._input)
        hub.register("cols", self._cols)
        hub.add_listener(self.opened, self.closed)

    def client_for(self, conn: SocketConnection) -> SocketClient | None:
        """The proxy client of a socket, or None."""
        return self._clients.get(conn)

    def _input(self, conn: SocketConnection, message: dict[str, Any]) -> None:
        client = self._clients.get(conn)
        if client is not None:
            client.handle_input(message)

    def _cols(self, conn: SocketConnection, message: dict[str, Any]) -> None:
        client = self._clients.get(conn)
        if client is not None:
            client.handle_cols(message)

    def opened(self, conn: SocketConnection) -> None:
        """Register a new socket as a proxy client, logged in, and start its writer."""
        peer = conn.peer
        addr, port = (str(peer[0]), str(peer[1])) if peer else ("-", "-")
        client = SocketClient(conn, addr, port)
        conn.client_id = client.uuid
        resume = getattr(conn, "resume", None)
        resume_id = resume if isinstance(resume, str) and RECORD_ID.fullmatch(resume) else None
        buffer = self._buffer() if self._buffer is not None else None
        # only an id found in the buffer is a resume; any other id is a fresh login. Decided
        # before registration because logging the client in raises the login event. Everything
        # here is synchronous, so no line can arrive between this check and the replay below.
        client.resuming = bool(buffer is not None and resume_id and buffer.contains(resume_id))
        self._clients[conn] = client
        try:
            client.api("plugins.core.clients:client.add")(client)
            if client.view_only:
                client.api("plugins.core.clients:client.logged.in.set.view.only")(client.uuid)
            else:
                client.api("plugins.core.clients:client.logged.in.set")(client.uuid)
                WINDOW_SIZE.client_ready(client)
        except Exception:
            get_logger(LOGGER_NAME).error(
                "could not register socket client %s", client.uuid, exc_info=True
            )
            self._drop(conn)
            conn.close(CLOSE_INTERNAL, "could not register")
            return
        # opened and the sends of MUD output are synchronous: a line sent before the client
        # was logged in is in this snapshot only; one sent after is queued, and the writer
        # skips it when the snapshot has it too
        if resume is None:
            if buffer is not None:
                client.replay = buffer.snapshot()
        else:
            lines = (
                buffer.after(resume_id)
                if buffer is not None and resume_id is not None and client.resuming
                else None
            )
            client.resumed = lines is not None
            if lines is not None:
                client.replay = lines
            elif buffer is not None:
                client.replay = buffer.snapshot()
            get_logger(LOGGER_NAME).info(
                "socket client %s resumed after %s: %s",
                client.uuid,
                resume_id or "malformed",
                "partial replay" if client.resumed else "full replay",
            )
        client.task = asyncio.create_task(client.write(), name=f"ws-output-{client.uuid}")

    def closed(self, conn: SocketConnection) -> None:
        """A socket ended: remove its proxy client."""
        self._drop(conn)

    def _drop(self, conn: SocketConnection) -> None:
        client = self._clients.pop(conn, None)
        if client is None:
            return
        client.connected = False
        client.logged_out = getattr(conn, "close_code", None) == CLOSE_SESSION_ENDED
        if client.task is not None:
            client.task.cancel()
        try:
            client.api("plugins.core.clients:client.remove")(client)
        except Exception:
            get_logger(LOGGER_NAME).error(
                "could not remove socket client %s", client.uuid, exc_info=True
            )
        WINDOW_SIZE.client_gone(client)

    def close(self) -> None:
        """Drop every socket client and stop listening."""
        for conn in list(self._clients):
            self._drop(conn)
        self._hub.remove_listener(self.opened, self.closed)
        self._hub.unregister("input")
        self._hub.unregister("cols")
