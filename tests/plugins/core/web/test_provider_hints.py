"""Display hints a data provider sends to socket clients (#907)."""

from typing import Any

import pytest

from bastproxy.plugins.core.web.libs._server import WebApp
from bastproxy.plugins.core.web.libs._store import PageStore, RouteTable, SessionStore, read_hints

from .test_routes import OWNER

FULL: dict[str, Any] = {
    "title": "Widgets",
    "fields": [{"name": "id", "label": "Id"}, {"name": "ends", "label": "Ends"}],
    "countdown": ["ends"],
    "open_on_change": True,
    "empty": "Nothing here",
}


def escape(text: str) -> str:
    return text


def add(table: RouteTable, name: str = "gizmos", **kwargs: Any) -> str:
    return table.add_provider(OWNER, name, lambda: [], None, "json", None, escape, **kwargs)


def hinted_hello(table: RouteTable) -> dict[str, Any]:
    app = WebApp(PageStore(), sessions=SessionStore(), allowed_origins=list, proxy_version="1")
    app.routes = table
    return app.hello("c1")


def test_none_hints_give_none_and_the_provider_is_left_out() -> None:
    table = RouteTable()
    topic = add(table)
    route = table.provider_for_topic(topic)
    assert route is not None
    assert route.provider is not None
    assert route.provider.hints is None
    assert table.topic_hints() == {}


def test_valid_hints_are_stored_normalized_and_independent_of_the_caller() -> None:
    table = RouteTable()
    given = {k: (list(v) if isinstance(v, list) else v) for k, v in FULL.items()}
    given["fields"] = [dict(f) for f in FULL["fields"]]
    topic = add(table, hints=given)
    given["fields"][0]["label"] = "changed"
    given["countdown"].append("x")
    stored = table.topic_hints()
    assert stored == {topic: FULL}
    assert [f["name"] for f in stored[topic]["fields"]] == ["id", "ends"]
    stored[topic]["empty"] = "mutated"
    assert table.topic_hints()[topic]["empty"] == "Nothing here"


def test_title_is_filled_from_the_title_argument_unless_hints_give_one() -> None:
    table = RouteTable()
    one = add(table, "one", title="Arg", hints={"open_on_change": False})
    two = add(table, "two", title="Arg", hints={"title": "Own"})
    three = add(table, "three", hints={"empty": "none"})
    found = table.topic_hints()
    assert found[one] == {"title": "Arg", "open_on_change": False}
    assert found[two] == {"title": "Own"}
    assert found[three] == {"empty": "none"}


def test_a_title_alone_is_sent_as_a_title_hint() -> None:
    table = RouteTable()
    topic = add(table, title="Arg")
    assert table.topic_hints() == {topic: {"title": "Arg"}}


@pytest.mark.parametrize(
    "hints",
    [
        "title",
        ["title"],
        {"colour": "red"},
        {"title": 5},
        {"title": ""},
        {"fields": "id"},
        {"fields": ["id"]},
        {"fields": [{"name": "id"}]},
        {"fields": [{"name": "id", "label": 3}]},
        {"fields": [{"name": "", "label": "x"}]},
        {"fields": [{"name": "id", "label": "x", "extra": 1}]},
        {"countdown": "ends"},
        {"countdown": [3]},
        {"open_on_change": 1},
        {"open_on_change": "yes"},
        {"empty": 0},
        {"empty": ""},
    ],
)
def test_bad_hints_are_refused(hints: Any) -> None:
    with pytest.raises(ValueError, match="hint"):
        read_hints(hints)


def test_refused_hints_claim_no_path() -> None:
    table = RouteTable()
    with pytest.raises(ValueError, match="hint"):
        add(table, hints={"nope": 1})
    assert table.providers() == []
    assert add(table, hints={"empty": "x"}) == "test.web.gizmos"


def test_hello_omits_topic_hints_without_hints() -> None:
    table = RouteTable()
    add(table)
    assert "topic_hints" not in hinted_hello(table)


def test_hello_lists_only_the_hinted_topics() -> None:
    table = RouteTable()
    add(table, "plain")
    topic = add(table, "shown", hints=FULL)
    hello = hinted_hello(table)
    assert hello["topics"] == ["test.web.plain", topic]
    assert hello["topic_hints"] == {topic: FULL}


def test_title_without_hints_is_sent_as_a_title_hint() -> None:
    table = RouteTable()
    topic = add(table, title="Mobs left")
    assert table.topic_hints() == {topic: {"title": "Mobs left"}}
    assert hinted_hello(table)["topic_hints"] == {topic: {"title": "Mobs left"}}


def test_explicit_hint_title_wins_over_the_title_argument() -> None:
    table = RouteTable()
    topic = add(table, title="Page", hints={"title": "Window"})
    assert table.topic_hints() == {topic: {"title": "Window"}}


def test_no_title_and_no_hints_has_no_topic_hints_entry() -> None:
    table = RouteTable()
    add(table)
    assert table.topic_hints() == {}
    assert "topic_hints" not in hinted_hello(table)


# ---- open_on_first_view (#1101)


@pytest.mark.parametrize("value", [True, False])
def test_open_on_first_view_accepts_a_bool_and_passes_through(value: bool) -> None:
    assert read_hints({"open_on_first_view": value}) == {"open_on_first_view": value}
    table = RouteTable()
    topic = add(table, hints={"open_on_first_view": value})
    assert table.topic_hints() == {topic: {"open_on_first_view": value}}
    assert hinted_hello(table)["topic_hints"] == {topic: {"open_on_first_view": value}}


@pytest.mark.parametrize("value", [1, 0, "yes", "true", [True]])
def test_open_on_first_view_refuses_a_non_bool(value: Any) -> None:
    with pytest.raises(ValueError, match="open_on_first_view must be true or false"):
        read_hints({"open_on_first_view": value})


def test_open_on_first_view_and_open_on_change_cannot_both_be_true() -> None:
    both = {"open_on_change": True, "open_on_first_view": True}
    with pytest.raises(ValueError, match="cannot both be true"):
        read_hints(both)
    table = RouteTable()
    with pytest.raises(ValueError, match="cannot both be true"):
        add(table, hints=both)
    assert table.providers() == []


@pytest.mark.parametrize(
    "hints",
    [
        {"open_on_change": True, "open_on_first_view": False},
        {"open_on_change": False, "open_on_first_view": True},
        {"open_on_change": False, "open_on_first_view": False},
    ],
)
def test_open_on_first_view_with_open_on_change_allows_a_false_side(
    hints: dict[str, bool],
) -> None:
    assert read_hints(hints) == hints
