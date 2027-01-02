# Project: bastproxy
# Filename: plugins/client/mapper/plugin/_mapper.py
#
# File Description: a plugin that stores the map, finds paths and walks them
#
# By: Bast
"""The map, pathfinding and walking, with game plugins as adapters (ADR-0021)."""

# Standard Library
import asyncio
import datetime
import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

# Project
from bastproxy.libs.api import AddAPI
from bastproxy.libs.logger import log_to
from bastproxy.libs.outputlink import OutputLink, link_line
from bastproxy.libs.records import NetworkData, SendDataDirectlyToClient, SendDataDirectlyToMud
from bastproxy.libs.validators import int_range
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook
from bastproxy.plugins.client.mapper.libs._batch import (
    BAD_EXIT,
    BATCH_LIMIT,
    count_rows,
    exit_problem,
)
from bastproxy.plugins.client.mapper.libs._edit import (
    EditError,
    change_exit,
    delete_exit,
    delete_exits_between,
    rename_exit,
    set_flag,
)
from bastproxy.plugins.client.mapper.libs._editrequests import MapperEditRequests
from bastproxy.plugins.client.mapper.libs._graph import (
    AssumedExits,
    Exit,
    MapGraph,
    find_distances,
    find_path,
    requirement_key,
    rooms_within,
    speedwalk,
    verdict_key,
)
from bastproxy.plugins.client.mapper.libs._local import build_rooms, linked_rooms, valid_kind
from bastproxy.plugins.client.mapper.libs._pages import (
    AREA_COLUMNS,
    EXIT_COLUMNS,
    FIND_COLUMNS,
    draw_area_svg,
    escape_rows,
    link_cell,
    page_rows,
    terrain_color,
    valid_color,
)
from bastproxy.plugins.client.mapper.libs._requests import LocalMapRequest, MapperRequests
from bastproxy.plugins.client.mapper.libs._roomactions import RoomAction, RoomActions
from bastproxy.plugins.client.mapper.libs._runs import Runs
from bastproxy.plugins.client.mapper.libs._schema import (
    ANYWHERE_UIDS,
    DB_NAME,
    DB_VERSION,
    IGNORE_EXITS_FLAG,
    NOPORTAL_FLAG,
    NORECALL_FLAG,
    TABLES,
    UNKNOWN_UID,
)
from bastproxy.plugins.client.mapper.libs._store import (
    SCHEDULED_BACKUP,
    MapStore,
    room_differences,
)
from bastproxy.plugins.client.mapper.libs._walk import (
    MAX_REROUTES,
    SEARCHING,
    WALKING,
    GotoTarget,
    Walk,
    WalkUpdate,
)
from bastproxy.plugins.core.commands import AddArgument, AddParser, CommandResult
from bastproxy.plugins.core.events import RegisterToEvent

DEFAULT_MAX_DEPTH = 300
DEFAULT_BACKUPS_KEPT = 7
BACKUP_TIME = "0900"
BACKUP_TIMER = "mapper_backup"
BACKUP_FAILED = "the map database could not be backed up, see the log"
PURGE_BACKUP_FAILED = "nothing was removed: the map database could not be backed up first"
FIND_LIMIT = 50
DEFAULT_LOCAL_DEPTH = 10
MAX_LOCAL_DEPTH = 50
MAX_WEB_NAME = 200
WEB_ROUTES: dict[str, str] = {
    "": "Areas",
    "area": "Area map",
    "room": "Room",
    "find": "Find rooms",
}
UNLISTED_WEB_ROUTES: frozenset[str] = frozenset({"area", "room"})

EVENT_PREFIX = "ev_plugins.client.mapper_"
ROOM_CURRENT_STATE = "client.mapper.room.current"
EVENTS: dict[str, tuple[str, dict[str, str]]] = {
    "room_arrived": (
        "the character is in a room, raised by room.current.set",
        {"uid": "the room the character is in", "previous": "the room before, or None"},
    ),
    "room_changed": (
        "a room was added or updated",
        {"uid": "the room uid", "new": "True when the room was not stored before"},
    ),
    "room_mismatch": (
        "a room update contradicts the stored room",
        {
            "uid": "the room uid",
            "differences": (
                "dict; name, terrain, x, y, z as (old, new), details as {key: (old, new)}, "
                "area as (old, new) and exits as {dir: (old, new)}. A different area and "
                "contradicting exits are held until accept"
            ),
        },
    ),
    "map_changed": (
        "a batch write changed the map, raised once by map.batch.add",
        {
            "areas": "the areas written",
            "rooms": "the rooms written",
            "new_rooms": "the rooms that were not stored before",
            "exits": "the exits written, new and changed together",
            "new_exits": "the written exits that were not stored before",
            "notes": "the notes written",
            "skipped": "the items skipped as bad",
        },
    ),
    "walk_started": (
        "a walk started",
        {"target": "the target room uid", "steps": "the steps, as dicts"},
    ),
    "goto_started": (
        "a goto sent its path, from the goto command, goto.start or resume",
        {
            "target": "the target room uid",
            "start": "the room the path starts from",
            "walk_id": "the walk_id of the goto's steps",
            "step_count": "the number of steps in the path",
        },
    ),
    "goto_failed": (
        "a goto sent nothing: no path, a failed search, a move during the search or a hold "
        "that could not go on",
        {
            "target": "the target room uid",
            "start": "the room the path was searched from, None when no search started",
            "reason": "no path, search failed, moved during search, current room unknown "
            "or hold ended",
            "portals": "the goto's option to use the exits from *",
            "recalls": "the goto's option to use the exits from **",
            "reported": "True when the client was told",
        },
    ),
    "walk_step": (
        "a walk step was sent",
        {"index": "the step number", "step": "the step dict", "commands": "the commands sent"},
    ),
    "walk_done": ("a walk reached its target", {"target": "the target room uid"}),
    "walk_failed": (
        "a walk could not start or was stopped",
        {
            "target": "the target room uid",
            "reason": "why",
            "uid": "the room the character is in",
            "reported": "True when the client was told, for a walk from a command or web request",
        },
    ),
    "travel_stopped": (
        "a goto, a walk, a run the game reports or a plugin's own movement was stopped by the "
        "stop command, the web stop request, walk.clear or a resume for a named destination",
        {
            "goto": "the target of a goto that sent its path and has not arrived, or None",
            "goto_search": "the target of a goto still searching its path or held, or None",
            "walk": "the target of a walk with a step sent, or None",
            "walk_search": "the target of a walk still searching a path or held, or None",
            "reason": "stopped, or the reason given to walk.clear",
            "plugins": "{plugin_id: label} of the plugin movements stopped, {} when none",
            "game_run": "True when a plugin reported the character as running at the stop "
            "command or web request",
        },
    ),
}


GO_TEXT = "(w) (g)"
_WALK_TEXT = "(w)"
_GOTO_TEXT = "(g)"
# a colour code (``@x123`` or ``@G``) in a raw table line
_COLOR_CODE = re.compile(r"@(?:x\d{1,3}|.)")


def _link_go_line(line: str, uid: str) -> str | None:
    """Return ``line`` with its last cell linked, or None when that cell is not the Go text."""
    for text in (GO_TEXT, _WALK_TEXT, _GOTO_TEXT):
        start = line.rfind(text)
        if start < 0:
            continue
        end = start + len(text)
        # only padding, colour codes and the table's right edge (if any) may follow the last cell
        if _COLOR_CODE.sub("", line[end:]).strip(" ") not in ("", "|"):
            continue
        walk = OutputLink(_WALK_TEXT, "client.mapper.walkto", [uid])
        goto = OutputLink(_GOTO_TEXT, "client.mapper.goto", [uid])
        parts: dict[str, list[str | OutputLink]] = {
            GO_TEXT: [walk, " ", goto],
            _WALK_TEXT: [walk],
            _GOTO_TEXT: [goto],
        }
        return link_line(line[:start], *parts[text], line[end:])
    return None


def _link_go_lines(lines: list[str], uids: list[str]) -> list[str]:
    """Link the Go cell of each data row of a laid-out table; ``uids`` are the rows' rooms.

    A row's Go cell is the last cell, so a line ending with its text belongs to that row; a
    narrow table may wrap the cell into two lines. Rows and lines are matched in order. If they
    do not match, the lines are returned unchanged, with no links.
    """
    out: list[str] = []
    index = 0
    walked = False
    for line in lines:
        linked = _link_go_line(line, uids[index]) if index < len(uids) else None
        if linked is None:
            out.append(line)
            continue
        out.append(linked)
        if GO_TEXT in line or (walked and _GOTO_TEXT in line):
            walked = False
            index += 1
        elif _WALK_TEXT in line:
            walked = True
        else:
            return lines
    if index != len(uids) or walked:
        return lines
    return out


@dataclass
class _Hold:
    """A new goto or walk a game plugin was asked about and may hold (#1237)."""

    hold_id: int
    owner_id: str
    kind: Literal["goto", "walk"]
    target: str
    # the client is told when the request fails or is dropped by an unload
    report: bool
    start: Callable[[], None]
    # the path options the request was made with
    portals: bool
    recalls: bool
    # True once the callback answered True
    waiting: bool = False


class MapperPlugin(BasePlugin):
    """a plugin that stores the map, finds paths and walks them."""

    store: MapStore
    graph: MapGraph

    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self) -> None:
        """Initialize the instance."""
        # game adapters add their commands under this plugin (ADR-0024, #834)
        self.accepts_command_extensions_f = True
        # the plugins that register callbacks with the mapper depend on it; reloading the
        # mapper empties its callback tables, so they reload with it and register again (#1134)
        self.reload_dependents_f = True
        self.current_room: str | None = None
        self.room_actions = RoomActions()
        self.walk = Walk()
        self.goto_target: GotoTarget | None = None
        # the goto stop ended, for resume (#1235); goto_target stays None so that nothing
        # reads it as a goto under way
        self.stopped_goto: GotoTarget | None = None
        # the room a game plugin named as what its movement is for; resume goes there first
        self.destination: GotoTarget | None = None
        # the movements game plugins make themselves, {plugin_id: label}, for stop (#1231)
        self.travels: dict[str, str] = {}
        # what counts as a new run, for the ``run`` provider (#1224)
        self.runs = Runs()
        # the room the last goto or walk was started for, with its path options; where
        # uses it when no room is given (#1209), resume when nothing is unfinished (#1235)
        self.last_destination: GotoTarget | None = None
        # one number per goto search: only the newest search sends its path (#1127)
        self._goto_seq = 0
        # the target of the goto search still running, None when none is
        self._goto_pending: str | None = None
        # one id per goto, walk or resume; the callbacks get it in each step dict (#1040)
        self._walk_id = 0
        self.requirement_callbacks: dict[str, Callable[[Any, dict[str, Any]], bool]] = {}
        self.movement_callbacks: dict[str, Callable[[list[dict[str, Any]]], list[str]]] = {}
        self.marker_callbacks: dict[str, Callable[[dict[str, Any]], list[str]]] = {}
        self.kind_callbacks: dict[str, Callable[[dict[str, Any]], str | None]] = {}
        # the rooms of the last ``local`` snapshot and the destinations of their exits, and its
        # areas by uid with the name sent; a write to one of them raises ``local`` (#1213)
        self.local_rooms: frozenset[str] = frozenset()
        self.local_areas: dict[str, str] = {}
        self.step_callbacks: dict[str, Callable[[dict[str, Any]], list[str]]] = {}
        # asked about each new goto and walk; the request held now and the last id (#1237)
        self.hold_callbacks: dict[str, Callable[[dict[str, Any]], bool]] = {}
        self._hold: _Hold | None = None
        self._hold_id = 0
        self.preference_callbacks: dict[str, Callable[[dict[str, Any]], bool]] = {}
        self.extra_callbacks: dict[
            str, Callable[[dict[str, Any]], Callable[[str], Any] | None]
        ] = {}
        self.terrain_color_maps: dict[str, dict[str, str]] = {}
        self.last_find: list[str] = []
        self.last_find_next = 0
        # counts every find and room.next.set, so an older sorted find does not set the list late
        self._find_seq = 0
        self._search_token = 0
        self._unload_token = 0
        self.web_paths: dict[str, str] = {}
        self.web_providers: set[str] = set()
        self.published_area: tuple[str, str] | None = None
        self.mismatches: dict[str, dict[str, Any]] = {}

    @RegisterPluginHook("uninitialize")
    def _phook_mapper_uninitialize(self) -> None:
        """Drop the results of searches still running and a held goto or walk."""
        self._hold = None
        self._search_token += 1
        self._unload_token += 1

    @RegisterPluginHook("after_load")
    def _phook_initialize(self) -> None:
        """Open the map database, load the graph, add events and settings."""
        db = self.api("plugins.core.sqldb:database.add")(
            self.plugin_id, DB_NAME, TABLES, version=DB_VERSION
        )
        self.store = MapStore(db)
        self.graph = self.store.load_graph()
        for name, (description, arg_descriptions) in EVENTS.items():
            self.api("plugins.core.events:event.add")(
                f"{EVENT_PREFIX}{name}",
                self.plugin_id,
                description=[description],
                arg_descriptions=arg_descriptions,
            )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "maxdepth",
            DEFAULT_MAX_DEPTH,
            int,
            "the most steps a path may have",
            validator=int_range(1, label="number of steps"),
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "find_limit",
            FIND_LIMIT,
            int,
            "the most rooms find lists, 0 for no limit",
            validator=int_range(0, label="number of rooms"),
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "find_sort",
            False,
            bool,
            "find lists the nearest room first (searches every match, not the first find_limit)",
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "localdepth",
            DEFAULT_LOCAL_DEPTH,
            int,
            "the most steps from the current room the local map includes",
            validator=int_range(1, MAX_LOCAL_DEPTH, label="number of steps"),
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id, "shownotes", True, bool, "show a room's note when entering it"
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "reroute",
            True,
            bool,
            "find a new path when a walk ends up elsewhere or an exit is blocked",
        )

    @RegisterPluginHook("after_load", priority=60)
    def _phook_add_backup_schedule(self) -> None:
        """Add the backup settings and the daily catch-up timer (#1152)."""
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "daily_backup",
            True,
            bool,
            "back up the map database every day at 09:00 UTC",
        )
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "backups_kept",
            DEFAULT_BACKUPS_KEPT,
            int,
            "the number of daily backups to keep, older ones are deleted",
            validator=int_range(1, label="number of backups"),
        )
        self.api("plugins.core.timers:timer.add")(
            BACKUP_TIMER,
            self._scheduled_backup,
            86400,
            time=BACKUP_TIME,
            catchup=True,
            enabled=bool(self._setting("daily_backup")),
        )

    @RegisterPluginHook("after_load", priority=60)
    def _phook_add_web_routes(self) -> None:
        """Serve the map pages through the web plugin; a refused route is logged by it."""
        add = self.api("plugins.core.web:web.route.add")
        handlers: dict[str, tuple[Callable[..., Any], list[dict[str, str]] | None]] = {
            "": (self._web_areas, AREA_COLUMNS),
            "area": (self._web_area, None),
            "room": (self._web_room, EXIT_COLUMNS),
            "find": (self._web_find, FIND_COLUMNS),
        }
        self.web_paths = {}
        for subpath, title in WEB_ROUTES.items():
            handler, columns = handlers[subpath]
            path = add(
                self.plugin_id,
                subpath,
                handler,
                title,
                columns,
                listed=subpath not in UNLISTED_WEB_ROUTES,
            )
            if path:
                self.web_paths[subpath] = path

    @RegisterPluginHook("after_load", priority=60)
    def _phook_add_web_providers(self) -> None:
        """Offer the room, local, area and run data providers (#871, #1224); a refusal is logged."""
        add = self.api("plugins.core.web:web.provider.add")
        self.web_providers = set()
        for name, snapshot in (
            ("room", self._provider_room),
            ("local", self._provider_local),
            ("area", self._provider_area),
            ("run", self._provider_run),
        ):
            if add(self.plugin_id, name, snapshot):
                self.web_providers.add(name)
        self.published_area = self._current_area()

    @RegisterPluginHook("after_load", priority=60)
    def _phook_add_web_requests(self) -> None:
        """Add the goto, walkto, stop, room and note requests to the web plugin (#1052)."""
        add = self.api("plugins.core.web:web.request.add")
        requests = MapperRequests(
            current_room=lambda: self.current_room,
            room_exists=lambda uid: self.store.get_room(uid) is not None,
            goto_start=self._api_goto_start,
            walk_start=lambda uid, portals: self._start_walk(
                uid, True, portals=portals, recalls=portals
            ),
            stop_lines=self._stop_lines,
            room_details=self._request_room,
            note_get=self._api_room_note_get,
            note_set=self._api_room_note_set,
            note_remove=self._api_room_note_remove,
        )
        for name, (handler, view_only) in requests.table().items():
            add(self.plugin_id, name, handler, view_only=view_only)

    @RegisterPluginHook("after_load", priority=60)
    def _phook_add_web_local_request(self) -> None:
        """Add the ``local`` request: the local map around any stored room (#1213)."""
        request = LocalMapRequest(
            room_exists=lambda uid: self.store.get_room(uid) is not None,
            local_map=self._local_map,
        )
        self.api("plugins.core.web:web.request.add")(
            self.plugin_id, "local", request.handle, view_only=False
        )

    def _request_edited(self, uid: str) -> None:
        """A room other than the current one was edited: the providers show the current room."""
        if self.current_room is not None and self.current_room != uid:
            self._current_changed()

    def _stored_room(self, uid: str) -> bool:
        """True when ``uid`` is a stored room, not a virtual one or ``-1``."""
        return (
            uid not in ANYWHERE_UIDS and uid != UNKNOWN_UID and self.store.get_room(uid) is not None
        )

    def _action_log(self, action: RoomAction, what: str) -> None:
        """Log a failed room action callback with its traceback; the client gets no detail."""
        log_to(
            [self.plugin_id],
            logging.ERROR,
            "%s of room action %s of %s failed",
            what,
            action.name,
            action.owner,
            exc_info=True,
        )

    @RegisterPluginHook("after_load", priority=60)
    def _phook_add_web_edit_requests(self) -> None:
        """Add the requests that edit rooms and exits and run room actions to the web plugin."""
        add = self.api("plugins.core.web:web.request.add")
        requests = MapperEditRequests(
            room_stored=self._stored_room,
            exit_stored=lambda uid, direction: self.store.get_exit(uid, direction) is not None,
            change_exit=self._edit_change_exit,
            rename_exit=self._edit_rename_exit,
            set_ignore=lambda uid, on: self._edit_set_flag(uid, IGNORE_EXITS_FLAG, on),
            delete_exit=self._edit_delete_exit,
            purge_room=self._purge_room,
            room_get=self._api_room_get,
            edited=self._request_edited,
            actions=self.room_actions,
            action_failed=lambda action: self._action_log(action, "the callback"),
            current_failed=lambda action: self._action_log(action, "the current callback"),
        )
        for name, (handler, view_only) in requests.table().items():
            add(self.plugin_id, name, handler, view_only=view_only)

    def _request_room(self, uid: str) -> dict[str, Any] | None:
        """A room for the room request: ``room.get`` plus markers and richer exits."""
        room: dict[str, Any] | None = self._api_room_get(uid)
        if room is None:
            return None
        targets = self.store.get_rooms(
            [e["touid"] for e in room["exits"] if e["touid"] != UNKNOWN_UID]
        )
        room["markers"] = self._room_markers(room)
        room["exits"] = [
            {
                **e,
                "unexplored": e["touid"] == UNKNOWN_UID,
                "name": target["name"] if (target := targets.get(e["touid"])) else None,
            }
            for e in room["exits"]
        ]
        return room

    def _provider_room(self) -> dict[str, Any] | None:
        """The room the character is in, or None when it is unknown or not stored."""
        if self.current_room is None:
            return None
        room = self._api_room_get(self.current_room)
        if room is None:
            return None
        return {
            "uid": room["uid"],
            "name": room["name"],
            "area": room["area"],
            "terrain": room["terrain"],
            "x": room["x"],
            "y": room["y"],
            "z": room["z"],
            "flags": list(room["flags"]),
            "markers": self._room_markers(room),
            "exits": [
                {
                    "dir": e["dir"],
                    "touid": e["touid"],
                    "unexplored": e["touid"] == UNKNOWN_UID,
                }
                for e in room["exits"]
            ],
        }

    async def _provider_local(self) -> dict[str, Any] | None:
        """The rooms within ``localdepth`` steps of the current room, each with a position.

        None when the current room is unknown or not stored. The snapshot also sets the rooms
        and areas whose writes raise ``local`` again.
        """
        current = self.current_room
        data = None if current is None else await self._local_map(current, track=True)
        if data is None:
            self.local_rooms = frozenset()
            self.local_areas = {}
        return data

    async def _local_map(self, center: str, *, track: bool = False) -> dict[str, Any] | None:
        """The local map data around a stored room, None when it is not stored.

        The store reads and the callbacks run here on the loop; the layout and the item
        assembly run in a worker thread on a frozen graph. With ``track`` the rooms and areas
        are remembered, before the worker starts, for the refresh rules.
        """
        if not self.graph.has_room(center):
            return None
        depth = int(self._setting("localdepth"))
        steps = rooms_within(self.graph, center, depth)
        stored = self.store.get_rooms(list(steps))
        rooms = [stored[uid] for uid in steps if uid in stored]
        if not any(room["uid"] == center for room in rooms):
            return None
        markers = {room["uid"]: self._room_markers(room) for room in rooms}
        kinds = self._room_kinds(rooms)
        uids = [room["uid"] for room in rooms]
        notes = self.store.get_notes(uids)
        area_uids = sorted({room["area"] for room in rooms if room["area"]})
        names = self.store.area_names(area_uids)
        areas = {uid: names.get(uid, "") for uid in area_uids}
        view = self.graph.freeze()
        locked = self._locked_exits(view, uids)
        if track:
            self.local_rooms = linked_rooms(view, uids)
            self.local_areas = dict(areas)
        items, layout = await asyncio.to_thread(
            build_rooms, rooms, view, center, steps, markers, kinds, notes, locked
        )
        terrain_colors = self._active(self.terrain_color_maps)
        colors = {
            terrain: terrain_color(terrain, terrain_colors)
            for terrain in sorted({item["terrain"] for item in items})
        }
        center_area = next(room["area"] for room in rooms if room["uid"] == center)
        return {
            "uid": center,
            "depth": depth,
            "layout": layout,
            "colors": colors,
            "area": {"uid": center_area, "name": areas[center_area]} if center_area else None,
            "areas": areas,
            "rooms": items,
        }

    def _locked_exits(self, view: MapGraph, uids: list[str]) -> frozenset[tuple[str, str]]:
        """The ``(fromuid, dir)`` of the exits the requirement callback refuses now.

        The callback is asked once per distinct requirement and kind of exit, and only for
        exits that have a requirement; with no callback nothing is locked.
        """
        if self._active(self.requirement_callbacks) is None:
            return frozenset()
        allowed = self._allowed()
        return frozenset(
            (exit_.fromuid, exit_.dir)
            for uid in uids
            for exit_ in view.exits_from(uid)
            if exit_.requirement is not None and not allowed(exit_)
        )

    def _current_area(self) -> tuple[str, str] | None:
        """The uid and name of the area of the current room, or None."""
        if self.current_room is None:
            return None
        room = self.store.get_room(self.current_room)
        if room is None or not room["area"]:
            return None
        area = self.store.get_area(room["area"])
        return (room["area"], area["name"] if area else "")

    def _provider_area(self) -> dict[str, Any] | None:
        """The area of the current room with the url of its map page, or None."""
        current = self._current_area()
        if current is None:
            return None
        uid, name = current
        path = self.web_paths.get("area")
        return {
            "uid": uid,
            "name": name,
            "url": f"{path}?uid={quote(uid, safe='')}" if path else None,
        }

    def _provider_run(self) -> dict[str, str] | None:
        """The id of the newest run, or None before the first one (#1224).

        Synchronous, so nothing runs between reading the id and the subscription.
        """
        return self.runs.as_dict()

    def _run_started(self, goto: int | None = None) -> None:
        """The mapper is sending a path: count a new run and tell the clients.

        ``goto`` is the ``walk_id`` of a goto, None for a walk.
        """
        self.runs.started(goto)
        self._provider_changed("run")

    def _provider_changed(self, name: str) -> None:
        """Tell the web plugin a provider changed, when it was accepted."""
        if name in self.web_providers:
            self.api("plugins.core.web:web.provider.changed.raise")(self.plugin_id, name)

    def _current_changed(self, *, room: bool = True) -> None:
        """The current room changed: raise ``room`` and ``local``, and ``area`` when it differs."""
        if room:
            self._provider_changed("room")
            self._provider_changed("local")
        area = self._current_area()
        if area != self.published_area:
            self.published_area = area
            self._provider_changed("area")

    def _room_touched(self, uid: str) -> None:
        """A stored room was written: tell the providers when it is the current room."""
        if uid == self.current_room:
            self._current_changed()
        else:
            self._local_touched(uid)

    def _local_touched(self, uid: str) -> None:
        """A stored room was written: raise ``local`` when the last snapshot showed it."""
        if uid in self.local_rooms:
            self._provider_changed("local")

    # web pages
    def _web_link(self, subpath: str, text: str, **params: str) -> Any:
        """A link cell to one of this plugin's pages, or the plain text when it has no route."""
        path = self.web_paths.get(subpath)
        return link_cell(text, path, **params) if path else text

    @staticmethod
    def _web_error(status: int, message: str) -> dict[str, Any]:
        return {"kind": "error", "status": status, "message": message}

    @staticmethod
    def _web_uid(request: Any) -> str:
        """The uid query value, empty when missing."""
        return str(request.query.get("uid") or "")

    def _web_table(
        self,
        request: Any,
        columns: list[dict[str, str]],
        rows: list[list[Any]],
        title: str,
        lines: list[str] | str = "",
    ) -> dict[str, Any]:
        """Filter, sort and page raw rows by the request's table query and build the reply."""
        query = request.table
        page, total = page_rows(
            rows,
            columns,
            sort=query.sort,
            descending=query.descending,
            filters=query.filters,
            offset=query.offset,
            count=query.count,
        )
        escape = self.api("plugins.core.colors:colorcode.escape")
        return {
            "kind": "table",
            "title": title,
            "lines": lines,
            "rows": escape_rows(page, escape),
            "total": total,
        }

    def _web_areas(self, request: Any) -> dict[str, Any]:
        """The areas with their room and unexplored counts."""
        rows = [
            [
                self._web_link("area", a["uid"], uid=a["uid"]),
                a["name"],
                a["rooms"],
                a["unexplored"],
            ]
            for a in self.store.area_counts()
        ]
        return self._web_table(request, AREA_COLUMNS, rows, "Map areas")

    async def _web_area(self, request: Any) -> dict[str, Any]:
        """The svg map of an area, drawn in a worker thread from a frozen graph."""
        uid = self._web_uid(request)
        if not uid:
            return self._web_error(400, "the uid of an area is required")
        area = self.store.get_area(uid)
        rooms = self.store.list_rooms(area=uid)
        if area is None and not rooms:
            return self._web_error(404, f"area {uid} is not known")
        view = self.graph.freeze()
        # the marker callback is game code: run it here on the loop, never in the worker thread
        rooms = [{**room, "markers": self._room_markers(room)} for room in rooms]
        selected = str(request.query.get("room") or "") or None
        terrain_colors = self._active(self.terrain_color_maps)
        draw = partial(
            draw_area_svg,
            uid,
            area["name"] if area else "",
            rooms,
            view,
            current=self.current_room,
            room_path=self.web_paths.get("room"),
            area_path=self.web_paths.get("area"),
            selected=selected,
            terrain_colors=terrain_colors,
        )
        svg = await asyncio.to_thread(draw)
        return {"kind": "svg", "svg": svg}

    def _web_room(self, request: Any) -> dict[str, Any]:
        """A room's details as lines and its exits as table rows."""
        uid = self._web_uid(request)
        if not uid:
            return self._web_error(400, "the uid of a room is required")
        room = self._api_room_get(uid)
        if room is None:
            return self._web_error(404, f"room {uid} is not known")
        escape = self.api("plugins.core.colors:colorcode.escape")
        lines = [
            f"room    : {room['uid']} {escape(room['name'])}",
            f"area    : {escape(room['area'])}",
            f"terrain : {escape(room['terrain'])}",
            f"coords  : {room['x']} {room['y']} {room['z']}",
            f"flags   : {escape(', '.join(room['flags']) or '(none)')}",
            f"note    : {escape(room['note']) if room['note'] else '(none)'}",
        ]
        targets = self.store.get_rooms(
            [e["touid"] for e in room["exits"] if e["touid"] != UNKNOWN_UID]
        )
        rows: list[list[Any]] = []
        for exit_ in room["exits"]:
            touid = exit_["touid"]
            target = targets.get(touid)
            if touid == UNKNOWN_UID:
                to_cell: Any = "unexplored"
            elif target is not None:
                to_cell = self._web_link("room", touid, uid=touid)
            else:
                to_cell = touid
            requirement = json.dumps(exit_["requirement"]) if exit_["requirement"] else ""
            rows.append(
                [
                    exit_["dir"],
                    to_cell,
                    target["name"] if target else "",
                    exit_["cost"],
                    requirement,
                ]
            )
        return self._web_table(request, EXIT_COLUMNS, rows, f"Room {uid} {room['name']}", lines)

    def _web_find(self, request: Any) -> dict[str, Any]:
        """Rooms whose name has a part, with column filters, sort and paging."""
        name = str(request.query.get("name") or "")
        if len(name) > MAX_WEB_NAME:
            return self._web_error(400, "the name is too long")
        query = request.table
        found, total = self.store.search_rooms(
            name,
            filters={k: str(v) for k, v in query.filters.items()},
            sort=query.sort,
            descending=query.descending,
            limit=query.count,
            offset=query.offset,
        )
        escape = self.api("plugins.core.colors:colorcode.escape")
        rows = [
            [
                self._web_link("room", r["uid"], uid=r["uid"]),
                r["name"],
                self._web_link("area", r["area"], uid=r["area"]) if r["area"] else "",
                r["terrain"],
            ]
            for r in found
        ]
        lines = f"rooms with '{escape(name)}' in the name" if name else ""
        return {
            "kind": "table",
            "title": "Find rooms",
            "lines": lines,
            "rows": escape_rows(rows, escape),
            "total": total,
        }

    # helpers
    def _raise(self, name: str, **event_args: Any) -> None:
        """Raise one of the mapper events."""
        self.api("plugins.core.events:event.raise")(f"{EVENT_PREFIX}{name}", event_args=event_args)

    def _setting(self, name: str) -> Any:
        """Get one of this plugin's settings."""
        return self.api("plugins.core.settings:setting.get")(self.plugin_id, name)

    @staticmethod
    def _active(callbacks: dict[str, Any]) -> Any:
        """Return the most recently registered callback, or None."""
        return next(reversed(callbacks.values())) if callbacks else None

    def _register(self, callbacks: dict[str, Any], kind: str, owner_id: str, callback: Any) -> None:
        """Register a callback for an owner, warning when it replaces another owner's."""
        callbacks.pop(owner_id, None)
        if callbacks:
            log_to(
                [self.plugin_id],
                logging.WARNING,
                "%s callback of %s replaces the one of %s",
                kind,
                owner_id,
                next(reversed(callbacks)),
            )
        callbacks[owner_id] = callback

    # areas
    @AddAPI("area.add", description="add an area or replace it")
    def _api_area_add(
        self,
        uid: str,
        name: str = "",
        flags: tuple[str, ...] | list[str] = (),
        details: dict[str, Any] | None = None,
    ) -> bool:
        """Add an area or replace it.

        @Yuid@w       = the area uid, a non-empty string
        @Yname@w      = the area name
        @Yflags@w     = a list of flag strings
        @Ydetails@w   = a JSON-serialisable dict

        This function returns True when the area was stored.
        """
        if not isinstance(uid, str) or not uid:
            log_to([self.plugin_id], logging.WARNING, "_api_area_add: bad area uid")
            return False
        self.store.add_area(uid, name, flags, details or {})
        self._current_changed(room=False)
        if uid in self.local_areas and self.local_areas[uid] != name:
            self._provider_changed("local")
        return True

    @AddAPI("area.get", description="get an area")
    def _api_area_get(self, uid: str) -> dict[str, Any] | None:
        """Get an area as a dict with uid, name, flags and details, or None."""
        return self.store.get_area(uid)

    @AddAPI("area.list", description="list the areas")
    def _api_area_list(self) -> list[dict[str, Any]]:
        """List all areas."""
        return self.store.list_areas()

    @AddAPI("area.remove", description="remove an area, its rooms, their exits and notes")
    def _api_area_remove(self, uid: str) -> int:
        """Remove an area, its rooms, the exits from and to them, and their notes.

        This function returns the number of rooms removed.
        """
        rooms = self.store.remove_area(uid)
        for room_uid in rooms:
            self.graph.remove_room(room_uid)
            self.mismatches.pop(room_uid, None)
        if self.current_room in rooms:
            self._current_changed()
        else:
            self._current_changed(room=False)
            if uid in self.local_areas or any(r in self.local_rooms for r in rooms):
                self._provider_changed("local")
        return len(rooms)

    # rooms
    @AddAPI("room.add", description="add a room or update it, with change detection")
    def _api_room_add(self, room: dict[str, Any], accept: bool = False) -> bool:
        """Add a room or update it.

        @Yroom@w   = a dict with uid (required), name, area, terrain, x, y, z, flags (list),
                     details (dict) and optionally exits ({direction: touid})
        @Yaccept@w = True to take the update as it is: the area and the exit touids
                     replace the stored ones, the flags are written as given (none
                     given means none, except ignoreexits, which is kept) and no
                     room_mismatch is raised

        Name, terrain, coordinates and details are updated and reported when they
        differ. A stored area and the touid of an existing exit are kept when the update
        contradicts them, and reported in room_mismatch until the change is accepted. A
        new direction is added and reported. Exits missing from the update are kept, and
        an unexplored touid never overwrites a known one. An exit that already exists
        keeps its stored cost and requirement, only exit.add changes them. A room is not
        compared on its exits when the stored room or the update has the ignoreexits flag,
        so no exit is held or reported for it. A stored room keeps the flag when the
        update's flags leave it out. This function returns True when the room was stored.
        """
        uid = room.get("uid") if isinstance(room, dict) else None
        if uid is None or str(uid) == "":
            log_to([self.plugin_id], logging.WARNING, "_api_room_add: the room has no uid")
            return False
        room = {**room, "uid": str(uid)}
        uid = room["uid"]
        stored = self.store.get_room(uid)
        differences = room_differences(stored, self.store.exits_from(uid), room)
        written = dict(room)
        if stored is not None:
            if "flags" not in room and not accept:
                written["flags"] = list(stored["flags"])
            elif IGNORE_EXITS_FLAG in stored["flags"] and IGNORE_EXITS_FLAG not in room.get(
                "flags", []
            ):
                written["flags"] = [*room.get("flags", []), IGNORE_EXITS_FLAG]
            if not accept and stored.get("area"):
                written["area"] = stored["area"]
        held = (
            set()
            if accept
            else {d for d, (old, _new) in differences.get("exits", {}).items() if old is not None}
        )
        self.store.upsert_room(written)
        self.graph.set_room(uid, written.get("flags", []))
        for direction, touid in (room.get("exits") or {}).items():
            if str(direction) not in held:
                self._add_exit(uid, str(direction), str(touid), 1, None, keep_details=True)
        self._raise("room_changed", uid=uid, new=stored is None)
        self._room_touched(uid)
        if accept or not differences:
            self.mismatches.pop(uid, None)
            return True
        if "area" in differences or "exits" in differences:
            self.mismatches[uid] = room
        else:
            self.mismatches.pop(uid, None)
        self._raise("room_mismatch", uid=uid, differences=differences)
        return True

    @AddAPI("room.flag.add", description="add a flag to a room")
    def _api_room_flag_add(self, uid: str, flag: str) -> bool:
        """Add a flag to a room. This function returns False when the room is not stored."""
        room = self.store.get_room(uid)
        if room is None:
            return False
        flags = room["flags"] if flag in room["flags"] else [*room["flags"], flag]
        self.store.set_room_flags(uid, flags)
        self.graph.set_room(uid, flags)
        self._room_touched(uid)
        return True

    @AddAPI("room.flag.remove", description="remove a flag from a room")
    def _api_room_flag_remove(self, uid: str, flag: str) -> bool:
        """Remove a flag from a room. This function returns False when it was not set."""
        room = self.store.get_room(uid)
        if room is None or flag not in room["flags"]:
            return False
        flags = [f for f in room["flags"] if f != flag]
        self.store.set_room_flags(uid, flags)
        self.graph.set_room(uid, flags)
        self._room_touched(uid)
        return True

    @AddAPI("room.get", description="get a room with its exits and note")
    def _api_room_get(self, uid: str) -> dict[str, Any] | None:
        """Get a room, with ``exits`` as a list of dicts and its ``note``, or None."""
        room = self.store.get_room(uid)
        if room is None:
            return None
        room["exits"] = [e.to_dict() for e in self.store.exits_from(uid)]
        room["note"] = self.store.get_note(uid)
        return room

    @AddAPI("room.remove", description="remove a room, its exits and its note")
    def _api_room_remove(self, uid: str) -> bool:
        """Remove a room, the exits from and to it, and its note."""
        removed = self.store.remove_room(uid)
        self.graph.remove_room(uid)
        self.mismatches.pop(uid, None)
        if removed:
            self._room_touched(uid)
        return removed

    @AddAPI("room.list", description="list rooms by name, area and flag")
    def _api_room_list(
        self,
        name: str | None = None,
        area: str | None = None,
        flag: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """List rooms.

        @Yname@w    = a part of the room name, case-insensitive
        @Yarea@w    = the area uid
        @Yflag@w    = a flag the room has
        @Ylimit@w   = the most rooms to return
        """
        return self.store.list_rooms(name, area, flag, limit)

    @AddAPI("room.list.unexplored", description="list rooms with an unexplored exit")
    def _api_room_list_unexplored(self, area: str | None = None) -> list[dict[str, Any]]:
        """List rooms that have an exit whose touid is -1."""
        return self.store.unexplored(area)

    @AddAPI("room.current.get", description="get the room the character is in")
    def _api_room_current_get(self) -> str | None:
        """Get the uid of the current room, or None when it is not known."""
        return self.current_room

    @AddAPI("room.current.set", description="tell the mapper which room the character is in")
    def _api_room_current_set(self, uid: str) -> None:
        """Set the current room. A game plugin calls this on every arrival.

        This raises room_arrived, shows the room's note when the shownotes setting is
        on and gives the arrival to the walk, which sends its next step. It also publishes
        the uid as ``client.mapper.room.current`` for ``state:`` action conditions.
        """
        previous = self.current_room
        self.current_room = uid
        if self.destination is not None and self.destination.target == uid:
            # the movement is over: no leg of it is left for resume
            self.destination = self.goto_target = self.stopped_goto = None
        if self.goto_target is not None and self.goto_target.target == uid:
            self.goto_target = None
        if self.stopped_goto is not None and self.stopped_goto.target == uid:
            self.stopped_goto = None
        self._raise("room_arrived", uid=uid, previous=previous)
        self._current_changed()
        if self._setting("shownotes") and (note := self.store.get_note(uid)):
            SendDataDirectlyToClient(
                NetworkData([f"Note: {note}"], owner_id=self.plugin_id),
            )()
        self._handle_walk_update(self.walk.arrived(uid), uid)
        self.api("libs.state:state.value.set")(ROOM_CURRENT_STATE, str(uid))

    @AddAPI("room.current.clear", description="tell the mapper the room is not known")
    def _api_room_current_clear(self) -> bool:
        """Set the current room to unknown, for a game plugin that entered an unnumbered room.

        The published ``client.mapper.room.current`` is withdrawn and the ``room``, ``local``
        and ``area`` providers are told. No ``room_arrived`` is raised, as it names a room, and
        a walk or goto under way is left alone: a walk goes on when its step's destination is
        reached. This function returns True when a room was known, False when nothing changed.
        """
        if self.current_room is None:
            return False
        self._forget_room()
        return True

    def _forget_room(self) -> None:
        """Make the current room unknown, tell the providers and withdraw the published value."""
        self.current_room = None
        self._current_changed()
        self.api("libs.state:state.value.remove")(ROOM_CURRENT_STATE)

    # notes
    @AddAPI("room.note.set", description="set the note of a room")
    def _api_room_note_set(self, uid: str, text: str) -> bool:
        """Set the note of a room. This function returns True when the room exists."""
        if self.store.get_room(uid) is None:
            return False
        self.store.set_note(uid, text)
        self._local_touched(uid)
        return True

    @AddAPI("room.note.get", description="get the note of a room")
    def _api_room_note_get(self, uid: str) -> str | None:
        """Get the note of a room, or None."""
        return self.store.get_note(uid)

    @AddAPI("room.note.remove", description="remove the note of a room")
    def _api_room_note_remove(self, uid: str) -> bool:
        """Remove the note of a room. This function returns True when there was one."""
        removed = self.store.remove_note(uid)
        if removed:
            self._local_touched(uid)
        return removed

    @AddAPI("room.next.set", description="set the rooms the next command walks through")
    def _api_room_next_set(self, uids: list[str]) -> bool:
        """Replace the list ``next`` steps through, so a plugin that lists rooms can use it.

        @Yuids@w = the room uids, in the order ``next`` should walk them

        This function returns True when the list was set; ``next`` then starts at the
        first uid and ``next <index>`` counts from 1. An empty list, a list with an item
        that is not a non-empty string, or a value that is not a list or tuple is
        refused with a warning, returns False and keeps the previous list. The uids are
        not checked against the map: ``next`` reports a room it cannot reach when it
        walks to it.
        """
        if (
            not isinstance(uids, list | tuple)
            or not uids
            or not all(isinstance(uid, str) and uid for uid in uids)
        ):
            log_to(
                [self.plugin_id],
                logging.WARNING,
                "room.next.set needs a non-empty list of room uids, the list is kept",
            )
            return False
        self._find_seq += 1
        self.last_find = list(uids)
        self.last_find_next = 0
        return True

    # exits
    @AddAPI("exit.add", description="add an exit or update it")
    def _api_exit_add(
        self,
        fromuid: str,
        dir: str,
        touid: str = UNKNOWN_UID,
        cost: int = 1,
        requirement: Any = None,
    ) -> bool:
        """Add an exit or update the exit with the same room and direction.

        @Yfromuid@w       = the room uid, or ``*`` (portals) or ``**`` (recall)
        @Ydir@w           = the command that takes the exit
        @Ytouid@w         = the room it leads to, ``-1`` when not explored
        @Ycost@w          = the cost of taking the exit
        @Yrequirement@w   = a JSON-serialisable value for the requirement callback, or None

        An unexplored touid never overwrites a known one. This function returns True
        when the exit was stored.
        """
        added = self._add_exit(fromuid, dir, touid, cost, requirement, keep_details=False)
        if added:
            self._room_touched(str(fromuid))
        return added

    def _add_exit(
        self,
        fromuid: str,
        dir: str,
        touid: str,
        cost: int,
        requirement: Any,
        *,
        keep_details: bool,
    ) -> bool:
        """Validate and store an exit, see ``exit.add``.

        ``keep_details`` keeps the stored cost and requirement of an existing exit.
        """
        problem = exit_problem(fromuid, dir, cost, requirement)
        if problem == BAD_EXIT:
            log_to([self.plugin_id], logging.WARNING, "_api_exit_add: bad exit %r %r", fromuid, dir)
            return False
        if problem:
            log_to([self.plugin_id], logging.WARNING, "_api_exit_add: requirement is not JSON")
            return False
        stored = self.store.upsert_exit(
            Exit(str(fromuid), dir, str(touid), cost, requirement), keep_details=keep_details
        )
        self.graph.set_exit(stored)
        return True

    @AddAPI(
        "map.batch.add", description="write many areas, rooms, exits and notes in one transaction"
    )
    def _api_map_batch_add(
        self,
        areas: list[dict[str, Any]] | None = None,
        rooms: list[dict[str, Any]] | None = None,
        exits: list[dict[str, Any]] | None = None,
        notes: dict[str, str] | None = None,
        overwrite: bool = True,
    ) -> dict[str, int] | None:
        """Write areas, rooms, exits and notes in one transaction, then update the graph.

        @Yareas@w       = a list of area.add dicts (uid, name, flags, details)
        @Yrooms@w       = a list of room.add dicts, with optional exits ({direction: touid})
        @Yexits@w       = a list of dicts with fromuid, dir, touid, cost and requirement
        @Ynotes@w       = a dict of {room uid: text}, set only for a stored room
        @Yoverwrite@w   = True to replace what is stored as the per-item apis do,
                          False to fill gaps: a stored area is kept, a stored room only
                          gains missing flags, a stored exit keeps its cost and only
                          fills an unexplored touid or a missing requirement, and a
                          note is set only where there is none. With True, an exit
                          embedded in a room keeps its stored cost and requirement
                          as room.add does; an explicit exit replaces them

        An unexplored touid never overwrites a known one. A bad item is skipped and
        counted. A batch of more than BATCH_LIMIT rows (embedded exits included) is
        refused and nothing is written, so the caller sends slices and yields between
        them. No room_changed or room_mismatch is raised, one map_changed is raised when
        a row changed. sqlite3.Error propagates with nothing written.

        This function returns the counts (areas, rooms, new_rooms, exits, new_exits,
        notes, skipped), or None when the batch is over the limit.
        """
        total = count_rows(areas, rooms, exits, notes)
        if total > BATCH_LIMIT:
            log_to(
                [self.plugin_id],
                logging.WARNING,
                "_api_map_batch_add: %s rows is over the limit of %s, nothing written",
                total,
                BATCH_LIMIT,
            )
            return None
        result = self.store.write_batch(areas, rooms, exits, notes, overwrite)
        for uid, flags in result.room_flags.items():
            self.graph.set_room(uid, flags)
        for stored_exit in result.written_exits:
            self.graph.set_exit(stored_exit)
        if result.skipped:
            log_to(
                [self.plugin_id],
                logging.WARNING,
                "_api_map_batch_add: skipped %s bad items",
                result.skipped,
            )
        if result.changed():
            self._raise("map_changed", **result.counts())
            if self.current_room is not None:
                self._current_changed()
        return result.counts()

    @AddAPI("exit.remove", description="remove an exit")
    def _api_exit_remove(self, fromuid: str, dir: str) -> bool:
        """Remove an exit. This function returns True when it existed."""
        self.graph.remove_exit(fromuid, dir)
        removed = self.store.remove_exit(fromuid, dir)
        if removed:
            self._room_touched(fromuid)
        return removed

    @AddAPI("exit.list", description="list the exits of a room")
    def _api_exit_list(self, fromuid: str) -> list[dict[str, Any]]:
        """List the exits stored for a room or for ``*``/``**``, as dicts."""
        return [e.to_dict() for e in self.store.exits_from(fromuid)]

    # callbacks
    @AddAPI(
        "requirement.register", description="register the callback that checks exit requirements"
    )
    def _api_requirement_register(
        self, owner_id: str, callback: Callable[[Any, dict[str, Any]], bool]
    ) -> None:
        """Register the requirement callback.

        @Yowner_id@w   = the plugin id
        @Ycallback@w   = ``callback(requirement, exit_dict) -> bool``; True lets the path
                         use the exit. A callback that raises blocks the exit.

        It is asked once per distinct requirement and kind of exit (room exit, ``*`` or
        ``**``), with one exit of that kind, so it may answer each kind differently.

        The most recent registration is the active one.
        """
        self._register(self.requirement_callbacks, "requirement", owner_id, callback)

    @AddAPI("requirement.unregister", description="remove a requirement callback")
    def _api_requirement_unregister(self, owner_id: str) -> None:
        """Remove the requirement callback of an owner."""
        self.requirement_callbacks.pop(owner_id, None)

    @AddAPI("movement.register", description="register the callback that turns steps into commands")
    def _api_movement_register(
        self, owner_id: str, callback: Callable[[list[dict[str, Any]]], list[str]]
    ) -> None:
        """Register the movement callback.

        @Yowner_id@w   = the plugin id
        @Ycallback@w   = ``callback(steps) -> list of commands``, steps being exit dicts.
                         A callback that raises or returns bad data is replaced by the default,
                         which sends each step's direction. A walk passes one step; goto
                         passes the steps between two steps that have pre-step commands, so
                         the whole path when none has any after the first.

        The most recent registration is the active one.
        """
        self._register(self.movement_callbacks, "movement", owner_id, callback)

    @AddAPI("movement.unregister", description="remove a movement callback")
    def _api_movement_unregister(self, owner_id: str) -> None:
        """Remove the movement callback of an owner."""
        self.movement_callbacks.pop(owner_id, None)

    @AddAPI(
        "walk.step.register",
        description="register the callback that adds commands before a walk step",
    )
    def _api_walk_step_register(
        self, owner_id: str, callback: Callable[[dict[str, Any]], list[str]]
    ) -> None:
        """Register the pre-step callback.

        @Yowner_id@w   = the plugin id
        @Ycallback@w   = ``callback(step) -> list of commands``, step being an exit dict.
                         The commands are sent before the step's move, for example to open
                         a door. A callback that raises or returns bad data adds nothing.

        Walks call it for each step, and goto for each step of its path, sending a step's
        commands before that step's move. The retry of a refused step does not call it.
        The most recent registration is the active one.
        """
        self._register(self.step_callbacks, "step", owner_id, callback)

    @AddAPI("walk.step.unregister", description="remove a pre-step callback")
    def _api_walk_step_unregister(self, owner_id: str) -> None:
        """Remove the pre-step callback of an owner."""
        self.step_callbacks.pop(owner_id, None)

    @AddAPI(
        "exit.preference.register",
        description="register the callback that marks the exits a path search prefers on a tie",
    )
    def _api_exit_preference_register(
        self, owner_id: str, callback: Callable[[dict[str, Any]], bool]
    ) -> None:
        """Register the exit preference callback.

        @Yowner_id@w   = the plugin id
        @Ycallback@w   = ``callback(exit) -> bool``, exit being an exit dict. True marks the
                         exit as preferred. A callback that raises counts as not preferred.

        On an equal cost and step count, a preferred exit beats an exit from the same room
        to the same room that is not. A lower cost still wins. Only exits that share a
        destination with another exit from their room are asked. The most recent
        registration is the active one.
        """
        self._register(self.preference_callbacks, "preference", owner_id, callback)

    @AddAPI("exit.preference.unregister", description="remove an exit preference callback")
    def _api_exit_preference_unregister(self, owner_id: str) -> None:
        """Remove the exit preference callback of an owner."""
        self.preference_callbacks.pop(owner_id, None)

    @AddAPI(
        "exit.extra.register",
        description="register the callback that supplies assumed exits to a path search",
    )
    def _api_exit_extra_register(
        self,
        owner_id: str,
        factory: Callable[[dict[str, Any]], Callable[[str], Any] | None],
    ) -> None:
        """Register the factory of assumed exits.

        @Yowner_id@w   = the plugin id
        @Yfactory@w    = ``factory({"start", "target"}) -> provider or None``

        Rooms are stored only after the character has stood in them, so a search cannot
        cross cells never visited. The factory is called on the event loop once per
        search, and takes its snapshot of the data it needs then. The provider it
        returns runs in the search's worker thread, so it must be pure and thread-safe:
        no api, database or log calls, and it reads only that snapshot. ``provider(uid)``
        returns a list of ``{"dir", "touid", "cost"}`` (cost optional, default 1, an int
        of 0 or more). The ``touid`` must be the uid the MUD reports on arrival, since a
        walk compares it with the room the character enters. Leave out the exit of a
        cell that cannot be entered.

        An assumed exit costs its cost plus 1, and on an equal cost the path with fewer
        assumed steps wins. From a stored room, an assumed exit is used only where the
        room has a stored exit in the same direction to an unexplored room. Assumed exits
        are never stored. A factory or provider that raises, and a bad item, are logged
        once on the loop after the search. The most recent registration is the active one.
        """
        self._register(self.extra_callbacks, "extra exit", owner_id, factory)

    @AddAPI("exit.extra.unregister", description="remove an assumed exit factory")
    def _api_exit_extra_unregister(self, owner_id: str) -> None:
        """Remove the assumed exit factory of an owner."""
        self.extra_callbacks.pop(owner_id, None)

    @AddAPI("room.action.register", description="register an action on rooms for the web map")
    def _api_room_action_register(
        self,
        owner_id: str,
        name: str,
        label: str,
        callback: Callable[[str, dict[str, Any]], tuple[bool, str]],
        args: Any = (),
        current: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> bool:
        """Register a room action a web client can list and run.

        @Yowner_id@w   = the plugin id
        @Yname@w       = the action name, lower case letters, digits, ``_`` and ``-``
        @Ylabel@w      = the text the client shows
        @Ycallback@w   = ``callback(uid, args) -> (ok, message)``, synchronous; ``args`` holds
                         the checked values, omitted optional arguments left out
        @Yargs@w       = a list of ``{"name", "type" (exit, int, text or bool), "label",
                         "required", "min", "max"}``; at most one, required, ``exit`` argument
        @Ycurrent@w    = ``current(room) -> {arg: value}``, or ``{dir: {arg: value}}`` when the
                         action has an exit argument; the values the room has now

        Returns False, with a warning, when the action is refused: a bad spec, a built-in name
        or a name another owner holds. The same owner registering a name again replaces it.
        """
        try:
            self.room_actions.register(owner_id, name, label, callback, args, current)
        except ValueError as err:
            log_to(
                [self.plugin_id],
                logging.WARNING,
                "room action %s of %s refused: %s",
                name,
                owner_id,
                err,
            )
            return False
        return True

    @AddAPI("room.action.unregister", description="remove the room actions of an owner")
    def _api_room_action_unregister(self, owner_id: str) -> int:
        """Remove every room action of an owner; returns how many."""
        return self.room_actions.unregister(owner_id)

    @AddAPI("room.marker.register", description="register the callback that marks rooms on the map")
    def _api_room_marker_register(
        self, owner_id: str, callback: Callable[[dict[str, Any]], list[str]]
    ) -> None:
        """Register the room marker callback.

        @Yowner_id@w   = the plugin id
        @Ycallback@w   = ``callback(room) -> list of str``, room being a copy of the room dict.
                         The strings are drawn inside the room box on the area page. A callback
                         that raises or returns bad data gives the room no markers.

        The most recent registration is the active one.
        """
        self._register(self.marker_callbacks, "marker", owner_id, callback)

    @AddAPI("room.marker.unregister", description="remove a room marker callback")
    def _api_room_marker_unregister(self, owner_id: str) -> None:
        """Remove the room marker callback of an owner."""
        self.marker_callbacks.pop(owner_id, None)

    @AddAPI("room.kind.register", description="register the callback that gives rooms a kind")
    def _api_room_kind_register(
        self, owner_id: str, callback: Callable[[dict[str, Any]], str | None]
    ) -> None:
        """Register the room kind callback.

        @Yowner_id@w   = the plugin id
        @Ycallback@w   = ``callback(room) -> str or None``, room being a copy of the room dict.
                         The kind is one word of 1 to 32 characters, such as ``shop``, that a
                         map window draws as a fill. None or an empty string means no kind. A
                         callback that raises, or returns anything else, gives the room no kind.

        The most recent registration is the active one. The ``local`` data is sent again.
        """
        self._register(self.kind_callbacks, "kind", owner_id, callback)
        self._provider_changed("local")

    @AddAPI("room.kind.unregister", description="remove a room kind callback")
    def _api_room_kind_unregister(self, owner_id: str) -> None:
        """Remove the room kind callback of an owner. The ``local`` data is sent again."""
        if self.kind_callbacks.pop(owner_id, None) is not None:
            self._provider_changed("local")

    @AddAPI("terrain.color.register", description="register the terrain colours of the area map")
    def _api_terrain_color_register(self, owner_id: str, colors: Any) -> None:
        """Register the terrain colours.

        @Yowner_id@w   = the plugin id
        @Ycolors@w     = ``{terrain: "#rgb" or "#rrggbb"}``; a terrain without a colour gets a
                         stable fallback colour. Invalid colours are dropped with a warning.

        The most recent registration is the active one.
        """
        if not isinstance(colors, Mapping):
            log_to(
                [self.plugin_id],
                logging.WARNING,
                "terrain colours of %s are not a mapping, ignored",
                owner_id,
            )
            return
        valid = {str(t): c for t, c in colors.items() if valid_color(c)}
        if len(valid) != len(colors):
            log_to(
                [self.plugin_id],
                logging.WARNING,
                "terrain colours of %s: %d invalid colours dropped",
                owner_id,
                len(colors) - len(valid),
            )
        self._register(self.terrain_color_maps, "terrain colour", owner_id, valid)

    @AddAPI("terrain.color.unregister", description="remove a terrain colour map")
    def _api_terrain_color_unregister(self, owner_id: str) -> None:
        """Remove the terrain colours of an owner."""
        self.terrain_color_maps.pop(owner_id, None)

    @AddAPI("character.running.set", description="tell the mapper the character runs or stopped")
    def _api_character_running_set(self, owner_id: str, running: bool) -> bool:
        """Tell the mapper whether the game says the character is running.

        @Yowner_id@w   = the plugin id
        @Yrunning@w    = True while the game reports running, False when it does not

        Call it on every status change; a repeat is ignored. This function returns True when
        the report started a new run, and the ``run`` data provider is then raised. It returns
        False for a repeat, a stop, and a start the mapper already counted as part of its own
        goto or walk. Unloading the owner, or a MUD disconnect, drops its report and raises
        nothing.

        While any plugin reports running, ``stop`` and the web request ``stop`` have something
        to stop. They do not change the report, so send False when the game stops.

        While a plugin has registered with ``goto.end.register``, every start between a goto's
        start and its end is part of that goto, and starts during a walk are part of the walk.
        """
        walking = self.walk.state in (SEARCHING, WALKING)
        moving = self.goto_target is not None or walking
        if not self.runs.set_running(owner_id, running, moving=moving, walking=walking):
            return False
        self._provider_changed("run")
        return True

    @AddAPI("goto.end.register", description="register that a plugin reports the end of each goto")
    def _api_goto_end_register(self, owner_id: str) -> None:
        """Register that a plugin reports the end of every goto sent from now on.

        @Yowner_id@w   = the plugin id

        A goto is then one run, however many stretches the game reports, until
        ``goto.end.set`` is called with its ``walk_id``. A goto already under way is not waited
        for. Unregistering or unloading the plugin ends any wait.
        """
        self.runs.register(owner_id)

    @AddAPI("goto.end.unregister", description="remove a plugin that reports the end of gotos")
    def _api_goto_end_unregister(self, owner_id: str) -> None:
        """Remove the registration of an owner; a wait for its report ends."""
        self.runs.unregister(owner_id)

    @AddAPI("goto.end.set", description="tell the mapper the commands of a goto were carried out")
    def _api_goto_end_set(self, owner_id: str, walk_id: int) -> bool:
        """Tell the mapper that the game carried out every command of a goto.

        @Yowner_id@w   = the plugin id, registered with ``goto.end.register``
        @Ywalk_id@w    = the ``walk_id`` of the goto, from the ``goto_started`` event

        Returns True when it ended the goto that is under way. It returns False for an owner
        that is not registered, a repeat, an older goto, a walk and an unknown id. A running
        report after the end is a new run. It never raises ``run``.
        """
        return self.runs.finished(owner_id, walk_id)

    @AddAPI("travel.set", description="tell the mapper a plugin is moving the character itself")
    def _api_travel_set(self, owner_id: str, label: str) -> bool:
        """Tell the mapper that a plugin is moving the character itself.

        @Yowner_id@w   = the plugin id
        @Ylabel@w      = what the movement is, such as ``speedwalk to Example Town``; 1 to 200
                         printable characters. ``stop`` answers ``<label> stopped``.

        While it is recorded, ``stop`` and the web request ``stop`` name it, forget it and raise
        travel_stopped with it in ``plugins``; the plugin then ends its movement. A new goto or
        walk leaves it. Unloading the owner, or a MUD disconnect, drops it and raises nothing.

        Returns True when recorded; the same owner setting again replaces its label and keeps
        its place. Returns False, with a warning, for a bad label, keeping an earlier record.
        """
        if not isinstance(label, str) or not 1 <= len(label) <= 200 or not label.isprintable():
            log_to(
                [self.plugin_id],
                logging.WARNING,
                "movement of %s refused: the label must be 1 to 200 printable characters",
                owner_id,
            )
            return False
        self.travels[owner_id] = label
        return True

    @AddAPI("travel.clear", description="tell the mapper a plugin's own movement is over")
    def _api_travel_clear(self, owner_id: str) -> bool:
        """Forget the movement recorded with ``travel.set``.

        @Yowner_id@w   = the plugin id

        Returns True when a movement was recorded, else False, such as after ``stop``. Nothing
        is raised.
        """
        return self.travels.pop(owner_id, None) is not None

    @AddAPI("travel.destination.set", description="name the room the movement under way is for")
    def _api_travel_destination_set(
        self, uid: str, portals: bool = True, recalls: bool = True
    ) -> bool:
        """Name the room the movement under way is for, when it gets there in several legs.

        @Yuid@w     = the room uid the movement is for
        @Yportals@w = use the exits from ``*``, default True
        @Yrecalls@w = use the exits from ``**``, default True

        ``resume`` then goes to this room with these options, before a goto, a stopped goto or
        a walk; typed while a walk is active or a ``travel.set`` movement is recorded, it first
        stops them as ``stop`` does. ``where`` with no room names it. It is forgotten when the
        room is reached, when a newer goto or walk is started and on a MUD disconnect, so call
        this after the ``goto.start`` or ``walk.start`` of a leg. The newest call wins.

        It sends nothing and raises nothing. Returns True when stored, and False, changing
        nothing, for a room that is not in the map and for the current room.
        """
        if uid == self.current_room or self.store.get_room(uid) is None:
            return False
        self.destination = self.last_destination = GotoTarget(uid, portals, recalls)
        return True

    @AddAPI("travel.hold.register", description="register the callback that may hold a new run")
    def _api_travel_hold_register(
        self, owner_id: str, callback: Callable[[dict[str, Any]], bool]
    ) -> None:
        """Register the callback that is asked about each new goto and walk.

        @Yowner_id@w   = the plugin id
        @Ycallback@w   = ``callback(request) -> bool``, ``request`` being ``{"hold_id": int,
                         "kind": "goto" or "walk", "target": uid}``. True holds the request
                         until ``travel.hold.finish``; False searches its path at once, as a
                         callback that raises or returns anything else does.

        It is asked before the path is searched, by the commands, ``resume``, the web requests,
        ``goto.start``, ``walk.start`` and ``walk.restart``, not for a reroute or a detour.
        The mapper has no timeout for a held request. A newer goto or walk, ``stop``,
        ``walk.clear`` (a held walk only), a MUD disconnect and unregistering drop it.

        The most recent registration is the active one.
        """
        self._register(self.hold_callbacks, "hold", owner_id, callback)

    @AddAPI("travel.hold.unregister", description="remove a hold callback")
    def _api_travel_hold_unregister(self, owner_id: str) -> None:
        """Remove the hold callback of an owner and drop a goto or walk it holds.

        A dropped walk raises walk_failed and a dropped goto goto_failed, each with the reason
        ``hold ended``. The client is told for a goto and for a walk from a command or web
        request.
        """
        self.hold_callbacks.pop(owner_id, None)
        hold = self._hold
        if hold is not None and hold.owner_id == owner_id:
            self._hold = None
            self._hold_drop(hold, "hold ended", tell=hold.report)

    @AddAPI("travel.hold.finish", description="release or drop a held goto or walk")
    def _api_travel_hold_finish(self, owner_id: str, hold_id: int, go: bool = True) -> bool:
        """End a hold.

        @Yowner_id@w   = the plugin id that holds the request
        @Yhold_id@w    = the ``hold_id`` the callback got
        @Ygo@w         = True, the default, searches the path from the current room now;
                         False drops the request

        A dropped walk raises walk_failed with the reason ``dropped``; a dropped goto says
        and raises nothing. Returns True when it ended the hold, and False for another owner,
        an id that is no longer held and a second call. When the current room is not known at
        release, a goto tells the client and raises goto_failed, and a walk stops with
        walk_failed, each with the reason ``current room unknown``.
        """
        hold = self._hold
        if hold is None or hold.owner_id != owner_id or hold.hold_id != hold_id:
            return False
        self._hold = None
        if go:
            hold.start()
        else:
            self._hold_drop(hold, "dropped", tell=False)
        return True

    def _room_markers(self, room: dict[str, Any]) -> list[str]:
        """Ask the marker callback for a room's markers; a bad callback gives none."""
        callback = self._active(self.marker_callbacks)
        if callback is None:
            return []
        try:
            result = callback(dict(room))
            if isinstance(result, list) and all(isinstance(m, str) for m in result):
                return list(result)
            raise TypeError("the marker callback must return a list of str")
        except Exception:
            log_to(
                [self.plugin_id],
                logging.ERROR,
                "marker callback failed for room %s, no markers",
                room.get("uid"),
                exc_info=True,
            )
            return []

    def _room_kinds(self, rooms: list[dict[str, Any]]) -> dict[str, str]:
        """Ask the kind callback for the kind of each room; a bad answer gives none.

        One error is logged per call, for the first room that failed.
        """
        callback = self._active(self.kind_callbacks)
        if callback is None:
            return {}
        kinds: dict[str, str] = {}
        failed: str | None = None
        for room in rooms:
            try:
                result = callback(dict(room))
            except Exception:
                if failed is None:
                    failed = room["uid"]
                    log_to(
                        [self.plugin_id],
                        logging.ERROR,
                        "kind callback failed for room %s, no kind",
                        failed,
                        exc_info=True,
                    )
                continue
            if result is None or result == "":
                continue
            kind = valid_kind(result)
            if kind is None:
                if failed is None:
                    failed = room["uid"]
                    log_to(
                        [self.plugin_id],
                        logging.ERROR,
                        "kind callback returned a bad kind for room %s, no kind",
                        failed,
                    )
                continue
            kinds[room["uid"]] = kind
        return kinds

    @RegisterToEvent(event_name="ev_{plugin_id}_var_localdepth_modified")
    def _eventcb_localdepth_modified(self) -> None:
        """The local map depth changed, so the local map the clients show is stale."""
        self._provider_changed("local")

    @RegisterToEvent(event_name="ev_{plugin_id}_var_daily_backup_modified")
    def _eventcb_daily_backup_modified(self) -> None:
        """The daily backup was turned on or off: enable or disable its timer."""
        self.api("plugins.core.timers:timer.toggle")(
            BACKUP_TIMER, bool(self._setting("daily_backup"))
        )

    @RegisterToEvent(event_name="ev_plugin_unloaded")
    def _eventcb_plugin_unloaded(self) -> None:
        """A plugin was unloaded, drop its callbacks."""
        if event_record := self.api("plugins.core.events:event.current.record.get")():
            owner = event_record["plugin_id"]
            self.requirement_callbacks.pop(owner, None)
            self.movement_callbacks.pop(owner, None)
            self.marker_callbacks.pop(owner, None)
            if self.kind_callbacks.pop(owner, None) is not None:
                self._provider_changed("local")
            self.step_callbacks.pop(owner, None)
            self.preference_callbacks.pop(owner, None)
            self.extra_callbacks.pop(owner, None)
            self.terrain_color_maps.pop(owner, None)
            self.room_actions.unregister(owner)
            self.runs.drop(owner)
            self.travels.pop(owner, None)
            self._api_travel_hold_unregister(owner)

    @RegisterToEvent(event_name="ev_libs.net.mud_muddisconnect")
    def _eventcb_disconnect(self) -> None:
        """The MUD connection closed: stop the walk and goto, forget the room and withdraw it."""
        self._hold = None
        self._halt_walk("disconnected")
        self._cancel_goto_search()
        self.goto_target = None
        self.stopped_goto = None
        self.destination = None
        self.last_destination = None
        self.runs.clear_running()
        self.travels.clear()
        self._forget_room()

    # paths
    def _ask(self, callback: Callable[[Any, dict[str, Any]], bool], exit_: Exit) -> bool:
        """Ask the requirement callback about an exit; a callback that raises blocks it."""
        try:
            return bool(callback(exit_.requirement, exit_.to_dict()))
        except Exception:
            log_to(
                [self.plugin_id],
                logging.ERROR,
                "requirement callback failed for %s, the exit is blocked",
                requirement_key(exit_.requirement),
                exc_info=True,
            )
            return False

    def _allowed(self) -> Callable[[Exit], bool]:
        """Build the exit filter for one search.

        The callback is asked once per distinct requirement and kind of exit (``verdict_key``).
        """
        callback = self._active(self.requirement_callbacks)
        memo: dict[tuple[str, str], bool] = {}

        def allowed(exit_: Exit) -> bool:
            if exit_.requirement is None or callback is None:
                return True
            key = verdict_key(exit_)
            if key not in memo:
                memo[key] = self._ask(callback, exit_)
            return memo[key]

        return allowed

    def _prejudged(self) -> Callable[[Exit], bool]:
        """Ask the callback about every requirement in the map, here on the loop.

        It is asked once for each kind of exit that carries the requirement (``verdict_key``).

        The filter returned only looks the answers up, so a worker thread can use it.
        """
        callback = self._active(self.requirement_callbacks)
        if callback is None:
            return lambda _exit: True
        verdicts = {
            key: self._ask(callback, sample) for key, sample in self.graph.requirements().items()
        }

        def allowed(exit_: Exit) -> bool:
            if exit_.requirement is None:
                return True
            return verdicts.get(verdict_key(exit_), False)

        return allowed

    def _preferred(self, view: MapGraph) -> Callable[[Exit], bool] | None:
        """Ask the preference callback about the parallel exits, here on the loop.

        The lookup returned only reads the answers, so a worker thread can use it.
        """
        callback = self._active(self.preference_callbacks)
        if callback is None:
            return None
        keys: set[tuple[str, str]] = set()
        for exit_ in view.parallel_exits():
            try:
                if callback(exit_.to_dict()):
                    keys.add((exit_.fromuid, exit_.dir))
            except Exception:
                log_to(
                    [self.plugin_id],
                    logging.ERROR,
                    "preference callback failed for %s %s, the exit is not preferred",
                    exit_.fromuid,
                    exit_.dir,
                    exc_info=True,
                )
        preferred_keys = frozenset(keys)
        return lambda exit_: (exit_.fromuid, exit_.dir) in preferred_keys

    def _assumed(self, start: str, target: str) -> AssumedExits | None:
        """Ask the assumed exit factory for a provider, here on the loop."""
        factory = self._active(self.extra_callbacks)
        if factory is None:
            return None
        try:
            provider = factory({"start": start, "target": target})
        except Exception:
            log_to(
                [self.plugin_id],
                logging.ERROR,
                "assumed exit factory failed, searching without assumed exits",
                exc_info=True,
            )
            return None
        if provider is None:
            return None
        if not callable(provider):
            log_to(
                [self.plugin_id],
                logging.ERROR,
                "assumed exit factory returned a provider that is not callable, ignored",
            )
            return None
        return AssumedExits(provider)

    def _report_assumed(self, assumed: AssumedExits | None) -> None:
        """Log what went wrong in the provider during a search, here on the loop."""
        if assumed is None:
            return
        if assumed.error is not None:
            log_to(
                [self.plugin_id],
                logging.ERROR,
                "assumed exit provider failed, its exits were skipped",
                exc_info=(type(assumed.error), assumed.error, assumed.error.__traceback__),
            )
        if assumed.bad:
            log_to(
                [self.plugin_id],
                logging.ERROR,
                "assumed exit provider gave %d bad exits, they were skipped",
                assumed.bad,
            )

    def _in_thread(
        self,
        work: Callable[[], Any],
        done: Callable[[Any, Exception | None], None],
        name: str,
    ) -> None:
        """Run ``work`` in a worker thread, then ``done(result, error)`` on the loop."""
        self.api("libs.asynch:task.add")(
            self._run_in_thread(work, done, self._unload_token), f"{self.plugin_id}:{name}"
        )

    async def _run_in_thread(
        self,
        work: Callable[[], Any],
        done: Callable[[Any, Exception | None], None],
        unload_token: int,
    ) -> None:
        """Await the worker, then hand its result or error to ``done``."""
        result: Any = None
        error: Exception | None = None
        try:
            result = await asyncio.to_thread(work)
        except Exception as exc:
            error = exc
            log_to([self.plugin_id], logging.ERROR, "path search failed", exc_info=True)
        if unload_token != self._unload_token:
            return
        try:
            done(result, error)
        except Exception:
            log_to([self.plugin_id], logging.ERROR, "path search completion failed", exc_info=True)

    def _search(
        self,
        start: str,
        target: str,
        done: Callable[[Any, Exception | None], None],
        name: str,
        *,
        portals: bool = True,
        recalls: bool = True,
        blocked: frozenset[tuple[str, str]] = frozenset(),
    ) -> None:
        """Search a frozen view of the graph in a worker thread.

        ``blocked`` holds ``(fromuid, dir)`` pairs the path must not use.
        """
        view = self.graph.freeze()
        prejudged = self._prejudged()

        def allowed(exit_: Exit) -> bool:
            return (exit_.fromuid, exit_.dir) not in blocked and prejudged(exit_)

        depth = int(self._setting("maxdepth"))
        assumed = self._assumed(start, target)

        def finished(result: Any, error: Exception | None) -> None:
            self._report_assumed(assumed)
            done(result, error)

        work = partial(
            find_path,
            view,
            start,
            target,
            max_depth=depth,
            allowed=allowed,
            portals=portals,
            recalls=recalls,
            preferred=self._preferred(view),
            assumed=assumed,
        )
        self._in_thread(work, finished, name)

    def _tell(self, lines: list[str]) -> None:
        """Send lines to the client."""
        SendDataDirectlyToClient(NetworkData(lines, owner_id=self.plugin_id))()

    def _find(
        self,
        start: str,
        target: str,
        max_depth: int | None = None,
        portals: bool = True,
        recalls: bool = True,
    ) -> Any:
        """Run the pathfinder and return a PathResult or None."""
        depth = int(self._setting("maxdepth")) if max_depth is None else max_depth
        assumed = self._assumed(start, target)
        result = find_path(
            self.graph,
            start,
            target,
            max_depth=depth,
            allowed=self._allowed(),
            portals=portals,
            recalls=recalls,
            preferred=self._preferred(self.graph),
            assumed=assumed,
        )
        self._report_assumed(assumed)
        return result

    @AddAPI("path.get", description="find the cheapest path between two rooms")
    def _api_path_get(
        self,
        start: str,
        target: str,
        max_depth: int | None = None,
        portals: bool = True,
        recalls: bool = True,
    ) -> dict[str, Any] | None:
        """Find the cheapest path.

        @Ystart@w       = the room uid to start from
        @Ytarget@w      = the room uid to reach
        @Ymax_depth@w   = the most steps, default the maxdepth setting
        @Yportals@w     = use the exits from ``*``, default True
        @Yrecalls@w     = use the exits from ``**``, default True

        This function returns ``{"start", "target", "cost", "steps"}`` with each step a dict
        of fromuid, touid, dir, cost and requirement (and ``assumed`` True for a step an
        adapter supplied through exit.extra.register), or None when the target cannot be
        reached. The search runs on the event loop, so a long one stalls it; walks and
        commands search in a worker thread instead.
        """
        result = self._find(start, target, max_depth, portals, recalls)
        if result is None:
            return None
        return {
            "start": start,
            "target": target,
            "cost": result.cost,
            "steps": [step.to_dict() for step in result.steps],
        }

    # moving
    def _move_commands(self, steps: list[Exit]) -> list[str]:
        """Turn steps into commands with the movement callback, or their directions."""
        default = [step.dir for step in steps]
        if callback := self._active(self.movement_callbacks):
            try:
                result = callback([{**step.to_dict(), "walk_id": self._walk_id} for step in steps])
                if isinstance(result, list) and all(isinstance(c, str) for c in result):
                    return list(result)
                raise TypeError("the movement callback must return a list of str")
            except Exception:
                log_to(
                    [self.plugin_id],
                    logging.ERROR,
                    "movement callback failed, sending the directions",
                    exc_info=True,
                )
        return default

    def _send_commands(self, commands: list[str]) -> None:
        """Send commands to the MUD."""
        for command in commands:
            SendDataDirectlyToMud(NetworkData(command, owner_id=f"{self.plugin_id}:walk"))()

    def _send_steps(self, steps: list[Exit], before: list[str] | None = None) -> list[str]:
        """Turn steps into commands with the movement callback and send them to the MUD.

        ``before`` holds commands sent ahead of the moves; they are part of the result.
        """
        commands = [*(before or []), *self._move_commands(steps)]
        self._send_commands(commands)
        return commands

    def _goto_commands(self, steps: list[Exit]) -> list[str]:
        """Build the commands of a goto: each step's pre-step commands, then its move.

        The movement callback's output does not line up with steps, so the path is split
        into runs. A run starts at the first step and at each later step that has pre-step
        commands; it sends them, then the movement callback's output for the run's steps.
        Every run shares one new ``walk_id``, which the callbacks get in each step dict.
        """
        self._walk_id += 1
        commands: list[str] = []
        run: list[Exit] = []
        before: list[str] = []
        for step in steps:
            extras = self._pre_step_commands(step)
            if run and extras:
                commands.extend([*before, *self._move_commands(run)])
                run, before = [], []
            if not run:
                before = extras
            run.append(step)
        if run:
            commands.extend([*before, *self._move_commands(run)])
        return commands

    def _fail(self, target: str | None, reason: str, *, reported: bool = False) -> None:
        """Raise walk_failed."""
        self._raise(
            "walk_failed",
            target=target,
            reason=reason,
            uid=self.current_room,
            reported=reported,
        )

    def _fail_goto(
        self,
        target: str,
        start: str | None,
        reason: str,
        line: str,
        *,
        portals: bool,
        recalls: bool,
    ) -> None:
        """Tell the client that a goto sent nothing, then raise goto_failed.

        The event is last, so a handler may start a new run and its lines follow this one.
        """
        self._tell([line])
        self._raise(
            "goto_failed",
            target=target,
            start=start,
            reason=reason,
            portals=portals,
            recalls=recalls,
            reported=True,
        )

    def _halt_walk(self, reason: str) -> bool:
        """Stop an active walk, raising walk_failed; True when one was active."""
        target = self.walk.target
        if not self.walk.stop():
            return False
        if self._hold is not None and self._hold.kind == "walk" and self._hold.waiting:
            self._hold = None
        self._fail(target, reason)
        return True

    def _travel_stopped(
        self,
        reason: str,
        *,
        goto: str | None = None,
        goto_search: str | None = None,
        walk: str | None = None,
        walk_search: str | None = None,
        plugins: dict[str, str] | None = None,
        game_run: bool = False,
    ) -> None:
        """Raise travel_stopped with what was stopped."""
        self._raise(
            "travel_stopped",
            goto=goto,
            goto_search=goto_search,
            walk=walk,
            walk_search=walk_search,
            reason=reason,
            plugins=plugins or {},
            game_run=game_run,
        )

    def _pre_step_commands(self, step: Exit) -> list[str]:
        """Ask the pre-step callback for commands to send before a walk step's move."""
        callback = self._active(self.step_callbacks)
        if callback is None:
            return []
        try:
            result = callback({**step.to_dict(), "walk_id": self._walk_id})
            if isinstance(result, list) and all(isinstance(c, str) for c in result):
                return list(result)
            raise TypeError("the step callback must return a list of str")
        except Exception:
            log_to(
                [self.plugin_id],
                logging.ERROR,
                "step callback failed, sending the move alone",
                exc_info=True,
            )
            return []

    def _send_walk_step(self, step: Exit, before: list[str] | None = None) -> None:
        """Send one walk step and raise walk_step.

        ``before`` replaces the pre-step callback, as in the retry of a refused step.
        """
        extras = self._pre_step_commands(step) if before is None else before
        commands = self._send_steps([step], extras)
        self._raise("walk_step", index=self.walk.index, step=step.to_dict(), commands=commands)

    def _handle_walk_update(self, update: WalkUpdate, uid: str) -> None:
        """Act on what an arrival did to the walk."""
        if update.kind == "step" and update.step is not None:
            self._send_walk_step(update.step)
        elif update.kind == "done":
            self._raise("walk_done", target=self.walk.target)
        elif update.kind == "unexpected":
            step = self.walk.current_step()
            if step is not None and step.assumed:
                self.walk.block(step)
            self._reroute(uid)

    def _reroute(self, uid: str) -> None:
        """The character is in a room the walk did not expect."""
        target = self.walk.target
        if target is not None and self._setting("reroute") and self.walk.reroutes < MAX_REROUTES:
            self._begin_walk(
                target,
                uid,
                "reroute",
                False,
                portals=self.walk.portals,
                recalls=self.walk.recalls,
            )
            return
        self.walk.stop()
        self._fail(target, "unexpected room")

    def _detour(self, step: Exit) -> None:
        """A step's exit is blocked: search around it from the current room."""
        self.walk.block(step)
        target = self.walk.target
        start = self.current_room
        if start is None:
            self.walk.stop()
            self._fail(target, "current room unknown")
        elif target is not None and self._setting("reroute") and self.walk.reroutes < MAX_REROUTES:
            self._begin_walk(
                target,
                start,
                "detour",
                False,
                portals=self.walk.portals,
                recalls=self.walk.recalls,
            )
        else:
            self.walk.stop()
            self._fail(target, "blocked exit")

    def _hold_ask(
        self,
        kind: Literal["goto", "walk"],
        target: str,
        report: bool,
        start: Callable[[], None],
        wait: Callable[[], None] | None = None,
        *,
        portals: bool,
        recalls: bool,
    ) -> None:
        """Ask the hold callback about a new goto or walk, else call ``start`` at once.

        ``wait`` is called when the request is held. The callback and the event handlers may
        finish, stop or replace the request; nothing more is done with it then.
        """
        if not self.hold_callbacks:
            start()
            return
        owner_id, callback = next(reversed(self.hold_callbacks.items()))
        self._hold_id += 1
        hold = _Hold(self._hold_id, owner_id, kind, target, report, start, portals, recalls)
        old, self._hold = self._hold, hold
        if kind == "walk":
            # a goto still searching could send its path while the walk is held
            self._cancel_goto_search()
        if old is not None and old.kind == "walk" and old.waiting:
            self.walk.stop()
            if kind == "goto":
                self._fail(old.target, "replaced")
        if self._hold is not hold:
            return
        held = False
        try:
            answer: Any = callback({"hold_id": hold.hold_id, "kind": kind, "target": target})
            if not isinstance(answer, bool):
                raise TypeError("the hold callback must return a bool")
            held = answer
        except Exception:
            log_to(
                [self.plugin_id],
                logging.ERROR,
                "hold callback failed, searching the path now",
                exc_info=True,
            )
        if self._hold is not hold:
            return
        if held:
            hold.waiting = True
            if wait is not None:
                wait()
        else:
            self._hold = None
            start()

    def _hold_drop(self, hold: _Hold, reason: str, *, tell: bool) -> None:
        """Drop a request already taken out of ``_hold``; nothing is sent.

        A walk not yet waiting is still in its callback, so the walk before it is left alone.
        A goto dropped with ``tell`` raises goto_failed; without it nothing is raised.
        """
        if hold.kind == "goto":
            self._cancel_goto_search()
            if tell:
                self._fail_goto(
                    hold.target,
                    None,
                    reason,
                    f"not going to {hold.target}: {reason}",
                    portals=hold.portals,
                    recalls=hold.recalls,
                )
            return
        if hold.waiting:
            self.walk.stop()
        self._fail(hold.target, reason, reported=tell)
        if tell:
            self._tell([f"could not walk to {hold.target}: {reason}"])

    def _walk_wait(self, target: str, portals: bool, recalls: bool) -> None:
        """Show a held walk as searching, so that arrivals send nothing."""
        self._search_token += 1
        self.walk.searching(target, self.current_room or "", portals=portals, recalls=recalls)

    def _walk_launch(
        self, target: str, mode: str, report: bool, portals: bool, recalls: bool
    ) -> None:
        """Search the path of a new or restarted walk from the current room."""
        start = self.current_room
        if start is None:
            # only after a hold: keep the target, so that the walk can be resumed
            self._walk_wait(target, portals, recalls)
            self.walk.stop()
            self._fail(target, "current room unknown", reported=report)
            if report:
                self._tell([f"could not walk to {target}: current room unknown"])
            return
        self._walk_id += 1
        self.walk.unblock_all()
        self._begin_walk(target, start, mode, report, portals=portals, recalls=recalls)

    def _begin_walk(
        self,
        target: str,
        start: str,
        mode: str,
        report: bool,
        *,
        portals: bool = True,
        recalls: bool = True,
    ) -> None:
        """Put the walk in the searching state and search in a worker thread."""
        self._search_token += 1
        token = self._search_token
        self.walk.searching(target, start, portals=portals, recalls=recalls)
        self._search(
            start,
            target,
            partial(self._walk_found, token, mode, start, target, report),
            "walk",
            portals=portals,
            recalls=recalls,
            blocked=frozenset(self.walk.blocked),
        )

    def _walk_found(
        self,
        token: int,
        mode: str,
        start: str,
        target: str,
        report: bool,
        result: Any,
        error: Exception | None,
    ) -> None:
        """Act on the result of a walk search, unless the walk moved on meanwhile."""
        if token != self._search_token or self.walk.state != SEARCHING:
            return
        reason = ""
        if error is not None:
            reason = "search failed"
        elif self.current_room != start:
            reason = "moved during search"
        elif result is None:
            reason = {
                "reroute": "unexpected room",
                "detour": "no route around blocked exit",
            }.get(mode, "no path")
        if reason:
            if reason == "no path" and mode == "start":
                self.walk.finish()
            else:
                self.walk.stop()
            self._fail(target, reason, reported=report)
            if report:
                self._tell([f"could not walk to {target}: {reason}"])
            return
        steps: list[Exit] = result.steps
        if mode in ("reroute", "detour"):
            if not steps:
                self.walk.finish()
                self._raise("walk_done", target=target)
                return
            self.walk.reroute(steps, start)
            self._send_walk_step(steps[0])
            return
        if mode == "start":
            self.walk.start(target, steps, start)
        else:
            self.walk.restart(steps, start)
        if report:
            self._tell([f"walking to {target}"])
        if steps:
            self._run_started()
        self._raise("walk_started", target=target, steps=[s.to_dict() for s in steps])
        if not steps:
            self.walk.finish()
            self._raise("walk_done", target=target)
        else:
            self._send_walk_step(steps[0])

    def _start_walk(
        self, target: str, report: bool, *, portals: bool = True, recalls: bool = True
    ) -> bool:
        """Start a walk from the current room: search its path now, or when it is released."""
        if self.current_room is None:
            self._fail(target, "current room unknown")
            return False
        self.goto_target = None
        self.stopped_goto = None
        self.destination = None
        self.last_destination = GotoTarget(target, portals, recalls)
        self._hold_ask(
            "walk",
            target,
            report,
            partial(self._walk_launch, target, "start", report, portals, recalls),
            partial(self._walk_wait, target, portals, recalls),
            portals=portals,
            recalls=recalls,
        )
        return True

    def _restart_walk(self, report: bool, *, stalled: bool = False) -> bool:
        """Start the search for resuming a stopped walk, with ``stalled`` also a walking one."""
        target = self.walk.target
        ready = self.walk.can_resume() if stalled else self.walk.can_restart()
        if not ready or target is None:
            return False
        if self.current_room is None:
            self._fail(target, "current room unknown")
            return False
        self.stopped_goto = None
        self.destination = None
        portals, recalls = self.walk.portals, self.walk.recalls
        self._hold_ask(
            "walk",
            target,
            report,
            partial(self._walk_launch, target, "restart", report, portals, recalls),
            partial(self._walk_wait, target, portals, recalls),
            portals=portals,
            recalls=recalls,
        )
        return True

    @AddAPI("walk.start", description="walk to a room one step at a time")
    def _api_walk_start(self, target: str, portals: bool = True, recalls: bool = True) -> bool:
        """Start a walk from the current room.

        @Ytarget@w   = the room uid to reach
        @Yportals@w  = use the exits from ``*``, default True
        @Yrecalls@w  = use the exits from ``**``, default True

        The walk keeps ``portals`` and ``recalls`` for its reroutes and walk.restart.

        The path is searched in a worker thread. This function returns True once the search
        has started and the walk is ``searching``; walk_started follows when the path is
        found, and walk_failed with the reason ``no path`` when there is none. Each step is
        sent when the previous one is confirmed by room.current.set. This function returns
        False, raising walk_failed, when the current room is not known.

        A plugin registered with travel.hold.register may hold the walk first. This function
        still returns True; the walk is ``searching`` and the path is searched on release.
        """
        return self._start_walk(target, False, portals=portals, recalls=recalls)

    @AddAPI("walk.restart", description="resume a stopped walk")
    def _api_walk_restart(self) -> bool:
        """Walk to the target of a stopped walk, from the current room.

        Like walk.start, this returns True once the search has started and reports a missing
        path later as walk_failed. It returns False when no walk is stopped or the current
        room is not known. Like walk.start, the walk may be held first.
        """
        return self._restart_walk(False)

    @AddAPI("walk.refusal.set", description="tell the walk its current step was refused")
    def _api_walk_refusal_set(self, kind: str, command: str = "") -> bool:
        """Report that the MUD refused the walk's current step.

        @Ykind@w      = ``closed`` (a door that may open) or ``blocked`` (it will not)
        @Ycommand@w   = for ``closed``, the command that opens the door, such as ``open n``

        A ``closed`` refusal with a command sends the command and the step's move again,
        once per step, raising walk_step again. Any other refusal, and a second ``closed``
        on the same step, marks the exit blocked for this walk only, in memory and never in
        the map, and searches for a path around it from the current room. That follows the
        reroute setting and limit, and ends in walk_failed with the reason ``blocked exit``
        or ``no route around blocked exit``. A step an adapter supplied through
        exit.extra.register is an ordinary step here: its refusal blocks it for this walk
        and the new search goes around it.

        This function returns True when it acted. It returns False, sending nothing, when no
        step is waiting or ``kind`` is unknown.
        """
        step = self.walk.current_step()
        if kind not in ("closed", "blocked"):
            log_to([self.plugin_id], logging.WARNING, "unknown refusal kind %r", kind)
            return False
        if step is None:
            return False
        if kind == "closed" and isinstance(command, str) and command and self.walk.retry():
            self._send_walk_step(step, [command])
            return True
        self._detour(step)
        return True

    @AddAPI("walk.clear", description="stop the walk, keeping its target")
    def _api_walk_clear(self, reason: str = "stopped") -> bool:
        """Stop an active walk. walk.restart can resume it.

        This function returns True when a walk was active, raising walk_failed and then
        travel_stopped, both with the reason. A run the game reports is not stopped, so
        ``game_run`` is False.
        """
        state, target = self.walk.state, self.walk.target
        if not self._halt_walk(reason):
            return False
        self._travel_stopped(
            reason,
            walk=target if state == WALKING else None,
            walk_search=target if state == SEARCHING else None,
        )
        return True

    @AddAPI("walk.get", description="get the state of the walk")
    def _api_walk_get(self) -> dict[str, Any]:
        """Get ``{state, target, steps, index, reroutes, blocked}``.

        The state is idle, searching, walking or stopped. ``blocked`` lists the
        ``(fromuid, dir)`` exits this walk avoids after a refused step.
        """
        return {**self.walk.as_dict(), "blocked": sorted(self.walk.blocked)}

    # commands
    def _args(self) -> dict[str, Any]:
        """Get the arguments of the running command."""
        args: dict[str, Any] = self.api("plugins.core.commands:command.current.args.get")()
        return args

    def _find_lines(
        self, rooms: list[dict[str, Any]], total: int, steps: list[str], limit: int
    ) -> list[str]:
        """Format the find table, numbering the rows for ``next``.

        The last column, Go, holds ``(w) (g)``, links that run ``walkto`` and ``goto`` for the
        row's room. The lines are ``LinkedText`` (a ``str``), so a Telnet client sees plain text.
        """
        escape = self.api("plugins.core.colors:colorcode.escape")
        columns = [
            {"name": "#", "key": "num"},
            {"name": "uid", "key": "uid"},
            {"name": "name", "key": "name"},
            {"name": "area", "key": "area"},
            {"name": "steps", "key": "steps"},
            {"name": "Go", "key": "go"},
        ]
        data = [
            {
                "num": str(i),
                "uid": room["uid"],
                "name": escape(room["name"]),
                "area": escape(room["area"]),
                "steps": n,
                "go": GO_TEXT,
            }
            for i, (room, n) in enumerate(zip(rooms, steps, strict=True), start=1)
        ]
        lines: list[str] = list(
            self.api("plugins.core.utils:table.format")("Rooms found", data, columns)
        )
        lines = _link_go_lines(lines, [str(room["uid"]) for room in rooms])
        if limit and total > limit:
            lines.append(f"{total} rooms found, showing {limit}")
        return lines

    @AddParser(description="find rooms by name, area or flag")
    @AddArgument("text", help="a part of the room name", nargs="*", default=[])
    @AddArgument(
        "-a",
        "--area",
        help="only rooms in this area, default the current area (put a bare -a after the text)",
        nargs="?",
        const="",
        default=None,
    )
    @AddArgument("-e", "--exact", help="the text is the whole room name", action="store_true")
    @AddArgument("-f", "--flag", help="only rooms with this flag", default=None)
    @AddArgument("-u", "--unexplored", help="list rooms with unexplored exits", action="store_true")
    @AddArgument(
        "-s",
        "--sort",
        help="list the nearest room first, unreachable rooms last",
        action="store_true",
    )
    @AddArgument(
        "--unsorted", help="list in uid order, even when find_sort is on", action="store_true"
    )
    def _command_find(self) -> CommandResult:
        """Find rooms.

        With a known current room the step counts are searched in a worker thread and the
        table is sent to the client when they are ready.
        """
        args = self._args()
        if args["sort"] and args["unsorted"]:
            return CommandResult(False, ["use only one of -s and --unsorted"])
        text = " ".join(args["text"]) or None
        if args["exact"] and text is None:
            return CommandResult(False, ["-e needs the room name to match"])
        area = args["area"]
        if area == "":
            here = self.store.get_room(self.current_room) if self.current_room else None
            if here is None or not here["area"]:
                return CommandResult(False, ["the current area is not known"])
            area = here["area"]
        if args["unexplored"]:
            rooms = self.store.unexplored(area)
        else:
            rooms = self.store.list_rooms(text, area, args["flag"], exact=args["exact"])
        if not rooms:
            return CommandResult(True, ["No rooms found"])
        limit = int(self._setting("find_limit"))
        self._find_seq += 1
        seq = self._find_seq
        by_distance = bool(args["sort"]) or (
            not args["unsorted"] and bool(self._setting("find_sort"))
        )
        start = self.current_room
        if by_distance and start is not None:
            return CommandResult(
                True,
                self._find_sorted(
                    rooms,
                    start,
                    self.graph.freeze(),
                    self._prejudged(),
                    int(self._setting("maxdepth")),
                    limit,
                    seq,
                ),
            )
        shown = rooms if limit == 0 else rooms[:limit]
        self.last_find = [room["uid"] for room in shown]
        self.last_find_next = 0
        if start is None:
            lines = self._find_lines(shown, len(rooms), ["-"] * len(shown), limit)
            if by_distance:
                lines.append("the current room is not known, so the rooms are not sorted")
            return CommandResult(True, lines)
        view = self.graph.freeze()
        allowed = self._prejudged()
        depth = int(self._setting("maxdepth"))
        uids = [room["uid"] for room in shown]

        def work() -> list[str]:
            counts: list[str] = []
            for uid in uids:
                found = find_path(view, start, uid, max_depth=depth, allowed=allowed)
                counts.append(str(len(found.steps)) if found is not None else "-")
            return counts

        def done(counts: Any, error: Exception | None) -> None:
            if error is not None:
                self._tell(["the path search for find failed"])
                return
            self._tell(self._find_lines(shown, len(rooms), counts, limit))

        self._in_thread(work, done, "find")
        return CommandResult(True, [f"{len(rooms)} rooms found, finding the steps"])

    def _find_sorted(
        self,
        rooms: list[dict[str, Any]],
        start: str,
        view: MapGraph,
        allowed: Callable[[Exit], bool],
        depth: int,
        limit: int,
        seq: int,
    ) -> list[str]:
        """List the nearest rooms first, from one search over every matching room.

        The limit is applied after the sort, so a nearer room is never dropped for a
        farther one. One worker-thread search (``find_distances``) measures every match,
        so the cost is one search, not one per room. The list ``next`` follows is set when
        the table is sent, so it is always the order shown; until then ``next`` keeps the
        previous list. Rooms with equal steps keep their uid order.
        """
        uids = [room["uid"] for room in rooms]

        def work() -> dict[str, int]:
            return find_distances(view, start, uids, max_depth=depth, allowed=allowed)

        def done(distances: Any, error: Exception | None) -> None:
            if error is not None:
                self._tell(["the path search for find failed"])
                return
            if seq != self._find_seq:
                self._tell(["find dropped: a newer find or next list was set"])
                return
            ordered = sorted(
                rooms,
                key=lambda room: (room["uid"] not in distances, distances.get(room["uid"], 0)),
            )
            shown = ordered if limit == 0 else ordered[:limit]
            self.last_find = [room["uid"] for room in shown]
            self.last_find_next = 0
            counts = [
                str(distances[room["uid"]]) if room["uid"] in distances else "-" for room in shown
            ]
            self._tell(self._find_lines(shown, len(rooms), counts, limit))

        self._in_thread(work, done, "find")
        return [f"{len(rooms)} rooms found, finding the steps"]

    def _path_command(
        self,
        uid: str,
        done: Callable[[Any, Exception | None], None],
        *,
        portals: bool = True,
        recalls: bool = True,
    ) -> str:
        """Start the search of a path command from the current room; return the reply."""
        if self.current_room is None:
            return ""
        self._search(self.current_room, uid, done, "path", portals=portals, recalls=recalls)
        return f"finding a path to {uid}"

    def _goto_search(self, uid: str, *, portals: bool, recalls: bool) -> str:
        """Start a goto from the current room; return the reply, empty when unknown.

        Its path is searched now, or when a plugin that holds it releases it.
        """
        if self.current_room is None:
            return ""
        self._goto_seq += 1
        self._goto_pending = uid
        self._hold_ask(
            "goto",
            uid,
            True,
            partial(self._goto_launch, self._goto_seq, uid, portals, recalls),
            portals=portals,
            recalls=recalls,
        )
        return f"finding a path to {uid}"

    def _goto_launch(self, seq: int, uid: str, portals: bool, recalls: bool) -> None:
        """Search a goto path from the current room."""
        start = self.current_room
        if start is None:
            # only after a hold
            self._goto_pending = None
            self._fail_goto(
                uid,
                None,
                "current room unknown",
                f"not going to {uid}: the current room is not known",
                portals=portals,
                recalls=recalls,
            )
            return
        self._search(
            start,
            uid,
            partial(self._goto_done, seq, start, uid, portals, recalls),
            "path",
            portals=portals,
            recalls=recalls,
        )

    @AddParser(description="send the whole path to a room at once")
    @AddArgument("uid", help="the room uid")
    @AddArgument("-n", "--noportals", help="avoid portal and recall exits", action="store_true")
    def _command_goto(self) -> CommandResult:
        """Go to a room, sending the whole path, with no ``*`` or ``**`` exit given ``-n``."""
        args = self._args()
        uid = args["uid"]
        use_exits = not args.get("noportals", False)
        if not self._api_goto_start(uid, portals=use_exits, recalls=use_exits):
            return CommandResult(False, ["the current room is not known"])
        return CommandResult(True, [f"finding a path to {uid}"])

    @AddAPI("goto.start", description="send the whole path to a room at once")
    def _api_goto_start(self, uid: str, portals: bool = True, recalls: bool = True) -> bool:
        """Start a goto from the current room, the same path the goto command takes.

        @Yuid@w     = the room uid to go to
        @Yportals@w = use the exits from ``*``, default True
        @Yrecalls@w = use the exits from ``**``, default True

        This function returns True once the search has started, and False, sending
        nothing, when the current room is not known. The search runs in a worker thread.
        When it ends, the mapper sends the whole path to the MUD through the pre-step and
        movement callbacks and tells the client ``going to <uid>: <commands>`` (or ``no
        path to <uid>``, ``not going to <uid>: you moved during the search``, ``the path
        search to <uid> failed``). A path with steps raises ``goto_started`` and stores the
        goto target for ``resume`` with these options; the call first clears an earlier
        goto target, and once the search has started it replaces a stopped goto and forgets
        the room named with ``travel.destination.set``. A newer
        goto, ``stop`` or a MUD disconnect before the search ends drops its path: only
        the newest goto sends. No path, a failed search and a move during the search raise
        ``goto_failed``; a dropped search raises nothing.

        A plugin registered with travel.hold.register may hold the goto first. This function
        still returns True, and the path is searched from the room of the release.
        """
        self.goto_target = None
        if self.current_room is None:
            return False
        # set first: stop needs them while the goto is held, and a newer request made by the
        # hold callback must not be overwritten
        self.stopped_goto = None
        self.destination = None
        self.last_destination = GotoTarget(uid, portals, recalls)
        self._goto_search(uid, portals=portals, recalls=recalls)
        return True

    def _cancel_goto_search(self) -> str | None:
        """Make a goto search still running drop its result; return its target, if any.

        A held goto has not searched yet; it is dropped too.
        """
        if self._hold is not None and self._hold.kind == "goto":
            self._hold = None
        running = self._goto_pending
        self._goto_seq += 1
        self._goto_pending = None
        return running

    def _goto_done(
        self,
        seq: int,
        start: str | None,
        uid: str,
        portals: bool,
        recalls: bool,
        result: Any,
        error: Exception | None,
    ) -> None:
        """Finish a goto search: only the newest, uncancelled search goes on to send."""
        if seq != self._goto_seq:
            return
        self._goto_pending = None
        self._goto_found(start, uid, portals, recalls, result, error)

    def _goto_found(
        self,
        start: str | None,
        uid: str,
        portals: bool,
        recalls: bool,
        result: Any,
        error: Exception | None,
    ) -> None:
        """Send the path found for goto, unless the character moved or there is no path.

        A path with steps stores the goto target for resume and forgets a stopped goto;
        no steps clears the goto target. No path keeps a stopped goto, so resume can try
        again. A path that is not sent raises goto_failed.
        """
        fail = partial(self._fail_goto, uid, start, portals=portals, recalls=recalls)
        if error is not None:
            fail("search failed", f"the path search to {uid} failed")
        elif self.current_room != start:
            fail("moved during search", f"not going to {uid}: you moved during the search")
        elif result is None:
            fail("no path", f"no path to {uid}")
        else:
            commands = self._goto_commands(result.steps)
            self.goto_target = GotoTarget(uid, portals, recalls) if result.steps else None
            self._send_commands(commands)
            if result.steps:
                self.stopped_goto = None
                self._run_started(self._walk_id)
                self._raise(
                    "goto_started",
                    target=uid,
                    start=start,
                    walk_id=self._walk_id,
                    step_count=len(result.steps),
                )
            if commands:
                summary = ", ".join(commands)
            elif result.steps:
                count = len(result.steps)
                summary = f"{count} {'step' if count == 1 else 'steps'}, sent by a plugin"
            else:
                summary = "already there"
            self._tell([f"going to {uid}: {summary}"])

    @AddParser(description="walk to a room one step at a time")
    @AddArgument("uid", help="the room uid")
    @AddArgument("-n", "--noportals", help="avoid portal and recall exits", action="store_true")
    def _command_walkto(self) -> CommandResult:
        """Start a walk, using the exits from ``*`` and ``**`` unless ``-n`` is given."""
        args = self._args()
        uid = args["uid"]
        use_exits = not args["noportals"]
        if self._start_walk(uid, True, portals=use_exits, recalls=use_exits):
            return CommandResult(True, [f"finding a path to {uid}"])
        return CommandResult(False, [f"could not start a walk to {uid}"])

    @AddParser(description="walk to the next room of the last find")
    @AddArgument(
        "index",
        help="the row of the last find, default the next one",
        nargs="?",
        type=int,
        default=None,
    )
    @AddArgument("-n", "--noportals", help="avoid portal and recall exits", action="store_true")
    def _command_next(self) -> CommandResult:
        """Walk to a room of the last find result, like walkto."""
        args = self._args()
        if not self.last_find:
            return CommandResult(False, ["there is no find result, run find first"])
        index = args["index"]
        if index is None:
            position = self.last_find_next
            if position >= len(self.last_find):
                return CommandResult(False, ["there are no more rooms in the last find result"])
        elif 1 <= index <= len(self.last_find):
            position = index - 1
        else:
            return CommandResult(False, [f"the index must be from 1 to {len(self.last_find)}"])
        uid = self.last_find[position]
        use_exits = not args["noportals"]
        if not self._start_walk(uid, True, portals=use_exits, recalls=use_exits):
            return CommandResult(False, [f"could not start a walk to {uid}"])
        self.last_find_next = position + 1
        return CommandResult(True, [f"finding a path to {uid}"])

    @AddParser(description="resume a goto or walk from here, else go to the last destination")
    def _command_resume(self) -> CommandResult:
        """Resume from the current room: a goto, else the walk, else the last destination.

        A room a game plugin named with ``travel.destination.set`` comes before all of these;
        an active walk and the movements recorded with ``travel.set`` are stopped first. The
        goto is the one under way or stalled, else the one ``stop`` ended.
        """
        if self.current_room is None:
            return CommandResult(False, ["the current room is not known"])
        stopped = self._stop_for_destination()
        # a handler of the events of the stop started a newer goto or walk, which wins
        if stopped and self.destination is None:
            return CommandResult(True, stopped)
        goto = self.destination or self.goto_target or self.stopped_goto
        if goto is not None:
            if self.current_room == goto.target:
                self.destination = self.goto_target = self.stopped_goto = None
                return CommandResult(True, [f"already in {goto.target}, nothing to resume"])
            reply = self._goto_search(goto.target, portals=goto.portals, recalls=goto.recalls)
            return CommandResult(True, [*stopped, reply])
        if self.walk.can_resume():
            target = self.walk.target
            if self.current_room == target:
                self.walk.finish()
                return CommandResult(True, [f"already in {target}, nothing to resume"])
            if self._restart_walk(True, stalled=True):
                return CommandResult(True, [f"finding a path to {target}"])
        success, line = self._resume_last_destination()
        return CommandResult(success, [line])

    def _stop_for_destination(self) -> list[str]:
        """Stop the movement under way before a resume for a named destination.

        Only an active walk and a recorded plugin movement go on by themselves, and two
        movements must never run at once. Returns the escaped lines of what was stopped.
        """
        walking = self.walk.state in (SEARCHING, WALKING)
        if self.destination is None or not (walking or self.travels):
            return []
        escape = self.api("plugins.core.colors:colorcode.escape")
        return [escape(line) for line in self._stop_lines()]

    def _resume_last_destination(self) -> tuple[bool, str]:
        """Goto the last destination, with its options, when nothing is unfinished.

        Not while a walk is searching or a plugin moves the character, so that two
        movements never run at once. It is always a goto, never a new walk. Returns whether
        the search started, and the line for the client.
        """
        last = self.last_destination
        if (
            last is None
            or last.target == self.current_room
            or self.walk.state == SEARCHING
            or self.travels
        ):
            return False, "there is nothing to resume"
        if self.store.get_room(last.target) is None:
            return False, f"the last destination {last.target} is no longer in the map"
        reply = self._goto_search(last.target, portals=last.portals, recalls=last.recalls)
        return True, f"{reply} (the last destination)"

    def _stop_lines(self) -> list[str]:
        """Stop the walk, the goto and any plugin movement; the lines say what was stopped.

        A stopped goto is kept for resume. A run the game reports also counts as something to
        stop, and the report is left as it is.

        Raises travel_stopped once, after everything is cleared, when anything was stopped.
        """
        lines: list[str] = []
        # taken first, so a travel.clear from a walk_failed handler cannot take one out of the
        # reply, and a travel.set from a handler is a new movement that is kept
        travels, self.travels = self.travels, {}
        # read first too: a walk_failed handler may change the report
        game_run = self.runs.running
        # before any event, so that a late release finds nothing and a new request is kept
        self._hold = None
        self.runs.stopped()
        goto = self.goto_target
        state, target = self.walk.state, self.walk.target
        searched = self._cancel_goto_search()
        # kept before walk_failed is raised, so that a goto or walk its handler starts wins
        last = self.last_destination
        if goto is not None:
            self.stopped_goto = goto
        elif last is not None and searched == last.target:
            # stopped during its search; a newer walk changed the last destination
            self.stopped_goto = last
        if searched is not None:
            lines.append("goto search stopped")
        walked = self._halt_walk("stopped")
        if walked:
            lines.append("walk stopped")
        if goto is not None:
            self.goto_target = None
            lines.append(f"goto to {goto.target} stopped")
        lines.extend(f"{label} stopped" for label in travels.values())
        if not lines and game_run:
            lines.append("run stopped")
        if lines:
            self._travel_stopped(
                "stopped",
                goto=None if goto is None else goto.target,
                goto_search=searched,
                walk=target if walked and state == WALKING else None,
                walk_search=target if walked and state == SEARCHING else None,
                plugins=travels,
                game_run=game_run,
            )
        return lines

    @AddParser(
        description="stop the walk, the goto, a run the game reports and any movement a plugin "
        "makes itself"
    )
    def _command_stop(self) -> CommandResult:
        """Stop the walk, the goto, a reported run and any plugin movement; resume can go on."""
        lines = self._stop_lines()
        if lines:
            escape = self.api("plugins.core.colors:colorcode.escape")
            return CommandResult(True, [escape(line) for line in lines])
        return CommandResult(False, ["there is nothing to stop"])

    @AddParser(description="show the path to a room, default the last destination, without moving")
    @AddArgument("uid", help="the room uid, default the last goto or walk destination", nargs="?")
    def _command_where(self) -> CommandResult:
        """Show a path; with no room, the path to the last destination with its options."""
        uid = self._args()["uid"]
        portals = recalls = True
        suffix = ""
        if uid is None:
            last = self.last_destination
            if last is None:
                return CommandResult(False, ["there is no last destination, give a room"])
            if self.store.get_room(last.target) is None:
                return CommandResult(
                    False, [f"the last destination {last.target} is no longer in the map"]
                )
            uid, portals, recalls = last.target, last.portals, last.recalls
            suffix = " (the last destination)"
        reply = self._path_command(
            uid, partial(self._where_found, uid), portals=portals, recalls=recalls
        )
        if not reply:
            return CommandResult(False, ["the current room is not known"])
        return CommandResult(True, [f"{reply}{suffix}"])

    def _where_found(self, uid: str, result: Any, error: Exception | None) -> None:
        """Send the path found for where."""
        if error is not None:
            self._tell([f"the path search to {uid} failed"])
        elif result is None:
            self._tell([f"no path to {uid}"])
        else:
            directions = ", ".join(step.dir for step in result.steps) or "already there"
            self._tell([f"cost {result.cost}: {directions}"])

    @AddParser(description="show the compressed path between two rooms")
    @AddArgument("start", help="the room uid to start from")
    @AddArgument("target", help="the room uid to reach")
    def _command_speedwalk(self) -> CommandResult:
        """Show a path as a speedwalk string, such as ``3n2e``."""
        args = self._args()
        start, target = args["start"], args["target"]
        for uid in (start, target):
            if self.store.get_room(uid) is None:
                return CommandResult(False, [f"room {uid} is not known"])
        self._search(start, target, partial(self._speedwalk_found, start, target), "path")
        return CommandResult(True, [f"finding a path from {start} to {target}"])

    def _speedwalk_found(
        self, start: str, target: str, result: Any, error: Exception | None
    ) -> None:
        """Send the speedwalk found for the speedwalk command."""
        if error is not None:
            self._tell([f"the path search from {start} to {target} failed"])
        elif result is None:
            self._tell([f"no path from {start} to {target}"])
        else:
            walk = speedwalk(result.steps, self.api.command_separator or "|") or "already there"
            self._tell([f"{start} to {target}, cost {result.cost}: {walk}"])

    @AddParser(description="list the areas that have rooms, with their room counts")
    @AddArgument("name", help="a part of the area name", nargs="*", default=[])
    def _command_areas(self) -> CommandResult:
        """List the areas that have stored rooms, sorted by name, with totals."""
        text = " ".join(self._args()["name"]).lower()
        areas = [a for a in self.store.area_room_counts() if text in a["name"].lower()]
        if not areas:
            return CommandResult(True, ["No areas found"])
        escape = self.api("plugins.core.colors:colorcode.escape")
        columns = [
            {"name": "uid", "key": "uid"},
            {"name": "name", "key": "name"},
            {"name": "rooms", "key": "rooms"},
        ]
        data = [
            {"uid": escape(a["uid"]), "name": escape(a["name"]), "rooms": str(a["rooms"])}
            for a in areas
        ]
        lines: list[str] = list(self.api("plugins.core.utils:table.format")("Areas", data, columns))
        lines.append(f"{len(areas)} areas, {sum(a['rooms'] for a in areas)} rooms")
        return CommandResult(True, lines)

    def _unmapped_area_lines(self, exits: list[dict[str, Any]]) -> list[str]:
        """Format the number of unmapped exits of each area, and the total."""
        names = {a["uid"]: a["name"] for a in self.store.list_areas()}
        counts: dict[str, int] = {}
        for item in exits:
            counts[item["area"]] = counts.get(item["area"], 0) + 1
        escape = self.api("plugins.core.colors:colorcode.escape")
        columns = [
            {"name": "area", "key": "area"},
            {"name": "name", "key": "name"},
            {"name": "unmapped exits", "key": "count"},
        ]
        data = [
            {"area": escape(uid), "name": escape(names.get(uid) or ""), "count": str(count)}
            for uid, count in sorted(counts.items())
        ]
        lines: list[str] = list(
            self.api("plugins.core.utils:table.format")("Unmapped exits", data, columns)
        )
        lines.append(f"{len(exits)} unmapped exits in {len(counts)} areas")
        return lines

    def _unmapped_exit_lines(self, exits: list[dict[str, Any]]) -> list[str]:
        """Format one row per unmapped exit, with the ``(w) (g)`` links to its room."""
        escape = self.api("plugins.core.colors:colorcode.escape")
        columns = [
            {"name": "area", "key": "area"},
            {"name": "room", "key": "name"},
            {"name": "uid", "key": "uid"},
            {"name": "dir", "key": "dir"},
            {"name": "to", "key": "touid"},
            {"name": "Go", "key": "go"},
        ]
        data = [
            {
                "area": escape(item["area"]),
                "name": escape(item["name"]),
                "uid": item["uid"],
                "dir": escape(item["dir"]),
                "touid": escape(item["touid"]),
                "go": GO_TEXT,
            }
            for item in exits
        ]
        lines: list[str] = list(
            self.api("plugins.core.utils:table.format")("Unmapped exits", data, columns)
        )
        lines = _link_go_lines(lines, [str(item["uid"]) for item in exits])
        lines.append(f"{len(exits)} unmapped exits")
        return lines

    @AddParser(description="list the exits to rooms that are not stored, by area")
    @AddArgument(
        "target",
        help="here (the current area) or a part of an area uid, default a count for each area",
        nargs="?",
        default=None,
    )
    def _command_unmapped(self) -> CommandResult:
        """Count the unmapped exits of each area, or list those of one area."""
        target = self._args()["target"]
        exits = self.store.unmapped_exits()
        if target is None:
            if not exits:
                return CommandResult(True, ["No unmapped exits"])
            return CommandResult(True, self._unmapped_area_lines(exits))
        if target.lower() == "here":
            here = self.store.get_room(self.current_room) if self.current_room else None
            if here is None or not here["area"]:
                return CommandResult(False, ["the current area is not known"])
            exits = [item for item in exits if item["area"] == here["area"]]
        else:
            exits = [item for item in exits if target.lower() in item["area"].lower()]
        if not exits:
            return CommandResult(True, [f"No unmapped exits in {target}"])
        return CommandResult(True, self._unmapped_exit_lines(exits))

    def _details_lines(self, details: dict[str, Any]) -> list[str]:
        """Format a room's details, one line per key."""
        if not details:
            return ["details : (none)"]
        escape = self.api("plugins.core.colors:colorcode.escape")
        lines = ["details :"]
        for key in sorted(details):
            value = details[key]
            text = value if isinstance(value, str) else json.dumps(value)
            lines.append(f"    {escape(str(key))}: {escape(text)}")
        return lines

    @AddParser(description="show a room, its exits and its note")
    @AddArgument("uid", help="the room uid, default the current room", nargs="?", default=None)
    def _command_showroom(self) -> CommandResult:
        """Show a room."""
        uid = self._args()["uid"] or self.current_room
        room = self._api_room_get(uid) if uid else None
        if room is None:
            return CommandResult(False, [f"room {uid} is not known" if uid else "no current room"])
        escape = self.api("plugins.core.colors:colorcode.escape")
        lines = [
            f"room    : {room['uid']} {escape(room['name'])}",
            f"area    : {escape(room['area'])}",
            f"terrain : {escape(room['terrain'])}",
            f"coords  : {room['x']} {room['y']} {room['z']}",
            f"flags   : {', '.join(room['flags']) or '(none)'}",
            f"note    : {escape(room['note']) if room['note'] else '(none)'}",
            *self._details_lines(room["details"]),
            "exits   :",
        ]
        lines.extend(
            f"    {e['dir']} -> {e['touid']} (cost {e['cost']})"
            + (f" requires {escape(json.dumps(e['requirement']))}" if e["requirement"] else "")
            for e in room["exits"]
        )
        return CommandResult(True, lines)

    @AddParser(description="accept the held area and exit changes of a room")
    @AddArgument("uid", help="the room uid, default the current room", nargs="?", default=None)
    def _command_accept(self) -> CommandResult:
        """Accept the area and exits a room update contradicted, see ``room.add``."""
        uid = self._args()["uid"] or self.current_room
        if uid is None:
            return CommandResult(False, ["no room given and the current room is not known"])
        pending = self.mismatches.pop(uid, None)
        if pending is None:
            return CommandResult(False, [f"room {uid} has no held changes"])
        differences = room_differences(
            self.store.get_room(uid), self.store.exits_from(uid), pending
        )
        stored = self.store.get_room(uid)
        if stored is not None and "flags" not in pending:
            pending = {**pending, "flags": stored["flags"]}
        self._api_room_add(pending, accept=True)
        lines = [f"changes of room {uid} accepted"]
        if "area" in differences:
            old, new = differences["area"]
            lines.append(f"area: {old} -> {new}")
        for direction, (old, new) in differences.get("exits", {}).items():
            if new is None:
                self._api_exit_remove(uid, direction)
                lines.append(f"exit {direction} -> {old} removed")
            else:
                lines.append(f"exit {direction}: {old} -> {new}")
        return CommandResult(True, lines)

    @AddParser(description="stop comparing the exits of a room with the game, or start again")
    @AddArgument("uid", help="the room uid, default the current room", nargs="?", default=None)
    @AddArgument("-c", "--clear", help="clear the flag", action="store_true")
    def _command_ignoreexits(self) -> CommandResult:
        """Set or clear the ignoreexits flag of a room."""
        args = self._args()
        uid = args["uid"] or self.current_room
        if uid is None:
            return CommandResult(False, ["no room given and the current room is not known"])
        if self.store.get_room(uid) is None:
            return CommandResult(False, [f"room {uid} is not known"])
        if args["clear"]:
            self._api_room_flag_remove(uid, IGNORE_EXITS_FLAG)
            return CommandResult(True, [f"room {uid} exits are compared again"])
        self._api_room_flag_add(uid, IGNORE_EXITS_FLAG)
        return CommandResult(True, [f"room {uid} exits are no longer compared"])

    # edits of exits and portal flags; the methods without ``_command`` also serve the web requests
    def _edit_delete_exit(self, uid: str, direction: str) -> Exit:
        """Delete one exit of a room, see ``libs/_edit.py``; raises ``EditError``."""
        removed = delete_exit(self.store, self.graph, uid, direction)
        self._room_touched(uid)
        return removed

    def _edit_delete_exits_between(self, fromuid: str, touid: str) -> list[Exit]:
        """Delete every exit from one room to another; raises ``EditError``."""
        removed = delete_exits_between(self.store, self.graph, fromuid, touid)
        self._room_touched(fromuid)
        return removed

    def _edit_change_exit(self, uid: str, direction: str, touid: str) -> tuple[Exit, Exit]:
        """Point an exit at another stored room; raises ``EditError``."""
        old, new = change_exit(self.store, self.graph, uid, direction, touid)
        if old != new:
            self._room_touched(uid)
        return old, new

    def _edit_rename_exit(self, uid: str, old: str, new: str) -> tuple[Exit, Exit]:
        """Rename a custom exit; raises ``EditError``."""
        before, after = rename_exit(self.store, self.graph, uid, old, new)
        if before != after:
            self._room_touched(uid)
        return before, after

    def _edit_set_flag(self, uid: str, flag: str, on: bool) -> bool:
        """Set or clear a room flag; True when it changed. Raises ``EditError``."""
        changed = set_flag(self.store, self.graph, uid, flag, on)
        if changed:
            self._room_touched(uid)
        return changed

    def _edit_room(self, room: str | None) -> str | None:
        """The room an edit command works on: the one given, else the current room."""
        return room or self.current_room

    def _exit_text(self, exit_: Exit) -> str:
        """One exit as a line: direction, destination, cost and requirement."""
        escape = self.api("plugins.core.colors:colorcode.escape")
        text = f"{escape(exit_.dir)} -> {exit_.touid} (cost {exit_.cost})"
        if exit_.requirement is not None:
            text += f" requires {escape(json.dumps(exit_.requirement))}"
        return text

    def _edit_failed(self, error: EditError) -> list[str]:
        """The lines that tell a refused edit."""
        escape = self.api("plugins.core.colors:colorcode.escape")
        return [escape(error.message)]

    @AddParser(description="delete an exit, or every exit between two rooms")
    @AddArgument("direction", help="the exit to delete", nargs="?", default=None)
    @AddArgument("-t", "--to", help="delete every exit from the room to this room", default=None)
    @AddArgument(
        "-f",
        "--from",
        dest="from_uid",
        help="delete every exit from this room to the room",
        default=None,
    )
    @AddArgument("-r", "--room", help="the room, default the current room", default=None)
    def _command_exitdel(self) -> CommandResult:
        """Delete an exit, or every exit from or to a room."""
        args = self._args()
        given = [args["direction"], args["to"], args["from_uid"]]
        if sum(g is not None for g in given) != 1:
            return CommandResult(
                False, ["Please give exactly one of DIRECTION, -t ROOM or -f ROOM"]
            )
        uid = self._edit_room(args["room"])
        if uid is None:
            return CommandResult(False, ["no room given and the current room is not known"])
        try:
            if args["direction"] is not None:
                removed = [self._edit_delete_exit(uid, args["direction"])]
            elif args["to"] is not None:
                removed = self._edit_delete_exits_between(uid, args["to"])
            else:
                removed = self._edit_delete_exits_between(args["from_uid"], uid)
        except EditError as error:
            return CommandResult(False, self._edit_failed(error))
        return CommandResult(
            True,
            [f"deleted {len(removed)} exit(s):", *(f"    {self._exit_text(e)}" for e in removed)],
        )

    @AddParser(description="point an exit at another room, keeping its cost and requirement")
    @AddArgument("direction", help="the exit to change")
    @AddArgument("touid", help="the room the exit leads to")
    @AddArgument("-r", "--room", help="the room, default the current room", default=None)
    def _command_exitchange(self) -> CommandResult:
        """Change the destination of an exit."""
        args = self._args()
        uid = self._edit_room(args["room"])
        if uid is None:
            return CommandResult(False, ["no room given and the current room is not known"])
        try:
            old, new = self._edit_change_exit(uid, args["direction"], args["touid"])
        except EditError as error:
            return CommandResult(False, self._edit_failed(error))
        if old == new:
            return CommandResult(True, [f"nothing changed: {self._exit_text(new)}"])
        return CommandResult(
            True, [f"exit changed: {self._exit_text(old)} -> {self._exit_text(new)}"]
        )

    @AddParser(description="rename a custom exit, keeping its destination, cost and requirement")
    @AddArgument("old", help="the custom exit to rename")
    @AddArgument("new", help="the new name")
    @AddArgument("-r", "--room", help="the room, default the current room", default=None)
    def _command_exitrename(self) -> CommandResult:
        """Rename a custom exit."""
        args = self._args()
        uid = self._edit_room(args["room"])
        if uid is None:
            return CommandResult(False, ["no room given and the current room is not known"])
        try:
            old, new = self._edit_rename_exit(uid, args["old"], args["new"])
        except EditError as error:
            return CommandResult(False, self._edit_failed(error))
        if old == new:
            return CommandResult(True, [f"nothing changed: {self._exit_text(new)}"])
        return CommandResult(
            True, [f"exit renamed: {self._exit_text(old)} -> {self._exit_text(new)}"]
        )

    def _flag_command(self, flag: str, blocks: str) -> tuple[bool, list[str]]:
        """Set or clear a portal flag of a room for ``noportal`` and ``norecall``."""
        args = self._args()
        uid = args["uid"] or self.current_room
        if uid is None:
            return False, ["no room given and the current room is not known"]
        on = not args["clear"]
        try:
            changed = self._edit_set_flag(uid, flag, on)
        except EditError as error:
            return False, self._edit_failed(error)
        if on:
            text = f"room {uid} {blocks} are no longer used"
            same = f"room {uid} already has the flag {flag}"
        else:
            text = f"room {uid} {blocks} are used again"
            same = f"room {uid} does not have the flag {flag}"
        return True, [text if changed else same]

    @AddParser(description="stop paths using the portals from a room, or start again")
    @AddArgument("uid", help="the room uid, default the current room", nargs="?", default=None)
    @AddArgument("-c", "--clear", help="clear the flag", action="store_true")
    def _command_noportal(self) -> CommandResult:
        """Set or clear the noportal flag of a room."""
        return CommandResult(*self._flag_command(NOPORTAL_FLAG, "portals"))

    @AddParser(description="stop paths using recall from a room, or start again")
    @AddArgument("uid", help="the room uid, default the current room", nargs="?", default=None)
    @AddArgument("-c", "--clear", help="clear the flag", action="store_true")
    def _command_norecall(self) -> CommandResult:
        """Set or clear the norecall flag of a room."""
        return CommandResult(*self._flag_command(NORECALL_FLAG, "recalls"))

    @AddParser(description="remove a room or an area")
    @AddArgument("-r", "--room", help="the room uid to remove", default=None)
    @AddArgument("-a", "--area", help="the area uid to remove, with its rooms", default=None)
    def _command_purge(self) -> CommandResult:
        """Remove a room or an area."""
        args = self._args()
        if bool(args["room"]) == bool(args["area"]):
            return CommandResult(False, ["Please give exactly one of -r ROOM or -a AREA"])
        if args["room"]:
            if self.store.get_room(args["room"]) is None:
                return CommandResult(False, [f"room {args['room']} is not known"])
            backup = self._purge_room(args["room"])
            if backup is None:
                return CommandResult(False, [PURGE_BACKUP_FAILED])
            return CommandResult(True, [f"room {args['room']} removed", f"backup: {backup}"])
        backup = self._purge_backup()
        if backup is None:
            return CommandResult(False, [PURGE_BACKUP_FAILED])
        count = self._api_area_remove(args["area"])
        return CommandResult(
            True, [f"area {args['area']} removed with {count} rooms", f"backup: {backup}"]
        )

    def _purge_room(self, uid: str) -> Path | None:
        """Back up the map, then remove a stored room; the backup, None when nothing was done."""
        backup = self._purge_backup()
        if backup is None:
            return None
        self._api_room_remove(uid)
        return backup

    def _purge_backup(self) -> Path | None:
        """Back up the map database before a purge; the zip file, None when it failed."""
        return self._timed_backup("before-purge")

    def _timed_backup(self, prefix: str) -> Path | None:
        """Back up the map database as ``<prefix>-<UTC date>-<UTC time>``, with a counter.

        The name carries the time to the second, and a counter when that name is taken.
        Returns the zip file, None when it failed.
        """
        stamp = datetime.datetime.now(datetime.UTC).strftime(f"{prefix}-%Y%m%d-%H%M%S")
        return self.store.backup_unique(stamp)

    def _scheduled_backup(self) -> None:
        """Take the daily backup and prune the old ones; a failure is logged, not raised."""
        try:
            path = self._timed_backup(SCHEDULED_BACKUP)
            if path is None:
                log_to([self.plugin_id], logging.ERROR, "the scheduled map backup failed")
                return
            log_to([self.plugin_id], logging.INFO, "scheduled map backup: %s", path)
            deleted = self.store.prune_backups(int(self._setting("backups_kept")), path)
            for old in deleted:
                log_to([self.plugin_id], logging.INFO, "deleted the old map backup %s", old)
        except Exception:
            log_to(
                [self.plugin_id],
                logging.ERROR,
                "the scheduled map backup failed",
                exc_info=True,
            )

    @AddParser(description="back up the map database now")
    def _command_backup(self) -> CommandResult:
        """Back up the map database now; it is kept until deleted by hand."""
        path = self._timed_backup("manual")
        if path is None:
            return CommandResult(False, [BACKUP_FAILED])
        return CommandResult(True, [f"backup: {path}"])

    @AddParser(description="show, set or delete the note of a room")
    @AddArgument("words", help="an optional room uid, then the note text", nargs="*", default=[])
    @AddArgument("-d", "--delete", help="delete the note", action="store_true")
    def _command_note(self) -> CommandResult:
        """Show, set or delete a note.

        The first word is the room uid when that room is stored, else the current room
        is used and every word is the note text.
        """
        args = self._args()
        words: list[str] = list(args["words"])
        uid = self.current_room
        if words and self.store.get_room(words[0]) is not None:
            uid = words.pop(0)
        if uid is None:
            return CommandResult(False, ["no room given and the current room is not known"])
        if self.store.get_room(uid) is None:
            return CommandResult(False, [f"room {uid} is not known"])
        if args["delete"]:
            if self._api_room_note_remove(uid):
                return CommandResult(True, [f"note of {uid} deleted"])
            return CommandResult(False, [f"room {uid} has no note"])
        if words:
            self._api_room_note_set(uid, " ".join(words))
            return CommandResult(True, [f"note of {uid} set"])
        note = self.store.get_note(uid)
        escape = self.api("plugins.core.colors:colorcode.escape")
        return CommandResult(
            True, [f"note of {uid}: {escape(note)}" if note else f"{uid} has no note"]
        )
