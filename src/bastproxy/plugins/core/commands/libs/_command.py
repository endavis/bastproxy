# Project: bastproxy
# Filename: plugins/core/commands/_plugin.py
#
# File Description: a plugin that is the command interpreter for clients
#
# By: Bast

# Standard Library

import argparse
import dataclasses
import datetime
import logging
import shlex
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from bastproxy.libs import argp

# 3rd Party
# Project
from bastproxy.libs.api import API
from bastproxy.libs.context import running_command
from bastproxy.libs.logger import TYPED_VALUE_MASK, get_logger, log_to
from bastproxy.libs.records.tracking import tracking_actor

from ._utils import CommandResult, MaskedCommandResult
from .data.cmdargs import CmdArgsRecord

# the longest argument string, in characters, a command accepts
MAX_ARGUMENT_LENGTH = 8192
# the run reason for a line refused for its argument length
ARGUMENTS_TOO_LONG_REASON = "arguments too long"


@dataclasses.dataclass
class CommandStats:
    """Error statistics for a command, kept as primitives so they can be saved across reloads."""

    error_count: int = 0
    last_error: str = ""
    last_error_time: datetime.datetime | None = None


@dataclasses.dataclass(slots=True)
class CommandRunResult:
    """The outcome of CommandClass.run: success flag, output lines and the reason."""

    success: bool
    message: list[str]
    reason: str


@dataclasses.dataclass(slots=True)
class ParsedArgs:
    """The outcome of CommandClass.parse_args."""

    success: bool
    args: argparse.Namespace | dict[str, Any]
    message: list[str]


class CommandClass:
    def __init__(
        self,
        plugin_id: str,
        name: str,
        function: Callable,
        arg_parser: argp.ArgumentParser,
        format: bool = True,
        group: str | None = None,
        preamble: bool = True,
        show_in_history: bool = True,
        shelp: str = "",
        literal_args: bool = False,
        secret_args: bool | str = False,
        owner_id: str | None = None,
    ) -> None:
        self.name = name
        self.function = function
        self.plugin_id = plugin_id  # the plugin the command sits under (#834)
        self.owner_id = owner_id or plugin_id  # the plugin whose code runs
        self.api = API(owner_id=f"{self.owner_id}:{self.name}")
        self.arg_parser = arg_parser
        self.format = format
        self.group = group or ""
        self.preamble = preamble
        self.show_in_history = show_in_history
        # keep the argument string as typed: no args-modify event (#776)
        self.literal_args = literal_args
        # which part of the argument string is secret (#1115): False for none, True for all
        # of it, or the full name of an API called as ``api(arg_string) -> int | None`` that
        # returns where the secret text starts
        self.secret_args = secret_args
        self.full_cmd = self.api("plugins.core.commands:command.format")(self.plugin_id, name)
        self.short_help = shelp
        self.count = 0  # lifetime count, carried over when the plugin reloads
        self.count_since_reload = 0  # calls since this instance was created
        self.stats = CommandStats()
        self.current_args: CmdArgsRecord | dict = {}
        self.current_arg_string = ""
        self.current_arg_log = ""  # current_arg_string with the secret text masked
        self.last_run_start_time: datetime.datetime | None = None
        # set by each run: True for a MaskedCommandResult; the reply is logged masked
        self.last_mask_log: bool = False
        self.last_run_end_time: datetime.datetime | None = None

    def secret_offset(self, arg_string: str) -> int | None:
        """Return where the secret text starts in ``arg_string``, or None if there is none.

        A command that declares an API for it, and that API is missing, raises or returns an
        offset outside the string, has all of its arguments treated as secret.
        """
        if not self.secret_args:
            return None
        if self.secret_args is True:
            return 0
        try:
            offset = self.api(self.secret_args)(arg_string)
        except Exception as exc:
            get_logger(self.plugin_id).error(
                "Could not get the secret offset for command %s.%s: %s",
                self.plugin_id,
                self.name,
                type(exc).__name__,
            )
            return 0
        if offset is None:
            return None
        if isinstance(offset, bool) or not isinstance(offset, int):
            return 0
        if offset < 0 or offset > len(arg_string):
            return 0
        return offset

    def masked_args(self, arg_string: str) -> str:
        """Return ``arg_string`` with the secret text replaced by a mask, for logs and replies."""
        offset = self.secret_offset(arg_string)
        if offset is None or not arg_string[offset:].strip():
            return arg_string
        return f"{arg_string[:offset]}{TYPED_VALUE_MASK}"

    def _log_targets(self) -> list[str]:
        """Return the logger ids for this command: owner, host, then the commands plugin."""
        targets = [self.owner_id, self.plugin_id, "plugins.core.commands"]
        return list(dict.fromkeys(targets))

    @contextmanager
    def _run_state(self, arg_string: str) -> Iterator[None]:
        """Hold the per-run command state, and reset it however the run exits.

        Saves the previous ``current_args`` and ``current_arg_string`` and restores
        them on exit, like the token reset in ``libs/context.py``. Also clears
        ``command.current``, which a ``BaseException`` from the command, or an
        exception from the error handling, would otherwise leave set.
        """
        prev_args = self.current_args
        prev_string = self.current_arg_string
        prev_log = self.current_arg_log
        self.current_arg_string = arg_string
        self.current_arg_log = self.masked_args(arg_string)
        try:
            yield
        finally:
            self.current_args = prev_args
            self.current_arg_string = prev_string
            self.current_arg_log = prev_log
            self.api("plugins.core.commands:command.current.set")(None)

    def run(self, arg_string: str = "", format: bool = False) -> CommandRunResult:
        """Run the command."""
        self.last_run_start_time = datetime.datetime.now(datetime.UTC)
        self.last_mask_log = False
        with self._run_state(arg_string):
            message: list[str] = []
            command_ran = f"{self.full_cmd} {self.current_arg_log}"
            get_logger(self.plugin_id).debug("running %s", command_ran)

            parsed = self.parse_args(arg_string)

            if not parsed.success:
                message.extend(parsed.message)
                reason = (
                    ARGUMENTS_TOO_LONG_REASON
                    if len(arg_string) > MAX_ARGUMENT_LENGTH
                    else "could not parse args"
                )
                return self.run_finish(False, message, reason, format=format)

            args = CmdArgsRecord(
                f"{self.owner_id}:{self.name}",
                vars(parsed.args),
                arg_string=arg_string,
                command=self.full_cmd,
            )

            if args["help"]:
                message.extend(self.arg_parser.format_help().splitlines())
                return self.run_finish(True, message, "help", format=format)

            self.current_args = args
            self.api("plugins.core.commands:command.current.set")(self)

            # run the command
            try:
                with tracking_actor(f"{self.owner_id}:{self.name}"), running_command(args):
                    return_value = self()
            except Exception as exc:
                self.record_error(exc)
                message.extend([f"Error running command: {command_ran}"])
                log_to(
                    self._log_targets(),
                    logging.ERROR,
                    "Error running command: %s",
                    command_ran,
                    exc_info=True,
                )
                return self.run_finish(
                    False, message, "function raised an exception", format=format
                )

            if not isinstance(return_value, CommandResult):
                returned = type(return_value).__name__
                self.record_error(TypeError(f"returned {returned}, not a CommandResult"))
                log_to(
                    self._log_targets(),
                    logging.ERROR,
                    "Command %s returned %s, not a CommandResult",
                    command_ran,
                    returned,
                )
                return self.run_finish(
                    False,
                    [f"Error running command: {command_ran}"],
                    "function returned an invalid result",
                    format=format,
                )

            self.last_mask_log = isinstance(return_value, MaskedCommandResult)
            raw_message = return_value.message
            message = [raw_message] if isinstance(raw_message, str) else list(raw_message)

            # did not succeed
            if not return_value.success:
                message.append("")
                message.extend(self.arg_parser.format_help().splitlines())
                return self.run_finish(False, message, "function returned False", format=format)

            return self.run_finish(True, message, "command ran successfully", format=format)

    def run_finish(
        self, success: bool, message: list[str] | str, return_value: str, format: bool = False
    ) -> CommandRunResult:
        """Run the command finisher."""
        if isinstance(message, str):
            message = [message]
        oldmessage = message[:]
        self.last_run_end_time = datetime.datetime.now(datetime.UTC)
        try:
            if format:
                message = self.format_return_message(oldmessage)
        except Exception as exc:
            self.record_error(exc)
            log_to(
                self._log_targets(),
                logging.ERROR,
                "Error formatting the output of command: %s %s",
                self.full_cmd,
                self.current_arg_log,
                exc_info=True,
            )
            success = False
            message = [f"Error running command: {self.full_cmd} {self.current_arg_log}"]
            return_value = "could not format output"
        return CommandRunResult(success, message, return_value)

    def parse_args(self, arg_string: str) -> ParsedArgs:
        """Parse an argument string for this command.

        An argument string longer than MAX_ARGUMENT_LENGTH is refused before it is split.
        """
        if len(arg_string) > MAX_ARGUMENT_LENGTH:
            log_to(
                self._log_targets(),
                logging.INFO,
                "Arguments for command %s.%s are longer than %d characters",
                self.plugin_id,
                self.name,
                MAX_ARGUMENT_LENGTH,
            )
            return ParsedArgs(
                False,
                {},
                [f"@RError: arguments are longer than {MAX_ARGUMENT_LENGTH} characters@w"],
            )

        masked = self.masked_args(arg_string)
        has_secret = masked != arg_string

        # split it with shlex
        split_args_list = []
        args: argparse.Namespace | dict[str, Any] = {}
        fail_message: list[str] = []
        if arg_string:
            try:
                split_args_list = shlex.split(arg_string)
            except ValueError as exc:
                fail_message = [
                    f"@RError: Could not parse arguments: {exc.args[0]}@w",
                    "",
                ]
                fail_message.extend(self.arg_parser.format_help().splitlines())
                log_to(
                    self._log_targets(),
                    logging.INFO,
                    "Error parsing args for command %s.%s %s - %s",
                    self.plugin_id,
                    self.name,
                    masked,
                    exc.args[0],
                )
                return ParsedArgs(False, args, fail_message)

        # a lone "help" shows the help, unless a positional could hold the word (#791)
        if split_args_list == ["help"] and not self.arg_parser.has_positionals():
            split_args_list = ["-h"]

        # parse the arguments and deal with errors
        try:
            args = self.arg_parser.parse_args(split_args_list)
        except argp.ArgumentError as exc:
            # the message of a command with a secret could repeat the typed words
            reason = "could not parse the arguments" if has_secret else exc.message
            fail_message = [f"@RError: {reason}@w", ""]
            fail_message.extend(self.arg_parser.format_help().splitlines())
            log_to(
                self._log_targets(),
                logging.INFO,
                "Error parsing args for command %s.%s %s - %s",
                self.plugin_id,
                self.name,
                masked,
                reason,
            )
            return ParsedArgs(False, args, fail_message)

        return ParsedArgs(True, args, [])

    def format_return_message(self, message: list[str]) -> list[str]:
        """Format a return message.

        Args:
            message: The message to format with plugin ID and command info.

        Returns:
            The formatted message with appropriate colors and formatting.

        """
        simple = self.api("plugins.core.settings:setting.get")(
            "plugins.core.commands", "simple_output"
        )
        include_date = self.api("plugins.core.settings:setting.get")(
            "plugins.core.commands", "include_date"
        )
        line_length = self.api("plugins.core.proxy:line.length.get")()
        preamble_color = self.api("plugins.core.proxy:preamble.color.get")()
        header_color = self.api("plugins.core.settings:setting.get")(
            "plugins.core.commands", "header_color"
        )
        command_indent = self.api("plugins.core.commands:command.indent.get")()
        command_indent_string = " " * command_indent
        command_line_length = self.api("plugins.core.commands:command.line.length.get")()
        output_indent = self.api("plugins.core.commands:output.indent.get")()
        output_indent_string = " " * output_indent

        command = self.api("plugins.core.commands:command.format")(self.plugin_id, self.name)

        newmessage: list[str] = [""]
        if self.preamble:
            newmessage.append(
                self.api("plugins.core.utils:string.center.colored")(
                    f"Begin Command: {command}",
                    "-",
                    line_length,
                    filler_color=preamble_color,
                )
            )
            if include_date:
                newmessage.append(
                    self.api("plugins.core.utils:string.center.colored")(
                        f"Start: {
                            self.last_run_start_time.strftime(self.api.time_format)
                            if self.last_run_start_time
                            else 'Unknown'
                        }",
                        "-",
                        line_length,
                        filler_color=preamble_color,
                    )
                )

        if not simple:
            newmessage.extend(
                (
                    command_indent_string
                    + self.api("plugins.core.utils:string.center.colored")(
                        "Full Command Line",
                        "-",
                        command_line_length,
                        filler_color=header_color,
                    ),
                    f"{command_indent_string}{self.full_cmd} {self.current_arg_log}",
                )
            )
            has_secret = self.current_arg_log != self.current_arg_string
            if arg_message := [
                f"@G{item}@w: {
                    'Not Specified'
                    if self.current_args[item] is None
                    else (TYPED_VALUE_MASK if has_secret else self.current_args[item])
                }"
                for item in self.current_args
                if item not in ["help"]
            ]:
                newmessage.append(
                    command_indent_string
                    + self.api("plugins.core.utils:string.center.colored")(
                        "Arguments", "-", command_line_length, filler_color=header_color
                    )
                )
                newmessage.extend([command_indent_string + line for line in arg_message])

            newmessage.append(
                command_indent_string
                + self.api("plugins.core.utils:string.center.colored")(
                    "Output", "-", command_line_length, filler_color=header_color
                )
            )

        newmessage.extend(["", *[output_indent_string + line for line in message], ""])

        if not simple:
            newmessage.append(
                command_indent_string
                + self.api("plugins.core.utils:string.center.colored")(
                    "End Output",
                    "-",
                    command_line_length,
                    filler_color=header_color,
                )
            )

        if self.preamble:
            if include_date:
                newmessage.append(
                    self.api("plugins.core.utils:string.center.colored")(
                        f"Finish: {
                            self.last_run_end_time.strftime(self.api.time_format)
                            if self.last_run_end_time
                            else 'Unknown'
                        }",
                        "-",
                        line_length,
                        filler_color=preamble_color,
                    )
                )
            newmessage.append(
                self.api("plugins.core.utils:string.center.colored")(
                    f"End Command: {command}",
                    "-",
                    line_length,
                    filler_color=preamble_color,
                )
            )
        newmessage.append("")

        return newmessage

    def record_error(self, exc: BaseException) -> None:
        """Record an exception raised by the command function, or an invalid return value.

        Only a string summary is kept, never the exception or its traceback.
        """
        self.stats.error_count += 1
        self.stats.last_error = f"{type(exc).__name__}: {exc}"
        self.stats.last_error_time = datetime.datetime.now(datetime.UTC)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.count += 1
        self.count_since_reload += 1
        return self.function(*args, **kwargs)

    def __repr__(self) -> str:
        if self.owner_id != self.plugin_id:
            return f"Command({self.name}, {self.plugin_id}, owner={self.owner_id}, {self.function})"
        return f"Command({self.name}, {self.plugin_id}, {self.function})"

    __str__ = __repr__
