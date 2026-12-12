"""The web plugin: settings, start rules, links, status, reload and unload (#424)."""

import asyncio
import logging
import socket
import ssl
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from bastproxy.plugins.core.web.libs._auth import FormTokens, LoginLimiter
from bastproxy.plugins.core.web.libs._call import Calls
from bastproxy.plugins.core.web.libs._server import WebServer
from bastproxy.plugins.core.web.libs._store import (
    LoginTokens,
    PageStore,
    ProviderListeners,
    RouteTable,
    SessionStore,
)
from bastproxy.plugins.core.web.libs._subscribe import Subscriptions, TopicAnnouncer
from bastproxy.plugins.core.web.libs._tabselect import TabSelections
from bastproxy.plugins.core.web.plugin._web import WebPlugin

from .conftest import MakeCert, get_request, http_get, needs_openssl, to_html

HELPERS = (
    "_setting",
    "_path",
    "_client_dir",
    "_base_url",
    "_with_served_port",
    "_restart",
    "_schedule_restart",
    "_build_app",
    "_login_passwords",
    "_secure_cookie",
    "_sync_provider_events",
    "_provider_event_fired",
    "_refuse",
    "_escape",
    "_remove_routes",
    "_sessions_file",
    "_apply_session_persistence",
    "_client_plugins_to_load",
    "_load_client_plugins",
    "_raise_tab_selected",
)


class _Api:
    """The api object: callable by name, with the data directory attribute."""

    def __init__(self, stub: "_Stub", base: Path) -> None:
        self.BASEHOMEPATH = base
        self.BASEDATAPATH = base / "data"
        self._stub = stub
        self.startup = False

    def __call__(self, name: str) -> Any:
        stub = self._stub

        def call(*args: Any, **kwargs: Any) -> Any:
            stub.calls.append((name, args, kwargs))
            if name == "plugins.core.settings:setting.get":
                return stub.settings[args[1]]
            if name == "plugins.core.settings:setting.add":
                stub.added[args[1]] = args[2]
                return None
            if name == "plugins.core.colors:colorcode.to.html":
                return to_html(args[0])
            if name == "plugins.core.colors:colorcode.escape":
                return str(args[0]).replace("@", "@@")
            if name == "libs.plugins.loader:plugin.list":
                return list(stub.plugin_packages)
            if name == "libs.plugins.loader:plugin.info.get":
                pid = args[0]
                return SimpleNamespace(
                    package=stub.plugin_packages[pid],
                    is_dev=pid.rsplit(".", 1)[1].startswith("_"),
                )
            if name == "libs.plugins.loader:plugin.is.loaded":
                return args[0] in stub.loaded
            if name == "plugins.core.events:event.current.record.get":
                if stub.record is not None:
                    return stub.record
                return {"plugin_id": stub.unloaded}
            if name == "plugins.core.events:event.current.name.get":
                return stub.current_event
            if name == "libs.api:caller.owner.get":
                return stub.caller
            if name == "libs.plugins.loader:plugin.id.is.valid":
                return str(args[0]).startswith("plugins.")
            if name == "plugins.core.commands:command.format":
                return f"#bp.{args[0].replace('plugins.', '')}.{args[1]}"
            if name == "plugins.core.proxy:ssc.proxypw.get":
                assert kwargs == {"quiet": True}
                return stub.passwords[0]
            if name == "plugins.core.proxy:ssc.proxypwview.get":
                assert kwargs == {"quiet": True}
                return stub.passwords[1]
            if name == "libs.plugins.loader:package.version.list":
                return stub.packages
            if name == "libs.asynch:task.add":
                return asyncio.get_running_loop().create_task(args[0])
            return None

        return call


class _Stub:
    """Plugin stand-in with real containers and a recording api."""

    plugin_id = "plugins.core.web"

    def __init__(self, base: Path) -> None:
        self.settings: dict[str, Any] = {
            "enabled": True,
            "port": 0,
            "bindaddress": "127.0.0.1",
            "certfile": "",
            "keyfile": "",
            "publicurl": "",
            "sessionhours": 12,
            "persistsessions": True,
            "clientdir": "",
        }
        self.plugin_info = SimpleNamespace(data_directory=base / "plugin_data")
        self.caller = "plugins.test.caller"
        self.unloaded = ""
        self.current_event = ""
        self.added: dict[str, Any] = {}
        self.plugin_packages: dict[str, str] = {}
        self.loaded: set[str] = set()
        self.record: dict[str, Any] | None = None
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.pages = PageStore()
        self.routes = RouteTable()
        self.provider_listeners = ProviderListeners()
        self.logins = LoginTokens()
        self.sessions = SessionStore()
        self.login_limiter = LoginLimiter()
        self.login_forms = FormTokens()
        self.passwords = ("s3cret-full", "s3cret-view")
        self.packages: list[dict[str, str]] = []
        self.server = WebServer()
        self.subscriptions = Subscriptions(
            self.server.sockets, lambda: self.routes, self.provider_listeners
        )
        self.topic_announcer = TopicAnnouncer(
            self.server.sockets, lambda: self.routes, lambda: self.packages
        )
        self.command_calls = Calls(self.server.sockets, lambda *_a: {}, lambda text: [])
        self.tab_selections = TabSelections(
            self.server.sockets,
            lambda: self.routes,
            lambda: self.subscriptions,
            lambda *args: self._raise_tab_selected(*args),  # type: ignore[attr-defined]
        )
        self.cert: Any = None
        self._generation = 0
        self._restart_sequence = 0
        self._lock = asyncio.Lock()
        self.api = _Api(self, base)

    @property
    def port(self) -> int:
        return int(self.server.address.rsplit(":", 1)[1])


for _name in HELPERS:
    setattr(_Stub, _name, getattr(WebPlugin, _name))
_Stub._describe_cert = staticmethod(WebPlugin._describe_cert)  # type: ignore[attr-defined]


@pytest.fixture
async def stub(tmp_path: Path) -> Any:
    plugin = _Stub(tmp_path)
    yield plugin
    plugin.server.close()
    await plugin.server.wait_closed()


def _client_stub(stub: Any, clientdir: str = "web") -> None:
    stub.settings["clientdir"] = clientdir
    stub.plugin_packages = {
        "plugins.web.plugins": "plugins.web",
        "plugins.web.layouts": "plugins.web",
        "plugins.web._example": "plugins.web",
        "plugins.core.web": "plugins.core",
        "plugins.core.pluginm": "plugins.core",
    }
    stub.loaded = {"plugins.core.web"}
    stub.settings["pluginstoload"] = []


def _loads(stub: Any) -> list[Any]:
    return [c for c in stub.calls if c[0] == "libs.plugins.loader:plugin.load"]


def _modified(stub: Any, old: str, new: str, startup: bool = False) -> None:
    stub.api.startup = startup
    stub.record = {"oldvalue": old, "newvalue": new}
    WebPlugin._eventcb_clientdir_modified(stub)


def test_client_plugins_load_at_startup(stub: Any) -> None:
    _client_stub(stub)
    stub.settings["pluginstoload"] = []
    WebPlugin._eventcb_load_client_plugins_on_startup(stub)
    loads = _loads(stub)
    assert len(loads) == 1
    assert loads[0][1] == (["plugins.web.layouts", "plugins.web.plugins"],)


def test_client_plugins_not_loaded_without_clientdir(stub: Any) -> None:
    _client_stub(stub, clientdir="")
    WebPlugin._eventcb_load_client_plugins_on_startup(stub)
    assert _loads(stub) == []


def test_client_plugins_skip_those_in_pluginstoload(stub: Any) -> None:
    _client_stub(stub)
    stub.settings["pluginstoload"] = ["plugins.web.layouts"]
    WebPlugin._eventcb_load_client_plugins_on_startup(stub)
    assert _loads(stub)[0][1] == (["plugins.web.plugins"],)


def test_client_plugins_all_skipped_makes_no_call(stub: Any) -> None:
    _client_stub(stub)
    stub.settings["pluginstoload"] = ["plugins.web.layouts", "plugins.web.plugins"]
    WebPlugin._eventcb_load_client_plugins_on_startup(stub)
    assert _loads(stub) == []


def test_clientdir_set_at_runtime_loads(stub: Any) -> None:
    _client_stub(stub)
    _modified(stub, "", "web")
    assert len(_loads(stub)) == 1


@pytest.mark.parametrize(("old", "new"), [("__init__", "web"), ("a", "b"), ("a", "")])
def test_clientdir_other_changes_load_nothing(stub: Any, old: str, new: str) -> None:
    _client_stub(stub, clientdir=new)
    _modified(stub, old, new)
    assert _loads(stub) == []
    assert not [c for c in stub.calls if c[0] == "libs.plugins.loader:plugin.unload"]


def test_clientdir_modified_during_startup_loads_nothing(stub: Any) -> None:
    _client_stub(stub)
    _modified(stub, "", "web", startup=True)
    assert _loads(stub) == []


def test_startup_callback_runs_before_the_plugin_manager() -> None:
    from bastproxy.plugins.core.pluginm.plugin._pluginm import PluginManager

    event = "ev_plugins.core.events_all_events_registered"
    web = WebPlugin._eventcb_load_client_plugins_on_startup.event_registration
    pluginm = PluginManager._eventcb_all_events_registered.event_registration
    web_priority = next(r["priority"] for r in web if r["event_name"] == event)
    pluginm_priority = next(r["priority"] for r in pluginm if r["event_name"] == event)
    assert web_priority < pluginm_priority


def status_text(plugin: Any) -> str:
    result = WebPlugin._command_status(plugin)
    assert result.success
    return "\n".join(result.message)


def test_settings_and_defaults(stub: Any) -> None:
    WebPlugin._phook_initialize(stub)
    assert stub.added == {
        "enabled": False,
        "port": 9998,
        "bindaddress": "127.0.0.1",
        "certfile": "",
        "keyfile": "",
        "publicurl": "",
        "sessionhours": 12,
        "persistsessions": True,
        "clientdir": "",
        "replaylines": 5000,
    }


async def test_disabled_does_not_start_and_page_add_is_empty(stub: Any) -> None:
    stub.settings["enabled"] = False
    await stub._restart(0)
    assert not stub.server.running
    assert WebPlugin._api_web_page_add(stub, "plugins.x", "t", ["a"]) == ""
    assert "stopped" in status_text(stub)


async def test_default_bind_is_plain_http_on_loopback(stub: Any) -> None:
    await stub._restart(0)
    assert stub.server.running
    assert not stub.server.tls
    assert stub.server.address.startswith("127.0.0.1:")
    url = WebPlugin._api_web_page_add(stub, "plugins.x", "Title", ["@rhello"])
    assert url.startswith(f"http://127.0.0.1:{stub.settings['port']}/p/")
    token = url.rsplit("/", 1)[1]
    status, _, body = await http_get(stub.port, get_request(f"/p/{token}"))
    assert status == 200
    assert b"<span style='color:#cd0000'>hello</span>" in body
    assert len(token) >= 43


async def test_non_loopback_without_a_certificate_does_not_start(
    stub: Any, caplog: pytest.LogCaptureFixture
) -> None:
    stub.settings["bindaddress"] = (
        "0.0.0.0"  # reason: the rule under test refuses a non-loopback bind
    )
    with caplog.at_level(logging.ERROR):
        await stub._restart(0)
    assert not stub.server.running
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert errors
    assert "loopback" in errors[0]
    assert "certfile" in errors[0]


async def test_only_one_of_certfile_and_keyfile_does_not_start(
    stub: Any, caplog: pytest.LogCaptureFixture
) -> None:
    stub.settings["certfile"] = "c.pem"
    with caplog.at_level(logging.ERROR):
        await stub._restart(0)
    assert not stub.server.running
    assert any("both" in r.getMessage() for r in caplog.records)


async def test_a_missing_certificate_does_not_start(
    stub: Any, caplog: pytest.LogCaptureFixture
) -> None:
    stub.settings["certfile"] = "no.pem"
    stub.settings["keyfile"] = "no.key"
    with caplog.at_level(logging.ERROR):
        await stub._restart(0)
    assert not stub.server.running
    assert any("certificate" in r.getMessage() for r in caplog.records)


async def test_a_port_in_use_is_logged_not_raised(
    stub: Any, caplog: pytest.LogCaptureFixture
) -> None:
    await stub._restart(0)
    other: Any = _Stub(stub.api.BASEHOMEPATH)
    other.settings["port"] = stub.port
    with caplog.at_level(logging.ERROR):
        await other._restart(0)
    assert not other.server.running
    assert any("cannot listen" in r.getMessage() for r in caplog.records)


async def test_setup_b_loopback_plain_http_with_an_https_publicurl(stub: Any) -> None:
    stub.settings["publicurl"] = "https://x.ts.net/"
    await stub._restart(0)
    assert stub.server.running
    assert not stub.server.tls
    url = WebPlugin._api_web_page_add(stub, "plugins.x", "t", "text")
    assert url.startswith("https://x.ts.net/p/")
    status, _, _ = await http_get(stub.port, get_request("/p/" + url.rsplit("/", 1)[1]))
    assert status == 200
    assert f"{'Public url':<14}: https://x.ts.net/" in status_text(stub).splitlines()


async def test_ipv6_loopback_link_is_bracketed(stub: Any) -> None:
    stub.settings["bindaddress"] = "::1"
    stub.settings["port"] = 9998
    assert stub._base_url() == "http://[::1]:9998"


async def test_status_in_plain_mode(stub: Any) -> None:
    await stub._restart(0)
    WebPlugin._api_web_page_add(stub, "plugins.x", "t", "a")
    WebPlugin._api_web_page_add(stub, "plugins.x", "t", "b")
    text = status_text(stub)
    assert "running, plain http, on 127.0.0.1:" in text
    assert "Pages held    : 2" in text
    assert "Certificate" not in text


async def test_status_when_enabled_but_not_running(stub: Any) -> None:
    stub.settings["bindaddress"] = (
        "0.0.0.0"  # reason: the rule under test refuses a non-loopback bind
    )
    await stub._restart(0)
    assert "enabled but not running" in status_text(stub)


def _use_cert(stub: Any, make_cert: MakeCert, cn: str) -> tuple[Path, Path]:
    certfile, keyfile = make_cert(cn)
    stub.settings["certfile"] = certfile.name
    stub.settings["keyfile"] = keyfile.name
    return certfile, keyfile


@needs_openssl
async def test_tls_mode_serves_links_and_status_shows_the_certificate(
    stub: Any, make_cert: MakeCert
) -> None:
    certfile, _ = _use_cert(stub, make_cert, "bastproxy.test")
    await stub._restart(0)
    assert stub.server.running
    assert stub.server.tls
    url = WebPlugin._api_web_page_add(stub, "plugins.x", "t", "secure")
    assert url.startswith("https://127.0.0.1:")
    client = ssl.create_default_context(cafile=str(certfile))
    client.check_hostname = False
    client.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    status, _, body = await http_get(stub.port, get_request("/p/" + url.rsplit("/", 1)[1]), client)
    assert status == 200
    assert b"secure" in body
    text = status_text(stub)
    assert "running, TLS, on" in text
    assert "bastproxy.test" in text
    assert "expires" in text
    assert "Last reload" in text


@needs_openssl
async def test_reload_command(stub: Any, make_cert: MakeCert) -> None:
    result = WebPlugin._command_reload(stub)
    assert "not active" in result.message[0]
    _, keyfile = _use_cert(stub, make_cert, "bastproxy.test")
    await stub._restart(0)
    assert WebPlugin._command_reload(stub).message == ["certificate reloaded"]
    keyfile.write_text("not a key")
    result = WebPlugin._command_reload(stub)
    assert result.message[0].startswith("reload failed")
    assert "Last error" in status_text(stub)


async def test_restart_picks_up_a_changed_setting(stub: Any) -> None:
    await stub._restart(0)
    first = stub.server.address
    stub.settings["enabled"] = False
    await stub._restart(0)
    assert not stub.server.running
    stub.settings["enabled"] = True
    await stub._restart(0)
    assert stub.server.running
    assert stub.server.address.startswith("127.0.0.1:")
    assert first.startswith("127.0.0.1:")


async def test_schedule_restart_runs_in_a_queued_task(stub: Any) -> None:
    stub._schedule_restart()
    task_calls = [c for c in stub.calls if c[0] == "libs.asynch:task.add"]
    assert len(task_calls) == 1
    await asyncio.sleep(0.1)
    assert stub.server.running


async def test_restarts_queued_together_start_the_listener_once(stub: Any) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    starts: list[int] = []
    real_start = stub.server.start

    async def counting_start(*args: Any, **kwargs: Any) -> None:
        starts.append(int(stub.settings["port"]))
        await real_start(*args, **kwargs)

    stub.server.start = counting_start
    for _ in range(6):
        stub._schedule_restart()
    stub.settings["port"] = port
    await asyncio.sleep(0.2)
    assert starts == [port]
    assert stub.server.running
    assert stub.server.address.startswith(f"127.0.0.1:{port}")


async def test_a_restart_scheduled_after_one_finished_still_restarts(stub: Any) -> None:
    stub._schedule_restart()
    await asyncio.sleep(0.1)
    first = stub.server.address
    stub.settings["enabled"] = False
    stub._schedule_restart()
    await asyncio.sleep(0.1)
    assert first
    assert not stub.server.running


async def test_unload_stops_a_pending_scheduled_restart(stub: Any) -> None:
    stub._schedule_restart()
    WebPlugin._phook_close_server(stub)
    await asyncio.sleep(0.1)
    assert not stub.server.running


async def test_unload_closes_the_listener(stub: Any) -> None:
    await stub._restart(0)
    port = stub.port
    WebPlugin._phook_close_server(stub)
    assert not stub.server.running
    assert stub._generation == 1
    await asyncio.sleep(0.05)
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", port)


async def test_a_queued_restart_exits_after_the_generation_bump(stub: Any) -> None:
    pending = stub._restart(stub._generation)
    WebPlugin._phook_close_server(stub)
    await pending
    assert not stub.server.running


@pytest.mark.parametrize("name", ["certfile", "keyfile", "clientdir"])
def test_path_setting_is_relative_to_the_home_directory(stub: Any, name: str) -> None:
    stub.settings[name] = "certs/value"
    result = stub._path(name)
    assert result == Path(stub.api.BASEHOMEPATH) / "certs/value"
    assert not result.is_relative_to(Path(stub.api.BASEDATAPATH))


@pytest.mark.parametrize("name", ["certfile", "keyfile", "clientdir"])
def test_absolute_path_setting_is_kept(stub: Any, name: str, tmp_path: Path) -> None:
    absolute = tmp_path / "elsewhere" / "x.pem"
    stub.settings[name] = str(absolute)
    assert stub._path(name) == absolute


def _ipv6_loopback_available() -> bool:
    import socket

    if not socket.has_ipv6:
        return False
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


def _free_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


needs_ipv6 = pytest.mark.skipif(
    not _ipv6_loopback_available(), reason="IPv6 loopback is not available"
)


@needs_ipv6
async def test_a_list_listens_on_both_families_on_one_port(
    stub: Any, caplog: pytest.LogCaptureFixture
) -> None:
    stub.settings["bindaddress"] = "127.0.0.1,::1"
    # with a port of 0 asyncio picks a separate port per address, so use one fixed free port
    stub.settings["port"] = _free_port()
    with caplog.at_level(logging.INFO):
        await stub._restart(0)
    assert stub.server.running
    port = stub.port
    assert stub.server.address == f"127.0.0.1:{port}, [::1]:{port}"
    url = WebPlugin._api_web_page_add(stub, "plugins.x", "t", "text")
    token = url.rsplit("/", 1)[1]
    for host in ("127.0.0.1", "::1"):
        status, _, _ = await http_get(port, get_request(f"/p/{token}"), host=host)
        assert status == 200
    assert any(
        f"127.0.0.1:{port}, [::1]:{port}" in r.getMessage() and "listening" in r.getMessage()
        for r in caplog.records
    )
    assert f"on 127.0.0.1:{port}, [::1]:{port}" in status_text(stub)


async def test_a_single_address_is_unchanged(stub: Any) -> None:
    await stub._restart(0)
    assert stub.server.address == f"127.0.0.1:{stub.port}"
    assert "," not in stub.server.address


@needs_ipv6
async def test_a_single_ipv6_address_is_bracketed(stub: Any) -> None:
    stub.settings["bindaddress"] = "::1"
    await stub._restart(0)
    assert stub.server.address == f"[::1]:{stub.port}"


async def test_plain_http_with_a_mixed_list_is_refused(
    stub: Any, caplog: pytest.LogCaptureFixture
) -> None:
    stub.settings["bindaddress"] = (
        "127.0.0.1,0.0.0.0"  # reason: the rule under test refuses a non-loopback entry
    )
    with caplog.at_level(logging.ERROR):
        await stub._restart(0)
    assert not stub.server.running
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert errors
    assert "127.0.0.1, 0.0.0.0" in errors[0]
    assert "certfile" in errors[0]


async def test_base_url_uses_the_first_address(stub: Any) -> None:
    stub.settings["port"] = 9998
    stub.settings["bindaddress"] = "::1, 127.0.0.1"
    assert stub._base_url() == "http://[::1]:9998"
    stub.settings["bindaddress"] = "127.0.0.1,::1"
    assert stub._base_url() == "http://127.0.0.1:9998"


@pytest.mark.parametrize(
    ("public", "tls", "port", "expected"),
    [
        ("https://bastproxy.example.net", True, 9998, "https://bastproxy.example.net:9998"),
        ("https://h.example/sub/", True, 9998, "https://h.example:9998/sub"),
        ("https://h.example:8443", True, 9998, "https://h.example:8443"),
        ("https://h.example", False, 9998, "https://h.example"),
        ("https://h.example", True, 443, "https://h.example"),
        ("http://h.example", True, 80, "http://h.example"),
        ("https://[2001:db8::1]", True, 9998, "https://[2001:db8::1]:9998"),
        ("https://[2001:db8::1]:8443/x", True, 9998, "https://[2001:db8::1]:8443/x"),
    ],
)
def test_publicurl_gets_the_tls_port_only_when_it_names_none(
    stub: Any, public: str, tls: bool, port: int, expected: str
) -> None:
    stub.settings["publicurl"] = public
    stub.server.tls = tls
    stub.server.port = port
    assert stub._base_url() == expected


def test_the_allowed_origin_is_the_effective_base_url(stub: Any) -> None:
    stub.settings["publicurl"] = "https://bastproxy.example.net"
    stub.server.tls = True
    stub.server.port = 9998
    app = stub._build_app()
    assert list(app._allowed_origins()) == ["https://bastproxy.example.net:9998"]


def test_status_shows_the_effective_url(stub: Any) -> None:
    stub.settings["publicurl"] = "https://bastproxy.example.net"
    stub.server.tls = True
    stub.server.port = 9998
    lines = status_text(stub).splitlines()
    assert f"{'Public url':<14}: https://bastproxy.example.net" in lines
    assert f"{'Effective url':<14}: https://bastproxy.example.net:9998" in lines


# ---- password login wiring (#909) ----


def test_login_passwords_come_from_the_proxy_api_quietly(stub: Any) -> None:
    assert stub._login_passwords() == ("s3cret-full", "s3cret-view")
    names = [name for name, _, _ in stub.calls]
    assert "plugins.core.proxy:ssc.proxypw.get" in names
    assert "plugins.core.proxy:ssc.proxypwview.get" in names


async def test_build_app_wires_the_password_login(stub: Any) -> None:
    from bastproxy.plugins.core.web.libs._http import Request

    app = stub._build_app()
    assert app.limiter is stub.login_limiter
    assert app.forms is stub.login_forms
    assert app._passwords() == ("s3cret-full", "s3cret-view")
    assert app._password_command() == "#bp.core.proxy.proxypw"
    cookie, field = app.forms.new()
    request = Request(
        "POST",
        "/login",
        cookies={"bplogin": cookie},
        form={"password": "s3cret-full", "csrf": field},
        client="127.0.0.1",
    )
    assert (await app.dispatch(request)).status == 303
