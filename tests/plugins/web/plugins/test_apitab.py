"""The API tab: signatures, defaults, the lookup and the text it sends (#1019)."""

import enum
import functools
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from bastproxy.libs.webview import validate_view
from bastproxy.plugins.web.plugins.libs._apitab import (
    NO_APIS,
    NO_SIGNATURE,
    annotation_text,
    api_tab_body,
    default_text,
    plugin_apis,
    return_text,
    signature_text,
)

from ._world import ALPHA, BETA, DEMO_PATH, LOOKALIKE, Mode, World


class Color(enum.Enum):
    RED = 1


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "None"),
        (True, "True"),
        (3, "3"),
        (1.5, "1.5"),
        ("abc", "'abc'"),
        ("x" * 60, repr("x" * 40)),
        (Color.RED, "Color.RED"),
        ((), "()"),
        ([], "[]"),
        ({}, "{}"),
        (Path("a"), f"<{type(Path('a')).__name__}>"),
        ([1], "<list>"),
        (object(), "<object>"),
    ],
)
def test_default_text(value: object, expected: str) -> None:
    assert default_text(value) == expected


@pytest.mark.parametrize(
    ("annotation", "expected"),
    [
        ("int", "int"),
        (int, "int"),
        (None, "None"),
        (type(None), "None"),
        (list[str], "list[str]"),
        (int | None, "int | None"),
        (5, "int"),
    ],
)
def test_annotation_text(annotation: object, expected: str) -> None:
    assert annotation_text(annotation) == expected


def test_annotation_text_of_typing_objects_uses_the_stdlib_formatter() -> None:
    assert annotation_text(Callable[[int], str]).endswith("Callable[[int], str]")
    assert annotation_text(Any).endswith("Any")


def test_signature_text_shows_annotations_defaults_keyword_only_and_return() -> None:
    def func(a: int | None = None, *, fast: bool = False) -> str:
        return ""

    assert signature_text(func) == "(a: int | None = None, *, fast: bool = False) -> str"


def test_signature_text_has_no_self_on_a_decorated_bound_method() -> None:
    method = World().apis[f"{ALPHA}:alpha.go"].tfunction
    text = signature_text(method)
    assert text.startswith("(a: int | None = None, *, fast: bool = False, path: Path = <")
    assert "self" not in text
    assert text.endswith("-> str")


def test_signature_text_marks_positional_only_and_varargs() -> None:
    def func(a: int, /, *args: int, **kwargs: str) -> None:
        return None

    assert signature_text(func) == "(a: int, /, *args: int, **kwargs: str) -> None"


def test_signature_text_follows_wrapped_functions() -> None:
    def inner(a: int, b: str = "x") -> None:
        return None

    @functools.wraps(inner)
    def outer(*args: Any, **kwargs: Any) -> None:
        return None

    assert signature_text(outer) == "(a: int, b: str = 'x') -> None"


def test_signature_failure_gives_signature_unavailable() -> None:
    assert signature_text(5) == NO_SIGNATURE  # type: ignore[arg-type]


def test_a_long_default_string_and_enum_default_print_safely() -> None:
    text = signature_text(World().apis[f"{ALPHA}:zeta"].tfunction)
    assert "mode: Mode = Mode.FAST" in text
    assert Mode.FAST.name == "FAST"
    assert "x" * 41 not in text


def test_the_return_type_comes_from_the_annotation() -> None:
    world = World()
    assert return_text(world.apis[f"{ALPHA}:zeta"].tfunction) == "list[str]"
    assert return_text(lambda: None) == ""
    assert return_text(5) == ""  # type: ignore[arg-type]


def test_plugin_apis_are_sorted_and_filtered_by_toplevel() -> None:
    world = World()
    entries = plugin_apis(world.api, ALPHA)
    assert [e["name"] for e in entries] == [f"{ALPHA}:alpha.go", f"{ALPHA}:zeta"]
    assert entries[1]["calls"] == 4
    assert entries[1]["description"][0] == "Zeta does @Y things"
    assert [e["name"] for e in plugin_apis(world.api, LOOKALIKE)] == [f"{LOOKALIKE}:other"]


def _lines(node: dict[str, Any]) -> list[str]:
    return ["".join(span["text"] for span in line["spans"]) for line in node["lines"]]


def test_the_api_tab_has_a_table_and_text_blocks() -> None:
    table, text = api_tab_body(World().api, ALPHA)
    validate_view({"v": 1, "type": "view", "body": [table, text]})
    assert [c["id"] for c in table["columns"]] == ["name", "calls", "description"]
    assert table["columns"][1]["align"] == "right"
    cells = ["".join(s["text"] for s in c) for c in table["rows"][1]["cells"]]
    assert cells == [f"{ALPHA}:zeta", "4", "Zeta does @Y things"]
    lines = _lines(text)
    assert "Returns: str" in lines
    assert "Returns: list[str]" in lines
    assert any(line.startswith("Signature: (owner: str") for line in lines)
    bold = [line for line in text["lines"] if line["spans"] and line["spans"][0]["bold"]]
    assert {"".join(s["text"] for s in line["spans"]) for line in bold} == {
        f"{ALPHA}:alpha.go",
        f"{ALPHA}:zeta",
    }


def test_an_at_sign_in_a_description_stays_literal() -> None:
    _, text = api_tab_body(World().api, ALPHA)
    assert "Args are @@ literal" in _lines(text)
    assert not any(span["fg"] is not None for line in text["lines"] for span in line["spans"])


def test_no_apis_gives_the_plain_text() -> None:
    (node,) = api_tab_body(World().api, BETA)
    assert _lines(node) == [NO_APIS]


def test_the_body_holds_no_reprs_or_paths() -> None:
    text = json.dumps(api_tab_body(World().api, ALPHA))
    banned = ("0x", "object at", "PosixPath(", "<function", "<bound", ".py", "def ", str(DEMO_PATH))
    for item in banned:
        assert item not in text
