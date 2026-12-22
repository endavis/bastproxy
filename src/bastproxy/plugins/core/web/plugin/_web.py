# Project: bastproxy
# Filename: plugins/core/web/plugin/_web.py
#
# File Description: a plugin that serves web pages for plugins
#
# By: Bast
"""The web plugin: a GET-only HTTP server that plugins publish pages through."""

# Standard Library
import asyncio
import logging
import ssl
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from bastproxy.libs.api import AddAPI
from bastproxy.libs.auth import LOGIN_LIMITER
from bastproxy.libs.logger import log_to
from bastproxy.libs.packageversion import proxy_version
from bastproxy.libs.validators import int_range
from bastproxy.libs.webview import window_action_problem

# 3rd Party
# Project
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook
from bastproxy.plugins.core.commands import (
    AddCommand,
    AddParser,
    CommandResult,
    MaskedCommandResult,
)
from bastproxy.plugins.core.events import RegisterToEvent
from bastproxy.plugins.core.web.libs._auth import FormTokens
from bastproxy.plugins.core.web.libs._call import Calls
from bastproxy.plugins.core.web.libs._ping import Pings
from bastproxy.plugins.core.web.libs._proxyclient import (
    OutputBuffer,
    SocketClients,
    link_prefix,
)
from bastproxy.plugins.core.web.libs._render import render_page
from bastproxy.plugins.core.web.libs._request import Requests, RequestTable
from bastproxy.plugins.core.web.libs._server import WebApp, WebServer
from bastproxy.plugins.core.web.libs._store import (
    LoginTokens,
    PageStore,
    ProviderListeners,
    RouteTable,
    SessionStore,
)
from bastproxy.plugins.core.web.libs._subscribe import Subscriptions, TopicAnnouncer
from bastproxy.plugins.core.web.libs._tabselect import TabSelections
from bastproxy.plugins.core.web.libs._tls import (
    CertManager,
    all_loopback,
    cert_details,
    parse_bind_addresses,
    validate_bind_address,
)
from bastproxy.plugins.core.web.libs._window import broadcast, window_action_message
from bastproxy.plugins.core.web.libs._ws import CLOSE_SESSION_ENDED, SocketConnection


def _login_reply(plugin: Any, *, view_only: bool) -> tuple[bool, list[str]]:
    """The reply of a login command: a one-time link, full or view-only."""
    if not plugin._setting("enabled"):
        return True, ["the web server is not enabled (set enabled true)"]
    escape = plugin.api("plugins.core.colors:colorcode.escape")
    token = plugin.logins.issue(view_only=view_only)
    kind = "view-only login" if view_only else "login"
    log_to([plugin.plugin_id], logging.DEBUG, "%s token %s issued", kind, token[:6])
    label = "View-only login link" if view_only else "Login link"
    return True, [f"{label}: {escape(f'{plugin._base_url()}/login/{token}')}"]


# raised when a web client reports the tab the user selected in a view (#1066)
TAB_SELECTED_EVENT = "ev_plugins.core.web_tab_selected"


class WebPlugin(BasePlugin):
    """a plugin that serves web pages for plugins."""

    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self) -> None:
        """Initialize the instance."""
        self.pages = PageStore()
        self.routes = RouteTable()
        self.provider_listeners = ProviderListeners()
        self.logins = LoginTokens()
        self.sessions = SessionStore()
        self.login_limiter = LOGIN_LIMITER
        self.login_forms = FormTokens()
        self.server = WebServer()
        # a lazy lookup: self.routes is replaced when the plugin reloads
        self.subscriptions = Subscriptions(
            self.server.sockets,
            lambda: self.routes,
            self.provider_listeners,
            prefix=lambda: link_prefix(self.api),
        )
        # lazy lookups: self.routes is replaced when the plugin reloads
        self.topic_announcer = TopicAnnouncer(
            self.server.sockets,
            lambda: self.routes,
            lambda: self.api("libs.plugins.loader:package.version.list")(),
        )
        self.output_buffer = OutputBuffer()
        # a lazy lookup: self.output_buffer is replaced when the plugin reloads
        self.socket_clients = SocketClients(self.server.sockets, lambda: self.output_buffer)
        self.command_calls = Calls(
            self.server.sockets,
            lambda command, arguments: self._run_call(command, arguments),
            lambda text: self._spans(text),
        )
        self.requests = RequestTable()
        # a lazy lookup: self.requests is replaced when the plugin reloads
        self.socket_requests = Requests(self.server.sockets, lambda: self.requests)
        self.socket_pings = Pings(self.server.sockets)
        # lazy lookups: self.routes and self.subscriptions are replaced when the plugin reloads
        self.tab_selections = TabSelections(
            self.server.sockets,
            lambda: self.routes,
            lambda: self.subscriptions,
            lambda owner, name, topic, tab, connection: self._raise_tab_selected(
                owner, name, topic, tab, connection
            ),
        )
        self.cert: CertManager | None = None
        self._generation = 0
        self._restart_sequence = 0
        self._lock = asyncio.Lock()
        self.attributes_to_save_on_reload = [
            "pages",
            "routes",
            "sessions",
            "logins",
            "login_limiter",
            "login_forms",
            "output_buffer",
            "requests",
        ]

    @RegisterPluginHook("after_load")
    def _phook_initialize(self) -> None:
        """Add the settings."""
        add = self.api("plugins.core.settings:setting.add")
        add(self.plugin_id, "enabled", False, bool, "run the web server")
        add(
            self.plugin_id,
            "port",
            9998,
            int,
            "the port the web server listens on",
            validator=int_range(1, 65535, label="port"),
        )
        add(
            self.plugin_id,
            "bindaddress",
            "127.0.0.1",
            str,
            "the addresses to listen on, an IP address or localhost, comma-separated for "
            "several (0.0.0.0,::); anything but loopback addresses needs a certificate",
            validator=validate_bind_address,
        )
        add(
            self.plugin_id,
            "certfile",
            "",
            str,
            "the certificate file (PEM) that turns TLS on; relative to BASTPROXY_HOME",
        )
        add(
            self.plugin_id,
            "keyfile",
            "",
            str,
            "the private key file (PEM) for the certificate; relative to BASTPROXY_HOME",
        )
        add(
            self.plugin_id,
            "publicurl",
            "",
            str,
            "the base url used in links, for example https://bastproxy.example.net:9998",
        )
        add(
            self.plugin_id,
            "sessionhours",
            12,
            int,
            "how many hours a login session lasts",
            validator=int_range(1, 720, label="hours"),
        )
        add(
            self.plugin_id,
            "persistsessions",
            True,
            bool,
            "keep login sessions across a restart (hashes in a file in the plugin data directory)",
        )
        add(
            self.plugin_id,
            "clientdir",
            "",
            str,
            "the directory of the built web client, served at /webclient/; "
            "relative to BASTPROXY_HOME, empty is off",
        )
        add(
            self.plugin_id,
            "replaylines",
            5000,
            int,
            "how many recent MUD output lines a web client gets when it connects, 0 is off",
            validator=int_range(0, 20000, label="lines"),
        )

    @RegisterPluginHook("after_load")
    def _phook_add_tab_selected_event(self) -> None:
        """Describe the event raised when a client selects a tab of a view."""
        self.api("plugins.core.events:event.add")(
            TAB_SELECTED_EVENT,
            self.plugin_id,
            description=["a web client reported the tab the user selected in a view"],
            arg_descriptions={
                "owner": "the plugin id of the view's provider",
                "name": "the provider name of the view",
                "topic": "the topic of the view",
                "tab": "the id of the selected tab",
                "client_id": "the id of the client that reported it, or None",
                "connection": "the id of the socket that reported it",
                "view_only": "True when the session is view-only",
            },
        )

    def _raise_tab_selected(
        self, owner: str, name: str, topic: str, tab: str, connection: SocketConnection
    ) -> None:
        """Raise the tab selected event for a checked report."""
        self.api("plugins.core.events:event.raise")(
            TAB_SELECTED_EVENT,
            event_args={
                "owner": owner,
                "name": name,
                "topic": topic,
                "tab": tab,
                "client_id": connection.client_id,
                "connection": connection.id,
                "view_only": connection.view_only,
            },
        )

    def _apply_replay_lines(self) -> None:
        """Resize the replay buffer from the setting."""
        self.output_buffer.resize(int(str(self._setting("replaylines"))))

    @RegisterPluginHook("after_load", priority=76)
    def _phook_replay_size(self) -> None:
        """Size the replay buffer once the settings are initialised."""
        self._apply_replay_lines()

    @RegisterToEvent(event_name="ev_{plugin_id}_var_replaylines_modified")
    def _eventcb_replaylines_modified(self) -> None:
        """The replay size changed."""
        self._apply_replay_lines()

    def _client_plugins_to_load(self, skip: Collection[str] = ()) -> list[str]:
        """The bundled ``plugins.web`` plugins that are not loaded and not in ``skip``."""
        ids: list[str] = []
        for plugin_id in self.api("libs.plugins.loader:plugin.list")():
            info = self.api("libs.plugins.loader:plugin.info.get")(plugin_id)
            if info.package != "plugins.web" or info.is_dev:
                continue
            if plugin_id in skip or self.api("libs.plugins.loader:plugin.is.loaded")(plugin_id):
                continue
            ids.append(plugin_id)
        return sorted(ids)

    def _load_client_plugins(self, skip: Collection[str] = ()) -> None:
        """Load the ``plugins.web`` plugins while a web client directory is set."""
        if not str(self._setting("clientdir")):
            return
        ids = self._client_plugins_to_load(skip)
        log_to([self.plugin_id], logging.INFO, "loading the web client plugins: %s", ids)
        if ids:
            self.api("libs.plugins.loader:plugin.load")(ids, exit_on_error=False)

    @RegisterToEvent(event_name="ev_plugins.core.events_all_events_registered", priority=0)
    def _eventcb_load_client_plugins_on_startup(self) -> None:
        """Load the ``plugins.web`` plugins at startup, before the plugin manager's pass."""
        to_load = self.api("plugins.core.settings:setting.get")(
            "plugins.core.pluginm", "pluginstoload"
        )
        self._load_client_plugins(skip=to_load)

    @RegisterToEvent(event_name="ev_{plugin_id}_var_clientdir_modified")
    def _eventcb_clientdir_modified(self) -> None:
        """Load the ``plugins.web`` plugins when a web client directory is first set."""
        if self.api.startup:
            return
        record = self.api("plugins.core.events:event.current.record.get")()
        if not record or record.get("oldvalue") != "" or not str(record.get("newvalue", "")):
            return
        self._load_client_plugins()

    @RegisterToEvent(event_name="ev_to_client_data_read")
    def _eventcb_buffer_output(self) -> None:
        """Keep a line of MUD output that was sent to the clients, to replay to a new client."""
        if not self._setting("enabled"):
            return
        if not (event_record := self.api("plugins.core.events:event.current.record.get")()):
            return
        self.output_buffer.add_line(self.api, event_record["line"])

    def _sessions_file(self) -> Path:
        """The file that holds the persisted sessions."""
        return Path(self.plugin_info.data_directory) / "sessions.json"

    def _apply_session_persistence(self) -> None:
        """Turn the session file on or off from the setting."""
        self.sessions.set_persistence(
            self._sessions_file(), enabled=bool(self._setting("persistsessions"))
        )

    @RegisterPluginHook("after_load", priority=75)
    def _phook_session_persistence(self) -> None:
        """Apply the persistence setting once the settings are initialised."""
        self._apply_session_persistence()

    @RegisterToEvent(event_name="ev_{plugin_id}_var_persistsessions_modified")
    def _eventcb_persistsessions_modified(self) -> None:
        """The persistence setting changed."""
        self._apply_session_persistence()

    @RegisterPluginHook("after_load", priority=80)
    def _phook_start(self) -> None:
        """Start the server once the settings are initialised."""
        self._schedule_restart()

    def _run_call(self, command: str, arguments: str) -> dict[str, Any]:
        """Run a command for a client socket call."""
        reply: dict[str, Any] = self.api("plugins.core.commands:command.run.structured")(
            command, arguments
        )
        return reply

    def _spans(self, text: str) -> list[dict[str, Any]]:
        """Split colour coded text into spans for a client socket."""
        spans: list[dict[str, Any]] = self.api("plugins.core.colors:colorcode.to.spans")(text)
        return spans

    @RegisterPluginHook("after_load", priority=85)
    def _phook_sync_provider_events(self) -> None:
        """Follow the events of the providers a reload carried over."""
        self._sync_provider_events(set())

    @RegisterPluginHook("uninitialize", priority=10)
    def _phook_close_server(self) -> None:
        """Stop the listener before the base hook raises the unloaded events."""
        self._generation += 1
        self.subscriptions.close()
        self.topic_announcer.close()
        self.command_calls.close()
        self.tab_selections.close()
        self.server.close()
        self.api("libs.asynch:task.add")(self.server.wait_closed(), f"{self.plugin_id}:close")

    @RegisterPluginHook("uninitialize", priority=12)
    def _phook_close_requests(self) -> None:
        """Drop the handler of the request message."""
        self.socket_requests.close()

    @RegisterPluginHook("uninitialize", priority=13)
    def _phook_close_pings(self) -> None:
        """Drop the handler of the ping message."""
        self.socket_pings.close()

    @RegisterPluginHook("uninitialize", priority=11)
    def _phook_close_socket_clients(self) -> None:
        """Drop the socket clients and their handlers."""
        self.socket_clients.close()

    @RegisterToEvent(event_name="ev_{plugin_id}_var_enabled_modified")
    @RegisterToEvent(event_name="ev_{plugin_id}_var_port_modified")
    @RegisterToEvent(event_name="ev_{plugin_id}_var_bindaddress_modified")
    @RegisterToEvent(event_name="ev_{plugin_id}_var_certfile_modified")
    @RegisterToEvent(event_name="ev_{plugin_id}_var_keyfile_modified")
    def _eventcb_restart_setting_modified(self) -> None:
        """A setting the listener depends on changed."""
        self._schedule_restart()

    def _setting(self, name: str) -> object:
        return self.api("plugins.core.settings:setting.get")(self.plugin_id, name)

    def _schedule_restart(self) -> None:
        """Queue a restart; the queued task gets a fresh context, not this caller's.

        Each request takes the next sequence number, so a queued restart that a
        newer one has overtaken returns without touching the listener.
        """
        self._restart_sequence += 1
        self.api("libs.asynch:task.add")(
            self._restart(self._generation, self._restart_sequence),
            f"{self.plugin_id}:restart",
        )

    def _build_app(self) -> WebApp:
        """The request dispatcher, wired to this plugin's stores and settings."""
        return WebApp(
            self.pages,
            routes=self.routes,
            logins=self.logins,
            sessions=self.sessions,
            to_html=self.api("plugins.core.colors:colorcode.to.html"),
            login_command=lambda: self.api("plugins.core.commands:command.format")(
                self.plugin_id, "login"
            ),
            secure_cookie=self._secure_cookie,
            session_seconds=lambda: int(str(self._setting("sessionhours"))) * 3600,
            client_dir=self._client_dir,
            allowed_origins=lambda: [self._base_url()],
            proxy_version=proxy_version(),
            packages=self.api("libs.plugins.loader:package.version.list"),
            passwords=self._login_passwords,
            password_command=lambda: self.api("plugins.core.commands:command.format")(
                "plugins.core.proxy", "proxypw"
            ),
            limiter=self.login_limiter,
            forms=self.login_forms,
        )

    def _login_passwords(self) -> tuple[str, str]:
        """The proxy and view passwords, read through the proxy plugin's API."""
        proxy = "plugins.core.proxy"
        full = self.api(f"{proxy}:ssc.proxypw.get")(quiet=True)
        view = self.api(f"{proxy}:ssc.proxypwview.get")(quiet=True)
        return str(full), str(view)

    def _client_dir(self) -> Path | None:
        """The web client directory, or None when the setting is empty."""
        if not str(self._setting("clientdir")):
            return None
        return self._path("clientdir")

    def _secure_cookie(self) -> bool:
        """The session cookie is Secure with TLS, or when the public url is https."""
        return self.server.tls or str(self._setting("publicurl")).startswith("https://")

    def _path(self, name: str) -> Path:
        """A path setting, relative to BASTPROXY_HOME unless absolute."""
        return Path(self.api.BASEHOMEPATH) / str(self._setting(name))

    async def _restart(self, generation: int, sequence: int | None = None) -> None:
        """Close the listener and start it again from the settings.

        A ``sequence`` older than the latest request is skipped: the newer
        restart reads the same settings and does the work once.
        """
        async with self._lock:
            if sequence is not None and sequence != self._restart_sequence:
                return
            self.server.close()
            self.cert = None
            await self.server.wait_closed()
            if generation != self._generation or not self._setting("enabled"):
                return
            hosts = parse_bind_addresses(str(self._setting("bindaddress")))
            port = int(str(self._setting("port")))
            has_cert = bool(self._setting("certfile"))
            has_key = bool(self._setting("keyfile"))
            if has_cert != has_key:
                log_to(
                    [self.plugin_id],
                    logging.ERROR,
                    "web server not started: certfile and keyfile must both be set",
                )
                return
            if not has_cert and not all_loopback(hosts):
                log_to(
                    [self.plugin_id],
                    logging.ERROR,
                    "web server not started: bindaddress %s is not all loopback addresses, "
                    "so certfile and keyfile must be set (plain http is only allowed on loopback)",
                    ", ".join(hosts),
                )
                return
            cert: CertManager | None = None
            if has_cert:
                cert = CertManager(self._path("certfile"), self._path("keyfile"))
                try:
                    cert.load()
                except (OSError, ssl.SSLError) as exc:
                    log_to(
                        [self.plugin_id],
                        logging.ERROR,
                        "web server not started: cannot load the certificate: %s",
                        exc,
                    )
                    return
            try:
                await self.server.start(hosts, port, self._build_app(), cert)
            except OSError as exc:
                log_to(
                    [self.plugin_id],
                    logging.ERROR,
                    "web server not started: cannot listen on %s port %s: %s",
                    ", ".join(hosts),
                    port,
                    exc,
                )
                return
            if generation != self._generation:
                # the plugin unloaded while the server was starting
                self.server.close()
                return
            self.cert = cert
            log_to(
                [self.plugin_id],
                logging.INFO,
                "web server listening on %s (%s)",
                self.server.address,
                "TLS" if self.server.tls else "plain http",
            )

    def _base_url(self) -> str:
        """The base url for links: ``publicurl`` or the address the server listens on."""
        public = str(self._setting("publicurl")).rstrip("/")
        if public:
            return self._with_served_port(public)
        host = parse_bind_addresses(str(self._setting("bindaddress")))[0]
        if ":" in host:
            host = f"[{host}]"
        scheme = "https" if self.server.tls else "http"
        return f"{scheme}://{host}:{self._setting('port')}"

    def _with_served_port(self, public: str) -> str:
        """Add the TLS port to a ``publicurl`` that names none; else return it as written."""
        if not self.server.tls or not self.server.port:
            return public
        parts = urlsplit(public)
        try:
            explicit = parts.port
        except ValueError:
            return public
        if explicit is not None or not parts.hostname:
            return public
        default = 443 if parts.scheme == "https" else 80
        if self.server.port == default:
            return public
        authority = parts.netloc
        marker = "://"
        start = public.index(marker) + len(marker)
        return f"{public[:start]}{authority}:{self.server.port}{parts.path}"

    @AddAPI("web.page.add", description="publish a page and get its link")
    def _api_web_page_add(self, owner: str, title: str, lines: list[str] | str) -> str:
        """Store one page that expires and return its link.

        @Yowner@w   = the plugin id publishing the page
        @Ytitle@w   = the page title
        @Ylines@w   = the text, with @@ colour codes; it is escaped and converted to html

        The link is the credential. This returns an empty string when the web server is
        not enabled.
        """
        if not self._setting("enabled"):
            return ""
        to_html = self.api("plugins.core.colors:colorcode.to.html")
        document = render_page(title, lines, to_html)
        token = self.pages.add(owner, title, document.encode("utf-8"))
        log_to([self.plugin_id], logging.DEBUG, "page %s added by %s", token[:6], owner)
        return f"{self._base_url()}/p/{token}"

    @AddAPI("web.route.add", description="serve a page under the plugin's own path")
    def _api_web_route_add(
        self,
        owner: str,
        subpath: str,
        handler: Callable[..., Any],
        title: str,
        columns: list[dict[str, str]] | None = None,
        *,
        listed: bool = True,
    ) -> str | None:
        """Serve a page at ``/<plugin path>/<subpath>`` for a logged in browser.

        @Yowner@w     = the plugin id; it must be the calling plugin
        @Ysubpath@w   = lower case letters, digits, _ and -, separated by /; "" for the prefix
        @Yhandler@w   = a sync or async function taking a Request, returning a dict
        @Ytitle@w     = the title shown in the index
        @Ycolumns@w   = for a table route, a list of dicts with name, label and type
                        (text, int or float) and an optional long (the full
                        name); the handler then gets ``request.table`` and
                        returns a ``table`` dict
        @Ylisted@w    = False keeps the route out of the index at /; it is still served

        The path comes from the plugin id: plugins.aardwolf.mapper is served at
        /aardwolf/mapper/<subpath>. Returns the path, or None (and logs an error) when the
        route is refused.
        """
        return self._refuse(
            "route",
            subpath,
            owner,
            lambda: self.routes.add(owner, subpath, handler, title, columns, listed=listed),
        )

    def _refuse(self, what: str, name: str, owner: str, add: Callable[[], str]) -> str | None:
        """Run ``add`` for the calling plugin; log and return None when it is refused."""
        caller = self.api("libs.api:caller.owner.get")(ignore_owner_list=[self.plugin_id])
        error = ""
        if owner != caller:
            error = f"{owner} is not the calling plugin ({caller})"
        elif not self.api("libs.plugins.loader:plugin.id.is.valid")(owner):
            error = f"{owner} is not a plugin id"
        else:
            try:
                return add()
            except ValueError as exc:
                error = str(exc)
        log_to(
            [self.plugin_id, owner],
            logging.ERROR,
            "web %s %r refused for %s: %s",
            what,
            name,
            owner,
            error,
        )
        return None

    def _escape(self, text: str) -> str:
        """Escape colour codes in provider text."""
        return str(self.api("plugins.core.colors:colorcode.escape")(text))

    @AddAPI("web.provider.add", description="register a data provider served as a page")
    def _api_web_provider_add(
        self,
        owner: str,
        name: str,
        snapshot: Callable[[], Any],
        columns: list[dict[str, Any]] | None = None,
        kind: str = "json",
        event: str | None = None,
        title: str | None = None,
        hints: dict[str, Any] | None = None,
    ) -> str | None:
        """Register a data provider; its data is served at ``/data/<plugin path>/<name>``.

        @Yowner@w      = the plugin id; it must be the calling plugin
        @Yname@w       = lower case letters, digits, _ and -, separated by /; not empty
        @Ysnapshot@w   = a sync or async function returning the whole data: any json value
                         for ``json``; for ``table`` a list of rows (one cell per column) or a
                         mapping of ``rows``, ``lines`` (shown above the table) and
                         ``unavailable`` (a message shown in place of the table); for ``view``
                         a view built with ``bastproxy.libs.webview.ViewBuilder``, checked each
                         time it is served or sent (a view that fails is logged and never sent)
        @Ycolumns@w    = for ``table``, a list of dicts with name, label, type and optional
                         long, and optionally ``colour: True`` to keep colour codes in a text
                         column; ``json`` and ``view`` providers refuse columns
        @Ykind@w       = ``json``, ``table`` or ``view``
        @Yevent@w      = an event name; when it is raised, listeners are told the data changed
        @Ytitle@w      = the page heading, ``<title>`` and index entry; defaults to the topic
        @Yhints@w      = display hints sent to socket clients in ``hello.topic_hints`` and, when
                         providers are added or removed, ``topics.topic_hints``; the
                         ``title`` is sent even when there are no hints; core
                         only checks and passes them on. Keys: ``title`` (text; defaults to
                         ``title``), ``fields`` (list of ``{name, label}`` to show, the rest
                         hidden), ``countdown`` (list of field names holding an end time in
                         epoch seconds), ``open_on_change`` (bool: open the topic's window
                         when its data changes), ``open_on_first_view`` (bool: open the
                         window the first time the topic has data, never again on its own;
                         not both true with ``open_on_change``), ``empty`` (text shown for empty
                         or null data). Unknown keys or bad types refuse the provider

        The topic is the path without the leading /data/ and with . for /. Returns the
        topic, or None (and logs an error) when the provider is refused.
        """
        before = self.routes.provider_events()
        topic = self._refuse(
            "provider",
            name,
            owner,
            lambda: self.routes.add_provider(
                owner, name, snapshot, columns, kind, event, self._escape, title=title, hints=hints
            ),
        )
        self._sync_provider_events(before)
        if topic is not None:
            self.topic_announcer.changed()
        return topic

    @AddAPI(
        "web.provider.changed.raise", description="tell the listeners a provider's data changed"
    )
    def _api_web_provider_changed_raise(self, owner: str, name: str) -> bool:
        """Tell the listeners that the data of a provider changed.

        @Yowner@w   = the plugin id; it must be the calling plugin
        @Yname@w    = the name the provider was added with

        Returns False (and logs an error) for another plugin's provider or an unknown one.
        """
        caller = self.api("libs.api:caller.owner.get")(ignore_owner_list=[self.plugin_id])
        route = self.routes.provider(owner, name)
        if owner != caller or route is None or route.provider is None:
            log_to(
                [self.plugin_id, caller],
                logging.ERROR,
                "web provider %r changed refused for %s: not a provider of the calling plugin",
                name,
                owner,
            )
            return False
        self.provider_listeners.notify(route.provider.topic)
        return True

    @AddAPI("web.provider.list", description="list the provider topics")
    def _api_web_provider_list(self) -> list[str]:
        """Return the topics of all providers, sorted."""
        return self.routes.topics()

    @AddAPI(
        "web.window.action.send",
        description="show, hide or set an option on a provider's window in web clients",
    )
    def _api_web_window_action(
        self, owner: str, topic: str, action: str, value: object = None
    ) -> bool:
        """Send a window action to every connected web client.

        @Yowner@w   = the plugin id; it must be the calling plugin
        @Ytopic@w   = the topic of one of the caller's providers
        @Yaction@w  = show, hide, toggle, front, back, shade, lock, titlebar, tabline, resize,
                      header_shade, max_lines, max_tabs or position
        @Yvalue@w   = the action's value, see ``bastproxy.libs.webview.window_action_problem``

        A client ignores an action it does not support. Returns False (and logs an error, sending
        nothing) for another plugin's topic, an unknown topic, or a bad action or value; True
        otherwise, also when no client is connected.
        """
        caller = self.api("libs.api:caller.owner.get")(ignore_owner_list=[self.plugin_id])
        route = self.routes.provider_for_topic(topic) if isinstance(topic, str) else None
        problem = window_action_problem(action, value)
        if owner != caller or route is None or route.owner != owner:
            problem = "not a provider topic of the calling plugin"
        if problem is not None:
            log_to(
                [self.plugin_id, caller],
                logging.ERROR,
                "web window action %r on %r refused for %s: %s",
                action,
                topic,
                owner,
                problem,
            )
            return False
        broadcast(self.server.sockets, window_action_message(topic, action, value))
        return True

    def _sync_provider_events(self, before: set[str]) -> None:
        """Register for the events providers now follow and drop those no one follows.

        ``before`` is the set of followed events before the change.
        """
        after = self.routes.provider_events()
        events = "plugins.core.events:"
        for name in sorted(after - before):
            self.api(f"{events}event.register")(name, self._provider_event_fired)
        for name in sorted(before - after):
            self.api(f"{events}event.unregister")(name, self._provider_event_fired)

    def _provider_event_fired(self) -> None:
        """A followed event was raised: tell the listeners about the topics that follow it."""
        name = self.api("plugins.core.events:event.current.name.get")()
        for topic in self.routes.topics_for_event(name):
            self.provider_listeners.notify(topic)

    @AddAPI("web.route.remove", description="remove the routes of a plugin")
    def _api_web_route_remove(self, owner: str) -> int:
        """Remove every route and data provider of a plugin and return how many there were.

        @Yowner@w   = the plugin id
        """
        return self._remove_routes(owner)

    def _remove_routes(self, owner: str) -> int:
        """Remove the routes of an owner, follow the events that changed, tell subscribers."""
        before = self.routes.provider_events()
        topics = [r.provider.topic for r in self.routes.by_owner().get(owner, []) if r.provider]
        removed = self.routes.remove(owner)
        self._sync_provider_events(before)
        self.subscriptions.removed(topics)
        if topics:
            self.topic_announcer.changed()
        return removed

    @RegisterToEvent(event_name="ev_plugin_unloaded")
    def _eventcb_plugin_unloaded(self) -> None:
        """A plugin was unloaded: drop its routes."""
        event_record = self.api("plugins.core.events:event.current.record.get")()
        removed = self._remove_routes(event_record["plugin_id"])
        if removed:
            log_to(
                [self.plugin_id, event_record["plugin_id"]],
                logging.DEBUG,
                "removed %s web routes of %s",
                removed,
                event_record["plugin_id"],
            )

    @AddAPI("web.request.add", description="add a named request that web clients can make")
    def _api_web_request_add(
        self, owner: str, name: str, handler: object, *, view_only: bool = False
    ) -> str | None:
        """Add a request that a client socket makes with a ``request`` message.

        @Yowner@w       = the plugin id; it must be the calling plugin
        @Yname@w        = lower case letters, digits, _ and -; the full name adds the plugin
                          path with dots in front, so plugins.web.layouts and ``save`` give
                          ``web.layouts.save``
        @Yhandler@w     = a sync or async function taking ``(data, context)``: the data
                          object of the message and ``{"view_only": bool, "connection": str}``;
                          it returns ``{"ok": True, "data": ...}`` or
                          ``{"ok": False, "code": ..., "message": ...}``
        @Yview_only@w   = True lets a view-only session make the request; the default
                          refuses it

        Adding a name the plugin already has replaces it. Returns the full name, or None
        (and logs an error) when the request is refused.
        """
        return self._refuse(
            "request",
            name,
            owner,
            lambda: self.requests.add(owner, name, handler, view_only=view_only),
        )

    @AddAPI("web.request.remove", description="remove the requests of a plugin")
    def _api_web_request_remove(self, owner: str) -> int:
        """Remove every request of a plugin and return how many there were.

        @Yowner@w   = the plugin id
        """
        return self.requests.remove(owner)

    @RegisterToEvent(event_name="ev_plugin_unloaded")
    def _eventcb_plugin_unloaded_requests(self) -> None:
        """A plugin was unloaded: drop its requests."""
        event_record = self.api("plugins.core.events:event.current.record.get")()
        self.requests.remove(event_record["plugin_id"])

    @AddCommand(show_in_history=False)
    @AddParser(description="get a one-time link that logs a browser in")
    def _command_login(self) -> CommandResult:
        """Give a login link; it works once and expires after 5 minutes."""
        success, message = _login_reply(self, view_only=False)
        # the link is a login credential: the data log gets a placeholder, not the link
        return MaskedCommandResult(success, message)

    @AddCommand(show_in_history=False)
    @AddParser(description="get a one-time link that logs a browser in view-only")
    def _command_viewlogin(self) -> CommandResult:
        """Give a view-only login link; it works once and expires after 5 minutes."""
        success, message = _login_reply(self, view_only=True)
        # the link is a login credential: the data log gets a placeholder, not the link
        return MaskedCommandResult(success, message)

    @AddParser(description="end every web session")
    def _command_logout(self) -> CommandResult:
        """End all sessions and drop the login links that were not opened."""
        count = self.sessions.clear()
        links = self.logins.clear()
        self.server.sockets.close_all(CLOSE_SESSION_ENDED, "session ended")
        message = [f"ended {count} web session{'' if count == 1 else 's'}"]
        if links:
            message.append(f"dropped {links} unused login link{'' if links == 1 else 's'}")
        return CommandResult(True, message)

    @AddParser(description="show the state of the web server")
    def _command_status(self) -> CommandResult:
        """Show whether the server is running, where, and its certificate."""
        escape = self.api("plugins.core.colors:colorcode.escape")
        if self.server.running:
            mode = "TLS" if self.server.tls else "plain http"
            state = f"running, {mode}, on {self.server.address}"
        elif self._setting("enabled"):
            state = "enabled but not running (see the log)"
        else:
            state = "stopped (enabled is false)"
        message = [
            f"{'Server':<14}: {escape(state)}",
            f"{'Public url':<14}: {escape(str(self._setting('publicurl')) or '(not set)')}",
            f"{'Effective url':<14}: {escape(self._base_url())}",
        ]
        if self.cert is not None:
            details = cert_details(self.cert.certfile, self.cert.keyfile)
            message.append(f"{'Certificate':<14}: {escape(self._describe_cert(details))}")
            if self.cert.last_reload is not None:
                stamp = self.cert.last_reload.strftime("%Y-%m-%d %H:%M:%S %Z")
                message.append(f"{'Last reload':<14}: {stamp}")
            if self.cert.last_error:
                message.append(f"{'Last error':<14}: {escape(self.cert.last_error)}")
        message.append(f"{'Pages held':<14}: {self.pages.count()}")
        by_owner = self.routes.by_owner()
        plain = {
            owner: [r for r in items if r.provider is None] for owner, items in by_owner.items()
        }
        routes = ", ".join(f"{owner} ({len(items)})" for owner, items in plain.items() if items)
        message.append(
            f"{'Routes':<14}: {self.routes.count()}" + (f" - {escape(routes)}" if routes else "")
        )
        topics = ", ".join(
            f"{r.provider.topic} ({r.path})" for r in self.routes.providers() if r.provider
        )
        message.append(
            f"{'Providers':<14}: {self.routes.provider_count()}"
            + (f" - {escape(topics)}" if topics else "")
        )
        message.append(f"{'Sessions':<14}: {self.sessions.count()}")
        message.append(f"{'Sockets':<14}: {self.server.sockets.count()}")
        return CommandResult(True, message)

    @staticmethod
    def _describe_cert(details: dict[str, Any]) -> str:
        """One line about a certificate from ``cert_details``."""
        mtime = details["mtime"]
        modified = f"file modified {mtime:%Y-%m-%d %H:%M}" if mtime else "file not readable"
        if details["state"] == "ok":
            return f"{details['subject']}, expires {details['not_after']}, {modified}"
        if details["state"] == "expired":
            return f"expired, {modified}"
        return f"details unavailable, {modified}"

    @AddParser(description="reload the certificate now")
    def _command_reload(self) -> CommandResult:
        """Reload the certificate and key files without waiting for a change."""
        if self.cert is None:
            return CommandResult(True, ["TLS is not active, there is no certificate to reload"])
        if self.cert.reload():
            return CommandResult(True, ["certificate reloaded"])
        escape = self.api("plugins.core.colors:colorcode.escape")
        return CommandResult(
            True,
            [f"reload failed, keeping the previous certificate: {escape(self.cert.last_error)}"],
        )
