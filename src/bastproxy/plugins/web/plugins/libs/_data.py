# Project: bastproxy
# Filename: plugins/web/plugins/libs/_data.py
#
# File Description: builds the plugin data the web client gets
#
# By: Bast
"""Builds the plugin list, one plugin's detail and the topic snapshot from plugin APIs.

Every function takes ``api``, a function that returns an API by its full name, so the data comes
only through APIs and the functions run against a stub.
"""

# Standard Library
import argparse
import json
import sys
from collections.abc import Callable
from typing import Any

Api = Callable[[str], Any]

LOADER = "libs.plugins.loader:"
SETTINGS = "plugins.core.settings:"
COMMANDS = "plugins.core.commands:"


def json_safe(value: Any) -> Any:
    """``value`` when it is JSON, else its text."""
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError):
        return str(value)
    return value


def type_name(stype: Any) -> str:
    """A readable name for a setting type, a class or a text such as ``color``."""
    return str(getattr(stype, "__name__", stype))


def plugin_entry(api: Api, plugin_id: str) -> dict[str, Any]:
    """The list entry of a loaded plugin."""
    info = api(f"{LOADER}plugin.info.get")(plugin_id)
    instance = api(f"{LOADER}plugin.instance.get")(plugin_id)
    can_reload = bool(instance is not None and instance.can_reload_f)
    return {
        "id": plugin_id,
        "name": info.name,
        "short_name": info.short_name,
        "package": info.package,
        "version": info.version,
        "purpose": info.purpose,
        "can_reload": can_reload,
        "can_unload": can_reload and not info.is_required,
    }


def plugin_list(api: Api) -> list[dict[str, Any]]:
    """The entries of the loaded plugins, sorted by id."""
    loaded = sorted(api(f"{LOADER}plugin.list.loaded")())
    return [plugin_entry(api, plugin_id) for plugin_id in loaded]


def visible_settings(api: Api, plugin_id: str) -> dict[str, Any]:
    """The settings of a plugin that are not hidden, by name."""
    infos = api(f"{SETTINGS}setting.list")(plugin_id)
    return {name: info for name, info in sorted(infos.items()) if not info.hidden}


def setting_entry(api: Api, plugin_id: str, name: str, info: Any) -> dict[str, Any]:
    """One setting; a secret one has no value and no default."""
    entry: dict[str, Any] = {
        "name": name,
        "type": type_name(info.stype),
        "help": info.help,
        "readonly": bool(info.readonly),
        "secret": bool(info.secret),
        "choices": None if info.choices is None else [json_safe(c) for c in info.choices],
    }
    if not info.secret:
        entry["value"] = json_safe(api(f"{SETTINGS}setting.get")(plugin_id, name))
        entry["default"] = json_safe(info.default)
    return entry


def _action_help(parser: argparse.ArgumentParser, action: argparse.Action) -> str:
    """The help of an argument with ``%(default)s`` and the like expanded."""
    text = action.help or ""
    params = dict(vars(action), prog=parser.prog)
    for key in list(params):
        if params[key] is argparse.SUPPRESS:
            del params[key]
    for key, value in params.items():
        if hasattr(value, "__name__"):
            params[key] = value.__name__
    if params.get("choices") is not None:
        params["choices"] = ", ".join(str(choice) for choice in params["choices"])
    try:
        return text % params
    except (KeyError, ValueError, TypeError):
        return text


def argument_entries(parser: argparse.ArgumentParser) -> list[dict[str, Any]]:
    """The arguments of a command, without ``-h`` and those with suppressed help.

    The commands plugin adds its own ``-h/--help`` as a ``store_true`` action, not an
    ``argparse._HelpAction``, so a help switch is recognised by its option strings too.
    """
    entries: list[dict[str, Any]] = []
    for action in parser._actions:
        if isinstance(action, argparse._HelpAction):
            continue
        if {"-h", "--help"} & set(action.option_strings):
            continue
        if action.help is argparse.SUPPRESS:
            continue
        default = None if action.default is argparse.SUPPRESS else json_safe(action.default)
        nargs = action.nargs if isinstance(action.nargs, str | int) else None
        entries.append(
            {
                "name": action.dest,
                "flags": list(action.option_strings),
                "help": _action_help(parser, action),
                "required": bool(action.required),
                "default": default,
                "nargs": nargs,
                "choices": (
                    None
                    if action.choices is None
                    else [json_safe(choice) for choice in action.choices]
                ),
            }
        )
    return entries


def command_entries(api: Api, plugin_id: str) -> list[dict[str, Any]]:
    """The commands of a plugin, sorted by name; the ``default`` one is left out."""
    data = api(f"{COMMANDS}command.data.get")(plugin_id)
    entries: list[dict[str, Any]] = []
    for name in sorted(data):
        if name == "default":
            continue
        command = data[name]
        entries.append(
            {
                "name": name,
                "command": command.full_cmd,
                "group": command.group,
                "short_help": command.short_help,
                "description": (command.arg_parser.description or "").strip(),
                "arguments": argument_entries(command.arg_parser),
            }
        )
    return entries


def plugin_help(api: Api, plugin_id: str) -> str:
    """The documentation text of the plugin package, as its ``help`` command shows it."""
    info = api(f"{LOADER}plugin.info.get")(plugin_id)
    module = sys.modules.get(info.package_import_location)
    return (module.__doc__ or "").strip() if module is not None else ""


def plugin_detail(api: Api, plugin_id: str) -> dict[str, Any]:
    """The help, settings and commands of a loaded plugin."""
    return {
        "plugin": plugin_entry(api, plugin_id),
        "help": plugin_help(api, plugin_id),
        "settings": [
            setting_entry(api, plugin_id, name, info)
            for name, info in visible_settings(api, plugin_id).items()
        ],
        "commands": command_entries(api, plugin_id),
    }


def snapshot(api: Api) -> dict[str, Any]:
    """The topic data: the plugins and the values of their visible, non-secret settings."""
    plugins = plugin_list(api)
    settings: dict[str, dict[str, Any]] = {}
    for entry in plugins:
        plugin_id = entry["id"]
        values = {
            name: json_safe(api(f"{SETTINGS}setting.get")(plugin_id, name))
            for name, info in visible_settings(api, plugin_id).items()
            if not info.secret
        }
        if values:
            settings[plugin_id] = values
    return {"plugins": plugins, "settings": settings}
