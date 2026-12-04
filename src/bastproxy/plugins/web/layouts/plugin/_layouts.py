# Project: bastproxy
# Filename: plugins/web/layouts/plugin/_layouts.py
#
# File Description: a plugin that stores named web client layouts
#
# By: Bast
"""The layouts plugin: layouts stored on the proxy and offered as socket requests."""

# Project
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook
from bastproxy.plugins.web.layouts.libs._requests import LayoutRequests
from bastproxy.plugins.web.layouts.libs._store import LayoutStore

FILE_NAME = "layouts.json"


class LayoutsPlugin(BasePlugin):
    """a plugin that stores named web client layouts on the proxy."""

    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self) -> None:
        """Open the layout file."""
        self.store = LayoutStore(self.plugin_info.data_directory / FILE_NAME)

    @RegisterPluginHook("after_load")
    def _phook_add_requests(self) -> None:
        """Add the requests to the web plugin; a refused one is logged by it."""
        add = self.api("plugins.core.web:web.request.add")
        for name, (handler, view_only) in LayoutRequests(self.store).table().items():
            add(self.plugin_id, name, handler, view_only=view_only)
