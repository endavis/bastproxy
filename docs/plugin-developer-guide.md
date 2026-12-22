---
title: Plugin Developer Guide
description: A task-oriented path for plugin authors, covering communication, plugin structure and reloading, hooks and events, commands and triggers
audience:
  - contributors
tags:
  - plugins
  - guide
---

# Plugin Developer Guide

This page is the path through writing a plugin. Each section gives a short how-to with excerpts
from code that ships with bastproxy, then links to the architecture page that holds the detail.
The pages under `docs/claude/` are organised by system; this one is organised by what a plugin
author does. For short worked examples organised as "I want to ...", see the
[Plugin Cookbook](plugin-cookbook.md).

Every excerpt names its source file. The API names in this page are checked against the source by
`tests/test_plugin_developer_guide.py`.

- [Communicating with the client and the MUD](#communicating-with-the-client-and-the-mud)
- [Writing a plugin](#writing-a-plugin)
- [Hooks and events](#hooks-and-events)
- [Commands](#commands)
- [Triggers](#triggers)
- [Waiting for output](#waiting-for-output)

## Communicating with the client and the MUD

Data moves as a `NetworkData` (a list of `NetworkDataLine`) wrapped in one of four records. All
four are imported from `bastproxy.libs.records`.

| Record | Sends to | Raises first |
| :--- | :--- | :--- |
| `ProcessDataToMud` | the MUD | `ev_to_mud_data_modify`, for lines from a client |
| `SendDataDirectlyToMud` | the MUD | nothing; it raises `ev_to_mud_data_read` after sending |
| `ProcessDataToClient` | clients | `ev_to_client_data_modify`, for lines from the MUD |
| `SendDataDirectlyToClient` | clients | nothing; it raises `ev_to_client_data_read` after sending |

The `Process` records raise the modify event and then hand the message to the matching `Send`
record, so plugins such as commands, watch and triggers see the data first. A `Send` record
skips the modify event. Build the record and call it.

### To the client

From `src/bastproxy/plugins/core/proxy/plugin/_proxy.py`, `_api_proxy_restart`:

```python
from bastproxy.libs.records import NetworkData, SendDataDirectlyToClient

        SendDataDirectlyToClient(
            NetworkData(
                [f"Restarting bastproxy on port: {listen_port} in {restart_in} seconds"],
                owner_id=f"{self.plugin_id}:_api_proxy_restart",
            )
        )()
```

A send made from a trigger or any other MUD-data event handler reaches the client after the lines
of the MUD data that caused it (#746).

`clients=` and `exclude_clients=` take lists of client UUIDs; with neither, the data goes to every
client. `SendDataDirectlyToClient.can_send_to_client` in
`src/bastproxy/libs/records/rtypes/clientdata.py` decides per client: an excluded client never gets
it, a view-only client does not get internal lines unless it is named in `clients`, and a client
must be logged in unless the line is `prelogin`.

A command does not need any of this. It returns a `CommandResult`, and the commands plugin sends
the output to the client that ran it (see [Commands](#commands)).

### Linking text to a command

A line of output can hold text a web client or MXP client user clicks to run a command. Build the line with `link_line` and return it from a command, or send it in a `NetworkData`:

```python
from bastproxy.libs.outputlink import OutputLink, link_line

        return CommandResult(
            True,
            [link_line("Go to ", OutputLink("room 12", "mapper.goto", ["12"]))],
        )
```

- Other Telnet clients, the logs and the MUD get the text only, with no markup. A web client shows a link, and an MXP client gets it as a `<send>` element that types `#bp.<command> <args>` when clicked (see [Output links](claude/web_system.md#output-links-960)). Only a line the proxy made has links: MUD output never becomes a link.
- `OutputLink` takes an optional `prompt` (a list of `ViewBuilder.prompt_field` results) that makes a web client ask for input and append the typed values to `args`; see [Views](claude/web_system.md#views). An MXP client gets the same `<send>` element.
- Only `+` with a `str` keeps the links, so build the line with `link_line` last or add to it with `+`. Every other operation gives a plain `str`: the text stays and the links are lost.

  | Keeps the links | Loses the links |
  | :--- | :--- |
  | `"   " + line`, `line + "!"`, `line + other_linked` | f-strings, `str.format`, `%` formatting, `"".join(...)` |
  | The command output path: the output indent, `simple_output` and the default format, `run_internal_command_from_event`, `NetworkData` and the web `output` payload | slices, `strip`, `ljust`, `center`, `replace`, `upper`, `splitlines`, `line * 2`, `str(line)` |
  | | `colorcode.to.ansicode` on text with colour codes, `string.center.colored` (they build a new `str`) |

  Convert colour codes and pad a line before you pass it to `link_line`, which takes raw text. A link's text may hold colour codes; the proxy matches it from the end of the line.
- `command` and `args` follow the rules of a link in a view (`command` 1 to 256 characters; `args` text or a list of text). For an MXP client a link is left as plain text when what it would type holds a control character, `|`, the command separator, `&` or `%{`. The `args` are values passed to the command, never run as a command. Never build `command` from text the MUD sent.
- The text of a link is shown to the user. When it comes from the MUD (a mob or room name), escape it with `plugins.core.colors:colorcode.escape` first.

Details: [Output links](claude/web_system.md#output-links-960) and the [cookbook](plugin-cookbook.md#i-want-to-make-output-a-web-client-can-click).

### To the MUD

From `src/bastproxy/plugins/core/proxy/plugin/_proxy.py`, the password step after connecting:

```python
from bastproxy.libs.records import NetworkData, SendDataDirectlyToMud

                SendDataDirectlyToMud(NetworkData(pasw))()
```

`SendDataDirectlyToMud` accepts a `client_id`. It is stored on the record and given to
`ev_to_mud_data_read` listeners as `event_record["client_id"]`. Command history comes only from
client input that goes through `ProcessDataToMud`, so a send through `SendDataDirectlyToMud` is never
recorded. To keep a command out of history, use `@AddCommand(show_in_history=False)`.

Details: [Data flow](claude/data_flow.md#processing-records) and
[the four data events](claude/data_flow.md#data-flow-events).

## Writing a plugin

### File structure

A plugin is a package two levels under `plugins/`, with a `plugin/` subpackage:

```text
plugins/<package>/<plugin>/
    __init__.py        # metadata
    plugin/
        __init__.py    # exports Plugin
        _<plugin>.py   # the class
    libs/              # optional helpers
```

Bundled plugins live under `src/bastproxy/plugins/`. Your own plugins go in
`$BASTPROXY_HOME/plugins/<package>/<plugin>`, or ship them as an installed package; see
[packaging plugins](#packaging-plugins), [user plugins](claude/plugin_system.md#user-plugins) and
[the directory layout](claude/plugin_system.md#directory-layout).

The metadata is in the plugin's `__init__.py`. From `src/bastproxy/plugins/core/watch/__init__.py`:

```python
# these 4 are required
PLUGIN_NAME = "Command Watch"
PLUGIN_PURPOSE = "watch for specific commands from clients"
PLUGIN_AUTHOR = "Bast"
PLUGIN_VERSION = 1

PLUGIN_REQUIRED = True
```

Keep each line to a single assignment with nothing after the value; the metadata is read line by
line (see [plugin structure](claude/plugin_system.md#plugin-structure)).

The loader instantiates `plugin_module.Plugin(plugin_id, plugin_info)`, so the `plugin/` package
must export a name `Plugin`. From `src/bastproxy/plugins/core/help/plugin/__init__.py`:

```python
__all__ = ["Plugin"]

from ._help import HelpPlugin as Plugin
```

The class itself subclasses `BasePlugin` from `bastproxy.plugins._baseplugin`.

A module can set `CANRELOAD = False` (see `src/bastproxy/plugins/core/events/libs/_utils.py`). The
loader leaves such a module in `sys.modules` when the plugin is unloaded or reloaded, so it is not
imported again.

### Loading and reloading

The `pluginm` plugin has the commands:

```text
#bp.core.pluginm.load <plugin> [<plugin> ...]
#bp.core.pluginm.unload <plugin>
#bp.core.pluginm.reload <plugin>
#bp.core.pluginm.prune [-d]
```

`load` adds a plugin to the `pluginstoload` startup list and `unload` removes it. An entry whose
plugin is not found at startup is skipped with a warning and stays in the list, so the plugin
loads again once it is back. `#bp.core.pluginm.prune` removes the entries that are not found;
`-d` lists them without removing them.

`<plugin>` is the plugin id without the `plugins.` prefix, for example `core.help`. `load` takes
any number of plugins, and a package name such as `aardwolf` loads every `plugins.aardwolf.*`
plugin that is not loaded, in one call and with dependencies. A partial name matches nothing.
`unload` and `reload` take one plugin. Three
attributes of the plugin instance change what a reload does; their defaults are set in
`src/bastproxy/plugins/_baseplugin/_base.py`:

| Attribute | Default | Effect |
| :--- | :--- | :--- |
| `can_reload_f` | `True` | When `False`, a reload is refused and nothing is unloaded. The watch plugin sets it in its `__init__` hook. |
| `accepts_command_extensions_f` | `False` | When `True`, other plugins may add commands under this plugin's name with `command.add.for.plugin`. The mapper sets it in its `__init__` hook. |
| `reload_dependents_f` | `False` | When `True`, the plugins that depend on this one are reloaded with it. The mudcmds and mapper plugins set it. A dependent is a plugin that lists this one in its `PLUGIN_DEPENDENCIES`; a plugin that only calls this plugin's API without listing it is not reloaded, so a plugin that registers callbacks with the mapper lists `plugins.client.mapper` in `PLUGIN_DEPENDENCIES`. |
| `attributes_to_save_on_reload` | `[]` | Names of attributes to carry over. The proxy plugin sets `["mud_connection"]`. |

From `src/bastproxy/plugins/core/proxy/plugin/_proxy.py`:

```python
        self.attributes_to_save_on_reload = ["mud_connection"]
```

When the plugin is reloading, its `uninitialize` hook stores each named attribute with
`libs.plugins.reloadutils:cache.add`, and the loader restores them on the new instance right after
it is built. `cache.get` and `cache.remove` are the other two calls in
`src/bastproxy/libs/plugins/reloadutils.py`. Set the attribute list in your `__init__` hook;
see [reloading](claude/plugin_system.md#7-reloading) for the order of steps.

Three habits keep a reload clean:

- **Look plugin instances up at runtime.** Do not keep one in an attribute or other long-lived
  storage. A reload builds a new instance, and the old one stays alive for as long as anything
  refers to it, where it can still act next to the new one. Reach another plugin through its API
  instead; see [API usage](claude/api_system.md#api-usage).
- **Keep cross-plugin imports few.** A reload does not update names another module already
  imported. A decorator defined in a reloaded module stays the old object in every module that
  imported it, and those modules keep the old module alive until they are reloaded too.
- **Keep references out of the reload cache.** Do not name an attribute in
  `attributes_to_save_on_reload` when its value refers back to anything in the plugin being
  reloaded, since that would carry the old code into the new instance.

Data that depends on another plugin's state is rebuilt when that plugin reloads. The commands
plugin does this: its `ev_plugin_loaded` callback collects the `_command_*` methods of each new
plugin again.

## Packaging plugins

A plugin package can live in its own repository and be installed next to bastproxy. The package
holds one folder per plugin, each laid out as in [Writing a plugin](#writing-a-plugin):

```text
bastproxy-aardwolf/
    pyproject.toml
    src/bastproxy_aardwolf/
        __init__.py          # optional PACKAGE_DESCRIPTION
        connect/             # a plugin: PLUGIN_NAME in __init__.py, plugin/ subpackage
```

Register the package in the `bastproxy.plugins` entry-point group:

```toml
[project.entry-points."bastproxy.plugins"]
aardwolf = "bastproxy_aardwolf"
```

The entry name sets the plugin IDs: the plugin above is `plugins.aardwolf.connect`, whatever the
module is called. The name must be a valid identifier.

- **Same environment.** bastproxy reads entry points from its own environment, so the package
  must be installed there.
- **Developing.** Make bastproxy a dependency of the plugin repo and run it from there, so one
  `.venv` holds both. In the plugin repo's `pyproject.toml`:

  ```toml
  [tool.uv.sources]
  bastproxy = { path = "../bastproxy", editable = true }
  ```

  Then `uv run bastproxy` starts bastproxy with the plugin discovered.
- **Symlinks are not the same.** A symlink from `$BASTPROXY_HOME/plugins` runs the code in
  bastproxy's environment, without the package's own dependencies.
- **Overriding.** A copy in `$BASTPROXY_HOME/plugins` with the same plugin ID wins over the
  installed one, and a warning is logged. A bundled package name is never overridden. A folder
  named like an installed package keeps this per-plugin override, and its own-name imports
  resolve to the installed package.

See [Installed Plugin Packages](claude/plugin_system.md#installed-plugin-packages).

### Installing a plugin package from source

`bastproxy plugin` is run from a shell, outside the proxy, and installs a package from its git
repository without an environment install ([ADR-0031](decisions/0031-plugin-packages-install-from-source-through-a-bastproxy-plugin-cli-command.md)).
It clones the repository to `$BASTPROXY_HOME/plugins/.sources/<repo>/`, links the package folder
as `$BASTPROXY_HOME/plugins/<name>/` and records it in `$BASTPROXY_HOME/plugins/.sources/installs.json`.
A bare `bastproxy` still starts the proxy.

```text
bastproxy plugin install <source> [--ref <branch|tag|commit>] [--copy] [--force]
bastproxy plugin update [<name>]   # no name updates every package
bastproxy plugin list
bastproxy plugin remove <name>
```

- **Source:** an `https://` or `ssh://` URL, an scp-style `user@host:path`, or an existing local
  folder. A source or ref that starts with `-` is refused.
- **Package folder:** found from the repository's `pyproject.toml`, which needs exactly one
  `[project.entry-points."bastproxy.plugins"]` entry; its name is the folder name under `plugins/`.
- **Link or copy:** a relative symlink by default, so `update` is a git operation. `--copy`
  copies the folder, and so does a failing symlink call (Windows); `update` refreshes a copy.
- **Existing folders:** `install` refuses a `plugins/<name>` it does not manage. `--force` moves it
  to `$BASTPROXY_HOME/plugins/.sources/replaced/<name>-<timestamp>`. `update` and `remove` only
  touch recorded packages, and `update` refuses a clone with local changes.
- **Dependencies:** never installed. Each missing or too-old requirement of the package is printed
  as a `uv pip install "<requirement>"` line to run in the environment that runs bastproxy.
- **Version file:** when the package's `pyproject.toml` sets a hatch-vcs `version-file` (or
  setuptools-scm `version_file`), `install` writes that gitignored module (for example
  `_version.py`) from git before linking or copying, so the package imports; an existing file is
  kept, `update` regenerates it, and a path outside the clone is refused.
- **Failure:** a failed install leaves nothing behind. Errors print as `error: ...` on stderr with
  exit code 1.

#### I want to install the Aardwolf plugins

```text
bastproxy plugin install https://github.com/endavis/bastproxy-aardwolf.git
bastproxy plugin list
bastproxy plugin update aardwolf
```

Run any `uv pip install` lines the install printed, then restart bastproxy. `--ref v1.4.0` pins a
tag. `bastproxy plugin remove aardwolf` undoes the install.

### I want my plugin package's version on the About page

Define `__version__` in the package's top-level module, and web clients list the package next
to the proxy version. A package is listed when it is an installed plugin package or a user
package imported under its own name, and one of its plugins is loaded. Bundled plugins are not
listed: the proxy version covers them.

```python
# src/bastproxy_aardwolf/__init__.py
__version__ = "1.4.0"  # required, a string
__title__ = "bastproxy-aardwolf"  # optional display name
__url__ = "https://github.com/example/bastproxy-aardwolf"  # optional, https only
```

The proxy sends `{"name": "bastproxy-aardwolf", "version": "1.4.0", "url": "..."}` in the
socket `hello`. Without `__title__` the name is the module name. A version or title longer than
100 characters, or a missing or non-string `__version__`, leaves the package out; a `__url__`
that is not `https` or is over 300 characters is dropped.

When the package runs from a git checkout (for example installed editable), the proxy works out
the version from git instead, so it matches the code that runs: `1.4.0` on a tag,
`1.4.1.dev3+gabc123def` three commits past it, and `.dYYYYMMDD` added when tracked files have
uncommitted changes. Only plain release tags (`1.4.0` or `v1.4.0`) are understood; any other
nearest tag, no `git`, or a package outside a checkout uses `__version__`. See
[Plugin package versions](claude/web_system.md).

## Hooks and events

bastproxy has two mechanisms that are both called hooks in conversation. They differ in who may
create them.

### Lifecycle hooks

`RegisterPluginHook(hook_name, priority=50)` marks a `_phook_*` method to run at a point in the
plugin's life. The set is fixed: `VALID_HOOK_NAMES` in
`src/bastproxy/plugins/_baseplugin/libs/_pluginhooks.py` is `__init__`, `after_load`,
`character_active`, `save` and `uninitialize`. Any other name raises `ValueError`, so a plugin cannot create a new lifecycle
hook. From `src/bastproxy/plugins/test/triggers/plugin/_triggerex.py`:

```python
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook

    @RegisterPluginHook("after_load")
    def _phook_triggerex_initialize(self) -> None:
```

The `__init__` hook runs at the end of the base class's constructor, which is where
`src/bastproxy/plugins/core/watch/plugin/_watch.py` sets its attributes:

```python
    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self) -> None:
        """Initialize the instance."""
        self.can_reload_f = False
```

The `character_active` hook runs each time the character becomes active (`ev_libs.api_character_active`),
and at load when the MUD is connected and the character is already active. It runs again after a
disconnect and a new login, once per login. Hooks in one plugin run in priority order; the order
across plugins follows `is_character_active_priority`. Use it instead of overriding
`_eventcb_baseplugin_after_character_is_active`:

```python
from bastproxy.libs.records import NetworkData, SendDataDirectlyToMud

    @RegisterPluginHook("character_active", priority=50)
    def _phook_request_state(self) -> None:
        """Ask the MUD for the current state."""
        SendDataDirectlyToMud(NetworkData(["score"], owner_id=f"{self.plugin_id}:_phook_request_state"))()
```

`command.run` is not the way to send a MUD command: it takes a plugin id and a command name and runs a `#bp`
command. Send with `SendDataDirectlyToMud`, as in [To the MUD](#to-the-mud). To wait for the
answer, see [Waiting for output](#waiting-for-output).

The base class registers its own hooks at fixed priorities, which decides the order against yours;
see [plugin hooks](claude/plugin_system.md#plugin-hooks) for the table.

### Events

Events are what a plugin can create, register to and pass data through. The calls below are all
API calls made through `self.api(...)`.

**Create** an event with `"plugins.core.events:event.add"`. From `_api_watch_add` in
`src/bastproxy/plugins/core/watch/plugin/_watch.py`:

```python
        self.api("plugins.core.events:event.add")(
            item.event_name,
            item.owner,
            description=[f"event for {watch_name} for {regex}"],
            arg_descriptions={
                "matched": "The matched arguments from the regex",
                "cmdname": "The command name that was matched",
                "data": "The data that was matched",
                "line": (
                    "The NetworkDataLine being sent; set .line to rewrite it "
                    "or .send = False to stop it"
                ),
            },
        )
```

**Raise** it with `"plugins.core.events:event.raise"`; the keyword `event_args` is the data. From
`_eventcb_check_command` in the same file:

```python
                self.api("plugins.core.events:event.raise")(item.event_name, event_args=match_args)
```

**Register** with the `RegisterToEvent` decorator on a method whose name starts with `_eventcb_`
(other names are ignored with a warning), or at runtime with
`"plugins.core.events:event.register"`, whose `prio` keyword sets the priority. From
`src/bastproxy/plugins/core/watch/plugin/_watch.py`:

```python
from bastproxy.plugins.core.events import RegisterToEvent

    @RegisterToEvent(event_name="ev_plugin_unloaded")
    def _eventcb_plugin_unloaded(self) -> None:
        """A plugin was unloaded."""
        event_record = self.api("plugins.core.events:event.current.record.get")()
```

**Unregister** at runtime with `"plugins.core.events:event.unregister"`, passing the event name
and the function (see [unregistering](claude/event_system.md#unregistering-from-an-event)). When
a plugin unloads, its registrations are removed for it.

`{attribute}` placeholders in an event name are filled from the plugin instance. From
`src/bastproxy/plugins/core/triggers/plugin/_triggers.py`:

```python
    @RegisterToEvent(event_name="ev_{plugin_id}_var_enabled_modified")
```

**How data flows.** `Event.raise_event` in `src/bastproxy/plugins/core/events/plugin/_event.py`
turns the `event_args` dict into an `EventDataRecord` and runs a `ProcessRaisedEvent` for it. The
callbacks run in priority order, lower numbers first (50 is the default). A callback gets the
record with `"plugins.core.events:event.current.record.get"` and reads or changes its keys; the
next callback sees the change. `event.raise` returns the `ProcessRaisedEvent`, whose `event_data`
is the record after the callbacks have run.

With `data_list` and `key_name`, as the data events use, the same record is reused for each item:
`event_record["line"]` is set to each item in turn, and every callback runs for each one. An
exception in a callback is logged and the remaining callbacks still run. See
[how a data event runs](claude/data_flow.md#how-a-data-event-runs).

**Events worth knowing**, all raised from the base plugin or core plugins:

- `ev_plugin_loaded` and `ev_plugin_unloaded`, with `plugin_id` in the record
  (`src/bastproxy/plugins/_baseplugin/_base.py`)
- `ev_plugin_save`, when a plugin saves
- `ev_<plugin_id>_var_<setting>_modified`, raised by the settings plugin when a setting changes
  (`src/bastproxy/plugins/core/settings/plugin/_settings.py`). For a setting added with
  `secret=True`, `newvalue` and `oldvalue` hold the mask `********`; read the real value with
  `"plugins.core.settings:setting.get"`
- the four data events from the table above

The full list is in [common event names](claude/event_system.md#common-event-names).

### Watching client input

`"plugins.core.watch:watch.add"` registers a regex that is matched against each line the client
types, and raises an event of its own when it matches. Register a callback to that event with
`RegisterToEvent`.

- The regex is matched with `re.match` against the typed line with its leading and trailing
  whitespace stripped, so `^superhero loud$` matches `  superhero loud `. The line that reaches the
  MUD is not changed by matching.
- The callback gets `event_record["matched"]` (the regex's named groups), `cmdname`, `data` (the
  stripped text) and `line`, the `NetworkDataLine` being sent.
- To rewrite the line, set `args["line"].line = "new text"`. To stop it from being sent, set
  `args["line"].send = False`. Both changes are recorded on the line with the callback as actor.
- Every matching watch fires, each against the original stripped text. A later callback sees an
  earlier one's rewrite in `args["line"].line`, and the last writer wins.
- Watch runs at priority 52 on `ev_to_mud_data_modify`: after the commands plugin (50), so a
  rewrite into `#bp...` is not run as a proxy command, and before aliases (55) and variables (60),
  so a rewritten line is still alias- and `%{name}`-expanded. A stopped line is skipped by both.

## Commands

A command is a `_command_*` method that returns a `CommandResult`. The decorators come from
`bastproxy.plugins.core.commands`. From `_command_list` in
`src/bastproxy/plugins/core/watch/plugin/_watch.py`:

```python
from bastproxy.plugins.core.commands import AddArgument, AddParser, CommandResult

    @AddParser(description="list watches")
    @AddArgument(
        "match",
        help="list only watches that have this argument in them",
        default="",
        nargs="?",
    )
    def _command_list(self) -> CommandResult:
        """List watches."""
        args = self.api("plugins.core.commands:command.current.args.get")()
```

and its last line:

```python
        return CommandResult(True, message)
```

The smallest example is `_command_raise` in `src/bastproxy/plugins/test/cmddec/plugin/_cmddec.py`.
`CommandResult(success, message)` is defined in `src/bastproxy/plugins/core/commands/libs/_utils.py`;
`message` is a list of lines or one string, and `success=False` makes the dispatcher append the
command's help to the output.

A command is run as `#bp.<package>.<plugin>.<command>`, for example `#bp.core.pluginm.reload`.
`#bp` is the `cmdprefix` setting; the prefix matches in any case (#782).

The path from the client's input to the output uses two events, both handled by the commands
plugin (`src/bastproxy/plugins/core/commands/plugin/_commands.py`):

- `ev_plugin_loaded`: `_eventcb_plugin_loaded` collects the new plugin's `_command_*` methods
  through `update_commands_for_plugin`. `ev_plugin_unloaded` removes them again.
- `ev_to_mud_data_modify`: `_eventcb_check_for_command` looks at each client line. When the line,
  left-stripped, starts with the `cmdprefix` setting, `run_internal_command_from_event` runs the
  command, sets `line.send = False` so the line does not reach the MUD, and sends the output with
  `SendDataDirectlyToClient(..., clients=...)` to the client that typed it. Any other line passes
  through to the MUD. `plugins.core.watch` runs at priority 52 and may rewrite or stop the line
  (see [Watching client input](#watching-client-input)); `plugins.client.aliases` then rewrites or re-sends an alias line at priority 55, and
  `plugins.client.variables` expands `%{name}` references in the remaining lines at priority 60,
  after command handling; see [Aliases](client/aliases.md) and [Variables](client/variables.md).
  `plugins.client.actions` runs a command from a trigger's match through
  `plugins.core.commands:command.line.run` for the `execute` target, so its parts take this same path (the `client` and `mud` targets send the text directly); see [Actions](client/actions.md).

Details: [command execution flow](claude/command_system.md#command-execution-flow) and
[decorators](claude/command_system.md#command-decorators).

### I want a command that takes a password

Declare the argument secret so the data log and the reply show `********` instead of it:

```python
@AddCommand(name="setpw", show_in_history=False, secret_args=True)
@AddArgument("value", help="the new password", nargs="?", default="")
def _command_setpw(self) -> CommandResult:
    ...
```

`secret_args=True` masks the whole argument string. When only part is secret, give the full name of an API
that takes the argument string and returns the index where the secret text starts, or `None`. The
`set` command does this with `secret_args="plugins.core.settings:setting.secret.offset.get"`.

## Storing data in SQLite

A plugin gets a SQLite database from the sqldb plugin with one API call. Pass plain data: dicts for
the tables and a dict for the migrations. The plugin does not subclass anything and does not call
`postinit()`.

```python
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook

STATS_SQL = """CREATE TABLE stats(
    stat_id INTEGER NOT NULL PRIMARY KEY autoincrement,
    name TEXT NOT NULL,
    level INT default 1
);"""


class StatsPlugin(BasePlugin):
    @RegisterPluginHook("after_load")
    def _phook_stats_add_db(self) -> None:
        self.statdb = self.api("plugins.core.sqldb:database.add")(
            self.plugin_id,
            "stats",
            [{"name": "stats", "sql": STATS_SQL, "keyfield": "stat_id"}],
        )
```

Add `PLUGIN_DEPENDENCIES = ["plugins.core.sqldb"]` to the plugin's `__init__.py`, so a reload of
the sqldb plugin reloads yours and the database is added again.

`database.add(owner_id, name, tables=(), *, version=1, migrations=None, directory=None)`:

- `owner_id` is the plugin id. `name` matches `[a-z][a-z0-9_]*`.
- Each table is a dict with `name` and `sql`, and optionally `keyfield`, `precreate` and
  `postcreate`. The hooks take the database and run on a fresh database only. The `sql` is the
  current schema, including columns that a migration adds to an older file.
- `version` is the schema version. `migrations` maps each version from 2 up to `version` to a SQL
  script string or to a callable taking the database. A step runs when an older file is opened,
  after a backup into `archive/`. A fresh database is set to `version` without running steps.
- `directory` defaults to the plugin's data directory, so two plugins can both name a database
  `stats`.
- A bad definition raises `ValueError` before any file is made. A failed migration closes the
  database and raises `sqlite3.Error`.

The call returns the database and registers, under the owner, the APIs `<owner>:<name>.select`,
`.modify`, `.modify.many` and `.row.get`, and the `db*` commands (`dbselect`, `dbtables`,
`dbmodify`, `dbvac`, `dbclose`, `dbremove`, `dbbackup`). When the plugin unloads, the sqldb plugin
closes the database and the APIs and commands are removed. Never import the sqldb plugin's modules;
use the API.

A plugin can add several databases. The `db*` commands act on one of them: with a single database
they work as before, with several each needs `--db <name>`, for example:

```text
dbselect --db stats select * from things
dbbackup --db stats nightly
```

An unknown name or a missing `--db` lists the available databases and changes nothing. `dbtables`
without `--db` and without a table lists the tables of every database.

`plugins.core.sqldb:baseclass.get` and the subclass pattern still work but emit a
`DeprecationWarning`. See [ADR-0014](decisions/0014-plugins-add-sqldb-databases-through-databaseadd-with-plain-data-definitions.md).
The [SQLite Database System](claude/sqldb_system.md) page describes the whole system.

## Triggers

A trigger matches a line from the MUD against a regex and raises an event. From
`src/bastproxy/plugins/test/triggers/plugin/_triggerex.py`:

```python
    @RegisterPluginHook("after_load")
    def _phook_triggerex_initialize(self) -> None:
        """Register a test trigger to capture say events."""
        result = self.api("plugins.core.triggers:trigger.add")(
            "test_say", r"^(?P<object>.*) says, \"(?P<message>.*)\"$"
        )
        if result.success:
            self.api("plugins.core.triggers:trigger.register")(
                result.trigger.trigger_id, self._trigger_say
            )

    def _trigger_say(self) -> None:
        """Handle the test trigger by echoing the parsed event."""
        if event_record := self.api("plugins.core.events:event.current.record.get")():
            print(f"_trigger_say - {event_record}")
        else:
            print("_trigger_say - No event record")

        if event_record["matches"]["message"] == "block":
            event_record["line"].send = False
        else:
            event_record["line"].line = (
                f"{event_record['matches']['object']} said something!!!!! "
                f"({event_record['matches']['message']})"
            )
```

`trigger.add` returns a `TriggerAddResult`; check its `.success`. The callback reads the named
groups from `event_record["matches"]`, gags the line with `event_record["line"].send = False`,
or rewrites it by assigning `event_record["line"].line`.

How it works:

- `TriggersPlugin._eventcb_check_trigger` registers to `ev_to_client_data_modify`, so it sees the
  lines `ProcessDataToClient` sends. It skips internal lines and matches `line.noansi`, the text
  without colour codes.
- A line a plugin or trigger sent to the MUD is recorded, and the MUD's exact echo of it is not matched against the regexes, once ([echoed commands](claude/triggers_system.md#echoed-commands)).
- Each trigger has its own event, named `event_<trigger_id>`, where the id is
  `t_<owner_id>_<name>` (`TriggerItem.event_name` and `TriggersPlugin.create_trigger_id` in
  `src/bastproxy/plugins/core/triggers/plugin/_triggers.py`). `TriggerItem.raisetrigger` adds
  `trigger_name` and `trigger_id` to the arguments before raising it.
- `trigger.register` registers a function to that event, which is why a trigger callback reads
  its data from `event.current.record.get` like any other event callback.

Details: [triggers system](claude/triggers_system.md), including the built-in triggers and the
common APIs.

## Reacting to GMCP

Register to `ev_libs.net.mud_gmcp_<package>`, the package lower-cased, to get one package without filtering the all-packages event. Parent prefixes are raised too, most specific first: `Char.Status` raises `..._char.status` then `..._char`, so a plugin registered on both is called twice.

```python
@RegisterToEvent(event_name="ev_libs.net.mud_gmcp_char.status")
def _eventcb_status(self):
    data = self.api("plugins.core.events:event.current.record.get")()["data"]
```

`libs.net.protocols:gmcp.value.get(path, default=None)` returns a copy of one cached value, such as `gmcp.value.get("Char.Status.state", 0)`. Event names are lower-cased, but value paths are case-sensitive. Subscribe to a package with `gmcp.modules.add`.

## Publishing values for conditions

A plugin can publish named values that a user's [action conditions](client/actions.md#published-values) read as `state:<name>`, with the framework store `libs.state` (ADR-0033):

```python
self.api("libs.state:state.value.set")("client.mapper.room.current", "32418")
self.api("libs.state:state.value.remove")("client.mapper.room.current")
```

- A name starts with your plugin id without the leading `plugins.`, then at least one more segment, each of letters, digits and underscores. `set` and `remove` act for the calling plugin only and return `False`, with a warning logged, for any other name.
- A value is a `str`, `bool`, `int`, finite `float` or a flat list of those. `None`, dicts and nested lists are refused; `remove` withdraws a value. `state.value.get(name, default=None)` returns a copy and `state.value.list()` returns `{name: (value, owner)}`.
- A change raises `ev_libs.state_changed_<top>` (the first name segment, lower-cased) with `name`, `old`, `new` and `owner`, when something is registered. Setting the same value raises nothing.
- Your values are removed when the plugin unloads, with `new` set to `None` in the event. Publish again as the plugin runs after a load or reload.

## Sending GMCP to the MUD

`libs.net.protocols:gmcp.send(package, data=None)` sends one GMCP message to the MUD. With no data
the bare package goes out, as Aardwolf expects; with data it is sent as compact JSON after the
package. It returns `True` when sent and `False` (with a logged warning, never an exception) when
there is no MUD link or GMCP is not enabled on it. Each send is recorded as a
`TelnetProtocolMessage` with `Direction.SENT`.

To try a send, or to see what the MUD has sent, load `plugins.debug.gmcp` and use
`#bp.debug.gmcp.send` and `#bp.debug.gmcp.cache` (see
[Inspecting GMCP](claude/data_flow.md#inspecting-gmcp)).

```python
@RegisterToEvent(event_name="ev_libs.net.mud_mudconnect")
def _eventcb_connect(self) -> None:
    self.api("libs.net.protocols:gmcp.send")("request char")
    self.api("libs.net.protocols:gmcp.send")("Char.Test", {"a": 1})
```

## Owning a telnet option

A plugin can own a telnet option the core does not handle, such as Aardwolf's option 102. The core
negotiates it and frames the data; the plugin decides what the bytes mean. Register it in the
`after_load` hook; the proxy unregisters it when the plugin unloads.

```python
@RegisterPluginHook("after_load")
def _phook_initialize(self) -> None:
    self.api("libs.net.protocols:telopt.register")(102)

@RegisterToEvent(event_name="ev_libs.net.mud_telopt_102_enabled")
def _eventcb_enabled(self) -> None:
    # Aardwolf: option 5 (channel tags) on
    self.api("libs.net.protocols:telopt.send")(102, bytes([5, 1]))

@RegisterToEvent(event_name="ev_libs.net.mud_telopt_102")
def _eventcb_data(self) -> None:
    data = self.api("plugins.core.events:event.current.record.get")()["data"]  # bytes
    if data == bytes([100, 3]):
        ...  # the character is active
```

- `telopt.register(option, owner_id=None, *, mud=True, client=True, forward=True)` returns `False`
  for a built-in option (GMCP, MSDP, NAWS, TTYPE and the others the core handles), another
  plugin's option or a number outside 0 to 254.
- Events: `ev_libs.net.mud_telopt_<n>` (`option`, `data` as raw `bytes`), `_enabled`, `_disabled`
  and `ev_libs.net.client_telopt_<n>` (`option`, `data`, `client_id`, `view_only`). `_enabled` is
  raised once per MUD connection, after the MUD writer is registered, so its handler can call
  `telopt.send` and the frame reaches the MUD.
- `telopt.send(option, payload)` sends to the MUD and `telopt.send.client(option, payload,
  client_id=None)` to logged-in clients that agreed. Both return `False` when nothing was sent, and log the reason at debug level.
- Clients are offered the option when they log in (and at once when you register while they are
  logged in). A client that has not logged in, or that asks for an option no plugin registered, is
  answered `WONT`, and its subnegotiations for the option are discarded.
- The MUD's subnegotiations are forwarded to clients that agreed. Turn that off with
  `telopt.forward.set(option, False)`. A client's subnegotiations are never sent to the MUD.
- A reload keeps the MUD option on: unloading sends no `DONT`, and registering again raises
  `_enabled` at once. A plugin that registers in its `after_load` hook does not have its
  `@RegisterToEvent` handlers attached yet, so it misses that raise: after registering, check
  `telopt.get(option)["mud_enabled"]` and run the enabled handling itself. A plugin that turned on
  MUD-side features turns them off itself when it unloads for good.
- `telopt.unregister(option)`, `telopt.unregister.for.owner(owner_id)` and `telopt.get(option)`
  complete the set.

Details: [data flow](claude/data_flow.md#custom-telnet-options-566-adr-0012) and
[ADR-0012](decisions/0012-plugins-own-telnet-options-the-core-does-not-handle-through-a-generic-hook.md).

## Running a line as the user would

To run a `#bp` command or send a MUD command, call `command.line.run`. The line goes through the
same path as typed input: the command separator splits it, and the MUD command queue and trigger
echo handling apply. A line run while an input line is being handled is sent in that
line's place, after the input's earlier lines and before its later ones.

```python
    def _on_connect(self) -> None:
        self.api("plugins.core.commands:command.line.run")("#bp.core.proxy.info")
        self.api("plugins.core.commands:command.line.run")("look")
```

- The line is owned by the calling plugin and runs for the client being handled, if any.
- It stays out of the command history. Pass `show_in_history=True` to record it.
- To send and then wait for the answer, see below.

Details: [command system](claude/command_system.md#command-execution).

## Queuing MUD commands

To send a MUD command one at a time and know when its output ends, register a type with
`plugins.core.mudcmds:type.add`, queue it with `command.queue`, and call `command.finish` when
your end trigger matches.

```python
    def _add_types(self) -> None:
        self.api("plugins.core.mudcmds:type.add")(
            "whois", "whois", r"^Name\s+:", afterf=self._whois_done, timeout=10
        )
```

The queue sends the next command only after the current one finishes. If the end is never seen,
the queue waits `command_timeout` seconds (a `plugins.core.mudcmds` setting, default 5; the real
wait is up to a second longer, since timers use whole-second slots), logs a warning naming the
command, its type and plugin, finishes it and sends the next one. `type.add` takes `timeout=<int
of at least 1>` to override the setting for one type. On a timeout `afterf` and
`cmd_<type>_completed` do not run, because the output was not read. The `cmd_<type>_timeout`
event is raised with `cmd` and `seconds`, so register to it to turn off trigger groups.

When the MUD disconnects, the queue and the current command are dropped and the timeout timer is
removed, so nothing of the old session is sent into the next one. The client is not told. The
current command's owner gets `cmd_<type>_timeout` with `cmd`, `seconds` 0 and `reason` set to
`"disconnect"`; `afterf` and `cmd_<type>_completed` do not run. Queue the command again after the
reconnect.

### Hiding a command's output

Set `hide_output=True` to keep a queued command's reply from the client. Only a command the queue
sends is hidden; a command the user types never is.

```python
        self.api("plugins.core.mudcmds:type.add")(
            "whois", "whois", r"^Name\s+:", hide_output=True, hide_end=r"^Clan\s+:", hide_max=100
        )
```

- `hide_start` is the regex for the reply's first line. It defaults to the type's regex. Lines
  before it, such as tells, are shown.
- `hide_end` is the regex for the last line, which is hidden too.
- Without `hide_end`, the window closes at the first prompt line after `command.finish`, and that
  prompt is hidden. A `command.finish` called while that prompt line is itself being processed
  (from a trigger or an all-lines callback) closes the window on that prompt. When no prompt has been seen on the link (nothing marks prompts), it closes
  at `command.finish`.
- Every prompt the MUD sends must be marked as a prompt (GA, EOR or a prompt-marking plugin). An
  unmarked prompt, such as a second prompt format like a battle prompt, does not close a finished
  window. The window then hides later lines until `hide_max`, and the cap warning says the command
  finished but no prompt closed the window.
- `hide_close_on_text` (a bool, default `False`) makes a finished window with no `hide_end` close at
  the first line with text instead of waiting for a prompt. Blank lines and the prompt line stay
  hidden, and the line with text is shown. Use it when your plugin calls `command.finish` on the
  last line of the reply, so whatever follows is not part of it. Do not use it when the command
  finishes early and relies on the prompt to close the window: the rest of the reply would be
  shown. It is ignored when `hide_end` is set.
- `hide_max` (an int of at least 1, default 500) caps the hidden lines. Past it the window closes,
  a warning names the type, and the line is shown.
- The window closes on a timeout, a disconnect, `type.remove`, plugin unload and `fixqueue`.
- Your triggers still match hidden lines, since only sending them to the client is stopped.
- An invalid value logs an error and the type is not added.

## Waiting for output

To send a command and then use the MUD's answer, ask the triggers plugin to wait for it. Event
callbacks are sync, so start the coroutine with `libs.asynch:task.add`.

```python
    def _start_score(self) -> None:
        self.api("libs.asynch:task.add")(self._read_score(), f"{self.plugin_id}:score")

    async def _read_score(self) -> None:
        result = await self.api("plugins.core.triggers:line.get.after.send")(
            "score", r"^Level: (?P<level>\d+)", timeout=5
        )
        if result is None:
            return  # timed out, or an error was logged
        level = result.matches["level"]
```

For several steps (send, match, then the prompt), open a waiter. It queues lines from the moment
it is added, so a line that arrives between steps is not lost:

```python
    async def _read_score_and_prompt(self) -> None:
        with self.api("plugins.core.triggers:waiter.add")() as waiter:
            result = await waiter.send_and_wait("score", r"^Level: (?P<level>\d+)", 5)
            prompt = await waiter.wait_for_prompt(5)
```

Notes:

- The APIs are `line.get.after.send`, `line.get.next`, `prompt.get.next` and `waiter.add`.
- The pattern uses `.match()`, so it must match from the start of the line. Start with `.*` to match anywhere.
- Waiters see the MUD's echo of a command you sent, so do not match the bare command text. They also work while the triggers `enabled` setting is off.
- A prompt wait needs the MUD to end its prompt with GA or EOR.
- A wait resolves to `None` on a timeout or an error (logged); it does not raise.

Details: [triggers system](claude/triggers_system.md#waiting-for-output).

## Serving web pages

To show output that is too long for the client, publish it as a page and reply with the link. The web server is off by default, so the API returns `""` when it is not enabled.

```python
    url = self.api("plugins.core.web:web.page.add")(self.plugin_id, "My report", lines)
    if not url:
        return CommandResult(True, ["the web server is not enabled (#bp.core.web.set enabled true)"])
    return CommandResult(True, [f"Report: {url}"])
```

`lines` holds `@@` colour codes; the page is HTML-escaped and colour-converted for you. The link is the credential and expires after an hour.

A `view` data provider can also add items to its window's menu in a web client with `ViewBuilder.menu_item` and `ViewBuilder.view(menu=...)`; `ViewBuilder.menu_item(label)` without a command makes a display-only item, `ViewBuilder.menu_item(label, items=[...])` makes a submenu (see [the cookbook](plugin-cookbook.md#i-want-to-group-menu-items-in-a-submenu)), `ViewBuilder.menu_item(label, command, args, prompt=[ViewBuilder.prompt_field(...)])` makes an item that asks for input first (see [the cookbook](plugin-cookbook.md#i-want-a-menu-item-that-asks-for-input-before-it-runs); `prompt_field(..., choices=[(value, label)], default_selected_tab=True)` offers a list and preselects the shown tab, and `choices=[(value, label, fill)]` with `default_from="<field name>"` starts a text field on the chosen choice's fill), and `ViewBuilder.view(badge="@RNOEXP")` shows a coloured badge in the title bar; see the [plugin cookbook](plugin-cookbook.md#i-want-to-show-a-view-in-a-web-client).

A plugin can show, hide or set an option on its own window in connected web clients with `self.api("plugins.core.web:web.window.action.send")(self.plugin_id, topic, "show")`, where `topic` is the provider topic that `web.provider.add` returned; a menu item can do the same on the client with `ViewBuilder.menu_item(label, window_action="hide")`. See [the cookbook](plugin-cookbook.md#i-want-to-show-hide-or-shade-my-plugins-window).

A plugin can add a tab to its own window in the web client with `plugins.web.plugins:tab.add`; the builder function returns view body nodes. See the [plugin cookbook](plugin-cookbook.md#i-want-to-add-a-tab-to-my-plugins-window) and [Plugin tabs](web/plugins.md#plugin-tabs).

Details: [web system](claude/web_system.md).
