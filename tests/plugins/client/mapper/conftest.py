"""Fixtures for the mapper tests: a shared test map and a stand-in plugin."""

import asyncio
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from bastproxy.plugins.client.mapper.libs._graph import Exit, MapGraph
from bastproxy.plugins.client.mapper.libs._roomactions import RoomActions
from bastproxy.plugins.client.mapper.libs._runs import Runs
from bastproxy.plugins.client.mapper.libs._schema import TABLES
from bastproxy.plugins.client.mapper.libs._store import MapStore
from bastproxy.plugins.client.mapper.libs._walk import Walk
from bastproxy.plugins.client.mapper.plugin import _mapper as mapper_module
from bastproxy.plugins.client.mapper.plugin._mapper import MapperPlugin
from bastproxy.plugins.core.sqldb.libs._sqlite import create_database

OWNER = "plugins.client.mapper"


def _table_format(
    table_name: str, data: Iterable[Any], columns: list[dict[str, Any]], color: str = ""
) -> list[str]:
    """Format a table like ``plugins.core.utils:table.format``, without alignment or colour.

    The title, the header and one line per row, the cells joined with ``" | "``.
    """
    del color
    return [
        table_name,
        " | ".join(str(c["name"]) for c in columns),
        *(" | ".join(str(row[c["key"]]) for c in columns) for row in data),
    ]


class FakeApi:
    """A stand-in for the plugin api: callable over a table of functions."""

    command_separator: str = "|"

    def __init__(self, table: dict[str, Callable[..., Any]]) -> None:
        self.table = table

    def __call__(self, name: str) -> Callable[..., Any]:
        return self.table[name]


class Harness:
    """The plugin plus what it raised and sent."""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.mud: list[str] = []
        self.client: list[Any] = []
        self.settings: dict[str, Any] = {
            "maxdepth": 300,
            "shownotes": True,
            "reroute": True,
            "find_limit": 50,
            "find_sort": False,
            "localdepth": 10,
        }
        self.args: dict[str, Any] = {}
        self.state: dict[str, Any] = {}
        self.tasks: list[asyncio.Task[Any]] = []

    def names(self) -> list[str]:
        """Return the short names of the raised events."""
        return [name.removeprefix("ev_plugins.client.mapper_") for name, _ in self.events]

    def event(self, short: str) -> dict[str, Any]:
        """Return the args of the last event with this short name."""
        args: dict[str, Any] = next(a for n, a in reversed(self.events) if n.endswith(f"_{short}"))
        return args


def build_map(plugin: Any) -> None:
    """Fill the plugin with the test map described in the plan."""
    for uid in "ABCDEF":
        flags = ["noportal"] if uid == "B" else []
        plugin._api_room_add({"uid": uid, "name": f"Room {uid}", "area": "test", "flags": flags})
    add = plugin._api_exit_add
    add("A", "n", "B")
    add("B", "n", "C")
    add("A", "enter portal", "C", 5)
    add("C", "e", "D")
    add("D", "e", "E", 1, {"level": 50})
    add("A", "s", "E", 10)
    add("*", "portal f", "F")
    add("**", "recall", "A")
    add("E", "w", "-1")
    plugin._api_exit_add("F", "up", "-1")


GRID_DIRS = {"e": (1, 0), "w": (-1, 0), "n": (0, -1), "s": (0, 1)}


def grid_provider(
    width: int, height: int, walls: frozenset[str] = frozenset()
) -> Callable[[str], list[dict[str, Any]]]:
    """Return a provider for a made-up ``width`` x ``height`` grid, uids ``c{x}{y}``.

    A cell in ``walls`` cannot be entered. The provider reads only its arguments.
    """

    def provider(uid: str) -> list[dict[str, Any]]:
        x, y = int(uid[1]), int(uid[2])
        exits: list[dict[str, Any]] = []
        for direction, (dx, dy) in GRID_DIRS.items():
            nx, ny = x + dx, y + dy
            if 0 <= nx < width and 0 <= ny < height and f"c{nx}{ny}" not in walls:
                exits.append({"dir": direction, "touid": f"c{nx}{ny}"})
        return exits

    return provider


def grid_factory(
    width: int = 5,
    height: int = 3,
    walls: frozenset[str] = frozenset(),
    calls: list[Any] | None = None,
) -> Callable[[dict[str, Any]], Callable[[str], list[dict[str, Any]]]]:
    """Return an assumed exit factory for the grid; ``calls`` records each factory call."""

    def factory(args: dict[str, Any]) -> Callable[[str], list[dict[str, Any]]]:
        if calls is not None:
            calls.append(args)
        return grid_provider(width, height, walls)

    return factory


def build_grid(plugin: Any) -> None:
    """Store the two end cells ``c00`` and ``c40`` of the grid, with unexplored exits."""
    for uid in ("c00", "c40"):
        plugin._api_room_add({"uid": uid, "name": uid, "area": "grid"})
    for direction in ("e", "s"):
        plugin._api_exit_add("c00", direction, "-1")
    for direction in ("w", "s"):
        plugin._api_exit_add("c40", direction, "-1")


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[Harness]:
    """A MapperPlugin on a real database, with stub APIs and recorded sends."""
    plugin: Any = object.__new__(MapperPlugin)
    plugin.plugin_id = OWNER
    plugin.current_room = None
    plugin.room_actions = RoomActions()
    plugin.walk = Walk()
    plugin.goto_target = None
    plugin.stopped_goto = None
    plugin.destination = None
    plugin.runs = Runs()
    plugin.travels = {}
    plugin.last_destination = None
    plugin._walk_id = 0
    plugin._goto_seq = 0
    plugin._goto_pending = None
    plugin.last_find = []
    plugin.last_find_next = 0
    plugin._find_seq = 0
    plugin.requirement_callbacks = {}
    plugin._search_token = 0
    plugin._unload_token = 0
    plugin.movement_callbacks = {}
    plugin.step_callbacks = {}
    plugin.hold_callbacks = {}
    plugin._hold = None
    plugin._hold_id = 0
    plugin.preference_callbacks = {}
    plugin.extra_callbacks = {}
    plugin.marker_callbacks = {}
    plugin.kind_callbacks = {}
    plugin.local_rooms = frozenset()
    plugin.local_areas = {}
    plugin.terrain_color_maps = {}
    plugin.mismatches = {}
    plugin.web_providers = set()
    plugin.published_area = None
    plugin.web_paths = {}
    db = create_database(OWNER, "map", TABLES, directory=tmp_path)
    plugin.store = MapStore(db)
    plugin.graph = MapGraph()
    h = Harness(plugin)

    def raise_event(name: str, event_args: dict[str, Any] | None = None) -> None:
        h.events.append((name, dict(event_args or {})))

    def add_task(coro: Any, _name: str = "") -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(coro)
            return
        h.tasks.append(loop.create_task(coro))

    plugin.api = FakeApi(
        {
            "libs.asynch:task.add": add_task,
            "plugins.core.events:event.raise": raise_event,
            "plugins.core.settings:setting.get": lambda _pid, name: h.settings[name],
            "plugins.core.commands:command.current.args.get": lambda: h.args,
            "plugins.core.colors:colorcode.escape": lambda s: s.replace("@", "@@"),
            "plugins.core.events:event.current.record.get": lambda: None,
            "plugins.core.utils:table.format": _table_format,
            "libs.state:state.value.set": lambda name, value: h.state.update({name: value}),
            "libs.state:state.value.remove": lambda name: h.state.pop(name, None) is not None,
        }
    )

    def send_mud(message: Any, *_a: Any, **_k: Any) -> MagicMock:
        h.mud.append(message.data if hasattr(message, "data") else message)
        return MagicMock()

    def send_client(message: Any, *_a: Any, **_k: Any) -> MagicMock:
        h.client.append(message)
        return MagicMock()

    with (
        patch.object(mapper_module, "SendDataDirectlyToMud", side_effect=send_mud),
        patch.object(mapper_module, "SendDataDirectlyToClient", side_effect=send_client),
        patch.object(mapper_module, "NetworkData", side_effect=lambda data, **_k: data),
    ):
        yield h
    db.close()


@pytest.fixture
def test_map(harness: Harness) -> Harness:
    """The harness with the shared test map loaded."""
    build_map(harness.plugin)
    harness.events.clear()
    return harness


def exits_of(graph: MapGraph, uid: str) -> list[Exit]:
    """Return the exits of a room sorted by direction."""
    return sorted(graph.exits_from(uid), key=lambda e: e.dir)
