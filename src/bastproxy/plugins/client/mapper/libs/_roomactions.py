# Project: bastproxy
# Filename: plugins/client/mapper/libs/_roomactions.py
#
# File Description: the room actions a game adapter registers for the web map
#
# By: Bast
"""The room actions of the mapper (ADR-0021, #1208).

A game adapter registers a named action on a room, for example changing the level lock of an
exit. A web client lists the actions, reads the values they have now and runs one with values
the client typed. This module holds the registry and the checks on those values. It imports
nothing from bastproxy, so it is tested on its own.
"""

import inspect
import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

# the names of the mapper's own requests: an action cannot take one
BUILTIN_NAMES = frozenset(
    {
        "goto",
        "walkto",
        "stop",
        "local",
        "room",
        "note",
        "exitchange",
        "exitrename",
        "ignoreexits",
        "exitdel",
        "purge",
        "actions",
        "action",
    }
)

NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
MAX_NAME_LENGTH = 64
MAX_LABEL_LENGTH = 200
MAX_TEXT_LENGTH = 2000
MAX_EXIT_LENGTH = 1000
MAX_INT = 1_000_000_000
ARG_TYPES = ("exit", "int", "text", "bool")
_ARG_KEYS = frozenset({"name", "type", "label", "required", "min", "max"})

ActionCallback = Callable[[str, dict[str, Any]], tuple[bool, str]]
CurrentCallback = Callable[[dict[str, Any]], dict[str, Any]]


def _valid_name(value: Any) -> bool:
    return (
        isinstance(value, str) and len(value) <= MAX_NAME_LENGTH and bool(NAME_PATTERN.match(value))
    )


def _valid_label(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_LABEL_LENGTH


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class ActionArg:
    """One argument of an action."""

    name: str
    type: str
    label: str
    required: bool = True
    min: int | None = None
    max: int | None = None

    def describe(self) -> dict[str, Any]:
        """The argument as a plain dict for a client."""
        data: dict[str, Any] = {
            "name": self.name,
            "label": self.label,
            "type": self.type,
            "required": self.required,
        }
        if self.min is not None:
            data["min"] = self.min
        if self.max is not None:
            data["max"] = self.max
        return data

    def check(self, value: Any) -> Any:
        """Return the value when it fits the argument; raise ``ValueError`` when it does not."""
        if self.type == "bool":
            if not isinstance(value, bool):
                raise ValueError(f"{self.name} must be true or false")
        elif self.type == "int":
            low = MAX_INT * -1 if self.min is None else max(self.min, -MAX_INT)
            high = MAX_INT if self.max is None else min(self.max, MAX_INT)
            if not _is_int(value) or not low <= value <= high:
                raise ValueError(f"{self.name} must be a whole number from {low} to {high}")
        else:
            limit = MAX_EXIT_LENGTH if self.type == "exit" else MAX_TEXT_LENGTH
            if not isinstance(value, str) or (self.type == "exit" and not value):
                raise ValueError(f"{self.name} must be a text")
            if len(value) > limit:
                raise ValueError(f"{self.name} must be at most {limit} characters")
            if any(unicodedata.category(c) in ("Cc", "Cs") for c in value):
                raise ValueError(f"{self.name} must not have control characters")
        return value


@dataclass(frozen=True)
class RoomAction:
    """A registered action."""

    owner: str
    name: str
    label: str
    callback: ActionCallback
    args: tuple[ActionArg, ...] = ()
    current: CurrentCallback | None = None

    @property
    def exit_arg(self) -> ActionArg | None:
        """The exit argument, when the action has one."""
        return next((a for a in self.args if a.type == "exit"), None)

    def describe(self) -> dict[str, Any]:
        """The action as a plain dict for a client."""
        return {
            "name": self.name,
            "label": self.label,
            "args": [a.describe() for a in self.args],
        }

    def parse(self, values: Any) -> dict[str, Any]:
        """Check the values a client sent; raise ``ValueError`` with the reason when bad.

        Omitted optional arguments are left out of the result.
        """
        if not isinstance(values, Mapping):
            raise ValueError("args must be an object")
        known = {a.name: a for a in self.args}
        for key in values:
            if key not in known:
                raise ValueError(f"unknown argument {key!s}")
        parsed: dict[str, Any] = {}
        for arg in self.args:
            if arg.name in values:
                parsed[arg.name] = arg.check(values[arg.name])
            elif arg.required:
                raise ValueError(f"argument {arg.name} is required")
        return parsed


def _build_arg(spec: Any, seen: set[str]) -> ActionArg:
    """Turn one argument spec into an ``ActionArg``; raise ``ValueError`` when it is bad."""
    if not isinstance(spec, Mapping):
        raise ValueError("an argument must be a dict")
    extra = set(spec) - _ARG_KEYS
    if extra:
        raise ValueError(f"unknown argument keys {sorted(map(str, extra))}")
    name = spec.get("name")
    if not isinstance(name, str) or not _valid_name(name):
        raise ValueError(f"bad argument name {name!r}")
    if name in seen:
        raise ValueError(f"argument {name} is given twice")
    seen.add(name)
    kind = spec.get("type")
    if kind not in ARG_TYPES:
        raise ValueError(f"argument {name} has a bad type {kind!r}")
    label = spec.get("label", name)
    if not _valid_label(label):
        raise ValueError(f"argument {name} has a bad label")
    required = spec.get("required", True)
    if not isinstance(required, bool):
        raise ValueError(f"argument {name}: required must be a bool")
    low, high = spec.get("min"), spec.get("max")
    for bound in (low, high):
        if bound is not None and (kind != "int" or not _is_int(bound)):
            raise ValueError(f"argument {name}: min and max are for int arguments, whole numbers")
    if low is not None and high is not None and low > high:
        raise ValueError(f"argument {name}: min is above max")
    if kind == "exit" and not required:
        raise ValueError(f"argument {name}: an exit argument must be required")
    return ActionArg(name, kind, label, required, low, high)


def _usable(function: Any) -> bool:
    return callable(function) and not inspect.iscoroutinefunction(function)


class RoomActions:
    """The registered actions by name, in the order they were registered."""

    def __init__(self) -> None:
        self._actions: dict[str, RoomAction] = {}

    def register(
        self,
        owner: str,
        name: str,
        label: str,
        callback: ActionCallback,
        args: Any = (),
        current: CurrentCallback | None = None,
    ) -> RoomAction:
        """Register an action; raise ``ValueError`` with the reason when it is refused.

        The same owner registering a name again replaces its action.
        """
        if not _valid_name(name):
            raise ValueError(f"bad action name {name!r}")
        if name in BUILTIN_NAMES:
            raise ValueError(f"{name} is the name of a mapper request")
        held = self._actions.get(name)
        if held is not None and held.owner != owner:
            raise ValueError(f"{name} is registered by {held.owner}")
        if not _valid_label(label):
            raise ValueError("the label must be a text of 1 to 200 characters")
        if not _usable(callback):
            raise ValueError("the callback must be a plain function, not a coroutine function")
        if current is not None and not _usable(current):
            raise ValueError("current must be a plain function, not a coroutine function")
        if not isinstance(args, list | tuple):
            raise ValueError("args must be a list of dicts")
        seen: set[str] = set()
        built = tuple(_build_arg(spec, seen) for spec in args)
        if sum(a.type == "exit" for a in built) > 1:
            raise ValueError("an action takes at most one exit argument")
        action = RoomAction(owner, name, label, callback, built, current)
        self._actions[name] = action
        return action

    def unregister(self, owner: str) -> int:
        """Remove every action of an owner; return how many."""
        names = [n for n, a in self._actions.items() if a.owner == owner]
        for name in names:
            del self._actions[name]
        return len(names)

    def get(self, name: str) -> RoomAction | None:
        """The action of this name, or None."""
        return self._actions.get(name)

    def items(self) -> list[RoomAction]:
        """The actions in registration order."""
        return list(self._actions.values())
