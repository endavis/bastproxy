"""The room action registry and the ``room.action`` APIs (#1208)."""

import inspect
import logging
from typing import Any
from unittest.mock import MagicMock

import pytest

from bastproxy.plugins.client.mapper.libs._roomactions import (
    BUILTIN_NAMES,
    RoomActions,
)
from bastproxy.plugins.client.mapper.plugin._mapper import MapperPlugin

from .conftest import Harness

OWNER_A = "plugins.test.adapter_a"
OWNER_B = "plugins.test.adapter_b"

LOCK_ARGS: list[dict[str, Any]] = [
    {"name": "exit", "type": "exit"},
    {"name": "level", "type": "int", "min": 0},
]


def _cb(uid: str, args: dict[str, Any]) -> tuple[bool, str]:
    return True, "done"


def test_builtin_names_are_every_request_the_mapper_registers(test_map: Harness) -> None:
    """A request added without reserving its name here fails this test."""
    plugin = test_map.plugin
    registered: list[str] = []
    fakes = plugin.api.table

    class Api:
        command_separator = "|"

        def __call__(self, name: str) -> Any:
            if name == "plugins.core.web:web.request.add":
                return lambda _owner, request, *_a, **_k: registered.append(request)
            return fakes.get(name) or MagicMock()

    plugin.api = Api()
    hooks = [
        method
        for _name, method in inspect.getmembers(MapperPlugin, inspect.isfunction)
        if "after_load" in getattr(method, "plugin_hooks", {})
    ]
    assert hooks
    for hook in hooks:
        before = len(registered)
        try:
            hook(plugin)
        except Exception:  # a hook the stub cannot run, checked below
            assert len(registered) == before, f"{hook.__name__} failed after adding a request"
    assert len(registered) == len(set(registered))
    assert set(registered) == BUILTIN_NAMES


def test_register_get_items_and_describe() -> None:
    actions = RoomActions()
    actions.register(OWNER_A, "lockexit", "Lock", _cb, LOCK_ARGS)
    actions.register(OWNER_A, "other", "Other", _cb)
    assert [a.name for a in actions.items()] == ["lockexit", "other"]
    action = actions.get("lockexit")
    assert action is not None
    assert action.describe() == {
        "name": "lockexit",
        "label": "Lock",
        "args": [
            {"name": "exit", "label": "exit", "type": "exit", "required": True},
            {"name": "level", "label": "level", "type": "int", "required": True, "min": 0},
        ],
    }
    assert actions.get("missing") is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": ""},
        {"name": "Upper"},
        {"name": "-lead"},
        {"name": "x" * 65},
        {"name": 5},
        {"name": "goto"},
        {"name": "action"},
        {"label": ""},
        {"label": "x" * 201},
        {"callback": "nope"},
        {"current": "nope"},
        {"args": "nope"},
        {"args": ["nope"]},
        {"args": [{"name": "a", "type": "weird"}]},
        {"args": [{"name": "A", "type": "int"}]},
        {"args": [{"name": "a", "type": "int"}, {"name": "a", "type": "text"}]},
        {"args": [{"name": "a", "type": "int", "extra": 1}]},
        {"args": [{"name": "a", "type": "text", "min": 1}]},
        {"args": [{"name": "a", "type": "int", "min": 5, "max": 1}]},
        {"args": [{"name": "a", "type": "int", "min": True}]},
        {"args": [{"name": "a", "type": "int", "required": "yes"}]},
        {"args": [{"name": "a", "type": "int", "label": ""}]},
        {"args": [{"name": "a", "type": "exit"}, {"name": "b", "type": "exit"}]},
        {"args": [{"name": "a", "type": "exit", "required": False}]},
    ],
)
def test_register_refuses_bad_specs(kwargs: dict[str, Any]) -> None:
    spec: dict[str, Any] = {"name": "act", "label": "Act", "callback": _cb, "args": ()}
    spec.update(kwargs)
    actions = RoomActions()
    with pytest.raises(ValueError):
        actions.register(OWNER_A, **spec)
    assert actions.items() == []


def test_a_coroutine_function_is_refused() -> None:
    async def coro(uid: str, args: dict[str, Any]) -> tuple[bool, str]:
        return True, ""

    async def current(room: dict[str, Any]) -> dict[str, Any]:
        return {}

    actions = RoomActions()
    with pytest.raises(ValueError):
        actions.register(OWNER_A, "act", "Act", coro)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        actions.register(OWNER_A, "act", "Act", _cb, current=current)  # type: ignore[arg-type]


def test_same_owner_replaces_and_other_owner_is_refused() -> None:
    actions = RoomActions()
    actions.register(OWNER_A, "act", "One", _cb)
    actions.register(OWNER_A, "act", "Two", _cb)
    action = actions.get("act")
    assert action is not None
    assert action.label == "Two"
    with pytest.raises(ValueError):
        actions.register(OWNER_B, "act", "Three", _cb)
    assert actions.get("act") == action


def test_owners_coexist_and_unregister_counts() -> None:
    actions = RoomActions()
    actions.register(OWNER_A, "one", "One", _cb)
    actions.register(OWNER_A, "two", "Two", _cb)
    actions.register(OWNER_B, "three", "Three", _cb)
    assert actions.unregister(OWNER_A) == 2
    assert [a.name for a in actions.items()] == ["three"]
    assert actions.unregister(OWNER_A) == 0


def test_parse_checks_the_values() -> None:
    action = RoomActions().register(
        OWNER_A,
        "act",
        "Act",
        _cb,
        [
            {"name": "exit", "type": "exit"},
            {"name": "level", "type": "int", "min": 0, "max": 10, "required": False},
            {"name": "note", "type": "text", "required": False},
            {"name": "on", "type": "bool", "required": False},
        ],
    )
    assert action.parse({"exit": "n"}) == {"exit": "n"}
    assert action.parse({"exit": "n", "level": 10, "note": "hi", "on": False}) == {
        "exit": "n",
        "level": 10,
        "note": "hi",
        "on": False,
    }
    bad: list[Any] = [
        "nope",
        {},
        {"exit": ""},
        {"exit": 3},
        {"exit": "x" * 1001},
        {"exit": "n", "other": 1},
        {"exit": "n", "level": 11},
        {"exit": "n", "level": -1},
        {"exit": "n", "level": True},
        {"exit": "n", "level": 1.5},
        {"exit": "n", "level": "1"},
        {"exit": "n", "note": "x" * 2001},
        {"exit": "n", "note": 3},
        {"exit": "n", "on": 1},
    ]
    for values in bad:
        with pytest.raises(ValueError):
            action.parse(values)


@pytest.mark.parametrize("bad", ["a\nb", "a\x00b", "a\ud800b", "a\tb"])
@pytest.mark.parametrize("kind", ["text", "exit"])
def test_parse_refuses_control_and_surrogate_characters(kind: str, bad: str) -> None:
    action = RoomActions().register(OWNER_A, "act", "Act", _cb, [{"name": "v", "type": kind}])
    with pytest.raises(ValueError):
        action.parse({"v": bad})
    assert action.parse({"v": "fine text é"}) == {"v": "fine text é"}


def test_int_is_always_within_a_billion() -> None:
    action = RoomActions().register(OWNER_A, "act", "Act", _cb, [{"name": "n", "type": "int"}])
    assert action.parse({"n": 1_000_000_000}) == {"n": 1_000_000_000}
    for value in (1_000_000_001, -1_000_000_001):
        with pytest.raises(ValueError):
            action.parse({"n": value})


# the APIs


def test_api_register_and_unregister(harness: Harness) -> None:
    plugin = harness.plugin
    assert plugin._api_room_action_register(OWNER_A, "lockexit", "Lock", _cb, LOCK_ARGS) is True
    assert plugin._api_room_action_register(OWNER_B, "other", "Other", _cb) is True
    assert plugin._api_room_action_unregister(OWNER_A) == 1
    assert [a.name for a in plugin.room_actions.items()] == ["other"]


def test_api_refuses_with_a_warning(harness: Harness, caplog: pytest.LogCaptureFixture) -> None:
    plugin = harness.plugin
    assert plugin._api_room_action_register(OWNER_A, "lockexit", "Lock", _cb) is True
    with caplog.at_level(logging.WARNING):
        assert plugin._api_room_action_register(OWNER_A, "goto", "x", _cb) is False
        assert plugin._api_room_action_register(OWNER_B, "lockexit", "x", _cb) is False
        assert plugin._api_room_action_register(OWNER_B, "bad name", "x", _cb) is False
        assert plugin._api_room_action_register(OWNER_B, "fine", "x", "nope") is False
    assert caplog.text.count("refused") == 4
    assert [a.owner for a in plugin.room_actions.items()] == [OWNER_A]


def test_unloading_a_plugin_removes_its_actions(harness: Harness) -> None:
    plugin = harness.plugin
    plugin._api_room_action_register(OWNER_A, "lockexit", "Lock", _cb)
    plugin._api_room_action_register(OWNER_B, "other", "Other", _cb)
    plugin.api.table["plugins.core.events:event.current.record.get"] = lambda: {
        "plugin_id": OWNER_A
    }
    plugin._eventcb_plugin_unloaded()
    assert [a.name for a in plugin.room_actions.items()] == ["other"]
