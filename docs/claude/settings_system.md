---
title: Settings System
description: Per-plugin settings, persistence and change events
audience:
  - contributors
  - ai-agents
tags:
  - architecture
  - settings
---

# Settings System

## Overview

The settings system in bastproxy provides centralized configuration management for all plugins. It allows plugins to register settings with types, defaults, validation, and change notifications. Settings are persisted to disk and can be modified at runtime through commands or APIs.

The system is built on:
- **Plugin-level settings**: Each plugin has its own settings namespace
- **Type validation**: Settings have defined types that are validated on change
- **Persistence**: Settings are automatically saved to disk using PersistentDict
- **Change events**: Settings changes trigger events that plugins can listen to
- **User interface**: Commands for listing and modifying settings

## Key Components

### SettingsPlugin Class
**Location**: `src/bastproxy/plugins/core/settings/plugin/_settings.py`

The main plugin that manages all settings across the proxy:

```python
class SettingsPlugin(BasePlugin):
    def __init__(self):
        self.settings_map = {}        # Maps setting names to the plugin_ids that own them (lists)
        self.settings_info = {}       # Maps plugin_id -> settings metadata
        self.settings_values = {}     # Maps plugin_id -> PersistentDict
```

Features:
- **Centralized registry**: All settings from all plugins
- **Per-plugin names**: Several plugins may use the same setting name; values and info are stored per plugin
- **Automatic persistence**: Settings automatically save to disk
- **Event integration**: Raises events when settings change

### SettingInfo Class
**Location**: `src/bastproxy/plugins/core/settings/libs/_settinginfo.py`

Metadata for a single setting:

```python
class SettingInfo:
    def __init__(self, name, default, help, stype, **kwargs):
        self.name = name          # Setting name
        self.default = default    # Default value
        self.help = help          # Help text
        self.stype = stype        # Type (str, int, bool, color, etc.)
        self.nocolor = False      # Don't parse color codes when displaying
        self.readonly = False     # Can't be changed by user
        self.hidden = False       # Don't show in settings list
        self.secret = False       # Value masked as ******** on the proxy; never sent to the web client (#919)
        self.aftersetmessage = "" # Message to show after setting changed
        self.validator = None     # Optional callable(value) -> error message, or "" / None if valid
        self.choices = None       # Optional list of the only values the setting accepts (#1017)
```

When `choices` is given to `setting.add`, a value must equal one of them after it is converted to the setting's
type (an exact match: `"FAST"` is not `"fast"`). The check runs before the validator, in `setting.add` (for the
default and a stored value, with the usual fallback to the default) and in `setting.set`, with or without the
utils plugin loaded. A miss raises `SettingValidationError` with `the value must be one of: a, b, c`, which
does not repeat the value, so `#bp.<plugin>.set` and `web.plugins.set` show the same message. The web client is
sent the list as `choices` (`null` when there is none). No existing setting declares `choices`.

When `validator` is given to `setting.add`, `setting.set` calls it with the converted value before storing it. A
non-empty return value is raised as a `ValueError` carrying that message, the old value is kept, and
`setting.set.from.user` shows the message to the user. A setting without a validator behaves as before. The
`cmdprefix` setting of `plugins.core.commands` uses it to reject a prefix with a dot or a space, or of one
character or less.

A value is converted to the setting's type and validated once, when it is added (`setting.add`, for the
default and for any stored value) and when it is set (`setting.set`). `setting.get` returns the stored value
without converting it, and returns a shallow copy of a list or dict so a caller can change the result without
changing the stored value. A stored value that no longer converts or validates (for example from an older
settings file) is replaced by the default, with a warning in the log.

Validated settings: `listenport` (port 1 to 65535), `mudport` (0 for unset, or a port), `ipv4address` and
`ipv6address` (an IP literal of that version, or a hostname), `mudwindowsize` (`client`, `off` or `COLSxROWS`),
`linelen` (1 or more), `mudlinewait`, `spamcount`, `historysize`, `command_indent`, `raised_history_size` and
`tracking_max_changes` (0 or more), `retained_trees` (1 or more), and `publicipurl` (empty, or an http or https URL). The shared validators `int_range`,
`validate_port`, `validate_port_or_unset`, `validate_ipv4_host` and `validate_ipv6_host` live in
`bastproxy.libs.validators` and are re-exported from `bastproxy.plugins.core.settings`.

### Public IP lookup (#990)

`#bp.core.proxy.publicip` shows the public IP address of the proxy host, the one a MUD or a remote web client sees, and when it was looked up. The first run asks an outside service; the answer is cached in memory, so a later run shows the cached value with no network call. `#bp.core.proxy.publicip -r` (`--refresh`) asks again. The lookup runs in a worker thread and the result is sent to the client that ran the command when it arrives; it waits at most 5 seconds. A timeout, an HTTP status other than 200, an unreachable service or a reply that is not an IP address is reported as an error and the cached value stays as it was.

The proxy also starts one lookup in the background at every start (on `ev_bastproxy_proxy_ready`) when `publicipurl` is set; it never delays startup. A failure is logged once as a warning and kept as the reason.

`#bp.core.proxy.info` has a "Public IP" line, one of: the cached value and lookup time; `looking up…` (a lookup is running, or none has finished yet); `lookup failed: <reason> (#bp.core.proxy.publicip -r to retry)`; `disabled (publicipurl is empty)`. `info` never makes the lookup. Changing `publicipurl` to a new non-empty value clears the cached address and failure reason.

The service is the `publicipurl` setting of `plugins.core.proxy`, default `https://api.ipify.org` (a plain-text reply, no key). Another plain-text service works, for example `https://api64.ipify.org` for IPv6. An empty value turns lookups off. Only `http` and `https` URLs are accepted.

**Privacy:** a lookup contacts the chosen outside service, which learns the proxy's IP address (and sees the request). The service is contacted at every proxy start, and again when someone runs `#bp.core.proxy.publicip`. Set `publicipurl` empty to rule it out, or point it at a service you run.

### Setting Types

Supported setting types:
- **str**: String values
- **int**: Integer values
- **bool**: Boolean values. Accepts a bool, 0 or 1, and the words true/false, yes/no, on/off and 1/0
  (any case, surrounding spaces ignored). Anything else raises `ValueError`.
- **list**: A list or tuple (copied to a list). A str is rejected.
- **color**: Color codes (e.g., "@R", "@G")
- **miltime**: A time of exactly four ASCII digits, HHMM from 0000 to 2359 (`0830`). Anything else raises `ValueError`.
- **timelength**: Time duration values. An integer is seconds; otherwise parts such as `1d:2h:30m:40s`,
  in that unit order, any part optional, decimals allowed (`1.5h`). A negative or invalid value raises `ValueError`.
- Any other callable is used as the converter (`vtype(value)`).
- A type that is neither known nor callable raises `ValueError("unknown setting type ...")`.
- An int setting rejects a bool and a non-integer str; a str is stripped before it is parsed.

## How It Works

### 1. Registering Settings

Plugins register settings during initialization:

```python
class MyPlugin(BasePlugin):
    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self):
        # Register a setting
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,           # Plugin ID
            "my_setting",             # Setting name
            "default_value",          # Default value
            str,                      # Type
            "Help text for setting",  # Help text
            readonly=False,           # Optional: make readonly
            hidden=False,            # Optional: hide from users
            secret=False,            # Optional: mask the value, never give it to the web client
        choices=None             # Optional: list of the only values the setting accepts
        )
```

Example with `choices`, from the cookbook plugin's `style` setting:

```python
self.api("plugins.core.settings:setting.add")(
    self.plugin_id,
    "style",
    "plain",
    str,
    "how the greet command shows its greeting",
    choices=["plain", "fancy", "loud"],
)
```

`#bp.test.cookbook.set style fancy` is accepted; `#bp.test.cookbook.set style shouty` is refused and the value stays as it was.

### 2. Getting Setting Values

Retrieve settings anywhere in the code:

```python
# Get a setting value (no conversion happens here; lists and dicts come back as copies)
value = self.api("plugins.core.settings:setting.get")(plugin_id, "setting_name")

# Example
max_retries = self.api("plugins.core.settings:setting.get")(
    "plugins.core.proxy",
    "max_retries"
)
```

### 3. Changing Settings

Change settings programmatically or via commands:

```python
# Change a setting
success = self.api("plugins.core.settings:setting.set")(
    plugin_id,
    "setting_name",
    new_value
)

# Reset one setting to its default value
# (the word "default" is an ordinary value for setting.set)
self.api("plugins.core.settings:setting.reset")(
    plugin_id,
    "setting_name"
)
```

### 4. Listening to Changes

Plugins can react to setting changes:

```python
@RegisterToEvent(event_name="ev_{plugin_id}_var_mysetting_modified")
def _eventcb_setting_changed(self):
    event_record = self.api("plugins.core.events:event.current.record.get")()
    var_name = event_record["var"]
    new_value = event_record["newvalue"]
    old_value = event_record["oldvalue"]

    # React to the change
    self.configure_with_new_value(new_value)
```

### 5. Persistence

Settings are automatically persisted:
- Stored in `data/plugins/<plugin_id>/settingvalues.txt`
- Format: JSON by default
- Automatically saved when changed
- Loaded on plugin startup
- A file that cannot be parsed (corrupt or empty) is logged at ERROR and renamed to
  `settingvalues.txt.corrupt-<YYYYmmdd-HHMMSS>` (a counter is added if that name exists). The
  settings start from their defaults and the next save writes a fresh file; loading never raises.
- Each save writes a temporary file, `fsync`s it, then renames it over the real file, so a crash
  leaves either the old or the new file.
- `setting.set` refuses a value that cannot be written as JSON (for example a `set`): it raises
  `SettingValidationError`, the old value is kept and the file is unchanged.

## Setting Events

### Per-Setting Events

Each non-hidden setting gets its own event:
- **Event name**: `ev_{plugin_id}_var_{setting_name}_modified`, with the dotted plugin id (for example `ev_plugins.core.triggers_var_enabled_modified`). In `RegisterToEvent`, write `{plugin_id}` and the decorator fills it from the plugin instance.
- **When raised**: When the value of a loaded plugin's setting changes. It is not raised for hidden settings, during startup, or while the plugin is not loaded. Changes made while a plugin is loading are covered by the single `setting.event.raise.all` on `ev_plugin_loaded`.
- **Event args**:
  - `var`: Setting name
  - `newvalue`: New value
  - `oldvalue`: Old value
- **Secret settings (#1146)**: for a setting added with `secret=True`, `newvalue` and `oldvalue` hold the mask `********`, so the value never reaches the event's record or log line. An empty value stays `""` and the `__init__` old value of `setting.event.raise.all` stays `__init__`. The event is still raised when the value changed, even if both masks are equal. Read the real value with `self.api("plugins.core.settings:setting.get")(plugin_id, setting)`.

### Changed By A Client (#934)

`setting.set.from.user` raises `ev_plugins.core.settings_setting_changed_by_user` after a change or reset that really changed the value. It is not raised for a refused value, a no-op or a plugin's own `setting.set`.

- **Arguments**: `plugin`, `setting`, `old` and `new` (the values as shown to a client) and `client_uuid` (the client running the command, or `None`)
- The proxy plugin listens to it to tell the other logged-in clients (see the `clientnotices` setting). Proxy, view and MUD passwords are SSC values, not settings, so they never reach this event.

### Plugin Lifecycle Events

Settings system listens to:
- `ev_plugin_loaded`: Initialize settings for new plugin
- `ev_plugin_unloaded`: Save and remove settings for unloaded plugin
- `ev_plugin_save`: Save plugin settings
- `ev_plugin_reset`: Reset plugin settings to defaults

## Important Files

### Core Settings System
- `src/bastproxy/plugins/core/settings/plugin/_settings.py` - Main settings plugin
- `src/bastproxy/plugins/core/settings/libs/_settinginfo.py` - SettingInfo class
- `src/bastproxy/plugins/core/settings/__init__.py` - Plugin metadata
- `src/bastproxy/plugins/_baseplugin/libs/_settings.py` - BasePlugin "set" command

### Integration
- Uses `PersistentDict` for storage (libs/persistentdict.py)
- Integrates with command system for user interface
- Works with events system for change notifications

## Common APIs

### Settings Management
- `plugins.core.settings:setting.add` - Register a new setting (keywords include `validator`, `choices` and `secret`)
- `plugins.core.settings:setting.get` - Get a setting value
- `plugins.core.settings:setting.set` - Change a setting value
- `plugins.core.settings:setting.set.from.user` - Validate user input (a missing value, unknown, hidden or readonly setting; a name used by several plugins needs `plugin_id`) and change a setting, or reset it with `reset=True`, returning `(success, message lines)`; an empty string is a value, and a value together with `reset=True` is refused; shared by `pset` and the per-plugin `set`
- `plugins.core.settings:setting.reset(plugin_id, setting=None)` - Reset one setting, or all settings of the plugin when `setting` is None, to defaults. Reset-all leaves hidden settings such as `_version` unchanged and raises `ev_<plugin>_var_<setting>_modified` for each visible setting whose value changed
- `plugins.core.settings:setting.info.get` - Get metadata for a setting
- `plugins.core.settings:setting.list` - Get all settings for a plugin
- `plugins.core.settings:setting.format` - Format a setting for display
- `plugins.core.settings:setting.list.formatted` - Get all settings formatted
- `plugins.core.settings:setting.is.hidden` - Check if setting is hidden
- `plugins.core.settings:setting.save.for.plugin` - Save settings for a plugin
- `plugins.core.settings:setting.remove.for.plugin` - Remove plugin settings
- `plugins.core.settings:setting.initialize.for.plugin` - Initialize plugin settings
- `plugins.core.settings:setting.event.raise.all` - Raise events for all settings

## Commands

`set` and `pset` declare `secret_args` with `plugins.core.settings:setting.secret.offset.get`, so a value typed for a secret setting is masked in the data log. The value is masked when any plugin has a secret setting of that name or no plugin has a setting of that name (#1115).

### List Settings
```
#bp.settings.list [search] [-p plugin]
```
Lists all settings, optionally filtered:
- `search`: Only show settings containing this string
- `-p plugin`: Only show settings for specified plugin

### Change Setting
```
#bp.settings.pset <name> [<value> | --default] [-p plugin]
```
Change a setting value:
- `name`: Setting name
- `value`: New value; `""` stores an empty string unless the setting's validator refuses it
- `--default`: Reset the setting to its default value (not with a value)
- `-p plugin`: Plugin ID (optional when only one plugin has the setting; required, or the command changes nothing and lists the owners, when several do)

### Per-Plugin Set Command
Each plugin also gets a `set` command:
```
#bp.<plugin>.set <name> [<value> | --default]
```
List or set settings for that specific plugin. `set` and `pset` share the
`plugins.core.settings:setting.set.from.user` API; `set` passes its own plugin id.

## Common Patterns

### Registering Settings

```python
class MyPlugin(BasePlugin):
    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self):
        # Simple string setting
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "server_url",
            "http://localhost",
            str,
            "The server URL to connect to"
        )

        # Integer setting
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "max_retries",
            3,
            int,
            "Maximum number of connection retries"
        )

        # Boolean setting
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "enable_logging",
            True,
            bool,
            "Enable detailed logging"
        )

        # Color setting
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "highlight_color",
            "@R",
            "color",
            "Color for highlighting important messages"
        )

        # Hidden setting (for internal use)
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "internal_state",
            "",
            str,
            "Internal state variable",
            hidden=True
        )

        # Readonly setting
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "version",
            "1.0.0",
            str,
            "Plugin version",
            readonly=True
        )
```

### Using Settings

```python
class MyPlugin(BasePlugin):
    def connect_to_server(self):
        # Get settings
        server_url = self.api("plugins.core.settings:setting.get")(
            self.plugin_id,
            "server_url"
        )
        max_retries = self.api("plugins.core.settings:setting.get")(
            self.plugin_id,
            "max_retries"
        )

        # Use settings
        for attempt in range(max_retries):
            if self.try_connect(server_url):
                return True
        return False
```

### Reacting to Changes

```python
class MyPlugin(BasePlugin):
    @RegisterToEvent(event_name="ev_{plugin_id}_var_server_url_modified")
    def _eventcb_server_url_changed(self):
        event_record = self.api("plugins.core.events:event.current.record.get")()
        new_url = event_record["newvalue"]
        old_url = event_record["oldvalue"]

        get_logger(self.plugin_id).info("Server URL changed from %s to %s", old_url, new_url)

        # Reconnect with new URL
        self.reconnect()

    @RegisterToEvent(event_name="ev_{plugin_id}_var_enable_logging_modified")
    def _eventcb_logging_changed(self):
        event_record = self.api("plugins.core.events:event.current.record.get")()
        enabled = event_record["newvalue"]

        if enabled:
            self.setup_detailed_logging()
        else:
            self.disable_detailed_logging()
```

### Validating Custom Types

```python
# Settings system uses plugins.core.utils:value.verify to convert on add and set
# Custom types can be added by extending that plugin

# Example: Using timelength type
self.api("plugins.core.settings:setting.add")(
    self.plugin_id,
    "timeout",
    "30s",
    "timelength",
    "Connection timeout"
)

# The value is converted once, when the setting is added or set, so get returns it as is
timeout_seconds = self.api("plugins.core.settings:setting.get")(
    self.plugin_id,
    "timeout"
)  # Returns integer seconds
```

## Integration Points

### Command System
- Settings provides commands for listing and modifying settings
- Each plugin gets a `set` command automatically
- Settings can be changed via commands with validation

### Event System
- Each setting change raises an event
- Plugins can register callbacks for setting changes
- Settings system listens to plugin lifecycle events

### Plugin System
- Settings are registered during plugin initialization
- Settings are saved when plugins are unloaded
- Settings persist across plugin reloads
- BasePlugin includes settings-related hooks

### PersistentDict
- Settings values stored in PersistentDict per plugin
- JSON only (pickle and the `mode` and `tformat` arguments were removed); the file is written with permissions 0600
- Atomic writes for data safety: temporary file, fsync, then rename. The temporary file is created with mode 0600 (`O_EXCL`; a leftover from a crash is removed first), so it is never wider than 0600 before the rename. A file that exists with a wider mode becomes 0600 on the next save
- New directories the proxy creates under the data directory (`data`, `data/plugins`, each plugin's data directory, database directories and their `archive`) are mode 0700; existing directories are not changed. New SQLite databases and their backup zips are created with mode 0600 (`-wal` and `-shm` follow the database). Helpers: `src/bastproxy/libs/ownerfiles.py`
- `sync()` skips the write, with no file I/O, when nothing changed since the last write or load: a dirty flag set by every mutating method, plus a comparison of the serialized text so values mutated in place (a nested list appended to) are still saved
- Keys are kept as given: `"007"`, `"+5"` and `"1_0"` stay text (#1130). Pass `int_keys=True` to the constructor to turn every key `int()` accepts into an integer (`"007"` becomes `7`, `True` becomes `1`), on load (nested dicts too) and on every set; `None` and other keys are kept as is
- Tuples are refused with a `TypeError` at any depth, because JSON would store them as lists; use lists
- A file that cannot be loaded is moved aside to `<name>.corrupt-<timestamp>` and the dictionary starts empty

## Best Practices

### Setting Design
1. **Clear Names**: Use descriptive setting names (e.g., `server_url` not `srv`)
2. **Good Defaults**: Provide sensible default values
3. **Helpful Text**: Write clear help text explaining what the setting does
4. **Right Type**: Use appropriate types (int for numbers, bool for flags, etc.)
5. **Hidden Internals**: Mark internal settings as hidden

### Performance
1. **Cache Values**: Cache frequently-used setting values instead of calling API repeatedly
2. **Batch Changes**: Change multiple settings before triggering expensive operations
3. **Avoid Loops**: Don't call get() inside tight loops

### Change Handling
1. **React Appropriately**: Only register change events if you need to react
2. **Validate Changes**: Settings system validates types, but you may need domain validation
3. **Handle Errors**: Be prepared for invalid values (even with validation)
4. **Update State**: Update internal state when settings change

### Documentation
1. **Document Settings**: List all settings in plugin documentation
2. **Explain Effects**: Document what happens when settings change
3. **Show Examples**: Provide example values for complex settings
4. **Version Changes**: Note when settings are added/changed/removed

## Unique Patterns

### Aftersetmessage

Display additional information after a setting is changed:

```python
self.api("plugins.core.settings:setting.add")(
    self.plugin_id,
    "log_level",
    "INFO",
    str,
    "Logging level (DEBUG, INFO, WARNING, ERROR)",
    aftersetmessage="Restart required for logging changes to take full effect"
)
```

### Settings Map

The settings map is a name index, not a conflict check:
- Maps setting names (without plugin prefix) to the list of plugin IDs that own them, in add order
- Several plugins may use the same name; hidden settings are not indexed
- `setting.remove.for.plugin` removes only that plugin and drops a name with no owners left
- Used by `pset` to find the owner when `-p` is not given

### Auto-initialization

Settings are automatically initialized when plugins load:
- Event `ev_plugin_loaded` triggers initialization
- All settings get their events created
- Previous values are loaded from disk

### Default Reset

Use `--default` to reset a setting to its default value:
```
#bp.settings.pset my_setting --default
```
The word `default` is an ordinary value and is stored as itself. From code, call
`setting.reset(plugin_id, setting)`.

## Examples

### Complete Plugin with Settings

```python
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook
from bastproxy.libs.logger import get_logger
from bastproxy.plugins.core.events import RegisterToEvent

class Plugin(BasePlugin):
    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self):
        # Register settings
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "api_key",
            "",
            str,
            "API key for external service"
        )

        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "poll_interval",
            60,
            int,
            "Seconds between polling the service"
        )

        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "enabled",
            True,
            bool,
            "Enable/disable the service"
        )

        # Initialize internal state
        self.service = None

    @RegisterPluginHook("after_load")
    def _phook_initialize(self):
        # Get settings and initialize
        if self.api("plugins.core.settings:setting.get")(self.plugin_id, "enabled"):
            self.start_service()

    def start_service(self):
        api_key = self.api("plugins.core.settings:setting.get")(
            self.plugin_id,
            "api_key"
        )
        poll_interval = self.api("plugins.core.settings:setting.get")(
            self.plugin_id,
            "poll_interval"
        )

        if not api_key:
            get_logger(self.plugin_id).warning("API key not set, service disabled")
            return

        self.service = ExternalService(api_key, poll_interval)
        self.service.start()

    @RegisterToEvent(event_name="ev_{plugin_id}_var_enabled_modified")
    def _eventcb_enabled_changed(self):
        event_record = self.api("plugins.core.events:event.current.record.get")()
        if event_record["newvalue"]:
            self.start_service()
        else:
            if self.service:
                self.service.stop()
                self.service = None

    @RegisterToEvent(event_name="ev_{plugin_id}_var_poll_interval_modified")
    def _eventcb_interval_changed(self):
        if self.service:
            event_record = self.api("plugins.core.events:event.current.record.get")()
            self.service.set_poll_interval(event_record["newvalue"])
```

## Common Issues

### Setting Not Found

If settings aren't registered properly:
- Check that `settings:setting.add` is called during `__init__` hook
- Verify plugin_id is correct
- Ensure settings system plugin is loaded

### Changes Not Persisting

If changes don't persist:
- Settings are automatically saved on change
- Check file permissions on data directory
- Verify PersistentDict is working

### Event Not Firing

If change events don't fire:
- Hidden settings don't fire events
- Events only fire when value actually changes
- Check event name matches pattern: `ev_{plugin_id}_var_{setting_name}_modified`

### Type Validation Failing

If type validation fails:
- Ensure `plugins.core.utils` plugin is loaded
- Check that type name is correct
- Verify value can be converted to the specified type
