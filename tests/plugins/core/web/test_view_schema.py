"""The view schema, its examples and the validator agree (#917)."""

import importlib.resources
import json
import types
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from bastproxy.libs import webview
from bastproxy.libs.webview import ViewBuilder, ViewError, validate_view
from bastproxy.plugins.core.colors.plugin._colors import ColorsPlugin
from bastproxy.plugins.core.web.libs._call import MAX_COMMAND_LENGTH
from tests.libs import test_webview

SCHEMA_DIR = importlib.resources.files("bastproxy.plugins.core.web").joinpath("schema")


def load_view_schema() -> dict[str, Any]:
    loaded = json.loads(SCHEMA_DIR.joinpath("view-v1.schema.json").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


SCHEMA = load_view_schema()
CHECKER = Draft202012Validator(SCHEMA)


def examples() -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for item in SCHEMA_DIR.joinpath("views").iterdir():
        if item.name.endswith(".json"):
            found[item.name] = json.loads(item.read_text(encoding="utf-8"))
    return found


def colour_spans(text: str) -> list[dict[str, Any]]:
    return [dict(s) for s in ColorsPlugin._api_colorcode_to_spans(types.SimpleNamespace(), text)]


def test_the_schema_is_a_valid_draft_2020_12_schema() -> None:
    Draft202012Validator.check_schema(SCHEMA)
    assert SCHEMA["$schema"] == "https://json-schema.org/draft/2020-12/schema"


def test_the_examples_cover_the_first_slice() -> None:
    found = examples()
    assert {"text.json", "table.json", "tabs.json", "header-footer.json", "full.json"} <= set(found)
    kinds: set[str] = set()

    def walk(nodes: list[dict[str, Any]]) -> None:
        for node in nodes:
            kinds.add(node["type"])
            for tab in node.get("tabs", []):
                walk(tab["body"])

    for data in found.values():
        walk(data["body"])
    assert kinds == {"text", "table", "tabs", "details"}
    assert "header" in found["header-footer.json"]
    assert "footer" in found["header-footer.json"]
    assert "header" in found["table.json"]["body"][0]


@pytest.mark.parametrize("name", sorted(examples()))
def test_every_example_passes_the_schema_and_the_validator(name: str) -> None:
    data = examples()[name]
    assert list(CHECKER.iter_errors(data)) == []
    validate_view(data)


def test_builder_output_using_every_method_passes_the_schema() -> None:
    builder = ViewBuilder(colour_spans)
    columns = [builder.column("a", "@RA", "right", 12), builder.column("b", "B")]
    result = builder.view(
        builder.text("@Gone\n@Ctwo", bold=True, italic=True, underline=True),
        builder.tabs(
            builder.tab(
                "t1",
                "One",
                builder.table(
                    columns,
                    [builder.row("x", "y")],
                    header=builder.row("h", "h"),
                    footer=builder.row("f", "f"),
                ),
            ),
            builder.tab("t2", "Two", builder.text("link", link=builder.link("who", "-a"))),
        ),
        title="T",
        header=["head", builder.line("mid", "center")],
        footer=["foot"],
    )
    assert any(span["fg"] is not None for span in result["body"][0]["lines"][0]["spans"])
    assert list(CHECKER.iter_errors(result)) == []


STRUCTURAL = [
    label
    for label, _, _ in test_webview.BAD
    if label
    in {
        "not an object",
        "version",
        "version bool",
        "root type",
        "missing body",
        "extra key",
        "unknown node",
        "node not object",
        "newline",
        "fg range",
        "fg bool",
        "bold not bool",
        "align",
        "width 0",
        "width 1001",
        "width bool",
        "column id",
        "row type",
        "tab id",
        "tab without label",
        "empty link",
        "long link",
        "link args",
        "link args type",
        "set",
        "float",
    }
]


@pytest.mark.parametrize("label", STRUCTURAL)
def test_a_structurally_invalid_view_fails_the_schema_and_the_validator(label: str) -> None:
    data = next(d for name, d, _ in test_webview.BAD if name == label)
    assert not CHECKER.is_valid(json.loads(json.dumps(data, default=list)))
    with pytest.raises(ViewError):
        validate_view(data)


def test_schema_constants_equal_the_code() -> None:
    defs = SCHEMA["$defs"]
    assert SCHEMA["properties"]["v"]["const"] == webview.VIEW_VERSION
    assert defs["align"]["enum"] == list(webview.ALIGNMENTS)
    link_max = defs["link"]["properties"]["command"]["maxLength"]
    assert link_max == webview.MAX_LINK_COMMAND == MAX_COMMAND_LENGTH
    assert defs["column"]["properties"]["width"]["maximum"] == webview.MAX_COLUMN_WIDTH
    assert defs["column"]["properties"]["id"]["pattern"] == f"^{webview.COLUMN_ID_RE.pattern}$"
    assert defs["tab"]["properties"]["id"]["pattern"] == f"^{webview.TAB_ID_RE.pattern}$"


def test_the_countdown_example_ships_and_has_countdown_spans() -> None:
    found = examples()
    assert "countdown.json" in found
    text = json.dumps(found["countdown.json"])
    assert '"countdown"' in text
    assert '"format"' in text


@pytest.mark.parametrize(
    ("label", "extra", "_reason"),
    [b for b in test_webview.COUNTDOWN_BAD if b[0] != "nan"],
    ids=[b[0] for b in test_webview.COUNTDOWN_BAD if b[0] != "nan"],
)
def test_an_invalid_countdown_fails_the_schema_and_the_validator(
    label: str, extra: dict[str, Any], _reason: str
) -> None:
    data = test_webview.count_view(**extra)
    assert not CHECKER.is_valid(json.loads(json.dumps(data)))
    with pytest.raises(ViewError):
        validate_view(data)


def test_nan_is_refused_by_the_validator_only() -> None:
    data = test_webview.count_view(countdown=float("nan"))
    assert CHECKER.is_valid(data)
    with pytest.raises(ViewError):
        validate_view(data)


def test_the_countdown_constants_equal_the_code() -> None:
    props = SCHEMA["$defs"]["vspan"]["properties"]
    assert props["format"]["enum"] == list(webview.COUNTDOWN_FORMATS)
    assert props["countdown"]["maximum"] == webview.MAX_COUNTDOWN_END
    assert props["countdown"]["minimum"] == 0
    assert SCHEMA["$defs"]["vspan"]["dependentRequired"] == {"format": ["countdown"]}


def test_the_menu_example_ships_and_has_a_menu() -> None:
    found = examples()
    assert "menu.json" in found
    assert found["menu.json"]["menu"]


def test_the_menu_constants_equal_the_code() -> None:
    defs = SCHEMA["$defs"]
    assert SCHEMA["properties"]["menu"]["maxItems"] == webview.MAX_MENU_ITEMS
    assert defs["menuitem"]["properties"]["label"]["maxLength"] == webview.MAX_MENU_LABEL
    assert defs["menuitem"]["properties"]["label"]["minLength"] == 1


def test_a_menu_built_by_the_builder_passes_the_schema() -> None:
    builder = ViewBuilder(colour_spans)
    menu = [
        builder.menu_item("A", "core.web.status"),
        builder.menu_item("B", "core.web.status", ["-x", "a b"], checked=True),
    ]
    result = builder.view(builder.text("hi"), menu=menu)
    assert list(CHECKER.iter_errors(result)) == []
    assert CHECKER.is_valid(builder.view(builder.text("hi"), menu=[]))


@pytest.mark.parametrize(
    ("label", "menu", "_where"),
    test_webview.MENU_BAD,
    ids=[b[0] for b in test_webview.MENU_BAD],
)
def test_an_invalid_menu_fails_the_schema_and_the_validator(
    label: str, menu: Any, _where: str
) -> None:
    data = test_webview.view(menu=menu)
    assert not CHECKER.is_valid(json.loads(json.dumps(data)))
    with pytest.raises(ViewError):
        validate_view(data)


def test_the_badge_example_ships_and_has_a_badge() -> None:
    found = examples()
    assert "badge.json" in found
    assert found["badge.json"]["badge"]


def test_the_menu_example_has_a_display_only_item() -> None:
    assert any("command" not in item for item in examples()["menu.json"]["menu"])


@pytest.mark.parametrize(
    ("label", "badge"), test_webview.BADGE_OK, ids=[b[0] for b in test_webview.BADGE_OK]
)
def test_a_valid_badge_passes_the_schema(label: str, badge: Any) -> None:
    assert CHECKER.is_valid(test_webview.view(badge=badge))


@pytest.mark.parametrize(
    ("label", "badge", "_where"),
    test_webview.BADGE_BAD,
    ids=[b[0] for b in test_webview.BADGE_BAD],
)
def test_an_invalid_badge_fails_the_schema_and_the_validator(
    label: str, badge: Any, _where: str
) -> None:
    data = test_webview.view(badge=badge)
    assert not CHECKER.is_valid(json.loads(json.dumps(data)))
    with pytest.raises(ViewError):
        validate_view(data)


def test_a_built_badge_and_display_only_item_pass_the_schema() -> None:
    builder = ViewBuilder(colour_spans)
    result = builder.view(
        builder.text("hi"), badge="@RNOEXP", menu=[builder.menu_item("On", checked=True)]
    )
    assert list(CHECKER.iter_errors(result)) == []


# --- details and copy (#1020) ---


def test_the_details_and_copy_examples_ship() -> None:
    found = examples()
    assert {"details.json", "copy.json"} <= set(found)
    assert '"open"' in json.dumps(found["details.json"])
    assert '"copy"' in json.dumps(found["copy.json"])


def test_the_copy_constants_equal_the_code() -> None:
    copy_schema = SCHEMA["$defs"]["vspan"]["properties"]["copy"]
    assert copy_schema["minLength"] == 1
    assert copy_schema["maxLength"] == webview.MAX_COPY_TEXT
    assert copy_schema["not"]["pattern"] == webview.COPY_CONTROL_PATTERN
    assert SCHEMA["$defs"]["vspan"]["not"] == {"required": ["link", "copy"]}


@pytest.mark.parametrize(
    ("label", "data"), test_webview.DETAILS_OK, ids=[b[0] for b in test_webview.DETAILS_OK]
)
def test_a_valid_details_view_passes_the_schema(label: str, data: Any) -> None:
    assert CHECKER.is_valid(data)


@pytest.mark.parametrize(
    ("label", "data", "_where"),
    test_webview.DETAILS_BAD,
    ids=[b[0] for b in test_webview.DETAILS_BAD],
)
def test_an_invalid_details_view_fails_the_schema_and_the_validator(
    label: str, data: Any, _where: str
) -> None:
    assert not CHECKER.is_valid(json.loads(json.dumps(data)))
    with pytest.raises(ViewError):
        validate_view(data)


@pytest.mark.parametrize(
    ("label", "copy_text"), test_webview.COPY_OK, ids=[b[0] for b in test_webview.COPY_OK]
)
def test_a_valid_copy_span_passes_the_schema(label: str, copy_text: str) -> None:
    assert CHECKER.is_valid(test_webview.copy_view(copy=copy_text))


@pytest.mark.parametrize(
    ("label", "extra", "_where"),
    test_webview.COPY_BAD,
    ids=[b[0] for b in test_webview.COPY_BAD],
)
def test_an_invalid_copy_span_fails_the_schema_and_the_validator(
    label: str, extra: dict[str, Any], _where: str
) -> None:
    data = test_webview.copy_view(**extra)
    assert not CHECKER.is_valid(json.loads(json.dumps(data)))
    with pytest.raises(ViewError):
        validate_view(data)


def test_a_badge_with_copy_fails_the_schema() -> None:
    assert not CHECKER.is_valid(test_webview.view(badge=[test_webview.span(copy="x")]))


def test_a_built_details_and_copy_view_passes_the_schema() -> None:
    builder = ViewBuilder(colour_spans)
    result = builder.view(
        builder.details(
            "@Gsummary",
            builder.text("body", copy="a\nb"),
            builder.details(builder.line("inner", "center"), open=True),
            open=True,
        ),
        builder.details("closed"),
    )
    assert list(CHECKER.iter_errors(result)) == []


def test_a_follow_end_view_passes_the_schema_and_a_non_boolean_fails() -> None:
    builder = ViewBuilder(colour_spans)
    assert CHECKER.is_valid(builder.view(builder.text("hi"), follow_end=True))
    bad = builder.view(builder.text("hi"))
    bad["follow_end"] = "yes"
    assert not CHECKER.is_valid(bad)


def test_a_cookbook_style_header_rows_view_passes_the_schema() -> None:
    builder = ViewBuilder(colour_spans)
    for header in ([], ["Room"], ["A long room name, " * 6]):
        result = builder.view(builder.text("hi"), header=header, header_rows=2)
        assert CHECKER.is_valid(json.loads(json.dumps(result)))


@pytest.mark.parametrize(
    "extra",
    [
        {"header": [], "header_rows": 0},
        {"header": [], "header_rows": -1},
        {"header": [], "header_rows": 1.5},
        {"header": [], "header_rows": "2"},
        {"header_rows": 2},
    ],
    ids=["zero", "negative", "float", "string", "no-header"],
)
def test_an_invalid_header_rows_fails_the_schema_and_the_validator(extra: dict[str, Any]) -> None:
    data = test_webview.view(**extra)
    assert not CHECKER.is_valid(json.loads(json.dumps(data)))
    with pytest.raises(ViewError):
        validate_view(data)


# --- tab selected and span labels (#1043) ---


@pytest.mark.parametrize(
    ("label", "data"), test_webview.TABS_OK, ids=[b[0] for b in test_webview.TABS_OK]
)
def test_a_valid_tabs_view_passes_the_schema(label: str, data: Any) -> None:
    assert CHECKER.is_valid(data)


# The schema cannot name the tabs of a node, so a selected that names no tab only fails the
# validator; every other bad case fails both.
SCHEMA_CANNOT_SEE = {"selected unknown", "selected without tabs"}


@pytest.mark.parametrize(
    ("label", "data", "_where"),
    test_webview.TABS_BAD,
    ids=[b[0] for b in test_webview.TABS_BAD],
)
def test_an_invalid_tabs_view_fails_the_validator_and_the_schema_where_it_can(
    label: str, data: Any, _where: str
) -> None:
    with pytest.raises(ViewError):
        validate_view(data)
    assert CHECKER.is_valid(json.loads(json.dumps(data))) is (label in SCHEMA_CANNOT_SEE)


def test_the_tabs_selected_example_ships() -> None:
    found = examples()
    assert found["tabs-selected.json"]["body"][0]["selected"] == "quests"
    assert isinstance(found["tabs-selected.json"]["body"][0]["tabs"][0]["label"], list)


# --- span tooltip (#1060) ---


def test_the_tooltip_example_ships() -> None:
    found = examples()
    assert "tooltip.json" in found
    assert '"tooltip"' in json.dumps(found["tooltip.json"])


def test_the_tooltip_constants_equal_the_code() -> None:
    tooltip_schema = SCHEMA["$defs"]["vspan"]["properties"]["tooltip"]
    assert tooltip_schema["minLength"] == 1
    assert tooltip_schema["maxLength"] == webview.MAX_TOOLTIP_TEXT
    assert tooltip_schema["not"]["pattern"] == webview.COPY_CONTROL_PATTERN
    assert "tooltip" not in SCHEMA["$defs"]["badgespan"]["properties"]


@pytest.mark.parametrize(
    ("label", "text"), test_webview.TOOLTIP_OK, ids=[b[0] for b in test_webview.TOOLTIP_OK]
)
def test_a_valid_tooltip_span_passes_the_schema(label: str, text: str) -> None:
    assert CHECKER.is_valid(test_webview.copy_view(tooltip=text))


@pytest.mark.parametrize(
    ("label", "extra"), test_webview.TOOLTIP_BAD, ids=[b[0] for b in test_webview.TOOLTIP_BAD]
)
def test_an_invalid_tooltip_fails_the_schema_and_the_validator(
    label: str, extra: dict[str, Any]
) -> None:
    data = test_webview.copy_view(**extra)
    assert not CHECKER.is_valid(json.loads(json.dumps(data)))
    with pytest.raises(ViewError):
        validate_view(data)


def test_a_tooltip_with_a_link_passes_the_schema() -> None:
    assert CHECKER.is_valid(test_webview.copy_view(tooltip="t", link={"command": "a.b"}))


def test_a_badge_with_a_tooltip_fails_the_schema() -> None:
    assert not CHECKER.is_valid(test_webview.view(badge=[test_webview.span(tooltip="x")]))


# --- menu submenus (#1068) ---


@pytest.mark.parametrize(
    ("label", "menu"), test_webview.SUBMENU_OK, ids=[m[0] for m in test_webview.SUBMENU_OK]
)
def test_a_valid_submenu_passes_the_schema(label: str, menu: list[Any]) -> None:
    assert CHECKER.is_valid(test_webview.view(menu=menu))


# The schema cannot count the items of every submenu, so a menu over the total only fails the
# validator; every other bad case fails both.
SUBMENU_SCHEMA_CANNOT_SEE = {"too many in total", "too many split"}


@pytest.mark.parametrize(
    ("label", "menu", "_where"),
    test_webview.SUBMENU_BAD,
    ids=[m[0] for m in test_webview.SUBMENU_BAD],
)
def test_an_invalid_submenu_fails_the_validator_and_the_schema_where_it_can(
    label: str, menu: Any, _where: str
) -> None:
    data = test_webview.view(menu=menu)
    with pytest.raises(ViewError):
        validate_view(data)
    assert CHECKER.is_valid(json.loads(json.dumps(data))) is (label in SUBMENU_SCHEMA_CANNOT_SEE)


def test_the_submenu_constants_equal_the_code() -> None:
    defs = SCHEMA["$defs"]
    items = defs["menuitem"]["properties"]["items"]
    assert items["maxItems"] == webview.MAX_MENU_ITEMS - 1
    assert items["minItems"] == 1
    assert items["items"] == {"$ref": "#/$defs/submenuitem"}
    assert "items" not in defs["submenuitem"]["properties"]
    assert defs["submenuitem"]["additionalProperties"] is False


def test_the_submenu_example_ships_and_has_a_submenu() -> None:
    found = examples()
    assert "submenu.json" in found
    assert any("items" in entry for entry in found["submenu.json"]["menu"])


def test_a_submenu_built_by_the_builder_passes_the_schema() -> None:
    builder = ViewBuilder(colour_spans)
    menu = [
        builder.menu_item("More", items=[builder.menu_item("A", "core.web.status", checked=True)])
    ]
    assert CHECKER.is_valid(builder.view(builder.text("hi"), menu=menu))


# --- prompts (#1069) ---


def test_the_prompt_example_ships_and_has_a_prompt_on_each_kind_of_item() -> None:
    found = examples()
    assert "prompt.json" in found
    data = found["prompt.json"]
    assert "prompt" in data["body"][0]["lines"][0]["spans"][0]["link"]
    assert "prompt" in data["menu"][0]
    assert "prompt" in data["menu"][1]["items"][0]


def test_the_prompt_constants_equal_the_code() -> None:
    defs = SCHEMA["$defs"]
    assert defs["prompt"]["minItems"] == 1
    assert defs["prompt"]["maxItems"] == webview.MAX_PROMPT_FIELDS
    props = defs["promptfield"]["properties"]
    assert props["name"]["maxLength"] == webview.MAX_PROMPT_NAME
    assert props["name"]["minLength"] == 1
    for key in ("label", "placeholder", "default"):
        assert props[key]["maxLength"] == webview.MAX_PROMPT_TEXT
        assert props[key]["minLength"] == 1
    assert defs["promptfield"]["additionalProperties"] is False
    assert defs["promptfield"]["required"] == ["name", "label"]
    assert props["required"] == {"type": "boolean"}


@pytest.mark.parametrize(
    ("label", "prompt"), test_webview.PROMPT_OK, ids=[p[0] for p in test_webview.PROMPT_OK]
)
def test_a_valid_prompt_passes_the_schema_everywhere(label: str, prompt: list[Any]) -> None:
    for _where, data in test_webview.prompt_views(prompt):
        assert CHECKER.is_valid(data)


@pytest.mark.parametrize(
    ("label", "prompt"), test_webview.PROMPT_BAD, ids=[p[0] for p in test_webview.PROMPT_BAD]
)
def test_an_invalid_prompt_fails_the_validator_and_the_schema_where_it_can(
    label: str, prompt: Any
) -> None:
    expected = label in test_webview.PROMPT_SCHEMA_CANNOT_SEE
    for _where, data in test_webview.prompt_views(prompt):
        with pytest.raises(ViewError):
            validate_view(data)
        assert CHECKER.is_valid(json.loads(json.dumps(data))) is expected


def test_the_schema_refuses_a_prompt_without_a_command_or_on_a_submenu_parent() -> None:
    no_command = test_webview.view(menu=[{"label": "a", "prompt": [test_webview.pf()]}])
    on_parent = test_webview.view(menu=[test_webview.sub(prompt=[test_webview.pf()])])
    inner = test_webview.view(
        menu=[{"label": "a", "items": [{"label": "b", "prompt": [test_webview.pf()]}]}]
    )
    for data in (no_command, on_parent, inner):
        with pytest.raises(ViewError):
            validate_view(data)
        assert not CHECKER.is_valid(data)


def test_a_prompted_view_built_by_the_builder_passes_the_schema() -> None:
    builder = ViewBuilder(colour_spans)
    fields = [builder.prompt_field("a", "A"), builder.prompt_field("b", "B", required=False)]
    leaf = builder.menu_item("Go", "core.web.status", ["-x"], prompt=fields)
    view = builder.view(
        builder.text("hi", link=builder.link("core.web.status", prompt=fields)),
        menu=[leaf, builder.menu_item("More", items=[leaf])],
    )
    assert CHECKER.is_valid(view)


# --- prompt choices (#1073) ---


def test_the_prompt_choices_constants_equal_the_code() -> None:
    defs = SCHEMA["$defs"]
    assert defs["promptchoices"]["minItems"] == 1
    assert defs["promptchoices"]["maxItems"] == webview.MAX_PROMPT_CHOICES
    props = defs["promptchoice"]["properties"]
    for key in ("value", "label"):
        assert props[key]["minLength"] == 1
        assert props[key]["maxLength"] == webview.MAX_PROMPT_TEXT
    assert defs["promptchoice"]["required"] == ["value", "label"]
    assert defs["promptchoice"]["additionalProperties"] is False
    field = defs["promptfield"]
    assert field["properties"]["choices"] == {"$ref": "#/$defs/promptchoicesmulti"}
    assert field["properties"]["default_selected_tab"] == {"type": "boolean"}
    assert field["dependentRequired"] == {"default_selected_tab": ["choices"]}


@pytest.mark.parametrize(
    ("label", "prompt"), test_webview.PROMPT_TAB_OK, ids=[p[0] for p in test_webview.PROMPT_TAB_OK]
)
def test_a_default_selected_tab_prompt_passes_the_schema_in_a_view(
    label: str, prompt: list[Any]
) -> None:
    for _where, data in test_webview.prompt_views(prompt):
        assert CHECKER.is_valid(data)


def test_a_builder_view_with_choices_passes_the_schema_and_the_validator() -> None:
    builder = ViewBuilder(colour_spans)
    field = builder.prompt_field(
        "tab", "Tab", default="a", choices=[("a", "A"), ("b", "B")], default_selected_tab=True
    )
    result = builder.view(builder.text("a"), menu=[builder.menu_item("Go", "x.go", prompt=[field])])
    validate_view(result)
    assert CHECKER.is_valid(json.loads(json.dumps(result)))


def test_the_prompt_example_has_a_choices_item() -> None:
    field = examples()["prompt.json"]["menu"][2]["prompt"][0]
    assert field["default_selected_tab"] is True
    assert field["default"] in [c["value"] for c in field["choices"]]


# --- prompt multi-select (#1086) ---


def test_the_multi_choices_constants_equal_the_code() -> None:
    defs = SCHEMA["$defs"]
    assert defs["promptchoicesmulti"]["minItems"] == 1
    assert defs["promptchoicesmulti"]["maxItems"] == webview.MAX_PROMPT_MULTI_CHOICES
    assert defs["promptchoices"]["maxItems"] == webview.MAX_PROMPT_CHOICES
    field = defs["promptfield"]
    assert field["properties"]["multiple"] == {"type": "boolean"}
    assert field["properties"]["default"]["maxItems"] == webview.MAX_PROMPT_MULTI_CHOICES
    assert (
        defs["promptchoice"]["properties"]["fill"]["maxItems"] == webview.MAX_PROMPT_MULTI_CHOICES
    )
    assert field["allOf"][0]["else"]["properties"]["choices"] == {"$ref": "#/$defs/promptchoices"}
    assert field["dependentSchemas"]["multiple"] == {"required": ["choices"]}


@pytest.mark.parametrize(
    ("label", "prompt"),
    test_webview.PROMPT_MULTI_OK,
    ids=[p[0] for p in test_webview.PROMPT_MULTI_OK],
)
def test_a_valid_multi_prompt_passes_the_schema_everywhere(label: str, prompt: list[Any]) -> None:
    for _where, data in test_webview.prompt_views(prompt):
        assert CHECKER.is_valid(data)


@pytest.mark.parametrize(
    ("label", "prompt"),
    test_webview.PROMPT_MULTI_BAD,
    ids=[p[0] for p in test_webview.PROMPT_MULTI_BAD],
)
def test_an_invalid_multi_prompt_fails_the_validator_and_the_schema_where_it_can(
    label: str, prompt: Any
) -> None:
    expected = label in test_webview.PROMPT_MULTI_SCHEMA_CANNOT_SEE
    for _where, data in test_webview.prompt_views(prompt):
        with pytest.raises(ViewError):
            validate_view(data)
        assert CHECKER.is_valid(json.loads(json.dumps(data))) is expected


def test_the_multi_prompt_examples_ship() -> None:
    menu = examples()["prompt.json"]["menu"]
    assert menu[4]["prompt"][0]["multiple"] is True
    assert menu[5]["prompt"][1]["default_from"] == "tab"
    assert menu[5]["prompt"][0]["choices"][1]["fill"] == []
    validate_view(examples()["prompt.json"])


def test_a_built_multi_view_passes_the_schema() -> None:
    builder = ViewBuilder(colour_spans)
    fields = [
        builder.prompt_field("tab", "Tab", choices=[("a", "A", ["x"]), ("b", "B", [])]),
        builder.prompt_field(
            "ch", "Ch", choices=[("x", "X"), ("y", "Y")], multiple=True, default_from="tab"
        ),
    ]
    view = builder.view(builder.text("hi"), menu=[builder.menu_item("Go", "x.go", prompt=fields)])
    assert CHECKER.is_valid(view)


# --- per-choice option list of a multi-select (#1098) ---


@pytest.mark.parametrize(
    ("label", "prompt"),
    test_webview.PROMPT_OPTIONS_OK,
    ids=[p[0] for p in test_webview.PROMPT_OPTIONS_OK],
)
def test_a_valid_options_prompt_passes_the_schema_everywhere(label: str, prompt: list[Any]) -> None:
    for _where, data in test_webview.prompt_views(prompt):
        assert CHECKER.is_valid(data)


@pytest.mark.parametrize(
    ("label", "prompt", "where"),
    test_webview.PROMPT_OPTIONS_BAD,
    ids=[p[0] for p in test_webview.PROMPT_OPTIONS_BAD],
)
def test_an_invalid_options_prompt_fails_the_validator_and_the_schema_where_it_can(
    label: str, prompt: Any, where: str
) -> None:
    expected = label in test_webview.PROMPT_OPTIONS_SCHEMA_CANNOT_SEE
    for _where, data in test_webview.prompt_views(prompt):
        with pytest.raises(ViewError):
            validate_view(data)
        assert CHECKER.is_valid(json.loads(json.dumps(data))) is expected


def test_the_options_constants_equal_the_code() -> None:
    options = SCHEMA["$defs"]["promptchoice"]["properties"]["options"]
    assert options["maxItems"] == webview.MAX_PROMPT_MULTI_CHOICES
    assert options["items"]["maxLength"] == webview.MAX_PROMPT_TEXT
    assert options["uniqueItems"] is True


def test_the_options_prompt_example_ships() -> None:
    menu = examples()["prompt.json"]["menu"]
    assert len(menu) == 7
    choices = menu[6]["prompt"][0]["choices"]
    assert choices[0]["options"] == ["one", "two"]
    assert choices[1]["options"] == ["three"]
    assert "options" not in choices[2]
    validate_view(examples()["prompt.json"])


# --- prompt colour field (#1102) ---


def test_the_colour_pattern_in_the_schema_equals_the_code() -> None:
    then = SCHEMA["$defs"]["promptfield"]["allOf"][1]["then"]
    assert then["properties"]["default"]["pattern"] == f"^(?:{webview.PROMPT_COLOUR_PATTERN})$"
    assert SCHEMA["$defs"]["promptfield"]["properties"]["kind"] == {
        "enum": list(webview.PROMPT_FIELD_KINDS)
    }


def test_the_colour_prompt_example_ships() -> None:
    data = examples()["prompt.json"]
    assert len(data["menu"]) == 7
    field = data["body"][0]["lines"][1]["spans"][0]["link"]["prompt"][0]
    assert field["kind"] == "colour"
    assert webview.PROMPT_COLOUR_RE.fullmatch(field["default"])
    validate_view(data)
    assert CHECKER.is_valid(data)


def colour_field(**extra: Any) -> dict[str, Any]:
    return test_webview.colour(**extra)


@pytest.mark.parametrize("code", test_webview.COLOUR_CODES)
def test_a_valid_colour_field_passes_the_schema(code: str) -> None:
    for _where, data in test_webview.prompt_views([colour_field(default=code)]):
        assert CHECKER.is_valid(data)


def test_a_colour_field_with_colour_default_from_passes_the_schema() -> None:
    prompt = [
        test_webview.pf("tab", "Tab", choices=test_webview.COLOUR_SOURCE),
        colour_field(default_from="tab"),
    ]
    for _where, data in test_webview.prompt_views(prompt):
        assert CHECKER.is_valid(data)


@pytest.mark.parametrize(
    "prompt",
    [
        [colour_field(default="@r", kind="other")],
        [colour_field()],
        [colour_field(default="@r", required=False)],
        [colour_field(default="@r", choices=test_webview.CHOICES)],
        [colour_field(default="@r", multiple=True)],
        [colour_field(default="@r", default_selected_tab=True)],
        [colour_field(default="@x256")],
        [colour_field(default="@z")],
        [colour_field(default="red")],
        [colour_field(default=["@r"])],
    ],
)
def test_a_bad_colour_field_fails_the_schema_and_the_validator(prompt: list[Any]) -> None:
    for _where, data in test_webview.prompt_views(prompt):
        with pytest.raises(ViewError):
            validate_view(data)
        assert not CHECKER.is_valid(data)


def test_the_schema_cannot_see_a_colour_fill_that_is_not_a_colour_code() -> None:
    source = [{"value": "a", "label": "A", "fill": "red"}]
    prompt = [test_webview.pf("tab", "Tab", choices=source), colour_field(default_from="tab")]
    for _where, data in test_webview.prompt_views(prompt):
        with pytest.raises(ViewError):
            validate_view(data)
        assert CHECKER.is_valid(data)


def test_a_colour_field_built_by_the_builder_passes_the_schema() -> None:
    builder = ViewBuilder(colour_spans)
    field = builder.prompt_field("c", "Colour", kind="colour", default="@x123")
    result = builder.view(builder.text("a"), menu=[builder.menu_item("Go", "x.go", prompt=[field])])
    validate_view(result)
    assert CHECKER.is_valid(json.loads(json.dumps(result)))
