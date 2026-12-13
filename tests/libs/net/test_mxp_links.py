"""Tests for output links sent to MXP clients as ``<send>`` elements (#961)."""

import re
import types
from collections.abc import Callable, Iterator
from contextlib import AsyncExitStack
from typing import Any

import pytest
from telnetlib3.telopt import MXP

from bastproxy.libs.api import API
from bastproxy.libs.net import mxp
from bastproxy.libs.net.mxp import LOCKED_LINE, SECURE_LINE, MxpMode
from bastproxy.libs.outputlink import OutputLink, link_line
from bastproxy.libs.records import RMANAGER
from bastproxy.libs.records.enums import Originated
from bastproxy.libs.records.rtypes.networkdata import NetworkDataLine
from bastproxy.plugins.core.colors.plugin._colors import ColorsPlugin
from tests.libs.net.clients import wait_until
from tests.libs.net.test_mxp import _enqueue, _start_writers, _text
from tests.libs.net.test_protocols_clients import join, world

ESC = "\x1b"
SEND_RE = re.compile(r'<send href="[^"<>&]*" hint="[^"<>&]*">|</send>')


@pytest.fixture(autouse=True)
def stand_ins(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The colour, preamble and prefix APIs a linked line needs, and clean records."""
    monkeypatch.setattr(RMANAGER, "record_instances", {})
    monkeypatch.setattr(RMANAGER, "records", {})
    colors = types.SimpleNamespace()
    funcs: dict[str, Callable[..., Any]] = {
        "plugins.core.colors:colorcode.to.ansicode": lambda text: (
            ColorsPlugin._api_colorcode_to_ansicode(colors, text)
        ),
        "plugins.core.commands:command.prefix.get": lambda: "#bp",
        "libs.plugins.loader:plugin.id.is.valid": lambda _plugin_id: False,
        "plugins.core.proxy:preamble.get": lambda: "#BP",
        "plugins.core.proxy:preamble.color.get": lambda error=False: "@C",
    }
    saved = {name: API._class_api.get(name) for name in funcs}
    api = API("test961")
    for full_name, func in funcs.items():
        top, name = full_name.split(":")
        api.add(top, name, func, force=True, description="stand-in")
    try:
        yield
    finally:
        for full_name, item in saved.items():
            if item is None:
                API._class_api.pop(full_name, None)
            else:
                API._class_api[full_name] = item


def _linked_line(*parts: str | OutputLink, preamble: bool = False) -> NetworkDataLine:
    line = NetworkDataLine(link_line(*parts), preamble=preamble)
    line.format()
    return line


def _goto() -> OutputLink:
    return OutputLink("room 12", "x.goto", ["12"])


def _render(line: NetworkDataLine) -> str:
    return str(mxp.render_for_client(line, True))


def _outside_tags(text: str) -> str:
    """``text`` with the proxy's own send tags and mode escapes removed."""
    return SEND_RE.sub("", re.sub(r"\x1b\[[12]z", "", text))


# markup --------------------------------------------------------------------------------


def test_a_link_becomes_a_send_element_in_one_secure_line_that_ends_locked() -> None:
    line = _linked_line("Go to ", _goto(), " now")
    assert _render(line) == (
        f'{SECURE_LINE}Go to <send href="#bp.x.goto 12" hint="#bp.x.goto 12">room 12</send>'
        f"{LOCKED_LINE} now\r\n"
    )


def test_the_preamble_is_part_of_the_secure_text_and_the_link_stays_on_its_text() -> None:
    line = _linked_line("Go to ", _goto(), preamble=True)
    out = _render(line)
    assert out.startswith(f"{SECURE_LINE}\x1b[")  # the colour code of the preamble stays raw
    assert "#BP" in out
    assert f'">room 12</send>{LOCKED_LINE}' in out
    assert out.endswith("\x1b[0m\r\n")


def test_two_links_get_one_lock_after_the_last_one() -> None:
    line = _linked_line(
        OutputLink("a", "x.one"), " and ", OutputLink("b", "x.two", "arg"), " <end>"
    )
    out = _render(line)
    assert out == (
        f'{SECURE_LINE}<send href="#bp.x.one" hint="#bp.x.one">a</send> and '
        f'<send href="#bp.x.two arg" hint="#bp.x.two arg">b</send>{LOCKED_LINE} <end>\r\n'
    )
    assert out.count(LOCKED_LINE) == 1
    assert out.count(SECURE_LINE) == 1


def test_a_colour_code_inside_the_link_stays_inside_the_element() -> None:
    line = _linked_line("x ", OutputLink("@Rred@w", "x.go"), " y")
    red = "\x1b[1;31m"
    assert _render(line) == (
        f'{SECURE_LINE}x {red}<send href="#bp.x.go" hint="#bp.x.go">red</send>'
        f"{LOCKED_LINE}\x1b[0;37m y\x1b[0m\r\n"
    )


def test_a_prompt_without_a_line_ending_gets_no_ending() -> None:
    line = NetworkDataLine(link_line("go ", _goto()), preamble=False)
    line.format()
    line.line = str(line.line).rstrip("\r\n")
    out = _render(line)
    assert out.endswith(f"room 12</send>{LOCKED_LINE}")


# injection -----------------------------------------------------------------------------

HOSTILE = [
    '<send href="quit">x</send>',
    "</send>",
    '<!ENTITY a "b">',
    "&lt;",
    "&#60;",
    "&text;",
    "a & b",
    "say \"hi\" 'there'",
    f"{ESC}[1z",
    f"{ESC}[4z<b>",
    f"{ESC}[0z",
    f"{ESC}[6z",
    f"{ESC}[{ESC}[1zz",
    f"lone{ESC}end",
    f"{ESC}[1;2z",
]


@pytest.mark.parametrize("hostile", HOSTILE)
@pytest.mark.parametrize("where", ["before", "inside", "after"])
def test_hostile_text_never_forms_markup_or_a_mode_change(hostile: str, where: str) -> None:
    parts: dict[str, list[str | OutputLink]] = {
        "before": [hostile, " ", _goto()],
        "inside": [OutputLink(f"a{hostile}b".replace("\r", ""), "x.goto"), " tail"],
        "after": [_goto(), " ", hostile],
    }
    line = _linked_line(*parts[where])
    out = _render(line)
    secure_part, _, rest = out.partition(LOCKED_LINE)
    assert out.startswith(SECURE_LINE)
    # no ESC mode escape other than the proxy's own two
    assert out.count(SECURE_LINE) == 1
    others = out.replace(SECURE_LINE, "", 1).replace(LOCKED_LINE, "", 1)
    assert not re.search(r"\x1b\[[0-9]*z", others)
    # only the proxy's tags are markup in the secure part
    plain = _outside_tags(secure_part)
    assert "<" not in plain
    assert ">" not in plain
    assert not re.search(r"&(?!(?:amp|lt|gt|quot);)", plain)
    assert rest.endswith("\r\n")


@pytest.mark.parametrize("hostile", HOSTILE)
def test_the_stripped_secure_line_is_the_original_text(hostile: str) -> None:
    line = _linked_line("pre ", hostile, " ", _goto(), " post")
    out = _render(line).rstrip("\r\n")
    # an MXP client's view: modes applied, send tags removed, entities decoded
    shown = mxp.strip(out)
    cleaned = mxp._literal_text(str(line.line).rstrip("\r\n"))
    assert shown == cleaned


def test_only_the_leading_secure_escape_and_one_locked_escape_appear() -> None:
    line = _linked_line(f"{ESC}[1z", _goto(), f"{ESC}[2z{ESC}[0z")
    out = _render(line)
    assert mxp.scan_modes(out, MxpMode.OPEN, MxpMode.OPEN).current is MxpMode.LOCKED
    assert [m.group() for m in re.finditer(r"\x1b\[[0-9]*z", out)] == [SECURE_LINE, LOCKED_LINE]


def test_an_hostile_text_cannot_end_the_lock_after_the_last_link() -> None:
    line = _linked_line(_goto(), f' {ESC}[0z<send href="quit">q</send>')
    out = _render(line)
    _, _, tail = out.partition(LOCKED_LINE)
    assert f"{ESC}[0z" not in tail
    assert mxp.scan_modes(out, MxpMode.OPEN, MxpMode.OPEN).current is MxpMode.LOCKED


@pytest.mark.parametrize("default", [MxpMode.OPEN, MxpMode.SECURE, MxpMode.LOCKED])
def test_the_line_ends_locked_for_any_default_mode(default: MxpMode) -> None:
    out = _render(_linked_line("a ", _goto(), " b"))
    assert mxp.scan_modes(out, default, default).current is MxpMode.LOCKED


# href ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "args", "href"),
    [
        ("x.goto", None, "#bp.x.goto"),
        ("#bp.x.goto", None, "#bp.x.goto"),
        ("#BP.x.goto", "12", "#bp.x.goto 12"),
        ("plugins.x.goto", "12 13", "#bp.x.goto 12 13"),
        ("x.goto", ["a b", "c"], "#bp.x.goto 'a b' c"),
        ("x.goto", ("1", "2"), "#bp.x.goto 1 2"),
    ],
)
def test_the_href_forms(command: str, args: Any, href: str) -> None:
    line = _linked_line(OutputLink("go", command, args))
    assert f'href="{href}" hint="{href}"' in _render(line)


@pytest.mark.parametrize(
    "args",
    ["a|b", "a&b", "a%{x}", "a\nb", "a\rb", f"a{ESC}b", "a\x00b", "a\x7fb"],
)
def test_a_refused_href_leaves_the_text_literal(args: str) -> None:
    line = _linked_line("go ", OutputLink("here", "x.goto", args))
    assert _render(line) == LOCKED_LINE + str(line.line)
    assert "<send" not in _render(line)


def test_the_configured_separator_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    line = _linked_line("go ", OutputLink("here", "x.goto", "a;b"))
    assert "<send" in _render(line)
    monkeypatch.setattr(API, "command_separator", ";")
    assert "<send" not in _render(line)


def test_quotes_and_angle_brackets_in_the_href_are_escaped() -> None:
    line = _linked_line(OutputLink("go", "x.goto", '"><b>'))
    out = _render(line)
    assert 'href="#bp.x.goto &quot;&gt;&lt;b&gt;"' in out
    assert 'hint="#bp.x.goto &quot;&gt;&lt;b&gt;"' in out


def test_a_refused_link_does_not_stop_an_allowed_one() -> None:
    line = _linked_line(OutputLink("bad", "x.a", "1|2"), " ", OutputLink("good", "x.b"))
    out = _render(line)
    assert out.count("<send") == 1
    assert ">good</send>" in out
    assert "bad" in out


# dropped links -------------------------------------------------------------------------


def test_a_changed_line_drops_the_link_and_stays_locked_text() -> None:
    line = _linked_line("Go to ", _goto(), " now")
    line.line = str(line.line).replace("room 12", "room 99")
    assert _render(line) == LOCKED_LINE + str(line.line)


def test_an_overlapping_link_is_dropped() -> None:
    line = _linked_line("ab", OutputLink("cd", "x.one"))
    anchor = line.links[0]
    line.links = (anchor, anchor)
    assert _render(line).count("<send") == 1


def test_an_inner_line_break_gives_the_locked_rendering() -> None:
    line = _linked_line("Go to ", _goto())
    line.line = "one\r\n" + str(line.line)
    assert _render(line) == LOCKED_LINE + "one\r\n" + LOCKED_LINE + str(line.line)[5:]


def test_a_missing_api_gives_the_locked_rendering() -> None:
    line = _linked_line("Go to ", _goto())
    saved = API._class_api.pop("plugins.core.commands:command.prefix.get")
    try:
        assert _render(line) == LOCKED_LINE + str(line.line)
    finally:
        API._class_api["plugins.core.commands:command.prefix.get"] = saved


# who gets what -------------------------------------------------------------------------


def test_a_client_without_mxp_gets_the_plain_text() -> None:
    line = _linked_line("Go to ", _goto(), " now")
    assert mxp.render_for_client(line, False) == "Go to room 12 now\r\n"


def test_a_mud_line_with_links_is_never_rewritten() -> None:
    line = NetworkDataLine("Go to room 12 now\r\n", originated=Originated.MUD)
    line.mxp_mode = None
    line.links = _linked_line("Go to ", _goto(), " now").links
    assert _render(line) == LOCKED_LINE + "Go to room 12 now\r\n"
    line.mxp_mode = MxpMode.OPEN
    assert mxp.render_for_client(line, True) == "Go to room 12 now\r\n"


def test_an_unlinked_internal_line_is_unchanged() -> None:
    line = _linked_line("no links <here>")
    assert _render(line) == LOCKED_LINE + "no links <here>\r\n"


def test_a_line_that_is_not_internal_gets_no_links() -> None:
    line = _linked_line("Go to ", _goto())
    line.originated = Originated.CLIENT
    assert "<send" not in _render(line)


# escape_text, href_allowed, send_line --------------------------------------------------


def test_escape_text() -> None:
    assert mxp.escape_text('<a href="x">&</a>') == "&lt;a href=&quot;x&quot;&gt;&amp;&lt;/a&gt;"
    assert mxp.escape_text("\x1b[1;31mplain") == "\x1b[1;31mplain"


def test_send_line_counts_only_visible_characters() -> None:
    body = "a\x1b[1mbc\x1b[0md"
    assert mxp.send_line(body, [(1, 3, "go")]) == (
        f'{SECURE_LINE}a\x1b[1m<send href="go" hint="go">bc</send>{LOCKED_LINE}\x1b[0md'
    )


@pytest.mark.parametrize("href", ["", "a|b", "a&b", "a%{b", "a\nb", "a\x1bb", "a\x00b", "a\x85b"])
def test_href_allowed_refuses(href: str) -> None:
    assert not mxp.href_allowed(href, "|")


def test_href_allowed_accepts_a_plain_command() -> None:
    assert mxp.href_allowed("#bp.x.goto 'a b' <c> \"d\"", "|")
    assert not mxp.href_allowed("a;b", ";")


# the real write path -------------------------------------------------------------------


async def test_client_write_sends_markup_to_mxp_and_text_to_the_other_client() -> None:
    async with world() as (proxy, _mud, _push, _writer), AsyncExitStack() as stack:
        with_mxp, conn_a = await join(stack, proxy, {MXP}, login="full")
        without, conn_b = await join(stack, proxy, set(), login="full")
        await wait_until(lambda: conn_a.mxp_enabled)
        await _start_writers(stack, conn_a, conn_b)
        for conn in (conn_a, conn_b):
            _enqueue(conn, _linked_line("Go to ", _goto(), " now"))
        await with_mxp.wait_for(lambda: "</send>" in _text(with_mxp))
        await without.wait_for(lambda: "Go to room 12 now" in _text(without))
        assert f'<send href="#bp.x.goto 12" hint="#bp.x.goto 12">room 12</send>{LOCKED_LINE}' in (
            _text(with_mxp)
        )
        assert "<send" not in _text(without)
        assert "x.goto" not in _text(without)


def test_a_prompt_on_a_link_changes_nothing_in_the_send_element() -> None:
    prompted = OutputLink(
        "room 12", "x.goto", ["12"], [{"name": "who", "label": "Who", "required": False}]
    )
    line = _linked_line("Go to ", prompted, " now")
    assert _render(line) == _render(_linked_line("Go to ", _goto(), " now"))
    assert "prompt" not in _render(line)
