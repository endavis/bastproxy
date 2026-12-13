# Project: bastproxy
# Filename: libs/outputlink.py
#
# File Description: links in a line of proxy output that a web client can click
#
# By: Bast
"""Links in a line of proxy output that a web client can click (#960).

A plugin builds a line with ``link_line``. It returns a ``LinkedText``: a ``str`` with the line's
text, plus ``links``, the anchors of the links in it. The links travel beside the text, never in
it, so a Telnet client, a log and the MUD see the same text as for any line. Only the web socket
renderer and the MXP renderer (#961, which turns them into ``<send>`` elements) read the anchors,
and only for a line the proxy made.

A Python object cannot be forged from bytes: what the MUD sends is decoded to a plain ``str``,
so it can never be a ``LinkedText``. That is why the carrier is not colour-code or ANSI markup,
which MUD text could imitate.

An anchor holds the raw text of its link and the raw text after it (its tail), so ``place_links``
finds the link counted from the end of the rendered line, whatever a preamble or an indent added
in front. If the rendered text is not at that spot, the link is dropped and the text stays.

``+`` with a ``str`` keeps the anchors (``"  " + line``, ``line + "!"``). Every other ``str``
operation (f-strings, ``join``, slicing, ``format``) returns a plain ``str`` and drops the links.

This module knows nothing about colour codes: ``place_links`` and ``apply_links`` take a function
that gives the visible text of a raw string.
"""

# Standard Library
import copy
import dataclasses
import itertools
import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from bastproxy.libs.commandprefix import starts_with_command_prefix
from bastproxy.libs.webview import MAX_LINK_HINT, validate_link


def _check_text(text: str, what: str) -> None:
    """Refuse text with a line break: a link sits inside one line."""
    if "\r" in text or "\n" in text:
        msg = f"{what} must not contain a line break"
        raise ValueError(msg)


def _link_data(
    command: str, args: object, prompt: Sequence[Mapping[str, Any]] | None = None
) -> dict[str, Any]:
    """The ``command``, ``args`` and ``prompt`` of a link as the plain data a socket carries."""
    result: dict[str, Any] = {"command": command}
    if args is not None:
        result["args"] = list(args) if isinstance(args, tuple) else args
    if prompt is not None:
        result["prompt"] = [copy.deepcopy(dict(entry)) for entry in prompt]
    return result


def _prompt_tuple(prompt: Sequence[Mapping[str, Any]] | None) -> tuple[dict[str, Any], ...] | None:
    """The prompt fields as a tuple of dict copies, or None."""
    if prompt is None:
        return None
    return tuple(copy.deepcopy(dict(entry)) for entry in prompt)


def command_line(prefix: str, command: str, args: str | Sequence[str] | None) -> str:
    """The line a client types to run a link: ``<prefix>.<command> <args>``.

    ``command`` may be bare (``x.goto``), start with the prefix (``#bp.x.goto``) or start with
    ``plugins.``; each gives ``<prefix>.<name>``. Text args are appended as they are, list
    args are quoted with ``shlex.join`` as a socket call does.
    """
    name = command.strip()
    if starts_with_command_prefix(name, prefix + "."):
        name = name[len(prefix) + 1 :]
    elif name.startswith("plugins."):
        name = name[len("plugins.") :]
    line = f"{prefix}.{name}"
    if isinstance(args, str):
        return f"{line} {args}" if args else line
    if args:
        return f"{line} {shlex.join(args)}"
    return line


def link_hint(prefix: str, command: str, args: str | Sequence[str] | None) -> str | None:
    """The ``hint`` a web client shows for a link: its command line, or None.

    None when the line is empty, has a line break or is longer than ``MAX_LINK_HINT``.
    """
    line = command_line(prefix, command, args)
    if not line or "\r" in line or "\n" in line or len(line) > MAX_LINK_HINT:
        return None
    return line


@dataclass(frozen=True)
class OutputLink:
    """A piece of text that runs a command when a web client user clicks it.

    ``command``, ``args`` and ``prompt`` follow the rules and limits of a link in a view span.
    Never build ``command`` from text the MUD sent; ``args`` are values and are never run as a
    command. ``prompt`` (``ViewBuilder.prompt_field`` results) makes a web client ask for input
    and append the typed values to ``args``. A field's ``default_selected_tab`` is refused here:
    an output line has no shown tab. ``fill`` and ``default_from`` are allowed: they use only data
    inside the same prompt.

    Raises:
        ValueError: The text is empty or has a line break, or the command or args are not valid
            (``ViewError`` is a ``ValueError``).

    """

    text: str
    command: str
    args: str | tuple[str, ...] | list[str] | None = None
    prompt: Sequence[Mapping[str, Any]] | None = field(default=None, hash=False)

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text:
            msg = "link text must be non-empty text"
            raise ValueError(msg)
        _check_text(self.text, "link text")
        if isinstance(self.args, list):
            object.__setattr__(self, "args", tuple(self.args))
        if self.prompt is not None and not isinstance(self.prompt, (list, tuple)):
            msg = "link prompt must be a list of fields"
            raise ValueError(msg)
        object.__setattr__(self, "prompt", _prompt_tuple(self.prompt))
        validate_link(self.link())

    def link(self) -> dict[str, Any]:
        """The link as plain data: ``command`` and, when set, ``args`` and ``prompt``."""
        return _link_data(self.command, self.args, self.prompt)


@dataclass(frozen=True)
class LinkAnchor:
    """A link in a line: its raw text, the raw text after it, and the command it runs."""

    text: str
    tail: str
    command: str
    args: str | tuple[str, ...] | None = None
    prompt: tuple[dict[str, Any], ...] | None = field(default=None, hash=False)

    def link(self) -> dict[str, Any]:
        """The link as plain data: ``command`` and, when set, ``args`` and ``prompt``."""
        return _link_data(self.command, self.args, self.prompt)

    def command_line(self, prefix: str) -> str:
        """The line a client types to run this link: ``<prefix>.<command> <args>``."""
        return command_line(prefix, self.command, self.args)


class LinkedText(str):
    """A ``str`` that also holds the ``links`` in it. See the module docstring for the rules."""

    links: tuple[LinkAnchor, ...]

    def __new__(cls, value: str = "", links: Sequence[LinkAnchor] = ()) -> "LinkedText":
        """Make the text with its link anchors."""
        obj = super().__new__(cls, value)
        obj.links = tuple(links)
        return obj

    def __radd__(self, other: object) -> "LinkedText":
        """``"text" + linked``: the text goes in front, so the anchors stay as they are."""
        if isinstance(other, str):
            return LinkedText(str.__add__(other, str(self)), self.links)
        return NotImplemented

    def __add__(self, other: object) -> "LinkedText":
        """``linked + "text"``: the text goes after, so it joins the tail of each anchor."""
        if not isinstance(other, str):
            return NotImplemented
        tail = str(other)
        links = [dataclasses.replace(a, tail=a.tail + tail) for a in self.links]
        if isinstance(other, LinkedText):
            links.extend(other.links)
        return LinkedText(str(self) + tail, links)


def link_line(*parts: str | OutputLink) -> LinkedText:
    """Build one line of output from text and links.

    Raises:
        ValueError: A text part has a line break, or a part is neither text nor an ``OutputLink``.

    """
    raw: list[str] = []
    items: Sequence[object] = parts
    for part in items:
        if isinstance(part, OutputLink):
            raw.append(part.text)
        elif isinstance(part, str):
            _check_text(part, "line text")
            raw.append(part)
        else:
            msg = f"a line part must be text or an OutputLink, not {type(part).__name__}"
            raise ValueError(msg)
    anchors = [
        LinkAnchor(
            part.text,
            "".join(raw[index + 1 :]),
            part.command,
            tuple(part.args) if isinstance(part.args, list) else part.args,
            _prompt_tuple(part.prompt),
        )
        for index, part in enumerate(parts)
        if isinstance(part, OutputLink)
    ]
    return LinkedText("".join(raw), anchors)


def place_links(
    full: str,
    anchors: Sequence[LinkAnchor],
    visible: Callable[[str], str],
) -> list[tuple[int, int, LinkAnchor]]:
    """Find where each anchor's link text sits in ``full``, the visible text of the line.

    ``visible`` gives the text a client sees for a raw string. An anchor is placed counted from
    the end of ``full``; it is skipped when the text at that spot is not its link text, or when
    it overlaps one already placed. Returns ``(start, end, anchor)`` sorted by start.
    """
    placed: list[tuple[int, int, LinkAnchor]] = []
    for anchor in anchors:
        shown = visible(anchor.text)
        if not shown:
            continue
        end = len(full) - len(visible(anchor.tail))
        start = end - len(shown)
        if start < 0 or full[start:end] != shown:
            continue
        if any(start < p_end and p_start < end for p_start, p_end, _ in placed):
            continue
        placed.append((start, end, anchor))
    placed.sort(key=lambda item: item[0])
    return placed


def apply_links(
    spans: list[dict[str, Any]],
    anchors: Sequence[LinkAnchor],
    visible: Callable[[str], str],
    prefix: str | None = None,
) -> list[dict[str, Any]]:
    """Return new spans where each anchor's link text carries its ``link``.

    With a ``prefix`` each link also carries a ``hint``, its command line (see ``link_hint``).

    The anchors are placed with ``place_links`` on the joined span text. The input spans are not
    changed.
    """
    full = "".join(str(span["text"]) for span in spans)
    placed: list[tuple[int, int, dict[str, Any]]] = []
    for start, end, anchor in place_links(full, anchors, visible):
        link = anchor.link()  # a fresh dict, its prompt copied, for each piece below
        hint = None if prefix is None else link_hint(prefix, anchor.command, anchor.args)
        if hint is not None:
            link["hint"] = hint
        placed.append((start, end, link))
    result: list[dict[str, Any]] = []
    offset = 0
    for span in spans:
        text = str(span["text"])
        cuts = {0, len(text)}
        for start, end, _ in placed:
            for point in (start - offset, end - offset):
                if 0 < point < len(text):
                    cuts.add(point)
        ordered = sorted(cuts)
        for low, high in itertools.pairwise(ordered):
            piece = dict(span)
            piece["text"] = text[low:high]
            for start, end, link in placed:
                if start <= offset + low and offset + high <= end:
                    piece["link"] = copy.deepcopy(link)
                    break
            result.append(piece)
        if not text:
            result.append(dict(span))
        offset += len(text)
    return result
