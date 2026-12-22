# Project: bastproxy
# Filename: plugins/core/settings/libs/_secretargs.py
#
# File Description: find the value in the arguments of a set command
#
# By: Bast
"""Find where the value starts in the arguments of ``set`` and ``pset`` (#1115)."""

# Standard Library
from collections.abc import Callable

_OPTION_WITH_VALUE = ("-p", "--plugin")


def _tokens(text: str) -> list[tuple[int, str]]:
    """Split ``text`` on whitespace, honouring quotes, into (start offset, unquoted word).

    An unbalanced quote runs to the end of the text, so the offsets stay valid for any input.
    """
    out: list[tuple[int, str]] = []
    index = 0
    length = len(text)
    while index < length:
        if text[index].isspace():
            index += 1
            continue
        start = index
        chars: list[str] = []
        quote = ""
        while index < length:
            char = text[index]
            if quote:
                if char == quote:
                    quote = ""
                elif (
                    char == "\\"
                    and quote == '"'
                    and index + 1 < length
                    and text[index + 1] in '"\\'
                ):
                    index += 1
                    chars.append(text[index])
                else:
                    chars.append(char)
            elif char.isspace():
                break
            elif char in "'\"":
                quote = char
            elif char == "\\" and index + 1 < length:
                index += 1
                chars.append(text[index])
            else:
                chars.append(char)
            index += 1
        out.append((start, "".join(chars)))
    return out


def _is_known_option(word: str) -> bool:
    """Return True for an option of ``set`` or ``pset`` that is not the setting value."""
    return (
        word in ("--default", *_OPTION_WITH_VALUE)
        or word.startswith("--plugin=")
        or (word.startswith("-p") and not word.startswith("--"))
    )


def secret_value_offset(arg_string: str, is_secret_name: Callable[[str], bool]) -> int | None:
    """Return where the value starts in the arguments of ``set``/``pset``, or None.

    The arguments are a setting name, an optional value, and the options ``--default``,
    ``-p``/``--plugin`` (in any position) and ``--``. The offset is returned only when
    there is a value and ``is_secret_name(name)`` is true. A word after the name that is not
    a known option counts as the value, even when it starts with ``-``.
    """
    words = _tokens(arg_string)
    name: str | None = None
    after_separator = False
    index = 0
    while index < len(words):
        start, word = words[index]
        if not after_separator and word == "--":
            after_separator = True
            index += 1
            continue
        if not after_separator and _is_known_option(word):
            index += 2 if word in _OPTION_WITH_VALUE else 1
            continue
        if name is None:
            if not after_separator and word.startswith("-") and word != "-":
                index += 1  # an option this command does not know: not the name
                continue
            name = word
            index += 1
            continue
        return start if is_secret_name(name) else None
    return None
