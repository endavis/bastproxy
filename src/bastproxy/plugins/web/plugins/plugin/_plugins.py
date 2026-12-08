# Project: bastproxy
# Filename: plugins/web/plugins/plugin/_plugins.py
#
# File Description: a plugin that serves plugin information to the web client
#
# By: Bast
"""The plugins plugin: plugin data offered as socket requests and a data topic."""

# Standard Library
import logging
from collections.abc import Callable
from typing import Any

# Project
from bastproxy.libs.api import AddAPI
from bastproxy.libs.logger import log_to
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook
from bastproxy.plugins.core.events import RegisterToEvent
from bastproxy.plugins.web.plugins.libs._apitab import api_tab_body
from bastproxy.plugins.web.plugins.libs._data import snapshot, visible_settings
from bastproxy.plugins.web.plugins.libs._requests import PluginRequests
from bastproxy.plugins.web.plugins.libs._tabs import PluginTab, TabRegistry, build_tabs_node

TOPIC_NAME = "state"
SETTING_PLACEHOLDER = "__init__"


class PluginsPlugin(BasePlugin):
    """a plugin that serves plugin settings, commands and help to the web client."""

    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self) -> None:
        """No provider is added yet."""
        self.provider_added = False
        self.tabs = TabRegistry()

    @RegisterPluginHook("after_load")
    def _phook_add_web(self) -> None:
        """Add the requests and the topic to the web plugin; a refused one is logged by it."""
        add = self.api("plugins.core.web:web.request.add")
        for name, (handler, view_only) in PluginRequests(self.api, self._tabs_node).table().items():
            add(self.plugin_id, name, handler, view_only=view_only)
        topic = self.api("plugins.core.web:web.provider.add")(
            self.plugin_id, TOPIC_NAME, lambda: snapshot(self.api)
        )
        self.provider_added = bool(topic)
        for plugin_id in self.api("libs.plugins.loader:plugin.list.loaded")():
            self._follow_settings(plugin_id)

    def _tabs_node(self, plugin_id: str) -> dict[str, Any]:
        """The ``tabs`` node of a plugin's window: the API tab, then the tabs it added."""
        entries = [
            PluginTab(self.plugin_id, "api", "API", lambda: api_tab_body(self.api, plugin_id)),
            *self.tabs.tabs(plugin_id),
        ]
        return build_tabs_node(entries, self._log_tab_error)

    def _log_tab_error(self, owner: str, tab_id: str, error: str) -> None:
        """Log a tab that was left out, to this plugin and its owner."""
        log_to(
            [self.plugin_id, owner],
            logging.ERROR,
            "tab %r of %s left out: %s",
            tab_id,
            owner,
            error,
        )

    def _refuse_tab(self, owner: str, tab_id: str, why: str) -> bool:
        log_to(
            [self.plugin_id, owner],
            logging.ERROR,
            "tab %r refused for %s: %s",
            tab_id,
            owner,
            why,
        )
        return False

    def _check_caller(self, owner: str, tab_id: str) -> bool:
        """True when ``owner`` is the calling plugin and a plugin id; else log and False."""
        caller = self.api("libs.api:caller.owner.get")(ignore_owner_list=[self.plugin_id])
        if owner != caller:
            return self._refuse_tab(owner, tab_id, f"{owner} is not the calling plugin ({caller})")
        if not self.api("libs.plugins.loader:plugin.id.is.valid")(owner):
            return self._refuse_tab(owner, tab_id, f"{owner} is not a plugin id")
        return True

    @AddAPI("tab.add", description="add a view tab to a plugin's window in the web client")
    def _api_tab_add(
        self, owner: str, tab_id: str, label: str, builder: Callable[[], list[dict[str, Any]]]
    ) -> bool:
        """Add a tab to the Plugin window of the calling plugin.

        @Yowner@w    = the plugin id; it must be the calling plugin
        @Ytab_id@w   = lower case letters, digits, _ and -; api, settings, commands and help
                       are reserved
        @Ylabel@w    = the text on the tab, one line
        @Ybuilder@w  = a sync function taking no arguments that returns a list of view body
                       nodes made with ``ViewBuilder``; it runs each time a client asks

        Adding an id the plugin already has replaces that tab and keeps its place. A tab whose
        builder fails or returns an invalid view is left out and logged. Returns False (and logs
        an error) when the tab is refused.
        """
        if not self._check_caller(owner, tab_id):
            return False
        try:
            self.tabs.add(owner, tab_id, label, builder)
        except ValueError as exc:
            return self._refuse_tab(owner, tab_id, str(exc))
        self._changed()
        return True

    @AddAPI("tab.remove", description="remove a view tab a plugin added")
    def _api_tab_remove(self, owner: str, tab_id: str) -> bool:
        """Remove a tab the calling plugin added.

        @Yowner@w    = the plugin id; it must be the calling plugin
        @Ytab_id@w   = the id the tab was added with

        Returns False when the plugin has no such tab, or (with an error logged) when ``owner``
        is not the calling plugin.
        """
        if not self._check_caller(owner, tab_id):
            return False
        removed = self.tabs.remove(owner, tab_id)
        if removed:
            self._changed()
        return removed

    def _follow_settings(self, plugin_id: str) -> None:
        """Register for the change events of the plugin's visible, non-secret settings."""
        register = self.api("plugins.core.events:event.register")
        for name, info in visible_settings(self.api, plugin_id).items():
            if not info.secret:
                register(f"ev_{plugin_id}_var_{name}_modified", self._eventcb_setting_modified)

    def _changed(self) -> None:
        """Tell the clients that follow the topic that its data changed."""
        if self.provider_added:
            self.api("plugins.core.web:web.provider.changed.raise")(self.plugin_id, TOPIC_NAME)

    @RegisterToEvent(event_name="ev_plugin_loaded")
    def _eventcb_plugin_loaded(self) -> None:
        """A plugin was loaded: follow its settings and push the new list."""
        record = self.api("plugins.core.events:event.current.record.get")()
        plugin_id = record["plugin_id"]
        if plugin_id != self.plugin_id:
            self._follow_settings(plugin_id)
        self._changed()

    @RegisterToEvent(event_name="ev_plugin_unloaded")
    def _eventcb_plugin_unloaded(self) -> None:
        """A plugin was unloaded: push the new list."""
        record = self.api("plugins.core.events:event.current.record.get")()
        if record["plugin_id"] != self.plugin_id:
            self.tabs.remove_owner(record["plugin_id"])
            self._changed()

    def _eventcb_setting_modified(self) -> None:
        """A followed setting changed: push the new values.

        The settings plugin raises each event once with the old value ``__init__`` when a
        plugin loads; that is not a change.
        """
        record = self.api("plugins.core.events:event.current.record.get")()
        if record and record.get("oldvalue") == SETTING_PLACEHOLDER:
            return
        self._changed()
