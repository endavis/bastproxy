# Project: bastproxy
# Filename: plugins/test/cookbook/__init__.py
#
# File Description: the working examples behind docs/plugin-cookbook.md
#
# By: Bast
"""The examples in the plugin cookbook (#935).

``docs/plugin-cookbook.md`` copies code from this plugin. ``tests/test_plugin_cookbook.py`` fails
when a code block in the page is not found in the plugin source.
"""

# these 4 are required
PLUGIN_NAME = "Plugin cookbook"
PLUGIN_PURPOSE = "the working examples behind the plugin cookbook"
PLUGIN_AUTHOR = "Bast"
PLUGIN_VERSION = 1
