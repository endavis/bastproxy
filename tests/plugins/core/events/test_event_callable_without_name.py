"""Regression tests for #1062: callbacks without ``__name__`` (partials, callable objects)."""

# Standard Library
import functools
import logging
from collections.abc import Iterator
from typing import Any

# 3rd Party
import pytest

# Project
from bastproxy.libs.api import API
from bastproxy.plugins.core.events.plugin._event import Event

OWNER = "plugins.test1062"


@pytest.fixture(autouse=True)
def settings_stub() -> Iterator[None]:
    """Stand in for the settings plugin api the raise path calls."""
    api = API("test1062")
    api.add("plugins.core.settings", "setting.get", lambda *_a, **_k: False, description="stand-in")
    try:
        yield
    finally:
        API._class_api.pop("plugins.core.settings:setting.get", None)


def _record(sink: list[Any], tag: str, args: dict | None = None) -> None:
    sink.append((tag, args))


class _CallableObject:
    """Callable object with no ``__name__``."""

    def __init__(self, sink: list[Any]) -> None:
        self.sink = sink

    def __call__(self, args: dict | None = None) -> None:
        self.sink.append(("obj", args))


def test_partial_register_raise_unregister() -> None:
    sink: list[Any] = []
    event = Event("ev_test1062_partial", created_by="test1062")
    part = functools.partial(_record, sink, "p")
    assert event.register(part, OWNER) is True
    assert event.isregistered(part) is True
    assert event.getownerregistrations(OWNER)[0]["function_name"] == "_record"
    event.raise_event({"x": 1}, "test1062")
    assert len(sink) == 1
    assert sink[0] == ("p", None)
    assert event.unregister(part) is True
    assert event.count() == 0


def test_callable_object_register_raise_unregister() -> None:
    sink: list[Any] = []
    event = Event("ev_test1062_obj", created_by="test1062")
    obj = _CallableObject(sink)
    assert event.register(obj, OWNER) is True
    assert event.getownerregistrations(OWNER)[0]["function_name"] == "_CallableObject"
    event.raise_event({"x": 1}, "test1062")
    assert len(sink) == 1
    assert sink[0][0] == "obj"
    assert event.unregister(obj) is True
    assert event.count() == 0


def test_same_partial_twice_is_rejected() -> None:
    event = Event("ev_test1062_dup", created_by="test1062")
    part = functools.partial(_record, [], "p")
    assert event.register(part, OWNER) is True
    assert event.register(part, OWNER) is False
    assert event.count() == 1


def test_distinct_partials_of_same_function_both_register() -> None:
    sink: list[Any] = []
    event = Event("ev_test1062_distinct", created_by="test1062")
    assert event.register(functools.partial(_record, sink, "a"), OWNER) is True
    assert event.register(functools.partial(_record, sink, "b"), OWNER) is True
    assert event.count() == 2
    event.raise_event({}, "test1062")
    assert sorted(tag for tag, _ in sink) == ["a", "b"]


def test_unregister_unknown_partial_logs_and_returns_false(
    caplog: pytest.LogCaptureFixture,
) -> None:
    event = Event("ev_test1062_unknown", created_by="test1062")
    part = functools.partial(_record, [], "p")
    with caplog.at_level(logging.ERROR):
        assert event.unregister(part) is False
    assert any("could not find function" in r.getMessage() for r in caplog.records)
