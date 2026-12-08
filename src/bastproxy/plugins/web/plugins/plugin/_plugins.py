# Project: bastproxy
# Filename: plugins/web/plugins/plugin/_plugins.py
#
# File Description: a plugin that serves plugin information to the web client
#
# By: Bast
"""The plugins plugin: plugin data offered as socket requests and a data topic."""

# Project
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook
from bastproxy.plugins.core.events import RegisterToEvent
from bastproxy.plugins.web.plugins.libs._data import snapshot, visible_settings
from bastproxy.plugins.web.plugins.libs._requests import PluginRequests

TOPIC_NAME = "state"
SETTING_PLACEHOLDER = "__init__"


class PluginsPlugin(BasePlugin):
    """a plugin that serves plugin settings, commands and help to the web client."""

    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self) -> None:
        """No provider is added yet."""
        self.provider_added = False

    @RegisterPluginHook("after_load")
    def _phook_add_web(self) -> None:
        """Add the requests and the topic to the web plugin; a refused one is logged by it."""
        add = self.api("plugins.core.web:web.request.add")
        for name, (handler, view_only) in PluginRequests(self.api).table().items():
            add(self.plugin_id, name, handler, view_only=view_only)
        topic = self.api("plugins.core.web:web.provider.add")(
            self.plugin_id, TOPIC_NAME, lambda: snapshot(self.api)
        )
        self.provider_added = bool(topic)
        for plugin_id in self.api("libs.plugins.loader:plugin.list.loaded")():
            self._follow_settings(plugin_id)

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
