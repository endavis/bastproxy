---
title: Mapper
description: Find rooms, show paths and walk to a room with the mapper plugin, which game plugins feed with rooms and exits
audience:
  - users
  - contributors
tags:
  - client
  - mapper
---

# Mapper

The `plugins.client.mapper` plugin stores a map of rooms, exits and areas, finds the cheapest path between two rooms and walks it. It does not know any game: a game plugin has to feed it rooms and exits and tell it where the character is. Without one the map is empty. The map is a sqlite database under the proxy home, one per proxy home. How a game plugin does this, the APIs and the events are in the [mapper system](../claude/mapper_system.md) page, and the design is in [ADR-0021](../decisions/0021-the-mapper-owns-the-map-and-walking-and-game-plugins-adapt-it-through-callbacks.md).

The plugin can be unloaded. Its commands are `#bp.client.mapper.<name>`.

## Commands

| Command | What it does |
| :--- | :--- |
| `find <text> [-e] [-a [area]] [-f flag] [-u] [-s\|--unsorted]` | Lists rooms whose name has the text (case-insensitive) as a table with the columns `#` (the row number), uid, name, area, the steps from the current room and a Go column. In the Go column `(w)` runs `walkto <uid>` and `(g)` runs `goto <uid>` for that row's room when a web client (or an MXP client) shows it as a link; a Telnet client sees the same aligned text. `-e` matches the whole name instead (still case-insensitive). `-a area` and `-f flag` filter by area and flag; a bare `-a` means the current room's area, and must come after the text (`find temple -a`), because `find -a temple` reads `temple` as the area. `-u` lists rooms with unexplored exits. At most `find_limit` rooms are shown (default 50, 0 for no limit). The list is kept for `next`. A find with no match keeps the previous list. By default the rooms are in uid order and the limit is applied first. `-s` lists the nearest room first (fewest steps, rooms with the same count in uid order, unreachable rooms last) and applies the limit after the sort, so a nearer room is never dropped for a farther one; it searches every matching room, which takes longer on a large map. `--unsorted` turns the `find_sort` setting off for one find, and `-s` with `--unsorted` is refused. With no known current room the rooms are listed in uid order and the table says it is not sorted. |
| `areas [name]` | Lists the areas that have stored rooms, sorted by name, as a table with the columns uid, name and rooms, then the totals (`3 areas, 4 rooms`). `name` is a case-insensitive part of the area name. |
| `unmapped [here\|<area>]` | Lists the exits still to map: an exit is unmapped when its destination is not a stored room and is not `-1` (an exit to `-1` is unexplored, which `find -u` lists). The exits from `*` and `**` are not rooms and are left out. Without an argument it shows each area with its number of unmapped exits and the total. `unmapped here` and `unmapped <area>` show one row per exit: area, room name, room uid, direction, destination uid and the `(w) (g)` links of the room, which work like the Go column of `find`. `here` is the area of the current room and fails with `the current area is not known` when the current room is not known. `<area>` is a case-insensitive part of the area uid and may match several areas. |
| `goto <uid> [-n]` | Sends the whole path to the MUD at once, through the game plugin's movement callback when it has one. Commands the game plugin wants before a step, such as opening a door it knows is closed, go before that step's move. It uses the portal and recall exits unless `-n` (`--noportals`) is given, which sends a path of plain exits only, on foot, like `walkto -n`. See [goto compared with walkto](#goto-compared-with-walkto). |
| `walkto <uid> [-n]` | Walks to the room one step at a time. Each step is sent after the previous one is confirmed. It uses the portal and recall exits (the exits from `*` and `**`) unless `-n` (`--noportals`) is given. |
| `next [index] [-n]` | Walks to the next unvisited room of the last `find`, like `walkto` (portals and recalls unless `-n`). `next 3` walks to row 3 of the table and the next `next` goes to row 4; the rows are in the order the table showed, so after `find -s` the first is the nearest room. A plugin may set the list with `room.next.set`. It fails at the end of the list, with an index out of range, or before any `find`. |
| `stop` | Stops the walk, keeping its target, cancels a `goto` whose path is still being searched, stops the `goto` (`resume` can go on to it), and ends a [movement a game plugin makes itself](#i-want-stop-to-end-a-movement-my-game-plugin-makes-itself). It also stops a run that a game plugin [reports](#i-want-my-game-plugin-to-report-a-run). Fails when there is nothing to stop. |
| `resume` | Carries on from the current room: the [room a game plugin named](#i-want-resume-to-go-for-the-room-my-game-plugin-is-heading-to), when one did, else a `goto` that has not reached its target, stopped or not (the remaining path is sent at once, with or without portals as the `goto` was), else a stopped or stalled walk, else the [last destination](#the-last-destination). It does nothing, and says so, when you are already in the target room of a stopped or stalled `goto` or walk. Fails when the current room is not known, there is nothing to resume, or the last destination is no longer in the map. |
| `where [uid]` | Shows the directions and cost of the path without moving. With no room it uses the last destination (see [the last destination](#the-last-destination)) and its `-n` option, and the reply names the room, such as `finding a path to C (the last destination)`. It fails when there is no last destination, or when that room is no longer in the map. |
| `speedwalk <start> <target>` | Shows the compressed path between two stored rooms, such as `A to D, cost 3: 2ne`. Runs of plain directions are compressed (`3n2e`); a custom exit, such as `enter portal` or a portal or recall exit, is its own segment, and segments are joined with the proxy's command separator: `2n\|enter portal\|2es` (shown with `\|` here because the table uses the same character). It uses portals and recalls, like `where`. |
| `showroom [uid]` | Shows a room (default the current room): name, area, terrain, coordinates, flags, details, note and exits. The details are one `key: value` line each, or `(none)`. |
| `purge -r <uid>` or `purge -a <area>` | Removes a room, or an area with its rooms. `-r` always needs a uid: purge deletes the room, its note and every exit leading to it, so it never defaults to the current room. The map database is backed up first and the reply names the backup file; nothing is removed when the backup fails. An area is removed completely or not at all. |
| `backup` | Backs up the map database now and replies with the file, such as `backup: .../archive/map_manual-20301231-180000.sqlite.zip`. A backup you ask for is kept until you delete it by hand; it is never pruned. See [Backing up the map](#backing-up-the-map). Fails, saying so, when the backup could not be made; the reason is in the log. |
| `accept [uid]` | Accepts the area and exit changes a room update held (default the current room), and removes the plain exits that went stale. |
| `ignoreexits [uid] [-c]` | Sets the `ignoreexits` flag on a room (default the current room): its exits are no longer compared with the game. `-c` clears it. |
| `exitdel <direction> [-r room]`, `exitdel -t <uid> [-r room]` or `exitdel -f <uid> [-r room]` | Deletes an exit of a room (default the current room). With a direction it deletes that one exit; `-t` deletes every exit from the room to the room `uid`, `-f` every exit from the room `uid` to the room. Give exactly one of the three. The reply lists each deleted exit with its destination, cost and requirement. A name with a space is quoted: `exitdel "enter portal"`. Fails, changing nothing, when the room or the exit is not stored; the reply lists the exits the room has. |
| `exitchange <direction> <uid> [-r room]` | Points an exit at another stored room and keeps its cost and requirement. Says so when the exit already leads there. |
| `exitrename <old> <new> [-r room]` | Renames a custom exit (a command such as `enter portal`) and keeps its destination, cost and requirement. A plain direction such as `n` cannot be renamed or taken as the new name, and neither can a name the room already has. |
| `noportal [uid] [-c]`, `norecall [uid] [-c]` | Sets the `noportal` or `norecall` flag on a room (default the current room): paths then do not use the portal exits (`*`) or the recall exits (`**`) from it. `-c` clears the flag. Says so when the flag already has that value; other flags are not touched. |
| `note [uid] [text...] [-d]` | Shows, sets or deletes a note. The first word is the room uid when that room is stored, otherwise the current room is used and every word is the note. |

Example, after a game plugin has filled the map:

```text
#bp.client.mapper.find fountain -a example
#bp.client.mapper.walkto 1234
#bp.client.mapper.find temple -a
#bp.client.mapper.next
#bp.client.mapper.stop
#bp.client.mapper.resume
```

To walk to the nearest match first, with `find_limit` at 3 and many rooms called `stall`:

```text
#bp.client.mapper.find stall -s
#bp.client.mapper.next
#bp.client.mapper.next 3
#bp.client.mapper.set find_sort True
#bp.client.mapper.find stall --unsorted
```

`find stall -s` lists the three nearest stalls, nearest first, and `next` walks to the first row. `next 3` walks to row 3. With `find_sort` on, every `find` sorts until you give `--unsorted`.

A game plugin that lists rooms itself can make `next` walk through them with `self.api("plugins.client.mapper:room.next.set")(["1234", "1301"])`; `next` then goes to `1234` first. An empty list is refused and the previous list stays.

To see what is left to explore, with the areas `alpha` and `beta` stored:

```text
#bp.client.mapper.areas
#bp.client.mapper.unmapped
#bp.client.mapper.unmapped alpha
#bp.client.mapper.unmapped here
```

`unmapped alpha` answers with one row for each exit to a room the map does not hold yet:

```text
area  | room | uid | dir | to  | Go
alpha | Gate | 1   | s   | 900 | (w) (g)
alpha | Hall | 2   | w   | 901 | (w) (g)
2 unmapped exits
```

A game adapter can add its own commands under `#bp.client.mapper`. They are listed in a section named after the adapter, such as `aardwolf.mapper`, and the adapter's old `#bp.<adapter>.*` names keep working.

## Room changes

When the game sends a stored room again, its name, terrain, coordinates and details are updated. A different area and exits that contradict stored ones are kept and reported (the `room_mismatch` event) until you run `accept`; a stored custom exit is never reported as removed. `accept` is gentler than `purge -r`, which deletes the room, its note and every exit leading to it. Use `purge -a` for a replaced area. For a room whose exits vary, set `ignoreexits`; a game update that carries the flag is not compared on its exits either; list those rooms with `find -f ignoreexits`.

The mapper publishes the uid of the current room as `client.mapper.room.current`, so an action can use `state:client.mapper.room.current=<uid>` as a [condition](actions.md#published-values). It is withdrawn when the MUD connection closes, and when the game plugin says the character is in a room it does not number.

## Correcting the map

I want to fix an exit the map has wrong. The commands work on the current room, or on the room you name with `-r`, and each refuses (changing nothing) when the room or the exit is not stored. Back the map up first, so you can go back:

```text
#bp.client.mapper.backup
```

To delete an exit that leads nowhere, or every exit between two rooms:

```text
#bp.client.mapper.exitdel n
#bp.client.mapper.exitdel -t 1234 -r 1230
#bp.client.mapper.exitdel -f 1230 -r 1234
```

To point an exit at another room, or rename a custom exit:

```text
#bp.client.mapper.exitchange n 1234
#bp.client.mapper.exitrename "enter portal" "go in"
```

To stop paths using the portals, or recall, from a room:

```text
#bp.client.mapper.noportal
#bp.client.mapper.norecall 1234
#bp.client.mapper.noportal -c
```

Paths change at once: the next `where` or `goto` uses the corrected map.

What happens when the game sends the room again. A game update does not undo your edits quietly, but it can bring back what you removed:

- An exit you deleted comes back as a new exit (cost 1, no requirement) when the game still sends it, and the update is reported as a change. When the game does not send it, it stays deleted.
- An exit you pointed at another room keeps your destination. When the game sends a different known room, the difference is reported on every update until you run `accept`, which takes the game's destination. When the game sends the exit as unexplored (`-1`) nothing is reported. A room with `ignoreexits` is not compared, so the game's destination replaces yours without a report.
- A plain exit you pointed elsewhere that the game no longer sends is kept and reported as removed; `accept` deletes it.
- A custom exit you renamed keeps its new name. When the game sends the old name again, it is added as a new exit beside it.
- `noportal` and `norecall` are kept when the update carries no flags or the same flags. An update that lists its own flags replaces them, except `ignoreexits`, which is always kept.
- An edit does not drop a held update: `accept` still applies it.

A `map.batch.add` import with `overwrite=True` takes the import's destinations over your edits; with `overwrite=False` it keeps a changed destination. Both add a deleted exit again when it is in the import.

## Importing maps

A game plugin can import a whole map in batches with `map.batch.add`, in slices of up to 1000 rows. Importing in fill mode (`overwrite=False`) fills gaps only and never overrides rooms, exits and notes the mapper already holds. An import raises one `map_changed` event per batch instead of one event per room.

## Walking

`find`, `goto`, `where`, `speedwalk`, `walkto`, `next` and `resume` search the path in the background. Each answers at once with a line such as "finding a path to X", and its result (the table, the path, or "no path") comes as a separate line after the search.

A walk only starts when you run `walkto` or `next` (or a plugin calls `walk.start`); a plugin starts the whole-path `goto` with `goto.start`; it never starts by itself. If the character ends up in a room the walk did not expect, the mapper finds a new path from there, up to 3 times, and then stops. A MUD disconnect stops a walk and clears the current room, until the game sends a room again. `stop` keeps the target of a walk or `goto` so `resume` can continue.

Doors: when the MUD refuses a step because a door is closed, a game plugin can have the walk open it and try again, once per step. A door that will not open is avoided for the rest of that walk and the mapper finds a way around it, within the same reroute limit; with no way left the walk stops. The avoided exits are not saved in the map. Without a game plugin that reports refusals, a refused step stalls the walk as before.

### The last destination

`goto`, `walkto` and `next` remember the room they were started for, with the `-n` option, and a game plugin may [name another](#i-want-resume-to-go-for-the-room-my-game-plugin-is-heading-to). `where` with no room uses it. `resume` uses it when no `goto` or walk is unfinished. After each case:

| Case | Last destination for `where` |
| :--- | :--- |
| A finished walk or goto | kept, `where` says `already there` from that room |
| `stop` | kept |
| A walk or goto with no path or a failed search | kept, `where` then says `no path` too |
| A new `goto`, `walkto` or `next` | replaced |
| A MUD disconnect | forgotten, `where` fails until the next one |
| A room deleted since | `where` fails with `the last destination <uid> is no longer in the map` |

`where` with a room never changes it. Example, from room `A` with a portal to `C` and a way on foot through `B`:

```
#bp.client.mapper.goto C -n
#bp.client.mapper.where
```

The first sends `n` and `n`, the second answers `finding a path to C (the last destination)` and then `cost 2: n, n`.

When nothing is unfinished and you are not in the last destination, `resume` sends the whole path there with the same `-n` option, and answers `finding a path to C (the last destination)`. It does this after a `walkto` or `next` too, as a `goto`, not a new walk. It does not while a walk is still searching its path or a game plugin is [moving the character itself](#i-want-stop-to-end-a-movement-my-game-plugin-makes-itself).

### I want resume to go for the room my game plugin is heading to

A game plugin may reach a room in several legs, such as a `goto` to a pier and then moves of its own. The mapper only knows the leg, so `resume` would go on to the pier. The plugin names the room with `travel.destination.set(uid, portals=True, recalls=True)`, after the `goto.start` or `walk.start` of the leg, because those forget it:

```python
def _start_trip(self, pier: str, room: str) -> None:
    """Go to ``room``: a goto to the pier first, then the boat, which we send ourselves."""
    if self.api("plugins.client.mapper:goto.start")(pier):
        self.api("plugins.client.mapper:travel.destination.set")(room)
```

From then on:

- `resume` goes for `room` with the given options, whether the leg is under way, stopped or over, and before a stopped `goto` or walk. It is always a `goto`. While a walk is active or a movement is [recorded with `travel.set`](#i-want-stop-to-end-a-movement-my-game-plugin-makes-itself), `resume` first stops them as `stop` does, with the same events, and then goes; it answers such as `walk stopped` and `finding a path to <uid>`. A handler of those events that starts a `goto` or walk wins, and nothing more is sent.
- `where` with no room names `room`, and it stays the [last destination](#the-last-destination) for `where` after it is forgotten, until a new one replaces it.
- With no path, `room` is kept, so `resume` can try again.
- It is forgotten when you reach `room`, together with the leg, when a newer `goto` or walk is started (also `goto.start`, `walk.start` and `walk.restart`) and on a MUD disconnect. `stop` and `walk.clear` keep it. A second call replaces it.

The API sends nothing and raises nothing. It returns True when the room is stored, and False, changing nothing, for a room that is not in the map and for the current room.

### I want to go on after a stop

```
#bp.client.mapper.goto C -n
#bp.client.mapper.stop
#bp.client.mapper.resume
```

`stop` answers `goto to C stopped`, and `resume` searches from the room you are in now and sends the rest of the way, still with no portal or recall exit. The same three steps with `walkto` go on walking. When you stopped both a walk and a `goto`, `resume` takes the one started or restarted last. A `goto` stopped while its path was still being searched is resumed too.

### goto compared with walkto

`goto` asks the game plugin for commands to send before each step of the path, such as opening a door the plugin knows is closed, and sends them before that step's move. A game plugin that only knows the current room's doors can in practice add commands to the first step; later steps go as before. A path with commands on later steps is sent in parts, each part going through the movement callback.

`goto -n` sends a path with no exit from `*` or `**`, for a whole path on foot; if the only way is through a portal it answers `no path to <uid>` and sends nothing. `goto` still sends the path at once, so it cannot react to the MUD. A refused move in the middle cannot be retried or rerouted, and the reroute limit does not apply. A `goto` whose path has steps stores its target, with the portal and recall options it used; `resume` searches from where you are and sends the rest at once, also after a `stop`. The target is forgotten when you reach it, when you start a `walkto` or `next`, when you run `goto` again, and when the MUD disconnects. If `resume` finds no path to a stopped `goto`, the target is kept for the next `resume`. When a `goto` is typed while the path of an earlier one is still being searched, only the newest one is sent. A `goto` newer than a stopped walk wins `resume`; the `walk.restart` API still restarts the walk. A `goto` that arrived does not come before an older unfinished walk. Use `walkto` when the path may meet a door the game plugin does not know about.

A `goto` that sends a path with steps raises the `ev_plugins.client.mapper_goto_started` event with `target`, `start` (the room the path begins in), `walk_id` and `step_count`, so a plugin can react to a goto that another plugin started. It is raised for the `goto` command, the `goto.start` API and `resume` when it restarts a goto, once per goto that sends a path. It is not raised for no path, for already being in the target room, or when you moved during the search; [a goto that sends nothing](#i-want-my-game-plugin-to-react-when-a-goto-finds-no-path) raises `goto_failed`. The other mapper events are in the [mapper system](../claude/mapper_system.md#events) page.

### I want my game plugin to react when a goto finds no path

The mapper raises `ev_plugins.client.mapper_goto_failed` when a goto it accepted sends nothing, so a game plugin can try a route of its own or give a hint. It is raised for the `goto` command, the `goto.start` API, `resume` of a goto and the web request `goto`:

```python
@RegisterToEvent(event_name="ev_plugins.client.mapper_goto_failed")
def _eventcb_goto_failed(self) -> None:
    """Offer another way when the mapper finds no path."""
    record = self.api("plugins.core.events:event.current.record.get")()
    if record["reason"] != "no path" or record["target"] == self._my_target:
        return  # another failure, or a goto this plugin started itself
    self._my_target = record["target"]
    self._send_to_mud(f"myroute {record['target']}")
```

`_send_to_mud` and `_my_target` are your plugin's own; `_my_target` starts as None in your plugin's `__init__` hook. List `plugins.client.mapper` in `PLUGIN_DEPENDENCIES`.

Every argument is always present:

| Argument | Value |
| :--- | :--- |
| `target` | The target room uid |
| `start` | The room the path was searched from, None when no search started |
| `reason` | See the next table |
| `portals`, `recalls` | The options the goto was started with; `goto -n` gives False for both |
| `reported` | True when the client was told, which is so in every case that raises the event |

| `reason` | When |
| :--- | :--- |
| `no path` | There is no path, including none within `maxdepth`, exits your requirement callback blocks, `-n`, and a target the map does not know |
| `search failed` | The path search raised an error |
| `moved during search` | The room changed or became unknown while the path was searched |
| `current room unknown` | The current room was not known when a held goto was released; `start` is None |
| `hold ended` | The plugin holding the goto unregistered or unloaded; `start` is None |

It is not raised when the goto sends its path, also when a movement callback sends the steps itself, when you are already in the target room, when `travel.hold.finish` drops a held goto (`go` False), or when `stop`, a newer goto or walk, a MUD disconnect or unloading the mapper cancels it. It is not raised either when the goto is refused at once: the current room is not known, the web request names an unknown room, or `resume` has nothing to resume. A failed walk raises `walk_failed`, not this event.

The client line, such as `no path to <uid>`, is sent first and the goto is over when the event is raised, so a handler may start a goto, a walk or a movement of its own. `resume` can still try the failed target again.

Do not start the same goto again from the handler: it fails the same way and raises the event again, with a new search and a new client line each time, until the handler gives up or the user types `stop` during a search. The mapper sets no limit. Ignore the failures of gotos your plugin started itself.

### I want my game plugin to clear the game's queue when the user stops

A goto sends its whole path, so the game can still hold commands after the user stops. The mapper raises `ev_plugins.client.mapper_travel_stopped` when a goto or a walk is stopped, or a [movement a plugin makes itself](#i-want-stop-to-end-a-movement-my-game-plugin-makes-itself), or when the user stops while a plugin [reports the character as running](#i-want-my-game-plugin-to-report-a-run), so a game plugin can send the game's own command to clear them:

```python
@RegisterToEvent(event_name="ev_plugins.client.mapper_travel_stopped")
def _eventcb_travel_stopped(self) -> None:
    """The user stopped a goto, a walk or a run: clear the commands the game still holds."""
    if self._halting:
        return  # our own walk.clear call, see _halt
    record = self.api("plugins.core.events:event.current.record.get")()
    if record["goto"] or record["walk"] or record["game_run"]:
        self._send_to_mud("stop")

def _halt(self, reason: str) -> None:
    """Stop the walk ourselves; the event is raised inside this call."""
    self._halting = True
    try:
        self.api("plugins.client.mapper:walk.clear")(reason)
    finally:
        self._halting = False
```

`_send_to_mud` is your plugin's own, and `_halting` starts as False in your plugin's `__init__` hook. List `plugins.client.mapper` in `PLUGIN_DEPENDENCIES`.

Every argument is always present:

| Argument | Value |
| :--- | :--- |
| `goto` | The target of a goto that sent its path and has not reached its target, also when it was blocked on the way, else None |
| `goto_search` | The target of a goto whose path was still being searched or held, else None |
| `walk` | The target of a walk with a step sent, also when it stalled, else None |
| `walk_search` | The target of a walk that was searching a path (a start, a restart, a reroute or a detour) or held, else None |
| `reason` | `stopped` for the `stop` command, the web request and a `resume` for a [named room](#i-want-resume-to-go-for-the-room-my-game-plugin-is-heading-to), otherwise the reason given to `walk.clear` |
| `plugins` | `{plugin_id: label}` of the movements plugins were making themselves, `{}` when none |
| `game_run` | True when the `stop` command, web request or such a `resume` came while a plugin reported the character as running, also next to a goto, walk, search or plugin movement. Always False for `walk.clear` |

At least one of `goto`, `goto_search`, `walk` and `walk_search` is set, `plugins` is not empty or `game_run` is True, and several can be, for example `goto` and `goto_search` while `resume` searches. A new goto or walk forgets the older goto's target before its own search, so `goto_search` or `walk_search` alone does not prove that the game's queue is empty. A plugin that keeps track of a goto it sent should check that too.

The event is raised for the `stop` command (also when a plugin runs it), the web request `stop`, `walk.clear` when it stopped a walk, and a `resume` for a [named room](#i-want-resume-to-go-for-the-room-my-game-plugin-is-heading-to) that stopped a walk or a plugin movement. A movement recorded with `travel.set`, and a run reported with `character.running.set`, count as something to stop for the first two. `stop` does not change the report, so the event is raised again by each `stop` while it stays True; do not send the game a second command while one is unanswered. It is not raised by `travel.set` or `travel.clear`, when there was nothing to stop, when the MUD disconnects, or when a walk ends by itself (`walk_done` or `walk_failed`). A `walk.clear` called from the handler finds no active walk, returns False and raises nothing.

The order is: `walk_failed` (when a walk was active), then the mapper clears its state, then `travel_stopped` once, then the reply to the command or web request. The `stop` command and the web request forget the plugin movements before `walk_failed`, so a `travel.clear` from its handler returns False and the movement is still named in the reply and in `plugins`. A handler sees no goto target and a stopped walk, and a goto it starts or a movement it sets is kept.

`walk_failed` also has a `reported` argument: True when the mapper tells the client about the failure, which is the case for a walk from a command or web request.

### I want stop to end a movement my game plugin makes itself

A plugin that moves the character without a goto or a walk of the mapper, such as by sending the steps of a route itself, tells the mapper when it starts and when it is done:

| API | Returns |
| :--- | :--- |
| `travel.set(owner_id, label)` | True when recorded. False, with a warning in the log, when `label` is not 1 to 200 printable characters; an earlier record is then kept |
| `travel.clear(owner_id)` | True when a movement was recorded and is now forgotten, else False |

While the movement is recorded, `stop` and the web request `stop` answer `<label> stopped`, forget it and raise `travel_stopped` with it in `plugins`. The mapper sends nothing to the game for it: your handler ends the movement. A second `stop` answers that there is nothing to stop, unless a run is still reported, and a later `travel.clear` returns False.

```python
def _route_start(self, name: str, steps: list[str]) -> None:
    """Walk a route ourselves, one step per room."""
    self._steps = list(steps)
    self.api("plugins.client.mapper:travel.set")(self.plugin_id, f"route to {name}")
    self._route_next()

def _route_next(self) -> None:
    """Send the next step; call this again on each arrival."""
    if self._steps:
        self._send_to_mud(self._steps.pop(0))
    else:
        self._route_end()

def _route_end(self) -> None:
    """Done, failed or given up: every ending comes through here."""
    self._steps = []
    self.api("plugins.client.mapper:travel.clear")(self.plugin_id)

@RegisterToEvent(event_name="ev_plugins.client.mapper_travel_stopped")
def _eventcb_travel_stopped(self) -> None:
    """The user stopped: the mapper has already forgotten our movement."""
    record = self.api("plugins.core.events:event.current.record.get")()
    if self.plugin_id in record["plugins"]:
        self._steps = []
```

`_route_start`, `_route_next`, `_route_end`, `_send_to_mud` and `_steps` are your plugin's own, and `_steps` starts as an empty list in your plugin's `__init__` hook. List `plugins.client.mapper` in `PLUGIN_DEPENDENCIES`.

A plugin has one handler of each method name, so when it also [clears the game's queue](#i-want-my-game-plugin-to-clear-the-games-queue-when-the-user-stops), one handler does both jobs. `_halting` and `_halt` are as in that example; `walk.clear` gives an empty `plugins`, so returning early there loses nothing:

```python
@RegisterToEvent(event_name="ev_plugins.client.mapper_travel_stopped")
def _eventcb_travel_stopped(self) -> None:
    """The user stopped: end our movement and clear the commands the game still holds."""
    if self._halting:
        return  # our own walk.clear call, see _halt
    record = self.api("plugins.core.events:event.current.record.get")()
    if self.plugin_id in record["plugins"]:
        self._steps = []
    if record["goto"] or record["walk"] or record["game_run"]:
        self._send_to_mud("stop")
```

What else happens to a recorded movement:

| Case | Result |
| :--- | :--- |
| A new `goto`, `walkto`, `next`, `goto.start` or `walk.start` | Kept, no event. Your movement may use a goto as one of its parts; call `travel.clear` if it does not go on |
| `resume` or `walk.restart` | Kept. A stopped plugin movement is not resumed |
| `resume` while a plugin has [named a room](#i-want-resume-to-go-for-the-room-my-game-plugin-is-heading-to) | Stopped, like `stop`, then `resume` goes for the room |
| `walk.clear` | Kept: it stops the walk only, and returns False when there is none |
| A goto or walk is under way too | `stop` ends both, with one event |
| A goto arrives, or a walk ends by itself | Kept |
| The same owner calls `travel.set` again | The label is replaced |
| Several plugins have one | `stop` ends them all, one line each in the order first set |
| Your plugin unloads, or the MUD disconnects | Dropped, no event |

Do not call `travel.clear` for a typed `stop` from a handler of the `commands_args_modify` event: that event is raised before the command runs, so `stop` would answer that there is nothing to stop. Leave `stop` to the `travel_stopped` handler, which the web request `stop` needs anyway.

### I want my game plugin to stop the old run before a new one starts

A path is searched from the room you are in when the `goto` or walk starts. While the game still runs the commands of an older one, that room is already wrong when the path is sent. A game plugin can hold the new request, stop the old run and then release it. The mapper reads the current room at the release and searches from there.

| API | What it does |
| :--- | :--- |
| `travel.hold.register(owner_id, callback)` | Asks `callback(request) -> bool` about each new goto or walk, before the path is searched. `request` is `{"hold_id": int, "kind": "goto" or "walk", "target": uid}`. True holds it. False searches at once, and so does a callback that raises or returns anything else, with an error in the log |
| `travel.hold.unregister(owner_id)` | Removes the callback and drops a request it holds |
| `travel.hold.finish(owner_id, hold_id, go=True)` | With `go` True the path is searched now; with False the request is dropped. Returns True when it ended the hold, and False for another owner, an id that is no longer held and a second call |

The callback is asked once for each of these: `goto`, `walkto`, `next`, `resume`, the web requests `goto` and `walkto`, and the APIs `goto.start`, `walk.start` and `walk.restart`. A reroute or a detour of a walk is not asked.

```python
@RegisterPluginHook("after_load")
def _phook_hold(self) -> None:
    """Ask to see each new goto and walk before its path is searched."""
    self.api("plugins.client.mapper:travel.hold.register")(self.plugin_id, self._hold_run)

def _hold_run(self, request: dict[str, Any]) -> bool:
    """Hold a new goto or walk while the game still runs the old one."""
    if not self._running:
        return False
    if request["kind"] == "goto":
        self._halt("a new goto")  # or the old walk sends its next step
    waiting, self._hold_id = self._hold_id is not None, request["hold_id"]
    if not waiting:
        self._send_to_mud("stop")
    return True

def _run_stopped(self) -> None:
    """The game answered the stop, or your own timeout ran out: search from here."""
    self._running = False
    hold_id, self._hold_id = self._hold_id, None
    if hold_id is not None:
        self.api("plugins.client.mapper:travel.hold.finish")(self.plugin_id, hold_id)
```

`_halt` and `_halting` are as in [clearing the game's queue](#i-want-my-game-plugin-to-clear-the-games-queue-when-the-user-stops). `_send_to_mud`, `_run_stopped`, `_running` and `_hold_id` are your plugin's own: `_running` says whether the game is still running an older path, `_hold_id` starts as None, and both are set up in your plugin's `__init__` hook. List `plugins.client.mapper` in `PLUGIN_DEPENDENCIES`.

The mapper has no timeout for a held request, so your plugin needs its own: call `_run_stopped` from it. Do not start a goto or walk from the callback; it would replace the request you are being asked about.

While a request is held:

| Case | Result |
| :--- | :--- |
| The command, web request or API that started it | Answers as usual: `finding a path to X`, `ok` or True |
| Events | None is raised at the hold, except for a held walk that a goto replaces |
| A held walk | `walk.get` shows it as `searching` with the new target, and arrivals send nothing |
| A held goto | An older walk goes on and sends its steps unless you call `walk.clear`, which leaves the held goto |
| A newer goto or walk | Replaces the held one. A goto that replaces a held walk raises `walk_failed`, reason `replaced` |
| A new walk while a goto is still searching its path | With a callback registered, that goto is cancelled |
| `stop`, typed or from a web client | Ends it like a search, and `resume` can go on |
| `walk.clear` | Ends a held walk |
| A MUD disconnect | Dropped, nothing is sent |
| `finish` with `go` False | Dropped. A goto says nothing and raises nothing; a walk raises `walk_failed`, reason `dropped` |
| Your plugin unregisters or unloads | Dropped. A walk raises `walk_failed` and a goto [`goto_failed`](#i-want-my-game-plugin-to-react-when-a-goto-finds-no-path), reason `hold ended`, and the client is told for a goto and for a walk from a command or web request |
| The current room is not known at the release | A goto tells the client and raises `goto_failed`; a walk stops with `walk_failed`, both with reason `current room unknown` |
| You are in the target room at the release | A goto says `already there`; a walk is started with no steps and is done |
| Several plugins register | Only the newest is asked; a request already held stays with its owner |

A held run counts as one [run](#i-want-to-know-when-a-run-starts), when its path is sent.

## Web pages

When the web server is enabled (see the [web server](../web-server.md) page) and you are logged in, the mapper serves four pages under `/client/mapper`. They are read only; a web client acts on the map through the [web requests](#web-requests). The index at `/` lists Areas and Find rooms; the area map and room pages are reached by links, because they need `?uid=`.

| Page | What it shows |
| :--- | :--- |
| `/client/mapper` | The areas with their room and unexplored counts. Click an area to see its map. Sort and filter the columns. |
| `/client/mapper/area?uid=<area>` (optionally `&room=<uid>`) | A map of the area, one picture per z level. Rooms sit at their stored coordinates; when those put rooms in the same spot or are missing, the map is laid out from the exits instead. Rooms are boxes showing the room number and any markers a game adapter adds inside, and the name under the box (cut with an ellipsis when long); the fill is the terrain colour (the adapter's colours, else a stable colour per terrain name, dark grey for no terrain). Hover for the uid and name. Click a box to select it: the page reloads with `room=<uid>`, the box gets a green border and a details panel appears at the right with the room, area, terrain, coordinates, flags, markers, details and exits, and a link to the room page. A `room` of another area shows no panel. Lines are exits. Blue stubs leave the area, arrows go up or down, dashed orange stubs are unexplored exits. The current room is highlighted, a dashed border marks a noportal room and a red border a norecall room. |
| `/client/mapper/room?uid=<uid>` | A room's name, area, terrain, coordinates, flags and note, and a table of its exits with links to the rooms they lead to. |
| `/client/mapper/find?name=<text>` | Rooms whose name has the text, with links to the room and its area. Leave `name` empty to list every room. |

An unknown area or room gives a 404 page and a missing `uid` a 400 page.

#871 renamed the area map and room pages to `areamap` and `roominfo` so the providers could take the names `area` and `room`. #877 serves providers under `/data/`, which restores the page URLs `/client/mapper/area` and `/client/mapper/room`; `areamap` and `roominfo` no longer exist.

## Web requests

A web client logged in with the full password (not the view password) can make these socket requests (the six below, which include `local`, and the seven in [Edit rooms and exits from a web client](#edit-rooms-and-exits-from-a-web-client)), sent as `{"type":"request","name":"client.mapper.<name>","data":{...}}` (see the [web server](../web-server.md) page). A view-only session is refused with `view_only` and nothing runs. A reply is `{ok: true, data}` or `{ok: false, code, message}`.

| Request | Data | Reply `data` |
| :--- | :--- | :--- |
| `goto` | `uid` | `{uid, message}`; starts `#bp.client.mapper.goto` |
| `walkto` | `uid`, optional `portals` (bool, default true; false is `-n`) | `{uid, message}`; starts `walkto` |
| `stop` | none | `{stopped: [lines]}`, the lines of the `stop` command, including `<label> stopped` for a plugin's own movement and `run stopped` for a reported run |
| `room` | `uid` | the room with `exits` and `markers`; each exit has `unexplored` and the target room's `name` (null when unexplored or not stored) |
| `local` | `uid` | the local map around that room, the same data as the `local` provider below; see [Map around another room](#map-around-another-room) |
| `note` | `uid`, optional `text` | no `text` reads `{uid, note}`; a text of up to 2000 characters sets it; `""` removes it, `{uid, note: null, removed}` |

Errors are checked in this order: `bad_request` (`uid` is not a text of 1 to 200 characters, `portals` is not a bool, `text` is not a text or is over 2000 characters), `unknown_room`, then, for `goto` and `walkto`, `no_current_room`. `local` also answers `unknown_room` when the room is gone by the time it is read. `stop` answers `nothing_to_stop` when there is nothing to stop.

`goto` and `walkto` do what the commands do, and every connected client sees the usual mapper messages (`going to ...`), not only the one that asked. One difference: the commands accept an unknown `uid` and later say `no path`; the requests refuse it at once with `unknown_room`. A game-specific change, such as an exit level lock, is not part of core: a game adapter registers it as a room action, which `actions` lists and `action` runs.

### Edit rooms and exits from a web client

Seven more requests change the map, for a client logged in with the full password; a view-only session is refused with `view_only` and nothing runs. They do what the commands `exitchange`, `exitrename`, `ignoreexits`, `exitdel` and `purge -r` do, with the same checks, and a game adapter can add its own actions. A reply is `{ok: true, data}` or `{ok: false, code, message}`. Every text value (`uid`, `touid`, `dir`, `new`, `action`) is 1 to 200 characters (1 to 1000 for an exit name) without control characters, and an exit name must match exactly. The `text` and `exit` arguments of an action follow the same rule (and 2000 characters at most for `text`).

| Request | Data | Reply `data` |
| :--- | :--- | :--- |
| `exitchange` | `uid`, `dir`, `touid` | `{uid, changed, exit}`: the exit now points at `touid`, keeping its cost and requirement; `changed` is false when it already did |
| `exitrename` | `uid`, `dir`, `new` | `{uid, changed, exit}`: renames a custom exit (`new` is stripped); a plain direction cannot be renamed or taken |
| `ignoreexits` | `uid`, `on` (bool) | `{uid, on, changed}`: stops or restarts comparing the exits of the room with the game's |
| `exitdel` | `uid`, `dir` | `{uid, exit}`: the exit that was deleted |
| `purge` | `uid` | `{uid, backup}`: removes a room, the exits from and to it and its note; `backup` is the file name of the backup taken first |
| `actions` | optional `uid` | `{actions: [{name, label, args: [{name, label, type, required, min?, max?}]}]}`; with a `uid`, each action that can tell has `current`, the values the room has now |
| `action` | `uid`, `action`, optional `args` (object, default `{}`) | `{uid, action, message}` |

`exit` is the exit as in `room`: `{fromuid, touid, dir, cost, requirement}`. `purge` cannot be undone except by restoring the backup, so ask before sending it. It takes a room uid only; an area is purged with the command. When the backup fails the reply is `backup_failed` and nothing is deleted.

Error codes: `bad_request` (a value of the wrong type, empty, too long or with a control character; for `action`, also a bad or unknown argument), `unknown_room` (also for `*`, `**` and `-1`), `unknown_exit`, `plain_exit`, `bad_name`, `exit_exists`, `backup_failed`, `unknown_action`, `refused` (the adapter said no; `message` is its reason) and `action_failed` (the adapter's code failed; the reason is in the proxy log only). `action` checks in this order: `bad_request`, `unknown_action`, `bad_request` from the arguments, `unknown_room`, `unknown_exit` (an exit argument names an exit the room lacks), then the adapter runs.

After a real change to a room that is not the current one, the `room` and `local` providers are updated whether or not the Map window shows that room (a window that shows it is updated by the write itself, and the client gets one update for both), so a Map window that follows the character shows the edit.

Rename the exit `enter portal` of room `A`:

```json
{"v":1,"type":"request","id":"1","name":"client.mapper.exitrename","data":{"uid":"A","dir":"enter portal","new":"go portal"}}
```

The reply:

```json
{"v":1,"type":"response","id":"1","name":"client.mapper.exitrename","ok":true,"data":{"uid":"A","changed":true,"exit":{"fromuid":"A","touid":"C","dir":"go portal","cost":5,"requirement":null}}}
```

A game adapter that registered a `lockexit` action shows up in `actions`. First ask which actions there are and what room `A` has now:

```json
{"v":1,"type":"request","id":"2","name":"client.mapper.actions","data":{"uid":"A"}}
```

```json
{"v":1,"type":"response","id":"2","name":"client.mapper.actions","ok":true,"data":{"actions":[{"name":"lockexit","label":"Change exit level lock","args":[{"name":"exit","label":"exit","type":"exit","required":true},{"name":"level","label":"level","type":"int","required":true,"min":0}],"current":{"n":{"level":0},"s":{"level":3}}}]}}
```

Then run it:

```json
{"v":1,"type":"request","id":"3","name":"client.mapper.action","data":{"uid":"A","action":"lockexit","args":{"exit":"s","level":5}}}
```

```json
{"v":1,"type":"response","id":"3","name":"client.mapper.action","ok":true,"data":{"uid":"A","action":"lockexit","message":"locked s at 5"}}
```

Without an adapter `actions` lists nothing and `action` answers `unknown_action`.

## Data providers

The mapper offers four JSON data providers through the web plugin, so a web client can follow the character without reading the map. They are served at `/data/client/mapper/room`, `/data/client/mapper/local`, `/data/client/mapper/area` and `/data/client/mapper/run` (topics `client.mapper.room`, `client.mapper.local`, `client.mapper.area` and `client.mapper.run`), need the web session like the pages, and send an update to listeners when they change.

| Provider | Fields |
| :--- | :--- |
| `room` | The current room: `uid`, `name`, `area`, `terrain`, `x`, `y`, `z`, `flags`, `markers` (from the game adapter's marker callback) and `exits`, a list of `{dir, touid, unexplored}`. It is `null` when the current room is not known or not stored. |
| `local` | The rooms within `localdepth` steps of the current room: `uid` (the current room), `depth`, `layout`, `colors` and `rooms`. The walk follows stored exits across areas and ignores their requirements; exits to unexplored or unstored rooms are skipped. Each room has the fields of `room` plus `steps` and `pos` (`{x, y, z}`, relative to the current room, which is at 0,0,0). `rooms` is sorted by `steps`, then `uid`. `colors` maps every terrain among `rooms` (including the empty terrain `""`) to a `#rrggbb` colour, the same one the area map page uses: the colour an adapter registered with `terrain.color.register`, else a stable colour from a fallback palette (a hash of the terrain name), and the empty terrain gets the dark empty-terrain colour. `layout` is `stored` when the rooms' stored coordinates are all set, do not collide and agree with the compass exits between the rooms (same `z`, the right side on `x` and `y`); otherwise it is `exits`, and the positions are laid out from the exits. It is `null` when the current room is not known or not stored. |
| `area` | The area of the current room: `uid`, `name` and `url`, the area map page without a room (`/client/mapper/area?uid=<area>`). It is `null` when there is no current room or the room has no area. |
| `run` | The newest run: `{"id": "<text>"}`. It is `null` until the first run since the mapper loaded. The id is opaque and new for each run; compare ids only for equality. See [I want to know when a run starts](#i-want-to-know-when-a-run-starts). |

### What `local` carries

Besides the fields above, `local` has `area` (`{uid, name}` of the room at the centre, or `null` when it has no area) and `areas` (`{area uid: name}` for every area among `rooms`; the name is `""` when none is stored). These keys are only present when there is something to say, so a client that ignores them works as before:

| Where | Key | Meaning |
| :--- | :--- | :--- |
| room | `note` | the room's note, cut to 500 characters with a final `…` |
| room | `details` | one `key: value` line per text entry of the room's details, sorted by key, cut to 500 characters; entries that are not text or are blank are left out |
| room | `kind` | one word of 1 to 32 characters the game plugin gives the room, such as `shop`; a map window can fill the room by it |
| exit | `has_requirement` | `true` when the exit has a requirement, met or not |
| exit | `locked` | `true` when it has a requirement the game plugin says you cannot meet now; with no game plugin to ask, nothing is locked. The requirement itself is never sent |
| exit | `one_way` | `true` when the room it leads to is stored and the way back is missing, as the original MUSHclient mapper marks it: for `n`, `s`, `e`, `w`, `u` and `d` the exit in the opposite direction must lead back to this room, so it is `true` when that exit is missing, unexplored or leads elsewhere (another exit of the destination leading back does not count, and an exit to its own room is `true` unless the opposite direction also leads there); for any other exit, any stored exit of the destination back to this room counts, and an exit to its own room is not one-way. Unexplored exits and exits to rooms that are not stored are never marked |

A full example, for a character standing at the fountain of a made-up market, where the armoury's cellar door is locked:

```json
{
  "uid": "100",
  "depth": 10,
  "layout": "exits",
  "colors": {"city": "#7a3d5c", "inside": "#2e7f7f"},
  "area": {"uid": "market", "name": "Market Square"},
  "areas": {"market": "Market Square"},
  "rooms": [
    {"uid": "100", "name": "Fountain", "area": "market", "terrain": "city", "x": null, "y": null, "z": 0,
     "flags": [], "markers": [], "steps": 0, "pos": {"x": 0, "y": 0, "z": 0},
     "exits": [{"dir": "n", "touid": "101", "unexplored": false}]},
    {"uid": "101", "name": "Armoury", "area": "market", "terrain": "inside", "x": null, "y": null, "z": 0,
     "flags": [], "markers": [], "steps": 1, "pos": {"x": 0, "y": -1, "z": 0},
     "note": "Buy a spare sword here.", "details": "owner: Brenna", "kind": "shop",
     "exits": [
       {"dir": "s", "touid": "100", "unexplored": false},
       {"dir": "down", "touid": "102", "unexplored": false,
        "has_requirement": true, "locked": true, "one_way": true}
     ]},
    {"uid": "102", "name": "Cellar", "area": "market", "terrain": "inside", "x": null, "y": null, "z": 0,
     "flags": [], "markers": [], "steps": 2, "pos": {"x": 2, "y": 0, "z": 0}, "exits": []}
  ]
}
```

#### Colour the shops

A map window can colour a room by its `kind`: draw every room whose `kind` is `shop` in one colour, use the terrain colour from `colors` for rooms without a kind, and show the `note` and `details` as the room's tooltip. The game plugin chooses the kinds; it registers a callback with `plugins.client.mapper:room.kind.register(plugin_id, callback)`, where `callback(room)` returns a word such as `"shop"`, or `None` for no kind. A callback that fails gives the room no kind and is logged.

#### Map around another room

The `local` provider always follows the character. To preview the map around any stored room, for example before walking there, make the `local` request with that room's uid:

```json
{"type": "request", "id": 1, "name": "client.mapper.local", "data": {"uid": "102"}}
```

The reply is `{ok: true, data}` with the same data as the provider, centred on room `102` (its `uid` is `102` and it is at `0,0,0`), to `localdepth` steps. It changes nothing: the provider's rooms, the current room and a walk stay as they are. The request is refused with `bad_request` (no `uid`, or one that is not a text of 1 to 200 characters), `unknown_room`, or `view_only` for a view-only session.

`room` and `local` are updated on every room change (and `local` also when `localdepth` is changed): arriving in a room (also the same one again), and writing the current room, its flags or its exits, or removing it. `area` is updated only when the area of the current room changes, or the current area is renamed or removed, so a client does not refetch the map on every step. `local` is also updated when a game plugin registers or removes its `kind` callback, and when a stored room it shows (or a room one of its exits leads to) gets a new note, exit or flag, or when an area it shows is renamed or removed. A write to any other room updates nothing, except one the last `local` data showed (see above) and the edits a web client makes with the [edit requests](#edit-rooms-and-exits-from-a-web-client), which update `room` and `local` for any room but the current one, so a Map window that follows the character shows them. A client gets one update when several of these come close together.

To open the map with the current room selected, take the `url` of `area` and add `&room=<uid>` with the `uid` from `room`; refetch the page when `room` is updated.

### I want to know when a run starts

A web client can glide the map back to the character when the character starts a run, as the original MUSHclient mapper does. Subscribe to `client.mapper.run` and follow this rule:

> On a `snapshot`, remember `data.id` (or null) and do nothing. On an `update`, a run started when `data` is not null and `data.id` differs from the remembered id; then remember it. Compare ids only for equality.

The rule is needed because a `snapshot` is not news. The client gets one when it subscribes, including after it reconnects and subscribes again, and it gets an `update` only for a change. If a client subscribes while an update is waiting to be sent, it gets the `snapshot` and then an `update` with the same id, and the rule ignores that update because the id is the one it already remembers. When the mapper reloads, the client gets `topic_removed` and its subscription is dropped: subscribe again once `topics` lists the topic, and the new `snapshot` is `null`. Updates that come close together are merged, so two runs a fraction of a second apart can give one update. A view-only session gets the same messages as any other.

```js
let last = null;
socket.send(JSON.stringify({ v: 1, type: "subscribe", topic: "client.mapper.run" }));
socket.addEventListener("message", (event) => {
  const message = JSON.parse(event.data);
  if (message.topic !== "client.mapper.run") return;
  if (message.type !== "snapshot" && message.type !== "update") return;
  const id = message.data?.id ?? null;
  if (message.type === "update" && id !== null && id !== last) glideBack();
  last = id;
});
```

`glideBack` is your own function. The run is reported when it starts; there is no message for its end.

What counts as a run:

- A goto or a walk is one run. The mapper counts one when it sends a path with at least one step, for `goto`, `walkto`, `next` and `resume`, for the web requests `goto` and `walkto`, and for the APIs `goto.start`, `walk.start` and `walk.restart`. A walk sent step by step counts once, not once per step, and a reroute or a detour is the same walk.
- The game plugin can also say that the character started running, with `character.running.set` (see the next section). Such a start counts too, unless it is the game running the path the mapper just sent.
- A goto sends its whole path. If the game runs it in several stretches, for example because of a door or a portal, the game reports running for each stretch. When the game plugin reports the end of its gotos, the whole goto is one run, and a running report after that end is a new run. Without such a plugin, the start of the first stretch is the goto and each later stretch counts again, so one goto can be reported more than once. See [I want a goto with several stretches to count as one run](#i-want-a-goto-with-several-stretches-to-count-as-one-run).
- Nothing is reported when no path is found, when the search fails, when the character moved during the search, or when the character is already in the target room (`walk_started` and `walk_done` are still raised for a walk there). A web client that wants to glide after an accepted request can do so itself.
- `stop` reports nothing. A later run that the game reports counts.
- A MUD disconnect and the unload of the reporting plugin report nothing, and the next start counts.

### I want my game plugin to report a run

Tell the mapper whether the game says the character is running. Call it on every status change; a repeated `True` is ignored, and `False` ends the run:

```python
self.api("plugins.client.mapper:character.running.set")(self.plugin_id, state == RUNNING)
```

While the report is True, `stop` also stops the run: it answers `run stopped` when there is nothing else to name, and raises [`travel_stopped`](#i-want-my-game-plugin-to-clear-the-games-queue-when-the-user-stops) with `game_run` True. It does not change the report, so a plugin that stops reporting must send False.

It returns True when the report started a new run. The mapper already counts the runs it sends, so the first running report after one of them, while the mapper is still sending its goto or walk, is treated as the same run.

Some cases come out wrong, and none of them breaks anything:

- A client may see one extra run: for each later stretch of a goto when your plugin does not report the end of its gotos (the mapper cannot tell "running again after a door" from "blocked, then the player typed a run"), and for a running report that arrives after the goto reached its target, after `stop`, or after your plugin reloads during a run.
- A client may miss a run: a run typed when a goto or walk stalled before the game ever reported running, or while a walk is under way; a second run with no "not running" report between the two; and two runs less than a moment apart.
- With a plugin that reports ends, a client may also miss a run when the end never arrives: running reports then belong to the goto until a newer goto or walk that sends steps, `stop`, a MUD disconnect, or the reporting plugin unloading or unregistering ends the wait. There is no timer, and arriving in the target room does not end it, because the last running report can come after the arrival.

### I want a goto with several stretches to count as one run

The original MUSHclient mapper reports one run per goto or walk. It sends a hidden `echo` after the last command and ignores the game's running state until that echo comes back. A game plugin can do the same here. Register once, and when the mapper raises `goto_started`, send an `echo` to the game that follows the goto's commands; when the echo comes back, report the end:

```python
# in an after_load hook
self.api("plugins.client.mapper:goto.end.register")(self.plugin_id)

@RegisterToEvent(event_name="ev_plugins.client.mapper_goto_started")
def _eventcb_goto_started(self) -> None:
    """The path was sent: ask the game to answer once it has carried it out."""
    record = self.api("plugins.core.events:event.current.record.get")()
    self._send_to_mud(f"echo goto-end {record['walk_id']}")

def _goto_end_seen(self, walk_id: str) -> None:
    """Call this from your trigger on the line ``goto-end <number>``."""
    self.api("plugins.client.mapper:goto.end.set")(self.plugin_id, int(walk_id))
```

`_send_to_mud` and the trigger are your plugin's own. List `plugins.client.mapper` in `PLUGIN_DEPENDENCIES`, so that your plugin loads again, and registers again, when the mapper reloads.

- `goto.end.register(owner_id)` applies to every goto sent from then on. A goto already under way is not waited for. `goto.end.unregister(owner_id)` ends any wait.
- `goto.end.set(owner_id, walk_id)` returns True when it ended the goto that is under way. It returns False, and changes nothing, for an owner that is not registered, a repeat, an unknown `walk_id` and the `walk_id` of an older goto, so a late end of an old goto never ends a newer one. It never reports a run.
- Until the end, every running report belongs to the goto, including a goto that was blocked on the way. After the end, a running report is a new run, also when the goto did not reach its room and also when the game never reported running for it.
- A walk needs no report: the mapper knows when it is done, stopped or failed. While a plugin is registered, later running reports during a walk, and during a reroute, are part of the walk, and `goto.end.set` with a walk's `walk_id` returns False. A run typed right after a walk was started, during its short search, can be missed.
- If the end comes before `goto_started` is raised, for example from inside your movement callback because the game refused a portal, `goto.end.set` returns False but the mapper remembers it, and the goto starts already ended.
- The mapper raises `goto_started` after it has sent its own commands, so an `echo` sent from the handler follows them. If your movement callback holds commands back, send the `echo` after the last one you hold for that `walk_id`. If your plugin drops a goto itself, call `goto.end.set` or send the `echo`.
- A goto sent with steps that your movement callback carries out itself, returning no commands, is the same as any other: your plugin reports the end when its last command is done.
- A newer goto or walk that sends steps replaces the wait; one that finds no path does not. `stop`, a MUD disconnect and the reporting plugin unloading or unregistering end it. `resume` of a goto is a new run with a new `walk_id`.
- Without a registered plugin, nothing changes: each later stretch of a goto or a walk counts as a run.

## Backing up the map

A lost map takes a long time to walk again, and its notes and custom exits are gone, so the mapper backs it up for you. Every day at 09:00 UTC it writes a zip file into the `archive/` directory of the mapper's data directory, named like `map_scheduled-20301231-090000.sqlite.zip`. A day that passed while the proxy was down is made up once, when the proxy starts: it takes one backup then, not one per missed day.

To change how many daily backups are kept:

```
#bp.client.mapper.set backups_kept 14
```

Only the newest `backups_kept` scheduled backups stay (the one just made counts). A value below 1 is refused; to stop the backups use `#bp.client.mapper.set daily_backup False`. Turning it on again waits for the next 09:00 UTC. If the proxy restarts after you turn it on and before that time, it may take one backup straight away.

To take a backup right now:

```
#bp.client.mapper.backup
```

The reply is the path of the new file.

Which files are deleted: only the daily ones, named `map_scheduled-<date>-<time>.sqlite.zip` (with `-2`, `-3` and so on when two share a second) that are valid zip files. They are deleted only after a new daily backup succeeded; changing `backups_kept` deletes nothing by itself. Every other file in `archive/` is kept until you delete it by hand: the `manual-` files from `backup`, the `before-purge-` files from `purge`, the upgrade backups, and anything from `dbbackup`. A `dbbackup` name that looks exactly like a daily one, such as `scheduled-20301231-090000`, would be treated as a daily backup.

A failed backup is written to the log, deletes nothing, and the mapper keeps working; the next try is the next day. The backup runs on the proxy's main loop, because the database connection belongs to it. On a map of 30,000 rooms and 90,000 exits it took about 0.65 seconds, during which the proxy does not answer. The timers plugin may log a warning that it had to check several seconds at once.

## Paths

The path is the cheapest by exit cost. Exits from anywhere (portals and recall) are used when the room allows them, and the game plugin decides which exits the character may take. A portal is an exit from the virtual room `*` and a recall an exit from `**`; a room's own custom exit, such as `enter portal`, is neither. `walkto`, `next` and `goto` use them unless `-n` is given, and `where` (with a room), `speedwalk` and the step counts of `find` always use them. A reroute and `resume` search the way the walk started, with or without them. The `maxdepth` setting limits the number of steps: a room whose cheapest route is longer than the limit is reported as unreachable, even if a costlier but shorter route exists. When two exits from a room lead to the same room at the same cost, the game plugin may mark one as preferred, such as a custom exit that opens a door, and that one is taken. A game plugin may also supply assumed exits for cells the map has never stored, such as the squares of an open grid. A path may then cross cells you have not visited and goes around a cell the plugin says cannot be entered. An assumed step costs a little more than a stored one, so a route you have walked before is preferred, and an assumed exit is never saved to the map. If the MUD refuses an assumed step, or you end up elsewhere, the walk avoids that exit and finds another way.

## Settings

Set with `#bp.client.mapper.set <name> <value>`.

| Setting | Default | Meaning |
| :--- | :--- | :--- |
| `maxdepth` | 300 | the most steps a path may have |
| `shownotes` | True | show a room's note when entering it |
| `reroute` | True | find a new path when a walk ends up elsewhere or an exit is blocked |
| `find_limit` | 50 | the most rooms `find` lists, 0 for no limit |
| `find_sort` | False | `find` lists the nearest room first, as `find -s` does |
| `localdepth` | 10 | the most steps from the current room the `local` provider includes (1 to 50) |
| `daily_backup` | True | back up the map database every day at 09:00 UTC |
| `backups_kept` | 7 | the number of daily backups to keep, at least 1; older ones are deleted |

`localdepth` defaults to 10, not to the 300 of MUSHclient's `SCAN` (`aardmapper.lua:166`). MUSHclient clips what it draws to its window; the `local` provider sends every room in range to every subscribed client on each move, so the range is capped at 50 and kept small by default.

## Changes from the old plugin

Where this plugin deliberately differs from the old Aardwolf mapper:

- `walk` became `walkto`, which walks step by step. It first avoided portals and recalls (`-p` allowed them); that reverses in #837: they are used by default and `-n` avoids them, for a walk that must not skip rooms.
- `next` walks like `walkto`. The old one used `goto` with portals; it now walks step by step so that `stop` and `resume` apply.
- `spw` became `speedwalk <start> <target>`. The old one glued custom exits into the string (`2nenter portal2es`), which cannot be sent; the new one joins them with the command separator.
- `find -e` is case-insensitive. The old exact search was case-sensitive only as a side effect, and room names are typed by hand.
- `area` became `find -a`, and a bare `-a` means the current area.
- `purgeroom` with no argument used to purge the current room. `purge -r` still requires a uid, because purge is destructive.
- `showroom` shows the room's details. The old "Ignore Exits Mismatch" field is the `ignoreexits` flag in the flags line.
- A room's note on entry stays a one-line `Note:`.
- After a `goto` that found no path, `resume` tries that room again, as it is the last destination `where` uses.
- An unfinished walk comes before a later `goto` that arrived, so `resume` restarts the walk instead of going to the last destination.
- The old `find` was unlimited. It is limited by the `find_limit` setting (default 50, 0 for no limit).
