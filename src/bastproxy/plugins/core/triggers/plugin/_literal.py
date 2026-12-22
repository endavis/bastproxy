# Project: bastproxy
# Filename: plugins/core/triggers/plugin/_literal.py
#
# File Description: find the text every match of a trigger pattern must contain
#
# By: Bast
"""Derive a literal prefilter for a trigger pattern (#1137).

A match with ``timeout=`` costs far more than the match itself. ``required_literal`` walks a
pattern at its top level and returns the longest run of characters that every match must
contain, so the triggers plugin can skip the regex for a line that lacks it. The caller
still matches every other line with the timeout, so the guarantee that a slow pattern cannot
hold the loop is unchanged.

The walk is conservative: it returns ``None`` whenever it is not certain, and a wrong
``None`` costs only the speed-up. A wrong string would drop a real match, so every rule here
errs towards ``None``.
"""

# Standard Library
import string
from typing import Any

# 3rd Party
import regex as re

# A literal shorter than this saves too little to be worth a second check
MIN_LITERAL_LENGTH = 2

# Flags a ``str`` pattern gets by default; any other flag can change what a literal matches
_DEFAULT_FLAGS = int(re.UNICODE) | int(re.V0)

# Characters with a meaning at the top level of a pattern
_SPECIAL = frozenset(".^$*+?{}[]\\|()")

# Escapes that stand for one character class or a zero-width position, so they match no
# fixed text and end a run. Every other escape but an escaped punctuation mark gives up.
_CLASS_ESCAPES = frozenset("dDwWsSbBAZ")

# What follows an opening ``(?`` and is a flag or a construct this walk does not model.
# A letter other than ``P`` (named group) is an inline flag or ``(?R)``; ``-`` clears flags.
_FLAG_AFTER_PAREN = re.compile(r"\(\?[A-OQ-Za-z-]")

_INTERVAL = re.compile(r"\{(\d*)(?:,(\d*))?\}")


def _skip_class(pattern: str, start: int) -> int | None:
    """Return the index after the ``[...]`` that opens at ``start``, or None.

    A nested ``[`` (POSIX class, V1 set) gives up.
    """
    index = start + 1
    if index < len(pattern) and pattern[index] == "^":
        index += 1
    if index < len(pattern) and pattern[index] == "]":
        index += 1
    while index < len(pattern):
        char = pattern[index]
        if char == "\\":
            index += 2
        elif char == "[":
            return None
        elif char == "]":
            return index + 1
        else:
            index += 1
    return None


def _skip_group(pattern: str, start: int) -> int | None:
    """Return the index after the group that opens at ``start``, or None if unbalanced."""
    depth = 0
    index = start
    while index < len(pattern):
        char = pattern[index]
        if char == "\\":
            index += 2
            continue
        if char == "[":
            end = _skip_class(pattern, index)
            if end is None:
                return None
            index = end
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return None


def _quantifier(pattern: str, index: int) -> tuple[int, int, int] | None:
    """Read an optional quantifier at ``index``.

    Returns ``(minimum, end, length)``: the fewest repeats it allows, the index after it
    (and after a lazy or possessive ``?``/``+``), and ``end - index``. ``(1, index, 0)``
    means no quantifier. None means a ``{`` that is not a plain count, such as a fuzzy
    ``{e<=1}``, which gives up.
    """
    if index >= len(pattern):
        return (1, index, 0)
    char = pattern[index]
    if char == "{":
        found = _INTERVAL.match(pattern, index)
        if found is None or (not found.group(1) and not found.group(2)):
            return None
        minimum = int(found.group(1)) if found.group(1) else 0
        end = found.end()
    elif char in "?*":
        minimum = 0
        end = index + 1
    elif char == "+":
        minimum = 1
        end = index + 1
    else:
        return (1, index, 0)
    if end < len(pattern) and pattern[end] in "?+":
        end += 1
    return (minimum, end, end - index)


def required_literal(pattern: str, flags: int = _DEFAULT_FLAGS) -> str | None:
    """Return the longest text every match of ``pattern`` must contain, or None.

    ``flags`` are the compile flags of the pattern. The text is at least
    ``MIN_LITERAL_LENGTH`` characters, or the result is None. A match that finds it absent
    from the line it is matched against is impossible.
    """
    if flags & ~_DEFAULT_FLAGS:
        return None
    if _FLAG_AFTER_PAREN.search(pattern):
        return None
    runs: list[str] = []
    current: list[str] = []

    def end_run() -> None:
        if current:
            runs.append("".join(current))
            current.clear()

    index = 0
    length = len(pattern)
    while index < length:
        char = pattern[index]
        atom: str | None = None  # the literal character this atom stands for, if any
        if char == "|" or char in ")]}":
            return None
        if char == "(":
            end = _skip_group(pattern, index)
            if end is None:
                return None
            index = end
        elif char == "[":
            end = _skip_class(pattern, index)
            if end is None:
                return None
            index = end
        elif char == "\\":
            if index + 1 >= length:
                return None
            escaped = pattern[index + 1]
            if escaped in string.punctuation:
                atom = escaped
            elif escaped not in _CLASS_ESCAPES:
                return None
            index += 2
        elif char in ".^$":
            index += 1
        elif char in "*+?{":
            return None
        else:
            atom = char
            index += 1
        quant = _quantifier(pattern, index)
        if quant is None:
            return None
        minimum, index, qlength = quant
        if atom is None or minimum == 0:
            end_run()
        elif qlength:
            # "b+" or "b{2,}": the character is there, but what follows is not adjacent to it
            current.append(atom)
            end_run()
        else:
            current.append(atom)
        # a quantifier can only follow an atom, not another quantifier
        if index < length and pattern[index] in "*+?" and qlength:
            return None
    end_run()
    best = max(runs, key=len, default="")
    return best if len(best) >= MIN_LITERAL_LENGTH else None


def literal_for(compiled: Any) -> str | None:
    """Return the required literal of a compiled pattern, or None for anything else.

    Test doubles and other stand-ins without ``pattern`` and ``flags`` give None, so they
    are always matched.
    """
    pattern = getattr(compiled, "pattern", None)
    flags = getattr(compiled, "flags", None)
    if not isinstance(pattern, str) or not isinstance(flags, int):
        return None
    return required_literal(pattern, flags)
