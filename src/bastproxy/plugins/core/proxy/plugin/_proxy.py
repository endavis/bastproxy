# Project: bastproxy
# Filename: plugins/core/proxy/_proxy.py
#
# File Description: a plugin to handle settings and information about the proxy
#
# By: Bast

# Standard Library
import asyncio
import datetime
import os
import platform
import signal
import sys
from pathlib import Path
from typing import Any

# 3rd Party
try:
    import psutil
except ImportError:
    print("Please install required libraries. psutil is missing.")
    print("From the root of the project: uv sync --all-extras")
    sys.exit(1)
try:
    import humanize
except ImportError:
    print("Please install required libraries. humanize is missing.")
    print("From the root of the project: uv sync --all-extras")
    sys.exit(1)

# Project
import logging

from bastproxy.libs import stalefiles
from bastproxy.libs.api import AddAPI
from bastproxy.libs.auth import DEFAULT_PASSWORD, DEFAULT_VIEW_PASSWORD
from bastproxy.libs.commandsplit import build_command_split_regex
from bastproxy.libs.context import get_output_client
from bastproxy.libs.logger import get_logger, log_to
from bastproxy.libs.net.address import format_address, protocol_label
from bastproxy.libs.net.mud import (
    MUD_CONNECT_EVENT,
    MUD_CONNECT_EVENT_SPEC,
    MUD_DISCONNECT_EVENT,
    MUD_DISCONNECT_EVENT_SPEC,
    MudConnection,
)
from bastproxy.libs.net.naws import WINDOW_SIZE, validate_window_size
from bastproxy.libs.net.publicip import (
    DEFAULT_PUBLIC_IP_URL,
    PublicIPError,
    fetch_public_ip,
    validate_public_ip_url,
)
from bastproxy.libs.plugins.loader import reloadable_plugin_module_names
from bastproxy.libs.records import (
    NetworkData,
    NetworkDataLine,
    SendDataDirectlyToClient,
    SendDataDirectlyToMud,
)
from bastproxy.libs.textwidth import display_width
from bastproxy.libs.validators import (
    int_range,
    single_punctuation,
    validate_ipv4_host,
    validate_ipv6_host,
    validate_port,
    validate_port_or_unset,
)
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook
from bastproxy.plugins.core.commands import AddArgument, AddCommand, AddParser, CommandResult
from bastproxy.plugins.core.events import RegisterToEvent

# The narrowest line length a client's own width can give (see ``line.length.get``).
MIN_LINE_LENGTH = 40


def is_connected_address(raddr: Any) -> bool:
    """Return True if a psutil connection's remote address is a populated address.

    psutil reports ``raddr`` as an ``(ip, port)`` named tuple for a connected
    socket and as an empty tuple otherwise. The named tuple type lives in a
    private psutil module whose location changes between releases, so check
    its shape instead of its type.

    Args:
        raddr: The ``raddr`` field of a psutil connection.

    Returns:
        True if ``raddr`` is a non-empty tuple with ``ip`` and ``port`` fields.

    """
    return (
        isinstance(raddr, tuple)
        and len(raddr) > 0
        and hasattr(raddr, "ip")
        and hasattr(raddr, "port")
    )


class ProxyPlugin(BasePlugin):
    """a plugin to show connection information."""

    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self) -> None:
        """Initialize the instance."""
        self.proxypw = None
        self.proxyvpw = None
        self.mudpw = None
        self.mud_connection: MudConnection | None = None
        # client uuid -> "Client - addr:port | Protocol:Port | Full|View" for each logged-in
        # client, kept so a disconnect can be announced after the client is gone (#934, #977)
        self.client_labels: dict[str, str] = {}
        # the last successful public IP lookup, (address, time), and the function that does
        # the blocking lookup, replaceable by tests (#990)
        self.public_ip: tuple[str, datetime.datetime] | None = None
        self.public_ip_fetch = fetch_public_ip
        self.public_ip_busy = False
        # why the last lookup failed, None after a success or before any lookup (#992)
        self.public_ip_error: str | None = None
        # the files the proxy loaded, to list the ones changed on disk (#1107)
        self.file_snapshot = stalefiles.SNAPSHOT
        self.client_index_path: Path | None = None
        self.attributes_to_save_on_reload = ["mud_connection"]

    @RegisterPluginHook("after_load")
    def _phook_initialize(self) -> None:
        """Initialize the plugin."""
        # this plugin reloads itself, so its own files are the new baseline (#1107)
        self._record_plugin_modules(self.plugin_id)
        restartproxymessage = "@RPlease restart the proxy for the changes to take effect.@w"

        # the connection raises this event but does not own an events plugin to add it to
        self.api("plugins.core.events:event.add")(
            MUD_CONNECT_EVENT_SPEC.name,
            MUD_CONNECT_EVENT_SPEC.created_by,
            description=MUD_CONNECT_EVENT_SPEC.description,
            arg_descriptions=MUD_CONNECT_EVENT_SPEC.arg_descriptions,
        )
        self.api("plugins.core.events:event.add")(
            MUD_DISCONNECT_EVENT_SPEC.name,
            MUD_DISCONNECT_EVENT_SPEC.created_by,
            description=MUD_DISCONNECT_EVENT_SPEC.description,
            arg_descriptions=MUD_DISCONNECT_EVENT_SPEC.arg_descriptions,
        )

        # Network Settings
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "listenport",
            9999,
            int,
            "the port for the proxy to listen on",
            aftersetmessage=restartproxymessage,
            validator=validate_port,
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "ipv4",
            True,
            bool,
            "add an IPv4 listener",
            aftersetmessage=restartproxymessage,
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "ipv4address",
            "localhost",
            str,
            "the IPv4 hostname to bind to",
            aftersetmessage=restartproxymessage,
            validator=validate_ipv4_host,
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "ipv6",
            False,
            bool,
            "add an IPv6 listener",
            aftersetmessage=restartproxymessage,
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "ipv6address",
            "ip6-localhost",
            str,
            "the IPv6 hostname to bind to",
            aftersetmessage=restartproxymessage,
            validator=validate_ipv6_host,
        )

        # Mud Settings
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id, "mudhost", "", str, "the hostname/ip of the mud"
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "mudport",
            0,
            int,
            "the port of the mud",
            validator=validate_port_or_unset,
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "mudlinewait",
            100,
            int,
            "ms to wait for the rest of a MUD line split across packets",
            validator=int_range(0, label="wait"),
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "mudwindowsize",
            "client",
            str,
            "window size sent to the mud: client (the most recently active client), "
            "off (80x25), or COLSxROWS",
            validator=validate_window_size,
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id, "username", "", str, "the mud username"
        )

        # Output and Command Settings
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "clientnotices",
            True,
            bool,
            "tell the other logged-in clients when a client logs in, disconnects, "
            "changes a setting, or connects or disconnects the mud",
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "publicipurl",
            DEFAULT_PUBLIC_IP_URL,
            str,
            "the service #bp.core.proxy.publicip asks for the proxy's public IP (it replies "
            "with the address as plain text and learns the proxy's IP); empty turns lookups off",
            validator=validate_public_ip_url,
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "linelen",
            80,
            int,
            "the maximum line length for internal output; a client that reported its "
            "window size over NAWS gets its own width, never under 40; "
            "does not affect data that comes from the mud or clients",
            validator=int_range(1, label="line length"),
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id, "preamble", "#BP", str, "the preamble for any proxy output"
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id, "preamblecolor", "@C", "color", "the preamble color"
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "preambleerrorcolor",
            "@R",
            "color",
            "the preamble color for an error line",
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "cmdseperator",
            "|",
            str,
            "the seperator for sending multiple commands",
            validator=single_punctuation(label="command separator"),
        )

        self.api("plugins.core.events:event.add")(
            f"ev_{self.plugin_id}_shutdown",
            self.plugin_id,
            description=["event when the proxy is shutting down"],
            arg_descriptions={"None": None},
        )

        ssc = self.api("plugins.core.ssc:baseclass.get")()
        self.proxypw = ssc(
            "proxypw",
            self.plugin_id,
            self.plugin_info.data_directory,
            desc="Proxy password",
            default=DEFAULT_PASSWORD,
        )
        self.proxyvpw = ssc(
            "proxypwview",
            self.plugin_id,
            self.plugin_info.data_directory,
            desc="Proxy View password",
            default=DEFAULT_VIEW_PASSWORD,
        )
        self.mudpw = ssc(
            "mudpw",
            self.plugin_id,
            self.plugin_info.data_directory,
            desc="Mud password",
        )

        WINDOW_SIZE.set_mode(
            self.api("plugins.core.settings:setting.get")(self.plugin_id, "mudwindowsize")
        )

    @AddAPI("mud.is.connected", description="check if the mud is connected")
    def _api_mud_is_connected(self) -> bool:
        """Check if the mud is connected."""
        return bool(self.mud_connection and self.mud_connection.connected)

    @AddAPI("mud.connection.get", description="get the mud connection")
    def _api_mud_connection_get(self) -> MudConnection | None:
        """Get the mud connection."""
        return self.mud_connection

    @AddAPI("preamble.get", description="get the preamble")
    def _api_preamble_get(self) -> str:
        """Get the preamble."""
        preamble: str = self.api("plugins.core.settings:setting.get")(self.plugin_id, "preamble")
        return preamble

    @AddAPI("line.length.get", description="get the line length for output to the current client")
    def _api_line_length_get(self) -> int:
        """Return the line length for internal output.

        The client running the command sets the width through its NAWS report, minus the
        preamble prefix, capped at ``linelen`` and floored at MIN_LINE_LENGTH. Without a single
        target client or a reported width, it is ``linelen``.
        """
        linelen: int = self.api("plugins.core.settings:setting.get")(self.plugin_id, "linelen")
        client_id = get_output_client()
        if not client_id:
            return linelen
        cols: int | None = self.api("plugins.core.clients:client.width.get")(client_id)
        if cols is None:
            return linelen
        preamble = self.api("plugins.core.proxy:preamble.get")()
        prefix_len = display_width(self.api("plugins.core.colors:colorcode.strip")(preamble)) + 2
        return min(linelen, max(MIN_LINE_LENGTH, cols - prefix_len))

    @AddAPI("preamble.color.get", description="get the preamble color")
    def _api_preamble_color_get(self, error: bool = False) -> str:
        """Get the preamble color."""
        color: str
        if error:
            color = self.api("plugins.core.settings:setting.get")(
                self.plugin_id, "preambleerrorcolor"
            )
            return color
        color = self.api("plugins.core.settings:setting.get")(self.plugin_id, "preamblecolor")
        return color

    @RegisterToEvent(event_name=MUD_DISCONNECT_EVENT)
    def _eventcb_mud_disconnected(self) -> None:
        """Mark the character inactive when the link to the mud closes."""
        if self.api("libs.api:character.is.active")():
            self.api("libs.api:character.active.set")(False)

    @RegisterToEvent(event_name=MUD_CONNECT_EVENT)
    def _eventcb_sendusernameandpw(self) -> None:
        """Send the username, then the password, when the proxy connects to the mud."""
        username = self.api("plugins.core.settings:setting.get")(self.plugin_id, "username")
        if username == "":
            return
        SendDataDirectlyToMud(NetworkData(username))()
        pasw = self.api(f"{self.plugin_id}:ssc.mudpw.get")()
        if pasw != "":
            line = NetworkDataLine(pasw)
            line.mask_log = True
            SendDataDirectlyToMud(NetworkData(line))()

    @AddParser(description="list proxy info")
    def _command_info(self) -> CommandResult:
        """Show info about the proxy."""
        template = "%-15s : %s"
        started = "Unknown"
        if self.api.proxy_start_time:
            started = self.api.proxy_start_time.strftime(self.api.time_format)

        uptime = self.api("plugins.core.utils:timedelta.to.string")(
            self.api.proxy_start_time, datetime.datetime.now(datetime.UTC)
        )

        tmsg = [
            *(
                *self.api("plugins.core.commands:output.header.format")("Proxy Info"),
                template % ("Started", started),
                template % ("Uptime", uptime),
                template % ("Public IP", self._public_ip_text()),
                template % ("Changed files", self._stale_files_text()),
                "",
                *self.api("plugins.core.commands:output.header.format")("Mud Info"),
            ),
        ]
        if self.mud_connection and self.mud_connection.connected:
            if self.mud_connection.connected_time:
                local_options, remote_options = self.mud_connection.telnet_options()
                tmsg.extend(
                    (
                        template
                        % (
                            "Connected",
                            self.mud_connection.connected_time.strftime(self.api.time_format),
                        ),
                        template
                        % (
                            "Uptime",
                            self.api("plugins.core.utils:timedelta.to.string")(
                                self.mud_connection.connected_time,
                                datetime.datetime.now(datetime.UTC),
                            ),
                        ),
                        template % ("Host", self.mud_connection.addr),
                        template % ("Port", self.mud_connection.port),
                        template % ("Local options", ", ".join(local_options) or "-"),
                        template % ("Remote options", ", ".join(remote_options) or "-"),
                    )
                )
        elif self.mud_connection and self.mud_connection.connecting:
            tmsg.append(template % ("Mud", "connecting"))
        else:
            tmsg.append(template % ("Mud", "disconnected"))

        tmsg.append("")

        tmsg.extend(self.api("plugins.core.clients:client.list.formatted")())
        return CommandResult(True, tmsg)

    def _public_ip_text(self) -> str:
        """Return the public IP state for the info line, never making a lookup (#990, #992)."""
        if self.public_ip is not None:
            address, looked_up = self.public_ip
            return f"{address} (looked up {looked_up.strftime(self.api.time_format)})"
        if not self.api("plugins.core.settings:setting.get")(self.plugin_id, "publicipurl"):
            return "disabled (publicipurl is empty)"
        if self.public_ip_busy or self.public_ip_error is None:
            return "looking up…"
        command = self.api("plugins.core.commands:command.format")(self.plugin_id, "publicip -r")
        return f"lookup failed: {self.public_ip_error} ({command} to retry)"

    @RegisterToEvent(event_name="ev_bastproxy_proxy_ready")
    def _eventcb_proxy_ready(self) -> None:
        """Record the loaded files, then start the public IP lookup if a service is set (#992)."""
        self.file_snapshot.record_modules()
        self._record_data_files()
        url = self.api("plugins.core.settings:setting.get")(self.plugin_id, "publicipurl")
        if not url or self.public_ip_busy:
            return
        self.public_ip_busy = True
        self.api("libs.asynch:task.add")(
            self._public_ip_task(url, None), f"{self.plugin_id}:publicip_startup"
        )

    @AddParser(description="show the proxy's public IP address, from the cache unless refreshed")
    @AddArgument(
        "-r",
        "--refresh",
        help="look the address up again instead of showing the cached one",
        action="store_true",
        default=False,
    )
    def _command_publicip(self) -> CommandResult:
        """Show the public IP, asking the outside service only when needed (#990).

        A command cannot wait, so a lookup runs as a task and tells the client that ran
        the command when it finishes.
        """
        args = self.api("plugins.core.commands:command.current.args.get")()
        if self.public_ip is not None and not args["refresh"]:
            return CommandResult(True, [self._public_ip_text()])
        url = self.api("plugins.core.settings:setting.get")(self.plugin_id, "publicipurl")
        if not url:
            return CommandResult(
                False, ["Public IP lookups are off: the publicipurl setting is empty"]
            )
        if self.public_ip_busy:
            return CommandResult(False, ["A public IP lookup is already running"])
        self.public_ip_busy = True
        client = get_output_client()
        self.api("libs.asynch:task.add")(
            self._public_ip_task(url, client), f"{self.plugin_id}:publicip"
        )
        return CommandResult(True, [f"Looking up the public IP at {url} ..."])

    async def _public_ip_task(self, url: str, client: str | None) -> None:
        """Do the lookup off the event loop, keep a good result, tell the client."""
        try:
            try:
                address = await asyncio.to_thread(self.public_ip_fetch, url)
            except PublicIPError as exc:
                self.public_ip_error = str(exc)
                get_logger(self.plugin_id).warning("Public IP lookup failed: %s", exc)
                text = f"Public IP lookup failed: {exc}"
            else:
                self.public_ip = (address, datetime.datetime.now(datetime.UTC))
                self.public_ip_error = None
                text = f"Public IP: {self._public_ip_text()}"
        finally:
            self.public_ip_busy = False
        if client is None or self.api.shutdown:
            return
        SendDataDirectlyToClient(
            NetworkData([text], owner_id=f"{self.plugin_id}:_public_ip_task"), clients=[client]
        )()

    @AddAPI(
        "file.stale.list",
        description="list the loaded files changed on disk, as restart, reload and client lists",
    )
    def _api_file_stale_list(self) -> dict[str, list[stalefiles.StaleFile]]:
        """Return the recorded files that differ on disk, grouped by what picks them up (#1107)."""
        self._sync_client_file()
        return self.file_snapshot.stale(self._reloadable_modules())

    def _reloadable_modules(self) -> dict[str, str]:
        """Map the module names a plugin reload re-imports to their plugin id."""
        result: dict[str, str] = {}
        for plugin_id in self.api("libs.plugins.loader:plugin.list.loaded")():
            instance = self.api("libs.plugins.loader:plugin.instance.get")(plugin_id)
            if instance is None or not instance.can_reload_f:
                continue
            info = self.api("libs.plugins.loader:plugin.info.get")(plugin_id)
            for name in reloadable_plugin_module_names(info.package_import_location):
                result[name] = plugin_id
        return result

    def _record_data_files(self) -> None:
        """Record the web schemas and the served web client page (#1107)."""
        schema_dir = stalefiles.PACKAGE_ROOT / "plugins" / "core" / "web" / "schema"
        for name in ("socket-v1.schema.json", "view-v1.schema.json"):
            self.file_snapshot.record_data_file(
                f"schema:{name}", schema_dir / name, stalefiles.GROUP_RESTART
            )
        self.client_index_path = None
        self._sync_client_file()

    def _sync_client_file(self) -> None:
        """Track the served web client's index.html, following a change of ``clientdir``."""
        clientdir = self.api("plugins.core.settings:setting.get")("plugins.core.web", "clientdir")
        path = Path(self.api.BASEHOMEPATH) / clientdir / "index.html" if clientdir else None
        if path == self.client_index_path:
            return
        self.client_index_path = path
        if path is None:
            self.file_snapshot.forget_data_file("client:index")
        else:
            self.file_snapshot.record_data_file("client:index", path, stalefiles.GROUP_CLIENT)

    def _stale_files_text(self) -> str:
        """Return the info line for files changed on disk since start (#1107)."""
        found = self.api(f"{self.plugin_id}:file.stale.list")()
        count = sum(len(files) for files in found.values())
        if not count:
            return "none"
        command = self.api("plugins.core.commands:command.format")(self.plugin_id, "stale")
        return f"{count} file(s) changed on disk since start (see {command})"

    @AddParser(description="list files changed on disk since the proxy loaded them")
    def _command_stale(self) -> CommandResult:
        """List the changed files, by what picks the change up (#1107)."""
        found = self.api(f"{self.plugin_id}:file.stale.list")()
        titles = {
            stalefiles.GROUP_RELOAD: "Picked up by reloading the plugin",
            stalefiles.GROUP_RESTART: "Need a proxy restart",
            stalefiles.GROUP_CLIENT: "Need a web client page refresh",
        }
        tmsg: list[str] = []
        for group, title in titles.items():
            files = found.get(group, [])
            if not files:
                continue
            tmsg.extend(self.api("plugins.core.commands:output.header.format")(title))
            for item in files:
                owner = f" [{item.plugin_id}]" if item.plugin_id else ""
                tmsg.append(f"{item.path} ({item.reason}){owner}")
            tmsg.append("")
        if not tmsg:
            return CommandResult(True, ["No files changed on disk since the proxy loaded them"])
        return CommandResult(True, tmsg[:-1])

    def _record_plugin_modules(self, plugin_id: str) -> None:
        """Record again the reloadable modules of a plugin that was just loaded."""
        info = self.api("libs.plugins.loader:plugin.info.get")(plugin_id)
        names = reloadable_plugin_module_names(info.package_import_location)
        self.file_snapshot.record_modules(names=names, replace=True)

    @RegisterToEvent(event_name="ev_plugin_loaded")
    def _eventcb_stale_plugin_loaded(self) -> None:
        """A plugin was loaded: its files are the new baseline."""
        record = self.api("plugins.core.events:event.current.record.get")()
        if record:
            self._record_plugin_modules(record["plugin_id"])

    @RegisterToEvent(event_name="ev_plugin_unloaded")
    def _eventcb_stale_plugin_unloaded(self) -> None:
        """A plugin was unloaded: stop tracking the modules the loader removes."""
        record = self.api("plugins.core.events:event.current.record.get")()
        if not record:
            return
        info = self.api("libs.plugins.loader:plugin.info.get")(record["plugin_id"])
        self.file_snapshot.forget_modules(
            reloadable_plugin_module_names(info.package_import_location)
        )

    def _mud_details(self) -> list[str]:
        """Return the block of details for the mud connection."""
        template = "%-29s : %s"
        tmsg: list[str] = list(self.api("plugins.core.commands:output.header.format")("Mud"))
        mud = self.mud_connection
        if mud and mud.connected:
            local_options, remote_options = mud.telnet_options()
            connected = (
                mud.connected_time.strftime(self.api.time_format)
                if mud.connected_time
                else "Unknown"
            )
            tmsg.extend(
                (
                    template % ("Host", mud.addr),
                    template % ("Port", mud.port),
                    template % ("Connected", connected),
                    template % ("Idle", mud.idle),
                    template % ("Lines sent", f"{mud.lines_sent:,}"),
                    template % ("Lines received", f"{mud.lines_received:,}"),
                    template % ("Bytes sent (uncompressed)", f"{mud.bytes_sent:,}"),
                    template % ("Bytes received (uncompressed)", f"{mud.bytes_received:,}"),
                    template % ("Local options", ", ".join(local_options) or "-"),
                    template % ("Remote options", ", ".join(remote_options) or "-"),
                )
            )
        elif mud and mud.connecting:
            tmsg.append(template % ("Mud", "connecting"))
        else:
            tmsg.append(template % ("Mud", "disconnected"))
        return tmsg

    @AddParser(description="show details about the mud connection and each client")
    def _command_details(self) -> CommandResult:
        """Show details about the mud connection and each client."""
        return CommandResult(
            True,
            [
                *self._mud_details(),
                "",
                *self.api("plugins.core.clients:client.list.details")(),
            ],
        )

    @AddParser(description="disconnect from the mud")
    def _command_disconnect(self) -> CommandResult:
        """Disconnect from the mud."""
        if self.mud_connection and self.mud_connection.connected:
            self.mud_connection.disconnect_from_mud()
            self.mud_connection = None
            self._notify_actor("disconnected the proxy from the mud")

            return CommandResult(True, ["Attempted to close the connection to the mud"])
        if self.mud_connection and self.mud_connection.connecting:
            # the connect task is still running and cannot be cancelled from here
            return CommandResult(
                True, ["The proxy is connecting to the mud, try again once it has finished"]
            )
        return CommandResult(True, ["The proxy is not connected to the mud"])

    @AddParser(description="connect to the mud")
    def _command_connect(self) -> CommandResult:
        """Connect to the mud."""
        if self.mud_connection and self.mud_connection.connected:
            return CommandResult(True, ["The proxy is currently connected to the mud"])
        if self.mud_connection and self.mud_connection.connecting:
            return CommandResult(True, ["The proxy is already connecting to the mud"])

        mudhost = self.api("plugins.core.settings:setting.get")(self.plugin_id, "mudhost")
        mudport = self.api("plugins.core.settings:setting.get")(self.plugin_id, "mudport")
        missing: list[str] = []
        if not mudhost:
            missing.extend(
                (
                    "Please set the mudhost.",
                    f"{self.api('plugins.core.commands:command.format')(self.plugin_id, 'set')}"
                    " mudhost 'host'",
                )
            )
        if not mudport:
            missing.extend(
                (
                    "Please set the mudport.",
                    f"{self.api('plugins.core.commands:command.format')(self.plugin_id, 'set')}"
                    " mudport 'port'",
                )
            )
        if missing:
            return CommandResult(
                False, ["Cannot connect to the mud, settings are missing", *missing]
            )

        self.mud_connection = MudConnection(mudhost, mudport)
        # set before the task is queued so a second command is refused too (#306)
        self.mud_connection.connecting = True

        self.api("libs.asynch:task.add")(self.mud_connection.connect_to_mud, "Mud Connect Task")
        self._notify_actor("is connecting the proxy to the mud")

        return CommandResult(True, ["Connecting to the mud"])

    @AddAPI("proxy.shutdown", description="shutdown the proxy")
    def _api_proxy_shutdown(self) -> None:
        """Shutdown the proxy."""
        self.api.__class__.shutdown = True
        log_to([self.plugin_id, "shutdown"], logging.INFO, "Proxy: shutdown started")
        SendDataDirectlyToClient(
            NetworkData(
                [NetworkDataLine("Shutting down proxy")],
                owner_id=f"{self.plugin_id}:_api_proxy_shutdown",
            )
        )()
        self.api("plugins.core.events:event.raise")(f"ev_{self.plugin_id}_shutdown")
        log_to([self.plugin_id, "shutdown"], logging.INFO, "Proxy: shutdown complete")

    @AddParser(description="shutdown the proxy")
    def _command_shutdown(self) -> CommandResult:
        """Shutdown the proxy."""
        signal.raise_signal(signal.SIGINT)
        return CommandResult(True)

    @AddCommand(format=False)
    @AddParser(description="restart the proxy")
    @AddArgument(
        "-s",
        "--seconds",
        type=int,
        default=10,
        help="# of seconds to wait before restart",
    )
    def _command_restart(self) -> CommandResult:
        """Restart the proxy."""
        args = self.api("plugins.core.commands:command.current.args.get")()
        if args["seconds"] < 1:
            return CommandResult(False, ["The restart delay must be at least 1 second"])
        self.api(f"{self.plugin_id}:proxy.restart")(args["seconds"])
        # the proxy.restart API already tells the clients, so no message here
        return CommandResult(True)

    @RegisterToEvent(event_name="ev_plugins.core.clients_client_logged_in")
    def _eventcb_client_logged_in(self) -> None:
        """Check for mud settings."""
        record = self.api("plugins.core.events:event.current.record.get")()
        if not record:
            return
        client_uuid = record.get("client_uuid")
        resuming = self.api("plugins.core.clients:client.get")(client_uuid)
        if getattr(resuming, "resuming", False) is True:
            return  # a client that resumed a dropped socket gets no setup block
        tmsg: list[str] = []
        divider = "@R------------------------------------------------@w"
        if self.mud_connection and self.mud_connection.connecting:
            tmsg.extend(
                (
                    divider,
                    f"{self.api(f'{self.plugin_id}:preamble.color.get')(error=True)}"
                    f"{self.api(f'{self.plugin_id}:preamble.get')()}: "
                    "@GThe proxy is connecting to the mud@w",
                )
            )
        elif not self.mud_connection or not self.mud_connection.connected:
            if not self.api("plugins.core.settings:setting.get")(self.plugin_id, "mudhost"):
                tmsg.extend(
                    (
                        divider,
                        "Please set the mudhost.",
                        f"{self.api('plugins.core.commands:command.format')(self.plugin_id, 'set')}"
                        " mudhost 'host'",
                    )
                )
            if self.api("plugins.core.settings:setting.get")(self.plugin_id, "mudport") == 0:
                tmsg.extend(
                    (
                        divider,
                        "Please set the mudport.",
                        f"{self.api('plugins.core.commands:command.format')(self.plugin_id, 'set')}"
                        " mudport 'port'",
                    )
                )
            tmsg.extend(
                (
                    divider,
                    "Connect to the mud with "
                    f"{
                        self.api('plugins.core.commands:command.format')(self.plugin_id, 'connect')
                    }",
                )
            )
        else:
            tmsg.extend(
                (
                    divider,
                    f"{self.api(f'{self.plugin_id}:preamble.color.get')(error=True)}"
                    f"{self.api(f'{self.plugin_id}:preamble.get')()}: "
                    "@GThe proxy is already connected to the mud@w",
                )
            )
        if self.api(f"{self.plugin_id}:ssc.proxypw.get")(quiet=True) == DEFAULT_PASSWORD:
            tmsg.extend(
                (
                    divider,
                    "The proxy password is still the default password.",
                    "It is accepted only from the machine the proxy runs on.",
                    "Please set the proxy password!",
                    f"{self.api('plugins.core.commands:command.format')(self.plugin_id, 'proxypw')}"
                    " 'This is a password'",
                )
            )
        if self.api(f"{self.plugin_id}:ssc.proxypwview.get")(quiet=True) == DEFAULT_VIEW_PASSWORD:
            tmsg.extend(
                (
                    divider,
                    "The proxy view password is still the default password.",
                    "The default view password is never accepted.",
                    "Please set the proxy view password!",
                    f"{
                        self.api('plugins.core.commands:command.format')(
                            self.plugin_id, 'proxypwview'
                        )
                    }"
                    " 'This is a view password'",
                )
            )
        if tmsg[-1] != divider:
            tmsg.append(divider)
        if tmsg[0] != divider:
            tmsg.insert(0, divider)

        if tmsg:
            new_message = NetworkData(tmsg, owner_id=f"{self.plugin_id}:_eventcb_client_logged_in")
            SendDataDirectlyToClient(new_message, clients=[client_uuid] if client_uuid else None)()

    def _client_label(self, client_uuid: str | None) -> str:
        """Return the opening words naming a client, or a generic name when it is unknown."""
        if client_uuid and client_uuid in self.client_labels:
            return self.client_labels[client_uuid]
        return "A client"

    def _actor_text(self, client_uuid: str | None, action: str) -> str:
        """Return a notice of an action: the client's prefix, ``|`` and the action."""
        if client_uuid and client_uuid in self.client_labels:
            return f"{self.client_labels[client_uuid]} | {action}"
        return f"A client {action}"

    def _notify_clients(self, text: str, actor: str | None = None) -> None:
        """Tell the logged-in full clients, except the actor, about a client action (#934)."""
        if self.api.shutdown:
            return
        if not self.api("plugins.core.settings:setting.get")(self.plugin_id, "clientnotices"):
            return
        # an empty client list means every client, so never send with no targets
        targets = [
            uuid
            for uuid in self.api("plugins.core.clients:client.list")(uuid_only=True)
            if uuid != actor
            and self.api("plugins.core.clients:client.is.logged.in")(uuid)
            and not self.api("plugins.core.clients:client.is.view.client")(uuid)
        ]
        if not targets:
            return
        SendDataDirectlyToClient(
            NetworkData([text], owner_id=f"{self.plugin_id}:_notify_clients"), clients=targets
        )()

    def _notify_actor(self, action: str) -> None:
        """Announce an action of the client running the current command, if there is one."""
        actor = get_output_client()
        if actor:
            self._notify_clients(self._actor_text(actor, action), actor)

    def _remember_and_announce_login(self, mode: str) -> None:
        """Remember a client's label and announce its login to the full clients."""
        record = self.api("plugins.core.events:event.current.record.get")()
        if not record:
            return
        client_uuid = record["client_uuid"]
        client = self.api("plugins.core.clients:client.get")(client_uuid)
        if client is None:
            return
        protocol = protocol_label(
            getattr(client, "conn_type", None), getattr(client, "listener_port", None)
        )
        label = f"Client - {format_address(client.addr, client.port)} | {protocol} | {mode}"
        self.client_labels[client_uuid] = label
        if getattr(client, "resuming", False) is True:
            return  # a resumed socket is not a new login for the other clients
        self._notify_clients(f"{label} | logged in", client_uuid)

    @RegisterToEvent(event_name="ev_plugins.core.clients_client_logged_in")
    def _eventcb_notice_client_logged_in(self) -> None:
        """Remember a full client's label and announce its login."""
        self._remember_and_announce_login("Full")

    @RegisterToEvent(event_name="ev_plugins.core.clients_client_logged_in_view_only")
    def _eventcb_notice_client_logged_in_view_only(self) -> None:
        """Remember a view client's label and announce its login to the full clients."""
        self._remember_and_announce_login("View")

    @RegisterToEvent(event_name="ev_plugins.core.clients_client_disconnected")
    def _eventcb_notice_client_disconnected(self) -> None:
        """Announce the disconnect or logout of a client that had logged in."""
        record = self.api("plugins.core.events:event.current.record.get")()
        if not record:
            return
        client_uuid = record["client_uuid"]
        label = self.client_labels.pop(client_uuid, None)
        if label is not None:
            event = "logged out" if record.get("logged_out") else "disconnected"
            self._notify_clients(f"{label} | {event}", client_uuid)

    @RegisterToEvent(event_name="ev_plugins.core.settings_setting_changed_by_user")
    def _eventcb_notice_setting_changed(self) -> None:
        """Announce a setting a client changed."""
        record = self.api("plugins.core.events:event.current.record.get")()
        if not record:
            return
        if (
            record["plugin"] == self.plugin_id
            and record["setting"] == "publicipurl"
            and record["new"]
        ):
            # the cached address came from the old service (#992)
            self.public_ip = None
            self.public_ip_error = None
        actor = record["client_uuid"]
        self._notify_clients(
            self._actor_text(
                actor,
                f"changed {record['plugin']} "
                f"{record['setting']} from {record['old']} to {record['new']}",
            ),
            actor,
        )

    @AddAPI("proxy.restart", description="restart the proxy")
    def _api_proxy_restart(self, restart_in: int | None = None) -> None:
        """Restart the proxy after a delay.

        Arguments:
            restart_in: seconds to wait, defaults to 10 when None.

        Raises:
            ValueError: if restart_in is less than 1, the timers plugin refuses it.
        """
        if restart_in is None:
            restart_in = 10
        if restart_in < 1:
            raise ValueError(f"The restart delay must be at least 1 second, got {restart_in}")
        listen_port = self.api("plugins.core.settings:setting.get")(self.plugin_id, "listenport")

        SendDataDirectlyToClient(
            NetworkData(
                [f"Restarting bastproxy on port: {listen_port} in {restart_in} seconds"],
                owner_id=f"{self.plugin_id}:_api_proxy_restart",
            )
        )()
        get_logger(self.plugin_id).warning(
            "Restarting bastproxy on port: %s in %s seconds", listen_port, restart_in
        )

        self.api("plugins.core.timers:timer.add")(
            "restart", self.timer_restart, restart_in, onetime=True
        )

    def timer_restart(self) -> None:
        """A function to restart the proxy after a timer."""
        self.api("plugins.core.pluginm:plugin.state.save.all")()

        self.api(f"{self.plugin_id}:proxy.shutdown")()

        self.api("libs.asynch:task.add")(self._restart_task, "Restart Task")

    async def _restart_task(self) -> None:
        """Wait without blocking the event loop, then re-exec the process (#643)."""
        await asyncio.sleep(5)

        os.execv(sys.executable, [Path(sys.executable).name, *sys.argv])

    @RegisterToEvent(event_name="ev_{plugin_id}_var_cmdseperator_modified")
    def _eventcb_command_seperator_change(self) -> None:
        """Update the command regex."""
        if event_record := self.api("plugins.core.events:event.current.record.get")():
            newsep = event_record["newvalue"]

            self.api.__class__.command_split_regex = build_command_split_regex(newsep)
            self.api.__class__.command_separator = newsep

    @RegisterToEvent(event_name="ev_{plugin_id}_var_mudwindowsize_modified")
    def _eventcb_mudwindowsize_change(self) -> None:
        """Apply a changed mudwindowsize setting (#308)."""
        if event_record := self.api("plugins.core.events:event.current.record.get")():
            WINDOW_SIZE.set_mode(event_record["newvalue"])

    @AddParser(description="output proxy resource usage")
    @AddArgument(
        "-ni",
        "--networkinterfaces",
        help="hide network interfaces from the output",
        action="store_false",
        default=True,
    )
    @AddArgument(
        "-of",
        "--openfiles",
        help="hide open files from the output",
        action="store_false",
        default=True,
    )
    @AddArgument(
        "-p",
        "--ports",
        help="hide network ports from the output",
        action="store_false",
        default=True,
    )
    def _command_resource(self) -> CommandResult:
        """Output proxy resource usage."""
        args = self.api("plugins.core.commands:command.current.args.get")()

        cpu_percent = psutil.cpu_percent()
        virtual_memory = psutil.virtual_memory()
        cpu_count = psutil.cpu_count()
        load_average = psutil.getloadavg()
        net_if_addrs = psutil.net_if_addrs()
        column_width = 19
        process = psutil.Process(os.getpid())
        mem_info = process.memory_info()
        net_connections = process.net_connections(kind="inet")
        open_files = process.open_files()

        uname = platform.uname()

        msg = [
            *self.api("plugins.core.commands:output.header.format")("OS Info"),
            f"{'OS':<{column_width}} : {uname.system}",
            f"{'Hostname':<{column_width}} : {uname.node}",
            f"{'Platform':<{column_width}} : {platform.platform()}",
            *self.api("plugins.core.commands:output.header.format")("Python Info"),
            f"{'Python Version':<{column_width}} : {platform.python_version()}",
            f"{'Python Path':<{column_width}} :",
            *[f"     {i}" for i in sys.path],
            *self.api("plugins.core.commands:output.header.format")("CPU Info"),
            f"{'CPU Percent':<{column_width}} : {cpu_percent}",
            f"{'CPU Count':<{column_width}} : {cpu_count}",
            *self.api("plugins.core.commands:output.header.format")("Load Info"),
            f"{'1 Minute':<{column_width}} : {load_average[0]}",
            f"{'5 Minute':<{column_width}} : {load_average[1]}",
            f"{'15 Minute':<{column_width}} : {load_average[2]}",
            *self.api("plugins.core.commands:output.header.format")("Memory Info"),
            f"{'Total':<{column_width}} : "
            f"{humanize.naturalsize(virtual_memory.total, binary=True)}",
            f"{'Available':<{column_width}} : "
            f"{humanize.naturalsize(virtual_memory.available, binary=True)}",
            f"{'Used':<{column_width}} : {humanize.naturalsize(virtual_memory.used, binary=True)}",
            f"{'Used Percent':<{column_width}} : {virtual_memory.percent}%",
            *self.api("plugins.core.commands:output.header.format")("Process Info"),
            f"{'CPU Percentage':<{column_width}} : {process.cpu_percent()}",
            f"{'Memory Percentage':<{column_width}} : {process.memory_percent():.2}%",
            f"{'Memory RSS':<{column_width}} : {humanize.naturalsize(mem_info.rss, binary=True)}",
            f"{'Memory VMS':<{column_width}} : {humanize.naturalsize(mem_info.vms, binary=True)}",
            *self.api("plugins.core.commands:output.header.format")("Network Info"),
        ]

        if args["networkinterfaces"]:
            nic_addresses: list[dict[str, Any]] = []
            for nic in net_if_addrs:
                nic_addresses.extend(
                    {"nic": nic, "address": addr.address, "type": addr.family.name}
                    for addr in net_if_addrs[nic]
                )

            nic_addresses_columns = [
                {"name": "NIC", "key": "nic", "width": 10},
                {"name": "Address", "key": "address", "width": 40},
                {"name": "Type", "key": "type", "width": 10},
            ]

            msg.extend(
                [
                    *self.api("plugins.core.utils:table.format")(
                        "Network Addresses", nic_addresses, nic_addresses_columns
                    ),
                ]
            )

        if args["ports"]:
            connected_port_columns = [
                {"name": "Local Address", "key": "local_address", "width": 20},
                {"name": "Local Port", "key": "local_port", "width": 11},
                {"name": "Remote Address", "key": "remote_address", "width": 20},
                {"name": "Remote Port", "key": "remote_port", "width": 12},
                {"name": "Status", "key": "status", "width": 7},
            ]
            listening_port_columns = [
                {"name": "Local Address", "key": "local_address", "width": 20},
                {"name": "Local Port", "key": "local_port", "width": 11},
                {"name": "Status", "key": "status", "width": 7},
            ]

            listening_ports_dicts = []
            connected_ports_dicts = []
            for conn in net_connections:
                if conn.status == "LISTEN":
                    listening_ports_dicts.append(
                        {
                            "local_address": conn.laddr.ip,
                            "local_port": conn.laddr.port,
                            "status": conn.status,
                        }
                    )
                elif is_connected_address(conn.raddr):
                    connected_ports_dicts.append(
                        {
                            "local_address": conn.laddr.ip,
                            "local_port": conn.laddr.port,
                            "remote_address": conn.raddr.ip,
                            "remote_port": conn.raddr.port,
                            "status": conn.status,
                        }
                    )

            msg.extend(
                [
                    "",
                    *self.api("plugins.core.utils:table.format")(
                        "Listening Ports", listening_ports_dicts, listening_port_columns
                    ),
                    "",
                    *self.api("plugins.core.utils:table.format")(
                        "Connected Ports", connected_ports_dicts, connected_port_columns
                    ),
                ]
            )

        if args["openfiles"]:
            open_files_columns = [
                {"name": "File", "key": "path", "width": 60},
                {"name": "Mode", "key": "mode", "width": 5},
            ]

            # psutil gives open files a mode only on Linux
            open_files_dicts = [
                {"path": file.path, "mode": getattr(file, "mode", "n/a")} for file in open_files
            ]

            msg.extend(
                [
                    "",
                    *self.api("plugins.core.utils:table.format")(
                        "Open Files", open_files_dicts, open_files_columns
                    ),
                ]
            )

        return CommandResult(True, msg)
