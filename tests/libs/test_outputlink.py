"""Tests for links in proxy output lines (#960)."""

import copy
from typing import Any

import pytest

from bastproxy.libs import webview
from bastproxy.libs.outputlink import (
    LinkAnchor,
    LinkedText,
    OutputLink,
    apply_links,
    link_hint,
    link_line,
    place_links,
)
from bastproxy.libs.webview import ViewError, validate_link
from tests.plugins.core.web.schema_check import errors, load_schema

ROOT = load_schema()
LINK_DEF = ROOT["$defs"]["link"]


def _span(text: str, **fields: Any) -> dict[str, Any]:
    span: dict[str, Any] = {"text": text, "fg": None, "bg": None, "bold": False}
    span.update(fields)
    return span


def _visible(raw: str) -> str:
    return raw


def test_link_line_builds_text_and_one_anchor() -> None:
    line = link_line("a ", OutputLink("b", "x.y", ["1"]), " c")
    assert isinstance(line, LinkedText)
    assert str(line) == "a b c"
    assert len(line.links) == 1
    anchor = line.links[0]
    assert (anchor.text, anchor.tail) == ("b", " c")
    assert anchor.link() == {"command": "x.y", "args": ["1"]}


def test_string_args_stay_a_string_and_none_leaves_no_key() -> None:
    assert OutputLink("b", "x.y", "one two").link() == {"command": "x.y", "args": "one two"}
    assert OutputLink("b", "x.y").link() == {"command": "x.y"}


def test_two_links_get_their_own_tails() -> None:
    line = link_line(OutputLink("a", "x.a"), "-", OutputLink("b", "x.b"), "!")
    assert [a.tail for a in line.links] == ["-b!", "!"]


@pytest.mark.parametrize(
    "build",
    [
        lambda: OutputLink("t", ""),
        lambda: OutputLink("t", "c" * 257),
        lambda: OutputLink("t", 5),  # type: ignore[arg-type]
        lambda: OutputLink("t", "x.y", 5),  # type: ignore[arg-type]
        lambda: OutputLink("t", "x.y", ["a", 1]),  # type: ignore[list-item]
        lambda: OutputLink("", "x.y"),
        lambda: OutputLink("a\nb", "x.y"),
        lambda: link_line("a\rb"),
        lambda: link_line(5),  # type: ignore[arg-type]
    ],
)
def test_bad_input_is_refused(build: Any) -> None:
    with pytest.raises(ValueError):
        build()


@pytest.mark.parametrize(
    ("link", "valid"),
    [
        ({"command": "x.y"}, True),
        ({"command": "x.y", "args": ["a"]}, True),
        ({"command": ""}, False),
        ({"command": "c" * 257}, False),
        ({"command": 5}, False),
        ({"command": "x.y", "args": 5}, False),
        ({"command": "x.y", "args": ["a", 1]}, False),
    ],
)
def test_validate_link_and_the_schema_agree(link: dict[str, Any], valid: bool) -> None:
    if valid:
        validate_link(link)
    else:
        with pytest.raises(ViewError):
            validate_link(link)
    assert (not errors(LINK_DEF, link, ROOT)) is valid


def test_the_schema_command_limit_is_the_view_limit() -> None:
    assert LINK_DEF["properties"]["command"]["maxLength"] == webview.MAX_LINK_COMMAND


def test_text_in_front_keeps_the_anchors() -> None:
    line = link_line("a ", OutputLink("b", "x.y"))
    joined = "   " + line
    assert isinstance(joined, LinkedText)
    assert str(joined) == "   a b"
    assert joined.links == line.links


def test_text_after_extends_the_tails() -> None:
    line = link_line(OutputLink("b", "x.y"), "?")
    joined = line + "!"
    assert isinstance(joined, LinkedText)
    assert joined.links[0].tail == "?!"


def test_other_string_operations_give_plain_text() -> None:
    line = link_line("a ", OutputLink("b", "x.y"))
    for result in (f"{line}", "".join([line, "!"]), line[1:], f"{line!s}!"):
        assert type(result) is str


def test_apply_links_splits_a_coloured_span_and_keeps_its_style() -> None:
    spans = [_span("go to room 12 now", fg=2, bold=True)]
    anchors = [LinkAnchor("12", " now", "x.goto", ("12",))]
    result = apply_links(spans, anchors, _visible)
    assert [s["text"] for s in result] == ["go to room ", "12", " now"]
    assert all(s["fg"] == 2 and s["bold"] is True for s in result)
    assert [s.get("link") for s in result] == [None, {"command": "x.goto", "args": ["12"]}, None]


def test_apply_links_with_several_links() -> None:
    spans = [_span("a"), _span(" b ", fg=1), _span("c")]
    anchors = [LinkAnchor("a", " b c", "x.a"), LinkAnchor("b ", "c", "x.b")]
    result = apply_links(spans, anchors, _visible)
    linked = {s["text"]: s["link"]["command"] for s in result if "link" in s}
    assert linked == {"a": "x.a", "b ": "x.b"}
    assert "".join(s["text"] for s in result) == "a b c"


def test_the_same_text_earlier_in_the_line_is_not_linked() -> None:
    spans = [_span("12 and 12")]
    result = apply_links(spans, [LinkAnchor("12", "", "x.goto")], _visible)
    assert [(s["text"], "link" in s) for s in result] == [("12 and ", False), ("12", True)]


def test_a_changed_line_drops_the_link_and_keeps_the_text() -> None:
    spans = [_span("something else entirely")]
    result = apply_links(spans, [LinkAnchor("12", "", "x.goto")], _visible)
    assert result == spans


def test_an_overlapping_link_is_skipped() -> None:
    spans = [_span("abcd")]
    anchors = [LinkAnchor("abc", "d", "x.one"), LinkAnchor("bcd", "", "x.two")]
    result = apply_links(spans, anchors, _visible)
    assert [s["link"]["command"] for s in result if "link" in s] == ["x.one"]


def test_apply_links_does_not_change_its_input() -> None:
    spans = [_span("go 12 now")]
    anchors = [LinkAnchor("12", " now", "x.goto", ("12",))]
    before = copy.deepcopy(spans)
    apply_links(spans, anchors, _visible)
    assert spans == before


def test_place_links_gives_sorted_ranges_and_skips_what_does_not_fit() -> None:
    first = LinkAnchor("a", " b c x", "x.a")
    second = LinkAnchor("b", " c x", "x.b")
    overlap = LinkAnchor("a b", " c x", "x.o")
    missing = LinkAnchor("zz", "", "x.z")
    placed = place_links("a b c x", [second, first, overlap, missing], _visible)
    assert [(start, end, anchor.command) for start, end, anchor in placed] == [
        (0, 1, "x.a"),
        (2, 3, "x.b"),
    ]


def test_place_links_counts_from_the_end_of_the_text() -> None:
    placed = place_links("12 and 12", [LinkAnchor("12", "", "x.goto")], _visible)
    assert [(start, end) for start, end, _ in placed] == [(7, 9)]


@pytest.mark.parametrize(
    ("command", "args", "line"),
    [
        ("x.goto", None, "#bp.x.goto"),
        ("#bp.x.goto", None, "#bp.x.goto"),
        ("#BP.x.goto", None, "#bp.x.goto"),
        ("plugins.x.goto", None, "#bp.x.goto"),
        ("x.goto", "12 13", "#bp.x.goto 12 13"),
        ("x.goto", "", "#bp.x.goto"),
        ("x.goto", ("a b", "c"), "#bp.x.goto 'a b' c"),
        ("x.goto", (), "#bp.x.goto"),
    ],
)
def test_command_line_forms(command: str, args: Any, line: str) -> None:
    assert LinkAnchor("t", "", command, args).command_line("#bp") == line


# --- link hints (#976) ---

HINT_CASES: list[tuple[str, str | tuple[str, ...] | None]] = [
    ("x.goto", None),
    ("x.goto", ""),
    ("#bp.x.goto", "12"),
    ("plugins.x.goto", "12 now"),
    ("x.goto", ("a b", "it's", "-x")),
]


@pytest.mark.parametrize(("command", "args"), HINT_CASES)
def test_link_hint_equals_the_anchor_command_line(
    command: str, args: str | tuple[str, ...] | None
) -> None:
    anchor = LinkAnchor("t", "", command, args)
    assert link_hint("#bp", command, args) == anchor.command_line("#bp")


@pytest.mark.parametrize(
    ("args", "expected"),
    [(("a b", "c"), "#bp.x.goto 'a b' c"), ("12", "#bp.x.goto 12"), (None, "#bp.x.goto")],
)
def test_link_hint_text(args: str | tuple[str, ...] | None, expected: str) -> None:
    assert link_hint("#bp", "x.goto", args) == expected


@pytest.mark.parametrize("args", ["a\nb", "a\rb", "x" * 2000, ("a\nb",)])
def test_link_hint_is_none_for_a_line_that_cannot_be_a_hint(
    args: str | tuple[str, ...],
) -> None:
    assert link_hint("#bp", "x.goto", args) is None


def test_apply_links_puts_the_hint_inside_each_link_only_with_a_prefix() -> None:
    spans = [_span("go room now")]
    anchors = [LinkAnchor("room", " now", "x.goto", ("a b",))]
    plain = apply_links(spans, anchors, _visible)
    assert [s["link"] for s in plain if "link" in s] == [{"command": "x.goto", "args": ["a b"]}]
    hinted = apply_links(spans, anchors, _visible, "#bp")
    assert [s["link"] for s in hinted if "link" in s] == [
        {"command": "x.goto", "args": ["a b"], "hint": "#bp.x.goto 'a b'"}
    ]
    other = apply_links(spans, anchors, _visible, "#zz")
    assert [s["link"]["hint"] for s in other if "link" in s] == ["#zz.x.goto 'a b'"]
    assert all("hint" not in s for s in hinted)


def test_apply_links_leaves_out_a_hint_that_cannot_be_built() -> None:
    spans = [_span("go room")]
    anchors = [LinkAnchor("room", "", "x.goto", "x" * 2000)]
    result = apply_links(spans, anchors, _visible, "#bp")
    assert [s["link"] for s in result if "link" in s] == [{"command": "x.goto", "args": "x" * 2000}]


# --- prompts (#1069) ---

PROMPT: list[dict[str, Any]] = [
    {"name": "who", "label": "Who", "placeholder": "a name"},
    {"name": "mins", "label": "Minutes", "default": "30", "required": False},
]


def test_an_output_link_keeps_its_prompt_as_a_copy() -> None:
    fields = [dict(entry) for entry in PROMPT]
    link = OutputLink("b", "x.mute", ["chat"], fields)
    fields[0]["label"] = "changed"
    assert link.link() == {"command": "x.mute", "args": ["chat"], "prompt": PROMPT}
    assert isinstance(link.prompt, tuple)
    link.link()["prompt"][0]["label"] = "changed"
    assert link.link()["prompt"] == PROMPT
    assert "prompt" not in OutputLink("b", "x.mute").link()


@pytest.mark.parametrize(
    "prompt",
    [[], [{"name": "a"}], [{"name": "a", "label": "A"}, {"name": "a", "label": "B"}], "x"],
    ids=["empty", "no label", "duplicate", "not a list"],
)
def test_an_output_link_refuses_a_bad_prompt(prompt: Any) -> None:
    with pytest.raises(ValueError, match="prompt"):
        OutputLink("b", "x.mute", None, prompt)


def test_link_line_carries_the_prompt_into_the_anchor() -> None:
    line = link_line("a ", OutputLink("b", "x.mute", ["chat"], PROMPT), " c")
    (anchor,) = line.links
    assert anchor.prompt == tuple(PROMPT)
    assert anchor.link() == {"command": "x.mute", "args": ["chat"], "prompt": PROMPT}
    assert anchor.command_line("#bp") == "#bp.x.mute chat"


def test_the_prompt_survives_adding_text_before_and_after() -> None:
    line = link_line(OutputLink("b", "x.mute", None, PROMPT))
    after = line + "!"
    before = "> " + after
    for result in (after, before):
        (anchor,) = result.links
        assert anchor.prompt == tuple(PROMPT)
    assert after.links[0].tail == "!"
    joined = link_line(OutputLink("a", "x.a", None, PROMPT)) + link_line(OutputLink("b", "x.b"))
    assert [a.prompt for a in joined.links] == [tuple(PROMPT), None]


def test_apply_links_gives_each_piece_its_own_prompt_copy() -> None:
    spans = [_span("go "), _span("room now", bold=True)]
    anchors = [LinkAnchor("o room", " now", "x.goto", ("1",), tuple(PROMPT))]
    result = apply_links(spans, anchors, _visible, "#bp")
    links = [s["link"] for s in result if "link" in s]
    assert len(links) == 2
    for link in links:
        assert link["prompt"] == PROMPT
        assert link["hint"] == "#bp.x.goto 1"
    links[0]["prompt"][0]["label"] = "changed"
    assert links[1]["prompt"] == PROMPT
    assert anchors[0].prompt == tuple(PROMPT)
    assert PROMPT[0]["label"] == "Who"


def test_validate_link_and_the_schema_agree_on_a_prompt() -> None:
    link = {"command": "x.y", "prompt": PROMPT}
    validate_link(link)
    assert errors(LINK_DEF, link, ROOT) == []
    for bad in ([], [dict(PROMPT[0], extra=1)], PROMPT * 3):
        link = {"command": "x.y", "prompt": bad}
        with pytest.raises(ViewError):
            validate_link(link)
        assert errors(LINK_DEF, link, ROOT) != []


# --- prompt choices (#1073) ---

CHOICE_FIELD: dict[str, Any] = {
    "name": "tab",
    "label": "Tab",
    "choices": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}],
    "default": "a",
}


def test_an_output_link_keeps_choices_and_refuses_default_selected_tab() -> None:
    link = OutputLink("b", "x.pick", None, [CHOICE_FIELD])
    assert link.link()["prompt"] == [CHOICE_FIELD]
    link.link()["prompt"][0]["choices"][0]["label"] = "changed"
    assert link.link()["prompt"] == [CHOICE_FIELD]
    with pytest.raises(ValueError, match="default_selected_tab"):
        OutputLink("b", "x.pick", None, [dict(CHOICE_FIELD, default_selected_tab=True)])
    with pytest.raises(ValueError, match="choice values"):
        OutputLink("b", "x.pick", None, [dict(CHOICE_FIELD, default="z")])


# --- prompt default from a choice (#1077) ---

FILL_PROMPT: list[dict[str, Any]] = [
    {"name": "tab", "label": "Tab", "choices": [{"value": "a", "label": "A", "fill": "first"}]},
    {"name": "name", "label": "Name", "default_from": "tab"},
]


def test_an_output_link_keeps_fill_and_default_from() -> None:
    link = OutputLink("b", "x.mute", None, FILL_PROMPT)
    assert link.link()["prompt"] == FILL_PROMPT


@pytest.mark.parametrize(
    "prompt",
    [
        [{"name": "name", "label": "Name", "default_from": "tab"}],
        [
            {"name": "tab", "label": "Tab", "choices": [{"value": "a", "label": "A"}]},
            {"name": "name", "label": "Name", "default": "x", "default_from": "tab"},
        ],
    ],
    ids=["unknown name", "with default"],
)
def test_an_output_link_refuses_a_bad_default_from(prompt: Any) -> None:
    with pytest.raises(ValueError, match="default_from"):
        OutputLink("b", "x.mute", None, prompt)
