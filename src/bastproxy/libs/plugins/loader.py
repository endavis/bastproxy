# Project: bastproxy
# Filename: libs/plugins/loader.py
#
# File Description: holds the plugin loading mechanics
# and plugin info
#
# By: Bast
"""Module for managing and loading plugins with tracking capabilities.

This module provides the `PluginLoader` class, which allows for the management and
loading of plugins. It includes methods for loading, unloading, reloading, and
tracking the state of plugins, making it a valuable tool for managing plugin-based
applications.

Key Components:
    - PluginLoader: A class that manages the loading and unloading of plugins.
    - PluginIdMatch: The package and plugin ids that `plugin.id.match` found.
    - Methods for loading, unloading, reloading, and tracking plugins.
    - Utility methods for handling plugin dependencies and state.

Features:
    - Automatic loading and unloading of plugins.
    - Management of plugin dependencies and state.
    - Notification system for tracking plugin changes and errors.
    - Comprehensive logging of plugin operations and errors.

Usage:
    - Instantiate PluginLoader to create an object that manages plugins.
    - Use `load_plugins_on_startup` to load core and client plugins on startup.
    - Load, unload, and reload plugins using provided methods.
    - Access plugin information and state through provided methods.

Plugin sources, searched in this order (bundled wins any collision):
    - bundled: the plugins shipped in ``bastproxy.plugins``.
    - user: ``$BASTPROXY_HOME/plugins``. Each package folder imports under its own
      name; a folder that cannot (not an identifier, a bundled or installed name)
      stays under the ``userplugins`` import root, and one that would shadow a
      stdlib or third-party module is refused.
    - installed: packages registered in the ``bastproxy.plugins`` entry-point
      group of the running environment.

Classes:
    - `PluginLoader`: Represents a class that manages the loading and unloading of
        plugins.

"""

# Standard Library
import datetime
import importlib.util
import keyword
import logging
import sys
import traceback
import weakref
from collections.abc import Iterable, KeysView
from dataclasses import dataclass
from functools import partial
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from types import ModuleType
from typing import Any, Literal

from bastproxy.libs import packageversion

# 3rd Party
# Project
from bastproxy.libs.api import API, AddAPI
from bastproxy.libs.logger import get_logger, log_to
from bastproxy.libs.plugins import imputils
from bastproxy.libs.plugins.dependency import PluginDependencyResolver
from bastproxy.libs.plugins.pluginid import PluginId
from bastproxy.libs.plugins.plugininfo import PluginInfo
from bastproxy.plugins._baseplugin import BasePlugin

logger = get_logger(__name__)

USER_PLUGIN_IMPORT_ROOT = "userplugins"
PLUGIN_ID_PREFIX = "plugins."
ENTRY_POINT_GROUP = "bastproxy.plugins"
INSTALLED_SOURCE = "installed"
API_OWNER = "libs.plugins.loader"
# public event name third-party plugins may subscribe to; keep byte-identical
POST_STARTUP_EVENT = "ev_bastproxy.libs.plugins.loader_post_startup_plugins_loaded"


def plugin_module_names(package_import_location: str) -> list[str]:
    """Return the sys.modules names of a plugin package and everything under it.

    The result is a snapshot, so callers may delete entries while iterating it.
    """
    return [
        name
        for name in list(sys.modules)
        if name == package_import_location or name.startswith(f"{package_import_location}.")
    ]


def installed_plugin_search_paths(
    eps: Iterable[EntryPoint] | None = None,
) -> list[dict[str, Path | str]]:
    """Return one plugin search path per usable ``bastproxy.plugins`` entry point.

    The entry name sets the package part of the plugin IDs, and the entry value
    names the importable package that holds the plugin folders. An entry that is
    not an identifier, fails to import, or is not a regular package is logged as
    an error and skipped.

    Args:
        eps: The entry points to use. Defaults to the installed
            ``bastproxy.plugins`` group.

    Returns:
        The search path dicts, sorted by entry name.

    """
    if eps is None:
        eps = entry_points(group=ENTRY_POINT_GROUP)
    paths: list[dict[str, Path | str]] = []
    for ep in sorted(eps, key=lambda e: e.name):
        if not ep.name.isidentifier():
            logger.error(
                "Installed plugin entry point %r not loaded: the name is not a valid identifier",
                ep.name,
            )
            continue
        try:
            module = ep.load()
        except Exception:
            logger.exception(
                "Installed plugin entry point %r (%s) not loaded: import failed",
                ep.name,
                ep.value,
            )
            continue
        module_file = getattr(module, "__file__", None)
        if not isinstance(module, ModuleType) or not hasattr(module, "__path__") or not module_file:
            logger.error(
                "Installed plugin entry point %r (%s) not loaded: it is not a regular package",
                ep.name,
                ep.value,
            )
            continue
        paths.append(
            {
                "path": Path(module_file).parent,
                "import_prefix": f"{module.__name__}.",
                "id_prefix": f"{PLUGIN_ID_PREFIX}{ep.name}.",
                "source": INSTALLED_SOURCE,
            }
        )
    return paths


def reloadable_plugin_module_names(package_import_location: str) -> list[str]:
    """Return the plugin's sys.modules names, minus modules that set CANRELOAD = False."""
    return [
        name
        for name in plugin_module_names(package_import_location)
        if getattr(sys.modules[name], "CANRELOAD", True)
    ]


@dataclass(slots=True)
class PluginIdMatch:
    """The result of the ``plugin.id.match`` API.

    Attributes:
        package: The matched package id, or ``""`` when no package matched.
        plugin: The matched plugin id, or ``""`` when the input named no plugin
            or no loaded plugin matched.

    """

    package: str = ""
    plugin: str = ""


class PluginLoader:
    """Manage the loading and unloading of plugins."""

    def __init__(self) -> None:
        """Initialize the PluginLoader.

        This method sets up the initial state of the PluginLoader, including
        initializing the API, setting up weak references to modules, and
        preparing the plugin information dictionary.

        Args:
            None

        Returns:
            None

        Raises:
            None

        """
        self.api = API(owner_id=API_OWNER)

        self.weak_references_to_modules: dict[str, weakref.ref[ModuleType]] = {}

        self.plugins_info: dict[str, PluginInfo] = {}
        self.base_plugin_dir = API.BASEPLUGINPATH
        packaged_plugins = Path(__file__).resolve().parents[2] / "plugins"
        # bundled plugins come first so they win any collision with a user plugin
        self.plugin_search_paths: list[dict[str, Path | str]] = []
        if packaged_plugins.exists():
            self.plugin_search_paths.append(
                {
                    "path": packaged_plugins,
                    "import_prefix": "bastproxy.plugins.",
                    "id_prefix": PLUGIN_ID_PREFIX,
                    "source": "bundled",
                }
            )
        self.plugin_search_paths.append(
            {
                "path": self.base_plugin_dir,
                "import_prefix": f"{USER_PLUGIN_IMPORT_ROOT}.",
                "id_prefix": PLUGIN_ID_PREFIX,
                "source": "user",
            }
        )
        self.plugin_search_paths.extend(installed_plugin_search_paths())

        self.api("libs.api:api.add.for.object")(API_OWNER, self)

    @AddAPI(
        "plugin.module.list.stale",
        description="get all stale plugin modules in memory",
    )
    def _api_plugin_module_list_stale(self) -> KeysView[str]:
        """Get all stale plugin modules in memory.

        This method retrieves all plugin modules that are currently in memory but
        have not been loaded.

        Args:
            None

        Returns:
            KeysView[str]: A view object that contains a list of keys of unloaded
                plugins.

        Raises:
            None

        """
        return self.weak_references_to_modules.keys()

    def remove_weakref(
        self, weakref_obj: weakref.ReferenceType[Any], module_import_path: str
    ) -> None:
        """Remove a weak reference to a module.

        This method removes a weak reference to a module from the internal dictionary
        of weak references. It logs the removal of the stale module and deletes the
        reference if the module is no longer valid.

        Args:
            weakref_obj: The weak reference object pointing to the module.
            module_import_path: The import path of the module to remove.

        Returns:
            None

        Raises:
            None

        """
        old_object = weakref_obj()
        if not old_object and not self.api.shutdown:
            logger.info("garbage collect stale module %s", module_import_path)
            if module_import_path in self.weak_references_to_modules:
                del self.weak_references_to_modules[module_import_path]

    @AddAPI(
        "plugin.list.not.loaded",
        description="get a list of plugins that are not loaded",
    )
    def _api_plugin_list_not_loaded(self) -> list[str]:
        """Get a list of plugins that are not loaded.

        This method retrieves a list of plugins that are currently not loaded by
        comparing the list of all plugins with the list of loaded plugins.

        Args:
            None

        Returns:
            A sorted list of plugin IDs that are not loaded.

        Raises:
            None

        """
        self.update_all_plugin_information()

        all_plugins_by_id = list(self.plugins_info.keys())

        loaded_plugins_by_id = self.api("libs.plugins.loader:plugin.list.loaded")()

        pdiff = set(all_plugins_by_id) - set(loaded_plugins_by_id)

        return sorted(pdiff)

    @AddAPI("plugin.list", description="get all plugins")
    def _api_plugin_list(self) -> KeysView[str]:
        """Get all plugins.

        This method retrieves all plugins currently managed by the PluginLoader.

        Args:
            None

        Returns:
            A view object that contains a list of all plugin IDs.

        Raises:
            None

        """
        return self.plugins_info.keys()

    @AddAPI("plugin.info.get", description="get the plugin info for a plugin")
    def _api_plugin_info_get(self, plugin_id: str) -> PluginInfo:
        """Get the plugin info for a plugin.

        This method retrieves the plugin information for a given plugin ID from the
        internal dictionary of plugins.

        Args:
            plugin_id: The ID of the plugin to retrieve information for.

        Returns:
            The information object for the specified plugin.

        Raises:
            KeyError: If the plugin ID is not found in the plugins_info dictionary.

        """
        return self.plugins_info[plugin_id]

    @AddAPI("plugin.exists", description="check if a plugin exists")
    def _api_plugin_exists(self, plugin_id: str) -> bool:
        """Check if a plugin exists.

        This method checks if a plugin with the given ID exists in the internal
        dictionary of plugins.

        Args:
            plugin_id: The ID of the plugin to check.

        Returns:
            True if the plugin exists, False otherwise.

        Raises:
            None

        """
        return plugin_id in self.plugins_info

    @AddAPI(
        "plugin.file.list.changed",
        description=("get the list of files that have changed since loading for a plugin"),
    )
    def _api_plugin_file_list_changed(self, plugin: str) -> list[dict]:
        """Get the list of files that have changed since loading for a plugin.

        This method retrieves a list of files that have changed since the plugin was
        loaded. It helps in tracking modifications to the plugin files.

        Args:
            plugin: The plugin for which to get the list of changed files.

        Returns:
            A list of dictionaries containing information about the changed files.

        Raises:
            KeyError: If the plugin is not found in the plugins_info dictionary.

        """
        return self.plugins_info[plugin].get_changed_files()

    @AddAPI(
        "plugin.file.list.invalid",
        description=("get the list of files that have invalid python syntax for a plugin"),
    )
    def _api_plugin_file_list_invalid(self, plugin: str) -> list[dict]:
        """Get the list of files that have invalid Python syntax for a plugin.

        This method retrieves a list of files that have invalid Python syntax since
        the plugin was loaded. It helps in identifying syntax errors in the plugin
        files.

        Args:
            plugin: The plugin for which to get the list of invalid Python files.

        Returns:
            A list of dictionaries containing information about the invalid Python
            files.

        Raises:
            KeyError: If the plugin is not found in the plugins_info dictionary.

        """
        return self.plugins_info[plugin].get_invalid_python_files()

    @AddAPI("plugin.list.loaded", description="get the list of loaded plugins")
    def _api_plugin_list_loaded(self) -> list[str]:
        """Get the list of loaded plugins.

        This method retrieves a list of plugins that are currently loaded by
        checking the runtime information of each plugin.

        Args:
            None

        Returns:
            A list of plugin IDs that are currently loaded.

        Raises:
            None

        """
        return [
            plugin_info.plugin_id
            for plugin_info in self.plugins_info.values()
            if plugin_info.runtime_info.is_loaded
        ]

    @AddAPI("package.list", description="get the list of packages")
    def _api_package_list(self, active_only: bool = False) -> list[str]:
        """Get the list of packages.

        This method retrieves a list of packages managed by the PluginLoader. If
        `active_only` is True, only packages with loaded plugins are included.

        Args:
            active_only: A flag indicating whether to include only active packages.

        Returns:
            A list of package names.

        Raises:
            None

        """
        if active_only:
            packages = [
                plugin_info.package
                for plugin_info in self.plugins_info.values()
                if plugin_info.runtime_info.is_loaded
            ]
        else:
            packages = [plugin_info.package for plugin_info in self.plugins_info.values()]

        return list(set(packages))

    def _top_level_package_names(self) -> list[str]:
        """The top-level modules of the plugin packages that have loaded plugins.

        The bundled ``bastproxy`` package and the synthetic ``userplugins`` root are left
        out: the proxy version covers the first and the second is not a package.
        """
        names = {
            plugin_info.package_import_location.split(".", maxsplit=1)[0]
            for plugin_info in self.plugins_info.values()
            if plugin_info.runtime_info.is_loaded
        }
        names.discard("")
        names.discard("bastproxy")
        names.discard(USER_PLUGIN_IMPORT_ROOT)
        return sorted(names)

    def _warm_package_versions(self) -> None:
        """Work out the package versions now, so git never runs while a client connects."""
        try:
            packageversion.package_entries(self._top_level_package_names())
        except Exception:
            logger.exception("could not read the plugin package versions")

    @AddAPI(
        "package.version.list",
        description="get the name, version and url of each loaded plugin package",
    )
    def _api_package_version_list(self) -> list[dict[str, str]]:
        """Get the versions of the plugin packages that have loaded plugins.

        A package is an installed plugin package or a user plugin package imported under
        its own name. It is listed when its top-level module defines ``__version__`` as a
        string; ``__title__`` and ``__url__`` (``https`` only) are optional. Bundled
        plugins are not listed.

        Returns:
            A list of ``{"name", "version", "url"?}`` records, sorted by name.

        """
        return packageversion.package_entries(self._top_level_package_names())

    @AddAPI(
        "plugin.list.in.package",
        description="get the list of plugins in a package that have been loaded",
    )
    def _api_plugin_list_in_package(self, package: str) -> list[str]:
        """Get the list of plugins in a package that have been loaded.

        This method retrieves a list of plugins that belong to a specified package
        and have been loaded.

        Args:
            package: The package for which to get the list of loaded plugins.

        Returns:
            A list of plugin IDs that belong to the specified package and are loaded.

        Raises:
            None

        """
        return [
            plugin_id
            for plugin_id in self.api("libs.plugins.loader:plugin.list.loaded")()
            if self.plugins_info[plugin_id].package == package
        ]

    @AddAPI("plugin.instance.get", description="get a loaded plugin instance")
    def _api_plugin_instance_get(self, plugin_name: str | BasePlugin) -> BasePlugin | None:
        """Get a loaded plugin instance.

        This method retrieves the instance of a loaded plugin based on the provided
        plugin name. If the plugin name is valid and the plugin is loaded, the
        instance is returned. If the plugin name is already an instance of
        BasePlugin, it is returned directly.

        Args:
            plugin_name: The name of the plugin to retrieve the instance for.

        Returns:
            The instance of the loaded plugin, or None if the plugin is not found.

        Raises:
            None

        """
        plugin_instance = None

        if isinstance(plugin_name, str):
            if (
                plugin_name in self.plugins_info
                and self.plugins_info[plugin_name].runtime_info.is_loaded
            ):
                plugin_instance = self.plugins_info[plugin_name].runtime_info.plugin_instance
        elif isinstance(plugin_name, BasePlugin):
            plugin_instance = plugin_name

        if not plugin_instance and not self.api.startup:
            logger.debug(
                "api_plugin_instance_get - plugin not found: %s", plugin_name, stack_info=True
            )

        return plugin_instance

    @AddAPI("plugin.id.is.valid", description="check if a str is a plugin id")
    def _api_plugin_id_is_valid(self, plugin_id: str) -> bool:
        """Check if a string is a plugin ID.

        This method checks if a given string is a valid plugin ID by looking it up
        in the internal dictionary of plugins.

        Args:
            plugin_id: The string to check if it is a plugin ID.

        Returns:
            True if the string is a plugin ID, False otherwise.

        Raises:
            None

        """
        return plugin_id in self.plugins_info

    @AddAPI("plugin.is.loaded", description="check if a plugin is loaded")
    def _api_plugin_is_loaded(self, pluginname: str) -> bool:
        """Check if a plugin is loaded.

        This method checks if a plugin with the given name is currently loaded by
        verifying its runtime information.

        Args:
            pluginname: The name of the plugin to check.

        Returns:
            True if the plugin is loaded, False otherwise.

        Raises:
            None

        """
        if pluginname in self.plugins_info:
            return self.plugins_info[pluginname].runtime_info.is_loaded

        return False

    @AddAPI("plugin.is.instantiated", description="check if a plugin has an instance")
    def _api_plugin_is_instantiated(self, pluginname: str) -> bool:
        """Check if a plugin has an instance.

        This method checks if a plugin with the given name has an instance
        created and stored in the internal dictionary of plugins.

        Args:
            pluginname: The name of the plugin to check.

        Returns:
            True if the plugin has an instance, False otherwise.

        Raises:
            None

        """
        if pluginname in self.plugins_info:
            return bool(self.plugins_info[pluginname].runtime_info.plugin_instance)

        return False

    def _installed_import_names(self) -> set[str]:
        """Return the entry names and top-level import names of installed plugin packages.

        Returns:
            The names, taken from the installed search paths already built.

        """
        names: set[str] = set()
        for search in self.plugin_search_paths:
            if search.get("source") != "installed":
                continue
            id_prefix = str(search["id_prefix"])
            entry = id_prefix.removeprefix(PLUGIN_ID_PREFIX).rstrip(".")
            if entry:
                names.add(entry)
            names.add(str(search["import_prefix"]).split(".", maxsplit=1)[0])
        return names

    def _classify_user_folder(
        self, folder: Path, installed_names: set[str]
    ) -> Literal["own", "userplugins", "refused"]:
        """Decide how a user plugin package folder is imported.

        Args:
            folder: The package folder in the user plugin directory.
            installed_names: Names of installed plugin packages.

        Returns:
            ``own`` to import under the folder's name, ``userplugins`` to keep it under
            the synthetic root, or ``refused`` when the name shadows another module.

        """
        name = folder.name
        if (
            not name.isidentifier()
            or keyword.iskeyword(name)
            or imputils.is_plugin(str(folder / "__init__.py"))
            or name in installed_names
            or self._is_bundled_package_name(name)
        ):
            return "userplugins"
        if imputils.is_registered_package_root(name):
            return "own"
        try:
            spec = importlib.util.find_spec(name)
        except (ImportError, ValueError) as exc:
            logger.error(
                "User plugin package %s not loaded: its name cannot be checked (%s)", name, exc
            )
            return "refused"
        if spec is not None:
            logger.error(
                "User plugin package %s not loaded: its name is already importable (%s)",
                name,
                spec.origin,
            )
            return "refused"
        return "own"

    @staticmethod
    def _is_bundled_package_name(name: str) -> bool:
        """Check whether ``bastproxy.plugins.<name>`` is a bundled package.

        Args:
            name: The folder name.

        Returns:
            True if the bundled package exists.

        """
        try:
            return importlib.util.find_spec(f"bastproxy.plugins.{name}") is not None
        except (ImportError, ValueError):
            return False

    def _accept_plugins(
        self,
        scan: imputils.DiscoveryResult,
        import_prefix: str,
        id_prefix: str,
        source: str,
        seen: dict[str, dict[str, Any]],
        bundled_packages: set[str],
        result: imputils.DiscoveryResult,
    ) -> None:
        """Add a scan's plugins to the result, refusing collisions.

        Args:
            scan: The scan of one folder or search path.
            import_prefix: The prefix the scan used for import names.
            id_prefix: The prefix to put on plugin IDs.
            source: The plugin source (bundled, user or installed).
            seen: Accepted plugins by plugin ID.
            bundled_packages: Packages provided by bundled plugins, updated here.
            result: The overall result to add to.

        """
        result.errors.update(scan.errors)
        result.packages.extend(scan.packages)

        for p in scan.plugins:
            plugin_id = PluginId(
                id_prefix + p["package_import_location"].removeprefix(import_prefix)
            )
            p["plugin_id"] = plugin_id
            package = plugin_id.package
            winner = seen.get(plugin_id)
            if source != "bundled" and (package in bundled_packages or winner is not None):
                if winner is not None and winner["source"] == "user" and source == "installed":
                    logger.warning(
                        "Installed plugin %s not loaded: user plugin %s overrides %s",
                        p["package_import_location"],
                        winner["package_import_location"],
                        plugin_id,
                    )
                elif winner is not None and winner["source"] == "installed":
                    logger.error(
                        "Installed plugin %s not loaded: %s is already provided by %s",
                        p["package_import_location"],
                        plugin_id,
                        winner["package_import_location"],
                    )
                else:
                    logger.error(
                        "%s plugin %s not loaded: %s collides with a bundled plugin or package",
                        source.capitalize(),
                        p["package_import_location"],
                        plugin_id,
                    )
                continue
            p["source"] = source
            seen[plugin_id] = p
            if source == "bundled":
                bundled_packages.add(package)
            result.plugins.append(p)

    def _discover_user_plugins(
        self,
        search_path: Path,
        import_prefix: str,
        id_prefix: str,
        seen: dict[str, dict[str, Any]],
        bundled_packages: set[str],
        result: imputils.DiscoveryResult,
    ) -> None:
        """Discover the user plugins, one package folder at a time.

        Args:
            search_path: The user plugin directory.
            import_prefix: The ``userplugins.`` prefix for folders kept under the root.
            id_prefix: The prefix to put on plugin IDs.
            seen: Accepted plugins by plugin ID.
            bundled_packages: Packages provided by bundled plugins.
            result: The overall result to add to.

        """
        search_path.mkdir(parents=True, exist_ok=True)
        imputils.register_import_root(import_prefix.rstrip("."), search_path)
        installed_names = self._installed_import_names()
        folders = sorted(
            p for p in search_path.iterdir() if p.is_dir() and (p / "__init__.py").is_file()
        )
        for folder in folders:
            name = folder.name
            route = self._classify_user_folder(folder, installed_names)
            if route == "refused":
                continue
            if route == "own":
                try:
                    imputils.register_package_root(name, folder)
                except Exception:
                    logger.exception("User plugin package %s not loaded: its import failed", name)
                    result.errors[name] = sys.exc_info()
                    continue
                scan = imputils.find_packages_and_plugins(folder, f"{name}.")
                # the walk starts below the folder, so record the package itself
                scan.packages.insert(0, {"package_id": name, "fullpath": folder})
                prefix = f"{name}."
                ids = f"{id_prefix}{name}."
                self._accept_plugins(scan, prefix, ids, "user", seen, bundled_packages, result)
            else:
                scan = imputils.find_packages_and_plugins(
                    search_path, import_prefix, include={name}
                )
                self._accept_plugins(
                    scan, import_prefix, id_prefix, "user", seen, bundled_packages, result
                )

    def _discover_plugins(self) -> imputils.DiscoveryResult:
        """Search every plugin search path and return the plugins and import errors.

        Plugin IDs are rewritten from the import location with the search path's
        ``id_prefix``. A user or installed plugin whose package matches a bundled package is
        refused with an error log and the bundled plugin is kept. A user plugin
        overrides an installed plugin with the same ID (warning); between
        installed plugins the first entry name wins (error). Each user package
        folder imports under its own name unless that name is unusable (see
        `_classify_user_folder`).

        Returns:
            A `DiscoveryResult` with the discovered plugins, the packages found and
            the import errors by package name.

        """
        result = imputils.DiscoveryResult()
        bundled_packages: set[str] = set()
        seen: dict[str, dict[str, Any]] = {}

        for search in self.plugin_search_paths:
            search_path = Path(search["path"])
            import_prefix = str(search["import_prefix"])
            id_prefix = str(search["id_prefix"])
            source = str(search.get("source"))

            if source == "user":
                self._discover_user_plugins(
                    search_path, import_prefix, id_prefix, seen, bundled_packages, result
                )
                continue

            scan = imputils.find_packages_and_plugins(search_path, import_prefix)
            self._accept_plugins(
                scan, import_prefix, id_prefix, source, seen, bundled_packages, result
            )

        return result

    def update_all_plugin_information(self) -> None:
        """Update all plugin information.

        This method updates the information for all plugins by scanning the plugin
        directory, reading plugin metadata, and updating the internal dictionary of
        plugins. It identifies new plugins, updates existing plugin information, and
        removes stale plugins. It also logs the process and any errors encountered.

        Args:
            None

        Returns:
            None

        Raises:
            None

        """
        logger.info("Read all plugin information")

        discovered = self._discover_plugins()
        plugins = discovered.plugins
        errors = discovered.errors

        logger.info(
            "Found %s total plugins from %s",
            len(plugins),
            ", ".join(str(search["path"]) for search in self.plugin_search_paths),
        )
        if len(plugins) < 10:
            logger.warning(
                "WARNING: Only found %s plugins: %s",
                len(plugins),
                [p["plugin_id"] for p in plugins],
            )

        logger.debug("Done finding plugins")

        old_plugins_info = self.plugins_info
        new_plugins_info: dict[str, PluginInfo] = {}

        # go through the plugins and read information from them
        for found_plugin in plugins:
            logger.info("%-30s : Reading plugin information", found_plugin["plugin_id"])
            if found_plugin["plugin_id"] in old_plugins_info:
                plugin_info = old_plugins_info[found_plugin["plugin_id"]]
                plugin_info.is_plugin = True
                plugin_info.files = {}
            else:
                plugin_info = PluginInfo(plugin_id=found_plugin["plugin_id"])
            plugin_info.package_init_file_path = found_plugin["package_init_file_path"]
            plugin_info.package_path = found_plugin["package_path"]
            plugin_info.package_import_location = found_plugin["package_import_location"]
            plugin_info.data_directory = self.api.BASEDATAPLUGINPATH / plugin_info.plugin_id

            plugin_info.update_from_init()

            if plugin_info.package == "plugins.core":
                plugin_info.is_required = True

            if plugin_info.package_import_location in errors:
                plugin_info.import_errors.append(errors[plugin_info.package_import_location])

            plugin_info.get_file_data()

            new_plugins_info[plugin_info.plugin_id] = plugin_info

        self.plugins_info = new_plugins_info

        # warn about plugins whose path is no longer valid
        removed_plugins = set(old_plugins_info.keys()) - set(self.plugins_info.keys())
        for plugin_id in removed_plugins:
            if plugin_id in old_plugins_info and old_plugins_info[plugin_id].runtime_info:
                logger.error(
                    "Loaded Plugin %s's path is no longer valid: %s\n"
                    "If this plugin is no longer valid, please unload it",
                    plugin_id,
                    old_plugins_info[plugin_id].package_path,
                )

    def _import_single_plugin(self, plugin_id: str, exit_on_error: bool = False) -> bool:
        """Import a single plugin.

        This method imports a single plugin based on the provided plugin ID. It
        attempts to import the plugin module, handles any import errors, and logs
        the process.

        Args:
            plugin_id: The ID of the plugin to import.
            exit_on_error: A flag indicating whether to exit on error.

        Returns:
            True if the plugin was imported successfully, False otherwise.

        Raises:
            None

        """
        # import the plugin
        logger.info("%-30s : attempting import", plugin_id)
        plugin_info = self.plugins_info[plugin_id]
        plugin_info.update_from_init()
        return_info = imputils.importmodule(plugin_info.plugin_class_import_location)
        if (
            not return_info["success"]
            or not return_info["module"]
            or not return_info["full_import_location"]
        ):
            plugin_info.runtime_info.is_imported = False

            if return_info["message"] == "error":
                exc_msg = [
                    line.strip()
                    for line in traceback.format_exception(return_info["exception"])
                    if line.strip() not in ["\n", ""]
                ]

                msg = [f"Could not import plugin {plugin_id}", *exc_msg]
                logger.error("%s", "\n".join(msg))
                if exit_on_error:
                    sys.exit(1)

            return False

        plugin_info.runtime_info.is_imported = True
        plugin_info.runtime_info.imported_time = datetime.datetime.now(datetime.UTC)

        logger.info("%-30s : imported successfully", plugin_id)

        return True

    def _instantiate_single_plugin(self, plugin_id: str, exit_on_error: bool = False) -> bool:
        """Instantiate a single plugin.

        This method creates an instance of a plugin based on the provided plugin ID.
        It attempts to instantiate the plugin class, handles any instantiation errors,
        and logs the process. If the instantiation fails, the plugin is unloaded.

        Args:
            plugin_id: The ID of the plugin to instantiate.
            exit_on_error: A flag indicating whether to exit on error.

        Returns:
            True if the plugin was instantiated successfully, False otherwise.

        Raises:
            None

        """
        plugin_info = self.plugins_info[plugin_id]
        logger.info("%-30s : creating instance", plugin_id)

        if not plugin_info.plugin_class_import_location:
            logger.error("Could not find module for %s", plugin_id)
            if exit_on_error:
                sys.exit(1)
            else:
                return False
        try:
            plugin_module = sys.modules[str(plugin_info.plugin_class_import_location)]
            plugin_instance = plugin_module.Plugin(plugin_info.plugin_id, plugin_info)
            # restore after construction so a default set in __init__ cannot overwrite it
            plugin_instance.restore_reload_cache()
        except Exception:  # pylint: disable=broad-except
            logger.error("Could not instantiate plugin %s", plugin_id, exc_info=True)
            if exit_on_error:
                sys.exit(1)
            else:
                self.api("libs.plugins.loader:plugin.unload")(plugin_id, allow_required=True)
                return False

        # set the plugin instance
        plugin_info.runtime_info.plugin_instance = plugin_instance
        plugin_info.runtime_info.is_loaded = False

        logger.info("%-30s : instance created successfully", plugin_id)

        return True

    # run the initialize method for a plugin
    def _run_initialize_single_plugin(self, plugin_id: str, exit_on_error: bool = False) -> bool:
        """Run the initialize method for a single plugin.

        This method runs the initialize method for a single plugin based on the
        provided plugin ID. It checks if the plugin has already been initialized,
        logs the process, and handles any initialization errors. If the
        initialization fails, the plugin is unloaded.

        Args:
            plugin_id: The ID of the plugin to initialize.
            exit_on_error: A flag indicating whether to exit on error.

        Returns:
            True if the plugin was initialized successfully, False otherwise.

        Raises:
            None

        """
        # don't do anything if the plugin has already had its initialize method ran
        plugin_info = self.plugins_info[plugin_id]
        if plugin_info.runtime_info.is_loaded:
            return True
        log_to(
            [__name__, plugin_info.plugin_id],
            logging.INFO,
            "%-30s : attempting to run initialize method for (%s)",
            plugin_info.plugin_id,
            plugin_info.name,
        )

        if not plugin_info.runtime_info.plugin_instance:
            log_to(
                [__name__, plugin_info.plugin_id],
                logging.ERROR,
                "%-30s : plugin instance is None, not initializing",
                plugin_info.plugin_id,
            )
            return False

        # run the initialize function
        try:
            plugin_info.runtime_info.plugin_instance.initialize()

        except Exception:  # pylint: disable=broad-except
            log_to(
                [__name__, plugin_info.plugin_id],
                logging.ERROR,
                "could not run the initialize method for %s",
                plugin_info.plugin_id,
                exc_info=True,
            )
            if exit_on_error:
                log_to(
                    [__name__, plugin_info.plugin_id],
                    logging.ERROR,
                    "%-30s : INITIALIZE METHOD WAS NOT SUCCESSFUL",
                    plugin_info.plugin_id,
                )
                sys.exit(1)
            # a hook above priority 91 may already have set the flag; a failed
            # initialize must take the never-loaded cleanup path, not uninitialize()
            plugin_info.runtime_info.is_loaded = False
            self.api("libs.plugins.loader:plugin.unload")(plugin_id, allow_required=True)
            return False

        log_to(
            [__name__, plugin_info.plugin_id],
            logging.INFO,
            "%-30s : successfully ran initialize method (%s)",
            plugin_info.plugin_id,
            plugin_info.name,
        )

        log_to(
            [__name__, plugin_info.plugin_id],
            logging.INFO,
            "%-30s : successfully loaded",
            plugin_info.plugin_id,
        )

        return True

    @AddAPI("plugin.load", "load a list of plugins")
    def _api_plugin_load(
        self,
        plugins_to_load: list[str],
        exit_on_error: bool = False,
    ) -> dict[str, list[str] | set[str]]:
        """Load a list of plugins.

        This method loads a list of plugins by importing, instantiating, and
        initializing them. It handles errors during the loading process and logs
        the progress.

        Args:
            plugins_to_load: A list of plugin IDs to load.
            exit_on_error: A flag indicating whether to exit on error.

        Returns:
            A dictionary containing lists of loaded plugins, bad plugins, and
            already loaded plugins.

        Raises:
            None

        """
        bad_plugins: list[str] = []
        known_plugins = []
        for plugin_id in plugins_to_load:
            if plugin_id in self.plugins_info:
                known_plugins.append(plugin_id)
            else:
                logger.error("%-30s : unknown plugin, cannot load", plugin_id)
                bad_plugins.append(plugin_id)

        plugins_not_loaded = [
            plugin_id
            for plugin_id in known_plugins
            if not self.plugins_info[plugin_id].runtime_info.is_loaded
        ]
        already_loaded_plugins = set(known_plugins) - set(plugins_not_loaded)

        # read the declared dependencies, then order the plugins so that
        # dependencies (pulled in if needed) are loaded first
        self._read_dependencies(plugins_not_loaded)
        resolver = PluginDependencyResolver(
            self.plugins_info,
            loaded=[
                plugin_id
                for plugin_id, info in self.plugins_info.items()
                if info.runtime_info.is_loaded
            ],
        )
        resolution = resolver.resolve(plugins_not_loaded)
        for plugin_id, error in resolution.failed.items():
            log_to(
                [__name__, plugin_id], logging.ERROR, "%-30s : not loading, %s", plugin_id, error
            )
            if plugin_id not in bad_plugins:
                bad_plugins.append(plugin_id)

        plugins_not_loaded = resolution.order

        # import bastproxy.plugins
        for plugin_id in plugins_not_loaded:
            if self._dependency_failed(plugin_id, bad_plugins):
                bad_plugins.append(plugin_id)
                continue
            logger.info("%-30s : attempting to load", plugin_id)
            if not self._import_single_plugin(plugin_id, exit_on_error=exit_on_error):
                bad_plugins.append(plugin_id)

        plugins_not_loaded = [
            plugin_id for plugin_id in plugins_not_loaded if plugin_id not in bad_plugins
        ]

        # instantiate plugins
        for plugin_id in plugins_not_loaded:
            if self._dependency_failed(plugin_id, bad_plugins):
                bad_plugins.append(plugin_id)
                continue
            if not self._instantiate_single_plugin(plugin_id, exit_on_error=exit_on_error):
                bad_plugins.append(plugin_id)

        plugins_not_loaded = [
            plugin_id for plugin_id in plugins_not_loaded if plugin_id not in bad_plugins
        ]

        # run the initialize method for each plugin, dependencies first
        for plugin_id in plugins_not_loaded:
            if self._dependency_failed(plugin_id, bad_plugins):
                bad_plugins.append(plugin_id)
                continue
            if not self._run_initialize_single_plugin(plugin_id, exit_on_error=exit_on_error):
                bad_plugins.append(plugin_id)

        loaded_plugins = [
            plugin_id for plugin_id in plugins_not_loaded if plugin_id not in bad_plugins
        ]

        # clean up plugins that
        #   were not imported
        #   their initialize method did not run
        #   could not be instantiated
        #   had a dependency that failed
        for plugin_id in [*resolution.order, *resolution.failed, *known_plugins]:
            plugin_info = self.plugins_info.get(plugin_id)
            if plugin_info is None or plugin_id in already_loaded_plugins:
                continue
            if not plugin_info.runtime_info.is_loaded:
                if plugin_info.runtime_info.plugin_instance:
                    del plugin_info.runtime_info.plugin_instance
                    plugin_info.runtime_info.plugin_instance = None
                for name in reloadable_plugin_module_names(plugin_info.package_import_location):
                    sys.modules.pop(name, None)

        self._warm_package_versions()

        if bad_plugins and exit_on_error:
            sys.exit(1)

        return {
            "loaded_plugins": loaded_plugins,
            "bad_plugins": bad_plugins,
            "already_loaded_plugins": already_loaded_plugins,
        }

    def _read_dependencies(self, plugin_ids: list[str]) -> None:
        """Read ``PLUGIN_DEPENDENCIES`` for the plugins and their unloaded dependencies."""
        seen: set[str] = set()
        queue = list(plugin_ids)
        while queue:
            plugin_id = queue.pop(0)
            if plugin_id in seen or plugin_id not in self.plugins_info:
                continue
            seen.add(plugin_id)
            plugin_info = self.plugins_info[plugin_id]
            if plugin_info.runtime_info.is_loaded:
                continue
            plugin_info.update_from_init()
            queue.extend(plugin_info.dependencies)

    def _dependency_failed(self, plugin_id: str, bad_plugins: list[str]) -> bool:
        """Return True (and log) if one of the plugin's dependencies failed to load."""
        failed = [
            dependency
            for dependency in self.plugins_info[plugin_id].dependencies
            if dependency in bad_plugins
        ]
        if failed:
            log_to(
                [__name__, plugin_id],
                logging.ERROR,
                "%-30s : not loading, dependency failed: %s",
                plugin_id,
                ", ".join(failed),
            )
        return bool(failed)

    @AddAPI("plugin.reload", "reload a plugin")
    def _api_plugin_reload(self, plugin_id: str) -> bool:
        """Reload a plugin, and its dependents if it sets ``reload_dependents_f``.

        Nothing is unloaded unless every plugin to reload has ``can_reload_f``.
        Dependents are unloaded furthest first, then the plugin; everything is loaded
        again with one load call so dependencies initialize before dependents.
        Plugins that were in ``pluginstoload`` are put back.

        The plugin's ``is_reloading_f`` flag is set once the reload is allowed, and
        cleared again if the plugin could not be unloaded. A refused reload leaves
        it unset.

        Args:
            plugin_id: The ID of the plugin to reload.

        Returns:
            True if everything was unloaded and loaded again, False otherwise.

        """
        if plugin_id not in self.plugins_info:
            return False

        loaded = [pid for pid, info in self.plugins_info.items() if info.runtime_info.is_loaded]
        to_reload = [plugin_id]
        instance = self.plugins_info[plugin_id].runtime_info.plugin_instance
        if instance and instance.reload_dependents_f:
            to_reload.extend(
                PluginDependencyResolver(self.plugins_info, loaded).dependents_of(plugin_id, loaded)
            )

        for pid in to_reload:
            pid_instance = self.plugins_info[pid].runtime_info.plugin_instance
            if pid_instance and not pid_instance.can_reload_f:
                log_to(
                    [__name__, plugin_id],
                    logging.ERROR,
                    "%-30s : cannot reload %s, %s cannot be unloaded",
                    pid,
                    plugin_id,
                    pid,
                )
                return False

        # unload furthest dependent first
        unload_order = (
            PluginDependencyResolver(
                self.plugins_info, [pid for pid in loaded if pid not in to_reload]
            )
            .resolve(to_reload)
            .order
        )
        pluginstoload = self.api("plugins.core.settings:setting.get")(
            "plugins.core.pluginm", "pluginstoload"
        )
        restore = [pid for pid in to_reload if pid in pluginstoload]

        if instance:
            instance.is_reloading_f = True

        unloaded: list[str] = []
        ok = True
        for pid in reversed(unload_order):
            if not self.api("libs.plugins.loader:plugin.unload")(pid, allow_required=True):
                ok = False
                break
            unloaded.append(pid)

        if instance and plugin_id not in unloaded:
            # the plugin is still loaded, so it is not reloading
            instance.is_reloading_f = False

        result = self.api("libs.plugins.loader:plugin.load")(unloaded, exit_on_error=False)
        if result["bad_plugins"]:
            ok = False

        current = self.api("plugins.core.settings:setting.get")(
            "plugins.core.pluginm", "pluginstoload"
        )
        missing = [pid for pid in restore if pid not in current]
        if missing:
            self.api("plugins.core.settings:setting.set")(
                "plugins.core.pluginm", "pluginstoload", [*current, *missing]
            )

        return ok and plugin_id in result["loaded_plugins"]

    @AddAPI("plugin.loaded.set", "set the is_loaded flag for a plugin")
    def _api_plugin_loaded_set(self, plugin_id: str) -> None:
        """Set the is_loaded flag for a plugin.

        This method sets the is_loaded flag to True for the specified plugin ID,
        indicating that the plugin is currently loaded.

        Args:
            plugin_id: The ID of the plugin to set the is_loaded flag for.

        Returns:
            None

        Raises:
            KeyError: If the plugin ID is not found in the plugins_info dictionary.

        """
        self.plugins_info[plugin_id].runtime_info.is_loaded = True

    def _remove_plugin_registrations(self, plugin_id: str) -> None:
        """Remove what a plugin that is not loaded registered.

        Raises ev_plugin_unloaded (the subsystems clean up on it) and removes the
        plugin's APIs. Each step is isolated so one failure does not skip the other.

        Args:
            plugin_id: The ID of the plugin to clean up.

        """
        try:
            if self.api("libs.api:api.exists")("plugins.core.events:event.raise"):
                self.api("plugins.core.events:event.raise")(
                    "ev_plugin_unloaded", event_args={"plugin_id": plugin_id}
                )
        except Exception:  # pylint: disable=broad-except
            log_to(
                [__name__, plugin_id],
                logging.ERROR,
                "could not raise ev_plugin_unloaded for %s",
                plugin_id,
                exc_info=True,
            )

        try:
            self.api("libs.api:api.toplevel.remove")(plugin_id)
        except Exception:  # pylint: disable=broad-except
            log_to(
                [__name__, plugin_id],
                logging.ERROR,
                "could not remove the apis for %s",
                plugin_id,
                exc_info=True,
            )

        try:
            self.api("libs.state:state.value.remove.for.owner")(plugin_id)
        except Exception:  # pylint: disable=broad-except
            log_to(
                [__name__, plugin_id],
                logging.ERROR,
                "could not remove the published values of %s",
                plugin_id,
                exc_info=True,
            )

    @AddAPI("plugin.unload", "unload a plugin")
    def _api_plugin_unload(self, plugin_id: str, *, allow_required: bool = False) -> bool:
        """Unload a plugin.

        A loaded plugin runs its uninitialize method. A plugin that is not loaded
        (its __init__ or initialize failed) is not uninitialized; instead its
        registrations are removed by raising ev_plugin_unloaded and removing its
        APIs. Either way the plugin is removed from the list of plugins to load
        at startup, and its instance and imported modules are deleted and its
        runtime information is reset.

        Args:
            plugin_id: The ID of the plugin to unload.
            allow_required: Unload the plugin even if it is required. Only the
                reload and failed-load cleanup paths pass this.

        Returns:
            True if the plugin was unloaded, False otherwise. A plugin whose
            uninitialize hooks raised is still torn down completely (the base
            teardown always runs: state saved, APIs and registrations removed,
            instance and modules deleted, not listed as loaded), so it returns
            True; the hook failures are logged at ERROR with the plugin id (#1135).
            Reload therefore carries on and loads the plugin again.

        Raises:
            KeyError: If the plugin ID is not found in the plugins_info dictionary.

        """
        try:
            plugin_info = self.plugins_info[plugin_id]
        except Exception:
            return False

        if (
            plugin_info.runtime_info.plugin_instance
            and plugin_info.runtime_info.is_loaded
            and not plugin_info.runtime_info.plugin_instance.can_reload_f
        ):
            log_to(
                [__name__, plugin_info.plugin_id],
                logging.ERROR,
                "%-30s : this plugin cannot be unloaded (%s)",
                plugin_info.plugin_id,
                plugin_info.name,
            )
            return False

        if plugin_info.is_required and not allow_required:
            log_to(
                [__name__, plugin_info.plugin_id],
                logging.ERROR,
                "%-30s : this plugin is required and cannot be unloaded (%s)",
                plugin_info.plugin_id,
                plugin_info.name,
            )
            return False

        try:
            if plugin_info.runtime_info.plugin_instance and plugin_info.runtime_info.is_loaded:
                failed_hooks = plugin_info.runtime_info.plugin_instance.uninitialize()
                if failed_hooks:
                    log_to(
                        [__name__, plugin_info.plugin_id],
                        logging.ERROR,
                        "%-30s : uninitialize hooks failed, the plugin is unloaded anyway: %s",
                        plugin_info.plugin_id,
                        ", ".join(failed_hooks),
                    )
                else:
                    log_to(
                        [__name__, plugin_info.plugin_id],
                        logging.INFO,
                        "%-30s : successfully ran uninitialize method (%s)",
                        plugin_info.plugin_id,
                        plugin_info.name,
                    )
            else:
                # never loaded: no uninitialize, but remove what it registered
                log_to(
                    [__name__, plugin_info.plugin_id],
                    logging.INFO,
                    "%-30s : plugin not loaded, removing its registrations (%s)",
                    plugin_info.plugin_id,
                    plugin_info.name,
                )
                self._remove_plugin_registrations(plugin_id)

        except Exception:  # pylint: disable=broad-except
            log_to(
                [__name__, plugin_info.plugin_id],
                logging.ERROR,
                "unload: error running the uninitialize method for %s",
                plugin_info.plugin_id,
                exc_info=True,
            )
            return False

        # remove from pluginstoload so it doesn't load at startup
        plugins_to_load = self.api("plugins.core.settings:setting.get")(
            "plugins.core.pluginm", "pluginstoload"
        )
        if plugin_info.plugin_id in plugins_to_load:
            plugins_to_load.remove(plugin_info.plugin_id)
            self.api("plugins.core.settings:setting.set")(
                "plugins.core.pluginm", "pluginstoload", plugins_to_load
            )

        if plugin_info.runtime_info.plugin_instance:
            # delete the instance
            del plugin_info.runtime_info.plugin_instance

        modules_to_delete: list[str] = []
        if plugin_info.runtime_info.is_imported:
            modules_to_delete.extend(
                item for item in reloadable_plugin_module_names(plugin_info.package_import_location)
            )

        for item in modules_to_delete:
            cb_weakref = partial(self.remove_weakref, module_import_path=item)
            self.weak_references_to_modules[item] = weakref.ref(sys.modules[item], cb_weakref)
            if imputils.deletemodule(item):
                log_to(
                    [__name__, plugin_info.plugin_id],
                    logging.INFO,
                    "%-30s : deleting imported module %s was successful (%s)",
                    plugin_info.plugin_id,
                    item,
                    plugin_info.name,
                )
            else:
                log_to(
                    [__name__, plugin_info.plugin_id],
                    logging.ERROR,
                    "%-30s : deleting imported module %s failed (%s)",
                    plugin_info.plugin_id,
                    item,
                    plugin_info.name,
                )

        # set the appropriate plugin_info.runtime_info attributes to None
        plugin_info.reset_runtime_info()

        return True

    def _load_core_and_client_plugins_on_startup(self) -> None:
        """Load core and client plugins on startup.

        This method loads all core and client plugins during the startup process.
        It first updates the plugin information, then loads core plugins, and
        finally loads client plugins. A core or client plugin that fails to load
        exits the application.

        Args:
            None

        Returns:
            None

        Raises:
            SystemExit: If a core or client plugin fails to load.

        """
        self.update_all_plugin_information()

        # load all core plugins first
        core_plugins: list[str] = [
            plugin_info.plugin_id
            for plugin_info in self.plugins_info.values()
            if plugin_info.package in ["plugins.core", "plugins.client"]
        ]

        logger.debug("Found %s core/client plugins: %s", len(core_plugins), core_plugins)

        # load plugin manager and then log plugin first
        if "plugins.core.log" in core_plugins:
            core_plugins.remove("plugins.core.log")
            core_plugins.insert(0, "plugins.core.log")

        self.api("libs.plugins.loader:plugin.load")(core_plugins, exit_on_error=True)

    def load_plugins_on_startup(self) -> None:
        """Load plugins on startup.

        This method loads core and client plugins during the startup process. It
        initializes the loading process, logs the progress, and raises an event
        after loading the plugins. It also warns about any plugins that had import
        errors.

        Args:
            None

        Returns:
            None

        Raises:
            None

        """
        logger.info("Loading core and client plugins")
        self._load_core_and_client_plugins_on_startup()
        logger.info("Finished Loading core and client plugins")

        logger.debug("%s: Started", POST_STARTUP_EVENT)

        self.api("plugins.core.events:event.raise")(POST_STARTUP_EVENT)

        logger.debug("%s: Finish", POST_STARTUP_EVENT)

        # warn about plugins that had import errors
        for plugin_info in self.plugins_info.values():
            if plugin_info.import_errors:
                for error in plugin_info.import_errors:
                    traceback_message = traceback.format_exception(error[1])
                    traceback_message = [
                        item.strip() for item in traceback_message if item and item != "\n"
                    ]
                    logger.warning(
                        "Plugin %s had an import error: \n%s",
                        plugin_info.plugin_id,
                        "\n".join(traceback_message),
                    )

    @AddAPI("plugin.id.match", description="find a plugin id from a string")
    def _api_plugin_id_match(
        self, plugin_id_string: str, active_only: bool = False
    ) -> PluginIdMatch:
        """Find a plugin ID from a string using fuzzy matching.

        This method attempts to find a plugin ID from a given string using fuzzy
        matching. It splits the input string to identify the package and plugin
        names, then uses fuzzy matching to find the best match for the package and
        plugin within the list of available packages and loaded plugins.

        Args:
            plugin_id_string: The input string to match against plugin IDs.
            active_only: A flag indicating whether to include only active packages.

        Returns:
            A PluginIdMatch with the matched package and plugin IDs. A part that
            did not match is an empty string.

        Raises:
            None

        """
        logger.debug("_api_plugin_id_match: attempting to find %s", plugin_id_string)

        psplit = plugin_id_string.split(".", 1)

        logger.debug("_api_plugin_id_match: psplit = %r", psplit)

        if len(psplit) != 2:
            return PluginIdMatch()

        tmp_package = f"plugins.{psplit[0]}"
        tmp_plugin = psplit[1]

        logger.debug(
            "_api_plugin_id_match: tmp_package = %r, tmp_plugin = %r", tmp_package, tmp_plugin
        )

        package_list = self.api("libs.plugins.loader:package.list")(active_only)

        # try and find the package
        new_package = self.api("plugins.core.fuzzy:string.match.best")(
            tmp_package, tuple(package_list), scorer="token_set_ratio", score_cutoff=90
        )

        if not new_package:
            return PluginIdMatch()

        if not tmp_plugin:
            return PluginIdMatch(new_package, "")

        loaded_list = self.api("libs.plugins.loader:plugin.list.loaded")()

        # try and find the plugin
        new_plugin = self.api("plugins.core.fuzzy:string.match.best")(
            f"{new_package}.{tmp_plugin}", tuple(loaded_list), scorer="token_set_ratio"
        )

        logger.debug(
            "_api_plugin_id_match: new_package = %r, new_plugin = %r", new_package, new_plugin
        )

        return PluginIdMatch(new_package, new_plugin)
