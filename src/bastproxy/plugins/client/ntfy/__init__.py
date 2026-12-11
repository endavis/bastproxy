# Project: bastproxy
# Filename: plugins/client/ntfy/__init__.py
#
# File Description: a plugin that delivers notifications to an ntfy server
#
# By: Bast
"""Delivers notifications to an ntfy topic, the first notify backend (#591)."""

# these 4 are required
PLUGIN_NAME = "Ntfy"
PLUGIN_PURPOSE = "send notifications to a phone through ntfy"
PLUGIN_AUTHOR = "Bast"
PLUGIN_VERSION = 1

# plugins that must be loaded (and initialized) before this one
PLUGIN_DEPENDENCIES = ["plugins.core.commands", "plugins.core.notify"]
