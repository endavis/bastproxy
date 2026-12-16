"""Links in proxy output lines reach a web client and nothing else (#960)."""

import types
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from bastproxy.libs.api import API
from bastproxy.libs.net import mxp
from bastproxy.libs.outputlink import OutputLink, link_line
from bastproxy.libs.records import (
    NetworkData,
    NetworkDataLine,
    Originated,
    SendDataDirectlyToClient,
)
from bastproxy.plugins.core.colors.plugin._colors import ColorsPlugin
from bastproxy.plugins.core.web.libs._proxyclient import (
    OutputBuffer,
    output_payload,
    replay_messages,
)

from .schema_check import errors, load_schema
from .test_proxyclient import Env, TelnetStandIn, _open, _settle
from .test_proxyclient import env as base_env  # noqa: F401 # the fixture, used by name

pytestmark = pytest.mark.usefixtures("env")

ROOT = load_schema()
DEFS = ROOT["$defs"]
GOTO = {"command": "x.goto", "args": ["12"]}


@pytest.fixture
def env(base_env: Env) -> Iterator[Env]:  # noqa: F811 # redefines the imported fixture on purpose
    """The web test environment plus the colour and preamble stand-ins a linked line needs."""
    colors = types.SimpleNamespace()
    stand_ins: dict[str, Callable[..., Any]] = {
        "plugins.core.colors:colorcode.to.ansicode": lambda text: (
            ColorsPlugin._api_colorcode_to_ansicode(colors, text)
        ),
        "libs.plugins.loader:plugin.id.is.valid": lambda _plugin_id: False,
        "plugins.core.commands:command.prefix.get": lambda: "#bp",
        "plugins.core.proxy:preamble.get": lambda: "#BP",
        "plugins.core.proxy:preamble.color.get": lambda error=False: "@C",
    }
    saved = {name: API._class_api.get(name) for name in stand_ins}
    api = API("test960")
    for full_name, func in stand_ins.items():
        top, name = full_name.split(":")
        api.add(top, name, func, force=True, description="stand-in")
    try:
        yield base_env
    finally:
        for full_name, item in saved.items():
            if item is None:
                API._class_api.pop(full_name, None)
            else:
                API._class_api[full_name] = item


def _linked() -> Any:
    return link_line("Go to ", OutputLink("@Groom 12@w", "x.goto", ["12"]), " now")


def _formatted(line: NetworkDataLine) -> NetworkDataLine:
    line.format()
    return line


def _linked_texts(spans: list[dict[str, Any]]) -> list[str]:
    return [span["text"] for span in spans if "link" in span]


def _any_link(spans: list[dict[str, Any]]) -> bool:
    return any("link" in span for span in spans)


def _mud(text: str, **fields: Any) -> NetworkDataLine:
    line = NetworkDataLine(text, originated=Originated.MUD)
    for name, value in fields.items():
        setattr(line, name, value)
    return line


async def test_a_linked_line_reaches_a_socket_client_with_links_and_a_telnet_client_without(
    env: Env,
) -> None:
    sockets, sock, _client = _open(env)
    other = TelnetStandIn()
    other.state["logged in"] = True
    env.stub.clients[other.uuid] = other
    SendDataDirectlyToClient(NetworkData([_linked()]))()
    await _settle()
    (message,) = sock.waited
    assert _linked_texts(message["spans"]) == ["room 12"]
    assert [s["link"] for s in message["spans"] if "link" in s] == [
        {**GOTO, "hint": "#bp.x.goto 12"}
    ]
    assert errors(DEFS["output"], message, ROOT) == []
    assert "".join(s["text"] for s in message["spans"]).endswith("Go to room 12 now")
    (telnet_line,) = other.lines
    text = str(telnet_line.line)
    assert "Go to " in text
    assert "x.goto" not in text
    assert "link" not in text
    sockets.close()


def test_the_link_stays_on_its_text_whatever_the_preamble_adds() -> None:
    api = API("test960")
    line = _formatted(NetworkDataLine(_linked(), preamble=True))
    spans = output_payload(api, line)["spans"]
    assert _linked_texts(spans) == ["room 12"]
    assert "".join(s["text"] for s in spans).startswith("#BP: Go to room 12")


def test_a_linked_line_gets_send_tags_for_mxp_only() -> None:
    linked = _formatted(NetworkDataLine(_linked(), preamble=False))
    plain = _formatted(NetworkDataLine(str(_linked()), preamble=False))
    plain.line = linked.line
    sent = str(mxp.render_for_client(linked, True))
    assert '<send href="#bp.x.goto 12" hint="#bp.x.goto 12">room 12</send>' in sent
    assert sent != mxp.render_for_client(plain, True)
    assert mxp.render_for_client(linked, False) == mxp.render_for_client(plain, False)
    assert "x.goto" not in str(mxp.render_for_client(linked, False))
    spans = output_payload(API("test960"), linked)["spans"]
    assert _linked_texts(spans) == ["room 12"]
    assert "<send" not in "".join(span["text"] for span in spans)


@pytest.mark.parametrize(
    "text",
    [
        "Go to room 12 now",
        "Go to \x1b]8;;x.goto\x1b\\room 12\x1b]8;;\x1b\\ now",
        "Go to @[link:x.goto]12 now",
        '{"command": "x.goto", "args": ["12"]}',
        "<a href='x.goto'>room 12</a>",
    ],
)
def test_a_mud_line_that_imitates_a_link_stays_plain(text: str) -> None:
    api = API("test960")
    assert not _any_link(output_payload(api, _mud(text))["spans"])
    buffer = OutputBuffer(10)
    buffer.add_line(api, _mud(text))
    assert len(buffer) == 1
    assert not _any_link(buffer.snapshot()[0]["spans"])


def test_a_mud_line_with_links_set_by_a_bug_gets_no_link() -> None:
    api = API("test960")
    line = _mud("Go to room 12 now")
    line.links = _linked().links
    assert not _any_link(output_payload(api, line)["spans"])


def test_an_internal_line_made_from_plain_text_gets_no_link() -> None:
    api = API("test960")
    line = _formatted(NetworkDataLine(str(_linked()), preamble=False))
    assert not _any_link(output_payload(api, line)["spans"])


def test_a_linked_payload_survives_replay_but_the_buffer_still_refuses_the_line() -> None:
    api = API("test960")
    line = _formatted(NetworkDataLine(_linked(), preamble=False))
    payload = output_payload(api, line)
    buffer = OutputBuffer(10)
    buffer.add(payload)
    (message,) = replay_messages(buffer.snapshot())
    assert _linked_texts(message["lines"][0]["spans"]) == ["room 12"]
    assert errors(DEFS["replay"], message, ROOT) == []
    refusing = OutputBuffer(10)
    refusing.add_line(api, line)
    assert len(refusing) == 0


def _output(spans: list[dict[str, Any]]) -> dict[str, Any]:
    return {"v": 1, "type": "output", "spans": spans, "prompt": False, "record": "r1"}


def _span(**fields: Any) -> dict[str, Any]:
    span: dict[str, Any] = {"text": "t", "fg": None, "bg": None, "bold": False}
    span.update(fields)
    return span


def test_the_schema_accepts_a_linked_and_an_unlinked_output() -> None:
    assert errors(DEFS["output"], _output([_span(link=GOTO), _span()]), ROOT) == []
    assert errors(DEFS["output"], _output([_span()]), ROOT) == []


@pytest.mark.parametrize(
    "link",
    [
        {"command": "x.goto", "extra": 1},
        {"args": ["1"]},
        {"command": ""},
        {"command": "x.goto", "args": 5},
    ],
)
def test_the_schema_refuses_a_bad_link(link: dict[str, Any]) -> None:
    assert errors(DEFS["output"], _output([_span(link=link)]), ROOT) != []


def test_result_and_reply_spans_still_refuse_a_link() -> None:
    assert errors(DEFS["span"], _span(link=GOTO), ROOT) != []
    reply = {"lines": [[_span(link=GOTO)]], "data": None}
    assert errors(DEFS["reply"], reply, ROOT) != []


# --- link hints (#976) ---


def _hint_of(line: Any) -> str:
    spans = output_payload(API("test960"), _formatted(NetworkDataLine(line, preamble=False)))[
        "spans"
    ]
    (hint,) = [s["link"]["hint"] for s in spans if "link" in s]
    return str(hint)


@pytest.mark.parametrize("args", [["12"], ["a b", "it's"], "12 now", None])
def test_the_web_hint_equals_the_mxp_href_for_the_same_line(
    args: list[str] | str | None,
) -> None:
    line = link_line("Go ", OutputLink("@Groom@w", "x.goto", args), " now")
    formatted = _formatted(NetworkDataLine(line, preamble=False))
    sent = str(mxp.render_for_client(formatted, True))
    assert f'<send href="{_hint_of(line)}"' in sent.replace("&apos;", "'").replace("&quot;", '"')


def test_a_prefix_change_changes_the_hint() -> None:
    API("test960").add(
        "plugins.core.commands", "command.prefix.get", lambda: "#zz", force=True, description="x"
    )
    assert _hint_of(_linked()) == "#zz.x.goto 12"


def test_without_the_prefix_api_there_is_no_hint() -> None:
    API._class_api.pop("plugins.core.commands:command.prefix.get", None)
    line = _formatted(NetworkDataLine(_linked(), preamble=False))
    spans = output_payload(API("test960"), line)["spans"]
    assert [s["link"] for s in spans if "link" in s] == [GOTO]


def test_the_schema_accepts_a_hint_and_refuses_a_bad_one() -> None:
    good = {**GOTO, "hint": "#bp.x.goto 12"}
    assert errors(DEFS["output"], _output([_span(link=good)]), ROOT) == []
    for bad in ("", "x" * 1025, 5):
        link = {**GOTO, "hint": bad}
        assert errors(DEFS["output"], _output([_span(link=link)]), ROOT) != []


# --- prompts (#1069) ---

PROMPT: list[dict[str, Any]] = [
    {"name": "who", "label": "Who"},
    {"name": "mins", "label": "Minutes", "required": False},
]


def _prompted() -> Any:
    return link_line("Go to ", OutputLink("@Groom 12@w", "x.goto", ["12"], PROMPT), " now")


def test_a_prompted_link_reaches_the_socket_payload_with_its_prompt() -> None:
    line = _formatted(NetworkDataLine(_prompted(), preamble=False))
    message = output_payload(API("test960"), line)
    assert [s["link"] for s in message["spans"] if "link" in s] == [
        {**GOTO, "prompt": PROMPT, "hint": "#bp.x.goto 12"}
    ]
    assert errors(DEFS["output"], message, ROOT) == []


def test_the_schema_accepts_a_prompted_span_link_and_refuses_a_bad_one() -> None:
    good = _output([_span(link={**GOTO, "prompt": PROMPT})])
    assert errors(DEFS["output"], good, ROOT) == []
    for bad in ([], PROMPT * 3, [{"name": "a"}], [{"name": "a", "label": "A", "x": 1}], "x"):
        assert errors(DEFS["output"], _output([_span(link={**GOTO, "prompt": bad})]), ROOT)


def test_a_prompted_link_is_the_same_mxp_element_as_an_unprompted_one() -> None:
    prompted = _formatted(NetworkDataLine(_prompted(), preamble=False))
    plain = _formatted(NetworkDataLine(_linked(), preamble=False))
    sent = str(mxp.render_for_client(prompted, True))
    assert sent == str(mxp.render_for_client(plain, True))
    assert "prompt" not in sent


# --- prompt choices (#1073) ---

CHOICES = [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}]


def test_the_socket_schema_accepts_choices_and_refuses_default_selected_tab() -> None:
    field = {"name": "tab", "label": "Tab", "choices": CHOICES, "default": "a"}
    good = _output([_span(link={**GOTO, "prompt": [field]})])
    assert errors(DEFS["output"], good, ROOT) == []
    for bad in (
        dict(field, default_selected_tab=True),
        dict(field, choices=[]),
        dict(field, choices=[{"value": "a"}]),
        dict(field, choices=[{"value": "", "label": "A"}]),
    ):
        assert errors(DEFS["output"], _output([_span(link={**GOTO, "prompt": [bad]})]), ROOT)


# --- prompt default from a choice (#1077) ---


def test_the_socket_schema_accepts_fill_and_default_from_and_refuses_bad_ones() -> None:
    tab = {"name": "tab", "label": "Tab", "choices": [{"value": "a", "label": "A", "fill": ""}]}
    name = {"name": "name", "label": "Name", "default_from": "tab"}
    good = _output([_span(link={**GOTO, "prompt": [tab, name]})])
    assert errors(DEFS["output"], good, ROOT) == []
    long_fill = [{"value": "a", "label": "A", "fill": "f" * 129}]
    for bad in (
        dict(name, default_from=""),
        dict(name, default_from="n" * 65),
        dict(tab, choices=long_fill),
        dict(tab, choices=[{"value": "a", "label": "A", "fill": 5}]),
    ):
        assert errors(DEFS["output"], _output([_span(link={**GOTO, "prompt": [bad]})]), ROOT)


# --- prompt multi-select (#1086) ---


def test_the_socket_schema_accepts_multi_fields_and_refuses_bad_ones() -> None:
    def many(count: int) -> list[dict[str, str]]:
        return [{"value": f"v{i}", "label": f"L{i}"} for i in range(count)]

    def check(field: dict[str, Any]) -> list[str]:
        link = {**GOTO, "prompt": [field]}
        return errors(DEFS["output"], _output([_span(link=link)]), ROOT)

    multi = {"name": "p", "label": "P", "multiple": True, "default": ["v0"], "choices": many(256)}
    assert check(multi) == []
    assert check({**multi, "choices": many(257)})
    assert check({**multi, "default": [5]})
    assert check({**multi, "multiple": "yes"})
    tab = {"name": "t", "label": "T", "choices": [{"value": "a", "label": "A", "fill": ["x"]}]}
    assert check(tab) == []
    assert check({**tab, "choices": [{"value": "a", "label": "A", "fill": [5]}]})


# --- prompt option list per choice (#1098) ---


def test_the_socket_schema_accepts_options_and_refuses_bad_ones() -> None:
    def check(choices: list[dict[str, Any]]) -> list[str]:
        field = {"name": "t", "label": "T", "choices": choices}
        link = {**GOTO, "prompt": [field]}
        return errors(DEFS["output"], _output([_span(link=link)]), ROOT)

    base = {"value": "a", "label": "A"}
    assert check([{**base, "options": ["x", "y"]}]) == []
    assert check([{**base, "options": []}]) == []
    assert check([{**base, "options": "x"}])
    assert check([{**base, "options": [5]}])
    assert check([{**base, "options": [""]}])
    assert check([{**base, "options": ["o" * 129]}])
    assert check([{**base, "options": [f"v{i}" for i in range(257)]}])


# --- prompt colour field (#1102) ---


def test_the_socket_schema_accepts_a_colour_kind_and_refuses_another() -> None:
    def check(field: dict[str, Any]) -> list[str]:
        link = {**GOTO, "prompt": [field]}
        return errors(DEFS["output"], _output([_span(link=link)]), ROOT)

    field = {"name": "c", "label": "C", "kind": "colour", "default": "@r"}
    assert check(field) == []
    assert check({**field, "kind": "other"})
    assert check({**field, "kind": 5})
