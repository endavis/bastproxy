---
title: Command System
description: How client commands are parsed, dispatched and documented
audience:
  - contributors
  - ai-agents
tags:
  - architecture
  - commands
---

# Command System

## Overview

The command system in bastproxy provides a comprehensive framework for parsing and executing commands from clients. Commands follow the pattern `#bp.<package>.<plugin>.<command>` (for example `#bp.core.commands.list`) and support argument parsing, help text, command history, and automatic discovery.

The system is built on:
- **Automatic command registration**: Commands discovered via decorators
- **Argument parsing**: Built on Python's argparse for robust parsing
- **Command history**: Tracks and allows rerunning previous commands
- **Fuzzy matching**: Matches partial package, plugin and command names (rules under [Command Invocation](#2-command-invocation))
- **Help generation**: Automatic help text from decorators and docstrings

## Key Components

### CommandsPlugin Class
**Location**: `src/bastproxy/plugins/core/commands/plugin/_commands.py`

The main plugin that manages all commands:

```python
class CommandsPlugin(BasePlugin):
    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self):
        self.commands_list: list[str] = []                    # "plugin_id.command" strings
        self.command_data: dict[str, dict[str, CommandClass]] = {}  # by plugin id, then command name
        self.command_history_data = ...                       # the saved history list (history.txt)
        self.current_command: CommandClass | None = None      # the command that is running
        self.current_input_event = None                       # guard for the event being handled
```

The prefix is not an attribute: it is the `cmdprefix` setting (default `#bp`), read with
`plugins.core.commands:command.prefix.get`.

Features:
- **Command registry**: Tracks all commands across all plugins
- **Fuzzy matching**: Finds packages, plugins and commands from partial names
- **History management**: Stores command history with size limit
- **Output formatting**: Standardizes command output

### CommandClass
**Location**: `src/bastproxy/plugins/core/commands/libs/_command.py`

Represents a single command:

```python
class CommandClass:
    def __init__(self, plugin_id, name, function, arg_parser,
                 format=True, group=None, preamble=True, show_in_history=True, shelp="", literal_args=False, owner_id=None):
        self.plugin_id = plugin_id          # The plugin the command sits under (the host)
        self.owner_id = owner_id or plugin_id  # The plugin whose function runs (#834)
        self.name = name                    # Command name
        self.function = function            # Bound method to execute
        self.arg_parser = arg_parser        # argp.ArgumentParser, built by the commands plugin
        self.group = group or ""            # the plugin sets the plugin id when no group is given
        self.show_in_history = show_in_history   # read by find_command: False = not recorded in the history
        self.literal_args = literal_args    # True = the argument string is not offered to ev_plugins.core.commands_args_modify (#776)
        self.format = format                # read when a client types the command: False = output not framed
        self.preamble = preamble            # read by format_return_message: False = no Begin/End Command lines
        self.full_cmd = "#bp.core.commands.list"  # the prefix, plugin and name, as typed
        self.count = 0                      # lifetime calls, kept across plugin reloads
        self.count_since_reload = 0         # calls since this instance was created
        self.stats = CommandStats()         # error_count, last_error, last_error_time
```

`show_in_history` decides whether the command line is recorded in the history: `find_command` returns it as the
`show_in_history` field of its `CommandLookup`. `format` and `preamble` are honoured when a command runs from client input (CM-2): `format=False`
returns the output unframed, and `preamble=False` drops the `Begin Command`, start time, finish time and
`End Command` lines.

`count` and `stats` carry over when the plugin reloads or unloads and loads again, and when the
commands plugin itself reloads. They reset when the proxy restarts. `count_since_reload` resets
whenever the command is rebuilt. Only an exception raised by the command function counts as an
error: bad arguments and a function returning `False` do not. `stats.last_error` is the string
`"<ExceptionType>: <message>"`, never the exception object.

### Command Decorators
**Location**: `src/bastproxy/plugins/core/commands/libs/_utils.py`

Decorators for defining commands. A method is registered when its name starts with `_command_` and it
carries `command_data`, which any of the three decorators creates; `AddCommand` is optional (a method with
only `@AddParser` is named after the method). A decorated method with another name is skipped, and discovery
logs a warning naming it.

```python
from bastproxy.plugins.core.commands import AddArgument, AddCommand, AddParser, CommandResult

@AddCommand(name="mycommand", show_in_history=True)
@AddParser(description="Does something useful")
@AddArgument("arg1", help="First argument")
@AddArgument("-o", "--option", help="Optional argument")
def _command_mycommand(self):
    """Command implementation."""
    args = self.api("plugins.core.commands:command.current.args.get")()
    # Process command
    return CommandResult(True, ["Success message"])
```

## How It Works

### 1. Command Registration

Commands are automatically discovered via decorators:

```python
class MyPlugin(BasePlugin):
    @AddCommand(name="test", show_in_history=True)
    @AddParser(description="Test command")
    @AddArgument("value", help="A value to test")
    @AddArgument("-v", "--verbose", action="store_true", help="Verbose output")
    def _command_test(self):
        """Test command implementation.

        Returns:
            CommandResult: success flag and output lines
        """
        # Get parsed arguments
        args = self.api("plugins.core.commands:command.current.args.get")()

        value = args["value"]
        verbose = args["verbose"]

        if verbose:
            return CommandResult(True, [f"Processing {value} in verbose mode"])
        return CommandResult(True, [f"Processed {value}"])
```

Write the decorators in this order by convention:
1. `@AddCommand` - Sets the name, group and options (optional)
2. `@AddParser` - Sets up the argument parser
3. `@AddArgument` (multiple) - Adds arguments

Only the order of several `@AddArgument` lines matters: they are added to the parser from top to bottom.
Names, descriptions and argument help are formatted with the plugin's attributes (`{plugin_id}`, for example),
so a literal `{` or `}` in them makes that one command fail to build. It is skipped with an ERROR log line
naming the plugin, the function and the string, and the plugin's other commands register.

### 2. Command Invocation

Commands are invoked from clients:

```
#bp.<package>.myplugin.test myvalue -v
#bp.<package>.myplugin.test "value with spaces" --verbose
```

The package is required (`#bp.core.proxy.info` works, `#bp.proxy.info` does not), `plugins.` is optional and
each part may be abbreviated (`#bp.c.comm.list`). A line is split on the command separator (`|` by default)
before anything else, so an argument cannot contain it.

The system:
1. Detects the command prefix (`#bp`) at the start of the line, ignoring leading whitespace and the case
   of the prefix (`#BP.core.proxy.info` runs, #782), and keeps the line from the MUD
2. Splits the line into package, plugin and command name
3. Matches the package and the plugin (fuzzy, loaded plugins only), then the command. With no command typed, the
   plugin's help shows, whatever arguments follow (#733, #862). Otherwise: an exact name, else the
   only name that starts with the text, else the best `token_set_ratio` score above 80 if it is unique
3a. Raises `ev_plugins.core.commands_args_modify` (args `plugin_id`, `command`, `args`, `client_id`) so a callback can rewrite the argument string. The variables plugin expands `%{name}` there (#776). It is skipped for a command with `literal_args`, for an empty argument string and for a `mask_log` line. Only the string passed to the command changes; the history keeps the typed line.
4. Parses arguments with `shlex` and argparse; an unknown argument or an abbreviated option is an error, reported with the command's help.
   A lone `help` acts as `-h` when the command has no positional argument (#791); with a positional, the word
   is the positional's value, because it could be meant as one
5. Executes the command function
6. Frames the output and sends it to the client that typed the command

### 3. Command Output

Commands return a `CommandResult`:
```python
from bastproxy.plugins.core.commands import CommandResult

return CommandResult(success, message=[])
```

- `success`: True if command succeeded, False otherwise (the command's help is appended to the output)
- `message`: List of strings to display to user. A single `str` is treated as one line.

Any other return value (a tuple, a bool, `None`) is logged at ERROR, counted as a command error, and
reported to the client as `Error running command: ...`. A command with nothing to say returns
`CommandResult(True)`.

Output is framed by `CommandClass.format_return_message`: a `Begin Command` line, the start time, the
messages, the finish time and an `End Command` line (more sections when the `simple_output` setting is off).
Color codes are converted when the lines are sent. With `format=False` the command's messages are sent
unframed, and with `preamble=False` the `Begin Command`, start, finish and `End Command` lines are left out
of the frame (the rest of it is unchanged).
The messages should be a list of strings; a bare string is treated as one line (before #397 it was printed one
character per line). A command that returns `False` gets its help appended to the output. An exception in the
command prints `Error running command`, is counted in the command's stats and gives the reason `function raised
an exception`. A failure while finding the command, formatting the output or sending it also prints
`Error running command` and is logged (#397).

### 4. Argument Parsing

Uses Python's argparse under the hood:

```python
@AddCommand(name="search")
@AddParser(description="Search for items")
@AddArgument("query", help="Search query")
@AddArgument("-c", "--count", type=int, default=10, help="Max results")
@AddArgument("-f", "--filter", choices=["all", "active", "inactive"])
@AddArgument("-v", "--verbose", action="store_true")
def _command_search(self):
    args = self.api("plugins.core.commands:command.current.args.get")()
    query = args["query"]
    count = args["count"]
    filter_type = args["filter"]
    verbose = args["verbose"]
    # ...
```

### 5. Command History

Commands are automatically tracked:
- Stored in a persistent dict (`history.txt` in the plugin's data directory)
- Written on the plugin's regular save (every 60 s, and at unload or shutdown), not once per line
- The repeat-command check (`lastcmd`, `cmdcount`) is kept in memory only; it is not a setting
- Holds at most `historysize` entries; a line already in the history moves to the end
- Can be listed with `history` and rerun with `!`
- A found command is recorded only when its `show_in_history` is true; an unknown command is not

## Command Decorators

### @AddCommand

Marks a method as a command:

```python
@AddCommand(
    name="mycommand",           # Command name (optional, uses method name)
    show_in_history=True,       # Include in command history
    format=True,                # Format output
    preamble=True,              # Add "#BP:" preamble
    group="MyGroup",            # Command group for organization
    shelp="Short help text",    # One-line help
    autoadd=True,               # False: do not register at load (add with command.add.by.func, force=True)
    literal_args=True,          # keep the argument string as typed: no args-modify event (#776)
    secret_args=True,           # the arguments are secret: the data log shows a mask (#1115)
    secret_reply=True,          # the reply is secret: the data log shows only its length (#1151)
)
```

`secret_args` is `False` (none), `True` (the whole argument string) or the full name of an API called as
`api(arg_string) -> int | None` that returns where the secret text starts (`None` for none). The data log, the
`Full Command Line` and `Arguments` rows of the reply, and the command's own log lines show `********` from there on.
`plugins.core.commands:command.secret.offset.get(line, declared_only=False)` splits a typed line on the command
separator, resolves each segment with the lookup `find_command` uses, and returns the earliest offset. A line
that starts with the prefix but resolves to no command has its arguments masked too. A missing or failing
declared API masks all of the arguments.

A line is not split on the separator after a command that declares secret arguments: that command takes the rest of
the line, so `#bp.core.proxy.mudpw a|b` receives `a|b`, and a command stacked after it on the same line runs as part
of its argument. Commands before it still stack, as do commands that declare no secret argument, including
`literal_args` ones. A line typed while the MUD has echo off is never split. A doubled separator (`||`) in such an
argument stays `||`: the dispatcher never collapsed it for a command line, so a stored value typed with `||` is
unchanged (#1116).

There are no default commands: typing only the plugin shows its help (#862).

`show_in_history` decides whether the line is recorded in the history. `format=False` sends the output unframed
and `preamble=False` drops the `Begin Command` and `End Command` lines (with the start and finish times), when the
command runs from client input. The default name is the method name
without `_command_`.

### @AddParser

Configures the argument parser:

```python
@AddParser(
    description="Full description of command",
    epilog="Additional help text"  # Optional
)
```

`formatter_class` is replaced after the parser is built by a factory that returns `argp.CustomFormatter` sized to `plugins.core.proxy:line.length.get`, so help and usage wrap to the requesting client's width (`linelen` when it has no NAWS width), not the 73 columns used when no width is given (#509). Help text is wrapped by display columns with `wcwidth.wrap`, so CJK and emoji count two columns (#528). The factory also passes the colour tokenizer, so `@` codes count zero columns (#542). `AddParser` takes keyword
arguments only; a positional argument raises `TypeError` (removed in #400, they were never used). The `-h` and `--help` flags are added to every command.

### @AddArgument

Adds an argument to the command:

```python
# Positional argument
@AddArgument("name", help="Help text")

# Optional argument
@AddArgument("-o", "--option", help="Help text", default="value")

# Flag
@AddArgument("-v", "--verbose", action="store_true", help="Enable verbose")

# Choice
@AddArgument("-t", "--type", choices=["a", "b", "c"], help="Type selection")

# Multiple values
@AddArgument("files", nargs="+", help="One or more files")

# Optional with default
@AddArgument("count", nargs="?", type=int, default=10, help="Count")
```

Arguments support all argparse features:
- `type`: Converter function (int, float, etc.)
- `default`: Default value if not provided
- `nargs`: Number of arguments ("?", "*", "+", or number)
- `choices`: List of valid values
- `action`: "store", "store_true", "store_false", "append", etc.
- `required`: For optional arguments
- `metavar`: Name in help text
- `dest`: Destination variable name

#### Why argparse, not plac, and the `+` prefix (#435)

plac is a decorator layer over argparse. It does not accept a `+` prefix out of the box (`++openfiles` parsed as a positional), defaults to `allow_abbrev=True` and exits via `SystemExit`. It would need the same overrides as `argp.ArgumentParser` plus a rewrite of every `@AddArgument` command, so `ArgumentParser` stays.

For `+` prefixes use stdlib argparse: `@AddParser` stores its kwargs and the commands plugin passes them to `argp.ArgumentParser`, so `@AddParser(prefix_chars="-+")` works. Pair it with a `+of`/`++openfiles` `store_true` argument sharing a `dest`. Caveat: a positional value starting with `+` (e.g. `+5`) is then read as an option, so opt in per command only.

## Important Files

### Core Command System
- `src/bastproxy/plugins/core/commands/plugin/_commands.py` - Main commands plugin
- `src/bastproxy/plugins/core/commands/libs/_command.py` - CommandClass implementation
- `src/bastproxy/plugins/core/commands/libs/_utils.py` - Command decorators
- `src/bastproxy/plugins/core/commands/libs/data/cmdargs.py` - Command argument data structures
- `src/bastproxy/plugins/core/commands/__init__.py` - Exports decorators

## Common APIs

### Command Execution
- `plugins.core.commands:command.current.args.get` - Get parsed args for current command
- `plugins.core.commands:command.format` - Get formatted command string
- `plugins.core.commands:command.line.run` - `(line, *, show_in_history=False)`: run a line as if the user typed it; `#bp` commands run, other text goes to the MUD, the command separator splits it (#564); a line run while an input line is handled is sent in that line's place (#714)
- `plugins.core.commands:command.run` - Run a command programmatically; returns `(success, messages)`
- `plugins.core.commands:command.run.structured` - `(command, argument_string="")`: run one command by its exact name (`core.web.status`; `#bp.` and `plugins.` prefixes accepted) and return `{"ok", "reason", "lines", "data"}`. No fuzzy matching; nothing is sent to a client and `commands_args_modify` is not raised. `reason` is `""` when ok, else `unknown_command`, `bad_arguments`, `failed` or `error`. Used by the web client socket `call` message (#845)
- `plugins.core.commands:command.reply.data.set` - `(value) -> bool`: while a `command.run.structured` runs, give the reply structured json data (`data`); outside a call it does nothing and returns False
- `plugins.core.commands:output.line.length.get` - Get the line length for formatting: the current client's width (`plugins.core.proxy:line.length.get`) minus the output indent

### Command Discovery
- `plugins.core.commands:command.add.by.func` - Add a command from a decorated method
- `plugins.core.commands:command.add.for.plugin` - `(host_id, func)`: add a command under another plugin that accepts it (#834)
- `plugins.core.commands:command.remove.for.plugin` - Remove a plugin's commands
- `plugins.core.commands:command.data.get` - Get command data for a plugin (`{}` for a valid plugin with no commands, or an invalid one)
- `plugins.core.commands:command.list.formatted` - Get formatted command list
- `plugins.core.commands:plugin.list.formatted` - Get formatted plugin list

### Output Formatting
- `plugins.core.commands:output.header.format` - Format output header
- `plugins.core.commands:output.subheader.format` - Format an output subheader
- `plugins.core.proxy:line.length.get` - Get the line length for the client running the command

Output is drawn at the width of the client that ran the command. `run_internal_command_from_event` sets the `output_client` context variable around the command, and `line.length.get` reads it. A client that reported its window size over NAWS gets its width minus the preamble prefix (`#BP: `, as long as the configured preamble plus 2), capped at the `linelen` setting and never under 40. A client without NAWS, or no single target client (a broadcast), gets `linelen`. Every reader of the line length goes through this API; `linelen` is read nowhere else. `plugins.core.utils:string.center.colored` and `line.cap` default their width to `plugins.core.proxy:line.length.get`, and full-width rules on command pages use it too. The shorter fixed rules (60, 50 or 40 columns) clamp with `min(N, line.length.get())`, so a wide client keeps the current width and a narrow one gets its line length; `libs.api` checks `libs.api:api.exists` first and falls back to 50 when the proxy plugin is not loaded.

`plugins.core.utils:table.format` fits tables to that width. When the rows are wider, data cells wrap inside their own columns (at spaces first, then within a word) and every `|` border stays aligned. Widths are display columns (`src/bastproxy/libs/textwidth.py`, see [Colour System](colors_system.md#display-width)), so a wide character takes two columns and is never cut in the middle. A word that has to be split breaks after the last `.`, `/`, `_` or `-` that fits. Header labels wrap only when nothing else makes the table fit (at spaces first, then within a word, down to one column each), and the header row grows to its tallest label. The table grows past the line length only when even one column per cell cannot fit.

## Built-in Commands

### List Commands
```
#bp.core.commands.list [plugin] [command]
```
Lists available commands. `plugin` is the full plugin id (`plugins.core.proxy`):
- No args: Lists all plugins
- A package such as `plugins.core`: Lists the plugins in it
- `plugin`: Lists commands in plugin
- `plugin command`: Shows help for specific command (the exact command name)

### Command Detail
```
#bp.core.commands.detail <command>
```
Shows the details of one command: plugin, group, function, lifetime calls, calls since reload,
error count, last error and its time, and the last run start and end. The command is a
`package.plugin.command` name such as `core.commands.list`; fuzzy partial names work.

### Command History
```
#bp.core.commands.history [-c|--clear]
```
Shows command history or clears it with `-c`

### Rerun Command
```
#bp.core.commands.! [number]
```
Runs a command from the history again, as if the client had typed it: a proxy command is dispatched, any other line goes to the mud. The rerun is attributed to the client that ran `!` and does not change the history list. Numbers are those of `history` (0-based):
- `!` - Reruns the last entry
- `! -2` - Reruns the entry 2 back from the end
- `! 5` - Reruns entry 5

The reply goes to the client that typed it. Numbers index the history list the same way whether or not it is
full, and a number outside `-len <= number < len` gets an "outside of history length" message (CM-8, fixed in #395).

## Common Patterns

### Basic Command

```python
@AddCommand(name="hello", show_in_history=True)
@AddParser(description="Say hello")
@AddArgument("name", help="Name to greet")
def _command_hello(self):
    """Say hello to someone."""
    args = self.api("plugins.core.commands:command.current.args.get")()
    return CommandResult(True, [f"Hello, {args['name']}!"])
```

### Command with Options

```python
@AddCommand(name="fetch", group="Data")
@AddParser(description="Fetch data from source")
@AddArgument("source", help="Data source name")
@AddArgument("-f", "--format", choices=["json", "xml", "csv"],
             default="json", help="Output format")
@AddArgument("-l", "--limit", type=int, default=100, help="Max records")
@AddArgument("-v", "--verbose", action="store_true", help="Verbose output")
def _command_fetch(self):
    """Fetch data with various options."""
    args = self.api("plugins.core.commands:command.current.args.get")()

    source = args["source"]
    format_type = args["format"]
    limit = args["limit"]
    verbose = args["verbose"]

    # Fetch data
    data = self.fetch_from_source(source, limit)

    # Format output
    if format_type == "json":
        output = self.format_as_json(data)
    elif format_type == "xml":
        output = self.format_as_xml(data)
    else:
        output = self.format_as_csv(data)

    messages = [f"Fetched {len(data)} records from {source}"]
    if verbose:
        messages.extend(output)

    return CommandResult(True, messages)
```

### Command with Subcommands

```python
@AddCommand(name="db", group="Database")
@AddParser(description="Database operations")
@AddArgument("operation", choices=["backup", "restore", "optimize"])
@AddArgument("-t", "--table", help="Specific table (optional)")
def _command_db(self):
    """Database management command."""
    args = self.api("plugins.core.commands:command.current.args.get")()

    operation = args["operation"]
    table = args["table"]

    if operation == "backup":
        return self.backup_database(table)
    elif operation == "restore":
        return self.restore_database(table)
    elif operation == "optimize":
        return self.optimize_database(table)
```

### Command with Formatted Output

```python
@AddCommand(name="status", group="Info")
@AddParser(description="Show system status")
def _command_status(self):
    """Show formatted system status."""
    # Get line length for formatting
    line_length = self.api("plugins.core.commands:output.line.length.get")()

    # Get header color from settings
    header_color = self.api("plugins.core.settings:setting.get")(
        "plugins.core.commands",
        "output_header_color"
    )

    # Build formatted output
    messages = [
        self.api("plugins.core.commands:output.header.format")("System Status"),
        f"{'Service':<20} {'Status':<10} {'Uptime':<15}",
        header_color + "-" * line_length + "@w",
        f"{'Database':<20} {'Running':<10} {'2d 5h 30m':<15}",
        f"{'API Server':<20} {'Running':<10} {'2d 5h 30m':<15}",
        f"{'Worker Pool':<20} {'Running':<10} {'2d 5h 30m':<15}",
    ]

    return CommandResult(True, messages)
```

### Error Handling

```python
@AddCommand(name="process")
@AddParser(description="Process data")
@AddArgument("file", help="File to process")
def _command_process(self):
    """Process a file with error handling."""
    args = self.api("plugins.core.commands:command.current.args.get")()
    filename = args["file"]

    try:
        # Process file
        result = self.process_file(filename)
        return CommandResult(True, [f"Successfully processed {filename}", f"Result: {result}"])

    except FileNotFoundError:
        return CommandResult(False, [f"@RError:@w File not found: {filename}"])

    except PermissionError:
        return CommandResult(False, [f"@RError:@w Permission denied: {filename}"])

    except Exception as e:
        get_logger(self.plugin_id).error("Error processing %s", filename, exc_info=True)
        return CommandResult(False, [f"@RError:@w Failed to process {filename}: {str(e)}"])
```

## Integration Points

### Event System
- Commands execute within event context
- Can raise events during execution
- Access event data via APIs

### Settings System
- Commands can modify settings
- Built-in `set` command for each plugin
- Settings control command behavior

### Plugin System
- Commands automatically discovered from plugins
- Commands removed when plugin unloads
- Plugin dependencies affect command availability

### Output System
- Commands integrate with color system
- Output formatted for clients
- Preambles and line endings added automatically

## Best Practices

### Command Design
1. **Clear Names**: Use descriptive command names (e.g., `fetch` not `f`)
2. **Good Help**: Write clear descriptions and argument help
3. **Consistent Returns**: Always return a `CommandResult`
4. **Error Handling**: Handle errors gracefully, return False on failure
5. **Formatting**: Use formatting helpers for consistent output

### Arguments
1. **Required First**: Put required arguments before optional ones
2. **Sensible Defaults**: Provide defaults for optional arguments
3. **Type Hints**: Use `type=` parameter for non-string arguments
4. **Validation**: Validate arguments and return errors for invalid input
5. **Help Text**: Write helpful descriptions for all arguments

### Performance
1. **Quick Commands**: Keep commands responsive
2. **Async Operations**: Use async for long-running operations
3. **Progress Updates**: Show progress for long operations
4. **Resource Cleanup**: Clean up resources in finally blocks

### Organization
1. **Group Commands**: Use `group` parameter to organize related commands
2. **Name Consistently**: Use consistent naming patterns
3. **Document**: Add docstrings to command functions
4. **Test**: Test commands with various argument combinations

## Command Execution Flow

1. **Client Input**: User types a line in the client; `ProcessDataToMud` splits it on the command separator
2. **Event Raised**: `ev_to_mud_data_modify` is raised once per resulting line
3. **Prefix Check**: The commands plugin checks whether the left-stripped line starts with the prefix; if not, the
   line goes through the antispam check and on to the MUD
4. **Command Parse**: Package, plugin and command name are extracted; the line is marked not to be sent to the MUD
5. **Fuzzy Match**: Find the matching package, plugin and command
6. **Argument Parse**: Parse arguments with `shlex` and argparse
7. **Command Execute**: Call the command function
8. **Format Output**: Frame the returned messages
9. **Send to Client**: Send the output to the client that typed the line
10. **History Update**: Add the line to the history when the event says so (a found command always does)

## Advanced Features

### Command Prefix

The prefix is one setting for the whole proxy, `cmdprefix` of `plugins.core.commands` (change it with
`#bp.core.commands.set cmdprefix <value>`). The setting is validated when it is set: a prefix that contains a `.` or a space, or is one character or
less, is rejected with a message and the old value is kept (CM-12, #399). A dotted prefix is therefore not
supported. Read it with:

```python
command_prefix = self.api("plugins.core.settings:setting.get")(
    "plugins.core.commands",
    "cmdprefix"
)
```

The prefix matches in any case: `#BP.core.proxy.info` runs, and the lookup rewrites the prefix to the
configured case before it splits the line (#782). Only the prefix is case-insensitive; the package, plugin and
command parts keep their own matching. Output and help show the configured case. The aliases, actions and
variables plugins decide whether a line is a command with the same rule, `bastproxy.libs.commandprefix`.

### Commands Are Fixed Once Registered (#792)

There is no API to change a registered command's attributes (the old `commands.change`, which no old plugin
called). `command.data.get` is read-only. A plugin that needs a different `show_in_history` or group removes the
command and adds it again: `command.remove.for.plugin`, or `command.add.by.func(..., force=True)` with the
changed decorator values. Decided in #792.

### Commands Added Under Another Plugin (#834)

`plugins.core.commands:command.add.for.plugin(host_id, func)` puts a bound `_command_` method of the calling plugin under another plugin's name, so `plugins.aardwolf.mapper` can add `#bp.client.mapper.portal`. The host must set `accepts_command_extensions_f = True` (the mapper does; `BasePlugin` defaults it to False). The call returns False and logs when the host is not loaded, has not opted in, is the owner, or `func` is not a command. [ADR-0024](../decisions/0024-plugins-add-commands-under-another-plugins-name-only-when-that-plugin-accepts-them.md) records the decision.

- **Host and owner.** `CommandClass.plugin_id` is the host and drives `full_cmd`, `prog`, storage and lookup. `CommandClass.owner_id` is the plugin taken from `func.__self__.plugin_id`; it defaults to `plugin_id` and drives the log targets, the tracking actor, the `CmdArgsRecord` owner and the command's `api` owner. The function runs as the owner's bound method.
- **Clashes.** A name the host already has under a different owner is refused with a WARNING naming both. The same owner adding the same name replaces it.
- **Reload and unload.** The commands plugin keeps `command_extensions` (host, name, owner, function), saved across its own reload. A host reload re-adds them, and the host's own command wins a clash. An owner unload removes its commands from every host and keeps their counts and error stats for a re-add.
- **Help.** The group is forced to the owner id, so `#bp.<host>` lists the command in a section named after the owner. The parser epilog reads `Added by <owner>` and `detail` shows an `Owner` row.

### Programmatic Execution

Run commands from code:

```python
# plugin id (full), command name, argument string; returns (success, messages),
# or (None, []) when the command does not exist
success, messages = self.api("plugins.core.commands:command.run")(
    "plugins.myplugin",
    "mycommand",
    "arg1 arg2 --flag"
)
```

### Custom Argument Types

```python
def positive_int(value):
    """Custom type for positive integers."""
    ivalue = int(value)
    if ivalue <= 0:
        raise argparse.ArgumentTypeError(f"{value} is not a positive integer")
    return ivalue

@AddCommand(name="limit")
@AddParser(description="Set limit")
@AddArgument("count", type=positive_int, help="Positive integer")
def _command_limit(self):
    args = self.api("plugins.core.commands:command.current.args.get")()
    # args["count"] is guaranteed to be a positive integer
    return CommandResult(True, [f"Limit set to {args['count']}"])
```

### Conditional Command Registration

Discovery scans the attributes of the plugin instance, so a function defined inside a method is never found.
Declare the command with `autoadd=False` and add it when the feature is available:

```python
@AddCommand(name="advanced", autoadd=False)
@AddParser(description="Advanced command")
def _command_advanced(self):
    return CommandResult(True, ["Advanced feature"])

@RegisterPluginHook("after_load")
def _phook_initialize(self):
    if self.has_advanced_features():
        self.api("plugins.core.commands:command.add.by.func")(self._command_advanced, force=True)
```

## Debugging Commands

### Show Command Details

```python
# Get command details
command_data = self.api("plugins.core.commands:command.data.get")(
    "plugins.myplugin"
)

for cmd_name, cmd_obj in command_data.items():
    print(f"Command: {cmd_name}")
    print(f"Function: {cmd_obj.function.__name__}")
    print(f"Group: {cmd_obj.group}")
    print(f"Help: {cmd_obj.arg_parser.description}")
```

### Test Arguments

```python
# Test argument parsing
parser = command_obj.arg_parser
try:
    args = parser.parse_args(["arg1", "arg2", "--flag"])
    print(f"Parsed: {args}")
except argp.ArgumentError as exc:  # the parser raises; it never exits
    print(f"Argument parsing failed: {exc.message}")
```

## Troubleshooting

### Command Not Found
- Check decorator order: @AddCommand, @AddParser, @AddArgument
- Verify plugin is loaded
- Check method name starts with `_command_` (a decorated method with another name is skipped, and the log has a WARNING line naming it)
- Check that `autoadd=False` is not set on `@AddCommand`
- Look in the log for an ERROR line "Command ... skipped": a `{` or `}` in a name, description or argument
  help skips that command; the plugin's other commands still register

### Arguments Not Parsing
- Check argument names match what you're accessing
- Verify type conversions are correct
- Test with `parser.parse_args()` directly
- Check for typos in argument names

### Output Not Formatted
- Verify `format=True` in @AddCommand
- Check the return value is a `CommandResult`
- Ensure messages are strings, not other types

### History Not Working
- A command is recorded only when its `show_in_history` is true, and a failing one is recorded like any other
- An unknown `#bp` command is not recorded; the lines after it in the same input are recorded as usual (each line is decided on its own result)
- The history holds `historysize - 1` entries
