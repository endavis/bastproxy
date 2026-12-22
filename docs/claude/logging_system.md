---
title: Logging System
description: How bastproxy code logs through standard-library loggers, how thresholds and handlers route messages, and how to migrate from LogRecord
audience:
  - contributors
  - ai-agents
tags:
  - architecture
  - logging
---

# Logging System

Bastproxy code logs through standard-library loggers. `src/bastproxy/libs/logger.py` adds a few helpers, and the log plugin (`src/bastproxy/plugins/core/log/`) decides where each message goes. `LogRecord` no longer exists (#247, part of #43); see [ADR-0005](../decisions/0005-record-tracking-scope-change-contents-retention-and-cost.md) point 4.

## Writing log calls

```python
import logging

from bastproxy.libs.logger import get_logger, log_to

logger = get_logger(__name__)          # module level: one logger for the module

logger.debug("started %s with %s", name, args)
logger.error("lookup failed for %s", key, exc_info=True)

get_logger(self.plugin_id).info("plugin ready")                      # another logger name
log_to([__name__, self.plugin_id], logging.DEBUG, "added %s", item)  # more than one source
```

- **Use lazy `%` arguments, never an f-string.** The level is checked before the message is built, so a disabled `debug` call never formats its arguments. The arguments themselves are still evaluated, so keep them cheap.
- **`get_logger(name)`** returns `logging.getLogger(name)` with an explicit level taken from the per-name threshold (INFO when none is set). An explicit level avoids dotted-hierarchy inheritance and works for owner IDs with a `:` suffix.
- **`log_to(sources, level, msg, *args, exc_info=None, stack_info=False)`** is for a message that belongs to more than one logger name. It makes one call on the first source whose logger is enabled for the level, and returns at once if none is. The record carries `log_sources`, the tuple of all sources. `record.funcName` is the caller's.
- **`stack_info=True` and `exc_info=True`** are passed through. A `stack_info` stack ends at the caller.
- A message that is a list of lines is not accepted any more: join the lines with `"\n"` and log them as one string.

## Thresholds are a pre-filter, handlers decide

The root logger is at DEBUG and has six handlers in `src/bastproxy/plugins/core/log/libs/_custom_logger.py`. The console, file and client handlers route by name: each asks the log plugin whether a name may be emitted at a level (`logger.console.is.enabled`, `logger.file.is.enabled`, `logger.client.is.enabled`), and the client handler also lets ERROR and above through. The other three are `TypeCountHandler`, `RecordLogBuffer` and `ErrorLogBuffer`.

`set_threshold(name, level)` stores a level per toplevel name (the part before the first `:`) and sets it on the logger and on every existing logger with that toplevel. The log plugin calls it (`_sync_threshold`) at startup and whenever a console, file or client level changes: the threshold is DEBUG if any of the three is at a level below INFO for that name, otherwise INFO. The invariant: a logger's level is never above a level a handler would accept for that name. Because of this, a debug message for a name that no handler wants at debug is dropped before any handler runs. The handlers still make the routing decision.

## Routing in the handlers

- **One emission per handler.** For a record from `log_to`, each handler takes the first name in `log_sources` that it allows and emits a copy of the record under that name. The client handler falls back to the first source for ERROR and above.
- **Counts.** `TypeCountHandler` in `src/bastproxy/plugins/core/log/libs/_custom_logger.py` is a fifth root handler that calls `update_type_counts` once per source of each record, so `#bp.core.log.types` counts each record once per source. The console, file and client handlers do not count, so quiet mode, startup and their routing do not change the counts. Debug messages for names that are not at debug are no longer counted, because they never reach a handler.
- **`record_id`.** `RecordContextFilter` sets `record.record_id` to the UUID of the active record in `RMANAGER` (or `None`). It stores the UUID string, never the record, so a log record keeps no record alive.
- **Rendering.** `RenderFilter` runs once per record on each handler: it formats the message with its arguments, splits it into lines and drops `\r`.

## Log lines for each record

A fourth root handler, `RecordLogBuffer` in `src/bastproxy/libs/logger.py`, keeps the last log lines written while a record was the active record. It has the same `RenderFilter` and `RecordContextFilter` as the other handlers and runs at DEBUG, so what it holds is what the logger thresholds let through.

- **Limits.** The last 50 lines for each `record_id` (`MAX_LINES_PER_RECORD`), for at most 2000 record ids (`MAX_RECORDS`). The oldest record id is evicted first. Access is guarded by the handler's lock.
- **Format.** `"%(asctime)s : %(levelname)-9s - %(name)-22s - %(message)s"`, with no colour codes. Records with no `record_id` are skipped.
- **Not buffered.** The `data` logger has `propagate = False`, so `data.*` messages never reach the root handlers.
- **API.** `get_record_logs(record_id)` returns a copy of the lines; `clear_record_logs()` empties the buffer (for tests).
- **Showing them.** With the `showRecordLogs` setting of `plugins.debug.records` on (default off), `#bp.debug.records.detail <uid>` ends with a `Log messages :` section, each line indented 4 spaces, or `none`. It covers the record itself, not its children, and is also written by the dump option (`-d`). It is not shown with `-u`.
- **Retention settings.** `plugins.debug.records` also owns `retained_trees` (root record trees kept, default 100) and `tracking_max_changes` (change entries per new record, default 1000). See [Record System](record_system.md#recordmanager).

The file log carries the record id: `"%(asctime)s : %(levelname)-9s - %(name)-22s - %(record_id)s - %(message)s"`, with `-` when no record is active. `RecordIdFormatter` formats a copy, so the log record keeps `None`. The console and client formats are unchanged.

## Errors collected for the errors plugin

A sixth root handler, `ErrorLogBuffer` in `src/bastproxy/libs/logger.py`, keeps the last `MAX_ERRORS` (200) records at ERROR or above in a `deque(maxlen=...)`, so the oldest are dropped. It is the module-level instance `ERROR_BUFFER`; the errors plugin reads it, so the list survives a reload of that plugin.

- **Where it is wired.** `setup_loggers` adds `ERROR_BUFFER` back to the root logger every time (`reset_logging` removes every root handler), with no render or context filters: the buffer renders the message itself. `main()` in `src/bastproxy/__init__.py` also adds it after the temporary `basicConfig`, so errors logged before the log plugin loads are kept. Errors logged at import time, before `main()` runs, are not captured.
- **Entry keys.** `timestamp` (ISO local time with offset, from `record.created`), `level`, `source` (the first `log_sources` entry, else the logger name) and `msg` (rendered like `RenderFilter`, with the last line of the exception appended when `exc_info` is set; the full traceback stays in the log file).
- **`NOT_COLLECTED_ATTR`.** A record with `extra={NOT_COLLECTED_ATTR: True}` (`"_bp_not_collected"`) is skipped. The errors plugin's own startup summary is logged at ERROR with it, so it does not feed itself back.
- **Functions.** `get_errors()` returns a copy, oldest first; `add_error(timestamp, msg, level="ERROR", source="")` adds an entry; `clear_errors()` empties the buffer. The `plugins.core.errors:error.list`, `error.add` and `error.clear` APIs delegate to them.
- **Showing them.** `#bp.core.errors.show` lists all collected errors, `show <n>` the last `n`, both as `Time`, `Level`, `Source` and `Error` lines; the startup summary uses the same format.

## Colours

Colours are applied when a record is output, not when it is logged:

- `CustomColorFormatter` wraps the whole formatted message in the level colour (`log.level.color.get`), which is how the console shows it. It appends an `exc_info` traceback as separate lines, on a copy of the record.
- The client handler sends one `NetworkDataLine(line, color=<level colour>)` per line.
- The file handler uses a plain formatter, so **the log file has no ANSI codes**.
- `@` colour codes inside interpolated values are not converted any more.

## Testing a logger

`#bp.core.log.test -l <logtype> -ll <level> "<message>"` logs a message and reports `Console`, `File` and `Client`. The flags come from the `is.enabled` APIs, quiet mode and startup, not from the handlers. The `is.enabled` APIs return the `info` default for a name with no setting and store nothing, so the test command adds no setting.

The `logger.type.clean` API (run at `proxy_shutdown` and by `#bp.core.log.clean`) removes the console and file entries whose level is `info`, the default. It never removes client entries or entries at another level, and log counts do not affect it.

## Migrating a plugin

`bastproxy.libs.records.LogRecord` and `RMANAGER.default_filter` are removed. The `showLogRecords` setting of `plugins.debug.records` is renamed `showRecordLogs` and now shows the log lines kept for the record; see [Log lines for each record](#log-lines-for-each-record).

| Before | After |
|--------|-------|
| `LogRecord("msg", level="debug", sources=[a])()` | `get_logger(a).debug("msg")` |
| `LogRecord(f"x {v}", level="info", sources=[__name__])()` | `logger.info("x %s", v)` with `logger = get_logger(__name__)` |
| `LogRecord("msg", level="debug", sources=[a, b])()` | `log_to([a, b], logging.DEBUG, "msg")` |
| `LogRecord(["l1", "l2"], ...)()` | one string: `"\n".join(lines)` |
| `LogRecord("msg", level="error", sources=[a], exc_info=True)()` | `get_logger(a).error("msg", exc_info=True)` |

## Input the MUD asked not to echo

While the MUD has WILL ECHO in effect on the link (echo off), a line typed by a logged-in client is logged as a length placeholder, `<input while echo is off, N chars>` (`echo_off_placeholder` in `src/bastproxy/libs/logger.py`), at every step from the client to the MUD. N excludes the trailing line ending; the pre-login placeholder from `input_placeholder` counts the line as received.

- `ClientConnection.client_read` checks the MUD link (`MudConnection.echo_off`) when it reads the line. It logs the placeholder in the `client_read` debug record and in `data.client.<uuid>`, and sets `NetworkDataLine.mask_log` on the line.
- A line with `mask_log` set shows the placeholder wherever the line or the record that holds it is printed: `NetworkDataLine.one_line_summary` and `repr`, `NetworkData.get_first_line`, and so the event "raised with data" debug records and the record summaries. Line splitting keeps the flag.
- `MudConnection.mud_write` logs the placeholder in the `mud_write` debug record and in `data.mud` when the MUD has echo on at write time or the line has `mask_log` set.
- The `watch` plugin's debug record uses the placeholder for such a line.

Only logging changes: the line sent to the MUD and the data the plugins receive are the same as with echo on. `str()` of a line and the line's own `line` attribute still hold the text, and so do the record change history and the command history, which are not log output.

Masked: every line sent while the MUD has WILL ECHO in effect. Nothing on the wire says whether the line was typed as input or as a command, so a line sent while echo is off is masked whatever its content.

Not masked: telnet commands sent to the MUD; lines read before the MUD negotiates echo, which are logged as typed; and lines after the MUD sends WONT ECHO.

## Secret command arguments

A command that takes a secret declares `secret_args` (see [Command System](command_system.md#command-decorators)). `typed_line_for_log` in `src/bastproxy/libs/typedline.py` asks `plugins.core.commands:command.secret.offset.get` where the secret text starts and writes the text before it followed by `********`. Telnet input (`client_read`) and web input (`handle_input`) share it, so a line is logged the same way on both. A line that holds the command prefix, when the commands plugin cannot answer, is logged as `<input not checked, N chars>`. Only the log changes: the line sent on is as typed.

## Log files

The old proxy wrote each log type to its own file and zipped rotated files into an archive. The migration dropped both without recording a decision; #779 restores them and #783 settles the networkdata log.

### Main log

`bastproxy.log` in the data log directory. Every type is written there, filtered by the levels set with `#bp.core.log.file`. It rotates at midnight.

### Per-type files

`#bp.core.log.file <type> -s [-n]` toggles a type to its own file, `<data logs>/types/<type>/<type>.log`, with a timestamp on each line unless `-n` (`--notimestamp`) is given. `file -s` with no types lists the types that have one. Without `-s` the command is unchanged.

- The type's file level (`file <type> -l <level>`) filters its own file as well. Every record still goes to `bastproxy.log`.
- The files sit under `types/` so a type named `archive` or `networkdata` cannot collide with those directories.
- A type name must match `^[A-Za-z0-9][A-Za-z0-9._-]*$` and not hold `..`, so a name cannot leave the directory. Other names are refused.
- A plugin writes to its type's file through `get_logger(type)` once the file is on. The API is `logger.file.separate.set(logtype, flag=True, timestamp=True)` and `logger.file.separate.get(logtype)`.

### Network data log

`networkdata/networkdata.log` holds the `data.mud` lines (`from_mud` and `to_mud`, telnet commands and NAWS) and the `data.client.<uuid>` lines (what each client sends and receives).

- Passwords are masked: auto-login sets `mask_log`, input before login is a placeholder, and input typed while the MUD has echo off is a length placeholder (see [Input the MUD asked not to echo](#input-the-mud-asked-not-to-echo)). Tells, channels and all other MUD text are written as received.
- A command whose reply must stay out of the log returns `MaskedCommandResult` instead of `CommandResult`: its lines are logged as `<output not logged, N chars>`. `#bp.core.web.login` and `viewlogin` do this, since the reply is a one-time link (#1151).
- GMCP, telnet negotiation and web traffic (#1034). `RecordingTelnetWriter._record` (in `src/bastproxy/libs/net/negotiation.py`) writes every negotiation on the MUD link to `data.mud` and on each client link to `data.client.<uuid>`, sent and received, with the name padded to 12 characters like the other lines: `gmcp_from_mud`, `gmcp_to_mud`, `gmcp_from_client`, `gmcp_to_client` for GMCP (text `<package> <json>`, after the `Char.Login` redaction) and `negotiation_from_mud`, `negotiation_to_mud`, `negotiation_from_client`, `negotiation_to_client` for the rest (`WILL GMCP`, or `SB <OPTION> <repr of the first 200 bytes>` with `...` when cut). GA, EOR and NOP are not logged. Before login, a client's repeat of a command already logged is not logged again; one line per repeated command, ending in `(N times before login)`, is written when the client logs in or the link closes, and a client that sends more than 200 negotiation commands before login is closed (see [Record System](record_system.md#telnet-negotiation-records)). The log is written by the same record that makes the `TelnetNegotiation`, so it stays MUD-agnostic. A web client's `SocketClient` logs `client_open : websocket <addr>:<port>` when it opens and `client_write : <text>` for each live line it sends (not the replay), as a telnet `ClientConnection` does (it also logs `client_open`). Input typed while the MUD has echo off stays masked.
- Leave noisy GMCP packages out with `#bp.settings.pset networkdata_gmcp_exclude "Char.Vitals,Room.Info" -p plugins.core.log`: a comma separated list, compared case-insensitively against the package of each GMCP line; empty (the default) logs all.
- It is on by default. Turn it off with `#bp.settings.pset networkdata_log false -p plugins.core.log`.
- Decision (#783): it stays on by default because it is the record of the session, and the masking keeps passwords out of it. The toggle is for users who do not want tells and channels on disk, and retention bounds its growth. The old proxy only logged the MUD session with `log.file frommud`.

### Archive and retention

At midnight each of `bastproxy.log`, `networkdata/networkdata.log` and the per-type files rotates, and the rotated file is zipped into an `archive/` directory next to the log (`<name>.zip`, one member, mode 0o600) and removed.

- `archive_retention_days` (plugin `plugins.core.log`, default 30, 0 keeps everything) deletes zips in that `archive/` directory older than that many days. The age counts from the time the file was archived (the zip's modification time).
- Each archive job also zips plain rotated files (`<base>.YYYY-MM-DD`) left by earlier versions, so those are not deleted until one retention window after the first rotation after the upgrade.
- `#bp.core.log.archive <main|networkdata|type>` rotates the file at once to `<base>.YYYY-MM-DD_HH-MM-SS` and archives it. Without a target it lists the valid targets.
- The rename happens in the handler. The zip, sweep and prune run in a worker thread (`asyncio.to_thread`) when the event loop is running, and inline otherwise. A failed job is logged on the loop thread.

## Measured cost

Scratch measurement after #247 (Python 3.12.12, one run, median of 5 runs of 2000 calls, a `NullHandler` only, no plugins): `get_logger(NAME).debug(...)` costs 0.54 us per call with debug off and 5.02 us with debug on; `log_to` with two sources costs 1.44 us with debug off and 5.03 us with debug on. `tests/benchmarks/test_bench_logging.py` asserts at most 5 us for the debug-off single-source call when benchmarks are enabled (`doit benchmark_run`).

## Related

- [Record System](record_system.md)
- [ADR-0005](../decisions/0005-record-tracking-scope-change-contents-retention-and-cost.md)
- `info/logging_notes.txt`
