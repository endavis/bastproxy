# Project: bastproxy
# Filename: tests/libs/test_state.py
#
# File Description: Tests for the published state values
#
# By: Bast
"""Unit tests for `bastproxy.libs.state` (issue #1010)."""

import logging
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from bastproxy.libs.state import STATE, namespace_of, state_changed_event

SET = "libs.state:state.value.set"
GET = "libs.state:state.value.get"
REMOVE = "libs.state:state.value.remove"
REMOVE_OWNER = "libs.state:state.value.remove.for.owner"
LIST = "libs.state:state.value.list"
MAPPER = "plugins.client.mapper"
NAME = "client.mapper.room.current"


class FakeApi:
    """Routes the state APIs to the manager, with a settable caller and collected events."""

    def __init__(self, real: Any) -> None:
        self.real = real
        self.owner_id = real.owner_id
        self.caller = MAPPER
        self.listening = True
        self.raised: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, name: str) -> Callable[..., Any]:
        if name == "libs.api:caller.owner.get":
            return lambda ignore_owner_list=None: self.caller
        if name == "libs.api:api.exists":
            return lambda _name: True
        if name == "plugins.core.events:event.has.registrations":
            return lambda _event: self.listening
        if name == "plugins.core.events:event.raise":
            return self._raise
        return self.real(name)  # type: ignore[no-any-return]

    def _raise(self, event: str, event_args: dict[str, Any], calledfrom: str | None = None) -> None:
        self.raised.append((event, event_args))


@pytest.fixture(autouse=True)
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeApi]:
    """An empty store and a fake API for each test."""
    STATE._values.clear()
    STATE._owners.clear()
    api = FakeApi(STATE.api)
    monkeypatch.setattr(STATE, "api", api)
    yield api
    STATE._values.clear()
    STATE._owners.clear()


def test_namespace_and_event_names() -> None:
    assert namespace_of(MAPPER) == "client.mapper"
    assert namespace_of("libs.net") == "libs.net"
    assert state_changed_event("Client.mapper.room") == "ev_libs.state_changed_client"


def test_set_get_remove(fake: FakeApi) -> None:
    api = STATE.api
    assert api(SET)(NAME, "42") is True
    assert api(GET)(NAME) == "42"
    assert api(GET)("client.mapper.other", "d") == "d"
    assert api(REMOVE)(NAME) is True
    assert api(GET)(NAME) is None
    assert api(REMOVE)(NAME) is False


@pytest.mark.parametrize(
    "name",
    [
        "other.plugin.x",
        "client.mapper",
        "client.mapper.",
        "client.mapper..x",
        "client.mapperx.y",
        "client.mapper.a b",
        "",
    ],
)
def test_name_refused(name: str, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert STATE.api(SET)(name, 1) is False
    assert STATE._values == {}
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_unknown_caller_refused(fake: FakeApi) -> None:
    fake.caller = "unknown"
    assert STATE.api(SET)(NAME, 1) is False
    assert STATE.api(REMOVE)(NAME) is False


def test_other_plugin_cannot_touch_a_value(fake: FakeApi) -> None:
    STATE.api(SET)(NAME, 1)
    fake.caller = "plugins.other"
    assert STATE.api(SET)("other.x", 2) is True
    assert STATE.api(SET)(NAME, 3) is False
    assert STATE.api(REMOVE)(NAME) is False
    assert STATE.api(GET)(NAME) == 1


@pytest.mark.parametrize(
    "value", [None, {"a": 1}, [[1]], [None], float("nan"), float("inf"), object()]
)
def test_value_refused(value: Any) -> None:
    assert STATE.api(SET)(NAME, value) is False
    assert STATE._values == {}


def test_values_accepted_and_copied() -> None:
    items = ["a", "b"]
    assert STATE.api(SET)(NAME, items) is True
    items.append("c")
    got = STATE.api(GET)(NAME)
    assert got == ["a", "b"]
    got.append("z")
    assert STATE.api(GET)(NAME) == ["a", "b"]
    assert STATE.api(SET)(NAME, ("x", 1, True, 1.5)) is True
    assert STATE.api(GET)(NAME) == ["x", 1, True, 1.5]


def test_event_args_and_once_per_change(fake: FakeApi) -> None:
    STATE.api(SET)(NAME, "1")
    STATE.api(SET)(NAME, "1")
    STATE.api(SET)(NAME, "2")
    assert fake.raised == [
        ("ev_libs.state_changed_client", {"name": NAME, "old": None, "new": "1", "owner": MAPPER}),
        ("ev_libs.state_changed_client", {"name": NAME, "old": "1", "new": "2", "owner": MAPPER}),
    ]


def test_same_list_raises_nothing(fake: FakeApi) -> None:
    STATE.api(SET)(NAME, ["a", 1])
    STATE.api(SET)(NAME, ("a", 1))
    assert len(fake.raised) == 1
    STATE.api(SET)(NAME, ["a", 2])
    assert len(fake.raised) == 2


def test_true_after_one_is_a_change(fake: FakeApi) -> None:
    STATE.api(SET)(NAME, 1)
    STATE.api(SET)(NAME, True)
    assert len(fake.raised) == 2
    assert STATE.api(GET)(NAME) is True


def test_no_event_without_listeners(fake: FakeApi) -> None:
    fake.listening = False
    STATE.api(SET)(NAME, 1)
    assert fake.raised == []


def test_remove_raises_with_new_none(fake: FakeApi) -> None:
    STATE.api(SET)(NAME, "1")
    fake.raised.clear()
    STATE.api(REMOVE)(NAME)
    assert fake.raised == [
        ("ev_libs.state_changed_client", {"name": NAME, "old": "1", "new": None, "owner": MAPPER})
    ]


def test_remove_for_owner(fake: FakeApi) -> None:
    STATE.api(SET)(NAME, "1")
    STATE.api(SET)("client.mapper.b", "2")
    fake.caller = "plugins.other"
    STATE.api(SET)("other.x", "3")
    fake.raised.clear()
    # another plugin cannot remove them
    assert STATE.api(REMOVE_OWNER)(MAPPER) == 0
    assert len(STATE.api(LIST)()) == 3
    # the loader can, as can the owner
    fake.caller = "libs.plugins.loader"
    assert STATE.api(REMOVE_OWNER)(MAPPER) == 2
    assert [e[1]["new"] for e in fake.raised] == [None, None]
    assert list(STATE.api(LIST)()) == ["other.x"]


def test_list_is_sorted_with_owners(fake: FakeApi) -> None:
    STATE.api(SET)("client.mapper.b", 2)
    STATE.api(SET)("client.mapper.a", ["x"])
    assert STATE.api(LIST)() == {
        "client.mapper.a": (["x"], MAPPER),
        "client.mapper.b": (2, MAPPER),
    }
    assert list(STATE.api(LIST)()) == ["client.mapper.a", "client.mapper.b"]
