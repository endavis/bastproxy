# Project: bastproxy
# Filename: plugins/_baseplugin/_base.py
#
# File Description: holds the BasePlugin class
#
# By: Bast

# Standard Library
import contextlib
import datetime
import inspect
import logging
import pprint
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

# 3rd Party
# Project
from bastproxy.libs import state as _state  # noqa: F401 # side-effect import: loading libs.state creates STATE, which registers its APIs
from bastproxy.libs.api import API, AddAPI
from bastproxy.libs.logger import get_logger, log_to
from bastproxy.libs.ownerfiles import make_owner_dir
from bastproxy.libs.scan import find_methods

from .libs._pluginhooks import RegisterPluginHook, validate_hook_name

if TYPE_CHECKING:
    from bastproxy.libs.plugins.plugininfo import PluginInfo


class Plugin:  # pylint: disable=too-many-instance-attributes
    """a base class for plugins."""

    # Set by the settings mixin's after_load hook.
    reset_f: bool

    def __init__(self, plugin_id: str, plugin_info: "PluginInfo") -> None:
        """Initialize the instance.

        The only things that should be done are:
              initializing class variables and initializing the class
              only use libs.api:api.add
              anything that needs to be done so another plugin can interact with this plugin.

        Arguments and examples:
          plugin_id : 'plugins.core.commands' - guaranteed to be unique
          plugin_info: The plugin info object
        """
        self.plugin_id = plugin_id
        self.plugin_info = plugin_info

        self.api = API(owner_id=self.plugin_id)

        self.is_reloading_f = False
        self.can_reload_f = True
        # other plugins may add commands under this one (#834)
        self.accepts_command_extensions_f = False
        self.can_reset_f = True
        self.reload_dependents_f = False

        self.attributes_to_save_on_reload: list[str] = []

        self.version_functions: dict[Any, Callable[[], Any]] = {}
        self.is_character_active_priority = None
        self.loaded_time = datetime.datetime.now(datetime.UTC)

        make_owner_dir(Path(self.plugin_info.data_directory))

        self.data: dict[str, Any] = {}

        self._dump_shallow_attrs = ["api"]

        self._process_plugin_hook("__init__")

    @RegisterPluginHook("__init__", priority=1)
    def _phook_base_init_add_apis(self) -> None:
        """Load any apis that were added in the __init__ method."""
        self.api("libs.api:api.add.for.object")(self.plugin_id, self)

    @RegisterPluginHook("__init__", priority=75)
    def _phook_base_init(self) -> None:
        self.api("libs.api:api.add.for.object")(self.plugin_id, self)

    def restore_reload_cache(self) -> None:
        """Restore the attributes saved before a reload.

        The plugin loader calls this right after the plugin is constructed, so
        the restored values replace any default set in ``__init__`` or in an
        ``__init__`` hook, whatever its priority (#124).
        """
        cache = self.api("libs.plugins.reloadutils:cache.get")(self.plugin_id)
        for item in cache:
            get_logger(self.plugin_id).debug("loading %s from cache", item)
            self.__setattr__(item, cache[item])
        self.api("libs.plugins.reloadutils:cache.remove")(self.plugin_id)

    def _process_plugin_hook(self, plugin_hook: str, **kwargs: Any) -> dict:
        """Process a loading hook.

        Raises ValueError for a hook name that is not a valid plugin hook.
        """
        validate_hook_name(plugin_hook)
        get_logger(self.plugin_id).debug("_process_plugin_hook: %s", plugin_hook)

        functions = self._get_plugin_hook_functions(self, plugin_hook)
        sorted_keys = sorted(functions.keys())
        for key in sorted_keys:
            for func in functions[key]:
                log_to(
                    [self.plugin_id, "plugin_upgrade"],
                    logging.DEBUG,
                    "phook %s calling function %s",
                    plugin_hook,
                    func.__name__,
                )
                if not kwargs:
                    func()
                else:
                    kwargs = func(**kwargs)

        return kwargs

    def _collect_plugin_hook_functions(self, obj: Any, plugin_hook: str | None = None) -> dict:
        """Collect the hook functions registered on obj.

        This is the one lookup behind both the run list and plugin.hook.list.
        Only methods whose name starts with _phook_ count, as only those run.
        Hooks that share a priority are all kept, in dir() (alphabetical) order.

        Arguments:
          obj: the object to search
          plugin_hook: limit the result to this hook name, or None for all hooks

        Returns:
          {hook name: {priority: [functions]}} with priorities in ascending order
        """
        collected: dict = {}
        for attr in find_methods(
            obj,
            lambda m: bool(getattr(m, "plugin_hooks", None)),
            name_filter=lambda n: n.startswith("_phook_"),
        ):
            # find_methods only yields methods whose ``plugin_hooks`` is truthy.
            for hook_name, priority in getattr(attr, "plugin_hooks", {}).items():
                if plugin_hook is not None and hook_name != plugin_hook:
                    continue
                collected.setdefault(hook_name, {}).setdefault(priority, []).append(attr)

        return {
            hook_name: dict(sorted(priorities.items()))
            for hook_name, priorities in collected.items()
        }

    def _get_all_plugin_hook_functions(self) -> dict:
        """Get every hook function in this plugin, as the plugin runs them.

        Returns:
          {hook name: {priority: [functions]}}
        """
        return self._collect_plugin_hook_functions(self)

    def _get_plugin_hook_functions(self, obj: Any, plugin_hook: str, recurse: bool = True) -> dict:
        """Get the functions registered to one hook.

        Returns:
          {priority: [functions]}
        """
        functions: dict[Any, Any] = self._collect_plugin_hook_functions(obj, plugin_hook).get(
            plugin_hook, {}
        )
        return functions

    # add a dump_object method that is just dumps
    # don't have to worry about importing dumper everywhere
    def dump_object_as_string(self, object: Any) -> str:
        """Dump an object as a string."""
        dumped: str = self.api("plugins.core.utils:object.dump")(object)
        return dumped

    @AddAPI("data.get", description="get the data for a specific datatype")
    def _api_data_get(self, datatype: str, plugin_id: str | None = None) -> Any:
        """Get the data of a specific type from this plugin.

        @Ydatatype@w = the datatype to get
        @Yplugin@w   = the plugin to get the data from (optional).

        Returns:
          the data for the specified datatype, None if not found
        """
        if plugin_id:
            if self.api("libs.plugins.loader:plugin.id.is.valid")(plugin_id):
                return self.api(f"{plugin_id}:data.get")(datatype)

        elif datatype in self.data:
            return self.data[datatype]

        return None

    @AddAPI("data.update", description="update the data for a specific datatype")
    def _api_data_update(self, datatype: str, newdata: Any, plugin_id: str | None = None) -> bool:
        """Get the data of a specific type from this plugin.

        @Ydatatype@w = the datatype to get
        @Yplugin@w   = the plugin to get the data from (optional).

        Returns:
          True if updated, False if not
        """
        if not plugin_id:
            self.data[datatype] = newdata
            return True

        if self.api("libs.plugins.loader:plugin.id.is.valid")(plugin_id):
            updated: bool = self.api(f"{plugin_id}:data.update")(datatype, newdata)
            return updated

        return False

    @AddAPI("data.directory.get", description="get the data directory for this plugin")
    def _api_data_directory_get(self) -> Path:
        """Get the data directory for this plugin."""
        return self.plugin_info.data_directory

    @AddAPI("plugin.reloading.set", description="set the reload flag")
    def _api_plugin_reloading_set(self) -> None:
        """Set the reload flag."""
        self.is_reloading_f = True

    @AddAPI("plugin.hook.list", description="get the plugin hooks for this plugin")
    def _api_plugin_hook_list(self) -> dict:
        """Get the plugin hooks for this plugin."""
        return self._get_all_plugin_hook_functions()

    def _find_attribute(self, attribute_name: str) -> Any:
        """Find an attribute of this plugin and dump it as a string.

        attr.some_attr_or_dict_key.child_attr_or_dict_key

        will look for any attr in the plugin and then
        search for attributes or dictionary keys that match the name
        and return the value of the last one
        """
        obj = None
        next_item = None

        items_to_get = [attribute_name] if "." not in attribute_name else attribute_name.split(".")

        obj = self

        while items_to_get:
            next_item = items_to_get.pop(0)
            # check to see if next_item is an attribute
            try:
                obj = getattr(obj, next_item)
                if not items_to_get:
                    return obj
            except AttributeError:
                # check if obj is a dict and then check both the string next_item
                # and integer next_item
                if isinstance(obj, dict):
                    key: str | int = next_item
                    if key not in obj:
                        with contextlib.suppress(ValueError):
                            key = int(next_item)
                    if key in obj:
                        obj = obj[key]
                        if not items_to_get:
                            return obj

        return None

    @AddAPI("plugin.dump", description="dump this plugin or a specific attribute to a string")
    def _api_plugin_dump(
        self, attribute_name: str, detailed: bool = False
    ) -> tuple[bool, list[str]]:
        """Dump this plugin or a specific attribute to a string.

        @Yobj@w    = the object to inspect
        @Ymethod@w = the method to inspect.

        Returns:
          the object or method
        """
        line_length = self.api("plugins.core.commands:output.line.length.get")()
        header_color = self.api("plugins.core.settings:setting.get")(
            "plugins.core.commands", "output_header_color"
        )
        header = header_color + "-" * line_length + "@x"

        if not attribute_name:
            tvars = self.dump_object_as_string(self) if detailed else pprint.pformat(vars(self))

            message = [
                header,
                "Attributes",
                header,
                tvars,
                header,
                "Methods",
                header,
                pprint.pformat(inspect.getmembers(self, inspect.ismethod)),
            ]
        else:
            attr = self._find_attribute(attribute_name)

            if not attr:
                return False, [f"Could not find attribute {attribute_name}"]

            message = []

            if detailed:
                message.extend(self.dump_object_as_string(attr).splitlines())
            else:
                message.append(pprint.pformat(attr))

            with contextlib.suppress(TypeError):
                if callable(attr):
                    message.extend((header, f"Defined in {inspect.getfile(attr)}", header, ""))
                    text_list, _ = inspect.getsourcelines(attr)
                    message.extend([i.replace("@", "@@").rstrip("\n") for i in text_list])

        return True, message

    @RegisterPluginHook("after_load", priority=90)
    def _phook_base_post_initialize_update_version(self) -> None:
        """Update plugin data.

        Arguments:
          required:
            old_plugin_version - the version in the savestate file
            new_plugin_version - the latest version from the module
        """
        old_plugin_version = self.api("plugins.core.settings:setting.get")(
            self.plugin_id, "_version"
        )

        new_plugin_version = self.plugin_info.version

        if old_plugin_version != new_plugin_version and new_plugin_version > old_plugin_version:
            for version in range(old_plugin_version + 1, new_plugin_version + 1):
                log_to(
                    [self.plugin_id, "plugin_upgrade"],
                    logging.INFO,
                    "_update_version: upgrading to version %s",
                    version,
                )
                if version in self.version_functions:
                    self.version_functions[version]()
                else:
                    log_to(
                        [self.plugin_id, "plugin_upgrade"],
                        logging.ERROR,
                        "_update_version: no function to upgrade to version %s",
                        version,
                    )

            self.api("plugins.core.settings:setting.set")(
                self.plugin_id, "_version", new_plugin_version
            )

            self.api(f"{self.plugin_id}:plugin.state.save")()

    @RegisterPluginHook("after_load", priority=91)
    def _phook_base_post_initialize_setup(self) -> None:
        """Do something after the initialize function is run."""
        # add newly created api functions, this will happen if the plugin (in its
        # initialize function) creates new objects that have apis
        # an example is the plugins.core.proxy plugin initialziing
        # new ssc objects in the initialize function
        self.api("libs.api:api.add.for.object")(self.plugin_id, self)

        if (
            self.api("plugins.core.proxy:mud.is.connected")()
            and self.api("libs.api:character.is.active")()
        ):
            self._eventcb_baseplugin_after_character_is_active()
        else:
            self.api("plugins.core.events:event.register")(
                "ev_libs.api_character_active",
                self._eventcb_baseplugin_after_character_is_active,
                prio=self.is_character_active_priority,
            )

        self.api("libs.plugins.loader:plugin.loaded.set")(self.plugin_id)

        self.api("plugins.core.events:event.add")(
            f"ev_{self.plugin_id}_loaded",
            self.plugin_id,
            description=[f"Raised when {self.plugin_id} is finished loading"],
            arg_descriptions={"None": None},
        )
        self.api("plugins.core.events:event.add")(
            f"ev_{self.plugin_id}_unloaded",
            self.plugin_id,
            description=[f"Raised when {self.plugin_id} is finished unloading"],
            arg_descriptions={"None": None},
        )

        if not self.api.startup:
            # ev_plugin_loaded first: the events plugin registers this plugin's
            # callbacks (including its own ev_<id>_loaded ones) in that handler
            self.api("plugins.core.events:event.raise")(
                "ev_plugin_loaded", event_args={"plugin_id": self.plugin_id}
            )
            self.api("plugins.core.events:event.raise")(f"ev_{self.plugin_id}_loaded")

    def _eventcb_baseplugin_disconnect(self) -> None:
        """re-register to character active event on disconnect."""
        get_logger(self.plugin_id).debug("ev_baseplugin_disconnect: baseplugin.%s", self.plugin_id)
        self.api("plugins.core.events:event.register")(
            "ev_libs.api_character_active",
            self._eventcb_baseplugin_after_character_is_active,
            prio=self.is_character_active_priority,
        )

    def _eventcb_baseplugin_after_character_is_active(self) -> None:
        """Tasks to do after character is active."""
        get_logger(self.plugin_id).debug(
            "ev_after_character_is_active: baseplugin.%s", self.plugin_id
        )
        if self.api("plugins.core.events:event.is.registered")(
            "ev_libs.api_character_active",
            self._eventcb_baseplugin_after_character_is_active,
        ):
            self.api("plugins.core.events:event.unregister")(
                "ev_libs.api_character_active",
                self._eventcb_baseplugin_after_character_is_active,
            )
        self._process_plugin_hook("character_active")

    @RegisterPluginHook("uninitialize", priority=100)
    def _phook_base_unitialize_hook(self) -> None:
        """Unitialize the plugin.

        should be the last thing done in uninitialize
        """
        # every step runs even when an earlier one raises, so the plugin never stays
        # half registered; the failures are raised together at the end (#1135)
        errors: list[Exception] = []

        def step(func: Callable[[], Any]) -> None:
            try:
                func()
            except Exception as exc:  # pylint: disable=broad-except
                errors.append(exc)

        # save the state
        step(lambda: self.api(f"{self.plugin_id}:plugin.state.save")())

        # save data for reloading
        def cache_for_reload() -> None:
            if self.is_reloading_f:
                for item in self.attributes_to_save_on_reload:
                    self.api("libs.plugins.reloadutils:cache.add")(
                        self.plugin_id, item, self.__getattribute__(item)
                    )

        step(cache_for_reload)

        step(lambda: self.api("plugins.core.events:event.raise")(f"ev_{self.plugin_id}_unloaded"))
        step(
            lambda: self.api("plugins.core.events:event.raise")(
                "ev_plugin_unloaded", event_args={"plugin_id": self.plugin_id}
            )
        )

        # remove anything out of the api
        step(lambda: self.api("libs.api:api.toplevel.remove")(self.plugin_id))

        # modules the plugin registered for the mud's Core.Supports.Set leave the union
        step(lambda: self.api("libs.net.protocols:gmcp.modules.remove.for.owner")(self.plugin_id))

        # values the plugin published for action conditions are withdrawn
        step(lambda: self.api("libs.state:state.value.remove.for.owner")(self.plugin_id))

        # telnet options the plugin owned go back to the core
        step(lambda: self.api("libs.net.protocols:telopt.unregister.for.owner")(self.plugin_id))

        if errors:
            raise ExceptionGroup("base teardown steps failed", errors)

    def uninitialize(self, _: Any = None) -> list[str]:
        """Run the uninitialize hooks, in priority order.

        A hook that raises is logged with the plugin id and does not stop the
        hooks after it, so the base teardown (priority 100) always runs (#1135).

        Returns:
          The names of the hooks that raised, empty when all succeeded.
        """
        get_logger(self.plugin_id).debug("uninitialize: running the uninitialize hooks")
        failed: list[str] = []
        functions = self._get_plugin_hook_functions(self, "uninitialize")
        for key in sorted(functions):
            for func in functions[key]:
                try:
                    func()
                except Exception:  # pylint: disable=broad-except
                    failed.append(func.__name__)
                    get_logger(self.plugin_id).exception(
                        "%s: uninitialize hook %s failed", self.plugin_id, func.__name__
                    )
        return failed

    @RegisterPluginHook("after_load", priority=1)
    def _phook_base_initialize(self) -> None:
        """Initialize the plugin, do most things here."""
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id, "_version", 1, int, "The version of the plugin", hidden=True
        )

        self.api("plugins.core.events:event.register")(
            "ev_libs.net.mud_muddisconnect", self._eventcb_baseplugin_disconnect
        )

        self.api("plugins.core.events:event.add")(
            f"ev_{self.plugin_id}_savestate",
            self.plugin_id,
            description=["An event to save the state of the plugin"],
            arg_descriptions={"None": None},
        )

        self.api("plugins.core.events:event.add")(
            f"ev_{self.plugin_id}_stats",
            self.plugin_id,
            description=["Raised by plugin.stats.get so callbacks add stats for this plugin"],
            arg_descriptions={
                "plugin_id": "The plugin id",
                "stats": "dict of section name to stats section; callbacks add sections",
            },
        )

    def initialize(self) -> None:
        self._process_plugin_hook("after_load")

    @AddAPI("plugin.state.save", "Save the state of the plugin")
    def _api_plugin_state_save(self) -> None:
        """Save the state of the plugin."""
        self._process_plugin_hook("save")
        self.api("plugins.core.events:event.raise")(f"ev_{self.plugin_id}_savestate")
        self.api("plugins.core.events:event.raise")(
            "ev_plugin_save", event_args={"plugin_id": self.plugin_id}
        )

    @AddAPI("plugin.stats.get", "get stats for this plugin")
    def _api_plugin_stats_get(self) -> dict[str, dict[str, Any]]:
        """Get stats for this plugin.

        Raises ev_<plugin_id>_stats, then ev_plugin_stats, with the same stats dict.
        Callbacks add sections: a section name mapped to a dict with a showorder list.
        """
        stats: dict[str, dict[str, Any]] = {}
        event_args: dict[str, Any] = {"plugin_id": self.plugin_id, "stats": stats}

        for event_name in (f"ev_{self.plugin_id}_stats", "ev_plugin_stats"):
            processed_event = self.api("plugins.core.events:event.raise")(
                event_name, event_args=dict(event_args)
            )
            if processed_event is not None:
                stats = processed_event.event_data["stats"]
                event_args["stats"] = stats

        return stats

    @AddAPI("plugin.reset", "reset the plugin")
    def _api_plugin_reset(self) -> Any:
        """Reset the plugin."""
        processed_event = self.api("plugins.core.events:event.raise")(
            "ev_plugin_reset",
            event_args={"plugin_id": self.plugin_id, "plugins_that_acted": []},
        )

        if processed_event is None:
            return []

        return processed_event.event_data["plugins_that_acted"]
