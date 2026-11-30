"""Page rendering (#424)."""

import re
from html.parser import HTMLParser
from typing import Any

import pytest

from bastproxy.plugins.core.web.libs._render import render_page, render_table

from .conftest import to_html


def test_title_and_lines_are_escaped() -> None:
    document = render_page("<b>t</b>", ["<script>alert(1)</script>", "@rred"], to_html)
    assert "<title>&lt;b&gt;t&lt;/b&gt;</title>" in document
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in document
    assert "<script" not in document
    assert "<span style='color:#cd0000'>red</span>" in document


def test_a_string_is_accepted() -> None:
    assert "a\nb" in render_page("t", "a\nb", to_html)


# ---- link cells (#766) ----


def _table(rows: list[list[object]]) -> str:
    from bastproxy.plugins.core.web.libs._table import Column, TableQuery

    return render_table(
        [Column("a", "A"), Column("b", "B")],
        rows,
        query=TableQuery(),
        total=len(rows),
        base_path="/t",
        to_html=to_html,
    )


class _Anchors(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str | None, str]] = []
        self._href: str | None = None
        self._text = ""
        self._inside = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a" and any(name == "href" for name, _ in attrs):
            self._inside = True
            self._text = ""
            self._href = dict(attrs)["href"]

    def handle_data(self, data: str) -> None:
        if self._inside:
            self._text += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._inside:
            self.links.append((self._href, self._text))
            self._inside = False


def _anchors(document: str) -> list[tuple[str | None, str]]:
    parser = _Anchors()
    parser.feed(document)
    return parser.links


def test_a_link_cell_renders_an_anchor_with_escaped_text_and_href() -> None:
    document = _table([[{"text": "<b>x</b> & @rred", "href": "/c/m/room?uid=a%27b&x=1"}, "plain"]])
    links = _anchors(document)
    assert ("/c/m/room?uid=a%27b&x=1", "<b>x</b> & red") in links
    assert "<b>x</b>" not in document
    assert "&amp;x=1" in document


@pytest.mark.parametrize(
    "href",
    [
        "javascript:alert(1)",
        "//evil.example/x",
        "http://x.example/",
        "/a\\b",
        "/a b",
        "/a\nb",
        "/a\tb",
        "",
    ],
)
def test_a_link_cell_with_a_bad_href_raises(href: str) -> None:
    with pytest.raises(ValueError, match="link"):
        _table([[{"text": "t", "href": href}, "x"]])


@pytest.mark.parametrize(
    "cell",
    [
        {"text": "t"},
        {"href": "/x"},
        {"text": "t", "href": "/x", "z": 1},
        {"text": 1, "href": "/x"},
        {},
    ],
)
def test_a_malformed_link_cell_raises(cell: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="link cell"):
        _table([[cell, "x"]])


def test_a_non_string_href_raises() -> None:
    with pytest.raises(ValueError, match="same-origin"):
        _table([[{"text": "t", "href": 5}, "x"]])


# ---- document language (#880) ----


class _Root(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.lang: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "html":
            self.lang = dict(attrs).get("lang")


def _html_lang(document: str) -> str | None:
    parser = _Root()
    parser.feed(document)
    return parser.lang


def test_every_rendered_page_declares_english() -> None:
    from bastproxy.plugins.core.web.libs._http import message_response
    from bastproxy.plugins.core.web.libs._render import (
        render_data_index,
        render_index,
        render_table_page,
    )

    documents = [
        render_page("t", ["x"], to_html),
        render_index({}),
        render_data_index({}),
        render_table_page("t", ["x"], _table([["a", "b"]]), to_html),
        message_response(404, "gone").body.decode("utf-8"),
    ]
    assert [_html_lang(d) for d in documents] == ["en"] * 5


# ---- long column names (#884) ----


def _long_table(columns: list[Any]) -> str:
    from bastproxy.plugins.core.web.libs._table import TableQuery

    return render_table(
        columns,
        [["x"] * len(columns)],
        query=TableQuery(),
        total=1,
        base_path="/t",
        to_html=to_html,
    )


def test_a_column_with_a_long_name_shows_two_styled_spans_in_the_sort_link() -> None:
    from bastproxy.plugins.core.web.libs._table import Column

    document = _long_table([Column("lvl", "Lvl", "int", "Level"), Column("b", "B")])
    assert re.search(
        r"<th data-type='int'><a href='[^']*sort=lvl[^']*'>"
        r"<span class='long'>Level</span> <span class='short'>\[Lvl\]</span></a></th>",
        document,
    )
    assert re.search(r"<th data-type='text'><a href='[^']*sort=b[^']*'>B</a></th>", document)


def test_long_and_label_are_escaped() -> None:
    from bastproxy.plugins.core.web.libs._table import Column

    document = _long_table([Column("a", "<i>L</i>", "text", "<b>Long</b>")])
    assert "<span class='long'>&lt;b&gt;Long&lt;/b&gt;</span>" in document
    assert "[&lt;i&gt;L&lt;/i&gt;]" in document
    assert "<b>Long" not in document


def test_the_stylesheet_has_the_long_name_classes_and_headers_have_no_style_attribute() -> None:
    from bastproxy.plugins.core.web.libs._render import render_table_page
    from bastproxy.plugins.core.web.libs._table import Column

    table = _long_table([Column("a", "A", "text", "Alpha")])
    page = render_table_page("t", [], table, to_html)
    assert "th .long,th .short{display:block}" in page
    assert "th .short{font-size:.8em;color:#888;font-family:monospace}" in page
    assert "style=" not in table


def test_render_login_escapes_every_value_and_has_no_script() -> None:
    from bastproxy.plugins.core.web.libs._render import render_login

    page = render_login("tok'\"<", "/a'><script>x</script>", "bad <b>")
    assert "<script" not in page
    assert "<b>" not in page
    assert "tok&#x27;&quot;&lt;" in page
    assert "action='/login'" in page
    assert "method='post'" in page
    assert "autocomplete='current-password'" in page
