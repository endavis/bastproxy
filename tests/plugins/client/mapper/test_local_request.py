"""The mapper's ``local`` request: the local map around any stored room (#1213)."""

import asyncio
from typing import Any

import pytest

from bastproxy.plugins.client.mapper.libs._requests import MAX_UID_LENGTH
from bastproxy.plugins.client.mapper.plugin._mapper import MapperPlugin
from bastproxy.plugins.core.web.libs._request import RequestTable

from .conftest import Harness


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
    plugin.api.table["plugins.core.web:web.request.add"] = reg.add
    MapperPlugin._phook_add_web_local_request(plugin)
    return reg


def call(registry: Registry, **data: Any) -> dict[str, Any]:
    handler: Any = registry.table.get("client.mapper.local").handler  # type: ignore[union-attr]
    result: dict[str, Any] = asyncio.run(handler(data, {"view_only": False, "connection": "c1"}))
    return result


def test_the_hook_registers_local_not_for_view_only(registry: Registry) -> None:
    assert registry.view_only == {"local": False}
    assert registry.table.names() == ["client.mapper.local"]


def test_local_is_centred_on_any_stored_room(test_map: Harness, registry: Registry) -> None:
    test_map.plugin.current_room = "A"
    result = call(registry, uid="D")
    assert result["ok"] is True
    assert result["data"]["uid"] == "D"
    assert result["data"]["rooms"][0]["uid"] == "D"
    assert result["data"]["rooms"][0]["pos"] == {"x": 0, "y": 0, "z": 0}
    assert result["data"]["area"] == {"uid": "test", "name": ""}


@pytest.mark.parametrize("data", [{}, {"uid": ""}, {"uid": 5}, {"uid": "x" * (MAX_UID_LENGTH + 1)}])
def test_a_bad_uid_is_bad_request(registry: Registry, data: dict[str, Any]) -> None:
    result = call(registry, **data)
    assert result["ok"] is False
    assert result["code"] == "bad_request"


def test_an_unknown_room_is_unknown_room(registry: Registry) -> None:
    result = call(registry, uid="nowhere")
    assert result["ok"] is False
    assert result["code"] == "unknown_room"


def test_the_request_changes_no_state(test_map: Harness, registry: Registry) -> None:
    plugin = test_map.plugin
    plugin.current_room = "A"
    asyncio.run(plugin._provider_local())
    rooms, areas = plugin.local_rooms, dict(plugin.local_areas)
    events = list(test_map.events)
    call(registry, uid="F")
    assert plugin.current_room == "A"
    assert plugin.local_rooms == rooms
    assert plugin.local_areas == areas
    assert test_map.events == events
    assert plugin.walk.state == "idle"
