# Project: bastproxy
# Filename: plugins/core/ssc/_ssc.py
#
# File Description: a plugin to save settings that should not stay in memory
#
# By: Bast

# Standard Library
import os
from pathlib import Path
from typing import Any

# 3rd Party
# Project
from bastproxy.libs.api import API, AddAPI
from bastproxy.libs.logger import get_logger
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook
from bastproxy.plugins.core.commands import AddArgument, AddCommand, AddParser, CommandResult


class SSC:
    """a class to manage settings."""

    def __init__(
        self, name: str, plugin_id: str, data_directory: Path | str, **kwargs: Any
    ) -> None:
        """Initialize the class."""
        self.name = name
        self.api = API(owner_id=f"{plugin_id}:{name}")
        self.plugin_id = plugin_id
        self.data_directory = data_directory
        self.file_name = Path(self.data_directory) / Path(self.name)

        self.default: str = kwargs.get("default", "")
        self.desc = kwargs.get("desc", "setting")

    @AddAPI("ssc.{name}.get", description="get the {desc} value")
    def _api_ssc_get(self, quiet: bool = False) -> str:
        """Read the secret from a file."""
        first_line = ""
        try:
            with Path(self.file_name).open(encoding="utf-8") as fileo:
                first_line = fileo.readline()

            return first_line.strip()
        except OSError:
            if not quiet:
                get_logger(self.plugin_id).warning(
                    "getss - Please set the %s with %s",
                    self.desc,
                    self.api("plugins.core.commands:command.format")(self.plugin_id, self.name),
                )

        return self.default

    @AddCommand(name="{name}", show_in_history=False, secret_args=True)
    @AddParser(description="set the {desc}")
    @AddArgument("value", help="the new {desc}", default="", nargs="?")
    def _command_setssc(self) -> CommandResult:
        """Set the secret."""
        args = self.api("plugins.core.commands:command.current.args.get")()
        if args["value"]:
            # the file is created with mode 0600 and set to 0600 before any data is written
            file_descriptor = os.open(self.file_name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            if hasattr(os, "fchmod"):
                os.fchmod(file_descriptor, 0o600)
            with os.fdopen(file_descriptor, "w", encoding="utf-8") as data_file:
                data_file.write(args["value"])
            return CommandResult(True, [f"{self.desc} saved"])

        return CommandResult(True, [f"Please enter the {self.desc}"])


class SSCPlugin(BasePlugin):
    """a plugin to handle secret settings."""

    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self) -> None:
        self.reload_dependents_f = True

    @AddAPI("baseclass.get", description="return the ssc baseclass")
    def _api_baseclass_get(self) -> type[SSC]:
        # pylint: disable=no-self-use
        """Return the ssc baseclass."""
        return SSC
