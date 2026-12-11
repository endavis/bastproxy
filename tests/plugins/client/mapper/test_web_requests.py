"""The mapper's web socket requests: hook, view-only refusal and each request (#1052)."""

import asyncio
from typing import Any

import pytest

from bastproxy.plugins.client.mapper.libs._requests import MAX_NOTE_LENGTH, MAX_UID_LENGTH
from bastproxy.plugins.client.mapper.plugin._mapper import MapperPlugin
from bastproxy.plugins.core.web.libs._request import Requests, RequestTable
from bastproxy.plugins.core.web.libs._ws import SocketHub

from .conftest import OWNER, Harness

NAMES = ["goto", "walkto", "stop", "room", "note"]


class Registry:
    """Stands in for ``web.request.add``: keeps what the mapper registers."""

    def __init__(self) -> None:
        self.table = RequestTable()
        self.view_only: dict[str, bool] = {}

    def add(self, owner: str, name: str, handler: Any, *, view_only: bool = False) -> str:
        self.view_only[name] = view_only
        return self.table.add(owner, name, handler, view_only=view_only)


@pytest.fixture
def registry(test_map: Harness) -> Registry:
    reg = Registry()
    plugin = test_map.plugin
    table = plugin.api.table
    table["plugins.core.web:web.request.add"] = reg.add
    MapperPlugin._phook_add_web_requests(plugin)
    return reg


def call(registry: Registry, name: str, **data: Any) -> dict[str, Any]:
    handler: Any = registry.table.get(f"client.mapper.{name}").handler  # type: ignore[union-attr]
    result: dict[str, Any] = handler(data, {"view_only": False, "connection": "c1"})
    return result


def fails(result: dict[str, Any], code: str) -> None:
    assert result["ok"] is False
    assert result["code"] == code


def sent(h: Harness) -> str:
    return "\n".join(line for msg in h.client for line in ([msg] if isinstance(msg, str) else msg))


def test_the_hook_registers_the_five_requests_not_for_view_only(registry: Registry) -> None:
    assert registry.view_only == dict.fromkeys(NAMES, False)
    assert registry.table.names() == sorted(f"client.mapper.{n}" for n in NAMES)


class _Connection:
    id = "c1"

    def __init__(self) -> None:
        self.view_only = True
        self.sent: list[dict[str, Any]] = []

    def send(self, message: dict[str, Any]) -> bool:
        self.sent.append(message)
        return True


async def test_a_view_only_session_is_refused_and_nothing_runs(
    test_map: Harness, registry: Registry
) -> None:
    hub = SocketHub()
    Requests(hub, lambda: registry.table)
    test_map.plugin.current_room = "A"
    connection = _Connection()
    for index, name in enumerate(NAMES):
        handler: Any = hub.handlers["request"]
        result = handler(
            connection,
            {
                "v": 1,
                "type": "request",
                "id": str(index),
                "name": f"client.mapper.{name}",
                "data": {"uid": "C", "text": "x"},
            },
        )
        if asyncio.iscoroutine(result):
            await result
    assert [m["code"] for m in connection.sent] == ["view_only"] * len(NAMES)
    assert test_map.mud == []
    assert test_map.client == []
    assert test_map.plugin.store.get_note("C") is None


# goto


def test_goto_matches_the_command(test_map: Harness, registry: Registry) -> None:
    test_map.plugin.current_room = "A"
    test_map.plugin._api_movement_register(
        "g", lambda steps: ["run " + "".join(s["dir"] for s in steps)]
    )
    result = call(registry, "goto", uid="C")
    assert result == {
        "ok": True,
        "data": {"uid": "C", "message": "finding a path to C"},
    }
    assert test_map.mud == ["run nn"]
    assert "going to C: run nn" in sent(test_map)


def test_goto_without_a_current_room(test_map: Harness, registry: Registry) -> None:
    fails(call(registry, "goto", uid="C"), "no_current_room")
    assert test_map.mud == []


# walkto


def test_walkto_starts_a_walk(test_map: Harness, registry: Registry) -> None:
    test_map.plugin.current_room = "A"
    result = call(registry, "walkto", uid="C")
    assert result["ok"] is True
    assert result["data"] == {"uid": "C", "message": "finding a path to C"}
    assert test_map.mud == ["n"]
    assert (test_map.plugin.walk.portals, test_map.plugin.walk.recalls) == (True, True)


def test_walkto_without_portals_avoids_portal_exits(test_map: Harness, registry: Registry) -> None:
    test_map.plugin.current_room = "A"
    assert call(registry, "walkto", uid="F", portals=False)["ok"] is True
    assert test_map.mud == []
    assert "no path" in sent(test_map)
    assert (test_map.plugin.walk.portals, test_map.plugin.walk.recalls) == (False, False)
    test_map.plugin.walk.finish()
    assert call(registry, "walkto", uid="F")["ok"] is True
    assert test_map.mud == ["portal f"]


def test_walkto_portals_must_be_a_bool(test_map: Harness, registry: Registry) -> None:
    test_map.plugin.current_room = "A"
    for bad in ("no", 0, None):
        fails(call(registry, "walkto", uid="C", portals=bad), "bad_request")
    assert test_map.mud == []


def test_walkto_without_a_current_room(registry: Registry) -> None:
    fails(call(registry, "walkto", uid="C"), "no_current_room")


# stop


def test_stop_after_a_walk(test_map: Harness, registry: Registry) -> None:
    test_map.plugin.current_room = "A"
    call(registry, "walkto", uid="C")
    assert call(registry, "stop") == {"ok": True, "data": {"stopped": ["walk stopped"]}}


def test_stop_after_a_goto(test_map: Harness, registry: Registry) -> None:
    test_map.plugin.current_room = "A"
    test_map.plugin._api_movement_register("g", lambda steps: [])
    call(registry, "goto", uid="C")
    assert call(registry, "stop")["data"] == {"stopped": ["goto to C cleared"]}
    assert test_map.plugin.goto_target is None


def test_stop_with_nothing_running(registry: Registry) -> None:
    fails(call(registry, "stop"), "nothing_to_stop")


# room


def test_room_details(test_map: Harness, registry: Registry) -> None:
    test_map.plugin._api_room_note_set("E", "a made-up note")
    test_map.plugin._api_room_marker_register(OWNER, lambda room: [f"m-{room['uid']}"])
    data = call(registry, "room", uid="E")["data"]
    assert data["uid"] == "E"
    assert data["name"] == "Room E"
    assert data["area"] == "test"
    assert data["note"] == "a made-up note"
    assert data["markers"] == ["m-E"]
    exits = {e["dir"]: e for e in data["exits"]}
    assert exits["w"]["unexplored"] is True
    assert exits["w"]["name"] is None
    a = {e["dir"]: e for e in call(registry, "room", uid="A")["data"]["exits"]}
    assert a["n"]["unexplored"] is False
    assert a["n"]["name"] == "Room B"
    assert a["n"]["touid"] == "B"


def test_room_without_markers(registry: Registry) -> None:
    assert call(registry, "room", uid="A")["data"]["markers"] == []


# note


def test_note_read_set_remove(test_map: Harness, registry: Registry) -> None:
    assert call(registry, "note", uid="B")["data"] == {"uid": "B", "note": None}
    assert call(registry, "note", uid="B", text="hello")["data"] == {"uid": "B", "note": "hello"}
    assert test_map.plugin.store.get_note("B") == "hello"
    assert call(registry, "note", uid="B")["data"] == {"uid": "B", "note": "hello"}
    assert call(registry, "note", uid="B", text="")["data"] == {
        "uid": "B",
        "note": None,
        "removed": True,
    }
    assert call(registry, "note", uid="B", text="")["data"]["removed"] is False
    assert test_map.plugin.store.get_note("B") is None


@pytest.mark.parametrize("bad", [5, None, ["x"], True])
def test_note_text_of_another_type(registry: Registry, bad: Any) -> None:
    fails(call(registry, "note", uid="B", text=bad), "bad_request")


def test_note_length_limit(test_map: Harness, registry: Registry) -> None:
    assert call(registry, "note", uid="B", text="x" * MAX_NOTE_LENGTH)["ok"] is True
    fails(call(registry, "note", uid="B", text="x" * (MAX_NOTE_LENGTH + 1)), "bad_request")
    assert test_map.plugin.store.get_note("B") == "x" * MAX_NOTE_LENGTH


# uid checks, every request that takes one


@pytest.mark.parametrize("name", ["goto", "walkto", "room", "note"])
def test_a_bad_uid_is_bad_request(test_map: Harness, registry: Registry, name: str) -> None:
    test_map.plugin.current_room = "A"
    fails(call(registry, name), "bad_request")
    for bad in ("", 5, None, "u" * (MAX_UID_LENGTH + 1)):
        fails(call(registry, name, uid=bad), "bad_request")
    assert test_map.mud == []


@pytest.mark.parametrize("name", ["goto", "walkto", "room", "note"])
def test_an_unknown_uid_is_unknown_room_and_sends_nothing(
    test_map: Harness, registry: Registry, name: str
) -> None:
    test_map.plugin.current_room = "A"
    fails(call(registry, name, uid="nowhere"), "unknown_room")
    assert test_map.mud == []
    assert test_map.client == []


def test_unknown_room_comes_before_no_current_room(registry: Registry) -> None:
    fails(call(registry, "goto", uid="nowhere"), "unknown_room")
