# Project: bastproxy
# Filename: plugins/core/triggers/plugin/_conditions.py
#
# File Description: the GMCP conditions of a trigger, re-exported from libs
#
# By: Bast
"""GMCP conditions for triggers.

The code lives in ``bastproxy.libs.conditions``, shared with the actions plugin. This
module keeps the names the triggers plugin and its tests import.
"""

# First Party
from bastproxy.libs.conditions import Condition, check, parse_conditions, resolve

__all__ = ["Condition", "check", "parse_conditions", "resolve"]
