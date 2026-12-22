---
title: Plugin Cookbook
description: Short working examples for the things a plugin author wants to do, each linked to the developer guide and the architecture page that hold the detail
audience:
  - contributors
tags:
  - plugins
  - guide
  - examples
---

# Plugin Cookbook

Each section below starts from something you want to do and gives a short example. The
[Plugin Developer Guide](plugin-developer-guide.md) explains the parts; the pages under
`docs/claude/` describe each system. Every example here is real code from the test plugin
`plugins.test.cookbook` (`src/bastproxy/plugins/test/cookbook/plugin/_cookbook.py`), where
`tests/plugins/test/test_cookbook.py` runs it, and `tests/test_plugin_cookbook.py` fails when a
block on this page differs from that source. A plugin never imports another plugin: it reaches
another plugin through `self.api(...)`.

The examples are methods of a plugin class (see
[Writing a plugin](plugin-developer-guide.md#writing-a-plugin) for the layout). Imports are shown
above an example when it needs them.

## I want to react to a line the MUD sends

Add a trigger in the `after_load` hook and register a function to it. The function reads the regex's named groups from the event record. `trigger.add` returns a result you check with `.success`.

```python
from bastproxy.plugins._baseplugin import RegisterPluginHook

    @RegisterPluginHook("after_load")
    def _phook_cookbook_add_trigger(self) -> None:
        """Add a trigger for lines like: Bob says, "hello"."""
        result = self.api("plugins.core.triggers:trigger.add")(
            "cookbook_say", r"^(?P<who>\w+) says, \"(?P<what>.*)\"$"
        )
        if result.success:
            self.api("plugins.core.triggers:trigger.register")(
                result.trigger.trigger_id, self._trigger_say
            )

    def _trigger_say(self) -> None:
        """Remember who said what."""
        record = self.api("plugins.core.events:event.current.record.get")()
        self.last_said = (record["matches"]["who"], record["matches"]["what"])
```

Details: [Triggers](plugin-developer-guide.md#triggers) and the [triggers system](claude/triggers_system.md).

## I want to read a GMCP value

`gmcp.value.get(path, default)` returns a copy of one cached GMCP value. Paths are case-sensitive, so use the case the MUD sends.

```python
    def _read_hp(self) -> int:
        """Return the cached hit points, or 0 when the MUD has not sent them."""
        return int(self.api("libs.net.protocols:gmcp.value.get")("Char.Vitals.hp", 0))
```

Details: [Reacting to GMCP](plugin-developer-guide.md#reacting-to-gmcp) and the [data flow](claude/data_flow.md#inspecting-gmcp).

## I want to react when the MUD sends GMCP

Register to `ev_libs.net.mud_gmcp_<package>` with the package lower-cased. The record's `data` is what the MUD sent.

```python
from bastproxy.plugins.core.events import RegisterToEvent

    @RegisterToEvent(event_name="ev_libs.net.mud_gmcp_char.vitals")
    def _eventcb_vitals(self) -> None:
        """Keep the latest Char.Vitals data."""
        record = self.api("plugins.core.events:event.current.record.get")()
        self.last_vitals = record["data"]
```

Details: [Reacting to GMCP](plugin-developer-guide.md#reacting-to-gmcp) and the [event system](claude/event_system.md).

## I want to do something every so often

`timer.add(name, function, seconds)` calls the function every `seconds`. The interval is at least 1 second; pass `onetime=True` to fire once. A timer is removed when its plugin unloads.

```python
    def _start_timer(self) -> None:
        """Call _on_timer every 60 seconds."""
        self.api("plugins.core.timers:timer.add")("cookbook_tick", self._on_timer, 60)

    def _on_timer(self) -> None:
        """Runs each time the timer fires."""
        self.notes["ticks"] = self.notes.get("ticks", 0) + 1
```

Details: the [timers system](claude/timers_system.md#common-apis).

## I want to call another plugin

Go through the API, never an import. `api.exists` tells you whether the other plugin is loaded. `command.run(plugin_id, command_name, argument_string)` runs one of its commands and returns `(success, output)`; `success` is `None` when the command is not found.

```python
    def _ask_proxy(self) -> list[str]:
        """Run the proxy info command and return its output."""
        if not self.api("libs.api:api.exists")("plugins.core.commands:command.run"):
            return []
        success, output = self.api("plugins.core.commands:command.run")(
            "plugins.core.proxy", "info"
        )
        return output if success else []
```

Details: [Hooks and events](plugin-developer-guide.md#hooks-and-events) and the [API system](claude/api_system.md#code-examples).

## I want to send something to the MUD

Build a `NetworkData` and call a `SendDataDirectlyToMud` with it. It skips the modify event, so other plugins do not see it first.

```python
from bastproxy.libs.records import NetworkData, SendDataDirectlyToMud

    def _send_to_mud(self) -> None:
        """Send one line to the MUD, as the proxy and not as a client."""
        SendDataDirectlyToMud(NetworkData(["look"], owner_id=f"{self.plugin_id}:_send_to_mud"))()
```

Details: [To the MUD](plugin-developer-guide.md#to-the-mud) and the [data flow](claude/data_flow.md#processing-records).

## I want to send something to the client

The same shape with `SendDataDirectlyToClient`. With no `clients=` the line goes to every logged-in client. A command does not need this: it returns a `CommandResult`.

```python
from bastproxy.libs.records import NetworkData, SendDataDirectlyToClient

    def _send_to_client(self) -> None:
        """Show one line to every logged in client."""
        SendDataDirectlyToClient(
            NetworkData(["Hello from the cookbook"], owner_id=f"{self.plugin_id}:_send_to_client")
        )()
```

Details: [To the client](plugin-developer-guide.md#to-the-client) and the [data flow](claude/data_flow.md#processing-records).

### I want to make output a web client can click

`link_line` builds a line with text that runs a command when a web client user or an MXP client user clicks it. Every other client gets the text alone. Run it as `#bp.test.cookbook.links`.

```python
from bastproxy.libs.outputlink import OutputLink, link_line

    @AddParser(description="show a line a web or MXP client can click")
    def _command_links(self) -> CommandResult:
        """Show a line with a link that runs the greet command."""
        return CommandResult(
            True,
            [link_line("Click to greet ", OutputLink("@GAnn@w", "test.cookbook.greet", ["Ann"]))],
        )
```

An f-string, `join` or slice of the line gives plain text and drops its links. Details: [Linking text to a command](plugin-developer-guide.md#linking-text-to-a-command) and the [web system](claude/web_system.md#output-links-960).

## I want to create an event and raise it

`event.add` describes the event, `event.raise` raises it with `event_args` as the data.

```python
    def _raise_greeted(self) -> None:
        """Create the greeted event and raise it."""
        self.api("plugins.core.events:event.add")(
            f"ev_{self.plugin_id}_greeted",
            self.plugin_id,
            description=["somebody was greeted"],
            arg_descriptions={"who": "the name that was greeted"},
        )
        self.api("plugins.core.events:event.raise")(
            f"ev_{self.plugin_id}_greeted", event_args={"who": "world"}
        )
```

Details: [Events](plugin-developer-guide.md#events) and the [event system](claude/event_system.md).

## I want to react to an event

Decorate a `_eventcb_` method with `RegisterToEvent`. `{plugin_id}` in the event name is filled from the plugin. The callback reads the record with `event.current.record.get`.

```python
from bastproxy.plugins.core.events import RegisterToEvent

    @RegisterToEvent(event_name="ev_{plugin_id}_greeted")
    def _eventcb_greeted(self) -> None:
        """Remember who was greeted."""
        record = self.api("plugins.core.events:event.current.record.get")()
        self.last_greeted = record["who"]
```

Details: [Events](plugin-developer-guide.md#events) and the [event system](claude/event_system.md).

## I want to add a command

A `_command_*` method that returns a `CommandResult`. Run it as `#bp.test.cookbook.greet Ann`. The command also counts a visit (see "I want to keep data between restarts"), then tells web clients, so the status view and an open Visits tab show the new count.

```python
from bastproxy.plugins.core.commands import AddArgument, AddParser, CommandResult

    @AddParser(description="greet somebody")
    @AddArgument("name", help="who to greet", default="world", nargs="?")
    def _command_greet(self) -> CommandResult:
        """Greet somebody."""
        args = self.api("plugins.core.commands:command.current.args.get")()
        text = f"Hello, {args['name']}!"
        style = self.api("plugins.core.settings:setting.get")(self.plugin_id, "style")
        if style == "fancy":
            text = f"*** {text} ***"
        elif style == "loud":
            text = text.upper()
        self._count_visit()
        # the status view shows the count, so tell the web clients it changed
        if self.api("libs.api:api.exists")("plugins.core.web:web.provider.changed.raise"):
            self.api("plugins.core.web:web.provider.changed.raise")(self.plugin_id, "status")
        # adding the tab again makes open Plugin windows ask for its body again
        self._add_tab()
        return CommandResult(True, [text])
```

Details: [Commands](plugin-developer-guide.md#commands) and the [command system](claude/command_system.md#command-decorators).

## I want to add a setting and react when it changes

Add the setting in `after_load`. Pass `choices=` to accept only some values: the `style` setting below takes `plain`, `fancy` or `loud`, and the greet command shows its greeting in that style. When it changes, the settings plugin raises `ev_<plugin_id>_var_<name>_modified` with `newvalue` and `oldvalue` in the record.

```python
from bastproxy.plugins._baseplugin import RegisterPluginHook
from bastproxy.plugins.core.events import RegisterToEvent

    @RegisterPluginHook("after_load")
    def _phook_cookbook_add_setting(self) -> None:
        """Add the greeting setting."""
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id, "greeting", "Hello", str, "the word that starts a greeting"
        )

    @RegisterPluginHook("after_load")
    def _phook_cookbook_add_style_setting(self) -> None:
        """Add the style setting, which accepts only the values in choices."""
        self.api("plugins.core.settings:setting.add")(
            self.plugin_id,
            "style",
            "plain",
            str,
            "how the greet command shows its greeting",
            choices=["plain", "fancy", "loud"],
        )

    @RegisterToEvent(event_name="ev_{plugin_id}_var_greeting_modified")
    def _eventcb_greeting_modified(self) -> None:
        """Remember the new value of the setting."""
        record = self.api("plugins.core.events:event.current.record.get")()
        self.last_greeted = record["newvalue"]
        # the status view shows the setting, so tell the web clients it changed
        self.api("plugins.core.web:web.provider.changed.raise")(self.plugin_id, "status")
```

Details: [Events](plugin-developer-guide.md#events) and the [settings system](claude/settings_system.md#setting-events).

## I want to keep data between restarts

A `PersistentDict` is a dict kept in a JSON file in the plugin's data directory. Make it in the `__init__` hook; `sync()` writes it to disk, and the `save` hook is a good place to call it too.

Keys are kept as you give them: `"007"` and `"+5"` stay text. Before #1130 a key that `int()` accepts became an integer; a plugin that wants that passes `int_keys=True`.

```python
from bastproxy.libs.persistentdict import PersistentDict

    @RegisterPluginHook("__init__")
    def _phook_cookbook_init(self) -> None:
        """Set the attributes the examples fill in."""
        self.notes = PersistentDict(self.plugin_id, self.plugin_info.data_directory / "notes.txt")
```

```python
    def _count_visit(self) -> int:
        """Count a visit and save the count to disk."""
        self.notes["visits"] = self.notes.get("visits", 0) + 1
        self.notes.sync()
        return int(self.notes["visits"])
```

Details: [Writing a plugin](plugin-developer-guide.md#writing-a-plugin) and the [record system](claude/record_system.md).

## I want to hide the output of a command I send

Register a command type with `hide_output=True`, queue it, and finish it when the last line of the reply arrives. `hide_end` closes the hiding window on that line. Only a command the queue sends is hidden; a command the user types never is.

When the reply has no fixed last line but your plugin calls `command.finish` on its last line, pass `hide_close_on_text=True` instead of `hide_end`: after the finish, blank lines and the prompt stay hidden and the first line with text closes the window and is shown.

```python
    def _add_hidden_command(self) -> None:
        """Add a command type whose reply is hidden, and a trigger that ends it."""
        self.api("plugins.core.mudcmds:type.add")(
            "cookbook_who",
            "who",
            r"^Players online",
            hide_output=True,
            hide_end=r"^\d+ players? online",
            timeout=10,
        )
        result = self.api("plugins.core.triggers:trigger.add")(
            "cookbook_who_end", r"^\d+ players? online"
        )
        if result.success:
            self.api("plugins.core.triggers:trigger.register")(
                result.trigger.trigger_id, self._who_done
            )

    def _who_done(self) -> None:
        """The last line of the reply was seen, so let the queue go on."""
        self.api("plugins.core.mudcmds:command.finish")("cookbook_who")

    def _run_hidden_command(self) -> None:
        """Queue the command; the client never sees its reply."""
        self.api("plugins.core.mudcmds:command.queue")("cookbook_who")
```

Details: [Hiding a command's output](plugin-developer-guide.md#hiding-a-commands-output) and the [command system](claude/command_system.md).

## I want to show a view in a web client

Register a `view` data provider. `ViewBuilder` makes the view with `@` colour codes converted to spans, and core checks it each time it is served.

```python
from bastproxy.libs.webview import ViewBuilder

    @RegisterPluginHook("after_load", priority=60)
    def _phook_cookbook_add_view(self) -> None:
        """Publish the view as a data provider."""
        self.api("plugins.core.web:web.provider.add")(
            self.plugin_id, "status", self._view_snapshot, kind="view", title="Cookbook status"
        )

    def _view_snapshot(self) -> dict[str, Any]:
        """Build the view each time it is asked for; a menu click runs the command like a link."""
        builder = ViewBuilder(self.api("plugins.core.colors:colorcode.to.spans"))
        greeting = self.api("plugins.core.settings:setting.get")(self.plugin_id, "greeting")
        visits = int(self.notes.get("visits", 0))
        menu = [
            builder.menu_item("Greet", "test.cookbook.greet", ["Ann"]),
            builder.menu_item("Plain greeting", "test.cookbook.greet", checked=greeting == "Hello"),
            builder.menu_item(f"Greeting is {greeting}", checked=greeting == "Hello"),
        ]
        return builder.view(
            builder.text(f"@GHello@w from the cookbook: greeting {greeting}, {visits} visits"),
            title="Cookbook",
            menu=menu,
            badge=None if greeting == "Hello" else "@RCUSTOM",
        )
```

The body shows the `greeting` setting and the visit count. The snapshot only reads the count; `_count_visit` is what increases it.

To add items to the window's menu, pass `menu=` to `builder.view`, as the snippet above does. A click runs `command` and `args` as a socket call, as a link does, and `checked` shows an item as a toggle. An item without a `command` is display-only: it shows its label and mark, and a click runs nothing (`args` needs a `command`). The menu travels with the view, so a new view changes the items and their `checked` state. To make the checkmark follow the setting, the handler of the `greeting` setting's event (see "I want to add a setting and react when it changes") raises `web.provider.changed.raise` for the `status` provider, and web clients ask for the view again.

To show a short coloured indicator in the title bar, pass `badge=` text with `@` codes, as the snippet does (`"@RCUSTOM"` while the greeting is not the default). Only colour and bold are kept, and `None` or an empty string sends no badge, so a client removes one it showed earlier.

Details: [Serving web pages](plugin-developer-guide.md#serving-web-pages) and the [web system](claude/web_system.md#views).

### I want a view whose header keeps the same height

Pass `header_rows=` to `builder.view` with a `header`. A client then draws the header as a band exactly that many text rows tall: it shows the band when the header text is empty, wraps the text inside it, and cuts text beyond the last row. Use it when the header text changes (a room name, say) and the window must not grow, shrink or gain a scroll bar. It needs a `header`, which may be an empty list. The field is optional, and a client that does not know it draws the header as before. Run `#bp.test.cookbook.header empty`, `short` or `long` to change the text of this example; the window menu offers the same three choices in a submenu (see below).

```python
    @RegisterPluginHook("after_load", priority=60)
    def _phook_cookbook_add_header_view(self) -> None:
        """Publish the view with a two row header."""
        self.api("plugins.core.web:web.provider.add")(
            self.plugin_id, "header", self._header_snapshot, kind="view", title="Cookbook header"
        )

    @AddParser(description="change the text in the header of the cookbook header view")
    @AddArgument(
        "size", help="how much text", default="short", nargs="?", choices=["empty", "short", "long"]
    )
    def _command_header(self) -> CommandResult:
        """Change the header text and tell web clients."""
        args = self.api("plugins.core.commands:command.current.args.get")()
        self.header_size = args["size"]
        self.api("plugins.core.web:web.provider.changed.raise")(self.plugin_id, "header")
        return CommandResult(True, [f"The header text is now {self.header_size}"])

    def _header_snapshot(self) -> dict[str, Any]:
        """Build the view; its header is two rows tall, whatever the text.

        The window menu holds one submenu that picks the header text.
        """
        builder = ViewBuilder(self.api("plugins.core.colors:colorcode.to.spans"))
        texts = {
            "empty": [],
            "short": ["Room"],
            "long": ["A very long room name, " * 6],
        }
        # I want to group menu items in a submenu
        sizes = builder.menu_item(
            "Header text",
            items=[
                builder.menu_item(
                    size.title(),
                    "test.cookbook.header",
                    [size],
                    checked=size == self.header_size,
                )
                for size in ("empty", "short", "long")
            ],
        )
        return builder.view(
            builder.text(f"The header text is {self.header_size}."),
            title="Cookbook header",
            header=texts[self.header_size],
            header_rows=2,
            menu=[sizes],
        )
```

Details: the [web system](claude/web_system.md#views).

### I want to group menu items in a submenu

Pass `items=` to `builder.menu_item` instead of a command: the entry is a label that opens a list of items, one level deep. Each inner item is made by `builder.menu_item` as usual (a command, `args`, `checked`, or display-only); the submenu itself takes no `command`, `args` or `checked`. The menu cap of 32 counts the submenu entry and every item in it. The header view above does this with its text size.

```python
        sizes = builder.menu_item(
            "Header text",
            items=[
                builder.menu_item(
                    size.title(),
                    "test.cookbook.header",
                    [size],
                    checked=size == self.header_size,
                )
                for size in ("empty", "short", "long")
            ],
        )
```

Details: the [web system](claude/web_system.md#views).

### I want a view whose tabs have coloured labels and a selected tab

Give `builder.tab` a list of spans (from `builder.spans`, so `@` colour codes work) instead of text to colour its label, and pass `selected=` to `builder.tabs` with the id of the tab a client should show. `selected` must name one of the node's tabs, or `builder.view` raises `ViewError`. A client applies it when its value changes, so the user can still click another tab in between. Both fields are optional, and a client that does not know them shows the tabs as before. Run `#bp.test.cookbook.tabs two`, or `#bp.test.cookbook.tabs three "@RHot @Gtab"`, to change the selected tab and a label of this example.

```python
    @RegisterPluginHook("after_load", priority=60)
    def _phook_cookbook_add_tabs_view(self) -> None:
        """Publish the view with three tabs."""
        self.api("plugins.core.web:web.provider.add")(
            self.plugin_id, "tabs", self._tabs_snapshot, kind="view", title="Cookbook tabs"
        )

    @AddParser(description="select a tab of the cookbook tabs view and optionally relabel it")
    @AddArgument("tab", help="the tab to select", choices=["one", "two", "three"])
    @AddArgument("label", help="new label for the tab, with @ colour codes", nargs="?", default="")
    def _command_tabs(self) -> CommandResult:
        """Select a tab, change its label if one is given, and tell web clients."""
        args = self.api("plugins.core.commands:command.current.args.get")()
        self.tabs_selected = args["tab"]
        if args["label"]:
            self.tab_labels[args["tab"]] = args["label"]
        self.api("plugins.core.web:web.provider.changed.raise")(self.plugin_id, "tabs")
        return CommandResult(True, [f"The selected tab is now {self.tabs_selected}"])

    def _tabs_snapshot(self) -> dict[str, Any]:
        """Build the view; each label is spans, so it can carry colour."""
        builder = ViewBuilder(self.api("plugins.core.colors:colorcode.to.spans"))
        tabs = [
            builder.tab(
                name,
                builder.spans(self.tab_labels[name]),
                builder.text(f"This is the {name} tab."),
            )
            for name in ("one", "two", "three")
        ]
        return builder.view(
            builder.tabs(*tabs, selected=self.tabs_selected),
            title="Cookbook tabs",
            footer=[f"Last opened: {self.tab_opened or 'none'}"],
            # I want a menu item that asks for input before it runs
            menu=[
                builder.menu_item(
                    "Select and relabel a tab",
                    "test.cookbook.tabs",
                    prompt=[
                        builder.prompt_field(
                            "tab",
                            "Tab",
                            placeholder="one, two or three",
                            default=self.tabs_selected,
                            choices=[("one", "One"), ("two", "Two"), ("three", "Three")],
                            default_selected_tab=True,
                        ),
                        builder.prompt_field(
                            "label",
                            "New label",
                            placeholder="text with @ colour codes",
                            required=False,
                        ),
                    ],
                )
            ],
        )
```

Details: the [web system](claude/web_system.md#views).

### I want a menu item that asks for input before it runs

Give `builder.menu_item` (or `builder.link`, for a link in a span) a `prompt=` list of `builder.prompt_field(name, label, placeholder=..., default=..., required=...)`, 1 to 4 fields. A web client asks for them, for example in a small dialog, and then runs the command; Cancel runs nothing. The typed values are appended by position, not by name: each one becomes a separate argument after the fixed `args`, in field order, so give the item list `args` and write the command to take them in that order. A blank optional field is allowed only after every filled one, and a required field may not follow an optional one. A client that ignores `prompt` runs the command without the typed values, so the command's own usage or error shows. The tabs menu item of the example above asks for a tab and an optional new label, and runs `#bp.test.cookbook.tabs <tab> <label>`.

Give a field `choices=[(value, label), ...]` (1 to 64 pairs, values unique) and a client shows a list of the labels to pick from and sends the chosen value; a `default` must then be one of the values. Add `default_selected_tab=True` (it needs `choices`) and the client preselects the choice whose value is the `id` of the tab the window is showing, else the `default`. The tab field above does both. A client that ignores them shows a plain text box, and the command still validates what it receives. `default_selected_tab` is refused on a proxy-made output-line link, which has no shown tab.

Pass `multiple=True` with `choices` for a field the user ticks several choices on (1 to 256 choices). It must be the last field. Its `default` is a list of choice values, or `default_from` names an earlier choices field whose choices carry list fills, `(value, label, [value, ...])`; with neither, nothing starts ticked. The client appends each ticked value as a separate arg after the earlier fields' values, in `choices` order; `required` (the default) means at least one tick. A client without multi-select support skips the whole item, so send it to clients that support it only (#1086). A source choice may also carry `options`, a fourth tuple element `(value, label, fill_or_None, [value, ...])`: the client lists only those of the multi field's choices while that choice is picked (#1098). Pass `kind="colour"` with a `default` colour code (`@r`, `@x123`) or a `default_from` whose choices carry colour-code `fill`s for a colour picker; it is always required and has no choices. A client without support shows a text box with the code (#1102).

```python
            # I want a menu item that asks for input before it runs
            menu=[
                builder.menu_item(
                    "Select and relabel a tab",
                    "test.cookbook.tabs",
                    prompt=[
                        builder.prompt_field(
                            "tab",
                            "Tab",
                            placeholder="one, two or three",
                            default=self.tabs_selected,
                            choices=[("one", "One"), ("two", "Two"), ("three", "Three")],
                            default_selected_tab=True,
                        ),
                        builder.prompt_field(
                            "label",
                            "New label",
                            placeholder="text with @ colour codes",
                            required=False,
                        ),
                    ],
                )
            ],
```

Details: the [web system](claude/web_system.md#views).

### I want to know which tab the user opened in my view

When the user picks a tab in a view, the web client reports it and core raises the global event `ev_plugins.core.web_tab_selected` with `owner` (your plugin id), `name` (the provider name), `topic`, `tab` (the tab id), `client_id`, `connection` and `view_only`. Register for it and ignore the reports that name another view, as an event for any view reaches every listener. Core checks that the topic is a view the client follows and that the tab is in the last view sent, so a report naming anything else never raises it. Each report names its client; with several clients, tell them apart by `connection`. This example keeps the last opened tab and shows it in the footer of its tabs view (the footer line in the example above).

```python
    @RegisterToEvent(event_name="ev_plugins.core.web_tab_selected")
    def _eventcb_tab_selected(self) -> None:
        """Remember the tab a web client opened in this plugin's tabs view, and show it."""
        record = self.api("plugins.core.events:event.current.record.get")()
        if record["owner"] != self.plugin_id or record["name"] != "tabs":
            return
        self.tab_opened = record["tab"]
        self.api("plugins.core.web:web.provider.changed.raise")(self.plugin_id, "tabs")
```

Details: the [web system](claude/web_system.md#views) and the [socket protocol](web-server.md#client-socket).

### I want to add a tab to my plugin's window

`plugins.web.plugins:tab.add` adds a view tab to your plugin's window in the web client, after the API tab. The builder returns body nodes and runs each time a client asks. The plugin that serves the tab loads on its own while the web client is on, so the example adds the tab again when it loads after yours, and does nothing when it is not there.

```python
    @RegisterPluginHook("after_load")
    def _phook_cookbook_add_tab(self) -> None:
        """Add the tab once this plugin has loaded."""
        self._add_tab()

    def _add_tab(self) -> None:
        """Add a Visits tab to this plugin's window, when the web plugins plugin is loaded."""
        if self.api("libs.api:api.exists")("plugins.web.plugins:tab.add"):
            self.api("plugins.web.plugins:tab.add")(
                self.plugin_id, "visits", "Visits", self._visits_tab
            )

    def _visits_tab(self) -> list[dict[str, Any]]:
        """Build the body of the tab each time a client asks for it."""
        builder = ViewBuilder(self.api("plugins.core.colors:colorcode.to.spans"))
        # I want to show a section the user can open and close
        details = builder.details(
            "Where the count comes from",
            builder.text("Each greet command adds one visit."),
            builder.text("The count is kept in the plugin's notes."),
        )
        # I want to let the user copy a text with one click
        copy_line = builder.text("#bp.test.cookbook.greet Ann", copy="#bp.test.cookbook.greet Ann")
        return [
            builder.text(f"Visits so far: {int(self.notes.get('visits', 0))}"),
            details,
            builder.text("Click to copy the greet command:"),
            copy_line,
        ]

    @RegisterToEvent(event_name="ev_plugin_loaded")
    def _eventcb_web_plugins_loaded(self) -> None:
        """Add the tab again when the web plugins plugin loads after this one."""
        record = self.api("plugins.core.events:event.current.record.get")()
        if record["plugin_id"] == "plugins.web.plugins":
            self._add_tab()
```

The tab id is lower case letters, digits, `_` and `-`; `api`, `settings`, `commands` and `help` are reserved. Adding the same id again replaces the tab. `tab.remove(owner, tab_id)` removes it, and an unloaded plugin loses its tabs. Details: [Plugin tabs](web/plugins.md#plugin-tabs) and the [plugin developer guide](plugin-developer-guide.md#serving-web-pages).

### I want to show a section the user can open and close

`builder.details(summary, *body)` builds a collapsible section. The summary line is always shown and the body nodes show when the user opens it. It starts closed; pass `open=True` to start it open. The body can hold any node, including another `details`, up to the view's depth limit.

```python
        details = builder.details(
            "Where the count comes from",
            builder.text("Each greet command adds one visit."),
            builder.text("The count is kept in the plugin's notes."),
        )
```

Details: the [web system](claude/web_system.md#views).

### I want to let the user copy a text with one click

Pass `copy=` to `builder.text` or `builder.line`, and a click on the line copies that text to the clipboard. Put the text you want copied on the line itself, as here the whole command. `copy` cannot be combined with `link` on one line.

```python
        copy_line = builder.text("#bp.test.cookbook.greet Ann", copy="#bp.test.cookbook.greet Ann")
```

Details: the [web system](claude/web_system.md#views).

### I want to show, hide or shade my plugin's window

Call `web.window.action.send` with the topic of one of your own providers and the action. It goes to every connected web client, including view-only ones, and a client ignores an action it does not support. It returns `False` and logs an error for another plugin's topic, an unknown action or a bad value.

```python
        topic = "test.cookbook.status"
        window = self.api("plugins.core.web:web.window.action.send")
        window(self.plugin_id, topic, "show")
        window(self.plugin_id, topic, "shade", True)
        window(self.plugin_id, topic, "position", "top_right")
```

A window menu item can run an action on the client itself, with no command and so no permission check: pass `window_action="hide"`, or `window_action="max_lines"` with `window_value=500`, to `builder.menu_item`.

The actions are `show`, `hide`, `toggle`, `front`, `back`, `shade`, `lock`, `titlebar`, `tabline`, `resize`, `header_shade`, `max_lines`, `max_tabs` and `position`; see [Client socket](web-server.md#client-socket) for the values.

Details: the [web system](claude/web_system.md#data-providers) and [Views](claude/web_system.md#views).
