# Project: bastproxy
# Filename: plugins/web/plugins/libs/_requests.py
#
# File Description: the plugin requests
#
# By: Bast
"""The ``web.plugins.*`` requests: ``list``, ``get`` and ``set``."""

# Standard Library
from collections.abc import Callable
from typing import Any

from ._data import LOADER, SETTINGS, Api, json_safe, plugin_detail, plugin_list

Handler = Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
TabsFor = Callable[[str], dict[str, Any]]


def _ok(data: Any) -> dict[str, Any]:
    return {"ok": True, "data": data}


def _fail(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "code": code, "message": message}


class PluginRequests:
    """The handlers of the plugin requests, over the plugin APIs."""

    def __init__(self, api: Api, tabs: TabsFor | None = None) -> None:
        """``tabs`` makes the checked ``tabs`` node of a plugin; without it ``get`` sends none."""
        self._api = api
        self._tabs = tabs

    def table(self) -> dict[str, tuple[Handler, bool]]:
        """The requests by name, each with whether a view-only session may make it."""
        return {
            "list": (self._list, True),
            "get": (self._get, True),
            "set": (self._set, False),
        }

    def _plugin_id(self, data: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
        """The loaded plugin id in ``data["plugin"]``, or the failure to answer with."""
        plugin_id = data.get("plugin")
        if not isinstance(plugin_id, str) or not plugin_id:
            return None, _fail("bad_request", "plugin is needed")
        if plugin_id not in self._api(f"{LOADER}plugin.list.loaded")():
            return None, _fail("unknown_plugin", f"plugin {plugin_id} is not loaded")
        return plugin_id, None

    def _list(self, data: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        return _ok({"plugins": plugin_list(self._api)})

    def _get(self, data: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        plugin_id, failure = self._plugin_id(data)
        if failure or plugin_id is None:
            return failure or _fail("bad_request", "plugin is needed")
        detail = plugin_detail(self._api, plugin_id)
        if self._tabs is not None:
            detail["tabs"] = self._tabs(plugin_id)
        return _ok(detail)

    def _set(self, data: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        plugin_id, failure = self._plugin_id(data)
        if failure or plugin_id is None:
            return failure or _fail("bad_request", "plugin is needed")
        setting = data.get("setting")
        if not isinstance(setting, str) or not setting:
            return _fail("bad_request", "setting is needed")
        reset = data.get("default")
        if reset is not None and reset is not True:
            return _fail("bad_request", "default must be true")
        if reset and "value" in data:
            return _fail("bad_request", "give a value or default, not both")
        value = data.get("value")
        if not reset and not isinstance(value, str):
            return _fail("bad_request", "value must be a string, or default must be true")

        info = self._api(f"{SETTINGS}setting.info.get")(plugin_id, setting)
        secret = bool(info is not None and info.secret)

        success, lines = self._api(f"{SETTINGS}setting.set.from.user")(
            setting, None if reset else value, plugin_id, reset=bool(reset)
        )
        if not success:
            if secret:
                return _fail("invalid", f"{setting} was not changed")
            return _fail("invalid", "\n".join(lines))
        result: dict[str, Any] = {"plugin": plugin_id, "setting": setting}
        if not secret:
            result["value"] = json_safe(self._api(f"{SETTINGS}setting.get")(plugin_id, setting))
            result["message"] = "\n".join(lines)
        return _ok(result)
