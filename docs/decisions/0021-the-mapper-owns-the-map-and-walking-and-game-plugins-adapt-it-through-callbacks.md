---
title: "ADR-0021: The mapper owns the map and walking, and game plugins adapt it through callbacks"
description: The mapper plugin owns the map, pathfinding and walking; game plugins feed it rooms and register requirement and movement callbacks.
date: 2026-11-24
audience:
  - contributors
tags:
  - adr
---

# ADR-0021: The mapper owns the map and walking, and game plugins adapt it through callbacks

## Status

Accepted

## Context

Issue #754: bastproxy has no mapper, and the only mappers so far (the old Aardwolf mapper of bastproxy and the Aardwolf MUSHclient mapper) are Aardwolf-only. Rooms, exits and paths are not specific to one game. The issue called for a core plugin that is not required. The loader marks every `plugins.core` plugin as required, so the plugin is `plugins.client.mapper`: it loads at startup and can be unloaded.

## Decision

- **Split.** The mapper owns the map (areas, rooms, exits, notes), a Dijkstra pathfinder and a step-by-step walk engine. A game plugin is an adapter: it feeds rooms and exits, reports the current room and registers two callbacks.
- **Storage.** One sqlite database `map` per proxy home, created with `plugins.core.sqldb:database.add` (ADR-0014) and no `directory`, so the default plugin data directory applies. The tables follow the MUSHclient layout: `areas`, `rooms`, `exits`, `bookmarks`, `storage`. Exits from anywhere are exits from the virtual rooms `*` (portals) and `**` (recall). The Aardwolf `level` column becomes `requirement`, JSON text.
- **Requirement callback.** `requirement.register(owner_id, callback)` with `callback(requirement, exit_dict) -> bool`. The requirement is an opaque JSON value. It is only called for an exit that has one, once per distinct value and kind of exit (room exit, `*` or `**`) in one search, on the event loop: a walk or command search asks it for every such pair in the map before the search starts and gives the worker a lookup. The kind is part of the key because a game may judge a portal or a recall differently from a room exit. A callback that raises blocks the exit. With no callback, exits are allowed. (amended 2027-01-01 by #1244)
- **Movement callback.** `movement.register(owner_id, callback)` with `callback(steps: list[dict]) -> list[str]`. A walk calls it with one step; `goto` calls it with the whole path, so a game can send a speedwalk. A callback that raises or returns bad data falls back to each step's direction. The most recent registration is active and an unloading owner's callbacks are dropped.
- **Arrival.** The adapter calls `room.current.set(uid)`. The mapper does not parse GMCP. It raises `ev_plugins.client.mapper_room_arrived` and gives the arrival to the walk in the same call. When the character is in a room the game does not number, the adapter calls `room.current.clear()`: the current room becomes unknown and the published value is withdrawn, without a `room_arrived`, and a walk or goto under way is left alone (#1214).
- **Walking.** A walk sends the next step only when `room.current.set` confirms the last one. An arrival at the room the step left is ignored. An unexpected room is rerouted (setting `reroute`, at most 3 times) or stops the walk. `walk.restart` resumes a stopped walk. `walk.start` and `walk.restart` return True once a search has started, the walk is `searching` and a missing path arrives later as `walk_failed`, with the extra reasons `moved during search` and `search failed`. A walk starts only from `walk.start` or a command, and a MUD disconnect stops it. `walk.start` and `path.get` take `portals` and `recalls` (default True) to leave out the exits from `*` and `**`; the walk keeps them for reroutes, and `walkto`, `next` and `goto` search with them unless `-n` is given; the mapper also keeps the last destination of a goto or walk with those options for `where` with no room and for `resume`, and a disconnect forgets it. `goto` stores its target (with its path options) when the path has steps, and `resume` follows it before any walk: it sends the remaining path from the current room. `stop` keeps what `resume` continues: a stopped walk, and a stopped goto, which is kept apart from the goto under way; reaching the target, `walkto`, `next` or another `goto` forget it. Of a stopped walk and a stopped goto the one started or restarted last wins. `resume` also restarts a stalled walk from the current room. With nothing unfinished, and no walk searching or movement of a plugin recorded, it starts a goto to the last destination when the character is elsewhere. A stop on request (`stop`, the web request or `walk.clear`) raises `ev_plugins.client.mapper_travel_stopped` with what was stopped, so that a game adapter can clear what the game still holds; a disconnect does not. An adapter that moves the character itself records it with `travel.set(owner_id, label)` and removes it with `travel.clear(owner_id)`; `stop` and the web request name it, forget it and raise `travel_stopped` with it, and the adapter ends the movement. A run the game reports with `character.running.set` is also something `stop` and the web request stop: the event then has `game_run` True, and the report is left for the adapter to change. (amended 2026-11-25 by #798, 2026-11-29 by #892, 2026-12-01 by #893, 2026-12-31 by #1209, 2027-01-01 by #1230, #1231, #1235, #1234)
- **Searching.** Walks and the commands `find`, `goto`, `where`, `speedwalk`, `walkto`, `next` and `resume` run the pathfinder with `asyncio.to_thread` on a copy-on-write view of the graph, queued with `libs.asynch:task.add`. Commands answer at once and report the result in a later line.
- **Change detection.** `room.add` on a stored room raises `ev_plugins.client.mapper_room_mismatch` when something differs. Name, terrain, coordinates and details are updated and reported. A stored non-empty area and the `touid` of an existing exit are kept when the update contradicts them, and reported until the user accepts them with `accept` (`room.add(..., accept=True)`). A new direction is added and reported. A stored-only exit is reported only when it is a plain direction (`PLAIN_DIRECTIONS`), never a custom exit. A room with the `ignoreexits` flag, a user-owned flag kept by `room.add`, skips the exit comparison. Stored exits are never deleted by `room.add` and an unexplored target (`-1`) never overwrites a known one. `accept` removes the stale plain exits; `purge` stays for a replaced area. (amended 2026-11-25 by #795, #796, #797)
- **Batch writes.** `map.batch.add` writes areas, rooms (with embedded exits), exits and notes in one synchronous call and one sqlite transaction (`Sqldb.transaction()`), at most 1000 rows per call; the caller slices and yields between calls. It reads the stored rows once per table and merges in Python, with `overwrite=True` as `room.add` with `accept=True` and the per-item exit apis do (flags are written as given) (amended 2026-11-25 by #796) and `overwrite=False` to fill gaps only. It raises one `ev_plugins.client.mapper_map_changed` with counts instead of `room_changed` and `room_mismatch` per room, and updates the graph after the commit.
- **Commands.** An adapter may add its commands under `client.mapper` through `plugins.core.commands:command.add.for.plugin` ([ADR-0024](0024-plugins-add-commands-under-another-plugins-name-only-when-that-plugin-accepts-them.md)); the mapper sets `accepts_command_extensions_f`. (amended 2026-11-26 by #834)
- **Area map labels.** The area page shows each room's number and markers inside its box, its name under it and a terrain fill, and `area?uid=<area>&room=<uid>` adds a script-free details panel. The core stays game-neutral: `room.marker.register(owner_id, callback(room) -> list[str])` and `terrain.color.register(owner_id, {terrain: "#rgb"})` (with their `unregister`) are the adapter's hooks, run on the event loop like the other callbacks; markers are not stored. `room.kind.register(owner_id, callback(room) -> str | None)` (with its `unregister`) gives a room one display kind of 1 to 32 characters for the `local` data; it is separate from markers, which are free text. The `local` data marks an exit `one_way` as the original MUSHclient mapper does: for `n`, `s`, `e`, `w`, `u` and `d` the opposite direction of a stored destination must lead back to the exit's room, for any other exit any stored exit back counts. (amended 2026-11-27 by #868, 2026-12-31 by #1213)
- **Doors and refused steps.** The mapper does not know door state. A game adapter calls `walk.refusal.set(kind, command="")` when the MUD refuses the current walk step: `closed` with a command sends it and the move again, once per step; `blocked`, `closed` without a command or a repeated `closed` blocks the exit for this walk only, in memory and never in the map, and searches around it from the current room under the `reroute` setting and the reroute limit, ending in `walk_failed` with the reason `blocked exit` or `no route around blocked exit`. `walk.step.register(owner_id, callback(step) -> list[str])` lets an adapter add commands before a walk step's move; `goto` asks it for each step of its path and sends a step's commands before that step's move, splitting the path into parts for the movement callback. The core holds no game message text. (amended 2026-11-29 by #892, #895)
- **Exit preference.** `exit.preference.register(owner_id, callback)` with `callback(exit_dict) -> bool`, True meaning preferred (#896). `find_path` takes an optional `preferred` and relaxes the preferred exits of a room first, so on an equal cost and step count a preferred exit beats another exit to the same room, whatever the storage order. A lower cost still wins and the fewer-steps rule is unchanged; the preference only breaks the tie between exits from one room to one room. A callback that raises means not preferred. It runs on the loop, only for the exits the graph indexes as parallel, and the worker thread reads the answers.
- **Assumed exits.** `exit.extra.register(owner_id, factory)` and `exit.extra.unregister(owner_id)` let an adapter add exits the map never stored to a path search (#905), for grid-shaped areas whose cells are stored only after a visit. `factory({"start", "target"})` runs on the loop once per search and returns a provider (or None); `provider(uid) -> [{"dir", "touid", "cost"}]` runs in the worker thread over the snapshot the factory took, and must be pure and thread-safe. The adapter supplies the node ids and they must be the uids the MUD reports on arrival, since `Walk.arrived` compares them with `touid`; core treats them as opaque and makes no synthetic keys. An assumed exit costs its cost plus 1, and on an equal cost the path with fewer assumed steps wins, then the fewer steps. From a stored room an assumed exit is used only where a stored exit in the same direction leads to an unexplored room. Assumed exits are never stored, and a refused or wrongly arrived assumed step is blocked for the walk. Core wraps the provider so it never raises and logs its failures once on the loop after the search.
- **Backups.** A daily catch-up timer (`mapper_backup`, 09:00 UTC) backs the map database up through the sqldb plugin's `backupdb` into its `archive/` directory, and after a successful backup deletes the oldest scheduled ones beyond the `backups_kept` setting (default 7). Pruning deletes only files whose whole name is `<database>_scheduled-<stamp>[-N].sqlite.zip` and that are valid zips; purge, manual, upgrade and `dbbackup` files are never touched. The `daily_backup` setting turns the schedule off, and the `backup` command takes a `manual-` backup that is never pruned. Backups run on the event loop, because the connection belongs to it. (amended 2026-12-23 by #1152)
- **Map edits.** `exitdel`, `exitchange`, `exitrename`, `noportal` and `norecall` correct stored exits and the portal flags through `src/bastproxy/plugins/client/mapper/libs/_edit.py`: every check before the first write, the database then the graph, and a game update afterwards follows the change detection rules. The same edits, and `purge` of one room, are web requests (`exitchange`, `exitrename`, `ignoreexits`, `exitdel`, `purge`) that call the same methods, and an edit of a room other than the current one raises the `room` and `local` providers. (amended 2026-12-31 by #1207, #1208)
- **Room actions.** A game adapter registers a named action with `room.action.register(owner_id, name, label, callback, args=(), current=None)` and removes its actions with `room.action.unregister(owner_id)`, so a web client can list them with `actions` and run one with `action` without core knowing the game: the argument types are `exit`, `int`, `text` and `bool`, core checks every value before the synchronous callback `callback(uid, args) -> (ok, message)` runs, and a callback that fails reaches the client as `action_failed` with no exception text. A name is refused when it is one of the mapper's thirteen own request names (`goto`, `walkto`, `stop`, `local`, `room`, `note` and the seven edit requests) or another owner holds it; an unloaded plugin's actions are dropped. The registry is `src/bastproxy/plugins/client/mapper/libs/_roomactions.py`. (amended 2026-12-31 by #1208)
- **Find order and the next list.** `find -s` and the `find_sort` setting (default off) list the nearest room first. The sort runs before the `find_limit` cut, over every match, so a nearer room is never dropped for a farther one. The cost is one search, not one per room: `find_distances` is a single Dijkstra in the worker thread that ends when every match is reached and pops rooms in the same order as `find_path` with its default options, so each count equals that path's steps. The default stays the quick list: uid order, the limit first and one `find_path` per shown room. `room.next.set(uids)` replaces the list `next` walks; the sorted table sets that list when it is sent, and a newer `find` or `room.next.set` drops a sorted find still searching. (amended 2026-12-31 by #1206)
- **Run starts.** The mapper tells web clients when a run starts, so that a map window can glide back to the character, through the `run` data provider (`client.mapper.run`, `{"id": <opaque text>}`, `null` before the first run). Each goto or walk that sends a path with at least one step counts once, and a game adapter reports the game's own runs with `character.running.set(owner_id, running)`, a state the core turns into starts: a start counts when no owner was running, except the first one after a mapper run while the mapper is still moving the character, which is the same run. A game plugin that reports the end of its gotos registers with `goto.end.register` and reports each end with `goto.end.set(owner_id, walk_id)`: a goto is then one run, and running reports up to that end belong to it, as in the original MUSHclient mapper, which reports one run per goto or walk. A walk needs no report, and a newer goto or walk, `stop`, a disconnect or the plugin unloading ends the wait; there is no timer, so a lost end costs missed typed runs until one of those. Without a registered plugin, each stretch of running the game reports counts as a run. The rules are in `src/bastproxy/plugins/client/mapper/libs/_runs.py`. (amended 2027-01-01 by #1224, #1226)
- **Names.** The API names follow ADR-0004's closed action list, which has no `find`, `search`, `resume`, `purge` or `stop`: `path.get`, `exit.preference.register`, `exit.preference.unregister`, `exit.extra.register`, `exit.extra.unregister`, `room.list` and `room.list.unexplored`, `walk.restart`, `walk.clear`, `area.remove`, `room.flag.add` and `room.flag.remove`, and, with ADR-0004's `set` and `register`, `walk.refusal.set`, `room.next.set` and `walk.step.register`, and `room.action.register` and `room.action.unregister` for actions on a room; the kind callback of #1213 is `room.kind.register` and `room.kind.unregister`, and, with ADR-0004's `set`, `character.running.set` (`run` is an action, so it cannot name a resource), and `goto.end.register`, `goto.end.unregister` and `goto.end.set`, and, with ADR-0004's `set` and `clear`, `travel.set` and `travel.clear` for an adapter's own movement, and `travel.destination.set` for the room a movement is for. Commands keep the issue's names: `find`, `goto`, `walkto`, `next`, `resume`, `stop`, `where`, `speedwalk`, `showroom`, `purge`, `backup`, `note`, `accept`, `ignoreexits`, `areas`, `unmapped`, `exitdel`, `exitchange`, `exitrename`, `noportal`, `norecall`. (amended 2026-11-25 by #796, #797, #799, 2026-12-23 by #1152, 2026-12-31 by #1205, #1207, #1206, #1213, #1208, 2027-01-01 by #1224, #1226, #1231, #1242)
- **Holding a new run.** A new goto or walk is searched from the room the character is in, which is wrong while the game still runs an older one. An adapter registers `travel.hold.register(owner_id, callback)`; the mapper asks it before each new search, and a held request is searched when `travel.hold.finish` releases it, from the room of that moment. The newest request wins, there is no timeout in the mapper, and with no callback nothing changes. The names use the `travel` resource, which already covers a goto, a walk and a plugin's own movement: `run` is an ADR-0004 action word, so `run.hold.register` has no resource, and `end` is not an action word. (amended 2027-01-01 by #1237)
- **Failed gotos.** A goto the mapper accepted that ends without sending anything, and that nobody cancelled, raises `ev_plugins.client.mapper_goto_failed`, so that an adapter can try a route of its own or give a hint, whatever started the goto. The client is told before the event, so a handler's own lines follow. A refused call raises nothing: the caller has the answer at once. The mapper sets no retry limit. (amended 2027-01-01 by #1236)
- **Destination of a movement in legs.** An adapter that reaches a room in several legs names it with `travel.destination.set(uid, portals, recalls)`, because the mapper only knows the last leg and answers `resume` before the adapter hears of it. `resume` and `where` use that room until it is reached or a newer goto or walk starts. It takes no owner id, as it is the user's request, like the last destination. `resume` for it stops an active walk or recorded movement first. (amended 2027-01-01 by #1242)

## Rationale

Rooms, exits, costs and paths are the same in every game, while requirements, portals and movement commands are not. Keeping the first in one plugin and the second in callbacks lets every game plugin reuse the pathfinder and the walk engine. Stepping on confirmed arrival keeps the proxy from walking the character blindly, and never starting a walk on its own keeps it from moving a character the user did not tell to move.

## Alternatives Considered

- **Fixed level and tier fields on exits.** Rejected: they are Aardwolf rules. A JSON requirement checked by a game callback serves any game.
- **The mapper parsing GMCP.** Rejected: GMCP room data is game specific. `room.current.set` keeps the mapper independent of it.
- **Walking by sending the whole path.** Rejected for walks: it cannot stop or reroute on an unexpected room. `goto` still does it, through the movement callback.
- **A lock around the graph.** Rejected: every write on the loop would wait for the whole search.
- **A full snapshot per search.** Rejected: copying every room and exit on the loop for every search costs more than copying the two outer dicts once after a write.
- **Requirement callbacks in the worker thread.** Rejected: adapters call the API and log, and neither is thread-safe.
- **An awaitable `path.get`.** Rejected: ADR-0004 has no fitting action word, and the walks and commands are the long searches.
- **Loading the graph in a thread.** Rejected for now: the database connection belongs to the loop thread, and an adapter may write right after load. Possible follow-up.
- **A begin/commit pair for batches.** Rejected: it leaves a transaction open across the caller's awaits on the shared connection, where every other statement would nest into it.
- **A core plugin.** Rejected: the loader forces core plugins to be required.
- **A stored preference field on exits.** Rejected: it needs a schema change on `exits`, and the mark is a game rule the adapter already knows.
- **Ranking by `len(dir)`.** Rejected: it is the old proxy's Aardwolf rule; core holds none.
- **Breaking ties between different predecessor rooms.** Rejected: it needs a verdict for every exit in the map on the loop for every search.
- **Synthetic node keys for unstored cells.** Rejected: a walk compares the uid the MUD reports with the step's `touid`, so a synthetic one never matches and a reverse map would be needed in core; stored rooms can already point at unstored uids, which would give one cell two ids.
- **Storing assumed exits.** Rejected: they are guesses, and a stored guess would outlive the wrong ones and change the map database.
- **Grid knowledge in core.** Rejected: coordinates and grid formulas are game rules; core holds none.
- **A provider call per node on the loop.** Rejected: the search runs in a worker thread, and the loop would wait for every node.
- **An extra cost with no tie-break.** Rejected: on an equal cost an assumed route with fewer steps would beat a stored one.
- **Preference before fewer steps.** Rejected: a longer path whose last exit is preferred would beat a shorter one.

## Consequences

- A game plugin needs an adapter before the mapper is useful. Importing an existing MUSHclient database is adapter work.
- An adapter that cannot predict the uid the MUD reports for a cell gains nothing from assumed exits, and its provider must stay pure and thread-safe.
- The depth limit prunes by step count, so a target whose cheapest route is longer than the limit is unreachable even when a costlier, shorter route exists.
- The map is held in memory as well as in the database, and written to both.
- `path.get` still searches on the event loop, and the graph is still loaded synchronously at plugin load.
- `walk.start` and `walk.restart` no longer report a missing path in their return value; it arrives as `walk_failed`.

## Related Issues

- Issue #754: add a mapper plugin with pathfinding and walking
- Issue #756: run mapper path searches off the event loop
- Issue #1051: offer a local map view of the rooms around the character
- Issue #760: write many mapper rooms and exits in one transaction
- Issue #762: recapturing a room keeps its exits' requirement and cost
- Issue #766: web pages for the area map and room lookup
- Issue #795: a room update never reports a custom exit as removed
- Issue #796: a room update keeps the stored area and exits until accepted
- Issue #797: per-room ignoreexits flag
- Issue #798: walkto and next avoid portals unless asked
- Issue #799: next, exact find and speedwalk
- Issue #800: find defaults, showroom details and the find_limit setting
- Issue #834: let a game adapter add its commands under the core mapper's namespace
- Issue #868: room numbers, names, markers, terrain colours and a details panel on the area map
- Issue #892: a walk opens a closed door, or reroutes around one that will not open
- Issue #893: resume a goto, and a stalled walk, from the current room
- Issue #896: on an equal cost the path search prefers an exit the adapter marks
- Issue #905: let a MUD plugin supply assumed exits to the path search
- Issue #1152: back up the map database on a schedule
- Issue #1214: let a game adapter say that the current room is unknown
- Issue #1207: edit and delete exits and set the portal flags with commands
- Issue #1206: sort find by distance and let plugins set the list next uses
- Issue #1209: goto -n and where with no room
- Issue #1213: send what the map window needs to draw rooms and exits
- Issue #1208: edit exits and purge rooms from a web client, and room actions a game adapter registers
- Issue #1224: tell web clients when a run starts
- Issue #1226: count a goto with several stretches as one run
- Issue #1230: raise an event when a goto or walk is stopped
- Issue #1231: let stop end a movement a game plugin makes itself
- Issue #1235: let resume continue a stopped goto
- Issue #1236: raise an event when a goto finds no path
- Issue #1237: let a game plugin hold a new goto or walk until the old run has stopped
- Issue #1234: let stop end a run the game reports
- Issue #1242: let a game plugin name the room its movement is for
- Issue #1244: ask the requirement callback separately for room exits, portals and recalls

## Related Documentation

- [Mapper system](../claude/mapper_system.md)
- [Mapper](../client/mapper.md)
- [ADR-0004](0004-api-names-are-resource-first-and-cmdq-is-renamed-mudcmds.md)
- [ADR-0024](0024-plugins-add-commands-under-another-plugins-name-only-when-that-plugin-accepts-them.md)
- [ADR-0014](0014-plugins-add-sqldb-databases-through-databaseadd-with-plain-data-definitions.md)
