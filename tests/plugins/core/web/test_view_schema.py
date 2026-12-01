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
    assert kinds == {"text", "table", "tabs"}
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
