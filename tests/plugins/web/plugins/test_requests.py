"""The plugin requests: list, get, set, the codes, secrets and view-only (#919)."""

import asyncio
import json
from typing import Any

import pytest

from bastproxy.plugins.core.settings.libs._settinginfo import SettingInfo
from bastproxy.plugins.core.web.libs._request import Requests, RequestTable
from bastproxy.plugins.core.web.libs._ws import SocketHub
from bastproxy.plugins.web.plugins.libs._requests import PluginRequests

from ._world import ALPHA, World

OWNER = "plugins.web.plugins"


class FakeConnection:
    id = "c1"

    def __init__(self, view_only: bool = False) -> None:
        self.sent: list[dict[str, Any]] = []
        self.view_only = view_only

    def send(self, message: dict[str, Any]) -> bool:
        self.sent.append(message)
        return True


class Env:
    """The requests registered in a real request table, as the plugin does."""

    def __init__(self) -> None:
        self.world = World()
        self.hub = SocketHub()
        self.table = RequestTable()
        Requests(self.hub, lambda: self.table)
        for name, (handler, view_only) in PluginRequests(self.world.api).table().items():
            self.table.add(OWNER, name, handler, view_only=view_only)
        self.counter = 0

    async def call(
        self, name: str, data: dict[str, Any] | None = None, *, view_only: bool = False
    ) -> dict[str, Any]:
        self.counter += 1
        connection = FakeConnection(view_only)
        message: dict[str, Any] = {
            "v": 1,
            "type": "request",
            "id": self.counter,
            "name": f"web.plugins.{name}",
        }
        if data is not None:
            message["data"] = data
        handler: Any = self.hub.handlers["request"]
        result = handler(connection, message)
        if asyncio.iscoroutine(result):
            await result
        (reply,) = connection.sent
        return reply


@pytest.fixture
def env() -> Env:
    return Env()


def code(reply: dict[str, Any]) -> str:
    assert reply["ok"] is False, reply
    return str(reply["code"])


async def test_list(env: Env) -> None:
    reply = await env.call("list")
    assert reply["ok"] is True
    assert [p["id"] for p in reply["data"]["plugins"]] == sorted(env.world.loaded)


async def test_get(env: Env) -> None:
    reply = await env.call("get", {"plugin": ALPHA})
    assert reply["ok"] is True
    assert reply["data"]["plugin"]["id"] == ALPHA
    assert [c["name"] for c in reply["data"]["commands"]] == ["go"]


@pytest.mark.parametrize("data", [{}, {"plugin": 5}, {"plugin": ""}])
async def test_get_needs_a_plugin(env: Env, data: dict[str, Any]) -> None:
    assert code(await env.call("get", data)) == "bad_request"


async def test_get_of_an_unknown_plugin(env: Env) -> None:
    assert code(await env.call("get", {"plugin": "plugins.demo.nope"})) == "unknown_plugin"


async def test_set_changes_a_setting(env: Env) -> None:
    reply = await env.call("set", {"plugin": ALPHA, "setting": "count", "value": "9"})
    assert reply["ok"] is True
    assert reply["data"]["value"] == 9
    assert reply["data"]["message"] == f"{ALPHA} : count is now set to 9"
    assert env.world.values[ALPHA]["count"] == 9


async def test_set_default_resets(env: Env) -> None:
    await env.call("set", {"plugin": ALPHA, "setting": "count", "value": "9"})
    reply = await env.call("set", {"plugin": ALPHA, "setting": "count", "default": True})
    assert reply["ok"] is True
    assert reply["data"]["value"] == 5
    assert "reset to its default" in reply["data"]["message"]


@pytest.mark.parametrize(
    "data",
    [
        {"setting": "count", "value": "1"},
        {"plugin": ALPHA, "value": "1"},
        {"plugin": ALPHA, "setting": "count"},
        {"plugin": ALPHA, "setting": "count", "value": 3},
        {"plugin": ALPHA, "setting": "count", "value": None},
        {"plugin": ALPHA, "setting": "count", "default": False},
        {"plugin": ALPHA, "setting": "count", "default": "yes"},
        {"plugin": ALPHA, "setting": "count", "default": True, "value": "3"},
        {"plugin": ALPHA, "setting": 4, "value": "3"},
    ],
)
async def test_malformed_set_is_refused_and_changes_nothing(env: Env, data: dict[str, Any]) -> None:
    assert code(await env.call("set", data)) == "bad_request"
    assert env.world.set_calls == []


async def test_set_of_an_unknown_plugin(env: Env) -> None:
    reply = await env.call("set", {"plugin": "plugins.demo.nope", "setting": "a", "value": "1"})
    assert code(reply) == "unknown_plugin"


@pytest.mark.parametrize(
    ("setting", "value"),
    [("count", "0"), ("count", "abc"), ("fixed", "z"), ("nothing", "z"), ("inner", "z")],
)
async def test_a_bad_value_gives_the_message_of_the_set_command(
    env: Env, setting: str, value: str
) -> None:
    reply = await env.call("set", {"plugin": ALPHA, "setting": setting, "value": value})
    expected = env.world.from_user(setting, value, ALPHA)
    assert expected[0] is False
    assert code(reply) == "invalid"
    assert reply["message"] == "\n".join(expected[1])


async def test_the_messages_are_the_expected_ones(env: Env) -> None:
    for value, text in {"0": "must be positive", "abc": "Cannot convert abc to int"}.items():
        reply = await env.call("set", {"plugin": ALPHA, "setting": "count", "value": value})
        assert reply["message"] == text
    reply = await env.call("set", {"plugin": ALPHA, "setting": "fixed", "value": "z"})
    assert reply["message"] == "fixed is a readonly setting"
    reply = await env.call("set", {"plugin": ALPHA, "setting": "inner", "value": "z"})
    assert "does not exist" in reply["message"]
    assert env.world.values[ALPHA]["inner"] == "i"


async def test_a_secret_setting_is_changed_without_its_value_in_the_answer(env: Env) -> None:
    reply = await env.call("set", {"plugin": ALPHA, "setting": "token", "value": "newsekrit"})
    assert reply["ok"] is True
    assert "value" not in reply["data"]
    assert "message" not in reply["data"]
    assert "newsekrit" not in json.dumps(reply)
    assert env.world.values[ALPHA]["token"] == "newsekrit"


async def test_a_refused_secret_value_is_not_echoed(env: Env) -> None:
    env.world.settings[ALPHA]["token"].stype = int
    reply = await env.call("set", {"plugin": ALPHA, "setting": "token", "value": "notanumber"})
    assert code(reply) == "invalid"
    assert "notanumber" not in json.dumps(reply)


async def test_secrets_are_absent_from_list_and_get(env: Env) -> None:
    text = json.dumps(await env.call("list")) + json.dumps(await env.call("get", {"plugin": ALPHA}))
    assert "sekrit" not in text


async def test_view_only_may_list_and_get_but_not_set(env: Env) -> None:
    assert (await env.call("list", view_only=True))["ok"] is True
    assert (await env.call("get", {"plugin": ALPHA}, view_only=True))["ok"] is True
    reply = await env.call(
        "set", {"plugin": ALPHA, "setting": "count", "value": "9"}, view_only=True
    )
    assert reply["type"] == "error"
    assert reply["code"] == "view_only"
    assert env.world.set_calls == []
    assert env.world.values[ALPHA]["count"] == 5


async def test_a_value_outside_the_choices_gives_the_message_of_the_set_command(env: Env) -> None:
    env.world.settings[ALPHA]["label"] = SettingInfo(
        "label", "x", "l", str, choices=["fast", "slow"]
    )
    reply = await env.call("set", {"plugin": ALPHA, "setting": "label", "value": "medium"})
    expected = env.world.from_user("label", "medium", ALPHA)
    assert code(reply) == "invalid"
    assert reply["message"] == "the value must be one of: fast, slow"
    assert reply["message"] == "\n".join(expected[1])
    assert env.world.values[ALPHA]["label"] == "x"


async def test_get_has_no_tabs_without_a_tabs_function(env: Env) -> None:
    reply = await env.call("get", {"plugin": ALPHA})
    assert "tabs" not in reply["data"]


async def test_get_sends_the_tabs_node_for_view_only_too() -> None:
    env = Env()
    seen: list[str] = []

    def tabs(plugin_id: str) -> dict[str, Any]:
        seen.append(plugin_id)
        return {"type": "tabs", "tabs": []}

    env.table = RequestTable()
    for name, (handler, view_only) in PluginRequests(env.world.api, tabs).table().items():
        env.table.add(OWNER, name, handler, view_only=view_only)
    reply = await env.call("get", {"plugin": ALPHA}, view_only=True)
    assert reply["data"]["tabs"] == {"type": "tabs", "tabs": []}
    assert seen == [ALPHA]
