# Project: bastproxy
# Filename: plugins/core/colors/libs/_sgr.py
#
# File Description: SGR parameter semantics for the ansi to colour-code conversion
#
# By: Bast
"""Follow ANSI SGR state across a line and write the ``@`` codes that reproduce it.

The SGR syntax itself lives in ``_tokenizer`` (:func:`split_sgr`). This module only decides what
the parameters mean: it applies them to a small ``(fg, bold, bg)`` state, then writes the minimal
``@`` codes between the last state written and the current one, and only before visible text.
Terminal sequences other than SGR are dropped from the text before ``@`` is escaped.
"""

# Standard Library
import functools

# 3rd Party
# Project
from bastproxy.libs.logger import get_logger
from bastproxy.plugins.core.colors.libs._tokenizer import escape_at, split_sgr, strip_ansi

CANRELOAD = False

logger = get_logger(__name__)

# fg is None (default), ("b", n) basic 0-7, ("B", n) bright 0-7 or ("x", n) xterm 0-255
type Foreground = tuple[str, int] | None
# (fg, bold, bg); bg is None (default) or an xterm number 0-255
type SgrState = tuple[Foreground, bool, int | None]

DEFAULT_STATE: SgrState = (None, False, None)

_LOWER = "krgybmcw"
_UPPER = "DRGYBMCW"
_CUBE = (0, 95, 135, 175, 215, 255)
_MAX_COLOR = 255
# Real SGR sequences carry a handful of parameters; any beyond this many are ignored.
MAX_SGR_PARAMS = 32
# A parameter longer than this (after leading zeros) is no SGR code and is ignored.
_MAX_PARAM_DIGITS = 3
_IGNORED = 9999  # matches no SGR code and is above _MAX_COLOR


def _nearest_level(value: int) -> int:
    """Return the index of the 6x6x6 cube level nearest to ``value``."""
    return min(range(len(_CUBE)), key=lambda i: abs(_CUBE[i] - value))


@functools.lru_cache(maxsize=256)
def rgb_to_xterm(red: int, green: int, blue: int) -> int:
    """Return the nearest xterm colour in 16-255 (0-15 are excluded, terminals redefine them)."""
    indexes = (_nearest_level(red), _nearest_level(green), _nearest_level(blue))
    cube = tuple(_CUBE[i] for i in indexes)
    cube_distance = sum((a - b) ** 2 for a, b in zip((red, green, blue), cube, strict=True))
    grey_index = max(0, min(23, round(((red + green + blue) / 3 - 8) / 10)))
    grey = 8 + 10 * grey_index
    grey_distance = sum((a - grey) ** 2 for a in (red, green, blue))
    if cube_distance <= grey_distance:
        return 16 + 36 * indexes[0] + 6 * indexes[1] + indexes[2]
    return 232 + grey_index


def _param_value(part: str) -> int:
    """Return one SGR parameter as an int: empty is 0, an overlong one is ignored."""
    if not part:
        return 0
    digits = part.lstrip("0")
    if len(digits) > _MAX_PARAM_DIGITS:
        return _IGNORED
    return int(digits or "0")


@functools.lru_cache(maxsize=1024)
def apply_sgr(state: SgrState, params: str) -> SgrState:
    """Apply one SGR parameter string to ``state`` and return the new state.

    Parameters with no ``@`` code (underline, reverse, ...) are ignored, as are parameters
    longer than three digits and any after the first ``MAX_SGR_PARAMS``. A malformed 38/48
    stops the parse of this sequence and keeps what came before.
    """
    fg, bold, bg = state
    parts = params.split(";", MAX_SGR_PARAMS)[:MAX_SGR_PARAMS]
    values = [_param_value(part) for part in parts]
    index = 0
    while index < len(values):
        number = values[index]
        index += 1
        if number == 0:
            fg, bold, bg = DEFAULT_STATE
        elif number == 1:
            bold = True
        elif number == 22:
            bold = False
        elif 30 <= number <= 37:
            fg = ("b", number - 30)
        elif 90 <= number <= 97:
            fg = ("B", number - 90)
        elif number == 39:
            fg = None
        elif 40 <= number <= 47:
            bg = number - 40
        elif 100 <= number <= 107:
            bg = number - 100 + 8
        elif number == 49:
            bg = None
        elif number in (38, 48):
            color: int | None = None
            remaining = len(values) - index
            mode = values[index] if remaining else None
            if mode == 5 and remaining >= 2 and values[index + 1] <= _MAX_COLOR:
                color = values[index + 1]
                index += 2
            elif (
                mode == 2
                and remaining >= 4
                and max(values[index + 1], values[index + 2], values[index + 3]) <= _MAX_COLOR
            ):
                color = rgb_to_xterm(values[index + 1], values[index + 2], values[index + 3])
                index += 4
            if color is None:
                logger.debug("ignoring malformed ansi colour sequence %r", params)
                break
            if number == 38:
                fg = ("x", color)
            else:
                bg = color
    return (fg, bold, bg)


def fg_code(state: SgrState) -> str:
    """Return the foreground colour letter (or ``x`` and three digits) of ``state``, or ``""``.

    The number always has three digits so a digit of the text after the code is not read into it.
    """
    fg, bold, _ = state
    if fg is None:
        return "W" if bold else ""
    kind, value = fg
    if kind == "x":
        return f"x{value:03d}"
    if kind == "B" or bold:
        return _UPPER[value]
    return _LOWER[value]


@functools.lru_cache(maxsize=1024)
def diff_codes(emitted: SgrState, target: SgrState) -> str:
    """Return the ``@`` codes that take the written state ``emitted`` to ``target``."""
    if emitted == target:
        return ""
    out: list[str] = []
    current_fg = fg_code(emitted)
    current_bg = emitted[2]
    if (
        (target[0] is None and emitted[0] is not None)
        or (target[2] is None and current_bg is not None)
        or (target[0] is None and emitted[1] and not target[1])
    ):
        out.append("@w")
        current_fg = ""
        current_bg = None
    wanted_fg = fg_code(target)
    if wanted_fg != current_fg:
        out.append(f"@{wanted_fg}")
    if target[2] != current_bg:
        out.append(f"@z{target[2]:03d}")
    return "".join(out)


def sgr_to_colorcode(text: str) -> str:
    """Convert the SGR sequences in ``text`` to ``@`` codes, writing codes only before text.

    Other terminal sequences (cursor movement, clearing, OSC 8) are removed from the text first.
    A literal ``@`` in the remaining text is written as ``@@`` so it is not read as part of a code.
    """
    has_at = "@" in text
    if "\x1b" not in text:
        return escape_at(text) if has_at else text
    parts = split_sgr(text)
    if text.count("\x1b") > len(parts) // 2:
        parts[::2] = [strip_ansi(part) for part in parts[::2]]
        has_at = any("@" in part for part in parts[::2])
    if len(parts) == 1:
        return escape_at(parts[0]) if has_at else parts[0]
    out = [escape_at(parts[0]) if has_at else parts[0]] if parts[0] else []
    emitted = target = DEFAULT_STATE
    for index in range(1, len(parts), 2):
        target = apply_sgr(target, parts[index])
        segment = parts[index + 1]
        if segment:
            if target != emitted:
                out.append(diff_codes(emitted, target))
                emitted = target
            out.append(escape_at(segment) if has_at else segment)
    return "".join(out)
