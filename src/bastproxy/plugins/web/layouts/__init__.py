# Project: bastproxy
# Filename: plugins/web/layouts/__init__.py
#
# File Description: a plugin that stores named web client layouts
#
# By: Bast
"""Stores named web client layouts on the proxy, so they follow the user to every browser.

A layout is a JSON object the web client writes; this plugin checks its size and that it is JSON
and does not read it otherwise. The client reaches it with the ``web.layouts.*`` socket requests
(``list``, ``load``, ``save``, ``rename``, ``delete`` and ``default``); see `docs/web/layouts.md`.
"""

# these 4 are required
PLUGIN_NAME = "Web layouts"
PLUGIN_PURPOSE = "store named web client layouts on the proxy"
PLUGIN_AUTHOR = "Bast"
PLUGIN_VERSION = 1

# plugins that must be loaded (and initialized) before this one
PLUGIN_DEPENDENCIES = ["plugins.core.web"]
