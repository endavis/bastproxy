# Project: bastproxy
# Filename: plugins/client/ntfy/plugin/__init__.py
#
# File Description: a plugin that delivers notifications to an ntfy server
#
# By: Bast

__all__ = ["Plugin"]

from ._ntfy import NtfyPlugin as Plugin
