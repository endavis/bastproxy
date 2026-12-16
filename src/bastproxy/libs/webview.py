# Project: bastproxy
# Filename: libs/webview.py
#
# File Description: structured views for web data providers: builder and validator
#
# By: Bast
"""Structured views for web data providers (#917).

A view is a versioned tree of typed nodes: content and meaning only (spans, alignment,
emphasis); the client owns layout, fonts and theme. A plugin builds one with ``ViewBuilder``
and returns it from the snapshot of a ``view`` provider. Core checks it with ``validate_view``
at send time and never sends a view that fails. ``validate_view`` is hand-written; the JSON
Schema file ``plugins/core/web/schema/view-v1.schema.json`` describes the same format for
clients, and the tests check that the two agree.

This module knows nothing about colour codes: the builder takes the converter as an argument,
a function that turns text with ``@`` colour codes into spans.
"""

# Standard Library
import copy
import json
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

VIEW_VERSION = 1
ALIGNMENTS = ("left", "center", "right")
MAX_VIEW_DEPTH = 24
MAX_VIEW_NODES = 20_000
MAX_VIEW_BYTES = 262_144
MAX_LINK_COMMAND = 256
MAX_LINK_HINT = 1024
MAX_MENU_ITEMS = 32
MAX_PROMPT_FIELDS = 4
MAX_PROMPT_NAME = 64
MAX_PROMPT_TEXT = 128
MAX_PROMPT_CHOICES = 64
MAX_PROMPT_MULTI_CHOICES = 256
_PROMPT_TEXT_KEYS = ("label", "placeholder", "default")
PROMPT_FIELD_KINDS = ("colour",)
# one foreground ``@`` colour code: a letter of the 16 colours or ``@x`` and 000 to 255
PROMPT_COLOUR_PATTERN = r"@(?:[krgybmcwDRGYBMCW]|x(?:[01][0-9]{2}|2[0-4][0-9]|25[0-5]))"
PROMPT_COLOUR_RE = re.compile(PROMPT_COLOUR_PATTERN)
_MENU_LEAF_KEYS = ("command", "args", "hint", "checked", "prompt", "window_action", "window_value")
MAX_MENU_LABEL = 64
MAX_COLUMN_WIDTH = 1000
COUNTDOWN_FORMATS = ("auto", "mm:ss", "h:mm:ss")
MAX_COUNTDOWN_END = 253402300799  # 9999-12-31T23:59:59Z
MAX_COPY_TEXT = 4096
MAX_TOOLTIP_TEXT = 1024

# window actions: a plugin acts on its own window in a client (a socket message or a menu item)
WINDOW_ACTIONS_PLAIN = ("show", "hide", "toggle", "front", "back")
WINDOW_ACTIONS_FLAG = ("shade", "lock", "titlebar", "tabline", "resize", "header_shade")
MAX_WINDOW_LINES = 1000
MAX_WINDOW_TABS = 32
_WINDOW_ACTIONS_COUNT = {"max_lines": MAX_WINDOW_LINES, "max_tabs": MAX_WINDOW_TABS}
WINDOW_POSITIONS = (
    "top_left",
    "top",
    "top_right",
    "left",
    "center",
    "right",
    "bottom_left",
    "bottom",
    "bottom_right",
)
WINDOW_ACTIONS = (
    *WINDOW_ACTIONS_PLAIN,
    *WINDOW_ACTIONS_FLAG,
    *_WINDOW_ACTIONS_COUNT,
    "position",
)

COLUMN_ID_RE = re.compile(r"[a-z0-9_]+")
TAB_ID_RE = re.compile(r"[a-z0-9_-]+")
# every control character (Unicode Cc) except a newline; the schema uses the same pattern text
COPY_CONTROL_PATTERN = r"[\u0000-\u0009\u000b-\u001f\u007f-\u009f]"
COPY_CONTROL_RE = re.compile(COPY_CONTROL_PATTERN)

_SPAN_REQUIRED = ("text", "fg", "bg", "bold")
_SPAN_OPTIONAL = ("italic", "underline", "link", "copy", "tooltip", "countdown", "format")
_BADGE_OPTIONAL: tuple[str, ...] = ()

SpansConverter = Callable[[str], list[dict[str, Any]]]


def window_action_problem(action: object, value: object) -> str | None:
    """Why a window action and its value are not allowed, or None when they are.

    ``value`` None means no value. Plain actions take none; flag actions take none or a bool;
    ``max_lines`` and ``max_tabs`` need an int in range (a bool is refused); ``position`` needs
    one of ``WINDOW_POSITIONS``.
    """
    if not isinstance(action, str) or action not in WINDOW_ACTIONS:
        return f"action must be one of {WINDOW_ACTIONS}"
    if action in WINDOW_ACTIONS_PLAIN:
        return None if value is None else f"{action} takes no value"
    if action in WINDOW_ACTIONS_FLAG:
        if value is None or isinstance(value, bool):
            return None
        return f"{action} takes true, false or no value"
    if action in _WINDOW_ACTIONS_COUNT:
        limit = _WINDOW_ACTIONS_COUNT[action]
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= limit:
            return f"{action} needs a whole number from 0 to {limit}"
        return None
    if not isinstance(value, str) or value not in WINDOW_POSITIONS:
        return f"position needs one of {WINDOW_POSITIONS}"
    return None


class ViewError(ValueError):
    """A view that is not valid; the message names where."""


def _fail(path: str, reason: str) -> ViewError:
    """A ``ViewError`` for ``reason`` at ``path`` (empty for the view itself)."""
    return ViewError(f"{path or 'view'}: {reason}")


def _join(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


class _Walk:
    """One validation run: counts the objects it has seen."""

    def __init__(self, output_line: bool = False) -> None:
        self.nodes = 0
        self.output_line = output_line

    def obj(
        self, value: object, path: str, required: Sequence[str], optional: Sequence[str] = ()
    ) -> dict[str, Any]:
        """Check a closed object: a dict with only string keys, all required keys, no others."""
        if not isinstance(value, dict):
            raise _fail(path, "must be an object")
        self.nodes += 1
        if self.nodes > MAX_VIEW_NODES:
            raise _fail(path, f"more than {MAX_VIEW_NODES} objects")
        for key in value:
            if not isinstance(key, str):
                raise _fail(path, "keys must be text")
        missing = [key for key in required if key not in value]
        if missing:
            raise _fail(path, f"missing {', '.join(missing)}")
        extra = sorted(key for key in value if key not in required and key not in optional)
        if extra:
            raise _fail(path, f"unknown keys {', '.join(extra)}")
        return value

    @staticmethod
    def items(value: object, path: str) -> list[Any]:
        if not isinstance(value, list):
            raise _fail(path, "must be a list")
        return value

    @staticmethod
    def text(value: object, path: str, *, single_line: bool = False) -> str:
        if not isinstance(value, str):
            raise _fail(path, "must be text")
        if single_line and "\n" in value:
            raise _fail(path, "text must not contain a newline")
        return value

    @staticmethod
    def flag(value: object, path: str) -> None:
        if not isinstance(value, bool):
            raise _fail(path, "must be true or false")

    @staticmethod
    def colour(value: object, path: str) -> None:
        if value is None:
            return
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 255:
            raise _fail(path, "must be null or an integer from 0 to 255")

    @staticmethod
    def align(value: object, path: str) -> None:
        if value not in ALIGNMENTS:
            raise _fail(path, f"must be one of {ALIGNMENTS}")

    @staticmethod
    def call_target(item: dict[str, Any], path: str) -> None:
        """Check the ``command`` and ``args`` of a link or a menu item."""
        if "command" not in item:
            raise _fail(_join(path, "args"), "needs command")
        command = item["command"]
        if not isinstance(command, str) or not 0 < len(command) <= MAX_LINK_COMMAND:
            raise _fail(
                _join(path, "command"), f"must be text of 1 to {MAX_LINK_COMMAND} characters"
            )
        args = item.get("args")
        if (
            "args" in item
            and not isinstance(args, str)
            and (not isinstance(args, list) or not all(isinstance(arg, str) for arg in args))
        ):
            raise _fail(_join(path, "args"), "must be text or a list of text")

    @staticmethod
    def hint(item: dict[str, Any], path: str) -> None:
        """Check the optional ``hint`` of a link or a menu item: one line of text."""
        if "hint" not in item:
            return
        here = _join(path, "hint")
        value = item["hint"]
        if (
            not isinstance(value, str)
            or not 0 < len(value) <= MAX_LINK_HINT
            or "\n" in value
            or "\r" in value
        ):
            raise _fail(here, f"must be one line of text of 1 to {MAX_LINK_HINT} characters")

    def prompt(self, item: dict[str, Any], path: str) -> None:
        """Check the optional ``prompt`` of a link or a menu leaf item: 1 to 4 input fields.

        A required field may not follow an optional one, and names are unique.
        """
        if "prompt" not in item:
            return
        here = _join(path, "prompt")
        fields = self.items(item["prompt"], here)
        if not 1 <= len(fields) <= MAX_PROMPT_FIELDS:
            raise _fail(here, f"must hold 1 to {MAX_PROMPT_FIELDS} fields")
        seen: set[str] = set()
        optional_seen = False
        for index, entry in enumerate(fields):
            where = f"{here}[{index}]"
            field = self.obj(
                entry,
                where,
                ("name", "label"),
                (
                    "placeholder",
                    "default",
                    "required",
                    "choices",
                    "default_selected_tab",
                    "default_from",
                    "multiple",
                    "kind",
                ),
            )
            name = field["name"]
            if (
                not isinstance(name, str)
                or not 0 < len(name) <= MAX_PROMPT_NAME
                or "\n" in name
                or "\r" in name
            ):
                raise _fail(
                    _join(where, "name"),
                    f"must be one line of text of 1 to {MAX_PROMPT_NAME} characters",
                )
            if name in seen:
                raise _fail(_join(where, "name"), f"duplicate field name {name!r}")
            seen.add(name)
            self.prompt_kind(field, where)
            multiple = self.prompt_multiple(field, where, last=index == len(fields) - 1)
            for key in _PROMPT_TEXT_KEYS:
                if key in field and not (key == "default" and multiple):
                    self.prompt_text(field[key], _join(where, key))
            self.prompt_choices(field, where, multiple=multiple)
            self.prompt_default_from(field, where, fields[:index])
            if "required" in field:
                self.flag(field["required"], _join(where, "required"))
            if field.get("required", True):
                if optional_seen:
                    raise _fail(
                        _join(where, "required"), "a required field cannot follow an optional one"
                    )
            else:
                optional_seen = True
        self.prompt_fills(fields, here)

    def prompt_kind(self, field: dict[str, Any], where: str) -> None:
        """Check the optional ``kind`` of one prompt field (only ``colour``).

        A colour field is required, has a ``default`` or ``default_from`` and no choices.
        """
        if "kind" not in field:
            return
        here = _join(where, "kind")
        if field["kind"] not in PROMPT_FIELD_KINDS:
            raise _fail(here, f"must be one of {PROMPT_FIELD_KINDS}")
        for key in ("choices", "multiple", "default_selected_tab"):
            if key in field:
                raise _fail(here, f"a colour field cannot have {key}")
        if field.get("required", True) is False:
            raise _fail(_join(where, "required"), "a colour field must be required")
        if "default" not in field and "default_from" not in field:
            raise _fail(here, "needs default or default_from")
        default = field.get("default")
        if isinstance(default, str) and not PROMPT_COLOUR_RE.fullmatch(default):
            raise _fail(
                _join(where, "default"),
                "must be one colour code: a letter of krgybmcwDRGYBMCW or x000 to x255, after @",
            )

    def prompt_multiple(self, field: dict[str, Any], where: str, *, last: bool) -> bool:
        """Check ``multiple`` of one prompt field; return True when the field is a multi-select.

        A multi-select has choices, is the last field and starts from a ``default`` list or from
        ``default_from``.
        """
        if "multiple" not in field:
            return False
        here = _join(where, "multiple")
        self.flag(field["multiple"], here)
        if "choices" not in field:
            raise _fail(here, "needs choices")
        if not field["multiple"]:
            return False
        if not last:
            raise _fail(here, "is allowed only on the last field")
        if "default_selected_tab" in field:
            raise _fail(here, "cannot be used with default_selected_tab")
        if "default" not in field and "default_from" not in field:
            raise _fail(here, "needs default or default_from")
        return True

    def prompt_values(self, value: object, path: str) -> list[str]:
        """Check a list of 0 to ``MAX_PROMPT_MULTI_CHOICES`` unique one-line texts."""
        entries = self.items(value, path)
        if len(entries) > MAX_PROMPT_MULTI_CHOICES:
            raise _fail(path, f"must hold at most {MAX_PROMPT_MULTI_CHOICES} entries")
        seen: set[str] = set()
        for index, entry in enumerate(entries):
            self.prompt_text(entry, f"{path}[{index}]")
            if entry in seen:
                raise _fail(f"{path}[{index}]", f"duplicate entry {entry!r}")
            seen.add(entry)
        return entries

    def prompt_fills(self, fields: Sequence[Any], here: str) -> None:
        """Check the list ``fill`` of the choices of a field against the fields that use it.

        A list ``fill`` is allowed only on the source of a multi-select ``default_from`` and each
        entry is a choice value of that multi-select; a text ``fill`` is refused there.
        """
        for index, source in enumerate(fields):
            choices = source.get("choices")
            if not isinstance(choices, list):
                continue
            name = source["name"]
            targets = [
                (other_index, other)
                for other_index, other in enumerate(fields)
                if other.get("default_from") == name and other_index > index
            ]
            multi = [(i, t) for i, t in targets if t.get("multiple") is True]
            text_targets = [(i, t) for i, t in targets if t.get("multiple") is not True]
            allowed = {c["value"] for _, t in multi for c in t["choices"]}
            colour = any(t.get("kind") == "colour" for _, t in targets)
            for position, choice in enumerate(choices):
                fill = choice.get("fill")
                spot = f"{here}[{index}].choices[{position}].fill"
                if "options" in choice:
                    self.prompt_options(
                        choice, f"{here}[{index}].choices[{position}]", multi, text_targets, allowed
                    )
                if isinstance(fill, list):
                    if not multi:
                        raise _fail(spot, "a list fill needs a multiple field with default_from")
                    if text_targets:
                        raise _fail(spot, "a list fill cannot feed a text field")
                    for item_index, item in enumerate(fill):
                        if item not in allowed:
                            raise _fail(
                                f"{spot}[{item_index}]",
                                "must be one of the multiple field's choice values",
                            )
                elif multi and fill is not None:
                    raise _fail(spot, "must be a list when a multiple field uses it")
                elif colour and not (isinstance(fill, str) and PROMPT_COLOUR_RE.fullmatch(fill)):
                    raise _fail(spot, "must be a colour code when a colour field uses it")

    @staticmethod
    def prompt_options(
        choice: dict[str, Any],
        spot: str,
        multi: Sequence[Any],
        text_targets: Sequence[Any],
        allowed: set[str],
    ) -> None:
        """Check the ``options`` of one source choice against the multiple field it feeds.

        ``options`` is allowed only where a list ``fill`` is: on a choice of a field that feeds a
        multiple field through ``default_from`` and no text field. Each entry is a choice value of
        that multiple field, and every list ``fill`` entry of the choice is also an option.
        """
        here = f"{spot}.options"
        if not multi:
            raise _fail(here, "needs a multiple field with default_from")
        if text_targets:
            raise _fail(here, "cannot feed a text field")
        options = choice["options"]
        for item_index, item in enumerate(options):
            if item not in allowed:
                raise _fail(
                    f"{here}[{item_index}]", "must be one of the multiple field's choice values"
                )
        fill = choice.get("fill")
        if isinstance(fill, list):
            for item_index, item in enumerate(fill):
                if item not in options:
                    raise _fail(f"{spot}.fill[{item_index}]", "must also be one of the options")

    @staticmethod
    def prompt_text(value: object, path: str, *, minimum: int = 1) -> None:
        """Check one line of prompt text of ``minimum`` to ``MAX_PROMPT_TEXT`` characters."""
        if (
            not isinstance(value, str)
            or not minimum <= len(value) <= MAX_PROMPT_TEXT
            or "\n" in value
            or "\r" in value
        ):
            raise _fail(
                path, f"must be one line of text of {minimum} to {MAX_PROMPT_TEXT} characters"
            )

    def prompt_default_from(
        self, field: dict[str, Any], where: str, earlier: Sequence[object]
    ) -> None:
        """Check ``default_from`` of one prompt field against the fields before it."""
        if "default_from" not in field:
            return
        here = _join(where, "default_from")
        value = field["default_from"]
        if (
            not isinstance(value, str)
            or not 0 < len(value) <= MAX_PROMPT_NAME
            or "\n" in value
            or "\r" in value
        ):
            raise _fail(here, f"must be one line of text of 1 to {MAX_PROMPT_NAME} characters")
        if "default" in field:
            raise _fail(here, "cannot be used with default")
        if "choices" in field and field.get("multiple") is not True:
            raise _fail(here, "cannot be used on a field with choices")
        for other in earlier:
            if isinstance(other, dict) and other.get("name") == value and "choices" in other:
                return
        raise _fail(here, f"must name an earlier field with choices, not {value!r}")

    def prompt_choices(self, field: dict[str, Any], where: str, *, multiple: bool = False) -> None:
        """Check ``choices`` and ``default_selected_tab`` of one prompt field.

        A ``multiple`` field may hold up to ``MAX_PROMPT_MULTI_CHOICES`` choices and takes a list
        ``default`` of choice values; a ``fill`` is text or, for a multiple field's source, a list.
        """
        if "default_selected_tab" in field:
            here = _join(where, "default_selected_tab")
            self.flag(field["default_selected_tab"], here)
            if self.output_line:
                raise _fail(here, "is not allowed on an output-line link (no shown tab)")
            if "choices" not in field:
                raise _fail(here, "needs choices")
        if "choices" not in field:
            return
        here = _join(where, "choices")
        choices = self.items(field["choices"], here)
        limit = MAX_PROMPT_MULTI_CHOICES if multiple else MAX_PROMPT_CHOICES
        if not 1 <= len(choices) <= limit:
            raise _fail(here, f"must hold 1 to {limit} choices")
        values: set[str] = set()
        for index, entry in enumerate(choices):
            spot = f"{here}[{index}]"
            choice = self.obj(entry, spot, ("value", "label"), ("fill", "options"))
            for key in ("value", "label"):
                self.prompt_text(choice[key], _join(spot, key))
            if "fill" in choice:
                if isinstance(choice["fill"], list):
                    self.prompt_values(choice["fill"], _join(spot, "fill"))
                else:
                    self.prompt_text(choice["fill"], _join(spot, "fill"), minimum=0)
            if "options" in choice:
                if multiple:
                    raise _fail(
                        _join(spot, "options"), "is not allowed on the choices of a multiple field"
                    )
                self.prompt_values(choice["options"], _join(spot, "options"))
            value = choice["value"]
            if value in values:
                raise _fail(_join(spot, "value"), f"duplicate choice value {value!r}")
            values.add(value)
        if multiple and "default" in field:
            chosen = self.prompt_values(field["default"], _join(where, "default"))
            for index, entry in enumerate(chosen):
                if entry not in values:
                    raise _fail(
                        f"{_join(where, 'default')}[{index}]", "must be one of the choice values"
                    )
        elif "default" in field and field["default"] not in values:
            raise _fail(_join(where, "default"), "must be one of the choice values")

    @staticmethod
    def copy_text(value: object, path: str) -> None:
        """Check the ``copy`` of a span: text, newlines allowed, no other control character."""
        if (
            not isinstance(value, str)
            or not 0 < len(value) <= MAX_COPY_TEXT
            or COPY_CONTROL_RE.search(value) is not None
        ):
            raise _fail(
                path,
                f"must be text of 1 to {MAX_COPY_TEXT} characters "
                "with no control characters but newline",
            )

    @staticmethod
    def tooltip_text(value: object, path: str) -> None:
        """Check the ``tooltip`` of a span: text, newlines allowed, no other control character."""
        if (
            not isinstance(value, str)
            or not 0 < len(value) <= MAX_TOOLTIP_TEXT
            or COPY_CONTROL_RE.search(value) is not None
        ):
            raise _fail(
                path,
                f"must be text of 1 to {MAX_TOOLTIP_TEXT} characters "
                "with no control characters but newline",
            )

    def link(self, value: object, path: str) -> None:
        link = self.obj(value, path, ("command",), ("args", "hint", "prompt"))
        self.call_target(link, path)
        self.hint(link, path)
        self.prompt(link, path)

    def menu(self, value: object, path: str) -> None:
        """Check a window menu: closed items, submenus included, at most ``MAX_MENU_ITEMS``."""
        entries = self.items(value, path)
        if len(entries) > MAX_MENU_ITEMS:
            raise _fail(path, f"more than {MAX_MENU_ITEMS} items")
        total = 0
        for index, entry in enumerate(entries):
            total += self.menu_entry(entry, f"{path}[{index}]", nested=False)
        if total > MAX_MENU_ITEMS:
            raise _fail(path, f"more than {MAX_MENU_ITEMS} items, counting those in submenus")

    def menu_entry(self, entry: object, here: str, *, nested: bool) -> int:
        """Check one menu item, or a submenu when not ``nested``; return the items it counts."""
        optional = _MENU_LEAF_KEYS if nested else (*_MENU_LEAF_KEYS, "items")
        item = self.obj(entry, here, ("label",), optional)
        label = self.text(item["label"], _join(here, "label"), single_line=True)
        if not 0 < len(label) <= MAX_MENU_LABEL:
            raise _fail(_join(here, "label"), f"must be text of 1 to {MAX_MENU_LABEL} characters")
        if "items" in item:
            for key in _MENU_LEAF_KEYS:
                if key in item:
                    raise _fail(_join(here, key), "not allowed on a submenu")
            inner_path = _join(here, "items")
            inner = self.items(item["items"], inner_path)
            if not inner:
                raise _fail(inner_path, "must hold 1 or more items")
            if len(inner) > MAX_MENU_ITEMS - 1:
                raise _fail(inner_path, f"more than {MAX_MENU_ITEMS - 1} items")
            for index, sub in enumerate(inner):
                self.menu_entry(sub, f"{inner_path}[{index}]", nested=True)
            return 1 + len(inner)
        if "window_action" in item or "window_value" in item:
            if "window_action" not in item:
                raise _fail(_join(here, "window_value"), "needs window_action")
            for key in ("command", "args", "hint", "prompt", "checked"):
                if key in item:
                    raise _fail(_join(here, key), "not allowed with window_action")
            problem = window_action_problem(item["window_action"], item.get("window_value"))
            if problem is not None:
                known = (
                    isinstance(item["window_action"], str)
                    and item["window_action"] in WINDOW_ACTIONS
                )
                bad = "window_value" if known else "window_action"
                raise _fail(_join(here, bad), problem)
            return 1
        if "command" in item or "args" in item or "hint" in item or "prompt" in item:
            if "command" not in item:
                first = next(key for key in ("args", "hint", "prompt") if key in item)
                raise _fail(_join(here, first), "needs command")
            self.call_target(item, here)
            self.hint(item, here)
            self.prompt(item, here)
        if "checked" in item:
            self.flag(item["checked"], _join(here, "checked"))
        return 1

    @staticmethod
    def end_time(value: object, path: str) -> None:
        """Check a countdown end: epoch seconds, an int or a float from 0 to the maximum."""
        # a range check refuses negatives, NaN and infinities, and avoids an OverflowError
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not 0 <= value <= MAX_COUNTDOWN_END
        ):
            raise _fail(path, f"must be epoch seconds from 0 to {MAX_COUNTDOWN_END}")

    def badge(self, value: object, path: str) -> None:
        """Check a title badge: spans with colour and bold only."""
        self.spans(value, path, optional=_BADGE_OPTIONAL)

    def spans(self, value: object, path: str, optional: Sequence[str] = _SPAN_OPTIONAL) -> None:
        for index, item in enumerate(self.items(value, path)):
            here = f"{path}[{index}]"
            span = self.obj(item, here, _SPAN_REQUIRED, optional)
            self.text(span["text"], _join(here, "text"), single_line=True)
            self.colour(span["fg"], _join(here, "fg"))
            self.colour(span["bg"], _join(here, "bg"))
            for key in ("bold", "italic", "underline"):
                if key in span:
                    self.flag(span[key], _join(here, key))
            if "link" in span:
                self.link(span["link"], _join(here, "link"))
            if "copy" in span:
                if "link" in span:
                    raise _fail(_join(here, "copy"), "not allowed with link")
                self.copy_text(span["copy"], _join(here, "copy"))
            if "tooltip" in span:
                self.tooltip_text(span["tooltip"], _join(here, "tooltip"))
            if "countdown" in span:
                self.end_time(span["countdown"], _join(here, "countdown"))
            if "format" in span:
                if "countdown" not in span:
                    raise _fail(_join(here, "format"), "needs countdown")
                if span["format"] not in COUNTDOWN_FORMATS:
                    raise _fail(_join(here, "format"), f"must be one of {COUNTDOWN_FORMATS}")

    def lines(self, value: object, path: str) -> None:
        for index, item in enumerate(self.items(value, path)):
            here = f"{path}[{index}]"
            line = self.obj(item, here, ("spans",), ("align",))
            self.spans(line["spans"], _join(here, "spans"))
            if "align" in line:
                self.align(line["align"], _join(here, "align"))

    def columns(self, value: object, path: str) -> int:
        seen: set[str] = set()
        columns = self.items(value, path)
        for index, item in enumerate(columns):
            here = f"{path}[{index}]"
            column = self.obj(item, here, ("id", "header"), ("align", "width"))
            ident = column["id"]
            if not isinstance(ident, str) or COLUMN_ID_RE.fullmatch(ident) is None:
                raise _fail(_join(here, "id"), "must be lower case letters, digits and _")
            if ident in seen:
                raise _fail(_join(here, "id"), f"duplicate column id {ident!r}")
            seen.add(ident)
            self.spans(column["header"], _join(here, "header"))
            if "align" in column:
                self.align(column["align"], _join(here, "align"))
            width = column.get("width")
            if "width" in column and (
                not isinstance(width, int)
                or isinstance(width, bool)
                or not 1 <= width <= MAX_COLUMN_WIDTH
            ):
                raise _fail(
                    _join(here, "width"), f"must be an integer from 1 to {MAX_COLUMN_WIDTH}"
                )
        return len(columns)

    def row(self, value: object, path: str, column_count: int) -> None:
        row = self.obj(value, path, ("type", "cells"))
        if row["type"] != "row":
            raise _fail(_join(path, "type"), "must be 'row'")
        cells = self.items(row["cells"], _join(path, "cells"))
        if len(cells) != column_count:
            raise _fail(_join(path, "cells"), f"{len(cells)} cells for {column_count} columns")
        for index, cell in enumerate(cells):
            self.spans(cell, f"{_join(path, 'cells')}[{index}]")

    def table(self, value: dict[str, Any], path: str) -> None:
        table = self.obj(value, path, ("type", "columns", "rows"), ("header", "footer"))
        count = self.columns(table["columns"], _join(path, "columns"))
        rows = self.items(table["rows"], _join(path, "rows"))
        for index, item in enumerate(rows):
            self.row(item, f"{_join(path, 'rows')}[{index}]", count)
        for key in ("header", "footer"):
            if key in table:
                self.row(table[key], _join(path, key), count)

    def tabs(self, value: dict[str, Any], path: str, depth: int) -> None:
        node = self.obj(value, path, ("type", "tabs"), ("selected",))
        seen: set[str] = set()
        for index, item in enumerate(self.items(node["tabs"], _join(path, "tabs"))):
            here = f"{_join(path, 'tabs')}[{index}]"
            tab = self.obj(item, here, ("type", "id", "label", "body"))
            if tab["type"] != "tab":
                raise _fail(_join(here, "type"), "must be 'tab'")
            ident = tab["id"]
            if not isinstance(ident, str) or TAB_ID_RE.fullmatch(ident) is None:
                raise _fail(_join(here, "id"), "must be lower case letters, digits, _ and -")
            if ident in seen:
                raise _fail(_join(here, "id"), f"duplicate tab id {ident!r}")
            seen.add(ident)
            label = tab["label"]
            if isinstance(label, list):
                if not label:
                    raise _fail(_join(here, "label"), "must be text or a non-empty list of spans")
                self.spans(label, _join(here, "label"))
            elif not isinstance(label, str) or not label:
                raise _fail(_join(here, "label"), "must be non-empty text or a list of spans")
            self.body(tab["body"], _join(here, "body"), depth + 1)
        if "selected" in node and (
            not isinstance(node["selected"], str) or node["selected"] not in seen
        ):
            raise _fail(_join(path, "selected"), "must be the id of one of the tabs")

    def details(self, value: dict[str, Any], path: str, depth: int) -> None:
        node = self.obj(value, path, ("type", "summary", "body"), ("open",))
        summary = self.obj(node["summary"], _join(path, "summary"), ("spans",), ("align",))
        self.spans(summary["spans"], _join(path, "summary.spans"))
        if "align" in summary:
            self.align(summary["align"], _join(path, "summary.align"))
        if "open" in node:
            self.flag(node["open"], _join(path, "open"))
        self.body(node["body"], _join(path, "body"), depth + 1)

    def node(self, value: object, path: str, depth: int) -> None:
        if depth > MAX_VIEW_DEPTH:
            raise _fail(path, f"nested deeper than {MAX_VIEW_DEPTH} levels")
        if not isinstance(value, dict):
            raise _fail(path, "must be an object")
        kind = value.get("type")
        if kind == "text":
            node = self.obj(value, path, ("type", "lines"))
            self.lines(node["lines"], _join(path, "lines"))
        elif kind == "table":
            self.table(value, path)
        elif kind == "tabs":
            self.tabs(value, path, depth)
        elif kind == "details":
            self.details(value, path, depth)
        else:
            raise _fail(path, f"unknown node type {str(kind)[:40]!r}")

    def body(self, value: object, path: str, depth: int) -> None:
        for index, item in enumerate(self.items(value, path)):
            self.node(item, f"{path}[{index}]", depth)


def tab_ids(view: object) -> frozenset[str]:
    """The id of every tab in a view, in any ``tabs`` node, nested ones too.

    Reads a checked view but does not trust it: ``None`` or anything that is not a view
    gives an empty set.
    """
    found: set[str] = set()
    pending: list[Any] = [view.get("body") if isinstance(view, dict) else None]
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, dict):
            if item.get("type") == "tabs" and isinstance(item.get("tabs"), list):
                for tab in item["tabs"]:
                    if isinstance(tab, dict):
                        if isinstance(tab.get("id"), str):
                            found.add(tab["id"])
                        pending.append(tab.get("body"))
            elif item.get("type") == "details":
                pending.append(item.get("body"))
    return frozenset(found)


def validate_link(value: object) -> None:
    """Check that ``value`` is a valid link: a ``command`` and optional ``args``.

    The rules and limits are those of a span ``link`` in a view.

    Raises:
        ViewError: The link is not valid; the message names the reason.

    """
    _Walk(output_line=True).link(value, "link")


def validate_view(data: object) -> None:
    """Check that ``data`` is a valid view, within the depth, node and size limits.

    Raises:
        ViewError: The view is not valid; the message names the location and the reason.

    """
    walk = _Walk()
    optional = ("title", "badge", "header", "footer", "center", "follow_end", "menu", "header_rows")
    view = walk.obj(data, "", ("v", "type", "body"), optional)
    version = view["v"]
    if not isinstance(version, int) or isinstance(version, bool) or version != VIEW_VERSION:
        raise _fail("v", f"must be {VIEW_VERSION}")
    if view["type"] != "view":
        raise _fail("type", "must be 'view'")
    if "title" in view:
        walk.text(view["title"], "title")
    if "badge" in view:
        walk.badge(view["badge"], "badge")
    if "center" in view:
        walk.flag(view["center"], "center")
    if "follow_end" in view:
        walk.flag(view["follow_end"], "follow_end")
    if "header_rows" in view:
        rows = view["header_rows"]
        if not isinstance(rows, int) or isinstance(rows, bool) or rows < 1:
            raise _fail("header_rows", "must be a whole number of 1 or more")
        if "header" not in view:
            raise _fail("header_rows", "needs header")
    if "menu" in view:
        walk.menu(view["menu"], "menu")
    for key in ("header", "footer"):
        if key in view:
            walk.lines(view[key], key)
    walk.body(view["body"], "body", 1)
    size = len(json.dumps(view, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    if size > MAX_VIEW_BYTES:
        raise _fail("", f"{size} bytes, more than {MAX_VIEW_BYTES}")


class ViewBuilder:
    """Builds view data, converting ``@`` colour codes to spans with an injected converter.

    A plugin passes ``self.api("plugins.core.colors:colorcode.to.spans")``. Every method returns
    new plain data; ``view`` checks the result with ``validate_view``.
    """

    def __init__(self, to_spans: SpansConverter) -> None:
        self._to_spans = to_spans

    @staticmethod
    def link(
        command: str,
        args: str | Sequence[str] | None = None,
        prompt: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """A link: the ``command`` and ``args`` of a socket ``call`` the client runs on a click.

        ``prompt`` (``prompt_field`` results, 1 to 4) makes the client ask for input first and
        append each typed value, in field order, to the ``args`` list; use list ``args``.
        """
        result: dict[str, Any] = {"command": command}
        if args is not None:
            result["args"] = args if isinstance(args, str) else list(args)
        if prompt is not None:
            result["prompt"] = [copy.deepcopy(dict(field)) for field in prompt]
        return result

    @staticmethod
    def prompt_field(
        name: str,
        label: str,
        *,
        placeholder: str | None = None,
        default: str | Sequence[str] | None = None,
        required: bool = True,
        choices: Sequence[
            tuple[str, str]
            | tuple[str, str, str | Sequence[str]]
            | tuple[str, str, str | Sequence[str] | None, Sequence[str]]
        ]
        | None = None,
        default_selected_tab: bool = False,
        default_from: str | None = None,
        multiple: bool = False,
        kind: str | None = None,
    ) -> dict[str, Any]:
        """One input field of a ``prompt``; ``required`` is sent only when False.

        ``name`` identifies the field and is never sent to the command. ``choices`` are
        ``(value, label)`` pairs a client shows as a list to pick from; a third element is the
        choice's ``fill``; a fourth is its ``options`` (use ``None`` as the fill to send none), the
        subset of the multi-select's choice values the client lists while it is picked.
        ``default_selected_tab`` asks the client to preselect the choice whose
        value is the shown tab's id. ``default_from`` names an earlier field with ``choices``: the
        client starts this field on the chosen choice's ``fill``, else its label.

        ``multiple`` makes a field with ``choices`` a multi-select: it must be the last field, and
        the client appends the ticked values as separate args. Its ``default`` is a list of choice
        values; or ``default_from`` names an earlier field whose choices carry list ``fill``s;
        with neither, ``default`` is ``[]`` (nothing ticked). A client without multi-select
        support skips the whole link or menu item, so send these to supporting clients only.

        ``kind="colour"`` (#1102) makes the field a colour picker: its value is one ``@`` colour
        code (``@r``, ``@x123``); it needs ``default`` or ``default_from`` and is refused with
        ``choices``, ``multiple`` or ``required=False``. A client without it shows a text box.

        Raises:
            ViewError: ``default_selected_tab`` is True without ``choices``, ``default_from``
                is given with ``default``, or with ``choices`` but not ``multiple``, ``multiple``
                is True without ``choices`` or with ``default_selected_tab``, or ``default`` is a
                list without ``multiple`` (or text with it).

        """
        result: dict[str, Any] = {"name": name, "label": label}
        if placeholder is not None:
            result["placeholder"] = placeholder
        if default is not None:
            if multiple == isinstance(default, str):
                raise _fail(
                    "prompt_field.default",
                    "must be a list with multiple" if multiple else "must be text without multiple",
                )
            result["default"] = default if isinstance(default, str) else list(default)
        if multiple:
            if choices is None:
                raise _fail("prompt_field.multiple", "needs choices")
            if default_selected_tab:
                raise _fail("prompt_field.multiple", "cannot be used with default_selected_tab")
            result["multiple"] = True
            if default is None and default_from is None:
                result["default"] = []
        if not required:
            result["required"] = False
        if choices is not None:
            result["choices"] = []
            for choice in choices:
                entry: dict[str, Any] = {"value": choice[0], "label": choice[1]}
                if len(choice) >= 3 and choice[2] is not None:
                    fill = choice[2]
                    entry["fill"] = fill if isinstance(fill, str) else list(fill)
                if len(choice) == 4:
                    options = choice[3]
                    if isinstance(options, str):
                        raise _fail("prompt_field.choices", "options must be a list, not text")
                    entry["options"] = list(options)
                result["choices"].append(entry)
        if default_selected_tab:
            if choices is None:
                raise _fail("prompt_field.default_selected_tab", "needs choices")
            result["default_selected_tab"] = True
        if kind is not None:
            result["kind"] = kind
        if default_from is not None:
            if default is not None:
                raise _fail("prompt_field.default_from", "cannot be used with default")
            if choices is not None and not multiple:
                raise _fail("prompt_field.default_from", "cannot be used with choices")
            result["default_from"] = default_from
        return result

    @staticmethod
    def menu_item(
        label: str,
        command: str | None = None,
        args: str | Sequence[str] | None = None,
        checked: bool | None = None,
        *,
        items: Sequence[Mapping[str, Any]] | None = None,
        prompt: Sequence[Mapping[str, Any]] | None = None,
        window_action: str | None = None,
        window_value: bool | int | str | None = None,
    ) -> dict[str, Any]:
        """A window menu item; ``command`` and ``args`` are those of a ``link``.

        With ``items`` (menu items made by this method) the entry is a submenu: it holds only the
        label and a copy of those items, one level deep.

        Without ``command`` the item is display-only: a click runs nothing. ``args`` and ``prompt``
        need a ``command``; ``prompt`` is that of a ``link``. ``checked`` shows the item as a
        toggle; it is sent only when not None.

        With ``window_action`` (and ``window_value`` where the action takes one, see
        ``window_action_problem``) the client acts on the plugin's own window and nothing goes to
        the proxy; it cannot go with ``command``, ``args``, ``prompt``, ``checked`` or ``items``.

        Raises:
            ViewError: ``args`` or ``prompt`` is given without ``command``, ``items`` goes
                with ``command``, ``args``, ``checked``, ``prompt`` or a window action, a window
                action goes with ``command``, ``args``, ``checked`` or ``prompt``, or the window
                action or its value is not allowed.

        """
        if items is not None:
            if any(
                value is not None
                for value in (command, args, checked, prompt, window_action, window_value)
            ):
                raise _fail(
                    "menu_item.items",
                    "cannot go with command, args, checked, prompt or window_action",
                )
            return {"label": label, "items": [copy.deepcopy(dict(item)) for item in items]}
        if window_action is not None or window_value is not None:
            if window_action is None:
                raise _fail("menu_item.window_value", "needs window_action")
            for name, given in (
                ("command", command),
                ("args", args),
                ("prompt", prompt),
                ("checked", checked),
            ):
                if given is not None:
                    raise _fail(f"menu_item.{name}", "cannot go with window_action")
            problem = window_action_problem(window_action, window_value)
            if problem is not None:
                raise _fail("menu_item.window_action", problem)
            action_item: dict[str, Any] = {"label": label, "window_action": window_action}
            if window_value is not None:
                action_item["window_value"] = window_value
            return action_item
        if command is None:
            if args is not None:
                raise _fail("menu_item.args", "needs command")
            if prompt is not None:
                raise _fail("menu_item.prompt", "needs command")
            result: dict[str, Any] = {"label": label}
        else:
            result = {"label": label, **ViewBuilder.link(command, args, prompt)}
        if checked is not None:
            result["checked"] = checked
        return result

    def spans(
        self,
        text: str,
        *,
        bold: bool | None = None,
        italic: bool = False,
        underline: bool = False,
        link: Mapping[str, Any] | None = None,
        copy: str | None = None,  # reason: the format's key
        tooltip: str | None = None,
    ) -> list[dict[str, Any]]:
        """The spans of one line of text; the style flags, link, copy and tooltip go on every span.

        Raises:
            ViewError: Both ``link`` and ``copy`` are given.

        """
        if link is not None and copy is not None:
            raise _fail("spans.copy", "not allowed with link")
        found: list[dict[str, Any]] = []
        for source in self._to_spans(text):
            span = dict(source)
            if bold is not None:
                span["bold"] = bold
            if italic:
                span["italic"] = True
            if underline:
                span["underline"] = True
            if link is not None:
                span["link"] = self.link(link["command"], link.get("args"), link.get("prompt"))
            if copy is not None:
                span["copy"] = copy
            if tooltip is not None:
                _Walk.tooltip_text(tooltip, "spans.tooltip")
                span["tooltip"] = tooltip
            found.append(span)
        return found

    def countdown(
        self,
        end: float,
        text: str = "",
        *,
        format: str | None = None,  # reason: the format's key
        bold: bool | None = None,
        italic: bool = False,
        underline: bool = False,
        link: Mapping[str, Any] | None = None,
        copy: str | None = None,  # reason: the format's key
        tooltip: str | None = None,
    ) -> dict[str, Any]:
        """One span that shows the time left until ``end`` (epoch seconds); ``text`` shows after.

        ``text`` is converted like any other and must give one span, which carries ``countdown``
        and ``format``.
        """
        found = self.spans(
            text,
            bold=bold,
            italic=italic,
            underline=underline,
            link=link,
            copy=copy,
            tooltip=tooltip,
        )
        if len(found) != 1:
            raise ViewError(f"countdown text must give one span, got {len(found)}")
        found[0]["countdown"] = end
        if format is not None:
            found[0]["format"] = format
        return found[0]

    def _cell(self, cell: str | Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        if isinstance(cell, str):
            return self.spans(cell)
        return [copy.deepcopy(dict(span)) for span in cell]

    def line(
        self,
        text: str,
        align: str | None = None,
        *,
        bold: bool | None = None,
        italic: bool = False,
        underline: bool = False,
        link: Mapping[str, Any] | None = None,
        copy: str | None = None,  # reason: the format's key
        tooltip: str | None = None,
    ) -> dict[str, Any]:
        """One line: ``text`` must hold no newline."""
        result: dict[str, Any] = {
            "spans": self.spans(
                text,
                bold=bold,
                italic=italic,
                underline=underline,
                link=link,
                copy=copy,
                tooltip=tooltip,
            )
        }
        if align is not None:
            result["align"] = align
        return result

    def text(
        self,
        *lines: str,
        align: str | None = None,
        bold: bool | None = None,
        italic: bool = False,
        underline: bool = False,
        link: Mapping[str, Any] | None = None,
        copy: str | None = None,  # reason: the format's key
        tooltip: str | None = None,
    ) -> dict[str, Any]:
        """A text node; each argument is split at newlines into lines."""
        built = [
            self.line(
                part,
                align,
                bold=bold,
                italic=italic,
                underline=underline,
                link=link,
                copy=copy,
                tooltip=tooltip,
            )
            for text in lines
            for part in (text.splitlines() or [""])
        ]
        return {"type": "text", "lines": built}

    def column(
        self,
        id: str,  # reason: the format's key
        header: str | Sequence[Mapping[str, Any]],
        align: str | None = None,
        width: int | None = None,
    ) -> dict[str, Any]:
        """A table column."""
        result: dict[str, Any] = {"id": id, "header": self._cell(header)}
        if align is not None:
            result["align"] = align
        if width is not None:
            result["width"] = width
        return result

    def row(self, *cells: str | Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        """A table row: one cell per column, each text with ``@`` codes or a list of spans."""
        return {"type": "row", "cells": [self._cell(cell) for cell in cells]}

    def table(
        self,
        columns: Sequence[Mapping[str, Any]],
        rows: Sequence[Mapping[str, Any]],
        header: Mapping[str, Any] | None = None,
        footer: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """A table node.

        Raises:
            ViewError: A row, the header or the footer does not have one cell per column.

        """
        checks = [(f"rows[{i}]", row) for i, row in enumerate(rows)]
        if header is not None:
            checks.append(("header", header))
        if footer is not None:
            checks.append(("footer", footer))
        for where, row in checks:
            if len(row["cells"]) != len(columns):
                raise _fail(
                    f"{where}.cells", f"{len(row['cells'])} cells for {len(columns)} columns"
                )
        result: dict[str, Any] = {
            "type": "table",
            "columns": [copy.deepcopy(dict(column)) for column in columns],
            "rows": [copy.deepcopy(dict(row)) for row in rows],
        }
        if header is not None:
            result["header"] = copy.deepcopy(dict(header))
        if footer is not None:
            result["footer"] = copy.deepcopy(dict(footer))
        return result

    @staticmethod
    def tab(
        id: str,  # reason: the format's key
        label: str | Sequence[Mapping[str, Any]],
        *body: Mapping[str, Any],
    ) -> dict[str, Any]:
        """One tab of a tabs node.

        ``label`` is plain text, or a list of spans (``spans`` results) to colour it.
        """
        return {
            "type": "tab",
            "id": id,
            "label": label if isinstance(label, str) else [copy.deepcopy(dict(s)) for s in label],
            "body": [copy.deepcopy(dict(node)) for node in body],
        }

    def details(
        self,
        summary: str | Mapping[str, Any],
        *body: Mapping[str, Any],
        open: bool = False,  # reason: the format's key
    ) -> dict[str, Any]:
        """A collapsible section: ``summary`` is always shown, ``body`` when it is expanded.

        ``summary`` is text with ``@`` codes or a ``line`` result. ``open`` sets the initial
        state and is sent only when true.
        """
        result: dict[str, Any] = {
            "type": "details",
            "summary": self._line_of(summary),
            "body": [copy.deepcopy(dict(node)) for node in body],
        }
        if open:
            result["open"] = True
        return result

    @staticmethod
    def tabs(*tabs: Mapping[str, Any], selected: str | None = None) -> dict[str, Any]:
        """A tabs node; ``selected`` is the id of the tab a client should show.

        A client applies it when its value changes. It must name one of ``tabs``, which
        ``view`` checks.
        """
        result: dict[str, Any] = {
            "type": "tabs",
            "tabs": [copy.deepcopy(dict(tab)) for tab in tabs],
        }
        if selected is not None:
            result["selected"] = selected
        return result

    def view(
        self,
        *body: Mapping[str, Any],
        title: str | None = None,
        header: Sequence[str | Mapping[str, Any]] | None = None,
        footer: Sequence[str | Mapping[str, Any]] | None = None,
        center: bool = False,
        menu: Sequence[Mapping[str, Any]] | None = None,
        badge: str | None = None,
        header_rows: int | None = None,
        follow_end: bool = False,
    ) -> dict[str, Any]:
        """The root of a view; ``header`` and ``footer`` are lines (text, or ``line`` results).

        ``center`` asks a client to centre the body as one block; it is sent only when set.
        ``follow_end`` asks a client to keep the bottom of the body in view when the view updates
        and the reader was at the bottom; it is sent only when set.
        ``menu`` is a list of ``menu_item`` results the client adds to the window's menu; an
        empty list is sent too, to clear earlier items. ``badge`` is text with ``@`` codes shown in
        the title bar; only colour and bold are kept, and None or empty sends no field.
        ``header_rows`` (1 or more, needs ``header``) asks a client for a header area exactly that
        many text rows tall: shown even when the header is empty, wrapped inside it, cut beyond it.

        Raises:
            ViewError: The result is not a valid view.

        """
        result: dict[str, Any] = {
            "v": VIEW_VERSION,
            "type": "view",
            "body": [copy.deepcopy(dict(node)) for node in body],
        }
        if title is not None:
            result["title"] = title
        if header is not None:
            result["header"] = [self._line_of(item) for item in header]
        if footer is not None:
            result["footer"] = [self._line_of(item) for item in footer]
        if badge:
            result["badge"] = [
                {key: span[key] for key in _SPAN_REQUIRED} for span in self._to_spans(badge)
            ]
        if center:
            result["center"] = center
        if follow_end:
            result["follow_end"] = follow_end
        if header_rows is not None:
            result["header_rows"] = header_rows
        if menu is not None:
            result["menu"] = [copy.deepcopy(dict(item)) for item in menu]
        validate_view(result)
        return result

    def _line_of(self, item: str | Mapping[str, Any]) -> dict[str, Any]:
        return self.line(item) if isinstance(item, str) else copy.deepcopy(dict(item))
