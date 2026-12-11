# Project: bastproxy
# Filename: plugins/core/settings/libs/_settinginfo.py
#
# File Description: info class for settings
#
# By: Bast
# Standard Library
from typing import Any

# 3rd Party
# Project
from bastproxy.libs.logger import register_secret_setting


def stype_name(stype: Any) -> str:
    """Return a readable name for a setting type (a class or a string like "color")."""
    return str(getattr(stype, "__name__", stype))


class SettingValidationError(ValueError):
    """Raised when a setting's validator rejects a value."""


class SettingInfo:
    def __init__(self, name: str, default: Any, help: str, stype: Any, **kwargs: Any) -> None:
        self.name = name
        self.default = default
        self.help = help
        self.stype = stype

        self.nocolor = kwargs.get("nocolor", False)
        self.readonly = kwargs.get("readonly", False)
        self.hidden = kwargs.get("hidden", False)
        # a secret setting's value is masked as ******** on the proxy and its value and
        # default are never given to the web client (#919)
        self.secret = kwargs.get("secret", False)
        if self.secret:
            register_secret_setting(name)
        self.aftersetmessage = kwargs.get("aftersetmessage", "")
        # optional callable taking the converted value; returns None or "" when
        # the value is valid, or an error message string when it is not
        self.validator = kwargs.get("validator")
        # optional list of the only values the setting accepts (exact match after
        # conversion); None means any value
        choices = kwargs.get("choices")
        self.choices: list[Any] | None = None if choices is None else list(choices)


def choices_error(info: SettingInfo, value: Any) -> str:
    """Return an error message when value is not one of the setting's choices, else "".

    The message does not repeat the value, so a secret value is never echoed.
    """
    choices = getattr(info, "choices", None)
    if choices is None or value in choices:
        return ""
    return "the value must be one of: " + ", ".join(str(choice) for choice in choices)
