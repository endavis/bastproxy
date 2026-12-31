---
title: Mapper System
description: How the mapper plugin stores the map, finds paths and walks them, and what a game plugin adapter does
audience:
  - users
  - contributors
tags:
  - architecture
  - mapper
---

# Mapper System

`plugins.client.mapper` owns the map (areas, rooms, exits and notes), a pathfinder and a step-by-step walk engine. It knows nothing about any game. A game plugin is an adapter: it feeds the mapper rooms and exits, tells it which room the character is in, and answers game rules through two callbacks. The decision is recorded in [ADR-0021](../decisions/0021-the-mapper-owns-the-map-and-walking-and-game-plugins-adapt-it-through-callbacks.md) (issue #754). For using the commands, see [Mapper](../client/mapper.md).

The pure logic is in `plugins/client/mapper/libs/` and imports nothing from bastproxy: `_graph.py` (graph and pathfinder), `_walk.py` (walk state machine), `_store.py` (database access and change detection), `_edit.py` (the exit and flag edits), `_local.py` (the rooms of the `local` data), `_roomactions.py` (the room action registry and the checks on an action's values), `_requests.py` and `_editrequests.py` (the web request handlers) and `_schema.py` (tables). the plugin class in the `plugin` package wires them to APIs, events, settings and commands.

## Storage

The plugin creates one sqlite database, `map`, with `plugins.core.sqldb:database.add` ([sqldb system](sqldb_system.md)) and no `directory`, so it lives in the plugin's data directory under the proxy home: one map per proxy home.

| Table | Holds |
| :--- | :--- |
| `areas` | `uid`, `name`, `flags` (JSON list), `details` (JSON dict) |
| `rooms` | `uid`, `name`, `area`, `terrain`, `x`, `y`, `z`, `flags`, `details` |
| `exits` | `fromuid`, `dir`, `touid`, `cost`, `requirement` (JSON or NULL), unique on `fromuid` and `dir` |
| `bookmarks` | `uid`, `notes`: the room notes |
| `storage` | `name`, `data`: free storage for an adapter |

The layout follows the MUSHclient mapper so an adapter can import an existing database. As there, a portal is an exit from the virtual room `*` and recall is an exit from `**`. The Aardwolf-only `level` column is replaced by `requirement`, a JSON value only the adapter understands. An exit with `touid` `-1` is unexplored. The graph is also held in memory, loaded in `after_load` and updated on every write. The `unmapped` command lists the exits whose `touid` is neither `-1` nor a stored room (`MapStore.unmapped_exits`, a join on `rooms`, so the exits from `*` and `**` are not reported); `areas` uses `MapStore.area_room_counts`.

### Backups

`backup`, the daily timer and `purge` all call `MapStore.backup_unique(stem)`, which wraps `backup` (the sqldb `backupdb`) and picks a name no file has: `<prefix>-<YYYYmmdd-HHMMSS>` in UTC with `-2`, `-3`... added while the zip or its `.sqlite` sibling exists. The prefixes are `scheduled`, `manual` and `before-purge`. When the backup fails, `backup_unique` removes the partial zip and the full-size `.sqlite`; that is safe only because neither file existed before, so the cleanup is not in `backup`.

`MapStore.prune_backups(keep, newest)` runs only after a successful scheduled backup. It deletes a regular, non-symlink file whose whole name matches `<database>_scheduled-<8 digits>-<6 digits>[-N].sqlite.zip` (built from the escaped `backup_template`) and that passes `zipfile.is_zipfile`. It sorts by the name's stamp and counter as an int, never by mtime, leaves `newest` out of the list, and keeps the newest `keep - 1` of the rest. A failed delete or listing is logged and the rest go on. `keep` below 1 raises `ValueError`. Nothing else in `archive/` is ever deleted.

## Adapter contract

1. Feed rooms and exits with `room.add` and `exit.add`. A room dict has `uid` (required), `name`, `area`, `terrain`, `x`, `y`, `z`, `flags` and `details`, and optionally `exits` as `{direction: touid}`.
2. Call `room.current.set(uid)` whenever the character enters or re-enters a room. This is the only arrival signal; the mapper does not read GMCP. Call `room.current.clear()` when the character is in a room the game does not number: the room becomes unknown, as before the first arrival.
3. Register the callbacks, each keyed by the owner plugin id. The most recent registration is the active one, and registering over another owner logs a warning. A plugin's callbacks are dropped when it unloads.
4. Optionally add the adapter's commands under the mapper with `self.api("plugins.core.commands:command.add.for.plugin")("plugins.client.mapper", self._command_x)` from `after_load`. The mapper sets `accepts_command_extensions_f`; see [ADR-0024](../decisions/0024-plugins-add-commands-under-another-plugins-name-only-when-that-plugin-accepts-them.md).

| Callback | Signature | On failure |
| :--- | :--- | :--- |
| `requirement.register(owner_id, callback)` | `callback(requirement, exit_dict) -> bool`, only called for an exit that has a requirement, with `exit_dict` the one exit that carries it. True lets the path use the exit. A walk or command search asks it on the event loop before the search, once for every distinct requirement in the map; `path.get` asks it lazily, once per requirement it reaches. | A callback that raises is logged and blocks the exit. With no callback, exits are allowed. |
| `movement.register(owner_id, callback)` | `callback(steps: list[dict]) -> list[str]`, steps being exit dicts. Returns the commands to send. | A callback that raises or returns something other than a list of strings is logged, and the directions are sent. |
| `walk.step.register(owner_id, callback)` | `callback(step: dict) -> list[str]`, step being the exit dict about to be sent. Returns commands sent before the step's move, for example `open n`. Walks call it for each step and `goto` for each step of its path; the retry of a refused step does not. | A callback that raises or returns something other than a list of strings is logged and adds nothing; the move is sent alone. |
| `exit.preference.register(owner_id, callback)` | `callback(exit: dict) -> bool`, True marking the exit as preferred. Asked only about the exits that share a known destination with another exit from the same room. On an equal cost and step count a preferred exit beats a not preferred exit to the same room, whatever order they were stored in; a lower cost still wins. Two equally preferred parallel exits keep storage order, and exits from different rooms are not compared. | A callback that raises is logged and the exit counts as not preferred. |
| `exit.extra.register(owner_id, factory)` | `factory({"start", "target"}) -> provider or None`, called on the event loop once per search. `provider(uid) -> list[{"dir", "touid", "cost"}]` (cost optional, default 1, an int of 0 or more) gives assumed exits from a room, stored or not, so a search can cross cells never visited. The `touid` must be the uid the MUD reports on arrival, because a walk compares it with the room entered; the mapper makes no synthetic ids. Leave out the exit of a cell that cannot be entered. | A factory that raises, or returns something not callable, is logged and the search runs without assumed exits. A provider that raises, and each bad item (not a dict, empty `dir`, `touid` that is `-1`, `*`, `**` or the room itself, a bad cost), are skipped and logged once after the search. |
| `room.marker.register(owner_id, callback)` | `callback(room: dict) -> list[str]`, room being a copy of the room dict. The strings are drawn inside the room box on the area map (cut to a few characters). Markers are never stored. | A callback that raises or returns something other than a list of strings is logged at ERROR and the room gets no markers. |
| `room.kind.register(owner_id, callback)` | `callback(room: dict) -> str or None`, room being a copy of the room dict. The kind is one word of 1 to 32 characters, such as `shop` or `healer`, that a map window draws as a fill. None or `""` means no kind. Kinds are never stored, and registering or unregistering raises `local`. It is not a marker: markers are free text drawn in the area page, a kind is one semantic word a client maps to a colour or an icon. | A callback that raises, or returns something that is not None or a text of 1 to 32 characters, is logged at ERROR (once per snapshot) and the room gets no kind. |
| `room.action.register(owner_id, name, label, callback, args=(), current=None)` | A room action a web client can list and run (#1208). `callback(uid, args) -> (ok, message)`, synchronous, called with the checked values (an omitted optional argument is left out). `args` is a list of `{name, type (exit, int, text or bool), label, required, min, max}`; at most one `exit` argument, and it is required. `current(room: dict) -> {arg: value}` (or `{dir: {arg: value}}` when the action has an exit argument) gives the values a room has now. Returns False with a warning for a bad spec, a callback that is not a plain function, a name of a mapper request (`BUILTIN_NAMES` in `_roomactions.py` holds all thirteen: `goto`, `walkto`, `stop`, `local`, `room`, `note` and the seven edit requests, so `local` is reserved too; a test derives it from what the `after_load` hooks register) or a name another owner holds; the same owner registering a name again replaces it. `room.action.unregister(owner_id)` removes the owner's actions and returns how many. | A callback that raises or returns something other than `(bool, str)` gives the client `action_failed` and is logged at ERROR with its traceback; a `current` that fails gives `current: null`. |
| `terrain.color.register(owner_id, colors)` | `colors: {terrain: "#rgb" or "#rrggbb"}`, the fill of rooms by terrain. A terrain without a colour gets a stable colour from the first byte of its sha256 (never `hash()`), a room without terrain is `#222`. | A non-mapping is ignored with a warning; invalid colours are dropped with one warning. |

Every step dict given to the movement and `walk.step` callbacks also carries `walk_id` (#1040), an int that is the same for every run of one `goto`, walk or `resume` and different for each new one. A walk keeps its id through its steps, rerouting and detours. An adapter that holds back later runs of a walk can reset when `walk_id` changes; one that ignores it is unaffected. The key is not in `path.get` steps or `walk_started` and `walk_step` events.

The requirement callback runs at most once per distinct requirement in one search, always on the event loop, so it may call `self.api(...)` and log. The marker and kind callbacks also run on the event loop: the `area` page calls it for every room before it hands the rooms to the worker thread. A walk calls the movement callback with one step at a time; the `goto` command calls it with the whole path, or with each part of it when later steps have pre-step commands (the commands go first, then the part's moves), so an adapter can return a speedwalk such as `run 3n2e`. Commands are sent with `SendDataDirectlyToMud`. The preference callback also runs on the event loop: before a search it is asked about each exit that shares a destination with another exit from its room (the graph keeps an index of them), and the worker thread only looks the answers up. The assumed exit factory also runs on the loop, once per search (`path.get` and the threaded searches alike); the provider it returns runs in the worker thread, so it must be pure and thread-safe: no API, database or log calls, and it reads only the snapshot the factory took. The mapper logs the provider's failures on the loop after the search.

## Pathfinding

`path.get(start, target, max_depth=None, portals=True, recalls=True)` runs Dijkstra over the in-memory graph.

- `portals=False` never uses the exits from `*`, and `recalls=False` never uses the exits from `**`. These are the same exits the `noportal` and `norecall` room flags block. A room's own custom exit, such as `enter portal`, is not a portal.

- The cost of a path is the sum of the exit costs. Ties go to the path with fewer steps. Between two exits from the same room to the same room with an equal cost, the one the `exit.preference.register` callback prefers is taken (#896): a cexit that opens a door beats the plain exit that cannot be walked.
- Assumed exits (`exit.extra.register`, #905) cost the provider's cost plus 1, so a known route is preferred. On an equal total cost the path with fewer assumed steps wins, then the one with fewer steps; with no provider the order is exactly as before. From a room the graph stores, an assumed exit is used only where the room has a stored exit in the same direction whose destination is unexplored (`-1`); from a node the graph does not store, every exit the provider gives is used. The requirement callback, blocked exits, `allowed` and the depth limit apply to assumed steps like any other. Assumed exits live only in a search result and the walk's step list, and are never written to the map database or the graph. `path.get` and `walk_step` show them with `"assumed": true`.
- Exits from anywhere (`*` and `**`) count as exits of every room, so a portal costs what its exit costs. A room with the flag `noportal` blocks `*` and a room with `norecall` blocks `**`. A start uid that is not in the graph still gets these exits.
- Exits with `touid` `-1`, and exits the requirement callback blocks, are never used.
- The depth limit (the `maxdepth` setting when `max_depth` is None) prunes any path that would pass the limit. It bounds the search: a target whose cheapest route is longer than the limit is unreachable, even if a costlier, shorter route exists.
- `start == target` gives cost 0 and no steps. An unreachable target gives None.

## Walking

A walk has four states: `idle`, `searching`, `walking` and `stopped`.

- `walk.start(target, portals=True, recalls=True)` starts a path search from the current room and returns True once it has started, with the walk `searching`. When the search finishes it raises `walk_started` and sends only the first step. A target with no path arrives later as `walk_failed`, reason `no path`. It returns False, raising `walk_failed` with reason `current room unknown`, when the current room is not known.
- Arrivals while `searching` are ignored. If the character moved when the search ends, the walk stops with `walk_failed`, reason `moved during search`; a search that raised stops it with reason `search failed`. `walk.clear` during a search stops it and the late result is dropped.
- Each `room.current.set` is given to the walk. The arrival of the step's target sends the next step (`walk_step`), or finishes the walk (`walk_done`). An arrival at the room the step left from, for example after `look`, is ignored.
- An arrival anywhere else re-paths from there and continues when the `reroute` setting is on, up to 3 times. Otherwise the walk stops with `walk_failed`, reason `unexpected room`.
- `walk.clear` stops the walk and keeps its target. `walk.restart` searches a path from the current room to that target and returns like `walk.start`. A MUD disconnect stops an active walk. `room.current.clear` leaves a walk alone: a custom exit can pass through an unnumbered room, and the walk goes on when the step's destination is reached. While the room is unknown `resume` answers that it is not known, and a reroute or goto search that finishes then sends nothing (`moved during search`).
- `goto.start(uid, portals=True, recalls=True)` is the whole-path send of the `goto` command, which calls it with both False when `-n` (`--noportals`) is given (#1209). It returns True once the search has started and False, sending nothing, when the current room is not known. A path with steps raises `goto_started` (target, start room, `walk_id`, step count) once it is sent, also when `resume` restarts the goto; no path, already there and a move during the search raise nothing. The result is also the existing client lines (`going to <uid>: <commands>`, `going to <uid>: <N> steps, sent by a plugin` when a movement callback sent the steps itself and returned no commands, `going to <uid>: already there` when no step is needed, `no path to <uid>`, `not going to <uid>: you moved during the search`, `the path search to <uid> failed`). It clears the earlier goto target and, for a path with steps, stores the new one with the options for `resume`.
- `goto_target` (a `GotoTarget`: target, portals, recalls) is stored by `goto` when its path has steps. `resume` uses it first: unknown room fails; the current room being the target clears it and does nothing; otherwise it searches from the current room with the stored options and sends the path through `_goto_found`, keeping the target when there is no path. Without one, `resume` uses `Walk.can_resume()` (stopped or walking): in the target room it finishes the walk, a walking (stalled) walk is stopped silently and then restarted, a stopped walk is restarted. `stop` stops the walk and clears the target. Arriving at the target clears it (`room.current.set`), and `walkto`, `next`, `walk.start` or a new `goto` clear it; a disconnect keeps it. `last_destination` (a `GotoTarget`, #1209) is set when a `goto` search or a walk starts (`goto`, `goto.start`, `walkto`, `next`, `walk.start`) with the options it used, and is not touched by arrival, `stop`, a failed path or a finished walk; a disconnect clears it and `where` with no room reads it (a room no longer in the store is reported, not searched). A stopped walk is set idle by an arrival at its target, and a walking one is done on reaching its target even off its path.
- The walk keeps `portals` and `recalls` for its reroutes and `walk.restart`. `walkto`, `next` and `goto` use portals and recalls unless `-n` is given.
- Doors and refused steps. The mapper does not know whether a door is closed; a game adapter tells the walk when the MUD refuses the current step with `walk.refusal.set(kind, command="")`. `closed` with a non-empty `command` sends the command and then the step's move again through the movement callback, once per step, and raises `walk_step` again with the same index and `commands` holding the command then the move. `blocked`, `closed` without a command, or a second `closed` on the same step marks the exit (`fromuid`, `dir`) blocked for this walk and searches around it from the current room. That detour follows the `reroute` setting and the limit of 3 reroutes, and the blocked exits stay for the rest of the walk. It stops the walk with `walk_failed`, reason `blocked exit` when the setting is off or the limit is reached, or `no route around blocked exit` when no path is left. The blocked exits live in memory only: the map database and graph are never changed, and a new `walk.start` or `walk.restart` clears them. `walk.refusal.set` returns True when it acted, and False, sending nothing, when no step is waiting or `kind` is unknown. The `walk.step.register` callback lets an adapter send `open <dir>` before the move of a step it knows to be closed. The mapper holds no game message text: the adapter recognises the refusal.
- A step that came from an assumed exit is an ordinary step: a refusal blocks it for this walk through `walk.refusal.set`, and an arrival anywhere else than its `touid` blocks it too before the reroute, so the new search goes around it.
- A walk only starts from `walk.start` or a command. Arrivals while `idle` or `stopped` send nothing.

## Threading

Walks (`walk.start`, `walk.restart` and reroutes) and the commands `find`, `goto`, `where`, `speedwalk`, `walkto`, `next` and `resume` run the pathfinder in a worker thread, so a long search does not stall the event loop. The search does not run in parallel with the loop, as Python runs one thread at a time; it frees the loop, which keeps running between the switches. A command answers at once with a line like "finding a path to X" and reports its result in a later line to the client. A sorted `find` (`-s`, or the `find_sort` setting) measures every matching room with one `find_distances` search in the worker thread, which pops rooms in the same order as `find_path` with its default options, so each count equals the steps `find_path` gives; the limit is applied after the sort. It sets the list `next` follows when the table is sent, and a newer `find` or `room.next.set` drops a sorted find that is still searching.

- **Copy-on-write views.** A search reads a frozen view of the graph. Taking the view shares the graph's outer dicts, and the first write after it copies them, so writes on the loop never change what a worker reads and no lock is needed. Per-room exit dicts are replaced on a write, never mutated.
- **Requirement callbacks stay on the loop.** Before the search the plugin asks the callback about every distinct requirement in the map and gives the worker a lookup, so adapters keep the API and the log. A requirement missing from the answers blocks its exit.
- **`path.get` stays synchronous** and runs on the event loop.
- **`load_graph` stays synchronous** at plugin load. The database connection belongs to the loop thread, and an adapter may write rooms right after load.
- **Web pages draw in a worker too.** The `area` page reads the area and its rooms on the loop, asks the marker callback for each room's markers (adding a `markers` list to a copy of each room dict), reads the `room` query value, takes `graph.freeze()`, `current_room` and the active terrain colours, then draws with `await asyncio.to_thread(draw_area_svg, ...)`. The worker only reads the frozen view and the room dicts; it never calls an API or the database.
- A search result is dropped when the plugin unloads or the walk was stopped or restarted meanwhile.
- **The `local` data is assembled in a worker too (#1213).** `_local_map(center, track=False)` reads the rooms, notes, area names, markers, kinds and requirement answers on the loop (`_locked_exits` asks `_allowed()` once per distinct requirement, only for exits that have one), takes `graph.freeze()`, then runs `build_rooms` (`_local.py`) with `asyncio.to_thread`. The builder is pure: no API, database or log calls.
- **Backups stay on the loop.** The sqldb connection uses `check_same_thread=True` and belongs to the loop thread, as `purge` and `dbbackup` already assume; a worker would need a second connection. A backup of a map of 30,000 rooms and 90,000 exits (9.3 MB) took 0.65 s, so the daily one stalls the proxy that long once a day, at 09:00 UTC.

## Web pages

`plugins.client.mapper` depends on `plugins.core.web` and, in an `after_load` hook (priority 60), registers four routes with `web.route.add`. It keeps each returned path in `web_paths`, so links use the real paths and a refused route only loses its links. Pages are GET only and need the web session; the web core enforces both (405, 401). See the [web system](web_system.md) and [ADR-0022](../decisions/0022-the-web-plugin-serves-token-links-and-session-gated-plugin-routes-over-a-get-only-standard-library-server.md).

| Path | Kind | Content |
| :--- | :--- | :--- |
| `/client/mapper` | table | Areas with room and unexplored counts; the uid links to the area map. |
| `/client/mapper/area?uid=` (and `&room=`) | svg | The area map, one nested `<svg>` per z level. A room box shows its uid and markers inside and its name under it, filled by terrain colour (`fill` attribute; CSS sets only strokes). With `area_path` set, a box links to `area?uid=<area>&room=<uid>`; the selected room (when in the area) gets the `selected` class and a script-free details panel, a nested `<svg class='panel'>` of `<text>` and one `<a>` to the room page, its lines wrapped and never cut. |
| `/client/mapper/room?uid=` | table | Room details as lines, exits as rows linking to the target rooms. |
| `/client/mapper/find?name=` | table | Rooms whose name has the text, with column filters, sort and paging. |

- **Renamed in #871, restored in #877.** #871 renamed the pages `area` and `room` to `areamap` and `roominfo` because providers and routes shared one path table. #877 serves providers under `/data/`, so the pages are `area` and `room` again (the `room=` query parameter is unchanged); the providers are at `/data/client/mapper/room` and `/data/client/mapper/area`.
- **Map.** Rooms are boxes at their stored x and y (y grows downwards) when those spread the rooms: on every z level each room has an int x and y and no two share an `(x, y)`. Otherwise (Aardwolf sends one coordinate for a whole area) the whole area, z included, is laid out from its exits by `_positions`: a breadth-first walk from the current room (else the lowest uid) puts each neighbour one step away in its compass direction (`u`/`d` change z), a taken cell moves the room to the nearest free one, and each part the exits do not connect starts two columns right of the parts before it. The layout is deterministic and pure, so it runs in the worker. Rooms are boxes at those positions, with a `<title>` tooltip of uid and name and a link to the room page. A line joins two rooms of a level; an exit that leaves the area is a `leaves` stub (a dot when it has no compass direction); an exit to another z level or `u`/`d` is an arrow; an unexplored exit is a dashed stub. Room classes: `current`, `unexplored`, `noportal`, `norecall`.
- **Errors.** A missing or empty `uid` is 400. An unknown area (no `areas` row and no rooms) or room is 404, through the web core's `error` kind. `find` never returns 404 and rejects a `name` over 200 characters with 400.
- **Escaping.** MUD text in SVG goes through `xml_text` (invalid XML characters dropped, then `html.escape`). Text in HTML cells and lines goes through `colorcode.escape` first, as `showroom` does. Link hrefs are built with `urlencode`.
- **SQL.** `find` builds its statement from fixed fragments (`SEARCH_COLUMNS`) and binds every value; `%`, `_` and `\` in a search text match literally.
- The pure builders are in `src/bastproxy/plugins/client/mapper/libs/_pages.py`, the queries in `MapStore.area_counts`, `get_rooms` and `search_rooms`.

## Web requests

An `after_load` hook (priority 60), `_phook_add_web_requests`, registers `goto`, `walkto`, `stop`, `room` and `note` with `web.request.add`, all with `view_only=False`, so core refuses a view-only session and the mapper checks nothing itself. The handlers are `MapperRequests` in `src/bastproxy/plugins/client/mapper/libs/_requests.py`, which takes callables (bound plugin methods) and not the plugin, like `LayoutRequests`. `goto` calls `_api_goto_start` and `walkto` calls `_start_walk(uid, True, portals=p, recalls=p)`, so messages go to all clients through `_tell`; the request context holds only the socket id, so the requester cannot be targeted. `stop` uses `_stop_lines`, shared with `_command_stop`; `room` uses `_request_room`. Validation order: `uid` (`bad_request`), room exists (`unknown_room`), current room (`no_current_room`).

A second `after_load` hook (priority 60), `_phook_add_web_local_request`, registers `local` (#1213) with `view_only=False`, because the read-only `room` request refuses view-only sessions today. Its handler, `LocalMapRequest.handle` in `_requests.py`, is async: `uid` (`bad_request`), room exists (`unknown_room`), then `_local_map(uid)` with `track=False`, so it does not change the tracked rooms, the current room or a walk. A reply is the same data as the `local` provider, centred on that room.

A third `after_load` hook (priority 60, after the others), `_phook_add_web_edit_requests`, registers `exitchange`, `exitrename`, `ignoreexits`, `exitdel`, `purge`, `actions` and `action` the same way, all `view_only=False`. The handlers are `MapperEditRequests` in `src/bastproxy/plugins/client/mapper/libs/_editrequests.py` (`MapperRequests.table()` still lists five). They call the `_edit_*` methods, so an `EditError` code passes through unchanged (`unknown_room`, `unknown_exit`, `plain_exit`, `bad_name`, `exit_exists`). A text value (`uid`, `touid`, `dir`, `new`, `action`) is checked for type, length and control and surrogate characters before anything runs, and exit names match exactly. `purge` calls `_purge_room`, shared with `purge -r`: backup first, and when the backup fails nothing is deleted. A `text` or `exit` argument of an action is refused with `bad_request` when it has a control (Unicode Cc) or surrogate (Cs) character, so a callback never gets a newline. `action` runs the callback of the registry `plugin.room_actions`; the order of its checks is `bad_request`, `unknown_action`, `bad_request` from the arguments, `unknown_room`, `unknown_exit`, then the callback. A client value is never built into a command string. After a real change to a room other than the current one, and after a successful action, `_request_edited(uid)` calls `_current_changed()`, which raises `room` and `local` (and `area` when the current area differs from `published_area`), whether or not the last `local` snapshot showed the room; the write itself has already called `_room_touched`, which for the current room raises the same providers and for another room calls `_local_touched` and raises `local` when the last `local` snapshot showed it. The web plugin's `ProviderSubscriptions.changed` keeps one timer per topic, so raises of one topic inside its debounce window become one update. `_eventcb_plugin_unloaded` drops an unloaded plugin's actions. See [ADR-0029](../decisions/0029-plugins-add-named-socket-requests-through-webrequestadd.md) and the [mapper page](../client/mapper.md#web-requests).

## Data providers

An `after_load` hook (priority 60) registers three `json` providers with `web.provider.add`, `room` (`_provider_room`), `local` (`_provider_local`, async) and `area` (`_provider_area`), and keeps the accepted names in `web_providers`; only those are ever raised with `web.provider.changed.raise`. The snapshots are read from `current_room` and the store on each request; the room's markers come from the marker callback (a failing one gives none). The `area` `url` is `web_paths["area"]` with `?uid=<quoted area uid>`, without `room=`.

`_provider_local` calls `_local_map(current_room, track=True)`, which runs `rooms_within` (breadth first over `graph.exits_from`, in `_graph.py`) to `localdepth` steps, reads the rooms with one `store.get_rooms` and asks the marker callback on the loop, then runs `local_positions` (`_pages.py`: stored coordinates when they spread and fit every compass exit between the rooms, else `_exit_layout`, shifted to put the current room at the origin) in `asyncio.to_thread` on a frozen graph. The result also carries `area` (`{uid, name}` of the centre room's area, or null) and `areas` (`{area uid: name}` for the non-empty areas among the rooms, `""` when no name is stored). Each room gets, only when there is something to say, `note`, `details` (one `key: value` line per non-blank text entry of the room's details, sorted by key; other values are skipped) and `kind`, and each exit `has_requirement`, `locked` and `one_way`. A note or the details text is cut to 500 characters with an ellipsis. `has_requirement` is any requirement; `locked` is a requirement the active requirement callback refuses now (no callback means nothing is locked; a callback that raises is logged and locks the exit); `one_way` follows the original MUSHclient mapper (`is_one_way` in `_local.py`): for an exit named `n`, `s`, `e`, `w`, `u` or `d` into a stored room it is set when the opposite exit of that room is missing, unexplored or leads to another room (another exit leading back does not count, and a self-loop in one of those directions is one-way unless the opposite direction also leads to the same room); for a custom exit any stored exit of the destination back to the room counts and a self-loop is not one-way. Unexplored exits, exits to rooms not stored and exits from `*` and `**` are never marked or counted. The raw requirement is never sent. The result also carries `colors`, one `terrain_color(terrain, self._active(self.terrain_color_maps))` entry for every distinct terrain among the rooms (including `""`), resolved on the loop. The `ev_<plugin_id>_var_localdepth_modified` handler raises `local`.

`_current_changed` raises `room`, `local` and then `area` when `(uid, name)` of the current area differs from `published_area`. It is called on `room.current.set` (every time), on `room.current.clear` and the disconnect when a room is forgotten, `map.batch.add` when it changed rows, and, through `_room_touched(uid)`, when the written room is the current room: `room.add`, `room.flag.add`/`remove`, `room.remove`, `exit.add`/`remove`. `area.add` raises `area` only when the current area is renamed; `area.remove` raises both when the current room was in it. The plugin also remembers the rooms of the last `local` snapshot plus the destinations of their exits (`local_rooms`, the destinations decide `one_way`) and the areas shown (`local_areas`). A write to one of those rooms (a note, an exit, a flag, a removal; `_local_touched`), the rename of an included area, or the removal of an included area or of rooms in it, raises `local` only, and so do `room.kind.register`, `room.kind.unregister` and the unload of a plugin that had a kind callback. A write to any other room raises nothing, except an edit made by a web request: `_request_edited` (#1208) raises `room` and `local` for it, so `local` may be raised twice for a room the snapshot showed, and the web plugin merges those into one update. `local_rooms` is empty until the first snapshot, and again when the current room is not known. See [ADR-0025](../decisions/0025-the-web-plugin-serves-pages-and-a-client-websocket-from-one-listener-with-shared-sessions-and-data-providers.md).

## Change detection

`room.add` on a stored room compares the update with what is stored and raises `room_mismatch` with the `differences`:

- `name`, `terrain`, `x`, `y`, `z` as `(old, new)` and `details` as `{key: (old, new)}` (keys both sides have). These are updated and reported. A missing or `None` update value is not compared.
- `area` as `(old, new)` when both are non-empty. The stored area is kept until `accept`. An empty stored area is filled without a report.
- `exits` as `{dir: (old, new)}`. An existing exit whose known `touid` differs is reported and keeps its stored `touid` until `accept`. A new direction is added and reported as `(None, touid)`. A stored plain direction (`PLAIN_DIRECTIONS`: `n s e w u d ne nw se sw` and the long forms) the update lacks is reported as `(touid, None)` and kept. A custom exit is never reported as removed; one whose command is literally a plain direction is treated as plain. A `-1` on either side is never a difference.
- A room with the `ignoreexits` flag skips the exit comparison and its exits are written as given. `room.add` keeps this flag when the update's flags leave it out; a call without `flags` keeps the stored flags.

An exit that already exists keeps its stored `cost` and `requirement`, only `exit.add` changes them. `room.add` never deletes an exit. The held update is kept per room in memory (lost on reload) until a matching `room.add`, `room.remove` or `area.remove`. `accept [uid]` runs `room.add(update, accept=True)`, which writes the area and `touid`s as given and raises no `room_mismatch`, then removes the stale plain exits. `purge -a` stays for a replaced area.

## Map edits

`src/bastproxy/plugins/client/mapper/libs/_edit.py` holds `delete_exit`, `delete_exits_between`, `change_exit`, `rename_exit` and `set_flag`: plain functions over `(store, graph, uid, ...)` that raise `EditError(code, message)` with the code `unknown_room`, `unknown_exit`, `plain_exit`, `bad_name` or `exit_exists`. Every check runs before the first write; then the database is written, then the graph, through `MapGraph` methods (there is no path cache to clear). The virtual rooms `*` and `**` and the uid `-1` are never a room to edit. A repeated edit that changes nothing succeeds and writes nothing. `MapStore.remove_exits_to` and `MapStore.rename_exit` back them.

The plugin wraps them in `_edit_*` methods that call `_room_touched` after a real change, so a web provider of the current room is raised; the commands `exitdel`, `exitchange`, `exitrename`, `noportal` and `norecall` call those methods and print their result, and the web requests call them too (#1208). `_api_exit_remove` and `room.flag.add`/`remove` are unchanged. A game update after an edit follows the rules of [Change detection](#change-detection): `room.add` keeps an edited destination and reports it, adds a deleted exit again as a new one, and keeps `noportal` and `norecall` unless the update lists its own flags.

## Batch writes

`map.batch.add` writes many rows in one call, one sqlite transaction and one commit. It is synchronous and never awaits.

- **Input.** `areas` is a list of `area.add` dicts, `rooms` a list of `room.add` dicts (embedded `exits` included), `exits` a list of dicts with the keys of `exit.list`, and `notes` a dict `{uid: text}`. Rows are written in that order, a room before its embedded exits.
- **Limit.** A call takes at most `BATCH_LIMIT` (1000) rows, embedded exits counted. A bigger batch is refused with a warning, returns None and writes nothing. The caller sends slices and yields (`await asyncio.sleep(0)`) between calls.
- **Bad items.** An item that `room.add`, `exit.add` or `area.add` would refuse, or a note for a room that is neither stored nor in the batch, is skipped and counted in `skipped`, with one warning per batch. A `sqlite3.Error` propagates with nothing written and the graph untouched.
- **`overwrite=True`.** Behaves like `room.add(..., accept=True)` and the per-item exit apis: rooms and areas are replaced, an explicit exit takes the new cost and requirement (as `exit.add`), an exit embedded in a room keeps its stored cost and requirement and only updates its `touid` (as `room.add`), flags are written as given, and an unexplored touid never replaces a known one.
- **`overwrite=False`.** Fills gaps only: a stored area is kept, a stored room keeps every field and gains only the flags it lacks, a stored exit keeps its cost and only fills an unexplored touid or a missing requirement, and a note is set only where there is none or it is empty.
- **Events.** No `room_changed` or `room_mismatch` is raised, so a batch does no change detection; use `room.add` for that. One `map_changed` with the counts is raised when a row changed.
- **Counts.** `areas`, `rooms`, `new_rooms`, `exits`, `new_exits`, `notes` and `skipped`. `exits` counts every exit written and `new_exits` those whose `(fromuid, dir)` was not stored before the batch, so `exits - new_exits` is the number of stored exits changed. A key repeated within a batch counts once.
- **Graph.** Updated after the commit from the merged values, so a view from `freeze()` taken before the batch never changes.

## APIs

All are `plugins.client.mapper:<name>`. Names follow [ADR-0004](../decisions/0004-api-names-are-resource-first-and-cmdq-is-renamed-mudcmds.md).

| API | Returns |
| :--- | :--- |
| `area.add(uid, name="", flags=(), details=None)`, `area.get(uid)`, `area.list()` | bool, dict or None, list |
| `area.remove(uid)` | the number of rooms removed, with their exits and notes |
| `room.add(room, accept=False)`, `room.get(uid)`, `room.remove(uid)` | bool, the room with `exits` and `note`, bool |
| `room.flag.add(uid, flag)`, `room.flag.remove(uid, flag)` | bool (False for an unknown room, or a flag not set) |
| `room.list(name=None, area=None, flag=None, limit=None)` | rooms; `name` is a case-insensitive substring |
| `room.list.unexplored(area=None)` | rooms with an exit whose `touid` is `-1` |
| `room.current.set(uid)`, `room.current.get()`, `room.current.clear()` | None, the uid or None, bool. `set` also publishes the uid as the `libs.state` value `client.mapper.room.current`; `clear` and `ev_libs.net.mud_muddisconnect` remove it. `clear` returns True when a room was known, raises no `room_arrived`, and leaves the walk and goto alone |
| `room.next.set(uids)` | bool. Replaces the list `next` walks (the one `find` keeps), starting at the first uid; `next <index>` counts from 1. An empty list, a non-list value or an item that is not a non-empty string is refused with a warning, returns False and keeps the previous list. The uids are not checked against the map. It also drops a sorted `find` that is still searching |
| `room.note.set(uid, text)`, `room.note.get(uid)`, `room.note.remove(uid)` | bool, str or None, bool |
| `map.batch.add(areas=None, rooms=None, exits=None, notes=None, overwrite=True)` | the counts dict, or None when over `BATCH_LIMIT` |
| `exit.add(fromuid, dir, touid="-1", cost=1, requirement=None)`, `exit.remove(fromuid, dir)`, `exit.list(fromuid)` | bool, bool, list of dicts |
| `path.get(start, target, max_depth=None, portals=True, recalls=True)` | `{"start", "target", "cost", "steps": [{"fromuid", "touid", "dir", "cost", "requirement"}]}` or None |
| `requirement.register`, `requirement.unregister`, `movement.register`, `movement.unregister`, `walk.step.register`, `walk.step.unregister`, `exit.preference.register`, `exit.preference.unregister`, `exit.extra.register`, `exit.extra.unregister`, `room.marker.register`, `room.marker.unregister`, `room.kind.register`, `room.kind.unregister`, `terrain.color.register`, `terrain.color.unregister` | None |
| `room.action.register(owner_id, name, label, callback, args=(), current=None)`, `room.action.unregister(owner_id)` | bool, the number of actions removed |
| `goto.start(uid, portals=True, recalls=True)`, `walk.start(target, portals=True, recalls=True)`, `walk.restart()`, `walk.clear(reason="stopped")`, `walk.refusal.set(kind, command="")` | bool |
| `walk.get()` | `{state, target, steps, index, reroutes, blocked}`, `blocked` being the `(fromuid, dir)` exits the walk avoids after a refused step, state being `idle`, `searching`, `walking` or `stopped` |

## Events

| Event | Arguments |
| :--- | :--- |
| `ev_plugins.client.mapper_room_arrived` | `uid`, `previous` |
| `ev_plugins.client.mapper_room_changed` | `uid`, `new` |
| `ev_plugins.client.mapper_room_mismatch` | `uid`, `differences` |
| `ev_plugins.client.mapper_map_changed` | `areas`, `rooms`, `new_rooms`, `exits`, `new_exits`, `notes`, `skipped` |
| `ev_plugins.client.mapper_walk_started` | `target`, `steps` |
| `ev_plugins.client.mapper_goto_started` | `target`, `start`, `walk_id`, `step_count` |
| `ev_plugins.client.mapper_walk_step` | `index`, `step`, `commands` |
| `ev_plugins.client.mapper_walk_done` | `target` |
| `ev_plugins.client.mapper_walk_failed` | `target`, `reason`, `uid` |

## Settings

| Setting | Default | Meaning |
| :--- | :--- | :--- |
| `maxdepth` | 300 | the most steps a path may have |
| `shownotes` | True | show a room's note when entering it |
| `reroute` | True | find a new path when a walk ends up elsewhere or an exit is blocked |
| `find_limit` | 50 | the most rooms `find` lists, 0 for no limit |
| `find_sort` | False | `find` lists the nearest room first; it then searches every match, not only the first `find_limit` |
| `localdepth` | 10 | the most steps from the current room the `local` provider includes (1 to 50) |
| `daily_backup` | True | back up the map database every day at 09:00 UTC; the `mapper_backup` timer is always added, `enabled` follows the setting, and `ev_plugins.client.mapper_var_daily_backup_modified` toggles it |
| `backups_kept` | 7 | the number of scheduled backups to keep, `int_range(1)` |

The timer is added in its own `after_load` hook with `catchup=True` and an anchor of `0900`, so the timers plugin makes up one missed slot after a restart or a reload and never repeats it. The mapper depends on `plugins.core.timers` for that. A failed backup still counts as fired.

## Commands

`#bp.client.mapper.find`, `goto`, `walkto`, `next`, `resume`, `stop`, `where`, `speedwalk`, `showroom`, `purge`, `backup`, `note`, `accept`, `ignoreexits`, `areas`, `unmapped`, `exitdel`, `exitchange`, `exitrename`, `noportal` and `norecall`. See [Mapper](../client/mapper.md).

An adapter's commands, added with `command.add.for.plugin`, appear under `#bp.client.mapper` in a help section named after the adapter. Their code, logs and errors belong to the adapter.
