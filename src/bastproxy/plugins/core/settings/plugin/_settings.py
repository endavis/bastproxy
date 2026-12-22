# Project: bastproxy
# Filename: plugins/core/settings/plugin/_settings.py
#
# File Description: settings plugin
#
# By: Bast

# Standard Library
import copy
import logging
import textwrap
from pathlib import Path
from typing import Any

from bastproxy.libs import argp

# 3rd Party
# Project
from bastproxy.libs.api import AddAPI
from bastproxy.libs.context import get_output_client
from bastproxy.libs.logger import get_logger, log_to
from bastproxy.libs.persistentdict import PersistentDict, check_serializable
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook
from bastproxy.plugins.core.commands import AddArgument, AddCommand, AddParser, CommandResult
from bastproxy.plugins.core.events import RegisterToEvent
from bastproxy.plugins.core.settings.libs._secretargs import secret_value_offset
from bastproxy.plugins.core.settings.libs._settinginfo import (
    SettingInfo,
    SettingValidationError,
    choices_error,
    stype_name,
)

logger = get_logger(__name__)


# what a secret setting shows in place of its value (#919)
SECRET_MASK = "********"  # nosec B105  # a display mask, not a password

# the old value of the event raised when a plugin's settings are first announced
INIT_OLD_VALUE = "__init__"


def _event_value(secret: bool, value: Any) -> Any:
    """Return the value to put in a setting-changed event.

    A secret setting carries the mask in place of its value (#1146). An empty
    value and the initial-announce marker stay as they are, because plugins
    compare with them. A plugin reads the real value with setting.get.
    """
    if secret and value not in ("", INIT_OLD_VALUE):
        return SECRET_MASK
    return value


def _store_and_notify(plugin: Any, plugin_id: str, setting: str, value: Any) -> bool:
    """Store a converted value, sync it, and raise the modified event.

    Shared by setting.set and setting.reset. Nothing is raised when the value
    is unchanged, the plugin is not loaded, the setting is hidden or startup
    is in progress.
    """
    old_value = plugin.api("plugins.core.settings:setting.get")(plugin_id, setting)

    if old_value == value:
        return True

    try:
        check_serializable(setting, value)
    except (TypeError, ValueError) as err:
        msg = f"{plugin_id} {setting}: value cannot be saved: {err}"
        raise SettingValidationError(msg) from err

    plugin.settings_values[plugin_id][setting] = value
    plugin.settings_values[plugin_id].sync()

    if not plugin.api("libs.plugins.loader:plugin.is.loaded")(plugin_id) or plugin.api(
        "plugins.core.settings:setting.is.hidden"
    )(plugin_id, setting):
        return True
    if plugin.api.startup:
        return True

    new_value = plugin.api("plugins.core.settings:setting.get")(plugin_id, setting)

    event_name = f"ev_{plugin_id}_var_{setting}_modified"
    secret = bool(getattr(plugin.settings_info[plugin_id][setting], "secret", False))

    if plugin.api("libs.api:api.exists")("plugins.core.events:event.raise"):
        plugin.api("plugins.core.events:event.raise")(
            event_name,
            event_args={
                "var": setting,
                "newvalue": _event_value(secret, new_value),
                "oldvalue": _event_value(secret, old_value),
            },
        )

    return True


SETTING_CHANGED_BY_USER_EVENT = "ev_plugins.core.settings_setting_changed_by_user"


class SettingsPlugin(BasePlugin):
    """The settings plugin: stores, validates and changes plugin settings."""

    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self) -> None:
        """Initialize the instance through common __init__ method."""
        # unloading it removes the settings APIs the loader and every log line need (#1128)
        self.can_reload_f = False

        # an index of visible setting names to the plugins that own them,
        # in add order. Several plugins may use the same name.
        self.settings_map: dict[str, list[str]] = {}

        # a dictionary of settings info
        # the key is the plugin_id and the value is a dictionary of settings info
        self.settings_info: dict[str, dict[str, SettingInfo]] = {}

        # a dictionary of settings values with plugin_id as key
        # the value is a PersistentDict object
        self.settings_values: dict[str, PersistentDict] = {}

    def _convert_and_validate(self, plugin_id: str, setting_info: SettingInfo, value: Any) -> Any:
        """Convert a value to the setting's type, then run its validator.

        Raises:
          ValueError if the value cannot be converted, SettingValidationError
          (a ValueError) if the validator rejects it
        """
        if self.api("libs.api:api.exists")("plugins.core.utils:value.verify"):
            value = self.api("plugins.core.utils:value.verify")(value, setting_info.stype)
        if error := choices_error(setting_info, value):
            raise SettingValidationError(error)
        validator = getattr(setting_info, "validator", None)
        if validator and (error := validator(value)):
            raise SettingValidationError(error)
        return value

    @AddAPI("setting.add", description="add a setting to a plugin")
    def _api_setting_add(
        self, plugin_id: str, setting_name: str, default: Any, stype: Any, help: str, **kwargs: Any
    ) -> None:
        """@Yplugin_id@w     = the plugin_id of the owner of the setting.

        @Ysetting_name@w  = the name of the setting
        @Ydefault@w    = the default value of the setting
        @Ystype@w      = the type of the setting
        @Yshelp@w      = the help associated with the setting
        Keyword Arguments
          @Ynocolor@w    = if True, don't parse colors when showing value
          @Yreadonly@w   = if True, can't be changed by a client
          @Yhidden@w     = if True, don't show in @Ysettings@w command
          @Ysecret@w     = if True, the value is masked as ******** everywhere on the proxy
                           and the web client is told the setting exists but never
                           its value or default
          @Yaftersetmessage@w = message to send to client after setting is changed.
          @Yvalidator@w  = optional callable taking the converted value; returns
                           None or "" if valid, else an error message string
          @Ychoices@w    = optional list of the only values the setting accepts (exact
                           match after conversion); the web client is sent the list
        """
        get_logger(self.plugin_id).debug(
            "setting %s.%s %s %s %s %s", plugin_id, setting_name, default, stype, help, kwargs
        )
        if plugin_id not in self.settings_info:
            self.settings_info[plugin_id] = {}
        if setting_name in self.settings_info[plugin_id]:
            get_logger(self.plugin_id).error(
                "setting %s.%s already exists", plugin_id, setting_name
            )
            return

        setting_info = SettingInfo(setting_name, default, help, stype, **kwargs)
        try:
            setting_info.default = self._convert_and_validate(
                plugin_id, setting_info, setting_info.default
            )
        except ValueError as err:
            get_logger(self.plugin_id).error(
                "setting %s.%s: default %r is invalid (%s)",
                plugin_id,
                setting_name,
                default,
                err,
            )
        get_logger(self.plugin_id).debug(
            "setting info %s", self.dump_object_as_string(setting_info)
        )

        if not setting_info.hidden:
            owners = self.settings_map.setdefault(setting_name, [])
            if plugin_id not in owners:
                owners.append(plugin_id)

        if plugin_id not in self.settings_values:
            data_directory = self.api(f"{plugin_id}:data.directory.get")()
            settings_file: Path = data_directory / "settingvalues.txt"
            self.settings_values[plugin_id] = PersistentDict(plugin_id, settings_file, "c")

        if setting_name in self.settings_values[plugin_id]:
            stored = self.settings_values[plugin_id][setting_name]
            try:
                converted = self._convert_and_validate(plugin_id, setting_info, stored)
            except ValueError as err:
                if setting_info.secret:
                    # the validator's message may quote the value, so it is left out too
                    get_logger(self.plugin_id).warning(
                        "%s.%s: the stored value is invalid; using the default",
                        plugin_id,
                        setting_name,
                    )
                else:
                    get_logger(self.plugin_id).warning(
                        "%s.%s: stored value %r is invalid (%s); using the default %r",
                        plugin_id,
                        setting_name,
                        stored,
                        err,
                        setting_info.default,
                    )
                self.settings_values[plugin_id][setting_name] = setting_info.default
            else:
                if converted != stored or type(converted) is not type(stored):
                    self.settings_values[plugin_id][setting_name] = converted
        else:
            self.settings_values[plugin_id][setting_name] = setting_info.default

        self.settings_info[plugin_id][setting_name] = setting_info

    @AddAPI("setting.get", description="get the value of a setting")
    def _api_setting_get(self, plugin_id: str, setting: str) -> Any:
        """Get the value of a setting.

        @Ysetting@w = the setting value to get
        @Yplugin@w = the plugin to get the setting from (optional).

        The stored value was converted and validated when it was added or set, so
        no conversion happens here. A list or dict is returned as a copy.

        Returns:
          the value of the setting, None if not found
        """
        try:
            value = self.settings_values[plugin_id][setting]
        except KeyError:
            return None
        if isinstance(value, (list, dict)):
            return copy.copy(value)
        return value

    @RegisterToEvent(event_name="ev_plugin_loaded")
    def _eventcb_settings_plugin_loaded(self) -> None:
        if event_record := self.api("plugins.core.events:event.current.record.get")():
            plugin_id = event_record["plugin_id"]
            self.api(f"{self.plugin_id}:setting.event.raise.all")(plugin_id)

    @RegisterToEvent(event_name="ev_plugin_unloaded")
    def _eventcb_settings_plugin_unloaded(self) -> None:
        if event_record := self.api("plugins.core.events:event.current.record.get")():
            plugin_id = event_record["plugin_id"]
            # a plugin that failed to load may never have added a setting
            if plugin_id in self.settings_values or plugin_id in self.settings_info:
                self.api(f"{self.plugin_id}:setting.save.for.plugin")(plugin_id)
                self.api(f"{self.plugin_id}:setting.remove.for.plugin")(plugin_id)

    @RegisterToEvent(event_name="ev_plugin_save")
    def _eventcb_settings_plugin_save(self) -> None:
        if event_record := self.api("plugins.core.events:event.current.record.get")():
            plugin_id = event_record["plugin_id"]
            self.api(f"{self.plugin_id}:setting.save.for.plugin")(plugin_id)

    @RegisterToEvent(event_name="ev_plugin_reset")
    def _eventcb_plugin_reset(self) -> None:
        if event_record := self.api("plugins.core.events:event.current.record.get")():
            plugin_id = event_record["plugin_id"]
            self.api(f"{self.plugin_id}:setting.reset")(plugin_id)
            event_record["plugins_that_acted"].append(self.plugin_id)

    @AddAPI(
        "setting.reset",
        description="reset one setting, or all settings for a plugin, to their default values",
    )
    def _api_setting_reset(self, plugin_id: str, setting: str | None = None) -> bool | None:
        """Reset settings for a plugin to their default values.

        @Yplugin_id@w  = the plugin_id of the owner of the settings
        @Ysetting@w    = the name of the setting to reset, all settings of the
                         plugin when None. The default is not validated again,
                         it was converted when the setting was added.

        Resetting all settings keeps hidden settings (such as the plugin's
        _version) unchanged, raises the modified event for each visible setting
        whose value changed, and drops stored keys that are no longer defined.

        Returns:
          with a setting, True if it was reset and False if the plugin or the
          setting is unknown. Without one, None, also for an unknown plugin.
        """
        if setting is None:
            infos = self.settings_info.get(plugin_id)
            values = self.settings_values.get(plugin_id)
            if infos is None or values is None:
                return None
            for name, info in list(infos.items()):
                if info.hidden:
                    continue
                _store_and_notify(self, plugin_id, name, info.default)
            for stale in [key for key in values if key not in infos]:
                del values[stale]
            values.sync()
            return None

        if plugin_id not in self.settings_info or setting not in self.settings_info[plugin_id]:
            return False

        return _store_and_notify(
            self, plugin_id, setting, self.settings_info[plugin_id][setting].default
        )

    @AddAPI(
        "setting.stored.remove",
        description="drop a stored value that is not a defined setting (plugin version steps)",
    )
    def _api_setting_stored_remove(self, plugin_id: str, setting: str) -> bool:
        """Drop a stored value a plugin no longer defines.

        @Yplugin_id@w  = the plugin_id of the owner of the settings
        @Ysetting@w    = the stored key to drop

        Returns:
          True if a key was dropped. False when the plugin has no stored values, the
          key is not stored, or it is a defined setting.
        """
        values = self.settings_values.get(plugin_id)
        if values is None or setting not in values:
            return False
        if setting in self.settings_info.get(plugin_id, {}):
            return False
        del values[setting]
        return True

    @AddAPI("setting.set", description="change the value of a setting")
    def _api_setting_set(self, plugin_id: str, setting: str, value: Any) -> bool:
        """Change a setting.

        @Yplugin_id@w     = the plugin_id of the owner of the setting
        @Ysetting@w    = the name of the setting to change
        @Yvalue@w      = the value to set it as. The word "default" is an
                         ordinary value, use setting.reset to reset a setting.

        Raises:
          SettingValidationError (a ValueError) if the setting's validator
          rejects the value or the value cannot be saved to the settings file;
          the old value is kept

        Returns:
          True if the value was changed, False otherwise
        """
        if plugin_id not in self.settings_info:
            return False

        if setting not in self.settings_info[plugin_id]:
            return False

        setting_info = self.settings_info[plugin_id][setting]
        if self.api("libs.plugins.loader:plugin.is.loaded")("plugins.core.utils"):
            value = self._convert_and_validate(plugin_id, setting_info, value)
        else:
            if error := choices_error(setting_info, value):
                raise SettingValidationError(error)
            if (validator := getattr(setting_info, "validator", None)) and (
                error := validator(value)
            ):
                raise SettingValidationError(error)

        return _store_and_notify(self, plugin_id, setting, value)

    @AddAPI("setting.info.get", description="get the info for a setting")
    def _api_setting_info_get(self, plugin_id: str, setting: str) -> SettingInfo | None:
        """Get the info for a setting."""
        if plugin_id not in self.settings_info:
            return None
        if setting not in self.settings_info[plugin_id]:
            return None
        info: SettingInfo = self.settings_info[plugin_id][setting]
        return info

    @AddAPI("setting.initialize.for.plugin", description="initialize the settings for a plugin")
    def _api_setting_initialize_for_plugin(self, plugin_id: str) -> None:
        """Initialize the settings for a plugin."""
        log_to(
            [self.plugin_id, plugin_id], logging.DEBUG, "initializing settings for %s", plugin_id
        )
        if plugin_id not in self.settings_info:
            self.settings_info[plugin_id] = {}

        for i in self.settings_info.get(plugin_id, {}):
            if self.api("plugins.core.settings:setting.is.hidden")(plugin_id, i):
                continue
            self.api("plugins.core.events:event.add")(
                f"ev_{plugin_id}_var_{i}_modified",
                plugin_id,
                description=[f"An event to modify the setting {i}"],
                arg_descriptions={
                    "var": "the variable that was modified",
                    "newvalue": "the new value; the mask for a secret setting, read the "
                    "real value with setting.get",
                    "oldvalue": "the old value; the mask for a secret setting",
                },
            )

    @AddAPI("setting.remove.for.plugin", description="remove the settings for a plugin")
    def _api_setting_remove_for_plugin(self, plugin_id: str) -> None:
        """Removing the settings for a plugin."""
        log_to([self.plugin_id, plugin_id], logging.DEBUG, "Removing settings for %s", plugin_id)
        for i in self.settings_info.pop(plugin_id, {}):
            if i in self.settings_map:
                owners = self.settings_map[i]
                if plugin_id in owners:
                    owners.remove(plugin_id)
                if not owners:
                    del self.settings_map[i]

        if (values := self.settings_values.pop(plugin_id, None)) is not None:
            values.close()

    @AddAPI("setting.save.for.plugin", description="save the settings for a plugin")
    def _api_setting_save_for_plugin(self, plugin_id: str) -> None:
        """Save the settings for a plugin."""
        log_to(
            [self.plugin_id, plugin_id],
            logging.DEBUG,
            "%s : Saving settings for %s",
            self.plugin_id,
            plugin_id,
        )
        if plugin_id in self.settings_values:
            self.settings_values[plugin_id].sync()

    @AddAPI("setting.list", description="get all settings for a plugin")
    def _api_setting_list(self, plugin_id: str) -> dict[str, SettingInfo]:
        """Get all settings info for a plugin."""
        infos: dict[str, SettingInfo] = self.settings_info.get(plugin_id, {})
        return infos

    @AddAPI("setting.event.raise.all", description="raise an event for all settings")
    def _api_setting_event_raise_all(self, plugin_id: str) -> None:
        """Raise an event for all settings."""
        log_to(
            [self.plugin_id, plugin_id],
            logging.DEBUG,
            "Raising events for all settings in %s",
            plugin_id,
        )
        for i in self.settings_info.get(plugin_id, {}):
            if self.api("plugins.core.settings:setting.is.hidden")(plugin_id, i):
                continue
            event_name = f"ev_{plugin_id}_var_{i}_modified"
            new_value = self.api("plugins.core.settings:setting.get")(plugin_id, i)
            secret = bool(getattr(self.settings_info[plugin_id][i], "secret", False))

            self.api("plugins.core.events:event.raise")(
                event_name,
                event_args={
                    "var": i,
                    "newvalue": _event_value(secret, new_value),
                    "oldvalue": INIT_OLD_VALUE,
                },
            )

    @AddAPI("setting.is.hidden", description="check if a plugin setting is flagged hidden")
    def _api_setting_is_hidden(self, plugin_id: str, setting: str) -> bool:
        """Check if a plugin setting is hidden."""
        info = self.settings_info.get(plugin_id, {}).get(setting)
        return bool(info.hidden) if info is not None else False

    @AddAPI("setting.map.add", description="add a setting to the settings map")
    def _api_setting_map_add(self, plugin_id: str, setting_name: str) -> None:
        """Add a setting to the settings map."""
        owners = self.settings_map.setdefault(setting_name, [])
        if plugin_id not in owners:
            owners.append(plugin_id)

    def format_setting_for_print(self, plugin_id: str, setting_name: str) -> str:
        """Format a setting for printing; a secret setting is masked (#919)."""
        setting_info = self.api(f"{self.plugin_id}:setting.info.get")(plugin_id, setting_name)
        if setting_info.secret:
            return SECRET_MASK
        value = self.api(f"{self.plugin_id}:setting.get")(plugin_id, setting_name)
        if setting_info.nocolor and isinstance(value, str):
            value = value.replace("@", "@@")
        elif setting_info.stype == "color":
            value = f"{value}{value.replace('@', '@@')}@w"
        elif setting_info.stype == "timelength":
            value = self.api("plugins.core.utils:timelength.format")(
                self.api("plugins.core.utils:value.verify")(value, "timelength")
            )

        return str(value)

    @AddAPI("setting.format", description="format a setting")
    def _api_setting_format(self, plugin_id: str, setting_name: str) -> str:
        """Format a setting."""
        val = self.api(f"{self.plugin_id}:setting.get")(plugin_id, setting_name)
        info = self.api(f"{self.plugin_id}:setting.info.get")(plugin_id, setting_name)

        if info.hidden:
            return ""

        value_column_width = 15
        help = info.help
        value_string = self.format_setting_for_print(plugin_id, setting_name)
        if info.stype == "color" and not info.secret:
            tlen = len(val)
            value_column_width = value_column_width + 3 + tlen
            help = f"{val}{help}@w"

        return f"{setting_name:<22} : {value_string:<{value_column_width}} - {help}"

    @AddAPI("setting.list.formatted", description="get all settings formatted")
    def _api_setting_list_formatted(self, plugin_id: str) -> list[str]:
        """Get all settings formatted."""
        tmsg = []
        if not self.settings_info.get(plugin_id):
            return [f"There are no settings defined in {plugin_id}"]

        for i in self.settings_info[plugin_id]:
            if formatted_setting := self.api("plugins.core.settings:setting.format")(plugin_id, i):
                tmsg.append(formatted_setting)

        return tmsg or [f"There are no settings defined in {plugin_id}"]

    @AddCommand(group="Settings", show_in_history=False)
    @AddParser(description="List all settings")
    @AddArgument(
        "search",
        help="only list settings with the included string",
        default="",
        nargs="?",
    )
    @AddArgument(
        "-p",
        "--plugin",
        help="only show settings in the specific plugin",
        default="",
        nargs="?",
    )
    def _command_list(self) -> CommandResult:
        """List all settings."""
        args = self.api("plugins.core.commands:command.current.args.get")()
        line_length = self.api("plugins.core.commands:output.line.length.get")()
        header_color = self.api("plugins.core.settings:setting.get")(
            "plugins.core.commands", "output_header_color"
        )
        loaded_plugins = self.api("libs.plugins.loader:plugin.list.loaded")()

        default_message = ["No settings found"]

        settings = {}
        if args["plugin"]:
            default_message = [f"No settings found for {args['plugin']}"]
            if self.api("libs.plugins.loader:plugin.is.loaded")(args["plugin"]):
                settings[args["plugin"]] = self.api(f"{self.plugin_id}:setting.list")(
                    args["plugin"]
                )
            else:
                return CommandResult(True, ["Plugin does not exist"])
        else:
            for plugin_id in loaded_plugins:
                settings[plugin_id] = self.api(f"{self.plugin_id}:setting.list")(plugin_id)

        if not settings:
            return CommandResult(True, ["No settings found"])

        message = [
            f"{'Plugin ID':<30} {'Setting':<22} : {'Value':<15} - Help",
            header_color + "-" * line_length + "@w",
        ]
        plugin_message = []
        for plugin_id, plugin_settings in settings.items():
            for setting_name in plugin_settings:
                if args["search"] and args["search"] not in setting_name:
                    continue
                if setting_format := self.api(f"{self.plugin_id}:setting.format")(
                    plugin_id, setting_name
                ):
                    marker = " (readonly)" if plugin_settings[setting_name].readonly else ""
                    plugin_message.append(f"{plugin_id:<30} {setting_format}{marker}")

        if not plugin_message:
            return CommandResult(True, default_message)

        message.extend(plugin_message)
        return CommandResult(True, message)

    @AddCommand(  # nosec B106  # secret_args names an API, it is not a password
        group="Settings",
        name="pset",
        show_in_history=False,
        secret_args="plugins.core.settings:setting.secret.offset.get",
    )
    @AddParser(
        formatter_class=argp.RawDescriptionHelpFormatter,
        description=textwrap.dedent(
            """
                change a setting in the plugin

                if there are no arguments or 'list' is the first argument then
                it will list the settings for the plugin

                give "" as the value to set an empty string, or --default
                to reset the setting to its default value"""
        ),
    )
    @AddArgument("name", help="the setting name", default="list", nargs="?")
    @AddArgument(
        "value",
        help='the new value of the setting, "" for an empty string',
        default=None,
        nargs="?",
    )
    @AddArgument("--default", help="reset the setting to its default value", action="store_true")
    @AddArgument("-p", "--plugin", help="the plugin of the setting", default="", nargs="?")
    def _command_settings_plugin_sets(self) -> CommandResult:
        """Command to set a plugin setting."""
        args = self.api("plugins.core.commands:command.current.args.get")()

        if args.get("default"):
            success, message = self.api(f"{self.plugin_id}:setting.set.from.user")(
                args["name"], args["value"], args["plugin"], reset=True
            )
        else:
            success, message = self.api(f"{self.plugin_id}:setting.set.from.user")(
                args["name"], args["value"], args["plugin"]
            )
        return CommandResult(success, message)

    @AddAPI(
        "setting.secret.offset.get",
        description="get where the value starts in set arguments for a secret setting",
    )
    def _api_setting_secret_offset_get(self, arg_string: str) -> int | None:
        """Return where the value starts in the arguments of ``set``/``pset``, or None.

        The value is secret when any plugin has a secret setting of that name, or no plugin
        has a setting of that name.

        @Yarg_string@w = the argument string typed after the command
        """

        def is_secret_name(name: str) -> bool:
            known = False
            for infos in self.settings_info.values():
                if (info := infos.get(name)) is not None:
                    known = True
                    if info.secret:
                        return True
            return not known

        return secret_value_offset(arg_string, is_secret_name)

    @AddAPI(
        "setting.set.from.user",
        description="validate and change a setting from user input, returning a message",
    )
    def _api_setting_set_from_user(
        self, setting_name: str, value: str | None, plugin_id: str = "", reset: bool = False
    ) -> tuple[bool, list[str]]:
        """Validate user input and change a setting.

        @Ysetting_name@w = the name of the setting to change
        @Yvalue@w        = the value to set it as, "" is an empty string
        @Yplugin_id@w    = the plugin that owns the setting, looked up from the
                           settings map when empty
        @Yreset@w        = reset the setting to its default instead, no value
                           may be given with it

        Returns:
          a tuple of (success, list of message lines to show the user)
        """
        if reset and value is not None:
            return False, ["give a value or --default, not both"]
        if not reset and value is None:
            return False, ["please specify a value, or --default to reset the setting"]

        if not self.settings_map.get(setting_name):
            return False, [f"plugin setting {setting_name} does not exist"]

        if not plugin_id:
            owners = self.settings_map[setting_name]
            if len(owners) > 1:
                return False, [
                    f"{setting_name} exists in several plugins: {', '.join(owners)}; "
                    "use -p <plugin>"
                ]
            plugin_id = owners[0]

        if not (
            setting_info := self.api("plugins.core.settings:setting.info.get")(
                plugin_id, setting_name
            )
        ):
            return False, [f"plugin setting {plugin_id} {setting_name} does not exist"]
        if setting_info.hidden:
            return False, [f"plugin setting {plugin_id} {setting_name} does not exist"]
        if setting_info.readonly:
            return False, [f"{setting_name} is a readonly setting"]

        val = value
        old_value = self.api("plugins.core.settings:setting.get")(plugin_id, setting_name)
        old_shown = self.format_setting_for_print(plugin_id, setting_name)
        try:
            if reset:
                self.api("plugins.core.settings:setting.reset")(plugin_id, setting_name)
            else:
                self.api("plugins.core.settings:setting.set")(plugin_id, setting_name, val)
            tsetting_name = self.format_setting_for_print(plugin_id, setting_name)
            changed = (
                self.api("plugins.core.settings:setting.get")(plugin_id, setting_name) != old_value
            )
            verb = "reset to its default, now" if reset else "now set to"
            tmsg = [f"{plugin_id} : {setting_name} is {verb} {tsetting_name}"]
            if setting_info.aftersetmessage:
                tmsg.extend(["\n", setting_info.aftersetmessage])
        except SettingValidationError as err:
            return False, [str(err)]
        except ValueError:
            shown = val if val else '""'
            msg = [f"Cannot convert {shown} to {stype_name(setting_info.stype)}"]
            return False, msg
        else:
            if changed:
                self._raise_changed_by_user(plugin_id, setting_name, old_shown, tsetting_name)
            return True, tmsg

    def _raise_changed_by_user(
        self, plugin_id: str, setting_name: str, old_shown: str, new_shown: str
    ) -> None:
        """Raise the event that tells other plugins a user changed a setting."""
        self.api("plugins.core.events:event.add")(
            SETTING_CHANGED_BY_USER_EVENT,
            self.plugin_id,
            description=["An event that is raised when a client changes a setting"],
            arg_descriptions={
                "plugin": "the plugin that owns the setting",
                "setting": "the setting name",
                "old": "the old value as shown to a client",
                "new": "the new value as shown to a client",
                "client_uuid": "the client that made the change, or None",
            },
        )
        self.api("plugins.core.events:event.raise")(
            SETTING_CHANGED_BY_USER_EVENT,
            event_args={
                "plugin": plugin_id,
                "setting": setting_name,
                "old": old_shown,
                "new": new_shown,
                "client_uuid": get_output_client(),
            },
        )
