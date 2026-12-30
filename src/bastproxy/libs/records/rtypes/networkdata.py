# Project: bastproxy
# Filename: libs/records/rtypes/networkdata.py
#
# File Description: Holds the records for network data
#
# By: Bast
"""Holds the data line record."""

# Standard Library
from typing import Any

# 3rd Party
from pydatatracker import TrackedAttr, TrackedList

# Project
from bastproxy.libs.api import API
from bastproxy.libs.logger import echo_off_placeholder, get_logger
from bastproxy.libs.net import mxp
from bastproxy.libs.outputlink import LinkAnchor, LinkedText
from bastproxy.libs.records.enums import LineType, Originated
from bastproxy.libs.records.tracking import (
    TrackedRecordMixin,
    current_capture_stacks,
    current_max_changes,
)

logger = get_logger(__name__)

_LINE_FIELDS = (
    "line",
    "send",
    "is_prompt",
    "had_line_endings",
    "prelogin",
    "preamble",
    "color",
    "line_modified",
    "was_sent",
    "originated",
    "line_type",
    "split_from",
    "mxp_mode",
    "links",
)
# Fields the detail view does not list as monitored rows: line_modified has its own row, and
# originated and line_type already show through get_attributes_to_format.
_UNMONITORED_ROWS = ("line_modified", "originated", "line_type", "split_from", "links")


class NetworkDataLine(TrackedRecordMixin, TrackedAttr):
    """A record to hold a line of data that will be sent to the clients.

    or the mud.
    """

    tracking_fields = _LINE_FIELDS
    # A lock freezes every tracked field except was_sent, which the network layer sets after the
    # line is locked. originated, line_type and split_from are tracked so the lock freezes them
    # too (#264).
    tracking_lock_exempt = ("was_sent",)
    # One API for every line, so no API is built per line.
    api = API(owner_id="NetworkDataLine")

    def __init__(
        self,
        line: str | bytes | bytearray,
        originated: Originated | str = Originated.INTERNAL,
        line_type: LineType | str = LineType.IO,
        had_line_endings: bool = True,
        preamble: bool = True,
        prelogin: bool = False,
        color: str = "",
    ) -> None:
        """Initialize a network data line.

        Args:
            line: The line content as string or bytes.
            originated: Source of the line, an ``Originated`` or its string
                (default: ``Originated.INTERNAL``).
            line_type: Type of line, a ``LineType`` or its string (default: ``LineType.IO``).
            had_line_endings: Whether line had line endings (default: True).
            preamble: Whether to include preamble (default: True).
            prelogin: Whether this is a prelogin line (default: False).
            color: Color code for the line (default: "").

        Raises:
            ValueError: If ``originated`` or ``line_type`` is not a member of its enum.

        """
        # Coerce first so a bad value never registers a half-built record.
        originated = Originated(originated)
        line_type = LineType(line_type)
        # The tracked fields are set before ``TrackedAttr.__init__``, which then starts tracking
        # them as they are. Set after it, each one would go through the full change pipeline,
        # which records nothing for a first value and doubles the cost of a line (#1203).
        # Links ride beside the text and only a proxy-made line keeps them: a line from the MUD
        # never has any (#960).
        links: tuple[LinkAnchor, ...] = ()
        if isinstance(line, LinkedText):
            if originated is Originated.INTERNAL:
                links = line.links
            line = str(line)
        multi_line = line if self._is_multi_line(line, originated) else None
        self.line_type: LineType = line_type
        self.originated: Originated = originated
        if (isinstance(line, (bytes, bytearray))) and not self.is_command_telnet:
            line = line.decode("utf-8")
        if isinstance(line, bytearray):
            # Immutable, so the line cannot change in place and original_line is a snapshot (#48).
            line = bytes(line)
        self.line: str | bytes = line
        self._original_line: str | bytes = line
        self.send: bool = True
        self.line_modified: bool = False
        self.is_prompt: bool = False
        self.had_line_endings: bool = had_line_endings
        self.was_sent: bool = False
        # True for client input read while the MUD had echo off: logs and record summaries
        # show a length placeholder instead of the line. The sent data is not changed.
        self.mask_log: bool = False
        self.color = color
        self.split_from: NetworkDataLine | None = None
        # The MXP mode at the start of the line when it came from a MUD with MXP enabled, else
        # None (#61). Set before the line is locked.
        self.mxp_mode: mxp.MxpMode | None = None
        # Anchors of the links in the text, set only on an internal line (#960).
        self.links: tuple[LinkAnchor, ...] = links

        # preamble defaults to True because a large percentage
        # of the data that is internal will need it
        # it is not used if the data is not internal
        self.preamble = preamble

        # prelogin defaults to False because a large percentage
        # of the data that is internal will not need it
        # because not much data is sent to a client before login
        self.prelogin = prelogin

        TrackedAttr.__init__(
            self,
            tracking_max_changes=current_max_changes(),
            tracking_capture_stack=current_capture_stacks(),
        )
        self._init_record()
        if multi_line is not None:
            logger.error(
                "NetworkDataLine: %s %s is multi line with \\n and/or \\r",
                self.uuid,
                multi_line,
                stack_info=True,
            )

    @staticmethod
    def _is_multi_line(line: str | bytes | bytearray, originated: Originated) -> bool:
        """Whether a line from the MUD or a client holds a line break, which it should not."""
        if originated is Originated.INTERNAL:
            return False
        if isinstance(line, str):
            return "\n" in line or "\r" in line
        return b"\n" in line or b"\r" in line

    @property
    def original_line(self) -> str | bytes:
        """The line as it was created, which never changes."""
        return self._original_line

    @original_line.setter
    def original_line(self, value: Any) -> None:
        """Refuse the write: the original line is locked."""
        msg = f"NetworkDataLine.original_line is locked and cannot be modified (got {value!r})."
        raise RuntimeError(msg)

    def __setattr__(self, name: str, value: Any) -> None:
        """Store a value; for ``line``, keep it immutable and flag a change.

        A ``bytearray`` is stored as ``bytes``, so the line cannot change in place.
        ``line_modified`` is set after the new line is stored, so its change entry follows the
        line's own.
        """
        if name != "line":
            super().__setattr__(name, value)
            return
        if isinstance(value, bytearray):
            value = bytes(value)
        # Unset only while ``__init__`` sets the fields.
        created = "line_modified" in self.__dict__
        original_value = self.line if created else value
        super().__setattr__(name, value)
        if created and not self.line_modified and original_value != value:
            self.line_modified = True

    def add_parent(self, parent: Any, reset: bool = True) -> None:
        """Add a parent to this record.

        Only a ``NetworkData`` or a ``NetworkDataLine`` (subclasses included) is kept. Any other
        parent is ignored, silently on purpose: ``_init_record`` offers the executing processing
        record on almost every line created during execution, so a log would spam.
        """
        if reset:
            self.parents = []
        if parent in self.parents:
            return
        if isinstance(parent, (NetworkData, NetworkDataLine)):
            self.parents.append(parent)

    def _monitored_fields(self) -> list[str]:
        """Return the monitored fields to show; the others have their own rows."""
        return [name for name in _LINE_FIELDS if name not in _UNMONITORED_ROWS]

    def _original_value(self, name: str) -> Any:
        """Return the value a monitored field had when it was first set."""
        return self.tracking_get_original_value(name)

    def _without_mxp(self) -> str | bytes:
        """The line with MXP markup stripped when ``mxp_mode`` is set, else the line (#61)."""
        if self.mxp_mode is not None and isinstance(self.line, str):
            return mxp.strip(self.line, self.mxp_mode)
        return self.line

    @property
    def noansi(self) -> str | bytes:
        """Get the line with ANSI codes stripped.

        Returns:
            The line without ANSI escape sequences.

        """
        if self.is_command_telnet:
            return self.line
        stripped: str | bytes = self.api("plugins.core.colors:ansicode.strip")(self._without_mxp())
        return stripped

    @property
    def colorcoded(self) -> str | bytes:
        """Get the line with ANSI codes converted to color codes.

        Returns:
            The line with color codes.

        """
        if self.is_command_telnet:
            return self.line
        colorcoded: str | bytes = self.api("plugins.core.colors:ansicode.to.colorcode")(
            self._without_mxp()
        )
        return colorcoded

    @property
    def _line_locked(self) -> bool:
        """Whether the whole line is locked."""
        return bool(self._tracking_locked)

    def _tracking_lock_flag_steps(self, seen: set[int]) -> Any:
        """Record a line's lock once, however many times or in which order it is locked.

        A list lock walks its lines through this method without calling their
        ``tracking_lock()``, so a check there alone would miss a line locked before its list
        and a ``split_from`` source shared by two lines. A locked line has nothing left to
        record. This stays a generator, as the library's is.
        """
        if self._tracking_locked:
            return []
        return (yield from super()._tracking_lock_flag_steps(seen))

    def _tracking_syncs_on_link(self, _location: Any) -> bool:
        """Say that storing a line does not change its lock.

        By default pydatatracker unlocks a locked child that is stored in an unlocked container
        when no other parent locks it, so a sent line put in a new list would become writable.
        Answering False keeps the lock a line had.

        Limit: the library still syncs a lock for a link deferred because another thread holds
        the other tree's lock, and for a link made when a cycle breaks. No core path was found
        that does either.
        """
        return False

    def escapecolor(self) -> str | bytes:
        """Get the line with color codes escaped for display.

        Returns:
            The line with escaped color codes.

        """
        if self.is_command_telnet:
            return self.line
        escaped: str | bytes = self.api("plugins.core.colors:colorcode.escape")(self.line)
        return escaped

    @property
    def is_command_telnet(self) -> bool:
        """A shortcut property to determine if this message is a Telnet Opcode."""
        return self.line_type == LineType.COMMAND_TELNET

    @property
    def is_io(self) -> bool:
        """A shortcut property to determine if this message is normal I/O."""
        return self.line_type == LineType.IO

    @property
    def internal(self) -> bool:
        """A shortcut property to determine if this message is internal."""
        return self.originated == Originated.INTERNAL

    @property
    def fromclient(self) -> bool:
        """A shortcut property to determine if this message is from a client."""
        return self.originated == Originated.CLIENT

    @property
    def frommud(self) -> bool:
        """A shortcut property to determine if this message is from the mud."""
        return self.originated == Originated.MUD

    def add_line_endings(self, actor: str = "") -> None:
        """Add line endings to the message."""
        if self.is_io and self.had_line_endings:
            # !s keeps the old implicit str(); an IO line is already str from __init__.
            self.line = f"{self.line!s}\r\n"

    def copy_attributes(self, new_line: "NetworkDataLine") -> None:
        """Copy the attributes from the current line to a new line."""
        new_line.line_type = self.line_type
        new_line.originated = self.originated
        new_line._original_line = self.original_line
        new_line.preamble = self.preamble
        new_line.had_line_endings = self.had_line_endings
        new_line.prelogin = self.prelogin
        new_line.color = self.color
        new_line.split_from = self
        new_line.mxp_mode = self.mxp_mode
        new_line.mask_log = self.mask_log

    def color_line(self) -> None:
        """Color the message and convert all colors to ansicodes.

        color is the color for all lines

        actor is the item that ran the color function
        """
        if not self.is_io:
            return

        if not self.api("libs.api:api.exists")("plugins.core.colors:colorcode.to.ansicode"):
            return

        if self.color and isinstance(self.line, str):
            if "@w" in self.line:
                line_list = self.line.split("@w")
                new_line_list = []
                for item in line_list:
                    if item:
                        new_line_list.append(f"{self.color}{item}")
                    else:
                        new_line_list.append(item)
                self.line = f"@w{self.color}".join(new_line_list)
            if self.line:
                self.line = f"{self.color}{self.line}@w"
        self.line = self.api("plugins.core.colors:colorcode.to.ansicode")(self.line)

    def fix_double_command_seperator(self) -> None:
        """Fix double command seperators.

        take out double command seperators and replaces them with a single one before
        sending the data to the mud
        """
        if isinstance(self.line, str):
            sep = self.api.command_separator or "|"
            current_line = self.line.replace(sep * 2, sep)
            if current_line != self.line:
                self.line = current_line

    def format(self, preamble: bool = False, color: str = "", to_mud: bool = False) -> None:
        """Format the message. A locked line is already formatted, so this does nothing.

        With ``to_mud`` an internal line gets only its line endings: the preamble
        and colour codes are for a client's display, and the MUD must receive the
        bare command (#555).

        A MUD line gets only its line endings: its ``@`` and doubled separators
        reach the client unchanged, and ``color`` does not apply to it (#718).

        With ``to_mud`` a client line gets its doubled command separator collapsed and its
        line endings, nothing else: the text the user typed reaches the MUD as typed, so
        ``@R``, ``@@`` and an e-mail address are not converted (#1124). A line typed with echo
        off keeps its doubled separator too (#1116).
        """
        if self._line_locked:
            return
        if self.is_io:
            if self.frommud:  # MUD text is already ANSI and is not proxy markup
                self.add_line_endings()
                return
            if self.internal:  # generated from the proxy
                if to_mud:
                    self.add_line_endings()
                    return
                if self.preamble:
                    self.add_preamble()
            else:  # the line came from a client
                # a line typed with echo off reaches the mud as typed (#1116)
                if not self.mask_log:
                    self.fix_double_command_seperator()
                if to_mud:  # typed text is not colour markup (#1124)
                    self.add_line_endings()
                    return

            self.color_line()
            self.add_line_endings()

    def get_attributes_to_format(self) -> dict[int, list[tuple[str, str]]]:
        """Get the attributes to format for display.

        Returns:
            A list of attribute tuples for formatting.

        """
        attributes = super().get_attributes_to_format()
        attributes[0].append(("Line Modified", "line_modified"))
        attributes[0].append(("Originated", "originated"))
        attributes[0].append(("Type", "line_type"))
        return attributes

    def one_line_summary(self) -> str:
        """Get a one-line summary of the network data.

        Returns:
            A formatted summary string.

        """
        shown = echo_off_placeholder(self.line) if self.mask_log else repr(self.line)
        return f"{self.__class__.__name__:<20} {self.uuid} {self.originated} {shown}"

    def __str__(self) -> str:
        """Return a string representation of the line.

        A ``str`` line is returned as is. A ``bytes`` or ``bytearray`` line
        (telnet commands) is decoded as latin-1, which maps each byte to one
        character, so the result is lossless and round-trips through
        ``.encode("latin-1")``.

        Returns:
            The line content as a string.

        """
        if isinstance(self.line, str):
            return self.line
        return bytes(self.line).decode("latin-1")

    def __repr__(self) -> str:
        """Return a detailed representation of the network data line.

        Returns:
            The one-line summary.

        """
        return self.one_line_summary()

    def add_preamble(self, error: bool = False) -> None:
        """Add the preamble to the line only if it is from internal and is an IO message."""
        if self.internal and self.is_io:
            preamblecolor = self.api("plugins.core.proxy:preamble.color.get")(error=error)
            preambletext = self.api("plugins.core.proxy:preamble.get")()
            # !s keeps the old implicit str(); an IO line is already str from __init__.
            self.line = f"{preamblecolor}{preambletext}@w: {self.line!s}"


class NetworkData(TrackedRecordMixin, TrackedList):  # type: ignore[misc]  # mixin hashes by uuid; list/dict set __hash__ None
    """this is a base record of a list of NetworkDataLine records."""

    def __init__(
        self,
        message: (
            NetworkDataLine | str | bytes | list[NetworkDataLine] | list[str] | list[bytes] | None
        ) = None,
        owner_id: str = "",
    ) -> None:
        """Initialize the class."""
        items: list[Any]
        if message is None:
            items = []
        elif isinstance(message, list):
            items = message
        else:
            items = [message]

        TrackedList.__init__(
            self,
            items,
            tracking_max_changes=current_max_changes(),
            tracking_capture_stack=current_capture_stacks(),
        )
        self._init_record(owner_id)
        self.api = API(owner_id=self.owner_id)

    def _tracking_syncs_on_link(self, _location: Any) -> bool:
        """Say that storing a line does not change the line's lock.

        See ``NetworkDataLine._tracking_syncs_on_link``, including its limit.
        """
        return False

    def tracking_convert_item(self, value: Any, location: Any = "") -> NetworkDataLine:
        """Turn a stored value into a ``NetworkDataLine`` that has this list as its parent.

        Every way of storing an item goes through here: construction, ``append``,
        ``insert``, ``extend``, ``+=`` and ``__setitem__``, slices included.

        Raises:
            TypeError: If the value is not a line, str, bytes or bytearray.

        """
        line: NetworkDataLine
        if isinstance(value, (str, bytes, bytearray)):
            line = NetworkDataLine(value)
        elif isinstance(value, NetworkDataLine):
            line = value
        else:
            msg = f"item must be a NetworkDataLine object or a string, not {type(value)} {value!r}"
            raise TypeError(msg)
        line.parent = self
        line.add_parent(self)
        return line

    def _tracking_remove_child_tracked_item(self, trackable_item: Any, scan: bool = True) -> None:
        """Detach a line that this list no longer holds anywhere.

        pydatatracker calls this once for each removed item that is no longer stored at
        any index, on every removal path. The line stops listing this list as a parent.
        Identity is used because ``==`` on records compares uuids.
        """
        was_child = trackable_item._tracking_uuid in self._tracking_child_tracked_items
        super()._tracking_remove_child_tracked_item(trackable_item, scan)
        if was_child and isinstance(trackable_item, NetworkDataLine):
            trackable_item.parents = [p for p in trackable_item.parents if p is not self]
            if trackable_item.parent is self:
                trackable_item.parent = None

    @property
    def locked(self) -> bool:
        """Whether the list refuses changes."""
        return bool(self._tracking_locked)

    def _monitored_fields(self) -> list[str]:
        """A list has no monitored fields."""
        return []

    def _original_value(self, name: str) -> Any:
        """A list has no monitored fields, so there is no original value."""
        return None

    def get_first_line(self) -> str | bytes:
        """Get the first non-empty line from the network data.

        Returns:
            The first valid line or "No data found" if empty.

        """
        if len(self) == 0:
            return "No data found"
        for networkline in self:
            original: str | bytes = networkline.original_line
            if original not in ["#BP", b"#BP", "", b"", "''", b"''"]:
                if networkline.mask_log:
                    return echo_off_placeholder(original)
                return original
        return ""

    def one_line_summary(self) -> str:
        """Get a one line summary of the record."""
        return f"{self.__class__.__name__:<20} {self.uuid} {len(self)} {self.get_first_line()!r}"
