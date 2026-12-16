# Project: bastproxy
# Filename: plugins/test/cookbook/plugin/_cookbook.py
#
# File Description: the working examples behind docs/plugin-cookbook.md
#
# By: Bast
"""One small example per scenario in the plugin cookbook.

The page ``docs/plugin-cookbook.md`` holds a word for word copy of each example, and
``tests/test_plugin_cookbook.py`` checks the copies. ``tests/plugins/test/test_cookbook.py`` calls
each method against a recording fake API. Change an example here and in the page together.
"""

# Standard Library
from typing import Any

# 3rd Party
# Project
from bastproxy.libs.outputlink import OutputLink, link_line
from bastproxy.libs.persistentdict import PersistentDict
from bastproxy.libs.records import NetworkData, SendDataDirectlyToClient, SendDataDirectlyToMud
from bastproxy.libs.webview import ViewBuilder
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook
from bastproxy.plugins.core.commands import AddArgument, AddParser, CommandResult
from bastproxy.plugins.core.events import RegisterToEvent


class CookbookPlugin(BasePlugin):
    """a plugin with the examples from the plugin cookbook."""

    @RegisterPluginHook("__init__")
    def _phook_cookbook_init(self) -> None:
        """Set the attributes the examples fill in."""
        self.notes = PersistentDict(self.plugin_id, self.plugin_info.data_directory / "notes.txt")
        self.last_said: tuple[str, str] | None = None
        self.last_vitals: dict[str, Any] = {}
        self.last_greeted = ""
        self.header_size = "short"
        self.tabs_selected = "one"
        self.tab_opened = ""
        self.tab_labels = {"one": "One", "two": "Two", "three": "Three"}

    # I want to react to a line the MUD sends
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

    # I want to read a GMCP value
    def _read_hp(self) -> int:
        """Return the cached hit points, or 0 when the MUD has not sent them."""
        return int(self.api("libs.net.protocols:gmcp.value.get")("Char.Vitals.hp", 0))

    # I want to react when the MUD sends GMCP
    @RegisterToEvent(event_name="ev_libs.net.mud_gmcp_char.vitals")
    def _eventcb_vitals(self) -> None:
        """Keep the latest Char.Vitals data."""
        record = self.api("plugins.core.events:event.current.record.get")()
        self.last_vitals = record["data"]

    # I want to do something every so often
    def _start_timer(self) -> None:
        """Call _on_timer every 60 seconds."""
        self.api("plugins.core.timers:timer.add")("cookbook_tick", self._on_timer, 60)

    def _on_timer(self) -> None:
        """Runs each time the timer fires."""
        self.notes["ticks"] = self.notes.get("ticks", 0) + 1

    # I want to call another plugin
    def _ask_proxy(self) -> list[str]:
        """Run the proxy info command and return its output."""
        if not self.api("libs.api:api.exists")("plugins.core.commands:command.run"):
            return []
        success, output = self.api("plugins.core.commands:command.run")(
            "plugins.core.proxy", "info"
        )
        return output if success else []

    # I want to send something to the MUD
    def _send_to_mud(self) -> None:
        """Send one line to the MUD, as the proxy and not as a client."""
        SendDataDirectlyToMud(NetworkData(["look"], owner_id=f"{self.plugin_id}:_send_to_mud"))()

    # I want to send something to the client
    def _send_to_client(self) -> None:
        """Show one line to every logged in client."""
        SendDataDirectlyToClient(
            NetworkData(["Hello from the cookbook"], owner_id=f"{self.plugin_id}:_send_to_client")
        )()

    # I want to create an event and raise it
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

    # I want to react to an event
    @RegisterToEvent(event_name="ev_{plugin_id}_greeted")
    def _eventcb_greeted(self) -> None:
        """Remember who was greeted."""
        record = self.api("plugins.core.events:event.current.record.get")()
        self.last_greeted = record["who"]

    # I want to add a command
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

    # I want to make output a web client can click
    @AddParser(description="show a line a web or MXP client can click")
    def _command_links(self) -> CommandResult:
        """Show a line with a link that runs the greet command."""
        return CommandResult(
            True,
            [link_line("Click to greet ", OutputLink("@GAnn@w", "test.cookbook.greet", ["Ann"]))],
        )

    # I want to show, hide or shade my plugin's window
    @AddParser(description="show the status window, shade it and move it to the top right")
    def _command_window(self) -> CommandResult:
        """Send window actions for the status view to the connected web clients."""
        topic = "test.cookbook.status"
        window = self.api("plugins.core.web:web.window.action.send")
        window(self.plugin_id, topic, "show")
        window(self.plugin_id, topic, "shade", True)
        window(self.plugin_id, topic, "position", "top_right")
        return CommandResult(True, ["Sent show, shade and position for the status window"])

    # I want to add a setting and react when it changes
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

    # I want to keep data between restarts
    def _count_visit(self) -> int:
        """Count a visit and save the count to disk."""
        self.notes["visits"] = self.notes.get("visits", 0) + 1
        self.notes.sync()
        return int(self.notes["visits"])

    # I want to hide the output of a command I send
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

    # I want to show a view in a web client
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

    # I want a view whose header keeps the same height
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

    # I want a view whose tabs have coloured labels and a selected tab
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

    @RegisterToEvent(event_name="ev_plugins.core.web_tab_selected")
    def _eventcb_tab_selected(self) -> None:
        """Remember the tab a web client opened in this plugin's tabs view, and show it."""
        record = self.api("plugins.core.events:event.current.record.get")()
        if record["owner"] != self.plugin_id or record["name"] != "tabs":
            return
        self.tab_opened = record["tab"]
        self.api("plugins.core.web:web.provider.changed.raise")(self.plugin_id, "tabs")

    # I want to add a tab to my plugin's window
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
