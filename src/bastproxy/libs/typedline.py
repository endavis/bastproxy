# Project: bastproxy
# Filename: libs/typedline.py
#
# File Description: the text of a typed line that is written to the network data log
#
# By: Bast
"""Return the text of a typed line to write to the network data log (#1115).

A command can declare that part of its arguments is secret. The commands plugin owns the
command lookup, so it answers where the secret text starts; this module asks it and builds
the logged text. The two input paths (telnet and web) share it, so a line is logged the same
way on both.
"""

# Standard Library
from collections.abc import Callable
from typing import Any

# Project
from bastproxy.libs.commandprefix import starts_with_command_prefix
from bastproxy.libs.logger import TYPED_VALUE_MASK, get_logger, input_placeholder

OFFSET_API = "plugins.core.commands:command.secret.offset.get"
PREFIX_API = "plugins.core.commands:command.prefix.get"

logger = get_logger(__name__)


def typed_line_for_log(api: Callable[[str], Callable[..., Any]], line: str) -> str:
    """Return ``line`` as it is written to the network data log.

    A line with no secret text is returned unchanged. Otherwise the text before the secret
    start is kept and ``TYPED_VALUE_MASK`` follows it. When the commands plugin cannot answer
    for a line that holds the command prefix, only the length of the line is logged.

    Args:
        api: the API object, called as ``api("plugin:name")``
        line: the typed line, with or without its line ending

    """
    text = line.rstrip("\r\n")
    try:
        prefix = api(PREFIX_API)()
        if not isinstance(prefix, str) or not prefix:
            return line
        # a cheap test first: a line without the prefix anywhere holds no command
        if prefix.casefold() not in text.casefold() and not starts_with_command_prefix(
            text, prefix
        ):
            return line
        offset = api(OFFSET_API)(text)
        if offset is not None and (
            isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= len(text)
        ):
            raise ValueError("invalid offset")
    except Exception as exc:
        logger.error("could not check a typed line for secret text: %s", type(exc).__name__)
        return input_placeholder(text, "input not checked")
    if offset is None:
        return line
    return f"{text[:offset]}{TYPED_VALUE_MASK}"
