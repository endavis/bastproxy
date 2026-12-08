# Project: bastproxy
# Filename: libs/conditions.py
#
# File Description: parse and evaluate GMCP conditions, shared by triggers and actions
#
# By: Bast
"""GMCP conditions, shared by the triggers and actions plugins.

A condition is a dotted GMCP path, an operator and an operand. Triggers give them as a
``when`` mapping (``{"Char.Vitals.hp": ">50"}``, see ``parse_conditions``). Actions give
them as text (``Char.Vitals.hp<25% of Char.MaxStats.maxhp``, see ``parse_condition_text``).
A condition is parsed once and evaluated against the decoded GMCP cache through a lookup
callable. The path resolver is ``resolve_gmcp_path`` in ``libs/net/oob.py``, shared with
``gmcp.value.get``.

A path may start with ``state:`` to read a value a plugin published (``libs/state.py``,
ADR-0033) instead of GMCP. A missing or non-numeric value fails every operator. Any other
``:`` is refused in a path.
"""

# Standard Library
import dataclasses
import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

# First Party
from bastproxy.libs.net.oob import MISSING as _MISSING
from bastproxy.libs.net.oob import resolve_gmcp_path as resolve

__all__ = [
    "Condition",
    "check",
    "evaluate",
    "parse_condition_text",
    "parse_conditions",
    "paths",
    "resolve",
    "source_lookup",
]

STATE_PREFIX = "state:"

# Longest first, so ">=" is not read as ">" followed by "=50"
_OPERATORS = (">=", "<=", "!=", "!~", ">", "<", "=", "~")
_LIST_OPERATORS = frozenset({"~", "!~"})
_ORDERING = frozenset({">", ">=", "<", "<="})
_OPERATOR_ALTERNATION = "|".join(map(re.escape, _OPERATORS))
_OPERATOR_CHARS = re.escape("".join(sorted(set("".join(_OPERATORS)))))
_TEXT_RE = re.compile(
    rf"^\s*([^\s{_OPERATOR_CHARS}]+)\s*({_OPERATOR_ALTERNATION})\s*(.*?)\s*$", re.DOTALL
)
_PERCENT_RE = re.compile(r"^(\S+?)\s*%\s*of\s+(\S+)$", re.IGNORECASE)


@dataclasses.dataclass(frozen=True, slots=True)
class Condition:
    """One parsed condition: ``path`` compared to ``operand`` with ``operator``.

    With ``base`` set the operand is a percentage of the value at that path.
    """

    path: str
    operator: str
    operand: str
    number: float | None
    base: str | None = None


def source_lookup(
    gmcp_lookup: Callable[[str], Any], state_lookup: Callable[[str], Any]
) -> Callable[[str], Any]:
    """A lookup that sends ``state:<name>`` keys to ``state_lookup`` and the rest to GMCP."""

    def lookup(key: str) -> Any:
        if key.startswith(STATE_PREFIX):
            return state_lookup(key[len(STATE_PREFIX) :])
        return gmcp_lookup(key)

    return lookup


def _to_number(value: Any) -> float | None:
    """The finite number a value stands for, or None (booleans are not numbers)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _as_text(value: Any) -> str:
    """The text a value is compared as for ``=`` and ``!=``."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _check_path(path: Any) -> None:
    """Raise ValueError unless path is a dotted path, with at most a leading ``state:``."""
    if not isinstance(path, str) or not path:
        raise ValueError(f"when: invalid GMCP path {path!r}")
    body = path.removeprefix(STATE_PREFIX)
    if not body or any(not segment for segment in body.split(".")):
        raise ValueError(f"when: invalid GMCP path {path!r}")
    if ":" in body:
        raise ValueError(f"when: invalid GMCP path {path!r}: ':' is reserved")
    if "~" in path:
        raise ValueError(f"when: invalid GMCP path {path!r}: '~' is an operator")


def _parse_one(path: Any, spec: Any) -> Condition:
    """Parse one path and comparison string, raising ValueError when invalid."""
    if not isinstance(path, str) or not isinstance(spec, str):
        raise ValueError(f"when: path and condition must be strings, got {path!r}: {spec!r}")
    if not path or any(not segment for segment in path.split(".")):
        raise ValueError(f"when: invalid GMCP path {path!r}")
    if "~" in path:
        raise ValueError(f"when: invalid GMCP path {path!r}: '~' is an operator")
    text = spec.strip()
    operator = next((op for op in _OPERATORS if text.startswith(op)), None)
    if operator is None:
        raise ValueError(f"when: {path!r}: condition {spec!r} does not start with an operator")
    operand = text[len(operator) :].strip()
    if not operand:
        raise ValueError(f"when: {path!r}: condition {spec!r} has no operand")
    number = _to_number(operand)
    if operator in _ORDERING and number is None:
        raise ValueError(
            f"when: {path!r}: operator {operator} needs a finite number, got {operand!r}"
        )
    return Condition(path, operator, operand, number)


def parse_conditions(when: Any) -> tuple[Condition, ...]:
    """Parse a ``when`` mapping; ``None`` or an empty mapping gives no conditions."""
    if when is None:
        return ()
    if not isinstance(when, Mapping):
        raise ValueError(
            f"when must be a dict of GMCP path to condition, got {type(when).__name__}"
        )
    return tuple(_parse_one(path, spec) for path, spec in when.items())


def parse_condition_text(text: Any) -> Condition:
    """Parse ``<path><op><operand>``, such as ``room.info.num=32418``.

    The operand may be ``<number>% of <path>``, with an ordering operator only. Raises
    ValueError, with ``when`` in the message, when the text is invalid.
    """
    if not isinstance(text, str):
        raise ValueError(f"when: condition must be text, got {text!r}")
    found = _TEXT_RE.match(text)
    if found is None:
        raise ValueError(f"when: condition {text!r} needs <path><operator><operand>")
    path, operator, operand = found.groups()
    _check_path(path)
    if "%" not in operand:
        return _parse_one(path, operator + operand)
    if operator not in _ORDERING:
        raise ValueError(f"when: {path!r}: a percentage needs an ordering operator, not {operator}")
    percent = _PERCENT_RE.match(operand)
    if percent is None:
        raise ValueError(f"when: {path!r}: percentage {operand!r} must be '<number>% of <path>'")
    number = _to_number(percent.group(1))
    if number is None:
        raise ValueError(f"when: {path!r}: percentage {percent.group(1)!r} is not a finite number")
    base = percent.group(2)
    _check_path(base)
    return Condition(path, operator, percent.group(1), number, base)


def _holds(condition: Condition, value: Any, base_value: Any = _MISSING) -> bool:
    """Whether one resolved value satisfies a condition."""
    operator = condition.operator
    number = _to_number(value)
    if condition.base is not None:
        base = None if base_value is _MISSING else _to_number(base_value)
        if number is None or base is None or base <= 0 or condition.number is None:
            return False
        left, right = number * 100, condition.number * base
        return _compare(operator, left, right)
    if operator in _ORDERING:
        if number is None or condition.number is None:
            return False
        return _compare(operator, number, condition.number)
    if operator in _LIST_OPERATORS:
        return _list_holds(operator, value, condition.operand)
    if number is not None and condition.number is not None:
        equal = number == condition.number
    else:
        equal = _as_text(value) == condition.operand
    return equal if operator == "=" else not equal


def _list_items(value: Any) -> list[str] | None:
    """The items of a comma-separated string, list or tuple; None for any other value."""
    if isinstance(value, str):
        return [item.strip() for item in value.split(",")]
    if isinstance(value, list | tuple):
        return [_as_text(item) for item in value]
    return None


def _list_holds(operator: str, value: Any, operand: str) -> bool:
    """Apply ``~`` (list contains) or ``!~`` (a list that does not contain)."""
    items = _list_items(value)
    if items is None:
        return False
    return (operand in items) == (operator == "~")


def _compare(operator: str, left: float, right: float) -> bool:
    """Apply an ordering operator."""
    if operator == ">":
        return left > right
    if operator == ">=":
        return left >= right
    if operator == "<":
        return left < right
    return left <= right


def _condition_holds(condition: Condition, lookup: Callable[[str], Any]) -> bool:
    """Resolve the values of one condition and test it; a missing value fails."""
    value = resolve(condition.path, lookup)
    if value is _MISSING:
        return False
    base_value = resolve(condition.base, lookup) if condition.base is not None else _MISSING
    return _holds(condition, value, base_value)


def check(conditions: tuple[Condition, ...], lookup: Callable[[str], Any]) -> bool:
    """True when every condition holds; a missing value fails every condition."""
    return all(_condition_holds(condition, lookup) for condition in conditions)


def evaluate(
    conditions: Sequence[Condition], lookup: Callable[[str], Any]
) -> tuple[bool, dict[str, Any]]:
    """Whether every condition holds, plus the values read, keyed by path.

    The values include base paths. A missing value is None.
    """
    values: dict[str, Any] = {}
    for path in paths(conditions):
        value = resolve(path, lookup)
        values[path] = None if value is _MISSING else value
    return check(tuple(conditions), lookup), values


def paths(conditions: Sequence[Condition]) -> list[str]:
    """The paths the conditions read, base paths included, each once, in order."""
    seen: dict[str, None] = {}
    for condition in conditions:
        seen.setdefault(condition.path)
        if condition.base is not None:
            seen.setdefault(condition.base)
    return list(seen)
