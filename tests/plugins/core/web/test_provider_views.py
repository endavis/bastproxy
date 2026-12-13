"""Data providers of kind view: registration, checking at send time and links (#917)."""

import copy
import logging
from typing import Any

import pytest

from bastproxy.libs.webview import ViewBuilder, ViewError, validate_view
from bastproxy.plugins.core.web.libs._http import Request
from bastproxy.plugins.core.web.libs._store import (
    PROVIDER_KINDS,
    Provider,
    RouteTable,
    socket_fields,
)
from tests.plugins.core.web.schema_check import errors, is_valid, load_schema

from .test_call import Env as CallEnv
from .test_call import FakeConnection as CallConnection
from .test_subscribe import OWNER, TOPIC, Env

SOCKET_SCHEMA = load_schema()
BUILDER = ViewBuilder(lambda text: [{"text": text, "fg": None, "bg": None, "bold": False}])
VALID = BUILDER.view(BUILDER.text("hello"), title="Mobs")
INVALID: dict[str, Any] = {"v": 1, "type": "view", "body": [{"type": "chart"}]}


class ViewEnv(Env):
    """The subscribe test environment, with a view provider at the same topic."""

    def __init__(self) -> None:
        super().__init__()
        self.routes = RouteTable()
        self.subs._routes = lambda: self.routes
        self.data = VALID
        self.routes.add_provider(OWNER, "mobs", self.snapshot, None, "view", None, str)


@pytest.fixture
def env() -> ViewEnv:
    return ViewEnv()


def test_a_view_provider_is_added_and_columns_are_refused() -> None:
    routes = RouteTable()
    assert "view" in PROVIDER_KINDS
    topic = routes.add_provider(
        OWNER,
        "mobs",
        lambda: VALID,
        None,
        "view",
        None,
        str,
        hints={"title": "Mobs", "open_on_change": True},
    )
    assert topic == TOPIC
    with pytest.raises(ValueError, match="no columns"):
        routes.add_provider(
            OWNER,
            "other",
            lambda: VALID,
            [{"name": "a", "label": "A", "type": "text"}],
            "view",
            None,
            str,
        )


def test_socket_fields_passes_a_valid_view_and_refuses_an_invalid_one() -> None:
    provider = Provider("mobs", TOPIC, "view")
    assert socket_fields(provider, VALID) == {"data": VALID}
    with pytest.raises(ViewError):
        socket_fields(provider, INVALID)


async def test_the_data_page_serves_a_valid_view_as_json(env: ViewEnv) -> None:
    route = env.routes.provider_for_topic(TOPIC)
    assert route is not None
    result = await route.handler(Request("GET", "/data/test/caller/mobs"))
    assert result == {"kind": "json", "data": VALID}


async def test_the_data_page_refuses_an_invalid_view_and_logs_it(
    env: ViewEnv, caplog: pytest.LogCaptureFixture
) -> None:
    env.data = INVALID
    route = env.routes.provider_for_topic(TOPIC)
    assert route is not None
    with caplog.at_level(logging.ERROR), pytest.raises(ViewError):
        await route.handler(Request("GET", "/data/test/caller/mobs"))
    messages = [r.getMessage() for r in caplog.records]
    assert any(TOPIC in m and OWNER in m and "refused the view" in m for m in messages)


async def test_subscribing_to_an_invalid_view_sends_only_snapshot_failed(
    env: ViewEnv, caplog: pytest.LogCaptureFixture
) -> None:
    env.data = INVALID
    connection = env.connect()
    with caplog.at_level(logging.ERROR):
        await env.send(connection, "subscribe", topic=TOPIC)
    assert [(m["type"], m["code"]) for m in connection.sent] == [("error", "snapshot_failed")]
    assert "data" not in str(connection.sent)
    assert connection.subscriptions == set()
    assert any(TOPIC in r.getMessage() and OWNER in r.getMessage() for r in caplog.records)
    assert all(r.exc_info is None for r in caplog.records if "refused the view" in r.getMessage())


async def test_an_invalid_update_sends_only_snapshot_failed_and_the_next_valid_one_goes(
    env: ViewEnv,
) -> None:
    connection = env.connect()
    await env.follow(connection)
    env.data = INVALID
    await env.subs._flush(TOPIC)
    assert [(m["type"], m["code"]) for m in connection.sent] == [("error", "snapshot_failed")]
    connection.sent.clear()
    env.data = VALID
    await env.subs._flush(TOPIC)
    assert [m["type"] for m in connection.sent] == ["update"]
    assert connection.sent[0]["data"] == VALID


async def test_snapshot_and_update_of_a_view_pass_the_socket_schema(env: ViewEnv) -> None:
    connection = env.connect()
    await env.send(connection, "subscribe", topic=TOPIC)
    await env.subs._flush(TOPIC)
    assert [m["type"] for m in connection.sent] == ["snapshot", "update"]
    for message in connection.sent:
        assert is_valid(SOCKET_SCHEMA, message)


def test_a_link_is_a_valid_socket_call() -> None:
    link = BUILDER.link("core.web.status", ["-x", "a b"])
    message = {"v": 1, "type": "call", "id": "1", **link}
    assert is_valid(SOCKET_SCHEMA, message)


async def test_a_link_is_refused_for_a_view_only_session_and_runs_otherwise() -> None:
    env = CallEnv()
    link = BUILDER.link("core.web.status", ["-x", "a b"])
    view_only = CallConnection(view_only=True)
    await env.send(view_only, id="1", **link)
    assert env.runs == []
    assert view_only.sent[0]["code"] == "view_only"
    await env.send(CallConnection(), id="2", **link)
    assert env.runs == [("core.web.status", "-x 'a b'")]


def test_socket_fields_sends_none_of_a_view_as_no_data_and_still_refuses_other_values() -> None:
    provider = Provider("mobs", TOPIC, "view")
    assert socket_fields(provider, None) == {"data": None}
    bad_values: list[Any] = ["text", {}]
    for bad in bad_values:
        with pytest.raises(ViewError):
            socket_fields(provider, bad)


async def test_none_of_a_view_goes_out_as_null_on_snapshot_and_update(env: ViewEnv) -> None:
    env.data = None
    connection = env.connect()
    await env.send(connection, "subscribe", topic=TOPIC)
    await env.subs._flush(TOPIC)
    assert [m["type"] for m in connection.sent] == ["snapshot", "update"]
    for message in connection.sent:
        assert message["data"] is None
        assert is_valid(SOCKET_SCHEMA, message)


async def test_the_data_page_serves_none_of_a_view_as_json_null(env: ViewEnv) -> None:
    env.data = None
    route = env.routes.provider_for_topic(TOPIC)
    assert route is not None
    result = await route.handler(Request("GET", "/data/test/caller/mobs"))
    assert result == {"kind": "json", "data": None}


def test_a_menu_item_is_a_valid_socket_call() -> None:
    entry = BUILDER.menu_item("Go", "core.web.status", ["-x", "a b"], checked=True)
    call = {key: value for key, value in entry.items() if key in ("command", "args")}
    message = {"v": 1, "type": "call", "id": "1", **call}
    assert is_valid(SOCKET_SCHEMA, message)


# --- link hints (#976) ---

HINTED = BUILDER.view(
    BUILDER.text("go", link={"command": "x.goto", "args": ["a b"]}),
    menu=[
        BUILDER.menu_item("Go", "x.goto", "12"),
        BUILDER.menu_item("Shown"),
    ],
)


def test_socket_fields_adds_hints_to_links_and_menu_items_with_a_command() -> None:
    provider = Provider("mobs", TOPIC, "view")
    before = copy.deepcopy(HINTED)
    data = socket_fields(provider, HINTED, "#bp")["data"]
    assert data["body"][0]["lines"][0]["spans"][0]["link"]["hint"] == "#bp.x.goto 'a b'"
    assert data["menu"][0]["hint"] == "#bp.x.goto 12"
    assert "hint" not in data["menu"][1]
    assert before == HINTED
    assert "hint" not in str(socket_fields(provider, HINTED)["data"])
    assert socket_fields(provider, HINTED, None)["data"] == HINTED


def test_socket_fields_replaces_a_supplied_hint_and_drops_one_it_cannot_build() -> None:
    provider = Provider("mobs", TOPIC, "view")
    supplied = copy.deepcopy(HINTED)
    supplied["menu"][0]["hint"] = "rm -rf"
    supplied["menu"][1] = {"label": "Long", "command": "x.goto", "args": "y" * 2000}
    supplied["menu"][1]["hint"] = "stale"
    data = socket_fields(provider, supplied, "#bp")["data"]
    assert data["menu"][0]["hint"] == "#bp.x.goto 12"
    assert "hint" not in data["menu"][1]


def test_the_view_with_hints_still_matches_the_schema() -> None:
    provider = Provider("mobs", TOPIC, "view")
    data = socket_fields(provider, HINTED, "#bp")["data"]
    assert is_valid(SOCKET_SCHEMA["$defs"]["link"], data["body"][0]["lines"][0]["spans"][0]["link"])


async def test_subscription_frames_carry_hints_and_follow_a_prefix_change(env: ViewEnv) -> None:
    env.data = HINTED
    prefix = ["#bp"]
    env.subs._prefix = lambda: prefix[0]
    connection = env.connect()
    await env.send(connection, "subscribe", topic=TOPIC)
    assert connection.sent[-1]["data"]["menu"][0]["hint"] == "#bp.x.goto 12"
    prefix[0] = "#zz"
    await env.subs._flush(TOPIC)
    assert connection.sent[-1]["type"] == "update"
    assert connection.sent[-1]["data"]["menu"][0]["hint"] == "#zz.x.goto 12"


async def test_the_data_page_serves_no_hint(env: ViewEnv) -> None:
    env.data = HINTED
    route = env.routes.provider_for_topic(TOPIC)
    assert route is not None
    result = await route.handler(Request("GET", "/data/test/caller/mobs"))
    assert "hint" not in str(result)


def test_socket_fields_adds_hints_to_links_inside_details() -> None:
    provider = Provider("mobs", TOPIC, "view")
    view = BUILDER.view(
        BUILDER.details(
            "head",
            BUILDER.text("go", link={"command": "x.goto", "args": "1"}),
            BUILDER.details(
                "inner", BUILDER.text("again", link={"command": "x.goto", "args": "2"})
            ),
        ),
    )
    data = socket_fields(provider, view, "#bp")["data"]
    outer = data["body"][0]
    assert outer["body"][0]["lines"][0]["spans"][0]["link"]["hint"] == "#bp.x.goto 1"
    inner = outer["body"][1]
    assert inner["body"][0]["lines"][0]["spans"][0]["link"]["hint"] == "#bp.x.goto 2"
    assert "hint" not in str(view)


def test_socket_fields_sends_a_copy_span_unchanged() -> None:
    provider = Provider("mobs", TOPIC, "view")
    view = BUILDER.view(BUILDER.details("head", BUILDER.text("a", copy="x\ny")))
    assert socket_fields(provider, view, "#bp")["data"] == view


def test_socket_fields_keeps_a_tooltip_beside_the_added_link_hint() -> None:
    provider = Provider("mobs", TOPIC, "view")
    view = BUILDER.view(
        BUILDER.text("a", link={"command": "x.goto", "args": "1"}, tooltip="Go to room 1")
    )
    data = socket_fields(provider, view, "#bp")["data"]
    span = data["body"][0]["lines"][0]["spans"][0]
    assert span["tooltip"] == "Go to room 1"
    assert span["link"]["hint"] == "#bp.x.goto 1"
    assert "tooltip" not in view["body"][0]["lines"][0]["spans"][0]["link"]


# --- submenu hints (#1068) ---


def test_socket_fields_hints_the_items_inside_a_submenu() -> None:
    provider = Provider("mobs", TOPIC, "view")
    view = BUILDER.view(
        BUILDER.text("go"),
        menu=[
            BUILDER.menu_item(
                "More",
                items=[BUILDER.menu_item("Go", "x.goto", "12"), BUILDER.menu_item("Shown")],
            )
        ],
    )
    before = copy.deepcopy(view)
    data = socket_fields(provider, view, "#bp")["data"]
    entry = data["menu"][0]
    assert "hint" not in entry
    assert entry["items"][0]["hint"] == "#bp.x.goto 12"
    assert "hint" not in entry["items"][1]
    assert view == before
    validate_view(data)


def test_socket_fields_replaces_or_drops_a_stale_hint_inside_a_submenu() -> None:
    provider = Provider("mobs", TOPIC, "view")
    inner = [
        {"label": "A", "command": "x.goto", "args": "12", "hint": "rm -rf"},
        {"label": "B", "command": "x.goto", "args": "y" * 2000, "hint": "stale"},
    ]
    view = BUILDER.view(BUILDER.text("go"), menu=[{"label": "More", "items": inner}])
    items = socket_fields(provider, view, "#bp")["data"]["menu"][0]["items"]
    assert items[0]["hint"] == "#bp.x.goto 12"
    assert "hint" not in items[1]


# --- prompts (#1069) ---

PROMPT_FIELDS = [
    BUILDER.prompt_field("who", "Who"),
    BUILDER.prompt_field("mins", "Minutes", default="30", required=False),
]


def _prompted_view() -> dict[str, Any]:
    link = BUILDER.link("x.mute", ["chat"], PROMPT_FIELDS)
    return BUILDER.view(
        BUILDER.text("mute", link=link),
        menu=[
            BUILDER.menu_item("Mute", "x.mute", ["chat"], prompt=PROMPT_FIELDS),
            BUILDER.menu_item(
                "More", items=[BUILDER.menu_item("In", "x.in", prompt=PROMPT_FIELDS)]
            ),
        ],
    )


def test_a_prompted_link_matches_the_socket_schema_and_a_bad_one_does_not() -> None:
    link = BUILDER.link("x.mute", ["chat"], PROMPT_FIELDS)
    link_def = SOCKET_SCHEMA["$defs"]["link"]
    assert errors(link_def, link, SOCKET_SCHEMA) == []
    for bad in ([], PROMPT_FIELDS * 3, [{"name": "a"}], [dict(PROMPT_FIELDS[0], extra=1)]):
        assert errors(link_def, {**link, "prompt": bad}, SOCKET_SCHEMA) != []


def test_the_hint_keeps_the_prompt_and_is_the_fixed_command_line() -> None:
    provider = Provider("mobs", TOPIC, "view")
    view = _prompted_view()
    before = copy.deepcopy(view)
    data = socket_fields(provider, view, "#bp")["data"]
    link = data["body"][0]["lines"][0]["spans"][0]["link"]
    assert link["prompt"] == PROMPT_FIELDS
    assert link["hint"] == "#bp.x.mute chat"
    assert data["menu"][0]["prompt"] == PROMPT_FIELDS
    assert data["menu"][0]["hint"] == "#bp.x.mute chat"
    assert data["menu"][1]["items"][0]["prompt"] == PROMPT_FIELDS
    assert data["menu"][1]["items"][0]["hint"] == "#bp.x.in"
    assert view == before
    validate_view(data)


@pytest.mark.parametrize(
    ("fixed", "typed", "line"),
    [
        (["chat"], ["Ann", "5"], "chat Ann 5"),
        (["chat"], ["Ann"], "chat Ann"),
        (["chat"], ["Ann Lee", "5"], "chat 'Ann Lee' 5"),
        ("chat now", ["Ann"], "'chat now' Ann"),
        (None, ["Ann"], "Ann"),
        ([], ["Ann"], "Ann"),
    ],
    ids=["both", "trailing blank dropped", "quoted", "string args is one element", "none", "empty"],
)
async def test_the_typed_values_are_appended_after_the_fixed_args(
    fixed: Any, typed: list[str], line: str
) -> None:
    # what a client does: fixed args as a list (a string is one element), then each typed value
    env = CallEnv()
    link = BUILDER.link("x.mute", fixed, PROMPT_FIELDS)
    base = [] if link.get("args") is None else link["args"]
    args = [*([base] if isinstance(base, str) else base), *typed]
    call = {"command": link["command"], "args": args}
    assert is_valid(SOCKET_SCHEMA, {"v": 1, "type": "call", "id": "1", **call})
    await env.send(CallConnection(), id="1", **call)
    assert env.runs == [("x.mute", line)]
