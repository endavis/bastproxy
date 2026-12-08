# Project: bastproxy
# Filename: libs/state.py
#
# File Description: named values that plugins publish for action conditions
#
# By: Bast
"""Published state values (ADR-0033).

A plugin publishes a named value, such as the core mapper's ``client.mapper.room.current``,
and an action condition reads it as ``state:<name>`` (``state:client.mapper.room.current=1234``).
The store keeps one value per name and the id of the plugin that published it.

A plugin's namespace is its plugin id without the leading ``plugins.``. A name must start
with ``<namespace>.`` and have at least one more segment, so a plugin can only publish
and remove its own names. Anyone may read or list. A value is a ``str``, ``bool``, ``int``,
finite ``float`` or a flat list of those. ``None`` is not a value: ``remove`` it instead.

A change raises ``ev_libs.state_changed_<top>`` (``top`` is the first segment of the name,
lower-cased) with ``name``, ``old``, ``new`` and ``owner``, when something is registered to
it. Setting the value a name already has raises nothing. When a plugin unloads, its values
are removed and each removal raises the event with ``new`` set to None.
"""

# Standard Library
import copy
import math
import re
from typing import Any

# Project
from bastproxy.libs.api import API as BASEAPI
from bastproxy.libs.api import AddAPI
from bastproxy.libs.logger import get_logger

logger = get_logger(__name__)

API_OWNER = "libs.state"
API = BASEAPI(owner_id=API_OWNER)

STATE_EVENT_PREFIX = "ev_libs.state_changed_"
EVENT_RAISE_API = "plugins.core.events:event.raise"
EVENT_HAS_REGISTRATIONS_API = "plugins.core.events:event.has.registrations"
UNKNOWN_OWNER = "unknown"

_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_]+$")


def state_changed_event(name: str) -> str:
    """The event raised when the value called ``name`` changes."""
    return f"{STATE_EVENT_PREFIX}{name.split('.')[0].lower()}"


def namespace_of(owner_id: str) -> str:
    """The namespace of an owner: its id without a leading ``plugins.``."""
    return owner_id.removeprefix("plugins.")


def _valid_name(name: Any) -> bool:
    """Whether ``name`` is dotted segments of letters, digits and underscores."""
    return isinstance(name, str) and all(_SEGMENT_RE.match(part) for part in name.split("."))


def _scalar_ok(value: Any) -> bool:
    """Whether ``value`` is a str, bool, int or finite float."""
    if isinstance(value, float):
        return math.isfinite(value)
    return isinstance(value, str | bool | int)


def _normalize(value: Any) -> Any:
    """A copy of a valid value (a tuple becomes a list), or raise ValueError."""
    if isinstance(value, list | tuple):
        if not all(_scalar_ok(item) for item in value):
            raise ValueError("a list holds only str, bool, int and finite float items")
        return list(value)
    if not _scalar_ok(value):
        raise ValueError(f"{type(value).__name__} is not a str, bool, int, finite float or list")
    return value


def _same(left: Any, right: Any) -> bool:
    """Type-aware equality, element by element for lists, so True and 1 differ."""
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _same(a, b) for a, b in zip(left, right, strict=True)
        )
    return type(left) is type(right) and bool(left == right)


class StateManager:
    """The published values, the plugin that owns each, and the change event."""

    def __init__(self) -> None:
        """Create an empty store and register its APIs."""
        self.api: BASEAPI = API
        self._values: dict[str, Any] = {}
        self._owners: dict[str, str] = {}
        self.api("libs.api:api.add.for.object")(API_OWNER, self)

    # ------------------------------------------------------------------ helpers

    def _caller_owner(self) -> str:
        """The owner id of whoever called an API."""
        return str(self.api("libs.api:caller.owner.get")(ignore_owner_list=[API_OWNER]))

    def _has_listeners(self, event: str) -> bool:
        """Whether ``event`` has a registered function; False when the events plugin is absent."""
        try:
            if not self.api("libs.api:api.exists")(EVENT_HAS_REGISTRATIONS_API):
                return False
            return bool(self.api(EVENT_HAS_REGISTRATIONS_API)(event))
        except Exception:
            logger.exception("Could not check listeners of %s", event)
            return False

    def _raise_changed(self, name: str, old: Any, new: Any, owner: str) -> None:
        """Raise the change event, with copies of the values, when something listens."""
        event = state_changed_event(name)
        if not self._has_listeners(event):
            return
        try:
            self.api(EVENT_RAISE_API)(
                event,
                event_args={
                    "name": name,
                    "old": copy.deepcopy(old),
                    "new": copy.deepcopy(new),
                    "owner": owner,
                },
                calledfrom=API_OWNER,
            )
        except Exception:
            logger.exception("Could not raise %s for %s", event, name)

    def _refuse(self, action: str, name: Any, caller: str, reason: str) -> bool:
        """Log a refusal and return False."""
        logger.warning("state: %s refused %s of %r: %s", caller, action, name, reason)
        return False

    def _name_problem(self, name: Any, caller: str) -> str | None:
        """Why ``caller`` may not use ``name``, or None when it may."""
        if caller == UNKNOWN_OWNER or not caller:
            return "the caller is unknown"
        if not _valid_name(name):
            return "a name is dotted segments of letters, digits and underscores"
        prefix = f"{namespace_of(caller)}."
        if not name.startswith(prefix) or len(name) == len(prefix):
            return f"a name must start with {prefix} and have another segment"
        return None

    def _drop(self, name: str) -> None:
        """Remove one value and raise the change event."""
        old = self._values.pop(name)
        owner = self._owners.pop(name)
        self._raise_changed(name, old, None, owner)

    # ---------------------------------------------------------------------- APIs

    @AddAPI("state.value.set", description="publish a named value for action conditions")
    def _api_state_value_set(self, name: str, value: Any) -> bool:
        """Publish ``value`` under ``name`` in the caller's namespace.

        Returns True when the value is stored (or already was), False, with a warning
        logged and nothing changed, when the name or value is refused.
        """
        caller = self._caller_owner()
        problem = self._name_problem(name, caller)
        if problem is not None:
            return self._refuse("set", name, caller, problem)
        try:
            new = _normalize(value)
        except ValueError as exc:
            return self._refuse("set", name, caller, str(exc))
        if name in self._owners and self._owners[name] != caller:
            return self._refuse("set", name, caller, f"owned by {self._owners[name]}")
        if name in self._values and _same(self._values[name], new):
            return True
        old = self._values.get(name)
        self._values[name] = new
        self._owners[name] = caller
        self._raise_changed(name, old, new, caller)
        return True

    @AddAPI("state.value.get", description="get a published value by name")
    def _api_state_value_get(self, name: str, default: Any = None) -> Any:
        """A copy of the value published as ``name``, else ``default``."""
        if name not in self._values:
            return default
        return copy.deepcopy(self._values[name])

    @AddAPI("state.value.remove", description="remove a value the caller published")
    def _api_state_value_remove(self, name: str) -> bool:
        """Remove the caller's value ``name``; True when it was there."""
        caller = self._caller_owner()
        problem = self._name_problem(name, caller)
        if problem is not None:
            return self._refuse("remove", name, caller, problem)
        if self._owners.get(name) != caller:
            return False
        self._drop(name)
        return True

    @AddAPI(
        "state.value.remove.for.owner",
        description="remove every value an owner published, as when its plugin unloads",
    )
    def _api_state_value_remove_for_owner(self, owner_id: str) -> int:
        """Remove every value of ``owner_id``; return how many.

        Only the owner itself or a ``libs.`` caller (the loader) may do this.
        """
        caller = self._caller_owner()
        if caller != owner_id and not caller.startswith("libs."):
            self._refuse("remove.for.owner", owner_id, caller, "not the owner")
            return 0
        names = sorted(name for name, owner in self._owners.items() if owner == owner_id)
        for name in names:
            self._drop(name)
        return len(names)

    @AddAPI("state.value.list", description="list the published values and their owners")
    def _api_state_value_list(self) -> dict[str, tuple[Any, str]]:
        """Copies of every published value, as ``{name: (value, owner)}``."""
        return {
            name: (copy.deepcopy(value), self._owners[name])
            for name, value in sorted(self._values.items())
        }


STATE = StateManager()
