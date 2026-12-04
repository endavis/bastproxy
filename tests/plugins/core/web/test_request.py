"""Socket requests: the table, the envelope checks, view-only, results and the schema (#918)."""

import asyncio
from typing import Any

import pytest

from bastproxy.plugins.core.web.libs._request import (
    MAX_REQUEST_NAME,
    REQUEST_TIMEOUT,
    Requests,
    RequestTable,
)
from bastproxy.plugins.core.web.libs._ws import SocketHub

from .schema_check import errors, load_schema

OWNER = "plugins.web.layouts"
FULL = "web.layouts.save"


class FakeConnection:
    id = "conn1"

    def __init__(self, view_only: bool = False) -> None:
        self.sent: list[dict[str, Any]] = []
        self.view_only = view_only

    def send(self, message: dict[str, Any]) -> bool:
        self.sent.append(message)
        return True


class Env:
    def __init__(self) -> None:
        self.hub = SocketHub()
        self.table = RequestTable()
        self.requests = Requests(self.hub, lambda: self.table, timeout=0.05)
        self.seen: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def echo(self, data: dict[str, Any], context: dict[str, Any]) -> Any:
        self.seen.append((data, context))
        return {"ok": True, "data": {"echo": data}}

    async def send(self, connection: FakeConnection, **fields: Any) -> None:
        handler: Any = self.hub.handlers["request"]
        result = handler(connection, {"v": 1, "type": "request", **fields})
        if asyncio.iscoroutine(result):
            await result


@pytest.fixture
def env() -> Env:
    return Env()


# the table


def test_the_full_name_is_the_owner_path_and_the_name() -> None:
    table = RequestTable()
    assert table.add(OWNER, "save", lambda d, c: None) == FULL
    assert table.add("plugins.core.web", "x", lambda d, c: None) == "core.web.x"
    assert table.names() == ["core.web.x", FULL]
    registration = table.get(FULL)
    assert registration is not None
    assert (registration.owner, registration.view_only) == (OWNER, False)


@pytest.mark.parametrize("handler", [None, "save", 5, {}])
def test_a_handler_that_is_not_callable_is_refused(handler: object) -> None:
    table = RequestTable()
    with pytest.raises(ValueError, match="not callable"):
        table.add(OWNER, "save", handler)
    assert table.names() == []


@pytest.mark.parametrize("name", ["", "Save", "a b", "a.b", "-a", "_a", "a/b", "ä"])
def test_a_bad_name_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match="invalid request name"):
        RequestTable().add(OWNER, name, lambda d, c: None)


def test_a_name_with_a_dash_digit_and_underscore_is_valid() -> None:
    assert RequestTable().add(OWNER, "a1_b-c", lambda d, c: None) == "web.layouts.a1_b-c"


def test_a_full_name_over_the_limit_is_refused() -> None:
    table = RequestTable()
    name = "a" * (MAX_REQUEST_NAME - len("web.layouts.") + 1)
    with pytest.raises(ValueError, match="longer than"):
        table.add(OWNER, name, lambda d, c: None)
    assert table.add(OWNER, name[:-1], lambda d, c: None) == f"web.layouts.{name[:-1]}"


def test_the_same_owner_replaces_and_another_owner_conflicts() -> None:
    table = RequestTable()

    def first(d: dict[str, Any], c: dict[str, Any]) -> None:
        return None

    def second(d: dict[str, Any], c: dict[str, Any]) -> None:
        return None

    table.add(OWNER, "save", first)
    table.add(OWNER, "save", second, view_only=True)
    registration = table.get(FULL)
    assert registration is not None
    assert (registration.handler, registration.view_only) == (second, True)
    # the owner path is the name, so a conflict needs an owner that maps to the same path
    table._items[FULL] = type(registration)("plugins.other.owner", FULL, first, False)
    with pytest.raises(ValueError, match="already served"):
        table.add(OWNER, "save", second)


def test_remove_drops_only_the_owners_requests() -> None:
    table = RequestTable()
    table.add(OWNER, "save", lambda d, c: None)
    table.add(OWNER, "load", lambda d, c: None)
    table.add("plugins.core.web", "x", lambda d, c: None)
    assert table.remove(OWNER) == 2
    assert table.names() == ["core.web.x"]
    assert table.remove(OWNER) == 0


# dispatch


async def test_a_request_gets_a_response_with_the_data(env: Env) -> None:
    env.table.add(OWNER, "save", env.echo)
    connection = FakeConnection()
    await env.send(connection, id="r1", name=FULL, data={"a": 1})
    assert connection.sent == [
        {
            "v": 1,
            "type": "response",
            "id": "r1",
            "name": FULL,
            "ok": True,
            "data": {"echo": {"a": 1}},
        }
    ]
    assert env.seen == [({"a": 1}, {"view_only": False, "connection": "conn1"})]


async def test_data_may_be_left_out(env: Env) -> None:
    env.table.add(OWNER, "save", env.echo)
    connection = FakeConnection()
    await env.send(connection, id=7, name=FULL)
    assert connection.sent[0]["data"] == {"echo": {}}
    assert connection.sent[0]["id"] == 7


async def test_an_async_handler_is_awaited(env: Env) -> None:
    async def handler(data: dict[str, Any], context: dict[str, Any]) -> Any:
        await asyncio.sleep(0)
        return {"ok": True, "data": [1]}

    env.table.add(OWNER, "save", handler)
    connection = FakeConnection()
    await env.send(connection, id="a", name=FULL)
    assert connection.sent[0]["data"] == [1]


async def test_an_ok_false_result_carries_the_code_and_message(env: Env) -> None:
    env.table.add(
        OWNER, "save", lambda d, c: {"ok": False, "code": "name_taken", "message": "taken"}
    )
    connection = FakeConnection()
    await env.send(connection, id="a", name=FULL)
    assert connection.sent == [
        {
            "v": 1,
            "type": "response",
            "id": "a",
            "name": FULL,
            "ok": False,
            "code": "name_taken",
            "message": "taken",
        }
    ]


@pytest.mark.parametrize(
    "result",
    [
        None,
        "x",
        {},
        {"ok": 1, "data": 1},
        {"ok": False},
        {"ok": False, "code": "", "message": "m"},
        {"ok": False, "code": 3, "message": "m"},
        {"ok": False, "code": "c", "message": 3},
    ],
)
async def test_a_malformed_result_is_an_error_response(env: Env, result: Any) -> None:
    env.table.add(OWNER, "save", lambda d, c: result)
    connection = FakeConnection()
    await env.send(connection, id="a", name=FULL)
    (reply,) = connection.sent
    assert (reply["type"], reply["ok"], reply["code"]) == ("response", False, "error")


async def test_a_handler_that_raises_is_an_error_response(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(data: dict[str, Any], context: dict[str, Any]) -> Any:
        msg = "secret detail"
        raise RuntimeError(msg)

    env.table.add(OWNER, "save", boom)
    connection = FakeConnection()
    await env.send(connection, id="a", name=FULL)
    (reply,) = connection.sent
    assert (reply["ok"], reply["code"]) == (False, "error")
    assert "secret detail" not in reply["message"]


async def test_a_slow_handler_times_out(env: Env) -> None:
    async def slow(data: dict[str, Any], context: dict[str, Any]) -> Any:
        await asyncio.sleep(5)

    env.table.add(OWNER, "save", slow)
    connection = FakeConnection()
    await env.send(connection, id="a", name=FULL)
    (reply,) = connection.sent
    assert (reply["ok"], reply["code"]) == (False, "timeout")


def test_the_timeout_is_below_the_handler_timeout() -> None:
    from bastproxy.plugins.core.web.libs._http import HANDLER_TIMEOUT

    assert REQUEST_TIMEOUT == 25.0
    assert REQUEST_TIMEOUT < HANDLER_TIMEOUT


# refusals


@pytest.mark.parametrize("request_id", [None, "", "x" * 65, True, 1.5, [1]])
async def test_a_bad_id_is_refused_without_an_id(env: Env, request_id: Any) -> None:
    env.table.add(OWNER, "save", env.echo)
    connection = FakeConnection()
    fields: dict[str, Any] = {"name": FULL}
    if request_id is not None:
        fields["id"] = request_id
    await env.send(connection, **fields)
    (reply,) = connection.sent
    assert (reply["type"], reply["code"], reply["for"]) == ("error", "bad_message", "request")
    assert "id" not in reply
    assert env.seen == []


@pytest.mark.parametrize("name", [None, "", 5, ["a"], "n" * (MAX_REQUEST_NAME + 1)])
async def test_a_bad_name_is_refused_with_the_id(env: Env, name: Any) -> None:
    connection = FakeConnection()
    await env.send(connection, id="a", name=name)
    (reply,) = connection.sent
    assert (reply["code"], reply["id"], reply["for"]) == ("bad_message", "a", "request")


@pytest.mark.parametrize("data", [None, [], "x", 3])
async def test_data_that_is_not_an_object_is_refused(env: Env, data: Any) -> None:
    env.table.add(OWNER, "save", env.echo)
    connection = FakeConnection()
    await env.send(connection, id="a", name=FULL, data=data)
    (reply,) = connection.sent
    assert (reply["code"], reply["id"]) == ("bad_message", "a")
    assert env.seen == []


async def test_a_missing_request_is_unknown_request(env: Env) -> None:
    connection = FakeConnection()
    await env.send(connection, id="a", name="no.such")
    (reply,) = connection.sent
    assert (reply["type"], reply["code"], reply["id"]) == ("error", "unknown_request", "a")
    assert reply["for"] == "request"


async def test_view_only_is_refused_unless_the_registration_allows_it(env: Env) -> None:
    env.table.add(OWNER, "save", env.echo)
    env.table.add(OWNER, "load", env.echo, view_only=True)
    connection = FakeConnection(view_only=True)
    await env.send(connection, id="a", name=FULL)
    await env.send(connection, id="b", name="web.layouts.load")
    refused, allowed = connection.sent
    assert (refused["type"], refused["code"], refused["id"]) == ("error", "view_only", "a")
    assert allowed["ok"] is True
    assert env.seen == [({}, {"view_only": True, "connection": "conn1"})]


async def test_the_table_is_looked_up_at_each_request(env: Env) -> None:
    env.table = RequestTable()
    env.table.add(OWNER, "save", env.echo)
    connection = FakeConnection()
    await env.send(connection, id="a", name=FULL)
    assert connection.sent[0]["ok"] is True


def test_close_unregisters_the_handler(env: Env) -> None:
    assert "request" in env.hub.handlers
    env.requests.close()
    assert "request" not in env.hub.handlers


# the schema

SCHEMA = load_schema()


def _valid(message: dict[str, Any]) -> bool:
    return not errors(SCHEMA, message)


@pytest.mark.parametrize(
    "message",
    [
        {"v": 1, "type": "request", "id": "a", "name": FULL},
        {"v": 1, "type": "request", "id": 3, "name": FULL, "data": {}},
        {"v": 1, "type": "request", "id": "a", "name": FULL, "data": {"x": [1, None]}},
        {"v": 1, "type": "request", "id": "a", "name": "n" * MAX_REQUEST_NAME},
        {"v": 1, "type": "response", "id": "a", "name": FULL, "ok": True, "data": None},
        {"v": 1, "type": "response", "id": "a", "name": FULL, "ok": True, "data": [1]},
        {
            "v": 1,
            "type": "response",
            "id": "a",
            "name": FULL,
            "ok": False,
            "code": "timeout",
            "message": "m",
        },
        {
            "v": 1,
            "type": "error",
            "code": "unknown_request",
            "message": "m",
            "for": "request",
            "id": "a",
        },
    ],
)
def test_valid_samples_pass_the_schema(message: dict[str, Any]) -> None:
    assert _valid(message)


@pytest.mark.parametrize(
    "message",
    [
        {"v": 1, "type": "request", "id": "a"},
        {"v": 1, "type": "request", "name": FULL},
        {"v": 1, "type": "request", "id": "a", "name": ""},
        {"v": 1, "type": "request", "id": "a", "name": "n" * (MAX_REQUEST_NAME + 1)},
        {"v": 1, "type": "request", "id": "a", "name": FULL, "data": []},
        {"v": 1, "type": "request", "id": "a", "name": FULL, "extra": 1},
        {"v": 1, "type": "response", "id": "a", "name": FULL, "ok": True},
        {"v": 1, "type": "response", "id": "a", "name": FULL, "ok": False, "code": "c"},
        {"v": 1, "type": "response", "id": "a", "name": FULL, "ok": False, "message": "m"},
        {
            "v": 1,
            "type": "response",
            "id": "a",
            "name": FULL,
            "ok": True,
            "data": 1,
            "code": "c",
        },
    ],
)
def test_malformed_messages_fail_the_schema(message: dict[str, Any]) -> None:
    assert not _valid(message)


async def test_the_live_responses_and_errors_validate(env: Env) -> None:
    env.table.add(OWNER, "save", env.echo, view_only=False)
    env.table.add(OWNER, "bad", lambda d, c: {"ok": False, "code": "x", "message": "m"})
    connection = FakeConnection(view_only=True)
    plain = FakeConnection()
    await env.send(plain, id="a", name=FULL, data={"k": 1})
    await env.send(plain, id="b", name="web.layouts.bad")
    await env.send(plain, id="c", name="nope")
    await env.send(plain, id="d", name=FULL, data=[])
    await env.send(connection, id="e", name=FULL)
    assert len(plain.sent) + len(connection.sent) == 5
    for message in plain.sent + connection.sent:
        assert _valid(message), message


def test_the_name_limit_equals_the_schema() -> None:
    assert SCHEMA["$defs"]["requestName"]["maxLength"] == MAX_REQUEST_NAME
