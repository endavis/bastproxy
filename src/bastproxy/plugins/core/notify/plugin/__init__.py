# Project: bastproxy
# Filename: plugins/core/notify/plugin/__init__.py
#
# File Description: a plugin that routes notifications to the registered backends
#
# By: Bast

__all__ = ["Plugin"]

from ._notify import NotifyPlugin as Plugin
