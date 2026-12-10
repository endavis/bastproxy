# Project: bastproxy
# Filename: plugins/core/log/_log.py
#
# File Description: a plugin to change logging settings
#
# By: Bast

# Standard Library
import logging
from typing import Any, cast

from bastproxy.libs.api import AddAPI

# 3rd Party
# Project
from bastproxy.libs.logger import LEVELS, get_logger, log_to, set_threshold
from bastproxy.libs.persistentdict import PersistentDict
from bastproxy.libs.records import RMANAGER
from bastproxy.libs.validators import int_range
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook
from bastproxy.plugins.core.commands import AddArgument, AddParser, CommandResult
from bastproxy.plugins.core.events import RegisterToEvent
from bastproxy.plugins.core.log import get_toplevel
from bastproxy.plugins.core.log.libs._custom_logger import (
    ARCHIVE_RETENTION_SETTING,
    DEFAULT_ARCHIVE_RETENTION_DAYS,
    NETWORKDATA_GMCP_EXCLUDE_SETTING,
    NETWORKDATA_LOG_SETTING,
    archive_target,
    is_valid_type_name,
    setup_loggers,
    type_counts,
    type_file_handler,
)


def _normalize_level(level: object) -> str | None:
    """Return the lowercase level name for a level name or standard number.

    Accepts names in LEVELS (any case) and the numeric values of LEVELS.
    Everything else, including bool and unknown numbers, returns None.
    """
    if isinstance(level, bool):
        return None
    if isinstance(level, int):
        for name, value in LEVELS.items():
            if value == level:
                return name
        return None
    if isinstance(level, str):
        lowered = level.lower()
        return lowered if lowered in LEVELS else None
    return None


# log level name -> (colour setting name, default colour)
_LEVEL_COLORS: dict[str, tuple[str, str]] = {
    "error": ("color_error", "@x136"),
    "warning": ("color_warning", "@y"),
    "info": ("color_info", "@w"),
    "debug": ("color_debug", "@x246"),
    "critical": ("color_critical", "@r"),
}

_LEVEL_CHOICES = ["debug", "info", "warning", "error", "critical"]


class LogPlugin(BasePlugin):
    """a class to manage logging."""

    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self) -> None:
        """Init the class."""
        self.record_manager = RMANAGER
        self.log_directory = self.api.BASEDATAPATH / "logs"
        self.logtype_col_length = 35

        self.type_counts = type_counts

        self.handlers = {}
        self.handlers["client"] = PersistentDict(
            self.plugin_id,
            self.plugin_info.data_directory / "logtypes_to_client.txt",
            "c",
        )
        self.handlers["console"] = PersistentDict(
            self.plugin_id,
            self.plugin_info.data_directory / "logtypes_to_console.txt",
            "c",
        )
        self.handlers["file"] = PersistentDict(
            self.plugin_id,
            self.plugin_info.data_directory / "logtypes_to_file.txt",
            "c",
        )
        # not a key of self.handlers: those loop over the three level handlers
        # type -> {"timestamp": bool}
        self.separate_files = PersistentDict(
            self.plugin_id,
            self.plugin_info.data_directory / "logtypes_to_own_file.txt",
            "c",
        )

    @RegisterPluginHook("__init__", priority=99)
    def _phook_log_post_init_custom_logging(
        self,
    ) -> None:  # pyright: ignore[reportInvalidTypeVarUse]
        # setup file logging and network data logging
        get_logger(self.plugin_id).debug("setting up custom logging")
        setup_loggers(logging.DEBUG)
        for handler in ("client", "console", "file"):
            for name in list(self.handlers[handler]):
                self._sync_threshold(name)

    @RegisterPluginHook("after_load")
    def _phook_initialize(self) -> None:
        """Initialize the plugin."""
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "color_error",
            "@x136",
            "color",
            "the color for error messages",
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "color_warning",
            "@y",
            "color",
            "the color for warning messages",
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id, "color_info", "@w", "color", "the color for info messages"
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "color_debug",
            "@x246",
            "color",
            "the color for debug messages",
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "color_critical",
            "@r",
            "color",
            "the color for critical messages",
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            ARCHIVE_RETENTION_SETTING,
            DEFAULT_ARCHIVE_RETENTION_DAYS,
            int,
            "days to keep archived log files (zips in each archive directory), "
            "0 keeps them forever",
            validator=int_range(0, label="retention days"),
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            NETWORKDATA_LOG_SETTING,
            True,
            bool,
            "write networkdata/networkdata.log, which holds the MUD and client traffic "
            "(passwords are masked, tells and channels are not)",
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            NETWORKDATA_GMCP_EXCLUDE_SETTING,
            "",
            str,
            "comma separated GMCP packages (for example Char.Vitals,Room.Info) left out of "
            "networkdata.log; an empty list logs them all",
        )

    @AddAPI("log.level.color.get", description="get the color for a log level")
    def _api_log_level_color_get(self, level: int | str) -> str:
        """Get the color for a log level."""
        if isinstance(level, int):
            level = logging.getLevelName(level).lower()

        entry = _LEVEL_COLORS.get(level)
        if entry is None:
            return ""
        setting_name, default = entry
        try:
            return cast(
                str,
                self.api("plugins.core.settings:setting.get")(self.plugin_id, setting_name),
            )
        except Exception:
            return default

    def _sync_threshold(self, name: str) -> None:
        """Set the pre-filter threshold of a logger from the three handler settings.

        The threshold is never above a level any handler would accept for the name,
        so the handlers still make the routing decision.
        """
        top = get_toplevel(name)
        levels = [
            getattr(logging, self.handlers[handler][top].upper(), logging.INFO)
            for handler in ("client", "console", "file")
            if top in self.handlers[handler] and self.handlers[handler][top]
        ]
        lowest = min(levels, default=logging.INFO)
        set_threshold(top, lowest if lowest < logging.INFO else None)

    @AddAPI("logger.console.is.enabled", description="check if a logger can log to the console")
    def _api_logger_console_is_enabled(self, logger: str, level: int) -> bool:
        """Check if a logger can log to the console.

        if the logger hasn't been seen, it will default to logging.INFO
        the default is returned without being stored in the settings
        """
        logger_name = get_toplevel(logger)
        convlevel = getattr(
            logging, self.handlers["console"].get(logger_name, "info").upper(), logging.INFO
        )
        return level >= convlevel

    @AddAPI("logger.file.is.enabled", description="check if a logger can log to file")
    def _api_logger_file_is_enabled(self, logger: str, level: int) -> bool:
        """Check if a logger can log to the file.

        if the logger hasn't been seen, it will default to logging.INFO
        the default is returned without being stored in the settings
        """
        logger_name = get_toplevel(logger)
        convlevel = getattr(
            logging, self.handlers["file"].get(logger_name, "info").upper(), logging.INFO
        )
        return level >= convlevel

    @AddAPI("logger.client.is.enabled", description="check if a logger can log to the client")
    def _api_logger_client_is_enabled(self, logger: str, level: int) -> bool:
        """Check if a logger can log to the client.

        if the logger hasn't been seen, do not allow logging to the client
        logging to the client must be explicitly enabled
        """
        logger_name = get_toplevel(logger)
        return logger_name in self.handlers["client"] and level >= getattr(
            logging, self.handlers["client"][logger_name].upper(), logging.INFO
        )

    @AddAPI("logger.client.level.set", description="toggle a log type to show to clients")
    def _api_logger_client_level_set(
        self, logtype: str, level: int | str = "info", flag: bool = True
    ) -> bool:
        """Toggle a log type to show to clients.

        @Ylogtype@w   = the type to toggle, can be multiple (list)
        @Ylevel@w     = the level, a name in LEVELS (any case) or its numeric value
        @Yflag@w      = True to send to clients, false otherwise (default: True).

        returns True when the change was applied, False when the level was refused.
        A removal (flag False) ignores the level.
        """
        get_logger(self.plugin_id).debug(
            "_api_logger_client_level_set: %s %s %s", logtype, level, flag
        )

        logger_name = get_toplevel(logtype)
        if not flag:
            if logger_name in self.handlers["client"]:
                del self.handlers["client"][logger_name]
                log_to(
                    [self.plugin_id, logger_name],
                    logging.DEBUG,
                    "removing %s logging to client",
                    logger_name,
                )
            self._sync_threshold(logger_name)
            self.handlers["client"].sync()
            return True

        normalized = _normalize_level(level)
        if normalized is None:
            log_to(
                [self.plugin_id, logger_name],
                logging.ERROR,
                "_api_logger_client_level_set: invalid log level %r",
                level,
            )
            return False
        level = normalized

        if self.handlers["client"].get(logger_name) != level:
            self.handlers["client"][logger_name] = level
            log_to(
                [self.plugin_id, logger_name],
                logging.DEBUG,
                "setting %s to log to client at level %s",
                logger_name,
                level,
            )

        self._sync_threshold(logger_name)
        self.handlers["client"].sync()
        return True

    @AddParser(
        description="""toggle logtypes to clients

          if no arguments, log types that are currenty sent to clients will be listed"""
    )
    @AddArgument("logtype", help="a list of logtypes to toggle", default=[], nargs="*")
    @AddArgument(
        "-l",
        "--level",
        help="the level to log at",
        default="info",
        choices=_LEVEL_CHOICES,
    )
    @AddArgument(
        "-r",
        "--remove",
        help="remove the logtype from logging to the client",
        action="store_true",
        default=False,
    )
    def _command_client(self) -> CommandResult:
        """Toggle logtypes shown to client."""
        args = self.api("plugins.core.commands:command.current.args.get")()
        tmsg = []
        level = args["level"]
        if args["logtype"]:
            remove = not args["remove"]
            for i in args["logtype"]:
                logger_name = get_toplevel(i)
                self.api(f"{self.plugin_id}:logger.client.level.set")(
                    logger_name, level=level, flag=remove
                )
                if logger_name in self.handlers["client"]:
                    stored = self.handlers["client"][logger_name]
                    tmsg.append(f"setting {logger_name} to log to client at level {stored}")
                else:
                    tmsg.append(f"no longer sending {logger_name} to client")

            self.handlers["client"].sync()
            return CommandResult(True, tmsg)

        tmsg.extend(
            (
                "Current types going to client",
                f"{'logtype':<{self.logtype_col_length}}{'level':<}",
            )
        )
        tmsg.extend(
            f"{i:<{self.logtype_col_length}}{self.handlers['client'][i]:<}"
            for i in self.handlers["client"]
            if self.handlers["client"][i]
        )
        return CommandResult(True, tmsg)

    @AddAPI("logger.console.level.set", description="toggle a log type to show to console")
    def _api_logger_console_level_set(self, logtype: str, level: int | str = "info") -> bool:
        """Toggle a log type to show to console.

        @Ylogtype@w   = the type to toggle
        @Ylevel@w     = the level, a name in LEVELS (any case) or its numeric value

        returns True when the level was applied, False when it was refused.
        """
        get_logger(self.plugin_id).debug("_api_logger_console_level_set: %s %s", logtype, level)

        logger_name = get_toplevel(logtype)
        normalized = _normalize_level(level)
        if normalized is None:
            log_to(
                [self.plugin_id, logger_name],
                logging.ERROR,
                "_api_logger_console_level_set: invalid log level %r",
                level,
            )
            return False
        level = normalized

        self.handlers["console"][logger_name] = level
        log_to(
            [self.plugin_id, logger_name],
            logging.DEBUG,
            "setting %s to log to console at level %s",
            logger_name,
            level,
        )

        self._sync_threshold(logger_name)
        self.handlers["console"].sync()
        return True

    @AddParser(
        description="""change the level of logging for a logtype to the console
          without --level this will toggle the logtype between 'info' and 'debug'
          with --level the logtype is set to that level

          if no arguments, log types that are currenty sent to the console will be listed"""
    )
    @AddArgument("logtype", help="a list of logtypes to toggle", default=[], nargs="*")
    @AddArgument(
        "-l",
        "--level",
        help="set the logtypes to this level instead of toggling between info and debug",
        default=None,
        choices=_LEVEL_CHOICES,
    )
    def _command_console(self) -> CommandResult:
        """Toggle logtypes to the console."""
        args = self.api("plugins.core.commands:command.current.args.get")()
        tmsg: list[str] = []
        if args["logtype"]:
            level = args.get("level")
            for i in args["logtype"]:
                logger_name = get_toplevel(i)
                if level:
                    if self.api(f"{self.plugin_id}:logger.console.level.set")(
                        logger_name, level=level
                    ):
                        stored = self.handlers["console"][logger_name]
                        tmsg.append(f"setting {logger_name} to log to console at level '{stored}'")
                    else:
                        tmsg.append(
                            f"could not set {logger_name} to log to console at level '{level}'"
                        )
                elif self.handlers["console"].get(logger_name, "info").lower() == "info":
                    self.api(f"{self.plugin_id}:logger.console.level.set")(
                        logger_name, level="debug"
                    )
                    tmsg.append(f"setting {logger_name} to log to console at level 'debug'")
                else:
                    self.api(f"{self.plugin_id}:logger.console.level.set")(
                        logger_name, level="info"
                    )
                    tmsg.append(f"setting {logger_name} to log to console at default level 'info'")

            self.handlers["console"].sync()
            return CommandResult(True, tmsg)

        tmsg.extend(
            (
                "Current types going to console",
                f"{'logtype':<{self.logtype_col_length}}{'level':<}",
            )
        )
        tmsg.extend(
            f"{i:<{self.logtype_col_length}}{self.handlers['console'][i]:<}"
            for i in self.handlers["console"]
            if self.handlers["console"][i]
        )
        return CommandResult(True, tmsg)

    @AddAPI("logger.file.level.set", description="toggle a log type to log to a file")
    def _api_logger_file_level_set(self, logtype: str, level: int | str = "info") -> bool:
        """Toggle a log type to log to a file.

        @Ylogtype@w   = the type to toggle
        @Ylevel@w     = the level, a name in LEVELS (any case) or its numeric value

        returns True when the level was applied, False when it was refused.
        """
        logger_name = get_toplevel(logtype)
        normalized = _normalize_level(level)
        if normalized is None:
            log_to(
                [self.plugin_id, logger_name],
                logging.ERROR,
                "_api_logger_file_level_set: invalid log level %r",
                level,
            )
            return False
        level = normalized

        self.handlers["file"][logger_name] = level
        log_to(
            [self.plugin_id, logger_name],
            logging.DEBUG,
            "setting %s to log to file at level %s",
            logger_name,
            level,
        )

        self._sync_threshold(logger_name)
        self.handlers["file"].sync()
        return True

    @AddAPI(
        "logger.file.separate.set",
        description="send a log type to its own file, or stop doing so",
    )
    def _api_logger_file_separate_set(
        self, logtype: str, flag: bool = True, timestamp: bool = True
    ) -> bool:
        """Send a log type to its own file under the log types directory.

        @Ylogtype@w    = the type
        @Yflag@w       = True to write the file, False to stop
        @Ytimestamp@w  = write a timestamp on each line

        returns True when applied, False when the name is refused.
        """
        logger_name = get_toplevel(logtype)
        if not is_valid_type_name(logger_name):
            log_to(
                [self.plugin_id],
                logging.ERROR,
                "_api_logger_file_separate_set: invalid log type name %r",
                logtype,
            )
            return False
        if flag:
            self.separate_files[logger_name] = {"timestamp": bool(timestamp)}
        else:
            self.separate_files.pop(logger_name, None)
            handler = type_file_handler()
            if handler is not None:
                handler.close_type(logger_name)
        self.separate_files.sync()
        return True

    @AddAPI(
        "logger.file.separate.get",
        description="get the settings of a log type's own file, or None",
    )
    def _api_logger_file_separate_get(self, logtype: str) -> dict[str, bool] | None:
        """Get {"timestamp": bool} when the type has its own file, else None."""
        entry = self.separate_files.get(get_toplevel(logtype))
        if entry is None:
            return None
        return {"timestamp": bool(entry.get("timestamp", True))}

    @AddParser(
        description="""change the level of logging for a logtype to a file

          every logtype is written to the main log file, bastproxy.log, in the
          data logs directory
          without --level this will toggle the logtype between 'info' and 'debug'
          with --level the logtype is set to that level

          with --separate the logtype is toggled to its own file,
          <data logs>/types/<logtype>/<logtype>.log, with a timestamp on each line
          unless --notimestamp is given; --separate with no logtypes lists them

          if no arguments, types that are sent to file will be listed"""
    )
    @AddArgument("logtype", help="a list of logtypes to toggle", default=[], nargs="*")
    @AddArgument(
        "-s",
        "--separate",
        help="toggle the logtypes to their own file instead of changing the level",
        action="store_true",
    )
    @AddArgument(
        "-n",
        "--notimestamp",
        help="with --separate, write the lines without a timestamp",
        action="store_true",
    )
    @AddArgument(
        "-l",
        "--level",
        help="set the logtypes to this level instead of toggling between info and debug",
        default=None,
        choices=_LEVEL_CHOICES,
    )
    def _command_file(self) -> CommandResult:
        """Toggle a logtype to log to a file."""
        args = self.api("plugins.core.commands:command.current.args.get")()
        tmsg: list[str] = []
        if args.get("separate"):
            return CommandResult(True, self._file_separate_messages(args))
        if args["logtype"]:
            level = args.get("level")
            for i in args["logtype"]:
                logger_name = get_toplevel(i)
                if level:
                    if self.api(f"{self.plugin_id}:logger.file.level.set")(
                        logger_name, level=level
                    ):
                        stored = self.handlers["file"][logger_name]
                        tmsg.append(f"setting {logger_name} to log to file at level '{stored}'")
                    else:
                        tmsg.append(
                            f"could not set {logger_name} to log to file at level '{level}'"
                        )
                elif self.handlers["file"].get(logger_name, "info").lower() == "info":
                    self.api(f"{self.plugin_id}:logger.file.level.set")(logger_name, level="debug")
                    tmsg.append(f"setting {logger_name} to log to file at level 'debug'")
                else:
                    self.api(f"{self.plugin_id}:logger.file.level.set")(logger_name, level="info")
                    tmsg.append(f"setting {logger_name} to log to file at default level 'info'")

            self.handlers["file"].sync()
            return CommandResult(True, tmsg)

        tmsg.extend(
            (
                "Current types going to file",
                f"{'logtype':<{self.logtype_col_length}}{'level':<}",
            )
        )
        tmsg.extend(
            f"{i:<{self.logtype_col_length}}{self.handlers['file'][i]:<}"
            for i in self.handlers["file"]
            if self.handlers["file"][i]
        )
        return CommandResult(True, tmsg)

    def _file_separate_messages(self, args: dict[str, Any]) -> list[str]:
        """Toggle the log types to their own file, or list the types that have one."""
        tmsg: list[str] = []
        if not args["logtype"]:
            tmsg.append("Current types with their own file")
            tmsg.append(f"{'logtype':<{self.logtype_col_length}}timestamp")
            tmsg.extend(
                f"{i:<{self.logtype_col_length}}"
                f"{bool(self.separate_files[i].get('timestamp', True))}"
                for i in self.separate_files
            )
            return tmsg

        stamp = not args.get("notimestamp")
        handler = type_file_handler()
        for i in args["logtype"]:
            logger_name = get_toplevel(i)
            if logger_name in self.separate_files:
                ok = self.api(f"{self.plugin_id}:logger.file.separate.set")(logger_name, False)
                tmsg.append(
                    f"{logger_name} no longer logs to its own file"
                    if ok
                    else f"could not stop {logger_name} logging to its own file"
                )
                continue
            ok = self.api(f"{self.plugin_id}:logger.file.separate.set")(logger_name, True, stamp)
            level = args.get("level")
            if ok and level:
                if self.api(f"{self.plugin_id}:logger.file.level.set")(logger_name, level=level):
                    tmsg.append(f"setting {logger_name} to log to file at level '{level}'")
                else:
                    tmsg.append(f"could not set {logger_name} to log to file at level '{level}'")
            if ok:
                path = handler.path_for(logger_name) if handler else logger_name
                tmsg.append(f"{logger_name} now logs to {path}")
            else:
                tmsg.append(f"could not set {logger_name} to log to its own file")
        return tmsg

    @AddParser(
        description="""archive a log file now

          rotates the file to a timestamped name and zips it into the archive
          directory next to it

          targets are main (bastproxy.log), networkdata and the types that have
          their own file; without a target the valid targets are listed"""
    )
    @AddArgument("target", help="the files to archive", default=[], nargs="*")
    def _command_archive(self) -> CommandResult:
        """Archive log files at once."""
        args = self.api("plugins.core.commands:command.current.args.get")()
        handler = type_file_handler()
        valid = ["main", "networkdata", *sorted(self.separate_files)]
        if not args["target"]:
            return CommandResult(True, ["Valid archive targets", *valid])
        tmsg: list[str] = []
        for target in args["target"]:
            name = get_toplevel(target)
            if name in ("main", "networkdata"):
                found = archive_target(name)
                if found is None:
                    tmsg.append(f"{name} is not an archive target")
                    continue
                rotated = found.archive_now()
            elif name in self.separate_files and handler is not None:
                rotated = handler.archive_type(name)
            else:
                tmsg.append(f"{target} is not an archive target")
                continue
            tmsg.append(f"archived {name}" if rotated else f"{name} is empty")
        return CommandResult(True, tmsg)

    @AddParser(description="list all logging types")
    @AddArgument(
        "match",
        help="only list logtypes that have this argument in their name",
        default="",
        nargs="?",
    )
    def _command_types(self) -> CommandResult:
        """List log types."""
        args = self.api("plugins.core.commands:command.current.args.get")()
        types: list[str] = []
        types.extend(self.handlers["client"].keys())
        types.extend(self.handlers["console"].keys())
        types.extend(self.handlers["file"].keys())
        types.extend(self.type_counts.keys())
        types = sorted(set(types))
        line_length = self.api("plugins.core.proxy:line.length.get")()
        tmsg = [
            "-" * line_length,
        ]
        match = args["match"]

        if match:
            types = [i for i in types if match in i]

        if types:
            tmsg.extend(
                (
                    f"{'logtype':<{self.logtype_col_length}} : {'debug':<5} {'info':<5} "
                    f"{'warning':<7} {'error':<5} {'critical':<8}",
                    "-" * line_length,
                )
            )
            for i in types:
                if i in self.type_counts:
                    tmsg.append(
                        f"{i:<{self.logtype_col_length}} : {self.type_counts[i]['debug']:<5} "
                        f"{self.type_counts[i]['info']:<5} {self.type_counts[i]['warning']:<7} "
                        f"{self.type_counts[i]['error']:<5} {self.type_counts[i]['critical']:<8}"
                    )
                else:
                    tmsg.append(
                        f"{i:<{self.logtype_col_length}} : {'0':<5} {'0':<5} "
                        f"{'0':<7} {'0':<5} {'0':<8}"
                    )
        else:
            tmsg.append(f"No matches found for {match}")

        return CommandResult(True, tmsg)

    @AddParser(description="test logging facilities")
    @AddArgument("message", help="the text to log")
    @AddArgument("-l", "--logtype", help="the facility to test", required=True)
    @AddArgument(
        "-ll",
        "--loglevel",
        help="the level for the test",
        default="info",
        choices=_LEVEL_CHOICES,
        required=True,
    )
    def _command_test(self) -> CommandResult:
        """Send test records to logging facilities."""
        args = self.api("plugins.core.commands:command.current.args.get")()
        logtype = args["logtype"]
        message = args["message"]
        level = args["loglevel"]

        tmsg = [f"'{message}' sent to '{logtype}' as level '{level}'"]

        levelno = LEVELS[level]
        console = not self.api.quiet_mode and self.api(
            f"{self.plugin_id}:logger.console.is.enabled"
        )(logtype, levelno)
        to_file = self.api(f"{self.plugin_id}:logger.file.is.enabled")(logtype, levelno)
        client = not self.api.startup and (
            self.api(f"{self.plugin_id}:logger.client.is.enabled")(logtype, levelno)
            or levelno >= logging.ERROR
        )

        get_logger(logtype).log(levelno, "%s", message)

        tmsg.extend(
            (
                f"Console: {bool(console)}",
                f"File: {bool(to_file)}",
                f"Client: {bool(client)}",
            )
        )
        return CommandResult(True, tmsg)

    @AddAPI(
        "logger.type.clean",
        description="remove console and file log type entries that are at the default level",
    )
    def _api_logger_type_clean(self) -> list[str]:
        """Remove console and file entries at the default level (info).

        Client entries are never removed: absent means not sent to the client, so a
        client entry is never a default. Counts do not decide what is removed.
        The threshold is resynced for each affected name.

        Returns the sorted names that had at least one entry removed.
        """
        removed: set[str] = set()

        for handler in ("console", "file"):
            settings = self.handlers[handler]
            for name in list(settings.keys()):
                if str(settings[name]).lower() == "info":
                    del settings[name]
                    removed.add(name)

        for name in sorted(removed):
            self._sync_threshold(name)

        self.handlers["file"].sync()
        self.handlers["client"].sync()
        self.handlers["console"].sync()

        return sorted(removed)

    @RegisterToEvent(event_name="ev_plugins.core.proxy_shutdown")
    def _eventcb_proxy_shutdown(self) -> None:
        """Clean up log types."""
        self.api(f"{self.plugin_id}:logger.type.clean")()

    @AddParser(description="remove console and file log types that are at the default level (info)")
    def _command_clean(self) -> CommandResult:
        """Remove console and file log types that are at the default level."""
        remove = self.api(f"{self.plugin_id}:logger.type.clean")()

        tmsg = ["Removed the following types:"]

        tmsg.extend(remove)

        return CommandResult(True, tmsg)

    @RegisterPluginHook("save")
    def _phook_log_save(self) -> None:
        """Save items not covered by baseplugin class."""
        self.handlers["client"].sync()
        self.handlers["file"].sync()
        self.handlers["console"].sync()
        self.separate_files.sync()
