# Project: bastproxy
# Filename: plugins/core/commands/plugin/_commands.py
#
# File Description: a plugin that is the command interpreter for clients
#
# By: Bast

# Standard Library
import contextvars
import copy
import dataclasses
import functools
import json
import logging
import re
import types
from collections.abc import Callable, Mapping
from typing import Any

from bastproxy.libs import argp

# 3rd Party
# Project
from bastproxy.libs.api import AddAPI
from bastproxy.libs.commandprefix import normalize_command_prefix, starts_with_command_prefix
from bastproxy.libs.context import get_command_args, output_to_client, resending_in_place_of
from bastproxy.libs.logger import get_logger, log_to
from bastproxy.libs.persistentdict import PersistentDict
from bastproxy.libs.records import (
    NetworkData,
    NetworkDataLine,
    Originated,
    ProcessDataToMud,
    SendDataDirectlyToClient,
    SendDataDirectlyToMud,
    UpdateFlag,
)
from bastproxy.libs.scan import find_methods
from bastproxy.libs.validators import int_range
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook
from bastproxy.plugins.core.commands import AddArgument, AddCommand, AddParser, CommandResult
from bastproxy.plugins.core.commands.libs._command import (
    ARGUMENTS_TOO_LONG_REASON,
    CommandClass,
    CommandStats,
)
from bastproxy.plugins.core.events import RegisterToEvent

COMMAND_ARGS_MODIFY_EVENT = "ev_plugins.core.commands_args_modify"

# the reasons `command.run.structured` gives for a call that did not succeed
CALL_REASONS = ("unknown_command", "bad_arguments", "failed", "error")
_BAD_ARGUMENT_REASONS = ("could not parse args", ARGUMENTS_TOO_LONG_REASON)


class _ReplyData:
    """The box a `command.run.structured` hands to the command so it can return structured data."""

    __slots__ = ("value",)

    def __init__(self) -> None:
        self.value: Any = None


# set only by `command.run.structured`; outside a call there is no box and the set api is a no-op
_reply_data: contextvars.ContextVar[_ReplyData | None] = contextvars.ContextVar(
    "command_reply_data", default=None
)


def modify_command_args(
    api: Callable[[str], Callable[..., Any]],
    command_item: CommandClass,
    command_args: str,
    event_record: Any,
) -> str:
    """Let event callbacks rewrite a command's argument string (#776).

    Only the returned string changes; the line in the event record, and so the
    history, stays as typed.
    """
    try:
        processed_event = api("plugins.core.events:event.raise")(
            COMMAND_ARGS_MODIFY_EVENT,
            event_args={
                "plugin_id": command_item.plugin_id,
                "command": command_item.name,
                "args": command_args,
                "client_id": event_record["client_id"],
            },
        )
    except Exception:
        # the command still runs, with its arguments as typed
        log_to(
            ["plugins.core.commands"],
            logging.ERROR,
            "Could not raise %s for %s.%s",
            COMMAND_ARGS_MODIFY_EVENT,
            command_item.plugin_id,
            command_item.name,
            exc_info=True,
        )
        return command_args
    if processed_event is None:
        return command_args
    new_args = processed_event.event_data.get("args")
    if not isinstance(new_args, str) or new_args == command_args:
        return command_args
    event_record.addupdate(UpdateFlag.MODIFY, "command arguments modified", savedata=False)
    return new_args


def validate_cmdprefix(value: str) -> str:
    """Validate a command prefix; return an error message, or "" when valid.

    The prefix is stripped from a command string before it is split on '.',
    so it cannot contain '.' or whitespace, and must be longer than one char.
    """
    if not isinstance(value, str) or len(value) <= 1:
        return "the command prefix must be longer than one character"
    if "." in value:
        return "the command prefix cannot contain '.'"
    if any(char.isspace() for char in value):
        return "the command prefix cannot contain whitespace"
    return ""


@dataclasses.dataclass(slots=True)
class CommandSplit:
    """The parts of a command string, from `find_command_split_command_string`."""

    found: bool
    package: str
    plugin: str
    error: str  # "", "Bad Plugin" or "Bad Package"
    parts: list[str]
    args: str


@dataclasses.dataclass(slots=True)
class CommandLookup:
    """The result of `find_command`."""

    command: CommandClass | None
    args: str
    show_in_history: bool
    notes: str
    message: list[str] | str


@dataclasses.dataclass(slots=True)
class _Resolved:
    """How a typed command line resolved, from `_resolve_command`.

    ``kind`` is one of ``prefix_only``, ``bad_package``, ``bad_plugin``, ``bare_plugin``,
    ``no_command`` or ``found``. The other fields are filled as far as the lookup got.
    """

    kind: str
    command_str: str
    split: CommandSplit | None = None
    command_token: str = ""
    command: CommandClass | None = None


def _help_tokenize(api: Callable[[str], Callable[..., Any]], text: str) -> list[tuple[str, str]]:
    """Split help text into ``(raw, visible)`` pairs for the help formatter.

    The colors API is looked up on each call, so load order does not matter.
    """
    tokens: list[tuple[str, str]] = api("plugins.core.colors:colorcode.to.tokens")(text)
    return tokens


def _help_formatter(
    api: Callable[[str], Callable[..., Any]],
    prog: str,
    tokenize: Callable[[str], list[tuple[str, str]]] | None = None,
) -> argp.CustomFormatter:
    """Build a help formatter wrapped to the current client's line length.

    argparse calls this each time help or usage is formatted, so the width is the
    requesting client's, not the one at command registration. ``tokenize`` makes the
    formatter count ``@`` colour codes as zero columns (#542).
    """
    line_length: int = api("plugins.core.proxy:line.length.get")()
    return argp.CustomFormatter(prog, width=line_length, tokenize=tokenize)


def execute_line(
    line: str, *, owner_id: str, client_id: str | None, show_in_history: bool = False
) -> None:
    """Run a line as if the client had typed it (#564).

    The one place that builds the record: `originated=CLIENT` is what sends the line
    through command handling, so a `#bp` command runs and other text goes to the MUD.
    """
    ProcessDataToMud(
        NetworkData(NetworkDataLine(line, originated=Originated.CLIENT), owner_id=owner_id),
        show_in_history=show_in_history,
        client_id=client_id,
    )()


def _resolve_command(plugin: "CommandsPlugin", command_line: str) -> _Resolved:
    """Resolve a typed line to a command, without building any help page.

    `find_command` and `command.secret.offset.get` both use it, so the line the log
    treats as a command is the line the dispatcher runs.
    """
    get_logger(plugin.plugin_id).debug("find_command: %s", command_line)

    commandprefix = plugin.api("plugins.core.settings:setting.get")(plugin.plugin_id, "cmdprefix")
    # the prefix matches in any case (#782); rewrite it to the configured case
    command_str = normalize_command_prefix(command_line, commandprefix)

    if command_str in [
        commandprefix,
        f"{commandprefix}.",
        f"{commandprefix}.plugins",
        f"{commandprefix}.plugins.",
    ]:
        return _Resolved("prefix_only", command_str)

    # split the string into the command and the command_args
    split = plugin.find_command_split_command_string(command_str)

    if not split.found:
        if split.error == "Bad Package":
            return _Resolved("bad_package", command_str, split)
        if split.error == "Bad Plugin":
            return _Resolved("bad_plugin", command_str, split)

    get_logger(plugin.plugin_id).debug(
        "%s %s %s %s", split.found, split.package, split.plugin, split.error
    )

    # get all the pieces of the command
    temp_package = split.parts[0]
    get_logger(plugin.plugin_id).debug("temp_package=%r", temp_package)
    temp_command = split.parts[2] if len(split.parts) > 2 else ""
    # try and find the command
    command_data = plugin.api(f"{plugin.plugin_id}:command.data.get")(split.plugin)
    command_list = list(command_data.keys())
    get_logger(plugin.plugin_id).debug("command_list=%r", command_list)
    get_logger(plugin.plugin_id).debug("temp_command=%r", temp_command)

    if temp_command == "":
        return _Resolved("bare_plugin", command_str, split)

    new_command = plugin.api("plugins.core.fuzzy:string.match.best")(
        temp_command, tuple(command_list), scorer="token_set_ratio"
    )

    if not new_command:
        return _Resolved("no_command", command_str, split, temp_command)

    return _Resolved("found", command_str, split, temp_command, command_data[new_command])


class CommandsPlugin(BasePlugin):
    """a class to manage internal commands."""

    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self) -> None:
        """Init the class."""
        # a list of commands, such as 'core.msg.set' or 'clients.ssub.list'
        self.commands_list: list[str] = []

        # a dict of commands by plugin
        self.command_data: dict[str, dict[str, CommandClass]] = {}

        # command counts saved when a plugin unloads, restored when it re-adds commands
        self.saved_command_counts: dict[str, dict[str, int]] = {}

        # command error stats (as primitive dicts) saved the same way
        self.saved_command_stats: dict[str, dict[str, dict[str, Any]]] = {}

        # load the history
        self.history_save_file = self.plugin_info.data_directory / "history.txt"
        self.command_history_dict = PersistentDict(self.plugin_id, self.history_save_file, "c")
        if "history" not in self.command_history_dict:
            self.command_history_dict["history"] = []
        self.command_history_data = self.command_history_dict["history"]

        self.current_command: str | None = None
        self.current_input_event: None = None

        # commands other plugins added under a host that accepts them (#834):
        # host id -> command name -> (owner id, function)
        self.command_extensions: dict[str, dict[str, tuple[str, Callable[..., Any]]]] = {}

        self.attributes_to_save_on_reload = [
            "current_input_event",
            "saved_command_counts",
            "saved_command_stats",
            "command_extensions",
        ]

    @RegisterPluginHook("after_load")
    def _phook_initialize(self) -> None:
        """Initialize the instance."""
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "cmdprefix",
            "#bp",
            str,
            "the prefix to signify the input is a command",
            validator=validate_cmdprefix,
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "spamcount",
            20,
            int,
            "the # of times a command can be run before an antispam command",
            validator=int_range(0, label="spam count"),
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "antispamcommand",
            "look",
            str,
            "the antispam command to send",
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "cmdcount",
            0,
            int,
            "the # of times the current command has been run",
            readonly=True,
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "lastcmd",
            "",
            str,
            "the last command that was sent to the mud",
            readonly=True,
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "historysize",
            50,
            int,
            "the size of the history to keep",
            validator=int_range(0, label="history size"),
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "header_color",
            "@M",
            "color",
            "the color to use for the command headers",
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "output_header_color",
            "@B",
            "color",
            "the color to use for the header in the output of a command",
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "output_subheader_color",
            "@G",
            "color",
            "the color to use for a subheader in the output of a command",
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "command_indent",
            0,
            int,
            "the indent for a command",
            validator=int_range(0, label="indent"),
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "simple_output",
            True,
            bool,
            "show simple output for commands",
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id, "multiline_headers", True, bool, "headers are multiline"
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "include_date",
            True,
            bool,
            "include the date in the output of a command",
        )
        self.api("plugins.core.events:event.add")(
            COMMAND_ARGS_MODIFY_EVENT,
            self.plugin_id,
            description=[
                "Raised before a command parses its arguments so callbacks can rewrite them",
                "Not raised for a command declared with literal_args",
            ],
            arg_descriptions={
                "plugin_id": "The plugin id of the command",
                "command": "The command name",
                "args": "The argument string; callbacks may replace it",
                "client_id": "The client that sent the line",
            },
        )

    @AddAPI("command.indent.get", description="indent for commands")
    def _api_command_indent_get(self) -> Any:
        """Return the command indent."""
        return self.api("plugins.core.settings:setting.get")(self.plugin_id, "command_indent")

    @AddAPI("command.count", description="get a command count for a specific plugin")
    def _api_command_count(self, plugin_id: str) -> int:
        """Get the command count for a specific plugin."""
        return len(self.command_data[plugin_id]) if plugin_id in self.command_data else 0

    @AddAPI("output.indent.get", description="indent for command output")
    def _api_output_indent_get(self) -> Any:
        """Return the output indent."""
        if self.api("plugins.core.settings:setting.get")(self.plugin_id, "simple_output"):
            return self.api("plugins.core.settings:setting.get")(self.plugin_id, "command_indent")

        return self.api("plugins.core.settings:setting.get")(self.plugin_id, "command_indent") * 2

    @AddAPI("output.header.format", description="format a header with the header color")
    def _api_output_header_format(
        self, header_text: str, line_length: int | None = None
    ) -> list[str]:
        """Format an output header."""
        if line_length is None:
            line_length = self.api("plugins.core.proxy:line.length.get")()
        color = self.api("plugins.core.settings:setting.get")(
            "plugins.core.commands", "output_header_color"
        )

        return self._format_output_header(header_text, color, line_length)

    @AddAPI(
        "output.subheader.format",
        description="format a header with the subheader color",
    )
    def _api_output_subheader_format(
        self, header_text: str, line_length: int | None = None
    ) -> list[str]:
        """Format an output header."""
        if line_length is None:
            line_length = self.api("plugins.core.proxy:line.length.get")()
        color = self.api("plugins.core.settings:setting.get")(
            "plugins.core.commands", "output_subheader_color"
        )

        return self._format_output_header(header_text, color, line_length)

    @AddAPI("header.format", description="format a header with the specified color")
    def _api_header_format(
        self, header_text: str, color: str, line_length: int | None = None
    ) -> list[str]:
        """Format an output header."""
        if line_length is None:
            line_length = self.api("plugins.core.proxy:line.length.get")()

        return self._format_output_header(header_text, color, line_length)

    def _format_output_header(
        self, header_text: str, color: str, line_length: int | None = None
    ) -> list[str]:
        """Format an output header."""
        if not line_length:
            line_length = self.api("plugins.core.proxy:line.length.get")()

        if not color:
            color = self.api("plugins.core.settings:setting.get")(
                "plugins.core.commands", "output_header_color"
            )

        if _ := self.api("plugins.core.settings:setting.get")(
            "plugins.core.commands", "multiline_headers"
        ):
            return [
                self.api("plugins.core.utils:line.cap")(
                    f"{'-' * (line_length - 2)}",
                    "+",
                    color=color,
                    line_length=line_length,
                    space=False,
                    fullcolor=True,
                ),
                self.api("plugins.core.utils:string.center.colored")(
                    header_text, " ", line_length, filler_color=color, endcaps=True
                ),
                self.api("plugins.core.utils:line.cap")(
                    f"{'-' * (line_length - 2)}",
                    "+",
                    color=color,
                    line_length=line_length,
                    space=False,
                    fullcolor=True,
                ),
            ]
        return [
            self.api("plugins.core.utils:string.center.colored")(
                header_text, "-", line_length, filler_color=color
            ),
        ]

    @AddAPI("command.line.length.get", description="get line length for command")
    def _api_command_line_length_get(self) -> int:
        """Return the line length for output."""
        line_length: int = self.api("plugins.core.proxy:line.length.get")()
        command_indent: int = self.api(f"{self.plugin_id}:command.indent.get")()
        return line_length - 2 * command_indent

    @AddAPI("output.line.length.get", description="get line length for command output")
    def _api_output_line_length_get(self) -> int:
        """Return the line length for output."""
        line_length: int = self.api("plugins.core.proxy:line.length.get")()
        output_indent: int = self.api(f"{self.plugin_id}:output.indent.get")()
        return line_length - 2 * output_indent

    def _add_commands_for_all_plugins(self) -> None:
        """Add commands for all loaded plugins."""
        get_logger(self.plugin_id).debug("_eventcb_add_commands_on_startup: reload")
        for plugin_id in self.api("libs.plugins.loader:plugin.list.loaded")():
            get_logger(self.plugin_id).debug(
                "_eventdb_add_commands_on_startup: loading commands for %s", plugin_id
            )
            try:
                self.update_commands_for_plugin(plugin_id)
            except Exception:
                get_logger(self.plugin_id).error(
                    "Could not update commands for %s", plugin_id, exc_info=True
                )
        get_logger(self.plugin_id).debug("_eventcb_add_commands_on_reload: Finish")

    @RegisterToEvent(event_name="ev_plugin_loaded")
    def _eventcb_plugin_loaded(self) -> None:
        """Handle the plugin loaded event."""
        if not (event_record := self.api("plugins.core.events:event.current.record.get")()):
            return

        if not self.api.startup and event_record["plugin_id"] == self.plugin_id:
            self._add_commands_for_all_plugins()
            for host_id in list(self.command_extensions):
                self.add_extensions_for_plugin(host_id)
        else:
            get_logger(self.plugin_id).debug(
                "_eventcb_plugin_loaded: loading commands for %s", event_record["plugin_id"]
            )
            self.update_commands_for_plugin(event_record["plugin_id"])
            self.add_extensions_for_plugin(event_record["plugin_id"])

    def update_commands_for_plugin(self, plugin_id: str) -> None:
        """Update all commands for a plugin."""
        plugin_instance = self.api("libs.plugins.loader:plugin.instance.get")(plugin_id)
        command_functions = self.get_command_functions_in_object(plugin_instance)
        get_logger(self.plugin_id).debug(
            "update_commands_for_plugin: %s has %s commands", plugin_id, len(command_functions)
        )
        if command_functions:
            command_names = [command.__name__ for command in command_functions]
            get_logger(self.plugin_id).debug("command_names = %r", command_names)
            for command in command_functions:
                try:
                    self.api(f"{self.plugin_id}:command.add.by.func")(command)
                except Exception:
                    get_logger(self.plugin_id).error(
                        "Could not add command %s for %s",
                        command.__name__,
                        plugin_id,
                        exc_info=True,
                    )

    def get_command_functions_in_object(self, base: object, recurse: bool = True) -> list[Any]:
        """Recursively search for functions that are commands in a plugin instance.

        and it's attributes.
        """
        decorated = find_methods(base, lambda m: hasattr(m, "command_data"), recurse=recurse)
        commands = []
        warned: set[tuple[int, str]] = set()
        for method in decorated:
            if method.__name__.startswith("_command_"):
                commands.append(method)
                continue
            key = (id(method.__self__), method.__name__)
            if key in warned:
                continue
            warned.add(key)
            owner = getattr(method.__self__, "plugin_id", type(method.__self__).__name__)
            get_logger(self.plugin_id).warning(
                "Method %s in %s has command_data but its name does not start with "
                "'_command_', so it is not registered as a command",
                method.__name__,
                owner,
            )
        return commands

    @AddAPI("command.add.by.func", description="add a command based on a decorated function")
    def _api_command_add_by_func(self, func: Callable[..., Any], force: bool = False) -> None:
        """Add a command based on the new decorator stuff."""
        built = CommandsPlugin._build_command(self, func, force=force)
        if built is None:
            return
        plugin_id, command_name, command = built
        self.update_command(plugin_id, command_name, command)

        command_entry = f"{plugin_id}.{command_name}"
        if command_entry not in self.commands_list:
            self.commands_list.append(command_entry)

        log_to(
            [self.plugin_id, plugin_id],
            logging.DEBUG,
            "added command %s.%s",
            plugin_id,
            command_name,
        )

    def _build_command(
        self,
        func: Callable[..., Any],
        host_id: str | None = None,
        force: bool = False,
    ) -> tuple[str, str, CommandClass] | None:
        """Validate a decorated function and build its CommandClass.

        Without ``host_id`` the command sits under the function's own plugin. With
        one it sits under that host, and the function's plugin is the owner (#834).
        Returns (the plugin it sits under, the command name, the command), or None.
        """
        get_logger(self.plugin_id).debug("adding command from func %s", func.__name__)
        if hasattr(func, "__self__"):
            if hasattr(func.__self__, "name"):
                msg = (
                    f"func is from plugin {func.__self__.plugin_id} with name {func.__self__.name}"
                )
            else:
                msg = f"func is from plugin {func.__self__.plugin_id}"
            get_logger(self.plugin_id).debug("%s", msg)
        owner_id = None

        if not (
            isinstance(func, types.MethodType)
            and func.__name__.startswith("_command_")
            and hasattr(func, "command_data")
        ):
            get_logger(self.plugin_id).warning("Function is not a command: %s", func.__name__)
            return None

        if hasattr(func, "__self__") and hasattr(func.__self__, "plugin_id"):
            owner_id = func.__self__.plugin_id  # pyright: ignore reportGeneralTypeIssues
        else:
            get_logger(self.plugin_id).warning("Function does not have a plugin: %s", func.__name__)
            return None

        command_data = copy.deepcopy(func.command_data)  # pyright: ignore reportGeneralTypeIssues
        if not command_data.command["autoadd"] and not force:
            get_logger(self.plugin_id).debug(
                "Command %s in %s will not be added, autoadd set to False", func.__name__, owner_id
            )
            return None

        # Placeholders in the name, description and argument help are filled from the
        # plugin's attributes; a stray brace must skip only this command.
        current_string = ""
        try:
            if "name" in command_data.command:
                current_string = command_data.command["name"]
                command_name = current_string.format(**func.__self__.__dict__)
            else:
                command_name = func.__name__.replace("_command_", "")

            command_name = command_name.strip()

            if "name" in command_data.command["kwargs"]:
                del command_data.command["kwargs"]["name"]

            if "description" in command_data.argparse["kwargs"]:
                current_string = command_data.argparse["kwargs"]["description"]
                command_data.argparse["kwargs"]["description"] = current_string.format(
                    **func.__self__.__dict__
                )

            parser_kwargs = {"allow_abbrev": False, **command_data.argparse["kwargs"]}
            parser = argp.ArgumentParser(**parser_kwargs)
            for arg in command_data.arguments:
                current_string = arg["kwargs"]["help"]
                arg["kwargs"]["help"] = current_string.format(**func.__self__.__dict__)
                parser.add_argument(*arg["args"], **arg["kwargs"])
        except Exception:
            get_logger(self.plugin_id).error(
                "Command %s in %s skipped: could not build it from %r",
                func.__name__,
                owner_id,
                current_string,
                exc_info=True,
            )
            return None

        parser.add_argument("-h", "--help", help="show help", action="store_true")
        parser.formatter_class = functools.partial(
            _help_formatter, self.api, tokenize=functools.partial(_help_tokenize, self.api)
        )

        plugin_id = host_id or owner_id
        parser.prog = self.api("plugins.core.commands:command.format")(plugin_id, command_name)

        command_kwargs = copy.deepcopy(command_data.command["kwargs"])

        # if no group, add the group as the plugin_name
        if "group" not in command_kwargs:
            command_kwargs["group"] = plugin_id

        # build the command dict
        if "preamble" not in command_kwargs:
            command_kwargs["preamble"] = True
        if "format" not in command_kwargs:
            command_kwargs["format"] = True
        if "show_in_history" not in command_kwargs:
            command_kwargs["show_in_history"] = True

        if host_id:
            # an extension is listed in a section named after its owner (#834)
            command_kwargs["group"] = owner_id
            parser.epilog = f"Added by {owner_id.replace('plugins.', '')}"

        try:
            command = CommandClass(
                plugin_id, command_name, func, parser, owner_id=owner_id, **command_kwargs
            )
        except Exception:
            get_logger(self.plugin_id).error(
                "Error creating command %s: %s", func.__name__, command_kwargs, exc_info=True
            )
            return None

        return plugin_id, command_name, command

    @AddAPI(
        "command.add.for.plugin",
        description="add a command under another plugin that accepts it",
    )
    def _api_command_add_for_plugin(self, host_id: str, func: Callable[..., Any]) -> bool:
        """Add a command under another plugin's name (#834).

        @Yhost_id@w  = the plugin the command sits under; it must set
                       accepts_command_extensions_f
        @Yfunc@w     = a bound ``_command_`` method of the calling plugin, which owns it

        returns True when the command was added, False when it was refused
        """
        owner_id = getattr(getattr(func, "__self__", None), "plugin_id", None)
        if not isinstance(owner_id, str):
            log_to(
                [self.plugin_id],
                logging.WARNING,
                "command.add.for.plugin: %s is not a method of a plugin",
                getattr(func, "__name__", func),
            )
            return False
        targets = [owner_id, host_id, self.plugin_id]
        if host_id == owner_id:
            log_to(
                targets,
                logging.WARNING,
                "plugin %s cannot extend itself with %s",
                owner_id,
                func.__name__,
            )
            return False
        host = self.api("libs.plugins.loader:plugin.instance.get")(host_id)
        if host is None:
            log_to(
                targets,
                logging.WARNING,
                "%s cannot add %s: plugin %s is not loaded",
                owner_id,
                func.__name__,
                host_id,
            )
            return False
        if not getattr(host, "accepts_command_extensions_f", False):
            log_to(
                targets,
                logging.WARNING,
                "%s cannot add %s: plugin %s does not accept commands",
                owner_id,
                func.__name__,
                host_id,
            )
            return False
        return CommandsPlugin._add_extension(self, host_id, func)

    def _add_extension(self, host_id: str, func: Callable[..., Any]) -> bool:
        """Build and register one extension command; record it for reloads."""
        built = CommandsPlugin._build_command(self, func, host_id=host_id, force=True)
        if built is None:
            return False
        _, command_name, command = built
        owner_id = command.owner_id
        existing = self.command_data.get(host_id, {}).get(command_name)
        if existing is not None and existing.owner_id != owner_id:
            log_to(
                [owner_id, host_id, self.plugin_id],
                logging.WARNING,
                "%s cannot add command %s under %s: it already belongs to %s",
                owner_id,
                command_name,
                host_id,
                existing.owner_id,
            )
            return False
        self.update_command(host_id, command_name, command)
        entry = f"{host_id}.{command_name}"
        if entry not in self.commands_list:
            self.commands_list.append(entry)
        self.command_extensions.setdefault(host_id, {})[command_name] = (owner_id, func)
        log_to(
            [self.plugin_id, host_id, owner_id],
            logging.DEBUG,
            "added command %s.%s for %s",
            host_id,
            command_name,
            owner_id,
        )
        return True

    def add_extensions_for_plugin(self, host_id: str) -> None:
        """Re-add the extensions of a host that was reloaded; the host's own commands win."""
        for name, (owner_id, func) in list(self.command_extensions.get(host_id, {}).items()):
            if not CommandsPlugin._add_extension(self, host_id, func):
                self.command_extensions.get(host_id, {}).pop(name, None)
                log_to(
                    [owner_id, host_id, self.plugin_id],
                    logging.WARNING,
                    "dropped command %s of %s under %s",
                    name,
                    owner_id,
                    host_id,
                )
        if host_id in self.command_extensions and not self.command_extensions[host_id]:
            del self.command_extensions[host_id]

    def remove_extensions_for_owner(self, owner_id: str) -> None:
        """Remove the commands an unloaded plugin added under other plugins."""
        for host_id in list(self.command_extensions):
            names = [
                name
                for name, (owner, _) in self.command_extensions[host_id].items()
                if owner == owner_id
            ]
            for name in names:
                del self.command_extensions[host_id][name]
                command = self.command_data.get(host_id, {}).get(name)
                if command is not None and command.owner_id == owner_id:
                    del self.command_data[host_id][name]
                    counts = self.saved_command_counts.setdefault(host_id, {})
                    counts[name] = command.count
                    stats = self.saved_command_stats.setdefault(host_id, {})
                    stats[name] = dataclasses.asdict(command.stats)
                entry = f"{host_id}.{name}"
                if entry in self.commands_list:
                    self.commands_list.remove(entry)
            if not self.command_extensions[host_id]:
                del self.command_extensions[host_id]

    @RegisterToEvent(event_name="ev_plugin_unloaded")
    def _eventcb_plugin_unloaded(self) -> None:
        """A plugin was unloaded.

        registered to the plugin_unloaded event
        """
        if event_record := self.api("plugins.core.events:event.current.record.get")():
            if event_record["plugin_id"] != self.plugin_id:
                self.api(f"{self.plugin_id}:command.remove.for.plugin")(event_record["plugin_id"])
                self.remove_extensions_for_owner(event_record["plugin_id"])
            else:
                get_logger(self.plugin_id).debug(
                    "%s_plugin_unloaded: %s is me!", self.plugin_id, self.plugin_id
                )

    @AddAPI("command.format", description="get a command string formatted for a plugin")
    def _api_command_format(self, plugin_id: str, command: str) -> str:
        """Return a command string formatted for the plugin.

        EX: plugin_id: plugins.core.proxy
            command: info
            returns:
               #bp.core.proxy.info
        """
        return (
            f"{self.api('plugins.core.commands:command.prefix.get')()}."
            f"{plugin_id.replace('plugins.', '')}.{command}"
        )

    @AddAPI(
        "command.current.args.get",
        description="get the currently executing command args",
    )
    def _api_command_current_args_get(self) -> Mapping[str, Any]:
        """Get the current command args."""
        return get_command_args()

    @AddAPI("command.current.set", description="set the currently executing command")
    def _api_command_current_set(self, command: str) -> None:
        """Set the current command."""
        self.current_command = command

    @AddAPI("command.remove.for.plugin", description="remove all command data for a plugin")
    def _api_command_remove_for_plugin(self, plugin_id: str) -> None:
        """Remove all command data for a plugin.

        @Yplugin@w    = the plugin to remove commands for.

        this function returns no values
        """
        log_to(
            [self.plugin_id, plugin_id], logging.DEBUG, "removing commands for plugin %s", plugin_id
        )
        if self.api("libs.plugins.loader:plugin.id.is.valid")(plugin_id):
            # remove commands from _command_list that belong to plugin_id
            prefix = f"{plugin_id}."
            self.commands_list = [
                command for command in self.commands_list if not command.startswith(prefix)
            ]
            # drop the command data, keeping the counts for a reload
            removed = self.command_data.pop(plugin_id, {})
            CommandsPlugin._save_command_data(self, plugin_id, removed)

    def _save_command_data(self, plugin_id: str, commands: dict[str, CommandClass]) -> None:
        """Save the counts and error stats of a plugin's commands for a later re-add."""
        if not commands:
            return
        self.saved_command_counts[plugin_id] = {name: cmd.count for name, cmd in commands.items()}
        stats = {
            name: dataclasses.asdict(cmd.stats)
            for name, cmd in commands.items()
            if hasattr(cmd, "stats")
        }
        if stats:
            self.saved_command_stats[plugin_id] = stats

    @AddAPI("command.prefix.get", description="get the current command prefix")
    def _api_command_prefix_get(self) -> str:
        """Get the current command prefix.

        returns the current command prefix as a string
        """
        prefix: str = self.api("plugins.core.settings:setting.get")(self.plugin_id, "cmdprefix")
        return prefix

    @AddAPI("command.help.format", description="format a help string for a command")
    def _api_command_help_format(self, plugin_id: str, command_name: str) -> str:
        """Get the help for a command.

        @Yplugin@w        = the plugin the command is in
        @Ycommand_name@w  = the command name.

        returns the help message as a string
        """
        # get the command data for the plugin

        if self.api("libs.plugins.loader:plugin.id.is.valid")(plugin_id) and (
            command_data := self.get_command_data_from_plugin(plugin_id, command_name)
        ):
            return command_data.arg_parser.format_help()

        return ""

    @AddAPI("command.data.get", description="get the command data for a plugin")
    def _api_command_data_get(self, plugin_id: str) -> dict[str, Any]:
        """Get the data for commands for the specified plugin.

        @Yplugin@w   = the plugin the command is in.

        returns a dictionary of commands
        """
        if self.api("libs.plugins.loader:plugin.id.is.valid")(plugin_id):
            return self.command_data.get(plugin_id, {})
        return {}

    @AddAPI("command.line.run", description="run a line as if the user had typed it")
    def _api_command_line_run(self, line: str, *, show_in_history: bool = False) -> None:
        """Run a line as if the user had typed it.

        @Yline@w             = the line to run; a #bp command runs, anything else goes to the MUD
        @Yshow_in_history@w  = record the line in the command history, default False

        The line goes through the usual input path: the command separator splits it,
        and the MUD command queue and trigger echo handling apply. The line is owned
        by the calling plugin, and runs for the client whose input is being handled,
        if any.

        A line run while an input line is being handled is sent in that line's place,
        after the input's earlier lines and before its later ones.
        """
        owner_id = self.api("libs.api:caller.owner.get")()
        event_record = self.api("plugins.core.events:event.current.record.get")()
        client_id = event_record.get("client_id") if event_record else None
        anchor = event_record.get("line") if event_record else None
        with resending_in_place_of(anchor):
            execute_line(
                line, owner_id=owner_id, client_id=client_id, show_in_history=show_in_history
            )

    @AddAPI("command.run", description="run a command and return the output")
    def _api_command_run(
        self, plugin_id: str, command_name: str, argument_string: str = "", format: bool = False
    ) -> tuple[bool | None, list[str]]:
        """Run a command and return the output.

        @Yplugin_id@w          = the plugin_id the command is in
        @Ycommand_name@w    = the command name
        @Yargument_string@w = the string of parameters for the command.

        returns a tuple
          first item:
            True if the command was successful
            False if the command was not successful
            None if the command was not found
          second item:
            a list of strings for the output of the command
        """
        log_to(
            [self.plugin_id, plugin_id],
            logging.DEBUG,
            "running command %s from plugin %s with arguments %s",
            command_name,
            plugin_id,
            argument_string,
        )
        if command := self.get_command_data_from_plugin(plugin_id, command_name):
            result = command.run(argument_string, format)
            success, message = result.success, result.message
            if not success:
                log_to(
                    [self.plugin_id, plugin_id],
                    logging.DEBUG,
                    "command %s from plugin %s failed with message %s",
                    command_name,
                    plugin_id,
                    message,
                    stack_info=True,
                )
            return success, message

        log_to(
            [self.plugin_id, plugin_id],
            logging.WARNING,
            "command %s from plugin %s not found",
            command_name,
            plugin_id,
            stack_info=True,
        )
        return None, []

    @AddAPI(
        "command.run.structured", description="run a command by name and return a structured reply"
    )
    def _api_command_call(self, command: str, argument_string: str = "") -> dict[str, Any]:
        """Run one command by its exact name and return a structured reply.

        @Ycommand@w          = the command, as ``core.web.status`` (``#bp.`` and ``plugins.``
                               prefixes are accepted)
        @Yargument_string@w = the string of arguments for the command

        returns a dictionary
          ok:     True if the command succeeded
          reason: "" when ok, else one of ``unknown_command``, ``bad_arguments``,
                  ``failed`` or ``error``
          lines:  the output lines of the command, with colour codes
          data:   what the command passed to ``command.reply.data.set``, or None

        There is no fuzzy matching. The output is returned, never
        sent to a client, and ``commands_args_modify`` is not raised.
        """
        reply: dict[str, Any] = {
            "ok": False,
            "reason": "unknown_command",
            "lines": [],
            "data": None,
        }
        found = self._call_lookup(command)
        if found is None:
            return reply
        box = _ReplyData()
        token = _reply_data.set(box)
        try:
            result = found.run(argument_string, False)
        except Exception:
            log_to(
                [self.plugin_id],
                logging.ERROR,
                "command.run.structured of %s raised",
                found.full_cmd,
                exc_info=True,
            )
            reply["reason"] = "error"
            return reply
        finally:
            _reply_data.reset(token)
        reply["lines"] = list(result.message)
        reply["data"] = box.value
        if result.success:
            reply["ok"] = True
            reply["reason"] = ""
        elif result.reason in _BAD_ARGUMENT_REASONS:
            reply["reason"] = "bad_arguments"
        elif result.reason == "function returned False":
            reply["reason"] = "failed"
        else:
            reply["reason"] = "error"
        return reply

    def _call_lookup(self, command: str) -> CommandClass | None:
        """Find a command by its exact name for `command.run.structured`, or None."""
        if not isinstance(command, str) or not command or any(c.isspace() for c in command):
            return None
        split = self.find_command_split_command_string(command)
        if not split.found or len(split.parts) != 3 or not split.parts[2]:
            return None
        if split.plugin != f"plugins.{split.parts[0]}.{split.parts[1]}":
            return None
        return self.get_command_data_from_plugin(split.plugin, split.parts[2])

    @AddAPI(
        "command.reply.data.set",
        description="give the running command call structured data for its reply",
    )
    def _api_command_reply_data_set(self, value: Any) -> bool:
        """Set the structured data of the reply to the running `command.run.structured`.

        @Yvalue@w = the data; it must be json serialisable

        Outside a `command.run.structured`, or if the value is not
        json serialisable, nothing is set and this returns False.
        """
        box = _reply_data.get()
        if box is None:
            return False
        try:
            json.dumps(value)
        except (TypeError, ValueError):
            return False
        box.value = value
        return True

    def add_command_to_history(self, command: str) -> None:
        """Add to the command history.

        Args:
            command: The command string to add to history.

        Returns:
            True if successful, False if not successful.

        """
        # remove existing
        if command in self.command_history_data:
            self.command_history_data.remove(command)

        # append the command
        self.command_history_data.append(command)

        # if the size is greater than historysize, pop the first item
        if len(self.command_history_data) > self.api("plugins.core.settings:setting.get")(
            self.plugin_id, "historysize"
        ):
            self.command_history_data.pop(0)

        # sync command history
        self.command_history_dict.sync()

    # retrieve a command from a plugin
    def get_command_data_from_plugin(self, plugin_id: str, command: str) -> CommandClass | None:
        """Get the command from the plugin data.

        Args:
            plugin_id: The ID of the plugin.
            command: The command to retrieve.

        Returns:
            None if not found, the CommandClass if found.

        """
        # find the instance
        if self.api("libs.plugins.loader:plugin.id.is.valid")(plugin_id) and (
            data := self.command_data.get(plugin_id, {})
        ):
            # return the command
            return data.get(command, None)

        return None

    # update a command
    def update_command(self, plugin_id: str, command_name: str, command: CommandClass) -> bool:
        """Update a command.

        Args:
            plugin_id: The ID of the plugin that owns the command.
            command_name: The name of the command to update.
            command: The new CommandClass instance with updated data.

        Returns:
            True if successful, False if not successful.

        """
        if not self.api("libs.plugins.loader:plugin.id.is.valid")(plugin_id):
            log_to(
                [plugin_id, self.plugin_id],
                logging.DEBUG,
                "commands - update_command: plugin %s does not exist",
                plugin_id,
            )
            return False

        if plugin_id not in self.command_data:
            self.command_data[plugin_id] = {}

        plugin_command_data = self.command_data[plugin_id]

        if command_name not in plugin_command_data and not self.api.startup:
            log_to(
                [plugin_id, self.plugin_id],
                logging.DEBUG,
                "commands - update_command: plugin %s does not have command %s",
                plugin_id,
                command_name,
            )

        # update any items from the old command to the new command
        if command_name in plugin_command_data:
            old = plugin_command_data[command_name]
            command.count = old.count
            if (old_stats := getattr(old, "stats", None)) is not None:
                command.stats = old_stats
        elif command_name in (saved := self.saved_command_counts.get(plugin_id, {})):
            command.count = saved.pop(command_name)
            if not saved:
                self.saved_command_counts.pop(plugin_id, None)

        if command_name not in plugin_command_data and command_name in (
            saved_stats := self.saved_command_stats.get(plugin_id, {})
        ):
            command.stats = CommandStats(**saved_stats.pop(command_name))
            if not saved_stats:
                self.saved_command_stats.pop(plugin_id, None)

        plugin_command_data[command_name] = command

        return True

    def pass_through_command_from_event(self) -> None:
        """Pass through data to the mud.

        this assumes the command is not a #bp command

        Arguments:
          required:
            event_data - the data from the to_mud event

        returns the updated event
        """
        if not (event_record := self.api("plugins.core.events:event.current.record.get")()):
            return

        # a line typed with echo off takes no part in the repeat-command check and is
        # neither stored nor logged (#695)
        if event_record["line"].mask_log:
            self.api("plugins.core.settings:setting.set")(self.plugin_id, "cmdcount", 0)
            self.api("plugins.core.settings:setting.set")(self.plugin_id, "lastcmd", "")
            return

        original_command = event_record["line"].line

        # if the command is the same as the last command, do antispam checks
        if original_command == self.api("plugins.core.settings:setting.get")(
            self.plugin_id, "lastcmd"
        ):
            self.api("plugins.core.settings:setting.set")(
                self.plugin_id,
                "cmdcount",
                self.api("plugins.core.settings:setting.get")(self.plugin_id, "cmdcount") + 1,
            )

            # if the command has been sent spamcount times, then we send an antispam
            # command in between
            if self.api("plugins.core.settings:setting.get")(
                self.plugin_id, "cmdcount"
            ) == self.api("plugins.core.settings:setting.get")(self.plugin_id, "spamcount"):
                event_record.addupdate(UpdateFlag.MODIFY, "Antispam Command sent", savedata=False)
                get_logger(self.plugin_id).debug(
                    "sending antspam command: %s",
                    self.api("plugins.core.settings:setting.get")(
                        "plugins.core.commands", "antispamcommand"
                    ),
                )
                SendDataDirectlyToMud(
                    NetworkData(
                        self.api("plugins.core.settings:setting.get")(
                            self.plugin_id, "antispamcommand"
                        )
                    ),
                )()

                self.api("plugins.core.settings:setting.set")(self.plugin_id, "cmdcount", 0)
                return
        else:
            # the command does not match the last command
            self.api("plugins.core.settings:setting.set")(self.plugin_id, "cmdcount", 0)
            get_logger(self.plugin_id).debug("resetting command to %s", original_command)
            self.api("plugins.core.settings:setting.set")(
                self.plugin_id, "lastcmd", original_command
            )

    def proxy_help(self, header: str, header2: str, data: Any) -> list[str]:
        """Print the proxy help.

        Args:
            header: The main header to print.
            header2: The secondary header to print.
            data: The help data to display.

        Returns:
            The formatted help data as a list of strings.

        """
        newoutput = [
            "",
            *self.api(f"{self.plugin_id}:output.header.format")(header),
            "To send a command to the proxy, prefix it with a #bp",
            "Commands are not required to start with 'plugins'",
            "However, they must include the package",
            "The proxy will do its best to find the correct command",
            "Valid:     #bp.core.proxy.info -h",
            "           #bp.c.proxy",
            "           #bp.co.prox",
            "Not Valid: #bp.proxy.info -h",
            "           #bp.proxy",
        ]
        if header2:
            line_length = self.api("plugins.core.proxy:line.length.get")()
            newoutput.extend(("".join(["@B", f"{header2}"]), "".join(["@B", "-" * line_length])))
        newoutput.extend(data)
        newoutput.append("")

        return newoutput

    def error_command_not_found_in_plugin(
        self, plugin_id: str, command: str | None = None
    ) -> list[str]:
        """Command not found in plugin."""
        message = []
        if command:
            line_length = self.api("plugins.core.proxy:line.length.get")()
            message = [
                self.api("plugins.core.utils:line.cap")(
                    f"{'-' * (line_length - 2)}",
                    "+",
                    color="@B",
                    line_length=line_length,
                    space=False,
                    fullcolor=True,
                ),
                self.api("plugins.core.utils:string.center.colored")(
                    f"@RError - Plugin {plugin_id.replace('plugins.', '')} has no command"
                    f"{f' : {command}' if command else ''}@w",
                    filler_character="-",
                    length=line_length,
                    filler_color="@B",
                    endcaps=True,
                ),
            ]

        message.extend(
            [
                *[
                    line.replace("plugins.", "")
                    for line in self.api(f"{self.plugin_id}:command.list.formatted")(plugin_id)
                ],
            ]
        )

        if not command:
            # a valid plugin named with no command gets its own help, not the error wrapper
            return ["", *message, ""]

        return self.proxy_help("Proxy Help", "", message)

    def error_plugin_not_found(
        self, plugin_id: str | None = None, package: str | None = None
    ) -> list[str]:
        """Plugin not found."""
        message = []
        if plugin_id:
            line_length = self.api("plugins.core.proxy:line.length.get")()
            message = [
                self.api("plugins.core.utils:line.cap")(
                    f"{'-' * (line_length - 2)}",
                    "+",
                    color="@B",
                    line_length=line_length,
                    space=False,
                    fullcolor=True,
                ),
                self.api("plugins.core.utils:string.center.colored")(
                    f"@RError - Unknown plugin{f' : {plugin_id}' if plugin_id else ''}@w",
                    filler_character="-",
                    length=line_length,
                    filler_color="@B",
                    endcaps=True,
                ),
            ]

        plugins = [
            line.replace("plugins.", "")
            for line in self.api("libs.plugins.loader:plugin.list.in.package")(package)
        ]

        message.extend(
            [
                *self.api(f"{self.plugin_id}:output.header.format")(
                    f"Available Plugins in {package}"
                ),
                *self.api("plugins.core.utils:column.format")(
                    plugins, cols=3, columnwise=False, gap=6
                ),
            ]
        )
        return self.proxy_help("Proxy Help", "", message)

    def error_package_not_found(self, package: str | None = None) -> list[str]:
        """Package not found."""
        line_length = self.api("plugins.core.proxy:line.length.get")()
        message = [
            self.api("plugins.core.utils:line.cap")(
                f"{'-' * (line_length - 2)}",
                "+",
                color="@B",
                line_length=line_length,
                space=False,
                fullcolor=True,
            ),
            self.api("plugins.core.utils:string.center.colored")(
                f"@RError - Unknown package{f' : {package}' if package else ''}@w",
                filler_character="-",
                length=line_length,
                filler_color="@B",
                endcaps=True,
            ),
            *self.api(f"{self.plugin_id}:output.header.format")("Available Packages"),
            *[
                line.replace("plugins.", "")
                for line in self.api("libs.plugins.loader:package.list")(active_only=True)
            ],
        ]
        return self.proxy_help("Proxy Help", "", message)

    def find_command_only_prefix(self) -> list[str]:
        """Found only the command_prefix."""
        # found just the command prefix
        # get the list of packages
        message = [
            *self.api(f"{self.plugin_id}:output.header.format")("Available Packages"),
            *[
                line.replace("plugins.", "")
                for line in self.api("libs.plugins.loader:package.list")(active_only=True)
            ],
        ]
        return self.proxy_help("Proxy Help", "", message)

    def find_command(self, command_line: str) -> CommandLookup:
        """Find a command from the client."""
        resolved = _resolve_command(self, command_line)
        split = resolved.split
        command_str = resolved.command_str

        if resolved.kind == "prefix_only":
            return CommandLookup(None, "", False, "Proxy Help", self.find_command_only_prefix())
        if split is not None:
            if resolved.kind == "bad_package":
                # did not get a package, so output the list of packages
                output = self.error_package_not_found(split.parts[0])
                return CommandLookup(None, "", False, command_str, output)
            if resolved.kind == "bad_plugin":
                # did not get a plugin, so output the list of plugins in the package
                output = self.error_plugin_not_found(split.parts[1], split.package)
                return CommandLookup(None, "", False, command_str, output)
            if resolved.kind == "bare_plugin":
                # a bare plugin shows its help, whatever arguments follow (#733, #862)
                output = self.error_command_not_found_in_plugin(split.plugin, "")
                return CommandLookup(None, "", False, command_str, output)
            if resolved.kind == "no_command":
                # did not get a command, so output the list of commands in the plugin
                output = self.error_command_not_found_in_plugin(
                    split.plugin, resolved.command_token
                )
                return CommandLookup(None, "", False, command_str, output)

        # got it all
        command_item = resolved.command
        if command_item is None or split is None:
            raise RuntimeError("a resolved command has no command")

        return CommandLookup(
            command_item,
            split.args,
            command_item.show_in_history,
            f"found {command_item.full_cmd}",
            [],
        )

    @AddAPI(
        "command.secret.offset.get",
        description="get where the secret text starts in a typed line, or None",
    )
    def _api_command_secret_offset_get(self, line: str, declared_only: bool = False) -> int | None:
        """Return the index in ``line`` where its secret text starts, or None.

        The line is split on the command separator as the dispatcher splits it, and each
        segment that starts with the command prefix is resolved with the dispatcher's own
        lookup. The earliest offset wins, and the log masks everything from there on.

        @Yline@w           = the typed line
        @Ydeclared_only@w  = only count a segment that resolves to a command that declares a
                             secret argument, not one that resolves to no command
        """
        commandprefix = self.api("plugins.core.settings:setting.get")(self.plugin_id, "cmdprefix")
        text = line.rstrip("\r\n")
        regex = self.api.command_split_regex
        starts = [0]
        if regex:
            starts.extend(match.end() for match in re.finditer(regex, text))
        ends = [*starts[1:], len(text)]
        for start, end in zip(starts, ends, strict=True):
            segment = text[start:end]
            if not starts_with_command_prefix(segment, commandprefix):
                continue
            offset = self._segment_secret_offset(segment, commandprefix, declared_only)
            if offset is not None:
                return start + offset
        return None

    def _segment_secret_offset(
        self, segment: str, commandprefix: str, declared_only: bool
    ) -> int | None:
        """Return the secret offset inside one segment, or None."""
        stripped = segment.lstrip()
        lead = len(segment) - len(stripped)
        resolved = _resolve_command(self, stripped)
        word = stripped.split(" ", 1)[0]
        if resolved.kind in ("prefix_only", "bare_plugin"):
            return None
        command = resolved.command
        if command is not None and resolved.split is not None:
            if not command.secret_args:
                return None
            # the matcher accepts words longer than the name; keep the typed word only
            # when the resolved name starts with it, otherwise mask from the name on
            if not self._word_is_plain(word, resolved, command, commandprefix):
                return lead + self._component_start(word, resolved, commandprefix)
            args = resolved.split.args
            inner = command.secret_offset(args)
            if inner is None or not args[inner:].strip():
                return None
            return lead + len(word) + 1 + inner
        if declared_only:
            return None
        # no command: keep the word as typed and mask what follows it
        if not stripped[len(word) + 1 :].strip():
            return None
        return lead + len(word) + 1

    @staticmethod
    def _component_start(word: str, resolved: _Resolved, commandprefix: str) -> int:
        """Return where the command name part of the typed ``word`` starts."""
        rest = word.removeprefix(commandprefix).removeprefix(".")
        base = len(word) - len(rest)
        pieces = rest.split(".")
        index = 2 if pieces[0] != "plugins" else 3
        index = min(index, len(pieces) - 1)
        return base + sum(len(piece) + 1 for piece in pieces[:index])

    def _word_is_plain(
        self, word: str, resolved: _Resolved, command: CommandClass, commandprefix: str
    ) -> bool:
        """Return True when ``word`` ends with a typed command name that the name starts with."""
        start = self._component_start(word, resolved, commandprefix)
        typed = word[start:]
        return bool(typed) and command.name.startswith(typed)

    def find_command_split_command_string(self, command_str: str) -> CommandSplit:
        """Split a command string into its parts."""
        commandprefix = self.api("plugins.core.settings:setting.get")(self.plugin_id, "cmdprefix")

        cmd_args_split = command_str.split(" ", 1)
        command_str = cmd_args_split[0]
        command_args = cmd_args_split[1] if len(cmd_args_split) > 1 else ""
        get_logger(self.plugin_id).debug(
            "looking for %s, %s, %s", command_str, command_str, command_args
        )

        # remove the command prefix (and the '.' after it) before splitting
        command_str = command_str.removeprefix(commandprefix).removeprefix(".")

        # split the command by the '.'
        command_split = command_str.split(".")
        get_logger(self.plugin_id).debug("command_split=%r", command_split)

        # remove the literal 'plugins' string
        if command_split[0] == "plugins":
            del command_split[0]

        get_logger(self.plugin_id).debug("2: command_split=%r", command_split)

        # make sure there are two items in the list
        if len(command_split) == 1:
            command_split.append("")

        plugin_id_temp_str = f"{command_split[0]}.{command_split[1]}"

        match = self.api("libs.plugins.loader:plugin.id.match")(
            plugin_id_temp_str, active_only=True
        )

        found = False
        tmessage = ""
        if match.package and match.plugin:
            found = True
        elif match.package:
            tmessage = "Bad Plugin"
            found = False
        else:
            tmessage = "Bad Package"
            found = False

        return CommandSplit(
            found, match.package, match.plugin, tmessage, command_split, command_args
        )

    @staticmethod
    def _command_token(event_record: Any) -> str:
        """Return only the command word of the line, never its arguments.

        The arguments are user input, so they stay out of the ERROR log. This
        never raises, because it runs inside an exception handler.
        """
        try:
            line = event_record["line"].line
            if not isinstance(line, str):
                return "<unknown>"
            words = line.lstrip().split(None, 1)
            return words[0] if words else "<empty>"
        except Exception:
            return "<unknown>"

    def run_internal_command_from_event(self) -> None:
        """Run the internal command from the client event.

        Any failure on the path (finding the command, formatting or sending the
        output) is logged and reported to the client as `Error running command`
        rather than being left to the event system, which would drop the line
        without a reply (#397).
        """
        if not (event_record := self.api("plugins.core.events:event.current.record.get")()):
            return
        clients = [event_record["client_id"]] if event_record["client_id"] else None

        event_record["line"].send = False

        with output_to_client(event_record["client_id"] or None):
            try:
                # leading whitespace is kept on the line for the MUD (#52), but a proxy
                # command is parsed from the left-stripped text
                lookup = self.find_command(event_record["line"].line.lstrip())
                command_item = lookup.command
                command_args = lookup.args
                show_in_history = lookup.show_in_history
                notes = lookup.notes
                message = lookup.message

                if message:
                    if isinstance(message, str):
                        message = [message]
                    if isinstance(message, list):
                        message = NetworkData(message, owner_id="run_internal_command_from_event")
                    SendDataDirectlyToClient(message, clients=clients)()

                if event_record["showinhistory"] != show_in_history:
                    event_record["showinhistory"] = show_in_history
                    event_record.addupdate(
                        UpdateFlag.MODIFY,
                        f"show_in_history set to {show_in_history}",
                        savedata=False,
                    )

                shown_args = (
                    command_item.masked_args(command_args) if command_item else command_args
                )
                event_record.addupdate(
                    UpdateFlag.INFO,
                    f"find_command returned {notes}, arg string: '{shown_args}'",
                    savedata=False,
                )

                if command_item:
                    get_logger(self.plugin_id).debug(
                        "found command %s.%s", command_item.plugin_id, command_item.name
                    )

                    if (
                        command_args
                        and not command_item.literal_args
                        and not event_record["line"].mask_log
                    ):
                        command_args = modify_command_args(
                            self.api, command_item, command_args, event_record
                        )

                    result = command_item.run(command_args, format=command_item.format)
                    success, error = result.success, result.reason

                    # a line refused for its argument length is not recorded in the history
                    if error == ARGUMENTS_TOO_LONG_REASON:
                        event_record["showinhistory"] = False

                    if success:
                        event_record.addupdate(
                            UpdateFlag.INFO,
                            "run_command returned success",
                            savedata=False,
                        )
                    else:
                        event_record.addupdate(
                            UpdateFlag.INFO, f"run_command returned error: {error}", savedata=False
                        )

                    # run_finish always returns the output as a list of lines.
                    if result.message:
                        SendDataDirectlyToClient(
                            NetworkData(result.message, owner_id="run_internal_command_from_event"),
                            clients=clients,
                        )()
            except Exception:
                log_to(
                    [self.plugin_id],
                    logging.ERROR,
                    "Error running command: %s",
                    self._command_token(event_record),
                    exc_info=True,
                )
                try:
                    SendDataDirectlyToClient(
                        NetworkData(
                            ["Error running command"], owner_id="run_internal_command_from_event"
                        ),
                        clients=clients,
                    )()
                except Exception:
                    log_to(
                        [self.plugin_id],
                        logging.ERROR,
                        "Could not tell the client about the command error",
                        exc_info=True,
                    )

    @AddAPI("summary.get.for.plugin", description="get summary data for a plugin")
    def _api_summary_get_for_plugin(self, plugin_id: str) -> list[str]:
        """Return stats for the plugin."""
        msg: list[str] = []

        if plugin_id == self.plugin_id:
            msg.extend(
                (
                    self.api("plugins.core.utils:string.center.colored")(
                        "Overall Command Data", "=", filler_color="@G"
                    ),
                    f"Total Commands for all plugins : {len(self.commands_list)}",
                    "",
                    self.api("plugins.core.utils:string.center.colored")(
                        f"{self.plugin_id} specific data", "=", filler_color="@G"
                    ),
                )
            )

        command_data = self.api(f"{self.plugin_id}:command.data.get")(plugin_id)

        commands = [command.name for command in command_data.values()]

        command_str = "".join(f"{'':<26}{item}\n" for item in commands)

        count = len(commands)

        msg.extend(
            [
                f"{f'{count} Commands':<23} : {command_str.strip()}",
            ]
        )

        return msg

    @AddAPI("detail.get.for.plugin", description="get detailed data for a plugin")
    def _api_detail_get_for_plugin(self, plugin_id: str) -> list[str]:
        """Get detailed data for a plugin."""
        command_data = self.api(f"{self.plugin_id}:command.data.get")(plugin_id)

        if not command_data:
            return ["None"]

        columns = [
            {"name": "Command Name", "key": "name", "width": 20},
            {"name": "Function", "key": "function_name", "width": 20},
        ]

        sorted_keys = sorted(command_data.keys())
        data = [
            {
                "name": command_data[command].name,
                "function_name": command_data[command].function.__name__,
            }
            for command in sorted_keys
        ]

        count = len(data)

        return [
            *self.api("plugins.core.utils:table.format")(
                f"{count} Commands for plugin: {plugin_id}", data, columns
            )
        ]

    @RegisterToEvent(event_name="ev_to_mud_data_modify")
    def _eventcb_check_for_command(self) -> None:
        """Check if the line is a command from the client.

        if it is, the command is parsed and executed
        and the output sent to the client.
        """
        commandprefix = self.api("plugins.core.settings:setting.get")(self.plugin_id, "cmdprefix")

        if not (event_record := self.api("plugins.core.events:event.current.record.get")()):
            return

        if self.current_input_event == event_record:
            get_logger(self.plugin_id).debug(
                "current_input_event: %s is being processed, skipping", self.current_input_event
            )
            self.current_input_event = None
            return

        self.current_input_event = event_record

        # the flag is shared by every line of the input, so a line's own result must not
        # reach the next line (#390): read this line's value, then put the input's back
        input_show_in_history = event_record["showinhistory"]

        if starts_with_command_prefix(event_record["line"].line, commandprefix):
            self.run_internal_command_from_event()

        else:
            self.pass_through_command_from_event()

        # an input that asked not to be recorded (a rerun from `!`, #525) stays unrecorded
        # whatever the command lookup found for the line
        line_show_in_history = input_show_in_history and event_record["showinhistory"]
        event_record["showinhistory"] = input_show_in_history

        # a line typed with echo off is not recorded in the history (#695)
        if (
            line_show_in_history
            and not event_record["line"].internal
            and not event_record["line"].mask_log
        ):
            self.add_command_to_history(event_record["line"].line)

        self.current_input_event = None

    def format_command_list(self, command_list: list[CommandClass]) -> list[str]:
        """Format a list of commands by a category.

        Args:
            command_list: The list of CommandClass instances to format.

        Returns:
            A list of strings for the formatted commands.

        """
        message: list[str] = []
        output_header_color = self.api("plugins.core.settings:setting.get")(
            "plugins.core.commands", "output_header_color"
        )
        for i in command_list:
            if i.arg_parser.description:
                tlist = i.arg_parser.description.splitlines()
                if not tlist[0]:
                    tlist.pop(0)
                message.append(
                    f"  {output_header_color}{i.name.replace('plugins.', ''):<10}@w : {tlist[0]}"
                )

        return message

    @AddAPI(
        "command.list.formatted",
        description="return a formatted list of commands for a plugin",
    )
    def _api_command_list_formatted(self, plugin_id: str) -> list[str]:
        """Build a table of commands for a plugin.

        Args:
            plugin_id: The ID of the plugin to build commands from.

        Returns:
            A list of strings for the list of commands.

        """
        if not self.api("libs.plugins.loader:plugin.id.is.valid")(plugin_id):
            return []

        output_subheader_color = self.api("plugins.core.settings:setting.get")(
            self.plugin_id, "output_subheader_color"
        )

        commands: dict[str, CommandClass] = self.command_data.get(plugin_id, {})

        message: list[str] = self.api(f"{self.plugin_id}:output.header.format")(
            f"Available Commands in {plugin_id.replace('plugins.', '')}"
        )

        # `set` only does something for a plugin with a visible setting (every plugin has a
        # hidden `_version`), so leave it out of the list otherwise. The command stays registered.
        has_settings = any(
            not info.hidden
            for info in self.api("plugins.core.settings:setting.list")(plugin_id).values()
        )

        groups: dict[str, list[CommandClass]] = {}
        for i in sorted(commands.keys()):
            if i != "default":
                if i == "set" and commands[i].group == "Base" and not has_settings:
                    continue
                if commands[i].group not in groups:
                    groups[commands[i].group] = []

                groups[commands[i].group].append(commands[i])

        if plugin_id in groups:
            message.append(
                output_subheader_color
                + "-" * 5
                + " "
                + plugin_id.replace("plugins.", "")
                + " "
                + "-" * 5
                + "@w"
            )
            message.extend(self.format_command_list(groups[plugin_id]))
            message.append("")
        elif all(group in ("Base", "Debug/Info") for group in groups):
            message.append(f"{plugin_id.replace('plugins.', '')} has no commands of its own")
            message.append("")

        for group in sorted(groups.keys()):
            if group not in ["Base", "Debug/Info", plugin_id]:
                message.append(
                    output_subheader_color
                    + "-" * 5
                    + " "
                    + group.replace("plugins.", "")
                    + " "
                    + "-" * 5
                    + "@w"
                )
                message.extend(self.format_command_list(groups[group]))
                message.append("")

        message.append(output_subheader_color + "-" * 5 + " " + "Base" + " " + "-" * 5 + "@w")
        message.extend(self.format_command_list(groups.get("Base", [])))
        message.append("")

        return message

    @AddAPI("plugin.list.formatted", description="return a formatted list of all plugins")
    def _api_plugin_list_formatted(self, package: str | None = None) -> list[str]:
        """List all plugins."""
        if package:
            plugin_id_list = [
                item.replace("plugins.", "")
                for item in self.api("libs.plugins.loader:plugin.list.in.package")(package)
            ]
        else:
            plugin_id_list = [
                item.replace("plugins.", "")
                for item in self.api("libs.plugins.loader:plugin.list.loaded")()
            ]

        if plugin_id_list := sorted(plugin_id_list):
            formatted: list[str] = self.api("plugins.core.utils:column.format")(
                plugin_id_list, cols=3, columnwise=False, gap=6
            )
            return formatted
        return ["No plugins found"]

    @AddCommand(shelp="list commands", show_in_history=False)
    @AddParser(description="list commands in a plugin")
    @AddArgument("plugin", help="the plugin to see help for", default="", nargs="?")
    @AddArgument(
        "command",
        help="the command in the plugin (not required)",
        default="",
        nargs="?",
    )
    def _command_list(self, _: Any = None) -> CommandResult:
        """@G%(name)s@w - @B%(cmdname)s@w.

        list commands.

        @CUsage@w: @B%(cmdname)s@w @Yplugin@w
          @Yplugin@w    = The plugin to list commands for (optional)
        """
        args = self.api("plugins.core.commands:command.current.args.get")()

        message = []
        command = args["command"]
        plugin_id = args["plugin"]

        if not self.api("libs.plugins.loader:plugin.id.is.valid")(plugin_id):
            return CommandResult(
                True, self.api(f"{self.plugin_id}:plugin.list.formatted")(package=plugin_id)
            )

        if plugin_commands := self.command_data.get(plugin_id, {}):
            if command and command in plugin_commands:
                help_message = plugin_commands[command].arg_parser.format_help().splitlines()
                message.extend(help_message)
            else:
                message.extend(self.api(f"{self.plugin_id}:command.list.formatted")(plugin_id))
        else:
            message.append(f"There are no commands in plugin {plugin_id}")

        return CommandResult(True, message)

    def command_detail_data(self, command: CommandClass) -> list[dict[str, str]]:
        """Build the rows shown by the detail command."""

        def fmt(value: Any) -> str:
            if value is None:
                return "Never"
            return str(value.strftime(self.api.time_format))

        return [
            {"item": "Plugin", "value": command.plugin_id},
            *(
                [{"item": "Owner", "value": command.owner_id}]
                if command.owner_id != command.plugin_id
                else []
            ),
            {"item": "Group", "value": command.group},
            {"item": "Function", "value": command.function.__name__},
            {"item": "Calls (lifetime)", "value": str(command.count)},
            {"item": "Calls since reload", "value": str(command.count_since_reload)},
            {"item": "Errors", "value": str(command.stats.error_count)},
            {"item": "Last error", "value": command.stats.last_error or "None"},
            {"item": "Last error time", "value": fmt(command.stats.last_error_time)},
            {"item": "Last run start", "value": fmt(command.last_run_start_time)},
            {"item": "Last run end", "value": fmt(command.last_run_end_time)},
        ]

    @AddCommand(shelp="show details for a command", show_in_history=False)
    @AddParser(description="show the usage and error details for a command")
    @AddArgument("command", help="the command, e.g. core.commands.list", default="", nargs="?")
    def _command_detail(self, _: Any = None) -> CommandResult:
        """@G%(name)s@w - @B%(cmdname)s@w.

        show details for a command: call counts, errors and last run times.

        @CUsage@w: @B%(cmdname)s@w @Ycommand@w
          @Ycommand@w    = The command, such as core.commands.list
        """
        args = self.api("plugins.core.commands:command.current.args.get")()
        if not args["command"]:
            return CommandResult(False, [])

        lookup = self.find_command(args["command"])
        command_item = lookup.command
        if command_item is None:
            return CommandResult(True, lookup.message)

        columns = [
            {"name": "Item", "key": "item", "width": 20},
            {"name": "Value", "key": "value", "width": 40},
        ]
        return CommandResult(
            True,
            self.api("plugins.core.utils:table.format")(
                f"Command: {command_item.full_cmd}", self.command_detail_data(command_item), columns
            ),
        )

    @AddCommand(
        shelp="run a command in history",
        show_in_history=False,
        preamble=False,
        format=False,
        name="!",
    )
    @AddParser(description="run a command in history")
    @AddArgument("number", help="the history # to run", default=-1, nargs="?", type=int)
    def _command_run_history(self) -> CommandResult:
        """@G%(name)s@w - @B%(cmdname)s@w.

        act on the command history.

        @CUsage@w: @B%(cmdname)s@w @Ynumber@w
          @Ynumber@w    = The number of the command to rerun
        """
        args = self.api("plugins.core.commands:command.current.args.get")()
        number = args["number"]
        history_length = len(self.command_history_data)
        if not -history_length <= number < history_length:
            return CommandResult(True, ["# is outside of history length"])

        command = self.command_history_data[number]

        clients = None
        if event_record := self.api("plugins.core.events:event.current.record.get")():
            client_id = event_record["client_id"]
            clients = [client_id] if client_id else None

        SendDataDirectlyToClient(
            NetworkData([f"Commands: rerunning command {command}"], owner_id="run_history"),
            clients=clients,
        )()
        # run it as if the client had typed it; show_in_history=False keeps the rerun
        # out of the history list (#525)
        execute_line(
            command,
            owner_id="run_history",
            client_id=event_record["client_id"] if event_record else None,
            show_in_history=False,
        )

        return CommandResult(True, [])

    @AddCommand(shelp="list or run a command in history", show_in_history=False)
    @AddParser(description="list the command history")
    @AddArgument("-c", "--clear", help="clear the history", action="store_true")
    def _command_history(self) -> CommandResult:
        """@G%(name)s@w - @B%(cmdname)s@w.

        list the command history.

        @CUsage@w: @B%(cmdname)s@w
        """
        args = self.api("plugins.core.commands:command.current.args.get")()

        message = []
        if args["clear"]:
            del self.command_history_dict["history"][:]
            self.command_history_dict.sync()
            message.append("Command history cleared")
        else:
            if not self.command_history_data:
                return CommandResult(True, ["No commands in history"])
            message.extend(f"{n} : {i}" for n, i in enumerate(self.command_history_data))
        return CommandResult(True, message)

    @RegisterPluginHook("uninitialize")
    def _phook_commands_save_on_reload(self) -> None:
        """Keep every command's counts and stats when this plugin itself reloads."""
        if self.is_reloading_f:
            for pid, cmds in list(self.command_data.items()):
                CommandsPlugin._save_command_data(self, pid, cmds)

    @RegisterPluginHook("save")
    def _phook_commands_save(self) -> None:
        """Save states."""
        self.command_history_dict.sync()
