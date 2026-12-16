"""The view validator and builder (#917)."""

import copy
import json
import re
from typing import Any

import pytest

from bastproxy.libs import webview
from bastproxy.libs.webview import ViewBuilder, ViewError, validate_link, validate_view


def span(text: str = "x", **extra: Any) -> dict[str, Any]:
    return {"text": text, "fg": None, "bg": None, "bold": False, **extra}


def line(text: str = "x", **extra: Any) -> dict[str, Any]:
    return {"spans": [span(text)], **extra}


def table(cells: int = 2, columns: int = 2) -> dict[str, Any]:
    row = {"type": "row", "cells": [[span()] for _ in range(cells)]}
    return {
        "type": "table",
        "columns": [{"id": f"c{i}", "header": [span()]} for i in range(columns)],
        "rows": [row],
    }


def view(*body: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"v": 1, "type": "view", "body": list(body), **extra}


def tab(ident: str = "a", body: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"type": "tab", "id": ident, "label": "A", "body": body or []}


def nested_tabs(levels: int) -> dict[str, Any]:
    node: dict[str, Any] = {"type": "text", "lines": []}
    for _ in range(levels):
        node = {"type": "tabs", "tabs": [tab("a", [node])]}
    return view(node)


def test_valid_views_pass() -> None:
    validate_view(view())
    validate_view(view({"type": "text", "lines": [line()]}, table(), title="t"))
    validate_view(view({"type": "tabs", "tabs": [tab("a"), tab("b-1_x")]}))
    validate_view(view(header=[line(align="center")], footer=[line()]))
    validate_view(
        view(
            {
                "type": "text",
                "lines": [
                    {
                        "spans": [
                            span(italic=True, underline=True, link={"command": "c", "args": ["a"]}),
                            span(link={"command": "c", "args": "a b"}),
                        ]
                    }
                ],
            }
        )
    )


def with_table(**changes: Any) -> dict[str, Any]:
    node = table()
    node.update(changes)
    return view(node)


BAD: list[tuple[str, dict[str, Any] | Any, str]] = [
    ("not an object", [], "view: must be an object"),
    ("version", {**view(), "v": 2}, "v: must be 1"),
    ("version bool", {**view(), "v": True}, "v: must be 1"),
    ("root type", {**view(), "type": "page"}, "type: must be 'view'"),
    ("missing body", {"v": 1, "type": "view"}, "missing body"),
    ("extra key", {**view(), "extra": 1}, "unknown keys extra"),
    ("unknown node", view({"type": "chart"}), "body[0]: unknown node type 'chart'"),
    ("node not object", view("x"), "body[0]: must be an object"),  # type: ignore[arg-type]
    ("newline", view({"type": "text", "lines": [line("a\nb")]}), "must not contain a newline"),
    ("fg range", view({"type": "text", "lines": [{"spans": [span(fg=256)]}]}), "fg"),
    ("fg bool", view({"type": "text", "lines": [{"spans": [span(fg=True)]}]}), "fg"),
    ("bold not bool", view({"type": "text", "lines": [{"spans": [span(bold=1)]}]}), "bold"),
    ("align", view({"type": "text", "lines": [line(align="middle")]}), "align"),
    ("width 0", with_table(columns=[{"id": "a", "header": [], "width": 0}]), "width"),
    ("width 1001", with_table(columns=[{"id": "a", "header": [], "width": 1001}]), "width"),
    ("width bool", with_table(columns=[{"id": "a", "header": [], "width": True}]), "width"),
    ("column id", with_table(columns=[{"id": "A-b", "header": []}]), "columns[0].id"),
    (
        "duplicate column",
        with_table(columns=[{"id": "a", "header": []}] * 2),
        "duplicate column id",
    ),
    (
        "row cells",
        with_table(rows=[{"type": "row", "cells": [[]] * 3}]),
        "body[0].rows[0].cells: 3 cells for 2 columns",
    ),
    (
        "header cells",
        with_table(header={"type": "row", "cells": []}),
        "body[0].header.cells: 0 cells for 2 columns",
    ),
    (
        "footer cells",
        with_table(footer={"type": "row", "cells": [[]]}),
        "body[0].footer.cells: 1 cells for 2 columns",
    ),
    ("row type", with_table(rows=[{"type": "cell", "cells": [[], []]}]), "rows[0].type"),
    (
        "duplicate tab",
        view({"type": "tabs", "tabs": [tab("a"), tab("a")]}),
        "duplicate tab id",
    ),
    (
        "tab id",
        view({"type": "tabs", "tabs": [tab("A B")]}),
        "tabs[0].id",
    ),
    (
        "tab without label",
        view({"type": "tabs", "tabs": [{"type": "tab", "id": "a", "body": []}]}),
        "missing label",
    ),
    (
        "empty link",
        view({"type": "text", "lines": [{"spans": [span(link={"command": ""})]}]}),
        "link.command",
    ),
    (
        "long link",
        view({"type": "text", "lines": [{"spans": [span(link={"command": "c" * 257})]}]}),
        "link.command",
    ),
    (
        "link args",
        view({"type": "text", "lines": [{"spans": [span(link={"command": "c", "args": [1]})]}]}),
        "link.args",
    ),
    (
        "link args type",
        view({"type": "text", "lines": [{"spans": [span(link={"command": "c", "args": 5})]}]}),
        "link.args",
    ),
    ("tuple", view({"type": "text", "lines": ({"spans": []},)}), "lines: must be a list"),
    ("set", view({"type": "text", "lines": [{"spans": {1}}]}), "spans: must be a list"),
    ("key not text", view({"type": "text", "lines": [], 1: 2}), "keys must be text"),  # type: ignore[dict-item]
    ("float", view({"type": "text", "lines": [{"spans": [span(fg=1.5)]}]}), "fg"),
]


@pytest.mark.parametrize(("label", "data", "reason"), BAD, ids=[b[0] for b in BAD])
def test_an_invalid_view_is_refused_with_its_location(label: str, data: Any, reason: str) -> None:
    with pytest.raises(ViewError) as caught:
        validate_view(data)
    assert reason in str(caught.value)


def test_a_tabs_node_may_be_nested_up_to_the_depth_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(webview, "MAX_VIEW_DEPTH", 4)
    # the outer tabs node sits at depth 1, each tab body one level deeper, and the text
    # node inside the innermost tab is one level below its tabs node
    validate_view(nested_tabs(3))
    with pytest.raises(ViewError, match="nested deeper than 4"):
        validate_view(nested_tabs(4))


def test_the_object_count_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(webview, "MAX_VIEW_NODES", 12)
    # the view, the text node, the line and n spans: n + 3 objects
    validate_view(view({"type": "text", "lines": [{"spans": [span()] * 9}]}))
    with pytest.raises(ViewError, match="more than 12 objects"):
        validate_view(view({"type": "text", "lines": [{"spans": [span()] * 10}]}))


def test_the_size_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    node = {"type": "text", "lines": [line("é" * 10)]}
    size = len(json.dumps(view(node), separators=(",", ":"), ensure_ascii=False).encode())
    monkeypatch.setattr(webview, "MAX_VIEW_BYTES", size)
    validate_view(view(node))
    monkeypatch.setattr(webview, "MAX_VIEW_BYTES", size - 1)
    with pytest.raises(ViewError, match="bytes, more than"):
        validate_view(view(node))


def test_a_cyclic_view_is_refused_not_looped() -> None:
    tabs: dict[str, Any] = {"type": "tabs", "tabs": [tab("a")]}
    tabs["tabs"][0]["body"].append(tabs)
    with pytest.raises(ViewError, match="nested deeper"):
        validate_view(view(tabs))


def fake(text: str) -> list[dict[str, Any]]:
    fake.calls.append(text)  # type: ignore[attr-defined]
    return [{"text": text, "fg": 3, "bg": None, "bold": False}]


fake.calls = []  # type: ignore[attr-defined]


@pytest.fixture
def builder() -> ViewBuilder:
    fake.calls.clear()  # type: ignore[attr-defined]
    return ViewBuilder(fake)


def test_the_converter_is_called_once_per_line_and_lines_split(builder: ViewBuilder) -> None:
    node = builder.text("a\nb", "c", "")
    assert fake.calls == ["a", "b", "c", ""]  # type: ignore[attr-defined]
    assert [ln["spans"][0]["text"] for ln in node["lines"]] == ["a", "b", "c", ""]


def test_style_flags_and_link_reach_every_span(builder: ViewBuilder) -> None:
    link = builder.link("go", ["x"])
    node = builder.text("a", "b", bold=True, italic=True, underline=True, link=link, align="right")
    for ln in node["lines"]:
        assert ln["align"] == "right"
        assert ln["spans"][0] | {"text": ""} == span(
            "", fg=3, bold=True, italic=True, underline=True, link=link
        )
    validate_view(builder.view(node))


def test_defaults_add_no_optional_keys(builder: ViewBuilder) -> None:
    assert builder.text("a")["lines"] == [
        {"spans": [{"text": "a", "fg": 3, "bg": None, "bold": False}]}
    ]


def test_view_with_every_builder_method_is_valid(builder: ViewBuilder) -> None:
    columns = [builder.column("a", "A", "right", 10), builder.column("b", [span("B")])]
    rows = [builder.row("1", [span("2")])]
    result = builder.view(
        builder.tabs(
            builder.tab(
                "t1",
                "One",
                builder.table(columns, rows, builder.row("h", "h"), builder.row("f", "f")),
            )
        ),
        title="T",
        header=["head", builder.line("x", "center")],
        footer=["foot"],
    )
    validate_view(result)
    assert result["title"] == "T"


def test_view_refuses_a_bad_align(builder: ViewBuilder) -> None:
    with pytest.raises(ViewError, match="align"):
        builder.view(builder.text("a", align="middle"))


def test_a_newline_in_a_cell_is_refused_by_view(builder: ViewBuilder) -> None:
    table_node = builder.table([builder.column("a", "A")], [builder.row("x\ny")])
    with pytest.raises(ViewError, match="newline"):
        builder.view(table_node)


@pytest.mark.parametrize("where", ["rows", "header", "footer"])
def test_table_checks_the_cell_count(builder: ViewBuilder, where: str) -> None:
    columns = [builder.column("a", "A"), builder.column("b", "B")]
    short = builder.row("x")
    kwargs: dict[str, Any] = {"rows": [builder.row("x", "y")]}
    if where == "rows":
        kwargs["rows"] = [short]
    else:
        kwargs[where] = short
    with pytest.raises(ViewError, match="1 cells for 2 columns"):
        builder.table(columns, **kwargs)


def test_inputs_are_not_mutated(builder: ViewBuilder) -> None:
    link = builder.link("go", ["x"])
    node = builder.text("a", link=link)
    column = builder.column("a", "A")
    row = builder.row("x")
    tab_node = builder.tab("t", "T", node)
    before = copy.deepcopy((link, node, column, row, tab_node))
    result = builder.view(
        tab_node and builder.tabs(tab_node), builder.table([column], [row], row, row)
    )
    result["body"][0]["tabs"][0]["body"][0]["lines"].clear()
    result["body"][1]["rows"][0]["cells"].clear()
    assert (link, node, column, row, tab_node) == before


def count_view(**extra: Any) -> dict[str, Any]:
    return view({"type": "text", "lines": [{"spans": [span(**extra)]}]})


@pytest.mark.parametrize("end", [0, 1780000000, 1780000000.5, webview.MAX_COUNTDOWN_END])
@pytest.mark.parametrize("fmt", [None, *webview.COUNTDOWN_FORMATS])
def test_a_countdown_span_is_valid(end: float, fmt: str | None) -> None:
    extra: dict[str, Any] = {"countdown": end}
    if fmt is not None:
        extra["format"] = fmt
    validate_view(count_view(**extra))


def test_a_countdown_span_is_valid_in_a_table_cell() -> None:
    node = table(1, 1)
    node["rows"][0]["cells"] = [[span(countdown=5, format="mm:ss")]]
    validate_view(view(node))


COUNTDOWN_BAD: list[tuple[str, dict[str, Any], str]] = [
    ("string", {"countdown": "5"}, "countdown"),
    ("bool", {"countdown": True}, "countdown"),
    ("negative", {"countdown": -1}, "countdown"),
    ("nan", {"countdown": float("nan")}, "countdown"),
    ("inf", {"countdown": float("inf")}, "countdown"),
    ("neg inf", {"countdown": float("-inf")}, "countdown"),
    ("above max", {"countdown": webview.MAX_COUNTDOWN_END + 1}, "countdown"),
    ("huge int", {"countdown": 10**400}, "countdown"),
    ("unknown format", {"countdown": 5, "format": "ss"}, "format"),
    ("format not text", {"countdown": 5, "format": 1}, "format"),
    ("format unhashable", {"countdown": 5, "format": ["auto"]}, "format"),
    ("format alone", {"format": "auto"}, "needs countdown"),
]


@pytest.mark.parametrize(
    ("label", "extra", "reason"), COUNTDOWN_BAD, ids=[b[0] for b in COUNTDOWN_BAD]
)
def test_an_invalid_countdown_is_refused(label: str, extra: dict[str, Any], reason: str) -> None:
    with pytest.raises(ViewError, match=reason) as caught:
        validate_view(count_view(**extra))
    assert "body[0].lines[0].spans[0]" in str(caught.value)


def test_the_builder_makes_one_countdown_span(builder: ViewBuilder) -> None:
    result = builder.countdown(
        1780000000,
        "Now",
        format="mm:ss",
        bold=True,
        italic=True,
        underline=True,
        link=builder.link("go", ["x"]),
    )
    assert result == {
        "text": "Now",
        "fg": 3,
        "bg": None,
        "bold": True,
        "italic": True,
        "underline": True,
        "link": {"command": "go", "args": ["x"]},
        "countdown": 1780000000,
        "format": "mm:ss",
    }
    plain = builder.countdown(5.5)
    assert plain["text"] == ""
    assert plain["countdown"] == 5.5
    assert "format" not in plain
    assert "italic" not in plain
    builder.view(builder.text("a"), {"type": "text", "lines": [{"spans": [result, plain]}]})


def test_the_builder_refuses_a_countdown_that_is_not_one_span(builder: ViewBuilder) -> None:
    def two(text: str) -> list[dict[str, Any]]:
        return [span(text), span(text)]

    with pytest.raises(ViewError, match="one span"):
        ViewBuilder(two).countdown(5, "x")


def test_a_builder_view_with_a_bad_countdown_is_refused(builder: ViewBuilder) -> None:
    bad = builder.countdown(-1, "x")
    with pytest.raises(ViewError, match="countdown"):
        builder.view({"type": "text", "lines": [{"spans": [bad]}]})


def test_center_is_sent_only_when_set(builder: ViewBuilder) -> None:
    assert "center" not in builder.view(builder.text("a"))
    assert builder.view(builder.text("a"), center=True)["center"] is True


def test_follow_end_is_sent_only_when_set(builder: ViewBuilder) -> None:
    assert "follow_end" not in builder.view(builder.text("a"))
    assert builder.view(builder.text("a"), follow_end=True)["follow_end"] is True


@pytest.mark.parametrize("value", [True, False])
def test_a_view_accepts_a_boolean_follow_end(value: bool) -> None:
    data = view()
    data["follow_end"] = value
    validate_view(data)


@pytest.mark.parametrize("value", ["yes", 1, None])
def test_a_view_refuses_a_follow_end_that_is_not_a_boolean(value: Any) -> None:
    data = view()
    data["follow_end"] = value
    with pytest.raises(ViewError, match="follow_end"):
        validate_view(data)


@pytest.mark.parametrize("value", [True, False])
def test_a_view_accepts_a_boolean_center(value: bool) -> None:
    data = view()
    data["center"] = value
    validate_view(data)


@pytest.mark.parametrize("value", ["yes", 1, None])
def test_a_view_refuses_a_center_that_is_not_a_boolean(value: Any) -> None:
    data = view()
    data["center"] = value
    with pytest.raises(ViewError, match="center"):
        validate_view(data)


def test_header_rows_is_sent_only_when_set(builder: ViewBuilder) -> None:
    assert "header_rows" not in builder.view(builder.text("a"), header=["h"])
    result = builder.view(builder.text("a"), header=["h"], header_rows=2)
    assert result["header_rows"] == 2


def test_header_rows_is_accepted_with_an_empty_header(builder: ViewBuilder) -> None:
    assert builder.view(builder.text("a"), header=[], header_rows=2)["header_rows"] == 2


def test_a_view_accepts_header_rows_with_a_header() -> None:
    data = view(header=[line()])
    data["header_rows"] = 2
    validate_view(data)


@pytest.mark.parametrize("value", [0, -1, 1.5, "2", True, None])
def test_a_view_refuses_header_rows_that_is_not_a_positive_int(value: Any) -> None:
    data = view(header=[line()])
    data["header_rows"] = value
    with pytest.raises(ViewError, match="header_rows"):
        validate_view(data)


def test_a_view_refuses_header_rows_without_a_header(builder: ViewBuilder) -> None:
    data = view()
    data["header_rows"] = 2
    with pytest.raises(ViewError, match="header_rows"):
        validate_view(data)
    with pytest.raises(ViewError, match="header_rows"):
        builder.view(builder.text("a"), header_rows=2)


# --- window menu (#958) ---


def item(**extra: Any) -> dict[str, Any]:
    return {"label": "Go", "command": "core.web.status", **extra}


MENU_OK: list[tuple[str, list[Any]]] = [
    ("empty", []),
    ("minimal", [item()]),
    ("string args", [item(args="-x")]),
    ("list args", [item(args=["-x", "a b"])]),
    ("checked true", [item(checked=True)]),
    ("checked false", [item(checked=False)]),
    ("max items", [item() for _ in range(webview.MAX_MENU_ITEMS)]),
    ("max label", [item(label="x" * webview.MAX_MENU_LABEL)]),
    ("display only", [{"label": "a"}]),
    ("display only checked", [{"label": "a", "checked": True}]),
    ("window action", [{"label": "a", "window_action": "show"}]),
    ("window flag", [{"label": "a", "window_action": "shade", "window_value": False}]),
    ("window count", [{"label": "a", "window_action": "max_lines", "window_value": 0}]),
    (
        "window count max",
        [{"label": "a", "window_action": "max_tabs", "window_value": webview.MAX_WINDOW_TABS}],
    ),
    ("window position", [{"label": "a", "window_action": "position", "window_value": "top"}]),
]


@pytest.mark.parametrize(("label", "menu"), MENU_OK, ids=[m[0] for m in MENU_OK])
def test_a_valid_menu_passes(label: str, menu: list[Any]) -> None:
    validate_view(view(menu=menu))


def test_a_view_without_a_menu_is_valid() -> None:
    validate_view(view())


MENU_BAD: list[tuple[str, Any, str]] = [
    ("not a list", {"label": "a"}, "menu"),
    ("too many items", [item() for _ in range(webview.MAX_MENU_ITEMS + 1)], "menu"),
    ("item not an object", ["x"], "menu[0]"),
    ("missing label", [{"command": "c"}], "menu[0]"),
    ("args without command", [{"label": "a", "args": "x"}], "menu[0].args"),
    ("empty label", [item(label="")], "menu[0].label"),
    ("long label", [item(label="x" * (webview.MAX_MENU_LABEL + 1))], "menu[0].label"),
    ("non-text label", [item(label=1)], "menu[0].label"),
    ("newline label", [item(label="a\nb")], "menu[0].label"),
    ("empty command", [item(command="")], "menu[0].command"),
    (
        "long command",
        [item(command="c" * (webview.MAX_LINK_COMMAND + 1))],
        "menu[0].command",
    ),
    ("non-text command", [item(command=3)], "menu[0].command"),
    ("bad args", [item(args=3)], "menu[0].args"),
    ("bad args list", [item(args=["a", 1])], "menu[0].args"),
    ("non-bool checked", [item(checked="yes")], "menu[0].checked"),
    ("int checked", [item(checked=1)], "menu[0].checked"),
    ("unknown key", [item(extra=1)], "menu[0]"),
    ("window with command", [item(window_action="show")], "menu[0].command"),
    (
        "window with args",
        [{"label": "a", "window_action": "show", "args": "x"}],
        "menu[0].args",
    ),
    (
        "window with hint",
        [{"label": "a", "window_action": "show", "hint": "x"}],
        "menu[0].hint",
    ),
    (
        "window with prompt",
        [{"label": "a", "window_action": "show", "prompt": []}],
        "menu[0].prompt",
    ),
    (
        "window with checked",
        [{"label": "a", "window_action": "show", "checked": True}],
        "menu[0].checked",
    ),
    ("window value alone", [{"label": "a", "window_value": True}], "menu[0].window_value"),
    ("unknown window action", [{"label": "a", "window_action": "x"}], "menu[0].window_action"),
    ("non-text window action", [{"label": "a", "window_action": 1}], "menu[0].window_action"),
    (
        "value on plain window action",
        [{"label": "a", "window_action": "show", "window_value": True}],
        "menu[0].window_value",
    ),
    (
        "window flag not bool",
        [{"label": "a", "window_action": "lock", "window_value": 1}],
        "menu[0].window_value",
    ),
    (
        "window count missing",
        [{"label": "a", "window_action": "max_lines"}],
        "menu[0].window_value",
    ),
    (
        "window count bool",
        [{"label": "a", "window_action": "max_lines", "window_value": True}],
        "menu[0].window_value",
    ),
    (
        "window count over",
        [{"label": "a", "window_action": "max_tabs", "window_value": webview.MAX_WINDOW_TABS + 1}],
        "menu[0].window_value",
    ),
    (
        "window bad position",
        [{"label": "a", "window_action": "position", "window_value": "middle"}],
        "menu[0].window_value",
    ),
]


@pytest.mark.parametrize(("label", "menu", "where"), MENU_BAD, ids=[m[0] for m in MENU_BAD])
def test_an_invalid_menu_is_refused_with_its_location(label: str, menu: Any, where: str) -> None:
    with pytest.raises(ViewError, match=re.escape(where)):
        validate_view(view(menu=menu))


def test_the_menu_item_builder_makes_the_item_shapes(builder: ViewBuilder) -> None:
    assert builder.menu_item("Go", "core.web.status") == {
        "label": "Go",
        "command": "core.web.status",
    }
    assert builder.menu_item("Go", "c", ["-x"], True) == {
        "label": "Go",
        "command": "c",
        "args": ["-x"],
        "checked": True,
    }
    assert builder.menu_item("Go", "c", "-x", False)["checked"] is False
    assert "checked" not in builder.menu_item("Go", "c", "-x")


def test_view_sends_a_menu_only_when_given(builder: ViewBuilder) -> None:
    assert "menu" not in builder.view(builder.text("a"))
    assert builder.view(builder.text("a"), menu=[])["menu"] == []
    result = builder.view(builder.text("a"), menu=[builder.menu_item("Go", "c")])
    assert result["menu"] == [{"label": "Go", "command": "c"}]


def test_the_menu_is_not_mutated_or_shared(builder: ViewBuilder) -> None:
    menu = [builder.menu_item("Go", "c", ["a"])]
    before = copy.deepcopy(menu)
    result = builder.view(builder.text("a"), menu=menu)
    assert menu == before
    result["menu"][0]["args"].append("b")
    assert menu == before


def test_view_refuses_a_bad_menu_item(builder: ViewBuilder) -> None:
    with pytest.raises(ViewError, match="menu"):
        builder.view(builder.text("a"), menu=[builder.menu_item("", "c")])


# --- title badge and display-only menu items (#969) ---


def badge_span(**extra: Any) -> dict[str, Any]:
    return {"text": "NOEXP", "fg": 9, "bg": None, "bold": True, **extra}


BADGE_OK: list[tuple[str, Any]] = [
    ("empty", []),
    ("one span", [badge_span()]),
    ("two spans", [badge_span(), badge_span(fg=None, bold=False)]),
]

BADGE_BAD: list[tuple[str, Any, str]] = [
    ("not a list", "NOEXP", "badge"),
    ("span not an object", ["x"], "badge[0]"),
    ("link", [badge_span(link={"command": "c"})], "badge[0]"),
    ("italic", [badge_span(italic=True)], "badge[0]"),
    ("underline", [badge_span(underline=True)], "badge[0]"),
    ("countdown", [badge_span(countdown=5)], "badge[0]"),
    ("format", [badge_span(format="auto")], "badge[0]"),
    ("newline", [badge_span(text="a\nb")], "badge[0].text"),
    ("bad colour", [badge_span(fg=256)], "badge[0].fg"),
    ("missing bold", [{"text": "a", "fg": None, "bg": None}], "badge[0]"),
]


@pytest.mark.parametrize(("label", "badge"), BADGE_OK, ids=[b[0] for b in BADGE_OK])
def test_a_valid_badge_passes(label: str, badge: Any) -> None:
    validate_view(view(badge=badge))


@pytest.mark.parametrize(("label", "badge", "where"), BADGE_BAD, ids=[b[0] for b in BADGE_BAD])
def test_an_invalid_badge_is_refused_with_its_location(label: str, badge: Any, where: str) -> None:
    with pytest.raises(ViewError, match=re.escape(where)):
        validate_view(view(badge=badge))


def test_view_builds_a_badge_from_colour_codes(builder: ViewBuilder) -> None:
    result = builder.view(builder.text("a"), badge="@RNOEXP")
    validate_view(result)
    assert result["badge"] == [
        {key: span[key] for key in ("text", "fg", "bg", "bold")}
        for span in builder.spans("@RNOEXP")
    ]
    red = ViewBuilder(lambda text: [{"text": text[2:], "fg": 9, "bg": None, "bold": False}])
    assert red.view(red.text("a"), badge="@RNOEXP")["badge"] == [
        {"text": "NOEXP", "fg": 9, "bg": None, "bold": False}
    ]


def test_view_sends_no_badge_when_missing_none_or_empty(builder: ViewBuilder) -> None:
    assert "badge" not in builder.view(builder.text("a"))
    assert "badge" not in builder.view(builder.text("a"), badge=None)
    assert "badge" not in builder.view(builder.text("a"), badge="")


def test_a_display_only_menu_item_has_no_command(builder: ViewBuilder) -> None:
    assert builder.menu_item("Noexp is on", checked=True) == {
        "label": "Noexp is on",
        "checked": True,
    }
    assert builder.menu_item("Info") == {"label": "Info"}
    validate_view(builder.view(builder.text("a"), menu=[builder.menu_item("x", checked=True)]))


def test_the_menu_item_builder_refuses_args_without_a_command(builder: ViewBuilder) -> None:
    with pytest.raises(ViewError, match=re.escape("args")):
        builder.menu_item("Go", args=["-x"])


# --- link hints (#976) ---


def test_a_link_and_a_menu_item_accept_a_hint() -> None:
    link = {"command": "x.goto", "hint": "#bp.x.goto 1"}
    validate_view(view({"type": "text", "lines": [{"spans": [span(link=link)]}]}))
    validate_view(view(menu=[item(hint="#bp.core.web.status")]))
    validate_view(view(menu=[item(hint="x" * webview.MAX_LINK_HINT)]))


@pytest.mark.parametrize(
    "hint",
    [
        pytest.param(5, id="int"),
        pytest.param("", id="empty"),
        pytest.param("a\nb", id="newline"),
        pytest.param("a\rb", id="carriage-return"),
        pytest.param("x" * (webview.MAX_LINK_HINT + 1), id="too-long"),
    ],
)
def test_a_bad_hint_is_refused(hint: Any) -> None:
    link = {"command": "x.goto", "hint": hint}
    with pytest.raises(ViewError, match="hint"):
        validate_view(view({"type": "text", "lines": [{"spans": [span(link=link)]}]}))
    with pytest.raises(ViewError, match="hint"):
        validate_view(view(menu=[item(hint=hint)]))


def test_a_menu_hint_needs_a_command() -> None:
    with pytest.raises(ViewError, match="needs command"):
        validate_view(view(menu=[{"label": "a", "hint": "#bp.x"}]))


def test_the_builder_never_sets_a_hint() -> None:
    builder = ViewBuilder(lambda text: [span(text)])
    built = builder.view(
        builder.text("x", link={"command": "a.b", "args": "1"}),
        menu=[builder.menu_item("Go", "a.b", ["1"])],
    )
    assert "hint" not in json.dumps(built)


# --- details and copy (#1020) ---


def details(*body: dict[str, Any], summary: Any = None, **extra: Any) -> dict[str, Any]:
    return {
        "type": "details",
        "summary": line("s") if summary is None else summary,
        "body": list(body),
        **extra,
    }


def nested_details(levels: int) -> dict[str, Any]:
    node: dict[str, Any] = {"type": "text", "lines": []}
    for _ in range(levels):
        node = details(node)
    return view(node)


def copy_view(**extra: Any) -> dict[str, Any]:
    return view({"type": "text", "lines": [{"spans": [span(**extra)]}]})


DETAILS_OK: list[tuple[str, dict[str, Any]]] = [
    ("minimal", view(details())),
    ("open", view(details(open=True))),
    ("closed", view(details(open=False))),
    ("with body", view(details({"type": "text", "lines": [line()]}, table()))),
    ("nested", view(details(details(details())))),
    ("in a tab", view({"type": "tabs", "tabs": [tab("a", [details(open=True)])]})),
    ("tabs in details", view(details({"type": "tabs", "tabs": [tab("a", [details()])]}))),
    ("aligned summary", view(details(summary=line("s", align="right")))),
]

_NO_SUMMARY = {"type": "details", "body": []}
_NO_BODY = {"type": "details", "summary": line()}

DETAILS_BAD: list[tuple[str, dict[str, Any], str]] = [
    ("missing summary", view(_NO_SUMMARY), "missing summary"),
    ("missing body", view(_NO_BODY), "missing body"),
    ("extra key", view(details(title="x")), "unknown keys title"),
    ("summary text", view(details(summary="s")), "body[0].summary: must be an object"),
    ("summary no spans", view(details(summary={})), "summary: missing spans"),
    ("summary extra", view(details(summary={"spans": [], "x": 1})), "unknown keys x"),
    ("summary bad span", view(details(summary={"spans": [{"text": "x"}]})), "missing fg"),
    ("summary newline", view(details(summary=line("a\nb"))), "newline"),
    ("summary bad align", view(details(summary=line(align="mid"))), "summary.align"),
    ("body not list", view({**details(), "body": {}}), "body[0].body: must be a list"),
    ("body bad node", view(details({"type": "nope"})), "unknown node type"),
    ("body item not object", view({**details(), "body": ["x"]}), "must be an object"),
    ("open text", view(details(open="yes")), "open: must be true or false"),
    ("open number", view(details(open=1)), "open: must be true or false"),
]


@pytest.mark.parametrize(("label", "data"), DETAILS_OK, ids=[b[0] for b in DETAILS_OK])
def test_a_valid_details_node_passes(label: str, data: dict[str, Any]) -> None:
    validate_view(data)


@pytest.mark.parametrize(("label", "data", "where"), DETAILS_BAD, ids=[b[0] for b in DETAILS_BAD])
def test_an_invalid_details_node_is_refused_with_its_location(
    label: str, data: dict[str, Any], where: str
) -> None:
    with pytest.raises(ViewError) as caught:
        validate_view(data)
    assert where in str(caught.value)


def test_a_details_body_is_walked_one_level_deeper(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(webview, "MAX_VIEW_DEPTH", 4)
    # details at depths 1, 2 and 3 hold a text node at depth 4
    validate_view(nested_details(3))
    with pytest.raises(ViewError, match="nested deeper than 4"):
        validate_view(nested_details(4))


def test_a_cyclic_details_is_refused_not_looped() -> None:
    node = details()
    node["body"].append(node)
    with pytest.raises(ViewError, match="nested deeper"):
        validate_view(view(node))


def test_the_details_body_is_checked_inside() -> None:
    bad = details(table(cells=1, columns=2))
    with pytest.raises(ViewError, match=r"body\[0\]\.body\[0\]\.rows\[0\]\.cells"):
        validate_view(view(bad))


COPY_OK: list[tuple[str, str]] = [
    ("one char", "x"),
    ("max length", "x" * webview.MAX_COPY_TEXT),
    ("newline", "a\nb\n"),
    ("non-ascii", "héllo \u2603 \U0001f600"),
    ("spaces", "  a  "),
    ("next line char", "a\u2028b"),
]

COPY_BAD: list[tuple[str, dict[str, Any], str]] = [
    ("empty", {"copy": ""}, "copy"),
    ("too long", {"copy": "x" * (webview.MAX_COPY_TEXT + 1)}, "copy"),
    ("not text", {"copy": 5}, "copy"),
    ("none", {"copy": None}, "copy"),
    ("list", {"copy": ["a"]}, "copy"),
    ("tab", {"copy": "a\tb"}, "copy"),
    ("carriage return", {"copy": "a\rb"}, "copy"),
    ("nul", {"copy": "a\x00b"}, "copy"),
    ("escape", {"copy": "a\x1bb"}, "copy"),
    ("delete", {"copy": "a\x7fb"}, "copy"),
    ("c1", {"copy": "a\x85b"}, "copy"),
    ("with link", {"copy": "x", "link": {"command": "a.b"}}, "not allowed with link"),
]


@pytest.mark.parametrize(("label", "copy_text"), COPY_OK, ids=[b[0] for b in COPY_OK])
def test_a_valid_copy_span_passes(label: str, copy_text: str) -> None:
    validate_view(copy_view(copy=copy_text))


@pytest.mark.parametrize(("label", "extra", "where"), COPY_BAD, ids=[b[0] for b in COPY_BAD])
def test_an_invalid_copy_span_is_refused_with_its_location(
    label: str, extra: dict[str, Any], where: str
) -> None:
    with pytest.raises(ViewError) as caught:
        validate_view(copy_view(**extra))
    assert where in str(caught.value)
    assert "body[0].lines[0].spans[0].copy" in str(caught.value)


def test_a_copy_span_is_valid_with_a_countdown_and_in_a_table_cell() -> None:
    validate_view(copy_view(copy="x", countdown=100, format="auto"))
    cell = {"type": "row", "cells": [[span(copy="x")], [span()]]}
    node = table()
    node["rows"] = [cell]
    validate_view(view(node))


def test_a_badge_refuses_copy() -> None:
    with pytest.raises(ViewError, match="unknown keys copy"):
        validate_view(view(badge=[span(copy="x")]))


def test_the_builder_makes_a_details_node(builder: ViewBuilder) -> None:
    inner = builder.text("body")
    node = builder.details("head", inner)
    assert node == {
        "type": "details",
        "summary": builder.line("head"),
        "body": [inner],
    }
    assert "open" not in node
    assert builder.details("head", open=True)["open"] is True
    assert builder.details(builder.line("x", "center"))["summary"]["align"] == "center"
    assert builder.details("head")["body"] == []
    validate_view(builder.view(builder.details("a", builder.details("b", inner), open=True)))


def test_the_builder_details_does_not_share_or_mutate_its_inputs(builder: ViewBuilder) -> None:
    inner = builder.text("body")
    summary = builder.line("head")
    before = copy.deepcopy((inner, summary))
    node = builder.details(summary, inner)
    node["body"][0]["lines"][0]["spans"][0]["text"] = "changed"
    node["summary"]["spans"][0]["text"] = "changed"
    assert (inner, summary) == before


def test_the_builder_puts_copy_on_every_span_kind(builder: ViewBuilder) -> None:
    assert builder.spans("a", copy="c")[0]["copy"] == "c"
    assert builder.line("a", copy="c")["spans"][0]["copy"] == "c"
    node = builder.text("a", "b", copy="c")
    assert [ln["spans"][0]["copy"] for ln in node["lines"]] == ["c", "c"]
    assert builder.countdown(5, "t", copy="c")["copy"] == "c"
    assert "copy" not in builder.spans("a")[0]
    validate_view(builder.view(node, builder.details(builder.line("s", copy="c"))))


def test_the_builder_refuses_link_with_copy(builder: ViewBuilder) -> None:
    link = builder.link("a.b")
    with pytest.raises(ViewError, match="not allowed with link"):
        builder.spans("a", link=link, copy="c")
    with pytest.raises(ViewError, match="not allowed with link"):
        builder.text("a", link=link, copy="c")
    with pytest.raises(ViewError, match="not allowed with link"):
        builder.countdown(5, "a", link=link, copy="c")


def test_the_builder_refuses_a_bad_copy_in_a_view(builder: ViewBuilder) -> None:
    with pytest.raises(ViewError, match="copy"):
        builder.view(builder.text("a", copy=""))
    with pytest.raises(ViewError, match="copy"):
        builder.view(builder.text("a", copy="a\x00"))


# --- tab selected and span labels (#1043) ---


def tabs_view(**changes: Any) -> dict[str, Any]:
    node: dict[str, Any] = {"type": "tabs", "tabs": [tab("a"), tab("b")]}
    node.update(changes)
    return view(node)


def labelled(label: Any) -> dict[str, Any]:
    return view({"type": "tabs", "tabs": [{**tab("a"), "label": label}]})


TABS_OK: list[tuple[str, dict[str, Any]]] = [
    ("no selected", tabs_view()),
    ("selected first", tabs_view(selected="a")),
    ("selected second", tabs_view(selected="b")),
    ("span label", labelled([span(text="Quest: ", fg=2), span(text="12m", bold=True)])),
    ("span label with a link", labelled([span(link={"command": "c"})])),
]

TABS_BAD: list[tuple[str, dict[str, Any], str]] = [
    ("selected unknown", tabs_view(selected="z"), "selected"),
    ("selected empty", tabs_view(selected=""), "selected"),
    ("selected number", tabs_view(selected=1), "selected"),
    ("selected none", tabs_view(selected=None), "selected"),
    ("selected without tabs", view({"type": "tabs", "tabs": [], "selected": "a"}), "selected"),
    ("empty span label", labelled([]), "label"),
    ("number label", labelled(5), "label"),
    ("empty text label", labelled(""), "label"),
    ("span label bad span", labelled([{"text": "x"}]), "label[0]"),
    ("span label newline", labelled([span(text="a\nb")]), "label[0].text"),
    ("span label not spans", labelled(["x"]), "label[0]"),
]


@pytest.mark.parametrize(("label", "data"), TABS_OK, ids=[b[0] for b in TABS_OK])
def test_a_valid_tabs_view_passes(label: str, data: dict[str, Any]) -> None:
    validate_view(data)


@pytest.mark.parametrize(("label", "data", "where"), TABS_BAD, ids=[b[0] for b in TABS_BAD])
def test_an_invalid_tabs_view_is_refused(label: str, data: dict[str, Any], where: str) -> None:
    with pytest.raises(ViewError, match=re.escape(where)):
        validate_view(data)


def test_the_builder_sends_selected_only_when_set(builder: ViewBuilder) -> None:
    assert "selected" not in builder.tabs(builder.tab("a", "A"))
    assert builder.tabs(builder.tab("a", "A"), selected="a")["selected"] == "a"


def test_the_builder_keeps_a_string_label_and_copies_span_labels(builder: ViewBuilder) -> None:
    assert builder.tab("a", "A")["label"] == "A"
    spans = builder.spans("@RHot")
    made = builder.tab("a", spans)
    assert made["label"] == spans
    assert made["label"] is not spans


def test_the_builder_refuses_a_selected_that_names_no_tab(builder: ViewBuilder) -> None:
    node = builder.tabs(builder.tab("a", "A"), selected="b")
    with pytest.raises(ViewError, match="selected"):
        builder.view(node)


def test_the_builder_accepts_span_labels_and_selected(builder: ViewBuilder) -> None:
    node = builder.tabs(builder.tab("a", builder.spans("@RHot")), selected="a")
    assert builder.view(node)["body"][0]["selected"] == "a"


# --- span tooltip (#1060) ---

TOOLTIP_OK: list[tuple[str, str]] = [
    ("one char", "x"),
    ("max length", "x" * webview.MAX_TOOLTIP_TEXT),
    ("newline", "a\nb\n"),
    ("non-ascii", "héllo ☃ \U0001f600"),
]

TOOLTIP_BAD: list[tuple[str, dict[str, Any]]] = [
    ("empty", {"tooltip": ""}),
    ("too long", {"tooltip": "x" * (webview.MAX_TOOLTIP_TEXT + 1)}),
    ("not text", {"tooltip": 5}),
    ("none", {"tooltip": None}),
    ("list", {"tooltip": ["a"]}),
    ("tab", {"tooltip": "a\tb"}),
    ("carriage return", {"tooltip": "a\rb"}),
    ("nul", {"tooltip": "a\x00b"}),
    ("escape", {"tooltip": "a\x1bb"}),
    ("delete", {"tooltip": "a\x7fb"}),
    ("c1", {"tooltip": "a\x85b"}),
]


@pytest.mark.parametrize(("label", "text"), TOOLTIP_OK, ids=[b[0] for b in TOOLTIP_OK])
def test_a_valid_tooltip_span_passes(label: str, text: str) -> None:
    validate_view(copy_view(tooltip=text))


@pytest.mark.parametrize(("label", "extra"), TOOLTIP_BAD, ids=[b[0] for b in TOOLTIP_BAD])
def test_an_invalid_tooltip_is_refused_with_its_location(label: str, extra: dict[str, Any]) -> None:
    with pytest.raises(ViewError) as caught:
        validate_view(copy_view(**extra))
    assert "body[0].lines[0].spans[0].tooltip" in str(caught.value)


def test_a_tooltip_goes_with_link_copy_and_countdown() -> None:
    validate_view(copy_view(tooltip="t", link={"command": "a.b"}))
    validate_view(copy_view(tooltip="t", copy="x"))
    validate_view(copy_view(tooltip="t", countdown=100, format="auto"))


def test_a_tooltip_is_valid_in_a_table_header_and_a_row_cell() -> None:
    node = table()
    node["rows"] = [{"type": "row", "cells": [[span(tooltip="r")], [span()]]}]
    node["header"] = {"type": "row", "cells": [[span(tooltip="h")], [span()]]}
    validate_view(view(node))


def test_a_badge_refuses_tooltip() -> None:
    with pytest.raises(ViewError, match="unknown keys tooltip"):
        validate_view(view(badge=[span(tooltip="x")]))


def test_the_builder_puts_tooltip_on_every_span_kind(builder: ViewBuilder) -> None:
    assert builder.spans("a", tooltip="c")[0]["tooltip"] == "c"
    assert builder.line("a", tooltip="c")["spans"][0]["tooltip"] == "c"
    node = builder.text("a", "b", tooltip="c")
    assert [ln["spans"][0]["tooltip"] for ln in node["lines"]] == ["c", "c"]
    assert builder.countdown(5, "t", tooltip="c")["tooltip"] == "c"
    assert "tooltip" not in builder.spans("a")[0]
    link = builder.link("a.b")
    assert builder.spans("a", link=link, tooltip="c")[0]["tooltip"] == "c"
    validate_view(builder.view(node))


def test_the_builder_refuses_a_bad_tooltip(builder: ViewBuilder) -> None:
    with pytest.raises(ViewError, match="tooltip"):
        builder.spans("a", tooltip="")
    with pytest.raises(ViewError, match="tooltip"):
        builder.text("a", tooltip="a\tb")


def _tab(ident: str, *body: dict[str, Any]) -> dict[str, Any]:
    return {"type": "tab", "id": ident, "label": ident, "body": list(body)}


def _view(*body: dict[str, Any]) -> dict[str, Any]:
    return {"v": 1, "type": "view", "body": list(body)}


def test_tab_ids_lists_the_tabs_of_a_flat_node() -> None:
    node = {"type": "tabs", "tabs": [_tab("a"), _tab("b-1")]}
    assert webview.tab_ids(_view(node)) == frozenset({"a", "b-1"})


def test_tab_ids_walks_nested_tabs_and_details() -> None:
    inner = {"type": "tabs", "tabs": [_tab("inner")]}
    details = {"type": "details", "summary": {"spans": []}, "body": [inner]}
    outer = {"type": "tabs", "tabs": [_tab("outer", details), _tab("other")]}
    assert webview.tab_ids(_view(outer)) == frozenset({"outer", "other", "inner"})


def test_tab_ids_is_empty_without_tabs() -> None:
    assert webview.tab_ids(_view({"type": "text", "lines": []})) == frozenset()


@pytest.mark.parametrize("value", [None, 5, "x", [], {}, {"body": 3}, {"body": [None, 4]}])
def test_tab_ids_is_safe_on_anything_that_is_not_a_view(value: Any) -> None:
    assert webview.tab_ids(value) == frozenset()


# --- submenus (#1068) ---


def sub(**extra: Any) -> dict[str, Any]:
    return {"label": "More", "items": [item()], **extra}


def sub_of(count: int) -> dict[str, Any]:
    return {"label": "More", "items": [item() for _ in range(count)]}


SUBMENU_OK: list[tuple[str, list[Any]]] = [
    ("submenu", [sub()]),
    ("beside items", [item(), sub(), {"label": "a"}]),
    ("inner display only", [{"label": "More", "items": [{"label": "a", "checked": True}]}]),
    (
        "inner args and hint",
        [{"label": "More", "items": [item(args=["-x"], hint="#bp.core.web.status -x")]}],
    ),
    ("max total", [sub_of(webview.MAX_MENU_ITEMS - 1)]),
    (
        "max total split",
        [item() for _ in range(webview.MAX_MENU_ITEMS - 2)] + [sub_of(1)],
    ),
    ("max label", [sub(label="x" * webview.MAX_MENU_LABEL)]),
    ("inner window action", [sub(items=[{"label": "a", "window_action": "toggle"}])]),
]


@pytest.mark.parametrize(("label", "menu"), SUBMENU_OK, ids=[m[0] for m in SUBMENU_OK])
def test_a_valid_submenu_passes(label: str, menu: list[Any]) -> None:
    validate_view(view(menu=menu))


SUBMENU_BAD: list[tuple[str, Any, str]] = [
    ("items not a list", [sub(items={"label": "a"})], "menu[0].items"),
    ("empty items", [sub(items=[])], "menu[0].items"),
    ("nested items", [sub(items=[sub()])], "menu[0].items[0]"),
    ("with command", [sub(command="c")], "menu[0].command"),
    ("with args", [sub(args="x")], "menu[0].args"),
    ("with hint", [sub(hint="x")], "menu[0].hint"),
    ("with checked", [sub(checked=True)], "menu[0].checked"),
    ("with window action", [sub(window_action="show")], "menu[0].window_action"),
    ("with window value", [sub(window_value=True)], "menu[0].window_value"),
    ("inner not an object", [sub(items=["x"])], "menu[0].items[0]"),
    ("inner bad label", [sub(items=[item(label="")])], "menu[0].items[0].label"),
    (
        "inner args without command",
        [sub(items=[{"label": "a", "args": "x"}])],
        "menu[0].items[0].args",
    ),
    ("inner bad checked", [sub(items=[item(checked="yes")])], "menu[0].items[0].checked"),
    ("inner unknown key", [sub(items=[item(extra=1)])], "menu[0].items[0]"),
    ("submenu too long", [sub_of(webview.MAX_MENU_ITEMS)], "menu[0].items"),
    ("too many in total", [sub_of(16), sub_of(15)], "menu"),
    ("too many split", [item() for _ in range(webview.MAX_MENU_ITEMS - 1)] + [sub()], "menu"),
    ("submenu bad label", [sub(label="")], "menu[0].label"),
    (
        "inner bad window value",
        [sub(items=[{"label": "a", "window_action": "show", "window_value": 1}])],
        "menu[0].items[0].window_value",
    ),
]


@pytest.mark.parametrize(("label", "menu", "where"), SUBMENU_BAD, ids=[m[0] for m in SUBMENU_BAD])
def test_an_invalid_submenu_is_refused_with_its_location(label: str, menu: Any, where: str) -> None:
    with pytest.raises(ViewError, match=re.escape(where)):
        validate_view(view(menu=menu))


def test_too_many_items_in_total_say_so() -> None:
    with pytest.raises(ViewError, match="counting those in submenus"):
        validate_view(view(menu=[sub_of(16), sub_of(15)]))


def test_the_menu_item_builder_makes_a_submenu(builder: ViewBuilder) -> None:
    inner = [builder.menu_item("A", "c", ["x"], checked=True), builder.menu_item("B")]
    assert builder.menu_item("More", items=inner) == {"label": "More", "items": inner}


def test_the_submenu_builder_copies_its_items(builder: ViewBuilder) -> None:
    inner = [builder.menu_item("A", "c", ["x"])]
    result = builder.menu_item("More", items=inner)
    result["items"][0]["args"].append("y")
    assert inner == [{"label": "A", "command": "c", "args": ["x"]}]


@pytest.mark.parametrize(
    "extra",
    [{"command": "c"}, {"args": "x"}, {"checked": True}],
    ids=["command", "args", "checked"],
)
def test_the_submenu_builder_refuses_items_with_a_leaf_field(
    builder: ViewBuilder, extra: dict[str, Any]
) -> None:
    with pytest.raises(ViewError, match=r"menu_item\.items"):
        builder.menu_item("More", items=[builder.menu_item("A")], **extra)


def test_view_refuses_an_empty_or_nested_submenu(builder: ViewBuilder) -> None:
    with pytest.raises(ViewError, match=re.escape("menu[0].items")):
        builder.view(builder.text("a"), menu=[builder.menu_item("More", items=[])])
    nested = builder.menu_item(
        "More", items=[builder.menu_item("In", items=[builder.menu_item("A")])]
    )
    with pytest.raises(ViewError, match=re.escape("menu[0].items[0]")):
        builder.view(builder.text("a"), menu=[nested])


def test_a_builder_submenu_passes_validation(builder: ViewBuilder) -> None:
    menu = [builder.menu_item("More", items=[builder.menu_item("A", "c", checked=False)])]
    validate_view(builder.view(builder.text("a"), menu=menu))


# --- prompts (#1069) ---


def pf(name: Any = "who", label: Any = "Who", **extra: Any) -> dict[str, Any]:
    return {"name": name, "label": label, **extra}


def prompt_views(prompt: Any) -> list[tuple[str, dict[str, Any]]]:
    """The same prompt on a span link, a menu leaf item and a leaf item inside a submenu."""
    link = {"command": "x.goto", "prompt": prompt}
    return [
        ("span link", view({"type": "text", "lines": [{"spans": [span(link=link)]}]})),
        ("menu leaf", view(menu=[item(prompt=prompt)])),
        ("submenu leaf", view(menu=[{"label": "More", "items": [item(prompt=prompt)]}])),
    ]


CHOICES: list[dict[str, str]] = [
    {"value": "a", "label": "A"},
    {"value": "b", "label": "B"},
]


def many_choices(count: int) -> list[dict[str, str]]:
    return [{"value": f"v{i}", "label": f"L{i}"} for i in range(count)]


PROMPT_OK: list[tuple[str, list[Any]]] = [
    ("one field", [pf()]),
    ("four fields", [pf(f"n{i}", f"L{i}") for i in range(4)]),
    ("every key", [pf(placeholder="p", default="d", required=True)]),
    ("optional last", [pf("a", "A"), pf("b", "B", required=False)]),
    ("all optional", [pf("a", "A", required=False), pf("b", "B", required=False)]),
    ("max name", [pf("n" * webview.MAX_PROMPT_NAME)]),
    ("max label", [pf(label="l" * webview.MAX_PROMPT_TEXT)]),
    ("max placeholder", [pf(placeholder="p" * webview.MAX_PROMPT_TEXT)]),
    ("max default", [pf(default="d" * webview.MAX_PROMPT_TEXT)]),
    ("choices", [pf(choices=CHOICES)]),
    ("choices with default", [pf(choices=CHOICES, default="b")]),
    ("one choice", [pf(choices=CHOICES[:1])]),
    ("max choices", [pf(choices=many_choices(webview.MAX_PROMPT_CHOICES))]),
    (
        "max choice text",
        [
            pf(
                choices=[
                    {
                        "value": "v" * webview.MAX_PROMPT_TEXT,
                        "label": "l" * webview.MAX_PROMPT_TEXT,
                    }
                ],
                default="v" * webview.MAX_PROMPT_TEXT,
            )
        ],
    ),
    ("choice fill", [pf(choices=[{"value": "a", "label": "A", "fill": "first"}])]),
    ("choice empty fill", [pf(choices=[{"value": "a", "label": "A", "fill": ""}])]),
    ("choice number fill", [pf(choices=[{"value": "a", "label": "A", "fill": "3"}])]),
    (
        "choice max fill",
        [pf(choices=[{"value": "a", "label": "A", "fill": "f" * webview.MAX_PROMPT_TEXT}])],
    ),
    ("default_from", [pf("tab", "Tab", choices=CHOICES), pf("name", "Name", default_from="tab")]),
    (
        "default_from optional",
        [pf("tab", "Tab", choices=CHOICES), pf("name", "Name", required=False, default_from="tab")],
    ),
    (
        "default_from skipping a field",
        [
            pf("tab", "Tab", choices=CHOICES),
            pf("mid", "Mid"),
            pf("name", "Name", default_from="tab"),
        ],
    ),
    (
        "default_from max name",
        [
            pf("n" * webview.MAX_PROMPT_NAME, "Tab", choices=CHOICES),
            pf("name", "Name", default_from="n" * webview.MAX_PROMPT_NAME),
        ],
    ),
]

PROMPT_BAD: list[tuple[str, Any]] = [
    ("not a list", {"name": "a", "label": "A"}),
    ("empty", []),
    ("five fields", [pf(f"n{i}", f"L{i}") for i in range(5)]),
    ("field not an object", ["a"]),
    ("missing name", [{"label": "A"}]),
    ("missing label", [{"name": "a"}]),
    ("empty name", [pf("")]),
    ("empty label", [pf(label="")]),
    ("unknown key", [pf(extra=1)]),
    ("long name", [pf("n" * (webview.MAX_PROMPT_NAME + 1))]),
    ("long label", [pf(label="l" * (webview.MAX_PROMPT_TEXT + 1))]),
    ("long placeholder", [pf(placeholder="p" * (webview.MAX_PROMPT_TEXT + 1))]),
    ("long default", [pf(default="d" * (webview.MAX_PROMPT_TEXT + 1))]),
    ("newline in name", [pf("a\nb")]),
    ("newline in label", [pf(label="a\nb")]),
    ("newline in placeholder", [pf(placeholder="a\nb")]),
    ("newline in default", [pf(default="a\rb")]),
    ("name not text", [pf(5)]),
    ("label not text", [pf(label=5)]),
    ("default not text", [pf(default=5)]),
    ("required not a bool", [pf(required="yes")]),
    ("required is 1", [pf(required=1)]),
    ("duplicate name", [pf("a", "A"), pf("a", "B")]),
    ("required after optional", [pf("a", "A", required=False), pf("b", "B")]),
    ("empty choices", [pf(choices=[])]),
    ("too many choices", [pf(choices=many_choices(webview.MAX_PROMPT_CHOICES + 1))]),
    ("choices not a list", [pf(choices={"value": "a", "label": "A"})]),
    ("choice not an object", [pf(choices=["a"])]),
    ("choice missing value", [pf(choices=[{"label": "A"}])]),
    ("choice missing label", [pf(choices=[{"value": "a"}])]),
    ("choice unknown key", [pf(choices=[{"value": "a", "label": "A", "x": 1}])]),
    ("choice empty value", [pf(choices=[{"value": "", "label": "A"}])]),
    ("choice empty label", [pf(choices=[{"value": "a", "label": ""}])]),
    (
        "choice long value",
        [pf(choices=[{"value": "v" * (webview.MAX_PROMPT_TEXT + 1), "label": "A"}])],
    ),
    (
        "choice long label",
        [pf(choices=[{"value": "a", "label": "l" * (webview.MAX_PROMPT_TEXT + 1)}])],
    ),
    ("choice newline in value", [pf(choices=[{"value": "a\nb", "label": "A"}])]),
    ("choice newline in label", [pf(choices=[{"value": "a", "label": "a\rb"}])]),
    ("choice value not text", [pf(choices=[{"value": 5, "label": "A"}])]),
    ("choice label not text", [pf(choices=[{"value": "a", "label": 5}])]),
    (
        "duplicate choice value",
        [pf(choices=[{"value": "a", "label": "A"}, {"value": "a", "label": "B"}])],
    ),
    ("default not a choice", [pf(choices=CHOICES, default="z")]),
    ("default_selected_tab without choices", [pf(default_selected_tab=True)]),
    ("default_selected_tab false without choices", [pf(default_selected_tab=False)]),
    ("default_selected_tab not a bool", [pf(choices=CHOICES, default_selected_tab="yes")]),
    ("fill not text", [pf(choices=[{"value": "a", "label": "A", "fill": 5}])]),
    (
        "fill too long",
        [pf(choices=[{"value": "a", "label": "A", "fill": "f" * (webview.MAX_PROMPT_TEXT + 1)}])],
    ),
    ("fill newline", [pf(choices=[{"value": "a", "label": "A", "fill": "a\nb"}])]),
    ("fill carriage return", [pf(choices=[{"value": "a", "label": "A", "fill": "a\rb"}])]),
    (
        "default_from with default",
        [pf("tab", "Tab", choices=CHOICES), pf("name", "Name", default="x", default_from="tab")],
    ),
    (
        "default_from with choices",
        [
            pf("tab", "Tab", choices=CHOICES),
            pf("name", "Name", choices=CHOICES, default_from="tab"),
        ],
    ),
    ("default_from itself", [pf("tab", "Tab", choices=CHOICES, default_from="tab")]),
    ("default_from unknown name", [pf("name", "Name", default_from="tab")]),
    (
        "default_from a field without choices",
        [pf("tab", "Tab"), pf("name", "Name", default_from="tab")],
    ),
    (
        "default_from a later field",
        [pf("name", "Name", default_from="tab"), pf("tab", "Tab", choices=CHOICES)],
    ),
    (
        "default_from not text",
        [pf("tab", "Tab", choices=CHOICES), pf("name", "Name", default_from=5)],
    ),
    (
        "default_from empty",
        [pf("tab", "Tab", choices=CHOICES), pf("name", "Name", default_from="")],
    ),
    (
        "default_from too long",
        [
            pf("tab", "Tab", choices=CHOICES),
            pf("name", "Name", default_from="n" * (webview.MAX_PROMPT_NAME + 1)),
        ],
    ),
    (
        "default_from newline",
        [pf("tab", "Tab", choices=CHOICES), pf("name", "Name", default_from="a\nb")],
    ),
]

# The JSON schema cannot compare fields, so these only fail the validator.
PROMPT_SCHEMA_CANNOT_SEE = {
    "duplicate name",
    "required after optional",
    "duplicate choice value",
    "default not a choice",
    "default_from unknown name",
    "default_from a field without choices",
    "default_from a later field",
}

# A view field may preselect the shown tab; a proxy-made output-line link has none.
PROMPT_TAB_OK: list[tuple[str, list[Any]]] = [
    ("preselect", [pf(choices=CHOICES, default_selected_tab=True)]),
    ("preselect with default", [pf(choices=CHOICES, default="a", default_selected_tab=True)]),
    ("preselect off", [pf(choices=CHOICES, default_selected_tab=False)]),
]


@pytest.mark.parametrize(("label", "prompt"), PROMPT_OK, ids=[p[0] for p in PROMPT_OK])
def test_a_valid_prompt_passes_everywhere(label: str, prompt: list[Any]) -> None:
    for _where, data in prompt_views(prompt):
        validate_view(data)
    validate_link({"command": "x.goto", "prompt": prompt})


@pytest.mark.parametrize(("label", "prompt"), PROMPT_BAD, ids=[p[0] for p in PROMPT_BAD])
def test_an_invalid_prompt_is_refused_everywhere(label: str, prompt: Any) -> None:
    for _where, data in prompt_views(prompt):
        with pytest.raises(ViewError, match="prompt"):
            validate_view(data)
    with pytest.raises(ViewError, match="prompt"):
        validate_link({"command": "x.goto", "prompt": prompt})


def test_a_prompt_error_names_the_field() -> None:
    with pytest.raises(ViewError, match=re.escape("menu[0].prompt[1].label")):
        validate_view(view(menu=[item(prompt=[pf(), pf("b", "")])]))
    with pytest.raises(ViewError, match=re.escape("menu[0].items[0].prompt[0].name")):
        validate_view(
            view(menu=[{"label": "More", "items": [item(prompt=[pf(""), pf("b", "B")])]}])
        )


def test_a_menu_prompt_needs_a_command() -> None:
    with pytest.raises(ViewError, match=re.escape("menu[0].prompt: needs command")):
        validate_view(view(menu=[{"label": "a", "prompt": [pf()]}]))
    with pytest.raises(ViewError, match=re.escape("menu[0].items[0].prompt: needs command")):
        validate_view(view(menu=[{"label": "a", "items": [{"label": "b", "prompt": [pf()]}]}]))


def test_the_existing_needs_command_messages_stay() -> None:
    with pytest.raises(ViewError, match=re.escape("menu[0].args")):
        validate_view(view(menu=[{"label": "a", "args": ["x"], "prompt": [pf()]}]))
    with pytest.raises(ViewError, match=re.escape("menu[0].hint")):
        validate_view(view(menu=[{"label": "a", "hint": "#bp.x", "prompt": [pf()]}]))


def test_a_submenu_parent_refuses_a_prompt() -> None:
    with pytest.raises(ViewError, match=re.escape("menu[0].prompt: not allowed on a submenu")):
        validate_view(view(menu=[sub(prompt=[pf()])]))


def test_each_prompt_field_is_one_walked_object() -> None:
    # each field is one closed object, so a prompt of 4 fields adds 4 objects to the walk
    walk = webview._Walk()
    walk.link({"command": "x", "prompt": [pf(f"n{i}") for i in range(4)]}, "link")
    assert walk.nodes == 1 + 4


def test_the_prompt_builder_makes_a_field(builder: ViewBuilder) -> None:
    assert builder.prompt_field("a", "A") == {"name": "a", "label": "A"}
    assert builder.prompt_field("a", "A", placeholder="p", default="d", required=False) == {
        "name": "a",
        "label": "A",
        "placeholder": "p",
        "default": "d",
        "required": False,
    }
    assert "required" not in builder.prompt_field("a", "A", required=True)


def test_the_link_and_menu_builders_take_a_prompt_and_copy_it(builder: ViewBuilder) -> None:
    fields = [builder.prompt_field("a", "A")]
    link = builder.link("x.go", ["fixed"], fields)
    assert link == {"command": "x.go", "args": ["fixed"], "prompt": [{"name": "a", "label": "A"}]}
    entry = builder.menu_item("Go", "x.go", prompt=fields)
    assert entry["prompt"] == fields
    entry["prompt"][0]["label"] = "changed"
    link["prompt"][0]["label"] = "changed"
    assert fields == [{"name": "a", "label": "A"}]
    assert "prompt" not in builder.link("x.go")
    assert "prompt" not in builder.menu_item("Go", "x.go")


def test_the_menu_item_builder_refuses_a_prompt_without_a_command(builder: ViewBuilder) -> None:
    with pytest.raises(ViewError, match=r"menu_item\.prompt"):
        builder.menu_item("Go", prompt=[builder.prompt_field("a", "A")])


def test_the_submenu_builder_refuses_a_prompt(builder: ViewBuilder) -> None:
    with pytest.raises(ViewError, match=r"menu_item\.items"):
        builder.menu_item(
            "More", items=[builder.menu_item("A")], prompt=[builder.prompt_field("a", "A")]
        )


def test_a_builder_view_with_prompts_passes_and_a_bad_one_is_refused(
    builder: ViewBuilder,
) -> None:
    fields = [builder.prompt_field("a", "A"), builder.prompt_field("b", "B", required=False)]
    leaf = builder.menu_item("Go", "x.go", prompt=fields)
    result = builder.view(
        builder.text("a", link={"command": "x.go", "prompt": fields}),
        menu=[leaf, builder.menu_item("More", items=[leaf])],
    )
    link = result["body"][0]["lines"][0]["spans"][0]["link"]
    assert link["prompt"] == fields
    with pytest.raises(ViewError, match="prompt"):
        builder.view(builder.text("a"), menu=[builder.menu_item("Go", "x.go", prompt=[])])


def test_the_builder_spans_keep_the_prompt_on_every_span(builder: ViewBuilder) -> None:
    fields = [builder.prompt_field("a", "A")]
    spans = builder.spans("one two", link={"command": "x.go", "prompt": fields})
    assert spans
    assert all(s["link"]["prompt"] == fields for s in spans)
    assert spans[0]["link"]["prompt"] is not fields


def test_the_prompt_constants() -> None:
    assert (webview.MAX_PROMPT_FIELDS, webview.MAX_PROMPT_NAME, webview.MAX_PROMPT_TEXT) == (
        4,
        64,
        128,
    )


# --- prompt choices (#1073) ---


@pytest.mark.parametrize(("label", "prompt"), PROMPT_TAB_OK, ids=[p[0] for p in PROMPT_TAB_OK])
def test_default_selected_tab_is_valid_in_a_view_but_not_on_an_output_line(
    label: str, prompt: list[Any]
) -> None:
    for _where, data in prompt_views(prompt):
        validate_view(data)
    with pytest.raises(ViewError, match=re.escape("default_selected_tab")):
        validate_link({"command": "x.goto", "prompt": prompt})


def test_a_choice_error_names_its_location() -> None:
    dup = [pf(choices=[{"value": "a", "label": "A"}, {"value": "a", "label": "B"}])]
    with pytest.raises(ViewError, match=re.escape("menu[0].prompt[0].choices[1].value")):
        validate_view(view(menu=[item(prompt=dup)]))
    with pytest.raises(ViewError, match=re.escape("menu[0].prompt[0].default")):
        validate_view(view(menu=[item(prompt=[pf(choices=CHOICES, default="z")])]))
    with pytest.raises(ViewError, match=re.escape("menu[0].prompt[0].choices[1].label")):
        validate_view(
            view(menu=[item(prompt=[pf(choices=[CHOICES[0], {"value": "b", "label": ""}])])])
        )
    with pytest.raises(ViewError, match=re.escape("menu[0].prompt[0].default_selected_tab")):
        validate_view(view(menu=[item(prompt=[pf(default_selected_tab=True)])]))


def test_each_choice_is_one_walked_object() -> None:
    walk = webview._Walk()
    walk.link({"command": "x", "prompt": [pf(choices=many_choices(3))]}, "link")
    assert walk.nodes == 1 + 1 + 3


def test_the_prompt_builder_makes_choices(builder: ViewBuilder) -> None:
    field = builder.prompt_field(
        "tab", "Tab", default="a", choices=[("a", "A"), ("b", "B")], default_selected_tab=True
    )
    assert field == {
        "name": "tab",
        "label": "Tab",
        "default": "a",
        "choices": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}],
        "default_selected_tab": True,
    }
    plain = builder.prompt_field("a", "A", choices=[("a", "A")])
    assert "default_selected_tab" not in plain
    assert "default_selected_tab" not in builder.prompt_field("a", "A")
    assert "choices" not in builder.prompt_field("a", "A")
    validate_view(
        builder.view(builder.text("a"), menu=[builder.menu_item("Go", "x", prompt=[field])])
    )


def test_the_prompt_builder_refuses_default_selected_tab_without_choices(
    builder: ViewBuilder,
) -> None:
    with pytest.raises(ViewError, match=r"prompt_field\.default_selected_tab: needs choices"):
        builder.prompt_field("a", "A", default_selected_tab=True)


def test_an_empty_builder_choices_is_refused_by_the_view_check(builder: ViewBuilder) -> None:
    field = builder.prompt_field("a", "A", choices=[])
    assert field["choices"] == []
    with pytest.raises(ViewError, match="choices"):
        builder.view(builder.text("a"), menu=[builder.menu_item("Go", "x", prompt=[field])])


def test_the_prompt_choices_constant() -> None:
    assert webview.MAX_PROMPT_CHOICES == 64


# --- prompt default from a choice (#1077) ---

FILL_CHOICES: list[dict[str, str]] = [
    {"value": "a", "label": "A", "fill": "first"},
    {"value": "b", "label": "B"},
]
DEFAULT_FROM_PROMPT = [
    pf("tab", "Tab", choices=FILL_CHOICES),
    pf("name", "Name", default_from="tab"),
]


def test_fill_and_default_from_are_allowed_on_an_output_line_link() -> None:
    validate_link({"command": "x.goto", "prompt": DEFAULT_FROM_PROMPT})


def test_a_default_from_error_names_its_location() -> None:
    with pytest.raises(ViewError, match=re.escape("menu[0].prompt[1].default_from")):
        validate_view(
            view(menu=[item(prompt=[pf("tab", "Tab"), pf("name", "Name", default_from="tab")])])
        )
    with pytest.raises(ViewError, match=re.escape("menu[0].prompt[0].default_from")):
        validate_view(
            view(menu=[item(prompt=[pf("tab", "Tab", choices=CHOICES, default_from="tab")])])
        )


def test_a_fill_error_names_its_location() -> None:
    bad = [pf(choices=[CHOICES[0], {"value": "b", "label": "B", "fill": "a\nb"}])]
    with pytest.raises(ViewError, match=re.escape("menu[0].prompt[0].choices[1].fill")):
        validate_view(view(menu=[item(prompt=bad)]))


def test_the_prompt_builder_makes_fill_and_default_from(builder: ViewBuilder) -> None:
    tab = builder.prompt_field("tab", "Tab", choices=[("a", "A", "first"), ("b", "B")])
    assert tab["choices"] == [
        {"value": "a", "label": "A", "fill": "first"},
        {"value": "b", "label": "B"},
    ]
    name = builder.prompt_field("name", "Name", default_from="tab")
    assert name == {"name": "name", "label": "Name", "default_from": "tab"}
    assert "default_from" not in builder.prompt_field("name", "Name")
    validate_view(
        builder.view(builder.text("a"), menu=[builder.menu_item("Go", "x", prompt=[tab, name])])
    )


def test_the_prompt_builder_refuses_default_from_with_default_or_choices(
    builder: ViewBuilder,
) -> None:
    with pytest.raises(ViewError, match=r"prompt_field\.default_from: cannot be used with default"):
        builder.prompt_field("a", "A", default="x", default_from="tab")
    with pytest.raises(ViewError, match=r"prompt_field\.default_from: cannot be used with choices"):
        builder.prompt_field("a", "A", choices=[("a", "A")], default_from="tab")


# --- prompt multi-select (#1086) ---

MULTI = webview.MAX_PROMPT_MULTI_CHOICES
THREE: list[dict[str, str]] = [
    {"value": "one", "label": "One"},
    {"value": "two", "label": "Two"},
    {"value": "three", "label": "Three"},
]


def mf(**extra: Any) -> dict[str, Any]:
    """A valid multi field (empty default) with ``extra`` keys layered on."""
    base: dict[str, Any] = {"name": "pick", "label": "Pick", "choices": THREE, "multiple": True}
    if "default_from" not in extra:
        base["default"] = []
    return {**base, **extra}


def source(**fill: Any) -> dict[str, Any]:
    """A choices field whose choices carry the given list fills, keyed by choice value."""
    choices = [
        {"value": v, "label": v.upper(), **({"fill": fill[v]} if v in fill else {})}
        for v in ("a", "b")
    ]
    return pf("tab", "Tab", choices=choices)


PROMPT_MULTI_OK: list[tuple[str, list[Any]]] = [
    ("list default", [mf(default=["one", "three"])]),
    ("empty default", [mf(default=[])]),
    ("every choice defaulted", [mf(default=["three", "two", "one"])]),
    ("optional", [mf(required=False)]),
    ("after two single fields", [pf("a", "A"), pf("b", "B"), mf()]),
    (
        "max choices and defaults",
        [mf(choices=many_choices(MULTI), default=[f"v{i}" for i in range(MULTI)])],
    ),
    ("65 choices", [mf(choices=many_choices(webview.MAX_PROMPT_CHOICES + 1))]),
    (
        "default_from with list fills",
        [
            source(a=["one", "two"], b=[]),
            mf(default_from="tab"),
        ],
    ),
    (
        "max fill",
        [
            pf(
                "tab",
                "Tab",
                choices=[{"value": "a", "label": "A", "fill": [f"v{i}" for i in range(MULTI)]}],
            ),
            mf(choices=many_choices(MULTI), default_from="tab"),
        ],
    ),
    ("fill-less choice feeds multi", [source(a=["one"]), mf(default_from="tab")]),
    (
        "source feeds a text and a multi target with fill-less choices",
        [
            pf("tab", "Tab", choices=CHOICES),
            pf("name", "Name", default_from="tab"),
            mf(default_from="tab"),
        ],
    ),
    (
        "multiple false with text default",
        [pf(choices=CHOICES, default="a", multiple=False)],
    ),
]

PROMPT_MULTI_BAD: list[tuple[str, Any]] = [
    ("257 multi choices", [mf(choices=many_choices(MULTI + 1))]),
    ("single field with 65 choices", [pf(choices=many_choices(webview.MAX_PROMPT_CHOICES + 1))]),
    (
        "source dropdown with 65 choices",
        [
            pf("tab", "Tab", choices=many_choices(webview.MAX_PROMPT_CHOICES + 1)),
            mf(default_from="tab"),
        ],
    ),
    ("multiple not last", [mf(), pf("b", "B")]),
    ("multiple no choices", [pf(multiple=True, default=[])]),
    ("multiple false no choices", [pf(multiple=False)]),
    ("multiple not a bool", [mf(multiple=1)]),
    ("no default or default_from", [pf(choices=THREE, multiple=True)]),
    ("text default on multi", [mf(default="one")]),
    ("list default without multiple", [pf(choices=THREE, default=["one"])]),
    ("default not a choice", [mf(default=["nope"])]),
    ("duplicate default", [mf(default=["one", "one"])]),
    ("empty default entry", [mf(default=[""])]),
    ("newline default entry", [mf(default=["a\nb"])]),
    ("long default entry", [mf(default=["d" * (webview.MAX_PROMPT_TEXT + 1)])]),
    (
        "257 defaults",
        [
            mf(
                choices=many_choices(MULTI + 1)[:MULTI],
                default=[f"v{i}" for i in range(MULTI)] + ["v0"],
            )
        ],
    ),
    ("default not a list", [mf(default=5)]),
    ("multiple with default_selected_tab", [mf(default_selected_tab=True)]),
    ("default and default_from", [source(), mf(default=["one"], default_from="tab")]),
    ("list fill without multi target", [source(a=["one"]), pf("name", "Name")]),
    (
        "list fill into text target",
        [source(a=["one"]), pf("name", "Name", default_from="tab")],
    ),
    ("text fill into multi target", [source(a="text"), mf(default_from="tab")]),
    ("fill value not a choice", [source(a=["nope"]), mf(default_from="tab")]),
    ("duplicate fill", [source(a=["one", "one"]), mf(default_from="tab")]),
    ("empty fill entry", [source(a=[""]), mf(default_from="tab")]),
    (
        "257 fill entries",
        [
            pf(
                "tab",
                "Tab",
                choices=[{"value": "a", "label": "A", "fill": [f"v{i}" for i in range(MULTI + 1)]}],
            ),
            mf(choices=many_choices(MULTI), default_from="tab"),
        ],
    ),
    ("non-text fill entry", [source(a=[5]), mf(default_from="tab")]),
    (
        "default_from with choices but not multiple",
        [source(), pf("x", "X", choices=THREE, default_from="tab")],
    ),
]

PROMPT_MULTI_SCHEMA_CANNOT_SEE = {
    "multiple not last",
    "default not a choice",
    "list fill without multi target",
    "list fill into text target",
    "text fill into multi target",
    "fill value not a choice",
}


@pytest.mark.parametrize(("label", "prompt"), PROMPT_MULTI_OK, ids=[p[0] for p in PROMPT_MULTI_OK])
def test_a_valid_multi_prompt_passes_everywhere(label: str, prompt: list[Any]) -> None:
    for _where, data in prompt_views(prompt):
        validate_view(data)
    validate_link({"command": "x.goto", "prompt": prompt})


@pytest.mark.parametrize(
    ("label", "prompt"), PROMPT_MULTI_BAD, ids=[p[0] for p in PROMPT_MULTI_BAD]
)
def test_an_invalid_multi_prompt_is_refused_everywhere(label: str, prompt: Any) -> None:
    for _where, data in prompt_views(prompt):
        with pytest.raises(ViewError, match="prompt"):
            validate_view(data)
    with pytest.raises(ViewError, match="prompt"):
        validate_link({"command": "x.goto", "prompt": prompt})


def test_a_multi_error_names_the_field() -> None:
    with pytest.raises(ViewError, match=re.escape("menu[0].prompt[0].default[1]")):
        validate_view(view(menu=[item(prompt=[mf(default=["one", "nope"])])]))
    with pytest.raises(ViewError, match=re.escape("prompt[0].choices[0].fill[0]")):
        validate_link({"command": "x", "prompt": [source(a=["nope"]), mf(default_from="tab")]})


def test_the_multi_choices_constant() -> None:
    assert webview.MAX_PROMPT_MULTI_CHOICES == 256


def test_the_builder_makes_multi_fields() -> None:
    builder = ViewBuilder(lambda text: [])
    field = builder.prompt_field("p", "P", choices=[("a", "A"), ("b", "B")], multiple=True)
    assert field["multiple"] is True
    assert field["default"] == []
    ticked = builder.prompt_field(
        "p", "P", choices=[("a", "A")], multiple=True, default=("a",), required=False
    )
    assert ticked["default"] == ["a"]
    assert ticked["required"] is False
    fills = [("a", "A", ["x", "y"]), ("b", "B", "text")]
    source_field = builder.prompt_field("t", "T", choices=fills)
    assert source_field["choices"][0]["fill"] == ["x", "y"]
    assert source_field["choices"][1]["fill"] == "text"
    from_field = builder.prompt_field(
        "p", "P", choices=[("x", "X"), ("y", "Y")], multiple=True, default_from="t"
    )
    assert "default" not in from_field
    assert from_field["default_from"] == "t"
    assert "multiple" not in builder.prompt_field("p", "P", choices=[("a", "A")])
    assert "multiple" not in builder.prompt_field("p", "P", choices=[("a", "A")], multiple=False)


def test_the_builder_copies_list_defaults_and_fills() -> None:
    builder = ViewBuilder(lambda text: [])
    values = ["a"]
    field = builder.prompt_field("p", "P", choices=[("a", "A")], multiple=True, default=values)
    values.append("b")
    assert field["default"] == ["a"]
    fill = ["a"]
    field = builder.prompt_field("t", "T", choices=[("a", "A", fill)])
    fill.append("b")
    assert field["choices"][0]["fill"] == ["a"]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"multiple": True}, r"prompt_field\.multiple: needs choices"),
        (
            {"choices": [("a", "A")], "multiple": True, "default_selected_tab": True},
            r"prompt_field\.multiple: cannot be used with default_selected_tab",
        ),
        (
            {"choices": [("a", "A")], "multiple": True, "default": "a"},
            r"prompt_field\.default: must be a list with multiple",
        ),
        (
            {"choices": [("a", "A")], "default": ["a"]},
            r"prompt_field\.default: must be text without multiple",
        ),
    ],
)
def test_the_builder_refuses_bad_multi_fields(kwargs: dict[str, Any], message: str) -> None:
    builder = ViewBuilder(lambda text: [])
    with pytest.raises(ViewError, match=message):
        builder.prompt_field("p", "P", **kwargs)


def test_a_built_multi_view_validates_and_the_worst_case_fits() -> None:
    builder = ViewBuilder(lambda text: [])
    values = [f"channel_{i:03d}" for i in range(MULTI)]
    tabs = [(f"tab{i}", f"Tab {i}", values) for i in range(webview.MAX_PROMPT_CHOICES)]
    fields = [
        builder.prompt_field("tab", "Tab", choices=tabs),
        builder.prompt_field(
            "ch", "Channels", choices=[(v, v) for v in values], multiple=True, default_from="tab"
        ),
    ]
    data = builder.view(
        builder.text("hi"), menu=[builder.menu_item("Edit", "x.edit", ["a"], prompt=fields)]
    )
    validate_view(data)
    assert len(json.dumps(data, separators=(",", ":")).encode()) <= webview.MAX_VIEW_BYTES


# --- per-choice option list of a multi-select (#1098) ---


def opt_source(**extra: Any) -> dict[str, Any]:
    """A choices field whose choices a and b carry the given keys, keyed by choice value."""
    choices = [{"value": v, "label": v.upper(), **extra.get(v, {})} for v in ("a", "b")]
    return pf("tab", "Tab", choices=choices)


def opt_multi() -> dict[str, Any]:
    return mf(default_from="tab")


PROMPT_OPTIONS_OK: list[tuple[str, list[Any]]] = [
    ("subset", [opt_source(a={"options": ["one", "two"]}), opt_multi()]),
    ("empty options", [opt_source(a={"options": []}), opt_multi()]),
    (
        "fill within options",
        [opt_source(a={"fill": ["one"], "options": ["one", "two"]}), opt_multi()],
    ),
    ("full list", [opt_source(a={"options": ["one", "two", "three"]}), opt_multi()]),
    (
        "order of options does not matter",
        [opt_source(a={"options": ["three", "one"]}), opt_multi()],
    ),
    (
        "mixed with and without options",
        [
            opt_source(a={"options": ["one"], "fill": ["one"]}, b={"fill": ["two"]}),
            opt_multi(),
        ],
    ),
    (
        "256 of 256",
        [
            opt_source(a={"options": [f"v{i}" for i in range(MULTI)]}),
            mf(choices=many_choices(MULTI), default_from="tab"),
        ],
    ),
    (
        "empty options with required false",
        [opt_source(a={"options": []}), mf(default_from="tab", required=False)],
    ),
]

PROMPT_OPTIONS_BAD: list[tuple[str, Any, str]] = [
    ("text options", [opt_source(a={"options": "one"}), opt_multi()], r"choices\[0\]\.options"),
    (
        "unknown value",
        [opt_source(a={"options": ["nope"]}), opt_multi()],
        r"choices\[0\]\.options\[0\]",
    ),
    (
        "duplicate entry",
        [opt_source(a={"options": ["one", "one"]}), opt_multi()],
        r"options\[1\]",
    ),
    ("empty entry", [opt_source(a={"options": [""]}), opt_multi()], r"options\[0\]"),
    ("newline entry", [opt_source(a={"options": ["a\nb"]}), opt_multi()], r"options\[0\]"),
    (
        "129 characters",
        [opt_source(a={"options": ["o" * 129]}), opt_multi()],
        r"options\[0\]",
    ),
    ("non-text entry", [opt_source(a={"options": [5]}), opt_multi()], r"options\[0\]"),
    (
        "257 entries",
        [
            opt_source(a={"options": [f"v{i}" for i in range(MULTI + 1)]}),
            mf(choices=many_choices(MULTI), default_from="tab"),
        ],
        r"choices\[0\]\.options",
    ),
    (
        "no multi target",
        [opt_source(a={"options": ["one"]}), pf("name", "Name")],
        r"choices\[0\]\.options",
    ),
    ("plain dropdown", [pf(choices=[{"value": "a", "label": "A", "options": ["x"]}])], r"options"),
    (
        "text-feeding source",
        [
            opt_source(a={"options": ["one"]}),
            pf("name", "Name", default_from="tab"),
            opt_multi(),
        ],
        r"cannot feed a text field",
    ),
    (
        "own choices",
        [
            mf(
                choices=[{"value": "one", "label": "One", "options": ["one"]}],
                default=[],
            )
        ],
        r"choices\[0\]\.options",
    ),
    (
        "fill outside options",
        [opt_source(a={"fill": ["one", "three"], "options": ["one", "two"]}), opt_multi()],
        r"fill\[1\]",
    ),
]

PROMPT_OPTIONS_SCHEMA_CANNOT_SEE = {
    "unknown value",
    "no multi target",
    "plain dropdown",
    "text-feeding source",
    "own choices",
    "fill outside options",
}


@pytest.mark.parametrize(
    ("label", "prompt"), PROMPT_OPTIONS_OK, ids=[p[0] for p in PROMPT_OPTIONS_OK]
)
def test_a_valid_options_prompt_passes_everywhere(label: str, prompt: list[Any]) -> None:
    for _where, data in prompt_views(prompt):
        validate_view(data)
    validate_link({"command": "x.goto", "prompt": prompt})


@pytest.mark.parametrize(
    ("label", "prompt", "where"), PROMPT_OPTIONS_BAD, ids=[p[0] for p in PROMPT_OPTIONS_BAD]
)
def test_an_invalid_options_prompt_is_refused_everywhere(
    label: str, prompt: Any, where: str
) -> None:
    for _where, data in prompt_views(prompt):
        with pytest.raises(ViewError, match=where):
            validate_view(data)
    with pytest.raises(ViewError, match=where):
        validate_link({"command": "x", "prompt": prompt})


def test_an_options_error_names_its_location() -> None:
    prompt = [opt_source(b={"options": ["one", "nope"]}), opt_multi()]
    with pytest.raises(ViewError, match=re.escape("prompt[0].choices[1].options[1]")):
        validate_link({"command": "x", "prompt": prompt})


def test_the_builder_makes_options() -> None:
    builder = ViewBuilder(lambda text: [])
    fill = ["x"]
    options = ["x", "y"]
    field = builder.prompt_field(
        "t",
        "T",
        choices=[("a", "A", fill, options), ("b", "B", None, []), ("c", "C", "text"), ("d", "D")],
    )
    fill.append("z")
    options.append("z")
    assert field["choices"][0] == {"value": "a", "label": "A", "fill": ["x"], "options": ["x", "y"]}
    assert field["choices"][1] == {"value": "b", "label": "B", "options": []}
    assert field["choices"][2] == {"value": "c", "label": "C", "fill": "text"}
    assert field["choices"][3] == {"value": "d", "label": "D"}
    multi_field = builder.prompt_field(
        "p", "P", choices=[("x", "X"), ("y", "Y")], multiple=True, default_from="t"
    )
    source_field = dict(field, choices=field["choices"][:2], name="t")
    validate_link({"command": "x", "prompt": [source_field, multi_field]})


def test_the_builder_refuses_text_options() -> None:
    builder = ViewBuilder(lambda text: [])
    with pytest.raises(ViewError, match=r"prompt_field\.choices"):
        builder.prompt_field("t", "T", choices=[("a", "A", None, "xy")])


def _options_view(tabs: int, fill: int | None, options: int | None, choices: int) -> dict[str, Any]:
    """The #1086 worst-case construction with ``options`` added, as a raw view dict."""
    builder = ViewBuilder(lambda text: [])
    values = [f"channel_{i:03d}" for i in range(choices)]
    entries: list[Any] = []
    for i in range(tabs):
        entry: tuple[Any, ...] = (
            f"tab{i}",
            f"Tab {i}",
            None if fill is None else values[:fill],
        )
        if options is None and fill is None:
            entry = entry[:2]
        if options is not None:
            entry += (values[:options],)
        entries.append(entry)
    fields = [
        builder.prompt_field("tab", "Tab", choices=entries),
        builder.prompt_field(
            "ch", "Channels", choices=[(v, v) for v in values], multiple=True, default_from="tab"
        ),
    ]
    menu = [builder.menu_item("Edit", "x.edit", ["a"], prompt=fields)]
    return {"v": 1, "type": "view", "body": [builder.text("hi")], "menu": menu}


def _options_size(tabs: int, fill: int | None, options: int | None, choices: int) -> int:
    data = _options_view(tabs, fill, options, choices)
    return len(json.dumps(data, separators=(",", ":")).encode())


def test_the_options_worst_case_is_refused_by_the_view_size_limit() -> None:
    validate_view(_options_view(64, 256, None, 256))
    with pytest.raises(ViewError, match="bytes, more than"):
        validate_view(_options_view(64, 256, 256, 256))
    validate_view(_options_view(64, None, 256, 256))
    validate_view(_options_view(64, 51, 51, 256))


@pytest.mark.parametrize(
    ("tabs", "fill", "options", "choices", "size"),
    [
        (64, 256, None, 256, 244209),
        (64, 256, 256, 256, 474353),
        (64, None, 256, 256, 244401),
        (64, 128, 128, 256, 244977),
        (64, 51, 51, 51, 97563),
        (64, 51, 51, 256, 106993),
    ],
)
def test_the_options_size_table(
    tabs: int, fill: int | None, options: int | None, choices: int, size: int
) -> None:
    assert _options_size(tabs, fill, options, choices) == size


# --- prompt colour field (#1102) ---

COLOUR_CODES = ["@r", "@D", "@W", "@x000", "@x009", "@x199", "@x255", "@x249"]
BAD_COLOUR_CODES = ["r", "@", "@x", "@x25", "@x256", "@x1234", "@xabc", "@z", "@rr", "#ff0000", ""]


def colour(**extra: Any) -> dict[str, Any]:
    return pf("c", "Colour", **{"kind": "colour", **extra})


COLOUR_SOURCE = [
    {"value": "a", "label": "A", "fill": "@r"},
    {"value": "b", "label": "B", "fill": "@x255"},
]


@pytest.mark.parametrize("code", COLOUR_CODES)
def test_a_colour_field_accepts_every_form_of_code(code: str) -> None:
    for _where, data in prompt_views([colour(default=code)]):
        validate_view(data)


def test_a_colour_field_accepts_a_placeholder_and_default_from_with_colour_fills() -> None:
    for _where, data in prompt_views([colour(default="@g", placeholder="pick")]):
        validate_view(data)
    for _where, data in prompt_views(
        [pf("tab", "Tab", choices=COLOUR_SOURCE), colour(default_from="tab")]
    ):
        validate_view(data)


def test_the_colour_pattern_matches_exactly_the_colour_codes() -> None:
    for code in COLOUR_CODES:
        assert webview.PROMPT_COLOUR_RE.fullmatch(code)
    for code in BAD_COLOUR_CODES:
        assert not webview.PROMPT_COLOUR_RE.fullmatch(code)
    assert len([n for n in range(1000) if webview.PROMPT_COLOUR_RE.fullmatch(f"@x{n:03d}")]) == 256


def test_the_colour_letters_equal_the_tokenizer_colours() -> None:
    from bastproxy.plugins.core.colors.libs import _tokenizer

    letters = webview.PROMPT_COLOUR_PATTERN.split("[")[1].split("]")[0]
    assert sorted(letters) == sorted(_tokenizer.BASIC_COLORS)


@pytest.mark.parametrize(
    ("field", "where", "text"),
    [
        (colour(default="@r", kind="other"), "kind", "must be one of"),
        (colour(default="@r", kind=5), "kind", "must be one of"),
        (colour(), "kind", "needs default or default_from"),
        (colour(default="@r", required=False), "required", "must be required"),
        (colour(default="@r", choices=CHOICES), "kind", "choices"),
        (colour(default="@r", multiple=True), "kind", "multiple"),
        (colour(default="@r", default_selected_tab=True), "kind", "default_selected_tab"),
        (colour(default="@r", multiple=False), "kind", "multiple"),
    ],
)
def test_a_bad_colour_field_is_refused_where_it_is_wrong(
    field: dict[str, Any], where: str, text: str
) -> None:
    for _where, data in prompt_views([field]):
        with pytest.raises(ViewError, match=re.escape(f"prompt[0].{where}") + ".*" + text):
            validate_view(data)


@pytest.mark.parametrize("code", BAD_COLOUR_CODES)
def test_a_colour_field_refuses_a_bad_default(code: str) -> None:
    for _where, data in prompt_views([colour(default=code)]):
        with pytest.raises(ViewError):
            validate_view(data)


def test_a_colour_default_that_is_not_text_is_refused_as_text() -> None:
    for _where, data in prompt_views([colour(default=["@r"])]):
        with pytest.raises(ViewError, match="must be one line of text"):
            validate_view(data)


def test_a_background_code_is_not_a_colour_default() -> None:
    for _where, data in prompt_views([colour(default="@:r")]):
        with pytest.raises(ViewError):
            validate_view(data)


@pytest.mark.parametrize(
    "fill",
    ["red", "@z", "@x256", "", "@r@g"],
)
def test_a_colour_field_refuses_a_source_fill_that_is_not_a_colour_code(fill: str) -> None:
    source = [{"value": "a", "label": "A", "fill": fill}]
    prompt = [pf("tab", "Tab", choices=source), colour(default_from="tab")]
    for _where, data in prompt_views(prompt):
        with pytest.raises(ViewError, match=r"choices\[0\]\.fill.*must be a colour code"):
            validate_view(data)


def test_a_colour_field_refuses_a_source_choice_without_a_fill() -> None:
    source = [{"value": "a", "label": "A"}]
    prompt = [pf("tab", "Tab", choices=source), colour(default_from="tab")]
    for _where, data in prompt_views(prompt):
        with pytest.raises(ViewError, match=r"choices\[0\]\.fill.*must be a colour code"):
            validate_view(data)


def test_a_list_fill_into_a_colour_field_still_hits_the_list_refusal() -> None:
    source = [{"value": "a", "label": "A", "fill": ["x"]}]
    prompt = [pf("tab", "Tab", choices=source), colour(default_from="tab")]
    for _where, data in prompt_views(prompt):
        with pytest.raises(ViewError, match="a list fill needs a multiple field"):
            validate_view(data)


def test_a_text_field_default_from_keeps_accepting_any_fill() -> None:
    prompt = [pf("tab", "Tab", choices=FILL_CHOICES), pf("name", "Name", default_from="tab")]
    for _where, data in prompt_views(prompt):
        validate_view(data)


def test_a_colour_field_is_valid_on_an_output_line_link() -> None:
    validate_link({"command": "x.goto", "prompt": [colour(default="@x123")]})
    with pytest.raises(ViewError, match="needs default or default_from"):
        validate_link({"command": "x.goto", "prompt": [colour()]})


def test_the_prompt_builder_makes_a_colour_field(builder: ViewBuilder) -> None:
    field = builder.prompt_field("c", "Colour", kind="colour", default="@r", placeholder="p")
    assert field == {
        "name": "c",
        "label": "Colour",
        "placeholder": "p",
        "default": "@r",
        "kind": "colour",
    }
    assert "kind" not in builder.prompt_field("c", "Colour")
    item = builder.menu_item("Go", "x", prompt=[field])
    validate_view(builder.view(builder.text("a"), menu=[item]))


def test_the_prompt_builder_colour_field_from_a_source_choice(builder: ViewBuilder) -> None:
    source = builder.prompt_field("tab", "Tab", choices=[("a", "A", "@r"), ("b", "B", "@x255")])
    field = builder.prompt_field("c", "Colour", kind="colour", default_from="tab")
    link = builder.link("x.goto", prompt=[source, field])
    validate_view(builder.view(builder.text("a", link=link)))


def test_a_view_with_a_bad_builder_colour_field_is_refused_by_the_view_check(
    builder: ViewBuilder,
) -> None:
    field = builder.prompt_field("c", "Colour", kind="colour")
    with pytest.raises(ViewError, match="needs default or default_from"):
        builder.view(builder.text("a"), menu=[builder.menu_item("Go", "x", prompt=[field])])


# --- window actions (#1103) ---


def test_window_action_problem_accepts_every_action_with_its_values() -> None:
    for name in webview.WINDOW_ACTIONS_PLAIN:
        assert webview.window_action_problem(name, None) is None
    for name in webview.WINDOW_ACTIONS_FLAG:
        for flag in (None, True, False):
            assert webview.window_action_problem(name, flag) is None
    for name, limit in (
        ("max_lines", webview.MAX_WINDOW_LINES),
        ("max_tabs", webview.MAX_WINDOW_TABS),
    ):
        assert webview.window_action_problem(name, 0) is None
        assert webview.window_action_problem(name, limit) is None
    for position in webview.WINDOW_POSITIONS:
        assert webview.window_action_problem("position", position) is None


WINDOW_PROBLEMS: list[tuple[Any, Any]] = [
    ("explode", None),
    (None, None),
    (3, None),
    ("show", True),
    ("show", 0),
    ("toggle", "x"),
    ("shade", 1),
    ("shade", "true"),
    ("max_lines", None),
    ("max_lines", -1),
    ("max_lines", webview.MAX_WINDOW_LINES + 1),
    ("max_lines", True),
    ("max_lines", 1.5),
    ("max_lines", "3"),
    ("max_tabs", webview.MAX_WINDOW_TABS + 1),
    ("max_tabs", False),
    ("position", None),
    ("position", "middle"),
    ("position", 1),
]


@pytest.mark.parametrize(("action", "value"), WINDOW_PROBLEMS)
def test_window_action_problem_refuses(action: Any, value: Any) -> None:
    assert webview.window_action_problem(action, value)


def test_the_menu_item_builder_makes_window_action_items(builder: ViewBuilder) -> None:
    assert builder.menu_item("Show", window_action="show") == {
        "label": "Show",
        "window_action": "show",
    }
    assert builder.menu_item("Off", window_action="shade", window_value=False) == {
        "label": "Off",
        "window_action": "shade",
        "window_value": False,
    }
    assert builder.menu_item("Zero", window_action="max_lines", window_value=0)["window_value"] == 0
    inner = [builder.menu_item("Top", window_action="position", window_value="top")]
    menu = [
        builder.menu_item("Place", items=inner),
        builder.menu_item("Hide", window_action="hide"),
    ]
    validate_view(builder.view(builder.text("a"), menu=menu))


@pytest.mark.parametrize(
    ("kwargs", "where"),
    [
        ({"command": "c", "window_action": "show"}, "menu_item.command"),
        ({"command": "c", "args": "x", "window_action": "show"}, "menu_item.command"),
        ({"args": "x", "window_action": "show"}, "menu_item.args"),
        ({"prompt": [], "window_action": "show"}, "menu_item.prompt"),
        ({"checked": True, "window_action": "show"}, "menu_item.checked"),
        ({"window_value": True}, "menu_item.window_value"),
        ({"window_action": "nope"}, "menu_item.window_action"),
        ({"window_action": "show", "window_value": True}, "menu_item.window_action"),
        ({"window_action": "max_lines"}, "menu_item.window_action"),
        ({"items": [], "window_action": "show"}, "menu_item.items"),
        ({"items": [], "window_value": True}, "menu_item.items"),
    ],
)
def test_the_builder_refuses_a_bad_window_action_item(
    builder: ViewBuilder, kwargs: dict[str, Any], where: str
) -> None:
    with pytest.raises(ViewError, match=re.escape(where)):
        builder.menu_item("a", **kwargs)
