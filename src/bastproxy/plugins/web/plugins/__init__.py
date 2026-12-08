# Project: bastproxy
# Filename: plugins/web/plugins/__init__.py
#
# File Description: a plugin that serves plugin information to the web client
#
# By: Bast
"""Serves the plugins, their settings, commands and help as data for the web client.

The client reaches it with the ``web.plugins.list``, ``web.plugins.get`` and ``web.plugins.set``
socket requests and the ``web.plugins.state`` data topic, which pushes a change to open clients;
see `docs/web/plugins.md`. A plugin adds a view tab to its window with
``plugins.web.plugins:tab.add`` and removes it with ``tab.remove``; ``get`` sends the tabs, with an
API tab first. A setting flagged ``secret`` is listed without its value.
"""

# these 4 are required
PLUGIN_NAME = "Web plugins"
PLUGIN_PURPOSE = "serve plugin settings, commands and help to the web client"
PLUGIN_AUTHOR = "Bast"
PLUGIN_VERSION = 1

# plugins that must be loaded (and initialized) before this one
PLUGIN_DEPENDENCIES = ["plugins.core.web", "plugins.core.settings", "plugins.core.commands"]
