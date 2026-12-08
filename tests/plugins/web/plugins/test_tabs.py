"""The tab registry, the checked tabs node and the tab APIs (#1019)."""

import json
from typing import Any

import pytest

from bastproxy.libs.webview import ViewBuilder, validate_view
from bastproxy.plugins.web.plugins.libs._tabs import PluginTab, TabRegistry, build_tabs_node
from bastproxy.plugins.web.plugins.plugin._plugins import TOPIC_NAME, PluginsPlugin

from ._world import ALPHA, BETA
from .test_plugin import Stub

BUILDER = ViewBuilder(lambda text: [{"text": text, "fg": None, "bg": None, "bold": False}])


def body() -> list[dict[str, Any]]:
    return [BUILDER.text("hello")]


def ids(registry: TabRegistry, owner: str = ALPHA) -> list[str]:
    return [t.tab_id for t in registry.tabs(owner)]


def test_tabs_are_kept_in_the_order_added() -> None:
    registry = TabRegistry()
    registry.add(ALPHA, "b", "B", body)
    registry.add(ALPHA, "a", "A", body)
    registry.add(BETA, "c", "C", body)
    assert ids(registry) == ["b", "a"]
    assert ids(registry, BETA) == ["c"]


def test_adding_an_existing_id_replaces_it_in_place() -> None:
    registry = TabRegistry()
    registry.add(ALPHA, "a", "A", body)
    registry.add(ALPHA, "b", "B", body)
    registry.add(ALPHA, "a", "New", body)
    assert [(t.tab_id, t.label) for t in registry.tabs(ALPHA)] == [("a", "New"), ("b", "B")]


def test_remove_and_remove_owner() -> None:
    registry = TabRegistry()
    registry.add(ALPHA, "a", "A", body)
    registry.add(ALPHA, "b", "B", body)
    registry.add(BETA, "a", "A", body)
    assert registry.remove(ALPHA, "a") is True
    assert registry.remove(ALPHA, "a") is False
    assert registry.remove_owner(ALPHA) == 1
    assert ids(registry) == []
    assert ids(registry, BETA) == ["a"]


@pytest.mark.parametrize(
    ("tab_id", "label", "builder"),
    [
        ("api", "A", body),
        ("settings", "A", body),
        ("commands", "A", body),
        ("help", "A", body),
        ("Bad Id", "A", body),
        ("", "A", body),
        ("a", "", body),
        ("a", "  ", body),
        ("a", "two\nlines", body),
        ("a", "A", "not callable"),
    ],
)
def test_a_bad_tab_is_refused(tab_id: str, label: str, builder: Any) -> None:
    registry = TabRegistry()
    with pytest.raises(ValueError):
        registry.add(ALPHA, tab_id, label, builder)
    assert ids(registry) == []


def run(entries: list[PluginTab]) -> tuple[dict[str, Any], list[tuple[str, str, str]]]:
    logged: list[tuple[str, str, str]] = []
    node = build_tabs_node(entries, lambda o, t, e: logged.append((o, t, e)))
    return node, logged


def test_valid_tabs_pass_the_view_check() -> None:
    node, logged = run([PluginTab(ALPHA, "a", "A", body), PluginTab(BETA, "b", "B", body)])
    assert logged == []
    assert [t["id"] for t in node["tabs"]] == ["a", "b"]
    validate_view({"v": 1, "type": "view", "body": [node]})


def _raises() -> list[dict[str, Any]]:
    raise RuntimeError("boom")


def test_each_failing_tab_is_dropped_alone_and_logged() -> None:
    closed: list[bool] = []

    async def coroutine_builder() -> list[dict[str, Any]]:
        return []

    class Coro:
        def __init__(self) -> None:
            self.inner = coroutine_builder()

        def close(self) -> None:
            closed.append(True)
            self.inner.close()

    entries = [
        PluginTab(ALPHA, "ok1", "ok", body),
        PluginTab(ALPHA, "raises", "x", _raises),
        PluginTab(ALPHA, "notlist", "x", lambda: "text"),  # type: ignore[arg-type,return-value]
        PluginTab(ALPHA, "coro", "x", coroutine_builder),  # type: ignore[arg-type]
        PluginTab(ALPHA, "unknown", "x", lambda: [{"type": "nope"}]),
        PluginTab(ALPHA, "ok1", "dup", body),
        PluginTab(BETA, "huge", "x", lambda: [BUILDER.text("x" * 300_000)]),
        PluginTab(BETA, "ok2", "ok", body),
    ]
    node, logged = run(entries)
    assert [t["id"] for t in node["tabs"]] == ["ok1", "ok2"]
    assert [(o, t) for o, t, _ in logged] == [
        (ALPHA, "raises"),
        (ALPHA, "notlist"),
        (ALPHA, "coro"),
        (ALPHA, "unknown"),
        (ALPHA, "ok1"),
        (BETA, "huge"),
    ]
    assert "coroutine" in logged[2][2]


class Api:
    def __init__(self) -> None:
        self.stub = Stub()
        self.stub.provider_added = True

    def add(self, owner: str, tab_id: str = "a") -> bool:
        return bool(PluginsPlugin._api_tab_add(self.stub, owner, tab_id, "A", body))


def test_tab_add_by_the_calling_plugin_stores_and_pushes() -> None:
    api = Api()
    assert api.add(ALPHA) is True
    assert ids(api.stub.tabs) == ["a"]
    assert api.stub.changed == [(api.stub.plugin_id, TOPIC_NAME)]


def test_tab_add_for_another_plugin_is_refused_logged_and_not_pushed() -> None:
    api = Api()
    assert api.add(BETA) is False
    assert ids(api.stub.tabs, BETA) == []
    assert api.stub.changed == []
    assert api.stub.logged
    assert api.stub.logged[0][0] == BETA


def test_tab_add_with_an_invalid_plugin_id_is_refused() -> None:
    api = Api()
    api.stub.world.caller = "nonsense"
    assert api.add("nonsense") is False
    assert api.stub.changed == []
    assert "not a plugin id" in api.stub.logged[0][2]


def test_tab_add_with_a_bad_tab_is_refused() -> None:
    api = Api()
    assert api.add(ALPHA, "api") is False
    assert api.stub.changed == []
    assert "reserved" in api.stub.logged[0][2]


def test_tab_remove() -> None:
    api = Api()
    api.add(ALPHA)
    api.stub.changed.clear()
    assert PluginsPlugin._api_tab_remove(api.stub, ALPHA, "a") is True
    assert api.stub.changed == [(api.stub.plugin_id, TOPIC_NAME)]
    assert PluginsPlugin._api_tab_remove(api.stub, ALPHA, "a") is False
    assert len(api.stub.changed) == 1
    assert PluginsPlugin._api_tab_remove(api.stub, BETA, "a") is False
    assert api.stub.logged


def test_unload_drops_that_plugins_tabs_and_pushes_once() -> None:
    api = Api()
    api.add(ALPHA)
    api.stub.world.caller = BETA
    api.add(BETA)
    api.stub.changed.clear()
    api.stub.record = {"plugin_id": ALPHA}
    PluginsPlugin._eventcb_plugin_unloaded(api.stub)
    assert ids(api.stub.tabs) == []
    assert ids(api.stub.tabs, BETA) == ["a"]
    assert len(api.stub.changed) == 1


def test_the_tabs_node_has_the_api_tab_first_then_added_tabs() -> None:
    api = Api()
    api.add(ALPHA, "mine")
    node = api.stub._tabs_node(ALPHA)
    assert [t["id"] for t in node["tabs"]] == ["api", "mine"]
    validate_view({"v": 1, "type": "view", "body": [node]})


def test_a_failing_added_tab_is_logged_to_its_owner_and_the_api_tab_stays() -> None:
    api = Api()
    PluginsPlugin._api_tab_add(api.stub, ALPHA, "bad", "Bad", _raises)
    node = api.stub._tabs_node(ALPHA)
    assert [t["id"] for t in node["tabs"]] == ["api"]
    assert api.stub.logged[0][:2] == (ALPHA, "bad")


def test_the_api_tab_node_holds_no_reprs_or_paths() -> None:
    text = json.dumps(Api().stub._tabs_node(ALPHA))
    for banned in ("0x", "object at", "PosixPath(", "<function", "<bound", ".py", "def "):
        assert banned not in text
