"""The plugins plugin: its requests, topic and the events that push changes (#919)."""

from pathlib import Path
from typing import Any

from bastproxy.libs.plugins import imputils
from bastproxy.plugins.web.plugins.libs._tabs import TabRegistry
from bastproxy.plugins.web.plugins.plugin._plugins import TOPIC_NAME, PluginsPlugin

from ._world import ALPHA, BETA, World

PLUGINS_DIR = Path(__file__).resolve().parents[4] / "src" / "bastproxy" / "plugins"


class Stub:
    plugin_id = "plugins.web.plugins"

    def __init__(self) -> None:
        self.world = World()
        self.requests: list[tuple[str, bool]] = []
        self.providers: list[tuple[str, str, Any]] = []
        self.registered: list[str] = []
        self.changed: list[tuple[str, str]] = []
        self.record: dict[str, Any] = {}
        self.provider_added = False
        self.refuse_provider = False
        self.tabs = TabRegistry()
        self.logged: list[tuple[str, str, str]] = []

    def api(self, name: str) -> Any:
        if name == "plugins.core.web:web.request.add":

            def add(owner: str, request: str, handler: Any, *, view_only: bool = False) -> str:
                assert owner == self.plugin_id
                assert callable(handler)
                self.requests.append((request, view_only))
                return f"web.plugins.{request}"

            return add
        if name == "plugins.core.web:web.provider.add":

            def provide(owner: str, topic: str, snapshot: Any) -> str | None:
                self.providers.append((owner, topic, snapshot))
                return None if self.refuse_provider else f"web.plugins.{topic}"

            return provide
        if name == "plugins.core.web:web.provider.changed.raise":
            return lambda owner, topic: self.changed.append((owner, topic))
        if name == "plugins.core.events:event.register":
            return lambda event, func: self.registered.append(event)
        if name == "plugins.core.events:event.current.record.get":
            return lambda: self.record
        return self.world.api(name)

    def _follow_settings(self, plugin_id: str) -> None:
        PluginsPlugin._follow_settings(self, plugin_id)  # type: ignore[arg-type]

    def _tabs_node(self, plugin_id: str) -> dict[str, Any]:
        return PluginsPlugin._tabs_node(self, plugin_id)  # type: ignore[arg-type]

    def _log_tab_error(self, owner: str, tab_id: str, error: str) -> None:
        self.logged.append((owner, tab_id, error))

    def _refuse_tab(self, owner: str, tab_id: str, why: str) -> bool:
        self.logged.append((owner, tab_id, why))
        return False

    def _check_caller(self, owner: str, tab_id: str) -> bool:
        return PluginsPlugin._check_caller(self, owner, tab_id)  # type: ignore[arg-type]

    def _changed(self) -> None:
        PluginsPlugin._changed(self)  # type: ignore[arg-type]

    def _eventcb_setting_modified(self) -> None:
        """A stand-in callback to register."""


def test_the_requests_and_the_topic_are_added() -> None:
    stub = Stub()
    PluginsPlugin._phook_add_web(stub)
    assert dict(stub.requests) == {"list": True, "get": True, "set": False}
    assert [(o, t) for o, t, _ in stub.providers] == [(stub.plugin_id, TOPIC_NAME)]
    assert stub.provider_added is True
    assert set(stub.providers[0][2]()) == {"plugins", "settings"}


def test_visible_non_secret_settings_are_followed() -> None:
    stub = Stub()
    PluginsPlugin._phook_add_web(stub)
    assert sorted(stub.registered) == [
        f"ev_{ALPHA}_var_{name}_modified" for name in ("count", "fixed", "label")
    ]


def test_a_refused_topic_is_never_pushed() -> None:
    stub = Stub()
    stub.refuse_provider = True
    PluginsPlugin._phook_add_web(stub)
    PluginsPlugin._changed(stub)  # type: ignore[arg-type]
    assert stub.changed == []


def test_a_loaded_plugin_is_followed_and_pushed() -> None:
    stub = Stub()
    stub.provider_added = True
    stub.record = {"plugin_id": ALPHA}
    PluginsPlugin._eventcb_plugin_loaded(stub)
    assert stub.changed == [(stub.plugin_id, TOPIC_NAME)]
    assert f"ev_{ALPHA}_var_count_modified" in stub.registered


def test_an_unloaded_plugin_is_pushed_but_not_this_one() -> None:
    stub = Stub()
    stub.provider_added = True
    stub.record = {"plugin_id": BETA}
    PluginsPlugin._eventcb_plugin_unloaded(stub)
    assert len(stub.changed) == 1
    stub.record = {"plugin_id": stub.plugin_id}
    PluginsPlugin._eventcb_plugin_unloaded(stub)
    assert len(stub.changed) == 1


def test_a_setting_change_is_pushed_but_the_load_time_raise_is_not() -> None:
    stub = Stub()
    stub.provider_added = True
    stub.record = {"oldvalue": "__init__", "newvalue": 1}
    PluginsPlugin._eventcb_setting_modified(stub)  # type: ignore[arg-type]
    assert stub.changed == []
    stub.record = {"oldvalue": 1, "newvalue": 2}
    PluginsPlugin._eventcb_setting_modified(stub)  # type: ignore[arg-type]
    assert stub.changed == [(stub.plugin_id, TOPIC_NAME)]


def test_the_plugin_is_discovered_by_the_scan() -> None:
    result = imputils.find_packages_and_plugins(PLUGINS_DIR, "bastproxy.plugins.", include={"web"})
    assert "bastproxy.plugins.web.plugins" in [p["package_import_location"] for p in result.plugins]
    assert result.errors == {}


def test_the_package_declares_its_dependencies() -> None:
    from bastproxy.plugins.web import plugins

    assert plugins.PLUGIN_DEPENDENCIES == [
        "plugins.core.web",
        "plugins.core.settings",
        "plugins.core.commands",
    ]
