# Project: bastproxy
# Filename: plugins/web/layouts/plugin/__init__.py
#
# File Description: exports the plugin class
#
# By: Bast

__all__ = ["Plugin"]

from ._layouts import LayoutsPlugin as Plugin
