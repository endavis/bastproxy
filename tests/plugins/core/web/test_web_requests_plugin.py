"""The web plugin's request APIs, unload clean-up, reload and a real socket round trip (#918)."""

import asyncio
import inspect
import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from bastproxy.plugins.core.web.libs._ping import Pings
from bastproxy.plugins.core.web.libs._request import Requests, RequestTable
from bastproxy.plugins.core.web.plugin._web import WebPlugin

from .test_web_plugin import _Stub
from .test_web_routes_plugin import _login_sid, _open_socket

OWNER = "plugins.test.caller"
FULL = "test.caller.echo"


def echo(data: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "data": {"data": data, "context": context}}


@pytest.fixture
async def stub(tmp_path: Path) -> AsyncIterator[Any]:
    plugin: Any = _Stub(tmp_path)
    plugin.requests = RequestTable()
    plugin.socket_requests = Requests(plugin.server.sockets, lambda: plugin.requests)
    plugin.socket_pings = Pings(plugin.server.sockets)
    yield plugin
    plugin.server.close()
    await plugin.server.wait_closed()


def test_add_returns_the_full_name(stub: Any) -> None:
    assert WebPlugin._api_web_request_add(stub, OWNER, "echo", echo) == FULL
    assert stub.requests.names() == [FULL]


def test_add_for_another_plugin_is_refused_and_logged(
    stub: Any, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR):
        result = WebPlugin._api_web_request_add(stub, "plugins.other.thing", "echo", echo)
    assert result is None
    assert stub.requests.names() == []
    assert any("not the calling plugin" in r.getMessage() for r in caplog.records)


def test_a_bad_name_is_refused_and_logged(stub: Any, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR):
        assert WebPlugin._api_web_request_add(stub, OWNER, "Bad Name", echo) is None
    assert any("invalid request name" in r.getMessage() for r in caplog.records)


def test_an_owner_that_is_not_a_plugin_id_is_refused(stub: Any) -> None:
    stub.caller = "nope"
    assert WebPlugin._api_web_request_add(stub, "nope", "echo", echo) is None


def test_remove_returns_the_count(stub: Any) -> None:
    WebPlugin._api_web_request_add(stub, OWNER, "echo", echo)
    WebPlugin._api_web_request_add(stub, OWNER, "other", echo)
    assert WebPlugin._api_web_request_remove(stub, OWNER) == 2
    assert stub.requests.names() == []


def test_unload_drops_the_requests_of_the_plugin(stub: Any) -> None:
    WebPlugin._api_web_request_add(stub, OWNER, "echo", echo)
    stub.unloaded = "plugins.someone.else"
    WebPlugin._eventcb_plugin_unloaded_requests(stub)
    assert stub.requests.names() == [FULL]
    stub.unloaded = OWNER
    WebPlugin._eventcb_plugin_unloaded_requests(stub)
    assert stub.requests.names() == []


def test_close_drops_the_request_handler(stub: Any) -> None:
    assert "request" in stub.server.sockets.handlers
    WebPlugin._phook_close_requests(stub)
    assert "request" not in stub.server.sockets.handlers


def test_close_drops_the_ping_handler(stub: Any) -> None:
    assert "ping" in stub.server.sockets.handlers
    WebPlugin._phook_close_pings(stub)
    assert "ping" not in stub.server.sockets.handlers


def test_requests_are_saved_on_reload() -> None:
    source = inspect.getsource(WebPlugin._phook_init_plugin)
    saved = source.split("attributes_to_save_on_reload", 1)[1]
    assert '"requests"' in saved


async def test_a_request_over_a_real_socket(stub: Any) -> None:
    WebPlugin._api_web_request_add(stub, OWNER, "echo", echo)
    await stub._restart(0)
    stub.settings["publicurl"] = f"http://127.0.0.1:{stub.port}"
    sid = await _login_sid(stub)
    conn = await _open_socket(stub, sid, f"http://127.0.0.1:{stub.port}")
    await conn.recv()  # hello
    await conn.send(
        json.dumps({"v": 1, "type": "request", "id": "r", "name": FULL, "data": {"a": 1}})
    )
    async with asyncio.timeout(5):
        reply = json.loads(await conn.recv())
    assert reply["type"] == "response"
    assert (reply["id"], reply["name"], reply["ok"]) == ("r", FULL, True)
    assert reply["data"]["data"] == {"a": 1}
    assert reply["data"]["context"]["view_only"] is False
    await conn.send(json.dumps({"v": 1, "type": "request", "id": "u", "name": "no.such"}))
    async with asyncio.timeout(5):
        refusal = json.loads(await conn.recv())
    assert (refusal["code"], refusal["id"]) == ("unknown_request", "u")
    await conn.close()
