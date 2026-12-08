# Project: bastproxy
# Filename: plugins/web/plugins/libs/_tabs.py
#
# File Description: the view tabs plugins add to their Plugin window
#
# By: Bast
"""The tab registry and the checked ``tabs`` node of a plugin's window (#1019)."""

# Standard Library
import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

# Project
from bastproxy.libs.webview import TAB_ID_RE, VIEW_VERSION, ViewBuilder, validate_view

RESERVED_TAB_IDS = frozenset({"api", "settings", "commands", "help"})

TabBuilder = Callable[[], list[dict[str, Any]]]
TabLog = Callable[[str, str, str], None]


@dataclass
class PluginTab:
    """A tab: the plugin that owns it, its id and label, and the function that builds its body."""

    owner: str
    tab_id: str
    label: str
    builder: TabBuilder


class TabRegistry:
    """The tabs plugins added, in the order added."""

    def __init__(self) -> None:
        self._tabs: list[PluginTab] = []

    def add(self, owner: str, tab_id: str, label: str, builder: object) -> None:
        """Add a tab, or replace the one with the same owner and id, keeping its place.

        Raises:
            ValueError: The id is not valid or is reserved, the label is not one line of text,
                or the builder is not callable.

        """
        if not isinstance(tab_id, str) or TAB_ID_RE.fullmatch(tab_id) is None:
            raise ValueError("the tab id must be lower case letters, digits, _ and -")
        if tab_id in RESERVED_TAB_IDS:
            raise ValueError(f"the tab id {tab_id!r} is reserved")
        if not isinstance(label, str) or not label.strip() or len(label.splitlines()) != 1:
            raise ValueError("the tab label must be one line of text")
        if not callable(builder):
            raise ValueError("the tab builder must be callable")
        tab = PluginTab(owner, tab_id, label, builder)
        for index, existing in enumerate(self._tabs):
            if existing.owner == owner and existing.tab_id == tab_id:
                self._tabs[index] = tab
                return
        self._tabs.append(tab)

    def remove(self, owner: str, tab_id: str) -> bool:
        """Remove a tab; False when the plugin has none with that id."""
        before = len(self._tabs)
        self._tabs = [t for t in self._tabs if not (t.owner == owner and t.tab_id == tab_id)]
        return len(self._tabs) != before

    def remove_owner(self, owner: str) -> int:
        """Remove every tab of a plugin; return how many."""
        before = len(self._tabs)
        self._tabs = [t for t in self._tabs if t.owner != owner]
        return before - len(self._tabs)

    def tabs(self, owner: str) -> list[PluginTab]:
        """The tabs of a plugin, in the order added."""
        return [t for t in self._tabs if t.owner == owner]


def _view_of(tabs: list[dict[str, Any]]) -> dict[str, Any]:
    return {"v": VIEW_VERSION, "type": "view", "body": [{"type": "tabs", "tabs": tabs}]}


def build_tabs_node(entries: list[PluginTab], log: TabLog) -> dict[str, Any]:
    """Run each builder and return a ``tabs`` node of the tabs that came out valid.

    A tab whose builder raises, returns anything but a list, or makes a body that fails
    ``validate_view`` (with the tabs kept so far) is left out alone; ``log(owner, tab_id, why)``
    says why.
    """
    kept: list[dict[str, Any]] = []
    for entry in entries:
        try:
            body: object = entry.builder()
            if inspect.iscoroutine(body):
                body.close()
                raise TypeError("the builder must be a sync function, not a coroutine")
            if not isinstance(body, list):
                raise TypeError(f"the builder returned {type(body).__name__}, not a list")
            tab = ViewBuilder.tab(entry.tab_id, entry.label, *body)
            validate_view(_view_of([*kept, tab]))
        except Exception as exc:  # reason: a plugin's builder can raise anything
            log(entry.owner, entry.tab_id, f"{type(exc).__name__}: {exc}")
            continue
        kept.append(tab)
    return {"type": "tabs", "tabs": kept}
