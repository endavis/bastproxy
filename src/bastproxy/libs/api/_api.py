# Project: bastproxy
# Filename: libs/api/_api.py
#
# File Description: create an api for use by plugins and modules
#
# By: Bast
"""Module for creating an API for use by plugins and modules.

This module provides the `API` class, which allows for the creation and management
of an API that can be used by plugins and modules. It includes methods for adding,
removing, and querying API functions, as well as tracking API usage statistics.

Key Components:
    - API: A class that provides an API for plugins and modules.
    - Methods for adding, removing, and querying API functions.
    - Utility methods for handling API function calls and tracking statistics.

Features:
    - Dynamic addition and removal of API functions.
    - Management of instance-specific and class-wide API functions.
    - Tracking and logging of API function calls and usage statistics.
    - Support for events related to the API state.

Usage:
    - Instantiate the `API` class to create an API object.
    - Use the `add` method to add functions to the API.
    - Query the API using the `get` and `has` methods.
    - Remove API functions using the `remove` method.
    - Track API usage statistics and details using provided methods.

Classes:
    - `API`: Represents a class that provides an API for plugins and modules.

"""

# Standard Library
import contextlib
import functools
import logging
import types
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

from bastproxy.libs.exceptions import APINotFoundError
from bastproxy.libs.logger import get_logger, log_to
from bastproxy.libs.scan import find_methods

from ._apiitem import APIItem

# Third Party
# Project
from ._apistats import STATS_MANAGER
from ._builtins import BUILTIN_APIS, BUILTIN_TOPLEVEL, InstanceAPIs
from ._functools import get_caller_owner_id

logger = get_logger(__name__)

APILOCATION = BUILTIN_TOPLEVEL


class API:  # sourcery skip: upper-camel-case-classes
    """Provide an API for plugins and modules.

    This class allows for the creation and management of an API that can be used
    by plugins and modules. It includes methods for adding, removing, and querying
    API functions, as well as tracking API usage statistics.

    """

    # where the main api resides
    _class_api: ClassVar[dict[str, APIItem]] = {}

    # the basepath that the proxy was run from, will be dynamically set in
    # bastproxy.py
    BASEPATH: Path = Path()
    BASEHOMEPATH: Path = Path()
    BASEDATAPATH: Path = Path()
    BASEDATAPLUGINPATH: Path = Path()
    BASEDATALOGPATH: Path = Path()
    BASEPLUGINPATH: Path = Path()

    LOG_IN_UTC_TZ: bool = True

    # a flag to show that bastproxy is starting up
    startup: bool = False

    # a flag to suppress console output (logs still go to file)
    quiet_mode: bool = False

    # a flag to show that bastproxy is shutting down
    shutdown: bool = False

    # the proxy start time, will be dynamically set in bastproxy.py
    proxy_start_time: datetime | None = None

    # the regex to use to split commands, the seperator is configured in
    # the proxy plugin
    command_split_regex: str | None = None

    # the configured command separator, set by the proxy plugin with the regex
    command_separator: str = "|"

    # flag to set the character active flag for connecting.
    # set this after the mud has been connected to and
    # is available for active commands to be sent
    is_character_active: bool = False

    def __init__(self, owner_id: str | None = None) -> None:
        """Initialize the API instance.

        This method initializes the API instance by setting up instance-specific
        attributes and adding default API callables to the instance.

        Args:
            owner_id: The identifier of the owner of this API instance.

        Returns:
            None

        Raises:
            None

        """
        self.log_level: int = logging.DEBUG

        # the format for the time
        self.time_format: str = "%a %b %d %Y %H:%M:%S %Z"

        # this is the parent of the API, couild be a plugin or a module
        self.owner_id: str = owner_id or "unknown"

        # apis that have been added to this specific instance. The libs.api
        # built-ins come from a class-level table (BUILTIN_APIS) and are bound
        # on first use (#199), so nothing is bound or registered here
        self._instance_api: InstanceAPIs = InstanceAPIs(self)

    def _api_api_add_for_object(self, toplevel: str, item: Any) -> None:
        """Add APIs for an object to a top-level API.

        This method adds all API callables found in the given object to the specified
        top-level API. It logs the addition of each API callable and ensures that
        callables are not added multiple times.

        Args:
            toplevel: The top-level API to which the callables should be added.
            item: The object containing the API callable to add.

        Returns:
            None

        Raises:
            None

        """
        log_to(
            [__name__, toplevel], self.log_level, "_api_api_add_for_object: %s %s", item, toplevel
        )
        api_functions = self.get_api_functions_in_object(item)
        log_to(
            [__name__, toplevel],
            self.log_level,
            "_api_api_add_for_object: %s:%s has %s api functions",
            toplevel,
            item,
            len(api_functions),
        )
        if api_functions:
            names = [item.__name__ for item in api_functions]
            log_to(
                [__name__, toplevel], self.log_level, "_api_api_add_for_object names = %r", names
            )
            for func in api_functions:
                if toplevel not in func.api["addedin"]:  # type: ignore
                    func.api["addedin"][toplevel] = []  # type: ignore
                api_name = func.api["name"].format(**func.__self__.__dict__)  # type: ignore
                if api_name not in func.api["addedin"][toplevel]:  # type: ignore
                    log_to(
                        [__name__, toplevel],
                        self.log_level,
                        "Adding API %s:%s with %s",
                        toplevel,
                        api_name,
                        func.__name__,
                    )
                    description = func.api["description"].format(  # type: ignore
                        **func.__self__.__dict__
                    )
                    instance = func.api["instance"]  # type: ignore
                    added = self(f"{APILOCATION}:api.add")(
                        toplevel,
                        api_name,
                        func,
                        description=description,
                        instance=instance,
                    )
                    # record only class APIs that add accepted, so a refused
                    # add can be retried (#209)
                    if not instance and added:
                        func.api["addedin"][toplevel].append(api_name)  # type: ignore
                else:
                    log_to(
                        [__name__, toplevel],
                        self.log_level,
                        "API %s:%s already added",
                        toplevel,
                        api_name,
                    )

    def get_api_functions_in_object(
        self, base: Any, recurse: bool = True
    ) -> list[types.MethodType]:
        """Get API functions in an object.

        This method retrieves all API callables found in the given object. It can
        optionally recurse into nested objects to find additional API callables.

        Args:
            base: The object to search for API callables.
            recurse: Whether to recurse into nested objects.

        Returns:
            A list of API callables found in the object.

        Raises:
            None

        """
        if not recurse and base == self:
            return []
        return find_methods(
            base,
            lambda m: m.__name__.startswith("_api_") and hasattr(m, "api"),
            recurse=recurse,
            descend_into=lambda attr: attr != self,
        )

    def add_events(self) -> None:
        """Add events related to the character's active state.

        This method adds event to the API that are related to the character's
        active state. These events can be used to notify other parts of the
        system when the character becomes active or inactive.

        Args:
            None

        Returns:
            None

        Raises:
            None

        """
        self("plugins.core.events:event.add")(
            "ev_libs.api_character_active",
            APILOCATION,
            description=("An event for when the character is active and ready for commands"),
            arg_descriptions={"is_character_active": "The state of the is_character_active flag"},
        )
        self("plugins.core.events:event.add")(
            "ev_libs.api_character_inactive",
            APILOCATION,
            description=("An event for when the character is inactive and not ready for commands"),
            arg_descriptions={"is_character_active": "The state of the is_character_active flag"},
        )

    def _api_character_is_active(self) -> bool:
        """Return the is_character_active flag.

        This method returns the current state of the is_character_active flag,
        indicating whether the character is active and ready for commands.

        Args:
            None

        Returns:
            The state of the is_character_active flag.

        Raises:
            None

        """
        return self.is_character_active

    def _api_character_active_set(self, flag: bool) -> None:
        """Set the is_character_active flag.

        This method sets the is_character_active flag to the given value and raises
        events to notify other parts of the system about the change in the character's
        active state.

        Args:
            flag: The new state of the is_character_active flag.

        Returns:
            None

        Raises:
            None

        """
        self.__class__.is_character_active = flag

        if flag:
            self("plugins.core.events:event.raise")(
                "ev_libs.api_character_active",
                event_args={"is_character_active": self.is_character_active},
                calledfrom=APILOCATION,
            )
        else:
            self("plugins.core.events:event.raise")(
                "ev_libs.api_character_inactive",
                event_args={"is_character_active": self.is_character_active},
                calledfrom=APILOCATION,
            )

    def _api_data_get(self, api_name: str, base: bool = False) -> APIItem | None:
        """Return the data for an API.

        This method retrieves the data associated with the specified API name. It
        checks both the instance-specific and class-wide APIs to find the requested
        data.

        Args:
            api_name: The name of the API to retrieve data for.
            base: Whether to retrieve data from the base class API.

        Returns:
            The APIItem associated with the specified API name, or None if not found.

        Raises:
            None

        """
        if api_name in self._instance_api and not base:
            return self._instance_api[api_name]
        if api_name in self._class_api:
            return self._class_api[api_name]

        return None

    def add(
        self,
        top_level_api: str,
        name: str,
        tfunction: Callable,
        instance: bool = False,
        force: bool = False,
        description: str = "",
    ) -> bool:
        """Add a function to the API.

        This method adds a callable to the API, either to the instance-specific API
        or the class-wide API. It ensures that callables are not added multiple times
        unless forced.

        Args:
            top_level_api: The top-level API to which the callable should be added.
            name: The name of the callable to add.
            tfunction: The callable to add to the API.
            instance: Whether to add the callable to the instance-specific API.
            force: Whether to force the addition of the callable, overwriting existing
                callables if necessary.
            description: A description of the callable being added.

        Returns:
            True if the callable was added, or the same callable was already
            registered under that name. False if a different callable already
            exists under that name and force is not set (an error is logged and
            the existing callable is kept).

        Raises:
            None

        """
        full_api_name: str = f"{top_level_api}:{name}"

        api_item = APIItem(full_api_name, tfunction, self.owner_id, description=description)

        if instance:
            return self._api_instance(api_item, force)

        if api_item.full_api_name in self._class_api:
            if api_item.tfunction == self._class_api[api_item.full_api_name].tfunction:
                return True
            if force:
                api_item.overwritten_api = self._class_api[full_api_name]
                self._class_api[full_api_name] = api_item
            else:
                added_in = self._class_api[api_item.full_api_name].owner_id
                log_to(
                    [__name__, self.owner_id],
                    logging.ERROR,
                    "libs.api:api.add - %s already exists from plugin %s",
                    api_item.full_api_name,
                    added_in,
                )
                return False
        else:
            self._class_api[api_item.full_api_name] = api_item

        return True

    def _api_instance(self, api_item: APIItem, force: bool = False) -> bool:
        """Add a callable to the instance-specific API.

        This method adds an APIItem to the instance-specific API. It ensures that
        the callable represented by the APIITem is not added multiple times unless
        forced.

        Args:
            api_item: The APIItem representing the callable to add.
            force: Whether to force the addition of the callable, overwriting
            existing callables if necessary.

        Returns:
            True if the callable was added successfully, False otherwise.

        Raises:
            None

        """
        if api_item.full_api_name in self._instance_api:
            if api_item.tfunction == self._instance_api[api_item.full_api_name].tfunction:
                return True

            if force:
                api_item.overwritten_api = self._instance_api[api_item.full_api_name]
                api_item.instance = True
                self._instance_api[api_item.full_api_name] = api_item
            else:
                log_to(
                    [__name__, api_item.owner_id],
                    logging.ERROR,
                    "libs.api:instance - %s already exists from plugin: %s",
                    api_item.full_api_name,
                    api_item.owner_id,
                )

                return False

        else:
            api_item.instance = True
            self._instance_api[api_item.full_api_name] = api_item

        return True

    # find the caller of this api
    def _api_caller_owner_get(self, ignore_owner_list: list[str] | None = None) -> str:
        """Get the plugin on the top of the frame stack.

        This method retrieves the owner identifier of the caller at the top of the
        frame stack, ignoring any owners specified in the ignore_owner_list.

        Args:
            ignore_owner_list: A list of owner identifiers to ignore.

        Returns:
            The owner identifier of the caller at the top of the frame stack.

        Raises:
            None

        """
        return get_caller_owner_id(ignore_owner_list)

    def _api_function_owner_get(self, tcallable: Callable) -> str:
        """Get the owner ID of the object that owns the function.

        A bound method of an object with a ``plugin_id`` is owned by that plugin.
        Otherwise the owner is the ``owner_id`` of the registered API item whose
        function is ``tcallable``, which is how library APIs resolve.

        Args:
            tcallable: The callable whose owner ID is to be retrieved.

        Returns:
            The owner ID, or ``unknown`` when none can be found.

        Raises:
            None

        """
        unwrapped: Any = tcallable
        while isinstance(unwrapped, functools.partial):
            unwrapped = unwrapped.func
        owner_self = getattr(unwrapped, "__self__", None)
        plugin_id = getattr(owner_self, "plugin_id", None)
        if plugin_id:
            return str(plugin_id)
        for registry in (self._instance_api, self._class_api):
            for api_item in registry.values():
                if api_item.tfunction == unwrapped and api_item.owner_id:
                    return api_item.owner_id
        return "unknown"

    def _api_api_toplevel_remove(self, top_level_api: str) -> None:
        """Remove a top-level API.

        This method removes all API callables associated with the specified top-level
        API from both the instance-specific and class-wide APIs. It ensures that
        callables are properly cleaned up and logs the removal process.

        Args:
            top_level_api: The top-level API to remove.

        Returns:
            None

        Raises:
            None

        """
        log_to(
            [__name__, top_level_api],
            logging.DEBUG,
            "libs.api:api.toplevel.remove - %s",
            top_level_api,
        )
        api_toplevel = f"{top_level_api}:"

        removed_funcs = self._toplevel_funcs(top_level_api)
        class_keys = [item for item in self._class_api if item.startswith(api_toplevel)]
        log_to(
            [__name__, top_level_api],
            logging.DEBUG,
            "libs.api:api.toplevel.remove class api - class_keys =%r",
            class_keys,
        )
        for i in class_keys:
            # clean up decorated functions so that subclasses APIs can be reloaded
            # this affects apis that are part of a subclass, such as the baseplugin APIs
            self._discard_addedin(self._class_api[i].tfunction, top_level_api)
            del self._class_api[i]

        instance_keys = [item for item in self._instance_api if item.startswith(api_toplevel)]
        log_to(
            [__name__, top_level_api],
            logging.DEBUG,
            "libs.api:api.toplevel.remove instance api - instance_keys =%r",
            instance_keys,
        )
        for i in instance_keys:
            self._discard_addedin(self._instance_api[i].tfunction, top_level_api)
            del self._instance_api[i]
        self._prune_toplevel_leftovers(top_level_api, removed_funcs)

    def _toplevel_funcs(self, top_level_api: str) -> list[Callable]:
        """Collect the functions registered under a top-level API.

        Args:
            top_level_api: The top-level API whose functions to collect.

        Returns:
            The functions of every class and instance API key that starts with
            ``"<top_level_api>:"``.

        Raises:
            None

        """
        api_toplevel = f"{top_level_api}:"
        funcs: list[Callable] = [
            item.tfunction for key, item in self._class_api.items() if key.startswith(api_toplevel)
        ]
        funcs.extend(
            item.tfunction
            for key, item in self._instance_api.items()
            if key.startswith(api_toplevel)
        )
        return funcs

    def _prune_toplevel_leftovers(self, top_level_api: str, removed_funcs: list[Callable]) -> None:
        """Remove what a removed top-level API left behind.

        Removing the keys of a top-level API leaves three things: its statistics,
        its entry in each function's shared ``addedin`` dict, and any API it
        force-overrode in another top-level. This prunes all three.

        Args:
            top_level_api: The top-level API that was removed.
            removed_funcs: The functions that were registered under it, taken
                before its keys were deleted.

        Returns:
            None

        Raises:
            None

        """
        api_toplevel = f"{top_level_api}:"

        # statistics are keyed by full API name, a reload starts from zero
        for key in [k for k in STATS_MANAGER.stats if k.startswith(api_toplevel)]:
            del STATS_MANAGER.stats[key]

        # the addedin dict is shared per function, drop this toplevel's entry
        for func in removed_funcs:
            func_api = getattr(func, "api", None)
            if isinstance(func_api, dict):
                addedin = func_api.get("addedin")
                if isinstance(addedin, dict):
                    addedin.pop(top_level_api, None)

        # undo force-overrides this owner made in another top-level; the owner's own
        # API object registers the libs.api built-ins under its id, so skip those
        builtin_prefix = f"{APILOCATION}:"
        for registry in (self._class_api, self._instance_api):
            for key in [
                k
                for k, item in registry.items()
                if not k.startswith((api_toplevel, builtin_prefix))
                and item.owner_id == top_level_api
            ]:
                restore: APIItem | None = registry[key].overwritten_api
                while restore is not None and restore.owner_id == top_level_api:
                    restore = restore.overwritten_api
                if restore is None:
                    del registry[key]
                else:
                    registry[key] = restore

    @staticmethod
    def _discard_addedin(func: Any, top_level_api: str) -> None:
        """Remove a function's name from its ``api["addedin"]`` list, if present.

        Instance APIs are never recorded in ``addedin``, and functions added with
        ``api.add`` may carry no ``api`` metadata, so a missing entry is not an error.

        Args:
            func: The callable stored in the API item.
            top_level_api: The top-level API being removed.

        Returns:
            None

        Raises:
            None

        """
        api_meta = getattr(func, "api", None)
        if not isinstance(api_meta, dict):
            return
        added = api_meta.get("addedin", {}).get(top_level_api)
        if not added:
            return
        try:
            api_name = api_meta["name"].format(**func.__self__.__dict__)
        except (AttributeError, KeyError, IndexError):
            return
        if api_name in added:
            added.remove(api_name)

    def get(self, api_location: str, get_class: bool = False) -> APIItem:
        """Get a callable from the API.

        This method retrieves a callable from the API based on the specified
        API location. It checks both the instance-specific and class-wide APIs
        to find the requested callable.

        Args:
            api_location: The location of the API to retrieve.
            get_class: Whether to retrieve the callable from the class-wide API.

        Returns:
            The callable associated with the specified API location.

        Raises:
            APINotFoundError: If the API location is not found in the API.

        """
        # check overloaded api, then the libs.api built-ins from the class-level
        # table, which are bound to this object on first use (#199)
        if not get_class:
            instance_api = self._instance_api
            instance_item = instance_api._items.get(api_location)
            if instance_item is None and api_location in BUILTIN_APIS:
                instance_item = instance_api.get(api_location)
            if instance_item is not None:
                return instance_item

        # check api
        if class_item := self._class_api.get(api_location):
            return class_item

        msg = f"{self.owner_id} : {api_location} is not in the api"
        raise APINotFoundError(msg)

    __call__ = get

    def _api_api_list_in_toplevel(self, parent_api: str) -> list[str]:
        """Return a list of APIs in a top-level API.

        This method retrieves a list of all API callables that are part of the
        specified top-level API. It checks both the instance-specific and class-wide
        APIs to find the relevant callables.

        Args:
            parent_api: The top-level API to search for child APIs.

        Returns:
            A list of API names that are part of the specified top-level API.

        Raises:
            None

        """
        if parent_api[-1] != ":":
            parent_api += ":"

        tkeys = sorted(self._class_api.keys())
        api_data: list[str] = [
            full_api_name[len(parent_api) :]
            for full_api_name in tkeys
            if full_api_name.startswith(parent_api)
        ]
        tkeys = sorted(self._instance_api.keys())
        for full_api_name in tkeys:
            if full_api_name.startswith(parent_api):
                api_data.append(full_api_name[len(parent_api) :])

        return list(set(api_data))

    def _api_api_exists(self, api_location: str) -> bool:
        """Check if an API location exists.

        This method checks whether the specified API location exists in the API.
        It verifies the presence of the API location in both the instance-specific
        and class-wide APIs.

        Args:
            api_location: The location of the API to check.

        Returns:
            True if the API location exists, False otherwise.

        Raises:
            None

        """
        try:
            api_item = self.get(api_location)
        except APINotFoundError:
            return False

        if not api_item:
            return False

        # return False for apis in plugins that have not been instantiated
        return bool(
            not self("libs.plugins.loader:plugin.id.is.valid")(api_item.owner_id)
            or self("libs.plugins.loader:plugin.is.instantiated")(api_item.owner_id)
        )

    def _api_api_detail_get(
        self,
        api_location: str,
        stats_by_plugin: bool = False,
        stats_by_caller: str = "",
        show_function_code: bool = False,
    ) -> list[str]:
        """Return the detail of an API item.

        This method retrieves detailed information about the specified API item,
        including its class and instance details, and optionally its usage statistics
        and function code.

        Args:
            api_location: The location of the API Item to retrieve details for.
            stats_by_plugin: Whether to include usage statistics by plugin.
            stats_by_caller: Whether to include usage statistics by caller.
            show_function_code: Whether to include the function code in the details.

        Returns:
            A list of strings containing the detailed information about the API item.

        Raises:
            None

        """
        tmsg: list[str] = []
        api_class = None
        api_instance = None

        if ":" not in api_location:
            tmsg.append(f"{api_location} is not a : api format")
            return tmsg

        if api_location:
            with contextlib.suppress(KeyError):
                api_class = self._class_api[api_location]

            with contextlib.suppress(KeyError):
                api_instance = self._instance_api[api_location]

            if not api_class and not api_instance:
                tmsg.append(f"{api_location} is not in the api")
                return tmsg

            if api_class:
                tmsg.extend(("Class API", "============"))
                tmsg.extend(api_class.detail(show_function_code=show_function_code))

            if api_instance:
                tmsg.extend(("Instance API", "============"))
                tmsg.extend(api_instance.detail(show_function_code=show_function_code))

            if stats_by_plugin or stats_by_caller:
                tmsg.extend(self.format_stats(api_location, stats_by_plugin, stats_by_caller))

        else:
            tmsg.append(f"{api_location} is not in the api")

        return tmsg

    def format_stats(
        self, api_location: str, stats_by_plugin: bool, stats_by_caller: str
    ) -> list[str]:
        """Format the statistics for an API location.

        This method formats the statistics for the specified API location, including
        overall statistics and statistics for specific callers if requested.

        Args:
            api_location: The location of the API to format statistics for.
            stats_by_plugin: Whether to include usage statistics by plugin.
            stats_by_caller: The caller identifier to include usage statistics for.

        Returns:
            A list of strings containing the formatted statistics.

        Raises:
            None

        """
        api_data = self._api_data_get(api_location)

        if not api_data or not api_data.stats:
            return []

        tmsg: list[str] = []

        if stats_by_plugin:
            self._stats_overall(tmsg, api_data)
        if stats_by_caller:
            self._stats_for_specific_caller(tmsg, stats_by_caller, api_data)
            # tmsg.extend(
            #     f"{i or 'unknown':<65}: {api_data.stats.detailed_calls[i]}"
            #     for i in stats_keys
            # )
        return tmsg

    def _stats_for_specific_caller(
        self, tmsg: list[str], stats_by_caller: str, api_data: APIItem
    ) -> None:
        """Format statistics for a specific caller.

        This method formats the statistics for a specific caller, including the
        number of times the caller has invoked the API. It generates a table
        representation of the statistics for easy viewing.

        Args:
            tmsg: The list to which the formatted statistics will be appended.
            stats_by_caller: The caller identifier to include usage statistics for.
            api_data: The API data containing the statistics.

        Returns:
            None

        Raises:
            None

        """
        stats_keys = [k for k in api_data.stats.detailed_calls if k.startswith(stats_by_caller)]
        stats_keys = sorted(stats_keys)
        stats_caller_data = [
            {"caller": i, "count": api_data.stats.detailed_calls[i]} for i in stats_keys
        ]
        stats_caller_columns = [
            {"name": "Caller", "key": "caller", "width": 20},
            {"name": "Count", "key": "count", "width": 11},
        ]
        tmsg.extend(
            [
                "",
                *self("plugins.core.utils:table.format")(
                    f"Stats for {stats_by_caller} (Unique Callers: {len(stats_keys)})",
                    stats_caller_data,
                    stats_caller_columns,
                ),
            ]
        )

    def _stats_overall(self, tmsg: list[str], api_data: APIItem) -> None:
        """Format overall statistics for an API location.

        This method formats the overall statistics for the specified API location,
        including the total number of calls and a breakdown of calls by caller.
        It generates a table representation of the statistics for easy viewing.

        Args:
            tmsg: The list to which the formatted statistics will be appended.
            api_data: The API data containing the statistics.

        Returns:
            None

        Raises:
            None

        """
        stats_keys = sorted(api_data.stats.calls_by_caller.keys())
        stats_caller_data = [
            {"caller": i, "count": api_data.stats.calls_by_caller[i]} for i in stats_keys
        ]
        stats_caller_columns = [
            {"name": "Caller", "key": "caller", "width": 20},
            {"name": "Count", "key": "count", "width": 11},
        ]
        tmsg.extend(
            [
                "",
                *self("plugins.core.utils:table.format")(
                    f"Callers (Total Calls {api_data.stats.count})",
                    stats_caller_data,
                    stats_caller_columns,
                ),
            ]
        )

    def get_top_level_api_list(self, top_level_api: str) -> list[str]:
        """Get a list of APIs in a top-level API.

        This method retrieves a list of all API callables that are part of the
        specified top-level API. It checks both the instance-specific and class-wide
        APIs to find the relevant callables.

        Args:
            top_level_api: The top-level API to search for child APIs.

        Returns:
            A list of API names that are part of the specified top-level API.

        Raises:
            None

        """
        api_data: list[str] = [i for i in self._class_api if i.startswith(top_level_api)]
        for i in self._instance_api:
            if i.startswith(top_level_api):
                api_data.append(i)

        return list(set(api_data))

    def get_full_api_list(self) -> list[str]:
        """Get a list of all APIs.

        This method retrieves a list of all API callables, including both
        instance-specific and class-wide APIs.

        Args:
            None

        Returns:
            A list of all API names.

        Raises:
            None

        """
        api_data: list[str] = []
        api_data.extend(self._class_api.keys())
        api_data.extend(self._instance_api.keys())

        return sorted(set(api_data))

    def _api_data_list(self, top_level_api: str = "") -> list[dict]:
        """Return a dict of API data.

        This method retrieves a dictionary containing data for all API callables,
        either for a specified top-level API or for all APIs if no top-level API
        is specified. The data includes the top-level API name, the API name,
        the full API name, the number of times the API has been called, and the
        description of the API.

        Args:
            top_level_api: The top-level API to retrieve data for.

        Returns:
            A list of dictionaries containing data for each API callable.

        Raises:
            None

        """
        all_api_data: list[dict[str, Any]] = []
        api_data = (
            self.get_top_level_api_list(top_level_api)
            if top_level_api
            else self.get_full_api_list()
        )
        for i in api_data:
            toplevel, api_name = i.split(":", 1)
            if item_data := self._api_data_get(i):
                all_api_data.append(
                    {
                        "toplevel": toplevel,
                        "name": api_name,
                        "full_api_name": i,
                        "called_count": item_data.count,
                        "description": " ".join(item_data.description),
                    }
                )

        all_api_data.sort(key=lambda x: x["full_api_name"])
        return all_api_data

    def _api_api_list_formatted(self, top_level_api: str = "") -> list[str]:
        """Return a formatted list of functions in an API.

        This method retrieves a list of all API callables, either for a specified
        top-level API or for all APIs if no top-level API is specified. The list
        includes the API name, the number of times the API has been called, and
        the description of the API.

        Args:
            top_level_api: The top-level API to retrieve functions for.

        Returns:
            A list of strings containing the formatted list of functions in the API.

        Raises:
            None

        """
        tmsg: list[str] = []
        api_data = (
            self.get_top_level_api_list(top_level_api)
            if top_level_api
            else self.get_full_api_list()
        )

        api_data.sort()

        # libs.api runs before the proxy plugin loads, so fall back to the full 50 columns
        rule_width = 50
        if self("libs.api:api.exists")("plugins.core.proxy:line.length.get"):
            rule_width = min(50, self("plugins.core.proxy:line.length.get")())

        top_levels: list[str] = []
        for i in api_data:
            toplevel, _ = i.split(":", 1)
            if toplevel not in top_levels:
                if top_levels:
                    tmsg.append("@B" + "-" * rule_width + "@w")
                top_levels.append(toplevel)
                tmsg.extend((f"@G{toplevel:<10}@w", "@B" + "-" * rule_width + "@w"))

            if item_data := self._api_data_get(i):
                tmsg.extend(
                    (
                        f"   @C{i:<60}@w : called {item_data.count} times @w",
                        f"        {item_data.description[0] if item_data.description else ''}@w",
                    )
                )
        return tmsg
