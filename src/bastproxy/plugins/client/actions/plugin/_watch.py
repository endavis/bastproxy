# Project: bastproxy
# Filename: plugins/client/actions/plugin/_watch.py
#
# File Description: the edge state of the condition actions
#
# By: Bast
"""Edge detection for condition actions (ADR-0032).

``ConditionWatch`` holds, for every condition action, its parsed conditions, the
per-package GMCP events that can change them and whether they held at the last look.
It makes no API call: the plugin registers and unregisters the events it names and
passes in the lookup.
"""

# Standard Library
from collections.abc import Callable, Sequence
from typing import Any

# First Party
from bastproxy.libs.conditions import STATE_PREFIX, Condition, evaluate, paths
from bastproxy.libs.net.protocols import gmcp_package_events
from bastproxy.libs.state import STATE_EVENT_PREFIX, state_changed_event


def event_for_path(path: str) -> str:
    """The event raised when the value at ``path`` can change.

    A ``state:`` path gives the top-level state event, any other path the top-level
    per-package event raised for every GMCP message under it.
    """
    if path.startswith(STATE_PREFIX):
        return state_changed_event(path[len(STATE_PREFIX) :])
    return gmcp_package_events(path)[-1]


def is_state_event(event: str) -> bool:
    """Whether ``event`` is a published-value change event."""
    return event.startswith(STATE_EVENT_PREFIX)


class ConditionWatch:
    """Which condition actions watch which events, and whether each last held."""

    def __init__(self) -> None:
        self._conditions: dict[str, tuple[Condition, ...]] = {}
        self._events: dict[str, frozenset[str]] = {}
        self._state: dict[str, bool] = {}
        self._counts: dict[str, int] = {}

    def add(self, name: str, conditions: Sequence[Condition], initial: bool) -> set[str]:
        """Watch an action seeded with ``initial``; return the events nobody watched yet.

        An action already watched under the name is dropped first.
        """
        self.remove(name)
        events = frozenset(event_for_path(path) for path in paths(conditions))
        self._conditions[name] = tuple(conditions)
        self._events[name] = events
        self._state[name] = initial
        new: set[str] = set()
        for event in events:
            self._counts[event] = self._counts.get(event, 0) + 1
            if self._counts[event] == 1:
                new.add(event)
        return new

    def remove(self, name: str) -> set[str]:
        """Stop watching an action; return the events nobody watches any more."""
        events = self._events.pop(name, frozenset())
        self._conditions.pop(name, None)
        self._state.pop(name, None)
        gone: set[str] = set()
        for event in events:
            self._counts[event] -= 1
            if self._counts[event] <= 0:
                del self._counts[event]
                gone.add(event)
        return gone

    def changed(
        self, event_name: str, lookup: Callable[[str], Any]
    ) -> list[tuple[str, dict[str, Any]]]:
        """Look at every action on the event; return those that went false to true.

        Each is paired with the values read. The state of every action on the event
        is updated, so an action that stays true does not come back.
        """
        fired: list[tuple[str, dict[str, Any]]] = []
        for name in sorted(n for n, events in self._events.items() if event_name in events):
            holds, values = evaluate(self._conditions[name], lookup)
            if holds and not self._state[name]:
                fired.append((name, values))
            self._state[name] = holds
        return fired

    def reset(self) -> None:
        """Mark every action as not holding, so the next true look is an edge."""
        for name in self._state:
            self._state[name] = False

    def state(self, name: str) -> bool:
        """Whether the action's conditions held at the last look."""
        return self._state.get(name, False)

    def conditions(self, name: str) -> tuple[Condition, ...]:
        """The parsed conditions of a watched action, or an empty tuple."""
        return self._conditions.get(name, ())
