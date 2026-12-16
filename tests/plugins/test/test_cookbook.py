"""Each example in the cookbook plugin runs against a recording fake API (#935)."""

# Standard Library
from pathlib import Path
from types import SimpleNamespace
from typing import Any

# Third Party
import pytest

# Project
from bastproxy.libs.outputlink import LinkedText
from bastproxy.libs.persistentdict import PersistentDict
from bastproxy.libs.webview import validate_view
from bastproxy.plugins.core.web.libs._store import view_with_hints
from bastproxy.plugins.test.cookbook.plugin._cookbook import CookbookPlugin

PLUGIN_ID = "plugins.test.cookbook"
Call = tuple[str, tuple[Any, ...], dict[str, Any]]


class Fake:
    """Stands in for the plugin: records API calls and returns what a test set."""

    plugin_id = PLUGIN_ID

    def __init__(self, tmp_path: Path, returns: dict[str, Any] | None = None) -> None:
        self.calls: list[Call] = []
        self.returns = returns or {}
        self.plugin_info = SimpleNamespace(data_directory=tmp_path)
        self.notes = PersistentDict(PLUGIN_ID, tmp_path / "notes.txt")
        self.last_said: tuple[str, str] | None = None
        self.last_vitals: dict[str, Any] = {}
        self.last_greeted = ""
        self.header_size = "short"
        self.tabs_selected = "one"
        self.tab_opened = ""
        self.tab_labels = {"one": "One", "two": "Two", "three": "Three"}

    def api(self, name: str) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            self.calls.append((name, args, kwargs))
            return self.returns.get(name)

        return call

    def __getattr__(self, name: str) -> Any:
        # the examples call their own helpers (_trigger_say, _on_timer, ...)
        method = getattr(CookbookPlugin, name)
        return lambda *a, **k: method(self, *a, **k)

    def names(self) -> list[str]:
        return [name for name, _, _ in self.calls]


def run(fake: Fake, method: str, *args: Any) -> Any:
    func = getattr(CookbookPlugin, method)
    return getattr(func, "__wrapped__", func)(fake, *args)


def test_trigger_is_added_and_registered(tmp_path: Path) -> None:
    result = SimpleNamespace(success=True, trigger=SimpleNamespace(trigger_id="t_x"))
    fake = Fake(tmp_path, {"plugins.core.triggers:trigger.add": result})
    run(fake, "_phook_cookbook_add_trigger")
    assert fake.names() == [
        "plugins.core.triggers:trigger.add",
        "plugins.core.triggers:trigger.register",
    ]
    assert fake.calls[1][1][0] == "t_x"


def test_trigger_is_not_registered_when_the_add_fails(tmp_path: Path) -> None:
    fake = Fake(tmp_path, {"plugins.core.triggers:trigger.add": SimpleNamespace(success=False)})
    run(fake, "_phook_cookbook_add_trigger")
    assert fake.names() == ["plugins.core.triggers:trigger.add"]


def test_trigger_callback_reads_the_named_groups(tmp_path: Path) -> None:
    record = {"matches": {"who": "Bob", "what": "hello"}}
    fake = Fake(tmp_path, {"plugins.core.events:event.current.record.get": record})
    run(fake, "_trigger_say")
    assert fake.last_said == ("Bob", "hello")


def test_gmcp_value_is_read_with_a_default(tmp_path: Path) -> None:
    fake = Fake(tmp_path, {"libs.net.protocols:gmcp.value.get": 42})
    assert run(fake, "_read_hp") == 42
    assert fake.calls[0][1] == ("Char.Vitals.hp", 0)


def test_gmcp_event_keeps_the_data(tmp_path: Path) -> None:
    fake = Fake(tmp_path, {"plugins.core.events:event.current.record.get": {"data": {"hp": 5}}})
    run(fake, "_eventcb_vitals")
    assert fake.last_vitals == {"hp": 5}


def test_timer_is_added_and_its_callback_counts(tmp_path: Path) -> None:
    fake = Fake(tmp_path)
    run(fake, "_start_timer")
    name, args, _ = fake.calls[0]
    assert name == "plugins.core.timers:timer.add"
    assert args[0] == "cookbook_tick"
    assert args[2] == 60
    run(fake, "_on_timer")
    run(fake, "_on_timer")
    assert fake.notes["ticks"] == 2


def test_other_plugin_is_called_through_the_api(tmp_path: Path) -> None:
    fake = Fake(
        tmp_path,
        {
            "libs.api:api.exists": True,
            "plugins.core.commands:command.run": (True, ["info"]),
        },
    )
    assert run(fake, "_ask_proxy") == ["info"]
    assert fake.calls[1][1] == ("plugins.core.proxy", "info")


def test_other_plugin_is_skipped_when_the_api_is_missing(tmp_path: Path) -> None:
    fake = Fake(tmp_path, {"libs.api:api.exists": False})
    assert run(fake, "_ask_proxy") == []
    assert fake.names() == ["libs.api:api.exists"]


def test_send_to_mud_builds_the_record(tmp_path: Path, monkeypatch: Any) -> None:
    sent: list[Any] = []

    class Rec:
        def __init__(self, data: Any) -> None:
            self.data = data

        def __call__(self) -> None:
            sent.append(self.data)

    monkeypatch.setattr(
        "bastproxy.plugins.test.cookbook.plugin._cookbook.SendDataDirectlyToMud", Rec
    )
    run(Fake(tmp_path), "_send_to_mud")
    assert [str(line) for line in sent[0]] == ["look"]


def test_send_to_client_builds_the_record(tmp_path: Path, monkeypatch: Any) -> None:
    sent: list[Any] = []

    class Rec:
        def __init__(self, data: Any) -> None:
            self.data = data

        def __call__(self) -> None:
            sent.append(self.data)

    monkeypatch.setattr(
        "bastproxy.plugins.test.cookbook.plugin._cookbook.SendDataDirectlyToClient", Rec
    )
    run(Fake(tmp_path), "_send_to_client")
    assert [str(line) for line in sent[0]] == ["Hello from the cookbook"]


def test_event_is_created_and_raised(tmp_path: Path) -> None:
    fake = Fake(tmp_path)
    run(fake, "_raise_greeted")
    assert fake.names() == ["plugins.core.events:event.add", "plugins.core.events:event.raise"]
    assert fake.calls[1][1] == (f"ev_{PLUGIN_ID}_greeted",)
    assert fake.calls[1][2] == {"event_args": {"who": "world"}}


def test_event_callback_reads_the_record(tmp_path: Path) -> None:
    fake = Fake(tmp_path, {"plugins.core.events:event.current.record.get": {"who": "world"}})
    run(fake, "_eventcb_greeted")
    assert fake.last_greeted == "world"


def test_command_greets_by_name(tmp_path: Path) -> None:
    fake = Fake(tmp_path, {"plugins.core.commands:command.current.args.get": {"name": "Ann"}})
    result = run(fake, "_command_greet")
    assert result.success
    assert result.message == ["Hello, Ann!"]


def test_setting_is_added_and_a_change_is_seen(tmp_path: Path) -> None:
    fake = Fake(tmp_path, {"plugins.core.events:event.current.record.get": {"newvalue": "Hi"}})
    run(fake, "_phook_cookbook_add_setting")
    assert fake.calls[0][1] == (
        PLUGIN_ID,
        "greeting",
        "Hello",
        str,
        "the word that starts a greeting",
    )
    run(fake, "_eventcb_greeting_modified")
    assert fake.last_greeted == "Hi"


def test_style_setting_is_added_with_choices(tmp_path: Path) -> None:
    fake = Fake(tmp_path)
    run(fake, "_phook_cookbook_add_style_setting")
    name, args, kwargs = fake.calls[0]
    assert name == "plugins.core.settings:setting.add"
    assert args[:4] == (PLUGIN_ID, "style", "plain", str)
    assert kwargs == {"choices": ["plain", "fancy", "loud"]}


@pytest.mark.parametrize(
    ("style", "expected"),
    [
        ("plain", "Hello, Ann!"),
        ("fancy", "*** Hello, Ann! ***"),
        ("loud", "HELLO, ANN!"),
        ("other", "Hello, Ann!"),
        (None, "Hello, Ann!"),
    ],
)
def test_command_greet_follows_the_style_setting(
    tmp_path: Path, style: str | None, expected: str
) -> None:
    fake = Fake(
        tmp_path,
        {
            "plugins.core.commands:command.current.args.get": {"name": "Ann"},
            "plugins.core.settings:setting.get": style,
        },
    )
    assert run(fake, "_command_greet").message == [expected]


def test_persistent_dict_round_trip(tmp_path: Path) -> None:
    fake = Fake(tmp_path)
    assert run(fake, "_count_visit") == 1
    assert run(fake, "_count_visit") == 2
    assert PersistentDict(PLUGIN_ID, tmp_path / "notes.txt")["visits"] == 2


def test_hidden_command_is_added_queued_and_finished(tmp_path: Path) -> None:
    result = SimpleNamespace(success=True, trigger=SimpleNamespace(trigger_id="t_who"))
    fake = Fake(tmp_path, {"plugins.core.triggers:trigger.add": result})
    run(fake, "_add_hidden_command")
    name, args, kwargs = fake.calls[0]
    assert name == "plugins.core.mudcmds:type.add"
    assert args[0] == "cookbook_who"
    assert kwargs["hide_output"] is True
    assert "hide_end" in kwargs
    run(fake, "_run_hidden_command")
    run(fake, "_who_done")
    assert fake.names()[-2:] == [
        "plugins.core.mudcmds:command.queue",
        "plugins.core.mudcmds:command.finish",
    ]


def test_provider_is_added_as_a_view(tmp_path: Path) -> None:
    fake = Fake(tmp_path)
    run(fake, "_phook_cookbook_add_view")
    name, args, kwargs = fake.calls[0]
    assert name == "plugins.core.web:web.provider.add"
    assert args[:2] == (PLUGIN_ID, "status")
    assert kwargs["kind"] == "view"


def test_only_the_status_provider_is_added(tmp_path: Path) -> None:
    fake = Fake(tmp_path)
    run(fake, "_phook_cookbook_add_view")
    assert fake.names() == ["plugins.core.web:web.provider.add"]
    assert fake.calls[0][1][:2] == (PLUGIN_ID, "status")
    assert fake.calls[0][2] == {"kind": "view", "title": "Cookbook status"}


def _view_fake(tmp_path: Path, greeting: str = "Hello") -> Fake:
    def to_spans(text: str) -> list[dict[str, Any]]:
        return [{"text": text, "fg": None, "bg": None, "bold": False}]

    fake = Fake(
        tmp_path,
        {
            "plugins.core.settings:setting.get": greeting,
            "plugins.core.events:event.current.record.get": {"newvalue": "Hi"},
        },
    )
    recorded = fake.api

    def api(name: str) -> Any:
        return to_spans if name == "plugins.core.colors:colorcode.to.spans" else recorded(name)

    fake.api = api  # type: ignore[method-assign]
    return fake


def test_view_snapshot_is_a_valid_view(tmp_path: Path) -> None:
    def to_spans(text: str) -> list[dict[str, Any]]:
        return [{"text": text, "fg": None, "bg": None, "bold": False}]

    fake = Fake(tmp_path)
    fake.api = lambda name: (  # type: ignore[method-assign]
        (lambda *args: "Hello") if name == "plugins.core.settings:setting.get" else to_spans
    )
    validate_view(run(fake, "_view_snapshot"))


def test_view_body_shows_the_greeting_and_the_visit_count(tmp_path: Path) -> None:
    fake = _view_fake(tmp_path, "Hi")
    run(fake, "_count_visit")
    text = run(fake, "_view_snapshot")["body"][0]["lines"][0]["spans"][0]["text"]
    assert "greeting Hi" in text
    assert "1 visits" in text


def test_view_snapshot_does_not_count_a_visit(tmp_path: Path) -> None:
    fake = _view_fake(tmp_path)
    run(fake, "_view_snapshot")
    run(fake, "_view_snapshot")
    assert "visits" not in fake.notes


@pytest.mark.parametrize(("greeting", "checked"), [("Hello", True), ("Hi", False)])
def test_view_menu_items_run_greet_and_checked_follows_the_setting(
    tmp_path: Path, greeting: str, checked: bool
) -> None:
    result = run(_view_fake(tmp_path, greeting), "_view_snapshot")
    validate_view(result)
    menu = result["menu"]
    assert [item["label"] for item in menu] == [
        "Greet",
        "Plain greeting",
        f"Greeting is {greeting}",
    ]
    assert all(item["command"] == "test.cookbook.greet" for item in menu[:2])
    assert "command" not in menu[2]
    assert menu[0]["args"] == ["Ann"]
    assert menu[1]["checked"] is checked
    assert menu[2]["checked"] is checked


@pytest.mark.parametrize(("greeting", "shown"), [("Hello", False), ("Hi", True)])
def test_view_badge_shows_only_for_a_custom_greeting(
    tmp_path: Path, greeting: str, shown: bool
) -> None:
    result = run(_view_fake(tmp_path, greeting), "_view_snapshot")
    validate_view(result)
    assert ("badge" in result) is shown


def test_setting_change_refreshes_the_status_provider(tmp_path: Path) -> None:
    fake = _view_fake(tmp_path)
    run(fake, "_eventcb_greeting_modified")
    assert fake.calls[-1] == (
        "plugins.core.web:web.provider.changed.raise",
        (PLUGIN_ID, "status"),
        {},
    )


def test_command_links_returns_one_linked_line(tmp_path: Path) -> None:
    result = run(Fake(tmp_path), "_command_links")
    assert result.success
    (line,) = result.message
    assert isinstance(line, LinkedText)
    assert str(line) == "Click to greet @GAnn@w"
    (anchor,) = line.links
    assert anchor.link() == {"command": "test.cookbook.greet", "args": ["Ann"]}


def test_view_menu_hints_are_the_command_lines(tmp_path: Path) -> None:
    result = view_with_hints(run(_view_fake(tmp_path), "_view_snapshot"), "#bp")
    menu = result["menu"]
    assert menu[0]["hint"] == "#bp.test.cookbook.greet Ann"
    assert menu[1]["hint"].startswith("#bp.test.cookbook.greet")
    assert "hint" not in menu[2]


def test_tab_is_added_when_the_web_plugins_api_exists(tmp_path: Path) -> None:
    fake = Fake(tmp_path, {"libs.api:api.exists": True})
    run(fake, "_phook_cookbook_add_tab")
    assert fake.names() == ["libs.api:api.exists", "plugins.web.plugins:tab.add"]
    args = fake.calls[1][1]
    assert args[:3] == (PLUGIN_ID, "visits", "Visits")
    assert callable(args[3])


def test_no_tab_is_added_when_the_api_is_missing(tmp_path: Path) -> None:
    fake = Fake(tmp_path, {"libs.api:api.exists": False})
    run(fake, "_add_tab")
    assert fake.names() == ["libs.api:api.exists"]


@pytest.mark.parametrize(("loaded", "added"), [("plugins.web.plugins", True), ("plugins.x", False)])
def test_the_tab_is_added_again_only_when_the_web_plugins_plugin_loads(
    tmp_path: Path, loaded: str, added: bool
) -> None:
    fake = Fake(
        tmp_path,
        {
            "libs.api:api.exists": True,
            "plugins.core.events:event.current.record.get": {"plugin_id": loaded},
        },
    )
    run(fake, "_eventcb_web_plugins_loaded")
    assert ("plugins.web.plugins:tab.add" in fake.names()) is added


def test_visits_tab_is_a_valid_body(tmp_path: Path) -> None:
    fake = _view_fake(tmp_path)
    run(fake, "_count_visit")
    body = run(fake, "_visits_tab")
    validate_view({"v": 1, "type": "view", "body": body})
    assert "Visits so far: 1" in body[0]["lines"][0]["spans"][0]["text"]


def test_visits_tab_details_is_collapsed_with_a_body(tmp_path: Path) -> None:
    body = run(_view_fake(tmp_path), "_visits_tab")
    validate_view({"v": 1, "type": "view", "body": body})
    details = [node for node in body if node["type"] == "details"]
    assert len(details) == 1
    assert "open" not in details[0]
    assert details[0]["summary"]["spans"][0]["text"] == "Where the count comes from"
    assert len(details[0]["body"]) == 2


def test_visits_tab_copy_span_copies_the_greet_command(tmp_path: Path) -> None:
    body = run(_view_fake(tmp_path), "_visits_tab")
    spans = [
        span
        for node in body
        if node["type"] == "text"
        for line in node["lines"]
        for span in line["spans"]
    ]
    copies = [span for span in spans if "copy" in span]
    assert [span["text"] for span in copies] == ["#bp.test.cookbook.greet Ann"]
    assert copies[0]["copy"] == "#bp.test.cookbook.greet Ann"
    assert "link" not in copies[0]


def test_greet_counts_a_visit_each_time(tmp_path: Path) -> None:
    fake = Fake(tmp_path, {"plugins.core.commands:command.current.args.get": {"name": "Ann"}})
    run(fake, "_command_greet")
    assert fake.notes["visits"] == 1
    run(fake, "_command_greet")
    assert fake.notes["visits"] == 2


def _greet_fake(tmp_path: Path, exists: bool) -> Fake:
    return Fake(
        tmp_path,
        {
            "plugins.core.commands:command.current.args.get": {"name": "Ann"},
            "libs.api:api.exists": exists,
        },
    )


def test_greet_refreshes_the_status_provider_and_the_tab(tmp_path: Path) -> None:
    fake = _greet_fake(tmp_path, True)
    run(fake, "_command_greet")
    assert (
        "plugins.core.web:web.provider.changed.raise",
        (PLUGIN_ID, "status"),
        {},
    ) in fake.calls
    assert "plugins.web.plugins:tab.add" in fake.names()


def test_greet_makes_no_web_call_when_the_apis_are_missing(tmp_path: Path) -> None:
    fake = _greet_fake(tmp_path, False)
    run(fake, "_command_greet")
    assert "plugins.core.web:web.provider.changed.raise" not in fake.names()
    assert "plugins.web.plugins:tab.add" not in fake.names()
    assert fake.notes["visits"] == 1


def test_header_provider_is_added_as_a_view(tmp_path: Path) -> None:
    fake = Fake(tmp_path)
    run(fake, "_phook_cookbook_add_header_view")
    name, args, kwargs = fake.calls[0]
    assert name == "plugins.core.web:web.provider.add"
    assert args[:2] == (PLUGIN_ID, "header")
    assert kwargs == {"kind": "view", "title": "Cookbook header"}


@pytest.mark.parametrize(("size", "lines"), [("empty", 0), ("short", 1), ("long", 1)])
def test_header_view_asks_for_two_rows_whatever_the_text(
    tmp_path: Path, size: str, lines: int
) -> None:
    fake = _view_fake(tmp_path)
    fake.header_size = size
    result = run(fake, "_header_snapshot")
    validate_view(result)
    assert result["header_rows"] == 2
    assert len(result["header"]) == lines


@pytest.mark.parametrize("size", ["empty", "short", "long"])
def test_header_view_menu_is_one_submenu_that_picks_the_text(tmp_path: Path, size: str) -> None:
    fake = _view_fake(tmp_path)
    fake.header_size = size
    result = run(fake, "_header_snapshot")
    validate_view(result)
    (entry,) = result["menu"]
    assert entry["label"] == "Header text"
    assert [i["label"] for i in entry["items"]] == ["Empty", "Short", "Long"]
    assert [i["command"] for i in entry["items"]] == ["test.cookbook.header"] * 3
    assert [i["args"] for i in entry["items"]] == [["empty"], ["short"], ["long"]]
    assert [i["checked"] for i in entry["items"]] == [
        name == size for name in ("empty", "short", "long")
    ]
    hinted = view_with_hints(result, "#bp")["menu"][0]["items"]
    assert [i["hint"] for i in hinted] == [
        "#bp.test.cookbook.header empty",
        "#bp.test.cookbook.header short",
        "#bp.test.cookbook.header long",
    ]


def test_header_command_sets_the_size_and_tells_web_clients(tmp_path: Path) -> None:
    fake = Fake(tmp_path, {"plugins.core.commands:command.current.args.get": {"size": "long"}})
    fake.header_size = "short"
    result = run(fake, "_command_header")
    assert result.success
    assert fake.header_size == "long"
    assert fake.calls[-1] == (
        "plugins.core.web:web.provider.changed.raise",
        (PLUGIN_ID, "header"),
        {},
    )


def test_tabs_provider_is_added_as_a_view(tmp_path: Path) -> None:
    fake = Fake(tmp_path)
    run(fake, "_phook_cookbook_add_tabs_view")
    name, args, kwargs = fake.calls[0]
    assert name == "plugins.core.web:web.provider.add"
    assert args[:2] == (PLUGIN_ID, "tabs")
    assert kwargs == {"kind": "view", "title": "Cookbook tabs"}


def test_tabs_view_has_span_labels_and_the_selected_tab(tmp_path: Path) -> None:
    fake = _view_fake(tmp_path)
    fake.tabs_selected = "two"
    fake.tab_labels["three"] = "@RHot"
    result = run(fake, "_tabs_snapshot")
    validate_view(result)
    node = result["body"][0]
    assert node["selected"] == "two"
    assert [tab["id"] for tab in node["tabs"]] == ["one", "two", "three"]
    assert all(isinstance(tab["label"], list) for tab in node["tabs"])


def test_tabs_command_selects_relabels_and_tells_web_clients(tmp_path: Path) -> None:
    returns = {"plugins.core.commands:command.current.args.get": {"tab": "three", "label": "@RX"}}
    fake = Fake(tmp_path, returns)
    result = run(fake, "_command_tabs")
    assert result.success
    assert fake.tabs_selected == "three"
    assert fake.tab_labels["three"] == "@RX"
    assert fake.calls[-1] == (
        "plugins.core.web:web.provider.changed.raise",
        (PLUGIN_ID, "tabs"),
        {},
    )


def test_tabs_command_without_a_label_keeps_the_labels(tmp_path: Path) -> None:
    returns = {"plugins.core.commands:command.current.args.get": {"tab": "two", "label": ""}}
    fake = Fake(tmp_path, returns)
    run(fake, "_command_tabs")
    assert fake.tabs_selected == "two"
    assert fake.tab_labels == {"one": "One", "two": "Two", "three": "Three"}


def test_tabs_view_footer_shows_the_last_opened_tab(tmp_path: Path) -> None:
    fake = _view_fake(tmp_path)
    fake.tab_opened = "two"
    result = run(fake, "_tabs_snapshot")
    validate_view(result)
    assert result["footer"][0]["spans"][0]["text"] == "Last opened: two"


def test_tabs_view_footer_says_none_before_a_tab_is_opened(tmp_path: Path) -> None:
    fake = _view_fake(tmp_path)
    result = run(fake, "_tabs_snapshot")
    assert result["footer"][0]["spans"][0]["text"] == "Last opened: none"


def test_tab_selected_event_for_this_view_is_kept_and_shown(tmp_path: Path) -> None:
    record = {"owner": PLUGIN_ID, "name": "tabs", "tab": "three"}
    fake = Fake(tmp_path, {"plugins.core.events:event.current.record.get": record})
    run(fake, "_eventcb_tab_selected")
    assert fake.tab_opened == "three"
    assert fake.calls[-1] == (
        "plugins.core.web:web.provider.changed.raise",
        (PLUGIN_ID, "tabs"),
        {},
    )


@pytest.mark.parametrize(
    "record",
    [
        {"owner": "plugins.other.thing", "name": "tabs", "tab": "three"},
        {"owner": PLUGIN_ID, "name": "status", "tab": "three"},
    ],
)
def test_tab_selected_event_for_another_view_is_ignored(
    tmp_path: Path, record: dict[str, str]
) -> None:
    fake = Fake(tmp_path, {"plugins.core.events:event.current.record.get": record})
    run(fake, "_eventcb_tab_selected")
    assert fake.tab_opened == ""
    assert fake.names() == ["plugins.core.events:event.current.record.get"]


def test_tabs_view_menu_has_one_prompted_item_that_runs_the_tabs_command(tmp_path: Path) -> None:
    fake = _view_fake(tmp_path)
    fake.tabs_selected = "two"
    result = run(fake, "_tabs_snapshot")
    validate_view(result)
    (entry,) = result["menu"]
    assert entry["command"] == "test.cookbook.tabs"
    first, second = entry["prompt"]
    assert first["name"] == "tab"
    assert first["default"] == "two"
    assert [c["value"] for c in first["choices"]] == ["one", "two", "three"]
    assert first["default_selected_tab"] is True
    assert "choices" not in second
    assert "required" not in first
    assert second["name"] == "label"
    assert second["required"] is False


def test_window_command_sends_show_shade_and_position_for_the_status_topic(tmp_path: Path) -> None:
    fake = Fake(tmp_path)
    result = run(fake, "_command_window")
    assert result.success
    assert [(c[1][1:]) for c in fake.calls] == [
        ("test.cookbook.status", "show"),
        ("test.cookbook.status", "shade", True),
        ("test.cookbook.status", "position", "top_right"),
    ]
    assert {c[0] for c in fake.calls} == {"plugins.core.web:web.window.action.send"}
