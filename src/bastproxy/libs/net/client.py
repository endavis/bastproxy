# Project: bastproxy
# Filename: libs/net/client.py
#
# File Description: Client connection handling.
#
# By: Bast/Jubelo
"""Module for handling client connections in the bastproxy project.

This module provides the `ClientConnection` class and several utility functions for
managing client connections, including registration, unregistration, and handling of
telnet clients. It includes methods for sending and receiving data, processing login
attempts, and managing client states.

Key Components:
    - ClientConnection: A class that represents a client connection and handles
        communication.
    - register_client: Function to register a new client connection.
    - unregister_client: Function to unregister a client connection.
    - client_telnet_handler: Function to handle new telnet client connections.

Features:
    - Management of client connection states and login attempts.
    - Sending and receiving data through telnet connections.
    - Logging and tracking of client activities.
    - Handling of view-only client connections.
    - Registration and unregistration of client connections.

Usage:
    - Instantiate `ClientConnection` to create a new client connection.
    - Use `register_client` to register a new client connection.
    - Use `unregister_client` to unregister a client connection.
    - Use `client_telnet_handler` to handle new telnet client connections.

Classes:
    - `ClientConnection`: Represents a class that handles client connections.

"""

# Standard Library
import asyncio
import collections
import contextlib
import datetime
import logging
import re
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

# Third Party
from telnetlib3 import TelnetReaderUnicode, TelnetWriterUnicode
from telnetlib3.telopt import ECHO, GMCP, MSDP, MSSP, MXP, WILL, WONT

if TYPE_CHECKING:
    from telnetlib3 import TelnetServer

# Project
from bastproxy.libs.api import API
from bastproxy.libs.asynch import TaskItem
from bastproxy.libs.auth import (
    DEFAULT_PASSWORD,
    LOGIN_FAIL_DELAY,
    LOGIN_LIMITER,
    LoginLimiter,
    check_password,
    client_bucket,
    is_loopback_address,
)
from bastproxy.libs.logger import (
    echo_off_placeholder,
    get_logger,
    input_placeholder,
    masked_output_placeholder,
)
from bastproxy.libs.net import mxp, telnet
from bastproxy.libs.net.address import format_address, local_port
from bastproxy.libs.net.naws import WINDOW_SIZE
from bastproxy.libs.net.negotiation import option_names
from bastproxy.libs.net.protocols import PROTOCOLS
from bastproxy.libs.records import (
    NetworkData,
    NetworkDataLine,
    Originated,
    ProcessDataToMud,
    SendDataDirectlyToClient,
)
from bastproxy.libs.typedline import typed_line_for_log

logger = get_logger(__name__)

_TERM_DISALLOWED = re.compile(r"[^A-Za-z0-9._+-]")
_TERM_MAX_LENGTH = 32
# how long the handler waits for the writer task to send the last message before it closes
WRITER_FINISH_TIMEOUT = 5.0
LOCKOUT_MESSAGE = "Too many login attempts. Goodbye."
THROTTLE_MESSAGE = "Too many failed logins. Please try again later."


class ClientConnection:
    """Represents a client connection and handles communication."""

    # class defaults, so a connection built without ``__init__`` (as tests do) still counts
    lines_sent: int = 0
    lines_received: int = 0
    # the failure counter both logins share, and the pause after a wrong password
    login_limiter: LoginLimiter = LOGIN_LIMITER
    login_fail_delay: float = LOGIN_FAIL_DELAY
    # set by the password line: the connection is refused (send the message, then close), or the
    # password was wrong and the next line waits for ``login_fail_delay``
    login_refused: bool = False
    login_failed: bool = False

    def __init__(
        self,
        addr: str,
        port: str,
        conn_type: str,
        reader: TelnetReaderUnicode,
        writer: TelnetWriterUnicode,
    ) -> None:
        """Initialize a client connection.

        This constructor initializes the client connection with the provided address,
        port, connection type, reader, and writer.

        Args:
            addr: The address of the client.
            port: The port of the client.
            conn_type: The type of connection (e.g., telnet).
            reader: The TelnetReaderUnicode instance for reading data.
            writer: The TelnetWriterUnicode instance for writing data.

        """
        # The writer names the link before the client exists, so negotiation records, the data
        # logger and the registered client share one id (#83). Test writers have none.
        link_id = getattr(writer, "link_id", None)
        self.uuid = link_id if isinstance(link_id, str) else uuid4().hex
        self.addr: str = addr
        self.port: str = port
        self.api = API(owner_id=f"libs.net.client:{self.uuid}")
        self.login_attempts: int = 0
        self.conn_type: str = conn_type
        self.listener_port: int | None = local_port(writer)
        self.connected: bool = True
        self.state: dict[str, bool] = {"logged in": False}
        self.view_only = False
        self.send_queue: asyncio.Queue[NetworkDataLine | None] = asyncio.Queue()
        self.connected_time = datetime.datetime.now(datetime.UTC)
        self.reader: TelnetReaderUnicode = reader
        self.writer: TelnetWriterUnicode = writer
        self.telnet_server: TelnetServer | None = self.writer.protocol
        self.data_logger = logging.getLogger(f"data.client.{self.uuid}")
        self.data_logger.info("%-12s : %s", "client_open", f"{conn_type} {addr}:{port}")
        self.max_lines_to_process = 15
        self.lines_sent: int = 0
        self.lines_received: int = 0
        # the lower-cased modules and versions from the client's Core.Supports (#59)
        self.gmcp_modules: dict[str, int] = {}
        self._wire_oob()
        if self.telnet_server is not None:
            # a size reported before this connection existed is already stored on the server
            self.telnet_server.on_naws_cb = self._on_naws

    def _on_naws(self) -> None:
        """Offer the client's new size to the MUD link (#308)."""
        WINDOW_SIZE.client_resized(self)

    @property
    def naws_reported(self) -> bool:
        """Return True once the client has reported a window size over NAWS."""
        return bool(getattr(self.telnet_server, "naws_reported", False))

    def _wire_oob(self) -> None:
        """Hand this link's GMCP, MSDP and MSSP to the protocol manager (#59)."""
        self.writer.oob_option_callback = self._on_oob_option  # type: ignore[attr-defined]
        self.writer.set_ext_callback(GMCP, self._on_gmcp)
        self.writer.set_ext_callback(MSDP, self._on_msdp)
        # messages that arrived before this connection existed, such as a Core.Supports.Set
        # sent right behind the client's DO
        pending = getattr(self.writer, "pending_oob", None)
        if isinstance(pending, collections.deque):
            while pending:
                opt, args = pending.popleft()
                (self._on_gmcp if opt == GMCP else self._on_msdp)(*args)

    def _on_oob_option(self, opt: bytes, enabled: bool) -> None:
        PROTOCOLS.client_option_changed(self, opt, enabled)

    def _on_gmcp(self, package: str, data: Any) -> None:
        PROTOCOLS.on_client_gmcp(self, package, data)

    def _on_msdp(self, variables: dict[str, Any]) -> None:
        PROTOCOLS.on_client_msdp(self, variables)

    def _client_ready(self) -> None:
        """Tell the protocol manager this client logged in; a failure never stops the login."""
        try:
            PROTOCOLS.client_ready(self)
        except Exception:
            logger.exception("Could not start GMCP, MSDP and MSSP for client %s", self.uuid)
        WINDOW_SIZE.client_ready(self)
        # one summary per command the client repeated before login (#1114)
        flush = getattr(self.writer, "flush_repeats", None)
        if flush is not None:
            flush()

    @property
    def rows(self) -> int:
        """Return the client's window height in rows.

        telnetlib3 stores the value in the writer's extra info and updates it
        when the client answers NAWS. Until then it is telnetlib3's server
        default, 25 rows. The active client's size is forwarded to the MUD (#308).

        Returns:
            The number of rows.

        """
        return int(self.writer.get_extra_info("rows"))

    @property
    def cols(self) -> int:
        """Return the client's window width in columns.

        telnetlib3 stores the value in the writer's extra info and updates it
        when the client answers NAWS. Until then it is telnetlib3's server
        default, 80 columns. The active client's size is forwarded to the MUD (#308).

        Returns:
            The number of columns.

        """
        return int(self.writer.get_extra_info("cols"))

    @property
    def mccp2_active(self) -> bool:
        """Return True while the proxy compresses output to this client with MCCP2.

        Each client negotiates MCCP2 on its own link; one client's choice does not
        affect another client or the MUD link (ADR-0001, #58).

        Returns:
            True when this client's output is compressed.

        """
        return bool(self.writer.mccp2_active)

    @property
    def gmcp_enabled(self) -> bool:
        """Return True while GMCP is negotiated on this client's link (we sent WILL, got DO)."""
        return bool(self.writer.local_option.enabled(GMCP))

    @property
    def mssp_enabled(self) -> bool:
        """Return True while MSSP is negotiated on this client's link (we sent WILL, got DO)."""
        return bool(self.writer.local_option.enabled(MSSP))

    @property
    def mxp_enabled(self) -> bool:
        """Return True while MXP is negotiated on this client's link (we sent WILL, got DO)."""
        return self.writer.local_option.enabled(MXP) is True

    @property
    def msdp_enabled(self) -> bool:
        """Return True while MSDP is negotiated on this client's link (we sent WILL, got DO)."""
        return bool(self.writer.local_option.enabled(MSDP))

    @property
    def connected_length(self) -> str:
        """Calculate the length of time the client has been connected.

        This property calculates the duration for which the client has been connected
        by comparing the current time with the connection start time.

        Returns:
            The duration of the connection in a human-readable format.

        """
        return cast(
            str,
            self.api("plugins.core.utils:timedelta.to.string")(
                self.connected_time, datetime.datetime.now(datetime.UTC)
            ),
        )

    @property
    def idle(self) -> str:
        """Return how long the client has been silent, in a human-readable format.

        The value comes from telnetlib3's ``TelnetServer.idle``, which counts
        every byte received from the client, negotiation replies included, not
        only typed input. telnetlib3 measures it with the naive local
        ``datetime.now()``, so only the elapsed seconds are used here.

        Returns:
            The idle time, or ``-`` when there is no telnet server.

        """
        if self.telnet_server is None:
            return "-"
        now = datetime.datetime.now(datetime.UTC)
        idle = datetime.timedelta(seconds=float(self.telnet_server.idle))
        return cast(str, self.api("plugins.core.utils:timedelta.to.string")(now - idle, now))

    @property
    def bytes_sent(self) -> int:
        """Return the uncompressed telnet bytes sent to the client, before MCCP2 (0 without one)."""
        return int(getattr(self.telnet_server, "tx_bytes", 0))

    @property
    def bytes_received(self) -> int:
        """Return the uncompressed telnet bytes from the client, after MCCP3 (0 without one)."""
        return int(getattr(self.telnet_server, "rx_bytes", 0))

    def telnet_options(self) -> tuple[list[str], list[str]]:
        """Return the enabled (local, remote) option names on this client's link."""
        return option_names(self.writer.local_option), option_names(self.writer.remote_option)

    @property
    def term_type(self) -> str:
        """Return the terminal type the client reported through TTYPE.

        telnetlib3 returns ``None`` for the ``TERM`` extra info until TTYPE
        negotiation completes, and for good when the client never sends TTYPE.

        The value comes from the client, so it is sanitized: only letters,
        digits and ``._+-`` are kept, and the result is capped at 32 characters.

        Returns:
            The sanitized terminal type, or ``"-"`` when it is None, empty, or
            has no allowed characters.

        """
        term = self.writer.get_extra_info("TERM")
        if not term:
            return "-"
        return _TERM_DISALLOWED.sub("", str(term))[:_TERM_MAX_LENGTH] or "-"

    def send_to(self, data: object) -> None:
        """Send data to the client.

        This method sends a `NetworkDataLine` object to the client. If the client is
        not connected, it logs a debug message and returns. Otherwise, it adds the
        data to the send queue to be processed by the `client_write` coroutine.

        Args:
            data: The `NetworkDataLine` object to send.

        Returns:
            None

        Raises:
            None

        """
        if not self.connected:
            logger.debug(
                "send_to - %s %s is not connected. Cannot send",
                self.uuid,
                format_address(self.addr, self.port),
            )
            return
        loop = asyncio.get_event_loop()
        if not isinstance(data, NetworkDataLine):
            logger.error(
                "client: send_to - %s got a type that is not NetworkDataLine : %s",
                self.uuid,
                type(data),
                stack_info=True,
            )
        else:
            loop.call_soon_threadsafe(self.send_queue.put_nowait, data)

    async def setup_client(self) -> None:
        """Set up the client connection.

        This coroutine sets up the client connection by sending initial telnet commands
        and welcome messages. It sends an echo off command to prevent the client from
        locally echoing the password, and sends a welcome message prompting the user to
        enter their password.

        Returns:
            None

        Raises:
            None

        """
        logger.debug("setup_client - Sending echo on to %s", self.uuid)
        # We send an IAC+WILL+ECHO to the client so that
        #  it won't locally echo the password.
        # Sent through the writer so telnetlib3 records the option and does not
        # send a second WILL ECHO from its own deferred echo negotiation.
        self.data_logger.info("%-12s : %s", "setup_client", "IAC WILL ECHO")
        self.writer.iac(WILL, ECHO)

        await self.writer.drain()

        logger.debug("setup_client - Sending welcome message to %s", self.uuid)
        networkdata = NetworkData(
            [NetworkDataLine("Welcome to Bastproxy.", prelogin=True)],
            owner_id=f"client:{self.uuid}",
        )
        networkdata.append(NetworkDataLine("Please enter your password.", prelogin=True))
        SendDataDirectlyToClient(networkdata, clients=[self.uuid])()
        self.login_attempts += 1
        logger.debug("setup_client - welcome message sent to %s", self.uuid)

        await self.writer.drain()

    def process_data_from_not_logged_in_client(self, inp: str) -> None:
        """Process data from a client that is not logged in.

        This method processes the input data from a client that has not yet logged in.
        It checks the input with the password check shared with the web login. The default
        full password is accepted only from a loopback peer and the default view password
        never. It handles login attempts and sends appropriate responses to the client.

        Args:
            inp: The input data from the client.

        Returns:
            None

        Raises:
            None

        """
        # sourcery skip: extract-duplicate-method
        limiter = self.login_limiter
        bucket = client_bucket(self.addr)
        if limiter.locked(bucket):
            # the password is not checked, so a correct one gets the same answer
            self._refuse_login()
            return
        allowed = limiter.allow_check()
        if limiter.throttle_started():
            logger.warning("client_read - password checks are throttled after many failed logins")
        if not allowed:
            self._send_prelogin(THROTTLE_MESSAGE)
            return
        dpw = self.api("plugins.core.proxy:ssc.proxypw.get")()
        vpw = self.api("plugins.core.proxy:ssc.proxypwview.get")()
        loopback = is_loopback_address(self.addr)
        result = check_password(inp.strip(), dpw or "", vpw or "", allow_default_full=loopback)
        if result is not None:
            limiter.succeed(bucket)
        if result is False:
            self.data_logger.info("%-12s : %s", "client_login", "IAC WONT ECHO")
            self.writer.iac(WONT, ECHO)
            self._send_prelogin("You are now logged in.")
            self.api("plugins.core.clients:client.logged.in.set")(self.uuid)
            self._client_ready()
        elif result is True:
            self.data_logger.info("%-12s : %s", "client_login", "IAC WONT ECHO")
            self.writer.iac(WONT, ECHO)
            self._send_prelogin("You are now logged in as view only user.")
            self.api("plugins.core.clients:client.logged.in.set.view.only")(self.uuid)
            self._client_ready()
        else:
            self.login_attempts += 1
            if limiter.fail(bucket):
                logger.warning(
                    "client_read - %s %s locked out after too many failed logins (%d seconds).",
                    self.uuid,
                    format_address(self.addr, self.port),
                    int(limiter.lockout),
                )
                self._refuse_login()
                return
            logger.info(
                "client_read - %s %s wrong password (prompt %d)",
                self.uuid,
                format_address(self.addr, self.port),
                self.login_attempts,
            )
            self.login_failed = True
            if dpw == DEFAULT_PASSWORD and not loopback:
                command = self.api("plugins.core.commands:command.format")(
                    "plugins.core.proxy", "proxypw"
                )
                message = (
                    "This proxy has no password set. Set it with "
                    f"{command} from the machine the proxy runs on."
                )
            else:
                message = "Invalid password. Please try again."
            self._send_prelogin(message)

    def _send_prelogin(self, message: str) -> None:
        """Queue one line for a client that is not logged in."""
        networkdata = NetworkData(
            [NetworkDataLine(message, prelogin=True)],
            owner_id=f"client:{self.uuid}",
        )
        SendDataDirectlyToClient(networkdata, clients=[self.uuid])()

    def _refuse_login(self) -> None:
        """Queue the final message and mark the connection to close once it is written.

        ``connected`` stays True, so the writer still sends the message; ``client_read`` ends and
        queues the end marker behind it.
        """
        self._send_prelogin(LOCKOUT_MESSAGE)
        self.login_refused = True

    def process_data_from_view_only_client(self, inp: str) -> None:
        """Process data from a view-only client.

        This method processes the input data from a client that is logged in as a
        view-only user. It sends a message to the client indicating that commands
        cannot be entered in view-only mode.

        Args:
            inp: The input data from the client.

        Returns:
            None

        Raises:
            None

        """
        networkdata = NetworkData(
            [NetworkDataLine("As a view only user, you cannot enter commands")],
            owner_id=f"client:{self.uuid}",
        )
        SendDataDirectlyToClient(networkdata, clients=[self.uuid])()

    def _mud_echo_off(self) -> bool:
        """True while the MUD link has WILL ECHO in effect."""
        mud_connection = self.api("plugins.core.proxy:mud.connection.get")()
        return bool(mud_connection and mud_connection.echo_off)

    async def client_read(self) -> None:
        """Read data from the client.

        This coroutine reads data from the client connection in a loop until the
        connection is closed. It processes the received data based on the client's
        login state and handles view-only clients separately. The data is then
        processed and sent to the appropriate handler.

        A broken pipe or a connection reset by the client (any ``ConnectionError``)
        ends the loop with ``connected`` set to False instead of propagating.
        A ``UnicodeDecodeError`` (the stream ended in the middle of a multi-byte
        character) is treated as end of stream the same way.

        Returns:
            None

        Raises:
            None

        """
        logger.debug("client_read - Starting coroutine for %s", self.uuid)

        count = 0
        while self.connected:
            try:
                inp: str = await self.reader.readline()
                count += 1
            except ConnectionError:
                # BrokenPipeError and ConnectionResetError (a client RST) both end here.
                self.connected = False
                continue
            except UnicodeDecodeError:
                # telnetlib3 can still raise this when the stream ends in the
                # middle of a multi-byte character; treat it as end of stream.
                logger.warning("client_read - undecodable data at end of stream for %s", self.uuid)
                self.connected = False
                continue
            # until the client is logged in, log a placeholder instead of the line
            # and, once logged in, while the MUD has echo off
            echo_off = bool(self.state["logged in"]) and self._mud_echo_off()
            if not self.state["logged in"]:
                logged_inp = input_placeholder(inp)
            elif echo_off:
                logged_inp = echo_off_placeholder(inp)
            else:
                logged_inp = typed_line_for_log(self.api, inp)
            logger.debug("client_read - Raw received data in client_read : %s", logged_inp)
            logger.debug("client_read - inp type = %s", type(inp))
            self.data_logger.info("%-12s : %s", "client_read", logged_inp)

            if not inp:  # This is an EOF.  Hard disconnect.
                self.connected = False
                return

            self.lines_received += 1

            if not self.state["logged in"]:
                self.login_failed = False
                self.process_data_from_not_logged_in_client(inp)
                if self.login_refused:
                    # the end marker lands in the queue behind the final message
                    asyncio.get_running_loop().call_soon(self.send_queue.put_nowait, None)
                    return
                if self.login_failed:
                    # only this connection waits; the others keep running
                    await asyncio.sleep(self.login_fail_delay)
                continue

            if self.view_only:
                self.process_data_from_view_only_client(inp)
            else:
                WINDOW_SIZE.client_input(self)
                # this is where we start processing data
                data_line = NetworkDataLine(inp.rstrip("\r\n"), originated=Originated.CLIENT)
                data_line.mask_log = echo_off
                ProcessDataToMud(
                    NetworkData(data_line, owner_id=f"client:{self.uuid}"),
                    client_id=self.uuid,
                )()

            if count > self.max_lines_to_process:
                await asyncio.sleep(0)
                count = 0

        logger.debug("client_read - Ending coroutine for %s", self.uuid)

    async def client_write(self) -> None:
        """Write data to the client.

        This coroutine writes data from the send queue to the client connection in a
        loop until the connection is closed. It processes different types of messages,
        including regular messages, telnet commands, and prompts, and sends them to
        the client.

        Returns:
            None

        Raises:
            None

        """
        logger.debug("client_write - Starting coroutine for %s", self.uuid)

        count = 0
        while self.connected and not self.writer.connection_closed:
            queued = await self.send_queue.get()
            if queued is None:
                # the end marker: everything queued before it has been written
                self.connected = False
                break
            msg_obj: NetworkDataLine = queued
            if msg_obj.is_io:
                if msg_obj.line:
                    logger.debug(
                        "client_write - Writing message to client %s: %s",
                        self.uuid,
                        masked_output_placeholder(msg_obj.line)
                        if msg_obj.mask_log
                        else msg_obj.line,
                    )
                    logger.debug("client_write - type of msg_obj.msg = %s", type(msg_obj.line))
                    # each client gets its own copy: MXP kept or stripped (#61)
                    out = mxp.render_for_client(msg_obj, self.mxp_enabled)
                    self.writer.write(cast(str, out))
                    msg_obj.was_sent = True
                    self.lines_sent += 1
                    self.data_logger.info(
                        "%-12s : %s",
                        "client_write",
                        masked_output_placeholder(msg_obj.line) if msg_obj.mask_log else out,
                    )
                else:
                    logger.debug("client_write - No message to write to client.")
                # A client that agreed to EOR gets IAC EOR and never a GA. Others get
                # IAC GA, which send_ga sends only when the client has not agreed to
                # suppress go-ahead (SGA). send_eor returns the literal True/False.
                if msg_obj.is_prompt:
                    if self.writer.send_eor() is True:
                        self.data_logger.info("%-12s : %s", "client_write", telnet.end_of_record())
                    elif self.writer.send_ga():
                        self.data_logger.info("%-12s : %s", "client_write", telnet.go_ahead())
            elif msg_obj.is_command_telnet:
                logger.debug("client_write - type of msg_obj.msg = %s", type(msg_obj.line))
                logger.debug(
                    "client_write - Writing telnet option to client %s: %r", self.uuid, msg_obj.line
                )
                self.writer.send_iac(cast(bytes, msg_obj.line))
                msg_obj.was_sent = True
                self.data_logger.info("%-12s : %s", "client_write", msg_obj.line)

            count = count + 1
            if count == self.max_lines_to_process:
                await asyncio.sleep(0)
                count = 0

        logger.debug("client_write - Ending coroutine for %s", self.uuid)


async def _close_refused(connection: "ClientConnection", message: str) -> None:
    """Write a last line to a connection that is not registered and mark it closed."""
    connection.writer.write(f"{message}\r\n")
    with contextlib.suppress(AttributeError):
        await connection.writer.drain()
    connection.connected = False


async def register_client(connection: "ClientConnection") -> bool:
    """Register a new client connection.

    This coroutine registers a new client connection by checking if the client is
    banned or locked out by the login limiter, logging the registration process, and
    adding the client to the list of active clients.

    Args:
        connection: The `ClientConnection` instance to register.

    Returns:
        True if the client is successfully registered, False if it is banned or locked out.

    Raises:
        None

    """
    if connection.api("plugins.core.clients:client.is.banned")(connection.addr):
        logger.warning(
            "client_read - %s %s is banned. Closing connection.",
            connection.uuid,
            format_address(connection.addr, connection.port),
        )
        await _close_refused(connection, "You are banned from this proxy. Goodbye.")
        return False

    if connection.login_limiter.locked(client_bucket(connection.addr)):
        logger.warning(
            "register_client - %s %s is locked out after too many failed logins. Closing.",
            connection.uuid,
            format_address(connection.addr, connection.port),
        )
        await _close_refused(connection, LOCKOUT_MESSAGE)
        return False

    logger.debug("register_client - Registering client %s", connection.uuid)

    connection.api("plugins.core.clients:client.add")(connection)

    logger.debug("register_client - Registered client %s", connection.uuid)

    return True


async def unregister_client(connection: "ClientConnection") -> None:
    """Unregister a client connection.

    This coroutine unregisters a client connection by logging the unregistration
    process, marking the client as disconnected, and removing the client from the
    list of active clients.

    Args:
        connection: The `ClientConnection` instance to unregister.

    Returns:
        None

    Raises:
        None

    """
    logger.debug("unregister_client - Unregistering client %s", connection.uuid)

    if connection.connected:
        connection.connected = False
    connection.api("plugins.core.clients:client.remove")(connection)
    try:
        PROTOCOLS.client_gone(connection)
    except Exception:
        logger.exception("Could not clean up GMCP, MSDP and MSSP for client %s", connection.uuid)
    WINDOW_SIZE.client_gone(connection)

    logger.debug("unregister_client - Unregistered client %s", connection.uuid)


async def client_telnet_handler(reader: TelnetReaderUnicode, writer: TelnetWriterUnicode) -> None:
    """Handle new telnet client connections.

    This coroutine handles new telnet client connections by creating a
    `ClientConnection` instance, registering the client, setting up the client
    connection, and managing the read and write tasks. It ensures proper cleanup
    of tasks and client unregistration when the connection is closed.

    Args:
        reader: The TelnetReaderUnicode instance for reading data.
        writer: The TelnetWriterUnicode instance for writing data.

    Returns:
        None

    Raises:
        None

    """
    client_details: tuple[Any, ...] = writer.get_extra_info("peername")

    addr, port, *rest = client_details
    connection: ClientConnection = ClientConnection(addr, port, "telnet", reader, writer)
    logger.warning(
        "Connection established with %s : %s : %s : uuid - %s", addr, port, rest, connection.uuid
    )

    if await register_client(connection):
        tasks: list[asyncio.Task] = [
            TaskItem(connection.client_read(), name=f"{connection.uuid} telnet read").create(),
            TaskItem(connection.client_write(), name=f"{connection.uuid} telnet write").create(),
        ]

        if current_task := asyncio.current_task():
            current_task.set_name(f"{connection.uuid} telnet client handler")

        await connection.setup_client()

        # We want to .wait until the first task is completed. "Completed" could be an
        # actual finishing of execution or an exception. If either the reader or writer
        # "completes", we want to ensure we move beyond this point and clean up the
        # tasks associated with this client.
        _, pending = await asyncio.wait(tasks, return_when="FIRST_COMPLETED")

        if connection.login_refused:
            # the reader ended after queuing the final message; give the writer time to send it
            await asyncio.wait(tasks[1:], timeout=WRITER_FINISH_TIMEOUT)
            pending = {task for task in pending if not task.done()}

        # Once we reach this point one of our tasks (reader/writer) have completed or
        # failed. Remove client from the registration list and perform connection
        # specific cleanup.
        await unregister_client(connection)

        for task in pending:
            task.cancel()

    # drain and close the writer
    if not writer.is_closing():
        writer.write_eof()
        await writer.drain()
        writer.close()

    # close the reader
    reader.feed_eof()

    await asyncio.sleep(1)
