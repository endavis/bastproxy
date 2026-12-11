# Project: bastproxy
# Filename: plugins/core/notify/__init__.py
#
# File Description: a plugin that routes notifications to the registered backends
#
# By: Bast
"""Routes a notification to every backend that registered (#591)."""

# these 4 are required
PLUGIN_NAME = "Notify"
PLUGIN_PURPOSE = "send a notification through the registered backends"
PLUGIN_AUTHOR = "Bast"
PLUGIN_VERSION = 1

# plugins that must be loaded (and initialized) before this one
PLUGIN_DEPENDENCIES = ["plugins.core.commands"]
