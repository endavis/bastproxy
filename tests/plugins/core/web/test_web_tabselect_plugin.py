"""The web plugin raises ev_plugins.core.web_tab_selected for a tab report (#1066)."""

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from bastproxy.plugins.core.web.plugin._web import TAB_SELECTED_EVENT, WebPlugin

from .test_web_plugin import _Stub
from .test_web_plugin import stub as stub
from .test_web_routes_plugin import _login_sid, _open_socket

OWNER = "plugins.test.caller"
VIEW = "test.caller.tabbed"


def tabs_view() -> dict[str, Any]:
    tabs: list[dict[str, Any]] = [
        {"type": "tab", "id": i, "label": i, "body": []} for i in ("one", "two")
    ]
    return {"v": 1, "type": "view", "body": [{"type": "tabs", "tabs": tabs}]}


def raised(stub: _Stub) -> list[dict[str, Any]]:
    return [
        kwargs["event_args"]
        for name, args, kwargs in stub.calls
        if name == "plugins.core.events:event.raise" and args[0] == TAB_SELECTED_EVENT
    ]


def test_the_event_name_is_the_plugin_id_and_tab_selected() -> None:
    assert TAB_SELECTED_EVENT == "ev_plugins.core.web_tab_selected"


def test_the_event_is_described() -> None:
    stub: Any = _Stub.__new__(_Stub)
    stub.calls = []
    stub.plugin_id = "plugins.core.web"
    stub.api = lambda name: lambda *a, **k: stub.calls.append((name, a, k))
    WebPlugin._phook_add_tab_selected_event(stub)
    ((name, args, kwargs),) = stub.calls
    assert name == "plugins.core.events:event.add"
    assert args == (TAB_SELECTED_EVENT, "plugins.core.web")
    assert set(kwargs["arg_descriptions"]) == {
        "owner",
        "name",
        "topic",
        "tab",
        "client_id",
        "connection",
        "view_only",
    }


def test_the_raise_carries_the_report_and_the_client(stub: Any) -> None:
    connection = SimpleNamespace(client_id="abc", id="conn1", view_only=True)
    WebPlugin._raise_tab_selected(stub, OWNER, "tabbed", VIEW, "two", connection)  # type: ignore[arg-type]
    assert raised(stub) == [
        {
            "owner": OWNER,
            "name": "tabbed",
            "topic": VIEW,
            "tab": "two",
            "client_id": "abc",
            "connection": "conn1",
            "view_only": True,
        }
    ]


async def test_close_drops_the_tab_selected_handler(stub: Any) -> None:
    assert "tab_selected" in stub.server.sockets.handlers
    WebPlugin._phook_close_server(stub)
    assert "tab_selected" not in stub.server.sockets.handlers


async def _open(stub: Any) -> Any:
    stub.routes.add_provider(OWNER, "tabbed", tabs_view, None, "view", None, str)
    await stub._restart(0)
    stub.settings["publicurl"] = f"http://127.0.0.1:{stub.port}"
    sid = await _login_sid(stub)
    conn = await _open_socket(stub, sid, f"http://127.0.0.1:{stub.port}")
    await conn.recv()  # hello
    await conn.send(json.dumps({"v": 1, "type": "subscribe", "topic": VIEW}))
    async with asyncio.timeout(5):
        assert json.loads(await conn.recv())["type"] == "snapshot"
    return conn


async def _answer(conn: Any) -> dict[str, Any]:
    async with asyncio.timeout(5):
        reply: dict[str, Any] = json.loads(await conn.recv())
    return reply


async def test_a_report_over_a_real_socket_raises_the_event(stub: Any) -> None:
    conn = await _open(stub)
    await conn.send(json.dumps({"v": 1, "type": "tab_selected", "topic": VIEW, "tab": "two"}))
    # a bad report afterwards proves the first one had no reply and was handled in order
    await conn.send(json.dumps({"v": 1, "type": "tab_selected", "topic": VIEW, "tab": "nope"}))
    refusal = await _answer(conn)
    assert (refusal["code"], refusal["for"], refusal["topic"]) == (
        "unknown_tab",
        "tab_selected",
        VIEW,
    )
    (event,) = raised(stub)
    assert (event["owner"], event["name"], event["topic"], event["tab"]) == (
        OWNER,
        "tabbed",
        VIEW,
        "two",
    )
    assert event["view_only"] is False
    assert event["connection"]
    await conn.close()


async def test_a_raising_event_answers_internal(stub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    conn = await _open(stub)

    def boom(*_args: Any, **_kwargs: Any) -> None:
        msg = "boom"
        raise RuntimeError(msg)

    monkeypatch.setattr(stub, "_raise_tab_selected", boom, raising=False)
    # the handler holds the bound method made at construction, so swap the handler's notify
    stub.tab_selections._notify = boom
    await conn.send(json.dumps({"v": 1, "type": "tab_selected", "topic": VIEW, "tab": "one"}))
    reply = await _answer(conn)
    assert (reply["code"], reply["for"]) == ("internal", "tab_selected")
    await conn.close()
