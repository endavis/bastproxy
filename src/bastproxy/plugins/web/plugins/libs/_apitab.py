# Project: bastproxy
# Filename: plugins/web/plugins/libs/_apitab.py
#
# File Description: the API tab of a plugin's window
#
# By: Bast
"""The API tab: the APIs a plugin offers, with their signatures, as text and a table (#1019).

Only names, parameter and return types, defaults that print safely, descriptions and call counts
are sent. Never source, file paths, or the ``repr`` of an object.
"""

# Standard Library
import enum
import inspect
import types
from collections.abc import Callable
from typing import Any

# Project
from bastproxy.libs.webview import ViewBuilder

from ._data import Api

MAX_DEFAULT_TEXT = 40
NO_APIS = "This plugin has no APIs."
NO_SIGNATURE = "signature unavailable"
NOT_GIVEN = "not given"


def default_text(value: object) -> str:
    """A default as text without ``repr`` of an arbitrary object."""
    if value is None or isinstance(value, bool | int | float):
        return repr(value)
    if isinstance(value, str):
        return repr(value[:MAX_DEFAULT_TEXT])
    if isinstance(value, enum.Enum):
        return f"{type(value).__name__}.{value.name}"
    if value == () and isinstance(value, tuple):
        return "()"
    if value == [] and isinstance(value, list):
        return "[]"
    if value == {} and isinstance(value, dict):
        return "{}"
    return f"<{type(value).__name__}>"


def annotation_text(annotation: object) -> str:
    """An annotation as text."""
    if isinstance(annotation, str):
        return annotation
    if annotation is None or annotation is type(None):
        return "None"
    if isinstance(annotation, type):
        return annotation.__qualname__
    if (
        isinstance(annotation, types.GenericAlias | types.UnionType)
        or getattr(annotation, "__module__", None) == "typing"
    ):
        return inspect.formatannotation(annotation)
    return type(annotation).__name__


def _parameter_text(param: inspect.Parameter) -> str:
    text = param.name
    if param.kind is inspect.Parameter.VAR_POSITIONAL:
        text = f"*{text}"
    elif param.kind is inspect.Parameter.VAR_KEYWORD:
        text = f"**{text}"
    if param.annotation is not inspect.Parameter.empty:
        text += f": {annotation_text(param.annotation)}"
    if param.default is not inspect.Parameter.empty:
        sep = " = " if param.annotation is not inspect.Parameter.empty else "="
        text += f"{sep}{default_text(param.default)}"
    return text


def signature_text(func: Callable[..., Any]) -> str:
    """The signature of an API function, built parameter by parameter."""
    try:
        signature = inspect.signature(func)
        parts: list[str] = []
        keyword_only = False
        positional_only = False
        for param in signature.parameters.values():
            if param.kind is inspect.Parameter.KEYWORD_ONLY and not keyword_only:
                keyword_only = True
                if not parts or not parts[-1].startswith("*"):
                    parts.append("*")
            if positional_only and param.kind is not inspect.Parameter.POSITIONAL_ONLY:
                parts.append("/")
                positional_only = False
            positional_only = param.kind is inspect.Parameter.POSITIONAL_ONLY
            parts.append(_parameter_text(param))
        if positional_only:
            parts.append("/")
        text = f"({', '.join(parts)})"
        if signature.return_annotation is not inspect.Signature.empty:
            text += f" -> {annotation_text(signature.return_annotation)}"
    except Exception:  # reason: any callable can fail to give a signature
        return NO_SIGNATURE
    return text


def return_text(func: Callable[..., Any]) -> str:
    """The return annotation of an API function as text, or an empty string."""
    try:
        annotation = inspect.signature(func).return_annotation
    except Exception:  # reason: any callable can fail to give a signature
        return ""
    return "" if annotation is inspect.Signature.empty else annotation_text(annotation)


def plugin_apis(api: Api, plugin_id: str) -> list[dict[str, Any]]:
    """The APIs of a plugin sorted by full name: name, count, description lines and signature."""
    entries: list[dict[str, Any]] = []
    for data in api("libs.api:data.list")(plugin_id):
        if data["toplevel"] != plugin_id:
            continue
        item = api("libs.api:data.get")(data["full_api_name"])
        if item is None:
            continue
        entries.append(
            {
                "name": data["full_api_name"],
                "calls": int(item.count),
                "description": [str(line) for line in item.description],
                "signature": signature_text(item.tfunction),
                "returns": return_text(item.tfunction),
            }
        )
    entries.sort(key=lambda e: str(e["name"]))
    return entries


def _split_description(lines: list[str]) -> tuple[str, list[str]]:
    """The first non-empty line and the lines after it, each stripped, empty ones dropped."""
    cleaned = [line.strip() for line in lines if line.strip()]
    return (cleaned[0], cleaned[1:]) if cleaned else ("", [])


def _returns(lines: list[str]) -> str:
    """The text of a ``Returns:`` line in the description, or ``not given``."""
    for line in lines:
        stripped = line.strip()
        if stripped.lower().startswith("returns"):
            return stripped.split(":", 1)[1].strip() if ":" in stripped else stripped
    return NOT_GIVEN


def api_tab_body(api: Api, plugin_id: str) -> list[dict[str, Any]]:
    """The body nodes of the API tab: a table, then one text node with a block per API."""
    builder = ViewBuilder(api("plugins.core.colors:colorcode.to.spans"))
    escape = api("plugins.core.colors:colorcode.escape")
    entries = plugin_apis(api, plugin_id)
    if not entries:
        return [builder.text(NO_APIS)]
    columns = [
        builder.column("name", "name"),
        builder.column("calls", "calls", align="right"),
        builder.column("description", "description"),
    ]
    rows = []
    lines: list[dict[str, Any]] = []
    for entry in entries:
        first, rest = _split_description(entry["description"])
        rows.append(builder.row(escape(entry["name"]), str(entry["calls"]), escape(first)))
        details = [line for line in rest if not line.lower().startswith("returns")]
        if lines:
            lines.append(builder.line(""))
        lines.append(builder.line(escape(entry["name"]), bold=True))
        lines.append(builder.line(f"Signature: {escape(entry['signature'])}"))
        lines.append(builder.line(f"Returns: {escape(entry['returns'] or _returns(rest))}"))
        lines.extend(builder.line(escape(line)) for line in details)
    return [builder.table(columns, rows), {"type": "text", "lines": lines}]
