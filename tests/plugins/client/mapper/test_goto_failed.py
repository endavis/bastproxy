"""A goto that sends nothing raises goto_failed (#1236)."""

import asyncio
import threading
from collections.abc import Callable
from typing import Any

import pytest

from bastproxy.plugins.client.mapper.libs._walk import GotoTarget
from bastproxy.plugins.client.mapper.plugin import _mapper as mapper_module
from bastproxy.plugins.client.mapper.plugin._mapper import EVENTS, MapperPlugin
from bastproxy.plugins.core.commands import CommandResult
from bastproxy.plugins.core.web.libs._request import RequestTable

from .conftest import Harness

GAME = "plugins.test.game"


class Holder:
    """A hold callback that holds every request."""

    def __init__(self, h: Harness) -> None:
        self.h = h
        self.requests: list[dict[str, Any]] = []
        self.on_ask: Callable[[], object] | None = None
        h.plugin._api_travel_hold_register(GAME, self)

    def __call__(self, request: dict[str, Any]) -> bool:
        self.requests.append(dict(request))
        if self.on_ask is not None:
            action, self.on_ask = self.on_ask, None
            action()
        return True

    def finish(self, go: bool = True) -> bool:
        hold_id = self.requests[-1]["hold_id"]
        result: bool = self.h.plugin._api_travel_hold_finish(GAME, hold_id, go)
        return result


def _command(h: Harness, name: str, **args: Any) -> CommandResult:
    defaults: dict[str, dict[str, Any]] = {
        "goto": {"noportals": False},
        "walkto": {"noportals": False},
    }
    h.args = {**defaults.get(name, {}), **args}
    result = getattr(h.plugin, f"_command_{name}")()
    assert isinstance(result, CommandResult)
    return result


def _web(h: Harness, name: str, **data: Any) -> dict[str, Any]:
    table = RequestTable()

    def add(owner: str, request: str, handler: Any, *, view_only: bool = False) -> str:
        return table.add(owner, request, handler, view_only=view_only)

    h.plugin.api.table["plugins.core.web:web.request.add"] = add
    MapperPlugin._phook_add_web_requests(h.plugin)
    handler: Any = table.get(f"client.mapper.{name}").handler  # type: ignore[union-attr]
    result: dict[str, Any] = handler(data, {"view_only": False, "connection": "c1"})
    return result


def _forget(h: Harness) -> None:
    h.mud.clear()
    h.client.clear()
    h.events.clear()


def _at(h: Harness, uid: str) -> None:
    """Arrive in a room and forget what was sent and raised before."""
    h.plugin._api_room_current_set(uid)
    _forget(h)


def _told(h: Harness) -> str:
    return "\n".join(line for msg in h.client for line in ([msg] if isinstance(msg, str) else msg))


def _failed(h: Harness) -> list[dict[str, Any]]:
    return [args for name, args in h.events if name.endswith("_goto_failed")]


def _args(
    target: str,
    reason: str,
    start: str | None = "A",
    portals: bool = True,
    recalls: bool = True,
) -> dict[str, Any]:
    return {
        "target": target,
        "start": start,
        "reason": reason,
        "portals": portals,
        "recalls": recalls,
        "reported": True,
    }


def _listen(h: Harness, callback: Callable[[], object], times: int = 1) -> None:
    """Call ``callback`` inside each of the next ``times`` raises of goto_failed."""
    real = h.plugin.api.table["plugins.core.events:event.raise"]
    left = [times]

    def raise_event(name: str, event_args: dict[str, Any] | None = None) -> None:
        real(name, event_args)
        if name.endswith("_goto_failed") and left[0]:
            left[0] -= 1
            callback()

    h.plugin.api.table["plugins.core.events:event.raise"] = raise_event


def _unload(h: Harness, owner: str) -> None:
    h.plugin.api.table["plugins.core.events:event.current.record.get"] = lambda: {
        "plugin_id": owner
    }
    h.plugin._eventcb_plugin_unloaded()


async def _finish_tasks(h: Harness) -> None:
    while h.tasks:
        await h.tasks.pop(0)


def _gate(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Make every search from now on wait for the returned event."""
    gate = threading.Event()
    real = mapper_module.find_path

    def find(*args: Any, **kwargs: Any) -> Any:
        gate.wait(5)
        return real(*args, **kwargs)

    monkeypatch.setattr(mapper_module, "find_path", find)
    return gate


def _broken_search(monkeypatch: pytest.MonkeyPatch, gate: threading.Event | None = None) -> None:
    def find(*_args: Any, **_kwargs: Any) -> Any:
        if gate is not None:
            gate.wait(5)
        raise RuntimeError("boom")

    monkeypatch.setattr(mapper_module, "find_path", find)
    monkeypatch.setattr(mapper_module, "log_to", lambda *_a, **_k: None)


# every source, with the failure made to happen by ``_run``

SOURCES = ["command", "noportals", "api", "web", "resume stopped", "resume last"]


def _options(source: str) -> tuple[bool, bool]:
    if source == "noportals":
        return False, False
    if source in ("api", "resume stopped", "resume last"):
        return False, True
    return True, True


def _prepare(h: Harness, source: str, uid: str) -> Callable[[], None]:
    """Set up one source in room A; the returned call starts the goto."""
    p = h.plugin
    _at(h, "A")
    portals, recalls = _options(source)
    if source == "resume stopped":
        p.stopped_goto = GotoTarget(uid, portals, recalls)
    elif source == "resume last":
        p.last_destination = GotoTarget(uid, portals, recalls)

    def run() -> None:
        if source in ("command", "noportals"):
            assert _command(h, "goto", uid=uid, noportals=source == "noportals").success
        elif source == "api":
            assert p._api_goto_start(uid, portals=portals, recalls=recalls) is True
        elif source == "web":
            assert _web(h, "goto", uid=uid)["ok"] is True
        else:
            assert _command(h, "resume").success

    return run


def test_the_event_declares_its_arguments() -> None:
    assert set(EVENTS["goto_failed"][1]) == set(_args("F", "no path"))


@pytest.mark.parametrize("source", SOURCES)
def test_no_path(test_map: Harness, source: str) -> None:
    # every exit into F is from ``*``, so a room with no exit is unreachable for all options
    test_map.plugin._api_room_add({"uid": "Z", "name": "Room Z", "area": "test"})
    run = _prepare(test_map, source, "Z")
    _forget(test_map)
    run()
    portals, recalls = _options(source)
    assert _failed(test_map) == [_args("Z", "no path", portals=portals, recalls=recalls)]
    assert test_map.names() == ["goto_failed"]
    assert test_map.mud == []
    assert _told(test_map) == "no path to Z"


@pytest.mark.parametrize("source", SOURCES)
def test_search_failed(test_map: Harness, monkeypatch: pytest.MonkeyPatch, source: str) -> None:
    run = _prepare(test_map, source, "C")
    _broken_search(monkeypatch)
    run()
    portals, recalls = _options(source)
    assert _failed(test_map) == [_args("C", "search failed", portals=portals, recalls=recalls)]
    assert _told(test_map) == "the path search to C failed"


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("moved_to", ["B", None])
async def test_moved_during_search(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch, source: str, moved_to: str | None
) -> None:
    p = test_map.plugin
    run = _prepare(test_map, source, "C")
    gate = _gate(monkeypatch)
    run()
    if moved_to is None:
        p._api_room_current_clear()
    else:
        p._api_room_current_set(moved_to)
    gate.set()
    await asyncio.wait_for(_finish_tasks(test_map), 5)
    portals, recalls = _options(source)
    assert _failed(test_map) == [
        _args("C", "moved during search", portals=portals, recalls=recalls)
    ]
    assert _told(test_map) == "not going to C: you moved during the search"
    assert test_map.mud == []


async def test_an_error_wins_over_moved(test_map: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    _at(test_map, "A")
    gate = threading.Event()
    _broken_search(monkeypatch, gate)
    assert test_map.plugin._api_goto_start("C")
    test_map.plugin._api_room_current_set("B")
    gate.set()
    await asyncio.wait_for(_finish_tasks(test_map), 5)
    assert [e["reason"] for e in _failed(test_map)] == ["search failed"]


async def test_moved_wins_over_no_path(test_map: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    _at(test_map, "A")
    gate = _gate(monkeypatch)
    assert test_map.plugin._api_goto_start("nowhere")
    test_map.plugin._api_room_current_set("B")
    gate.set()
    await asyncio.wait_for(_finish_tasks(test_map), 5)
    assert [e["reason"] for e in _failed(test_map)] == ["moved during search"]


def test_resume_passes_the_stored_options(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    p.stopped_goto = GotoTarget("nowhere", False, False)
    p.last_destination = GotoTarget("C")
    assert _command(test_map, "resume").success
    assert _failed(test_map) == [_args("nowhere", "no path", portals=False, recalls=False)]


# held gotos


def test_a_held_goto_released_with_no_path(test_map: Harness) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    assert test_map.plugin._api_goto_start("nowhere", recalls=False)
    assert test_map.events == []
    _at(test_map, "B")
    assert holder.finish() is True
    assert _failed(test_map) == [_args("nowhere", "no path", start="B", recalls=False)]


def test_a_held_goto_released_in_an_unknown_room(test_map: Harness) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    assert test_map.plugin._api_goto_start("C", portals=False)
    test_map.plugin._api_room_current_clear()
    _forget(test_map)
    assert holder.finish() is True
    assert _failed(test_map) == [_args("C", "current room unknown", start=None, portals=False)]
    assert _told(test_map) == "not going to C: the current room is not known"


@pytest.mark.parametrize("how", ["unregister", "unload", "in the callback"])
def test_the_hold_ended(test_map: Harness, how: str) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    holder = Holder(test_map)
    if how == "in the callback":
        holder.on_ask = lambda: p._api_travel_hold_unregister(GAME)
    assert p._api_goto_start("C", portals=False, recalls=False)
    if how == "unregister":
        p._api_travel_hold_unregister(GAME)
    elif how == "unload":
        _unload(test_map, GAME)
    assert _failed(test_map) == [_args("C", "hold ended", start=None, portals=False, recalls=False)]
    assert _told(test_map) == "not going to C: hold ended"
    assert test_map.mud == []


# not raised


@pytest.mark.parametrize("case", ["sent", "plugin sends", "already there"])
def test_not_raised_for_a_goto_that_works(test_map: Harness, case: str) -> None:
    _at(test_map, "A")
    if case == "plugin sends":
        test_map.plugin._api_movement_register(GAME, lambda _steps: [])
    assert test_map.plugin._api_goto_start("A" if case == "already there" else "C")
    assert _failed(test_map) == []


def test_not_raised_when_the_holder_drops_it(test_map: Harness) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    assert test_map.plugin._api_goto_start("C")
    assert holder.finish(go=False) is True
    assert test_map.events == []


def _end(h: Harness, how: str) -> None:
    p = h.plugin
    if how == "stop":
        assert _command(h, "stop").success
    elif how == "web stop":
        assert _web(h, "stop")["ok"] is True
    elif how == "newer goto":
        assert p._api_goto_start("B")
    else:
        p._eventcb_disconnect()


ENDS = ["stop", "web stop", "newer goto", "disconnect"]


@pytest.mark.parametrize("how", ENDS)
async def test_not_raised_for_a_cancelled_search(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    _at(test_map, "A")
    gate = _gate(monkeypatch)
    assert test_map.plugin._api_goto_start("nowhere")
    _end(test_map, how)
    gate.set()
    await asyncio.wait_for(_finish_tasks(test_map), 5)
    assert _failed(test_map) == []


@pytest.mark.parametrize("how", [*ENDS, "newer walk"])
def test_not_raised_for_a_cancelled_hold(test_map: Harness, how: str) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    assert test_map.plugin._api_goto_start("nowhere")
    if how == "newer walk":
        assert _command(test_map, "walkto", uid="C").success
    else:
        _end(test_map, how)
    if how != "newer goto":
        holder.finish()
    test_map.plugin._api_travel_hold_unregister(GAME)
    assert [e["target"] for e in _failed(test_map)] == (["B"] if how == "newer goto" else [])


async def test_a_newer_goto_that_fails_raises_only_its_own(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _at(test_map, "A")
    gate = _gate(monkeypatch)
    assert test_map.plugin._api_goto_start("nowhere")
    assert test_map.plugin._api_goto_start("elsewhere")
    gate.set()
    await asyncio.wait_for(_finish_tasks(test_map), 5)
    assert [e["target"] for e in _failed(test_map)] == ["elsewhere"]


@pytest.mark.parametrize("call", ["command", "api", "resume", "web"])
def test_not_raised_when_refused_for_no_current_room(test_map: Harness, call: str) -> None:
    p = test_map.plugin
    p.stopped_goto = GotoTarget("C")
    if call == "command":
        assert not _command(test_map, "goto", uid="C").success
    elif call == "api":
        assert p._api_goto_start("C") is False
    elif call == "resume":
        assert not _command(test_map, "resume").success
    else:
        assert _web(test_map, "goto", uid="C")["ok"] is False
    assert test_map.events == []


def test_not_raised_for_other_refused_calls(test_map: Harness) -> None:
    _at(test_map, "A")
    assert _web(test_map, "goto", uid="nowhere")["ok"] is False
    assert not _command(test_map, "resume").success
    assert test_map.events == []


def test_a_failed_walk_raises_no_goto_failed(test_map: Harness) -> None:
    _at(test_map, "A")
    _command(test_map, "walkto", uid="nowhere")
    assert "walk_failed" in test_map.names()
    assert _failed(test_map) == []


# the handler


@pytest.mark.parametrize("held", [False, True])
def test_the_client_is_told_and_the_goto_is_over_in_the_handler(
    test_map: Harness, held: bool
) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    holder = Holder(test_map) if held else None
    seen: list[tuple[str, str | None, object]] = []
    _listen(test_map, lambda: seen.append((_told(test_map), p._goto_pending, p._hold)))
    assert p._api_goto_start("nowhere")
    if holder is not None:
        holder.finish()
    assert seen == [("no path to nowhere", None, None)]


@pytest.mark.parametrize("kind", ["goto", "walk", "travel"])
async def test_the_handler_may_start_something_else(test_map: Harness, kind: str) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    actions: dict[str, Callable[[], object]] = {
        "goto": lambda: p._api_goto_start("C"),
        "walk": lambda: p._api_walk_start("C"),
        "travel": lambda: p._api_travel_set(GAME, "speedwalk"),
    }
    _listen(test_map, actions[kind])
    assert p._api_goto_start("nowhere")
    await asyncio.wait_for(_finish_tasks(test_map), 5)
    if kind == "goto":
        assert test_map.mud == ["n", "n"]
        assert p.goto_target == GotoTarget("C")
        assert _told(test_map) == "no path to nowhere\ngoing to C: n, n"
    elif kind == "walk":
        assert (p.walk.state, p.walk.target) == ("walking", "C")
    else:
        assert p.travels == {GAME: "speedwalk"}


async def test_a_handler_that_retries_is_ended_by_stop(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _listen(test_map, lambda: p._api_goto_start("nowhere"), times=3)
    assert p._api_goto_start("nowhere")
    for count in (1, 2):
        await asyncio.wait_for(test_map.tasks.pop(0), 5)
        assert len(_failed(test_map)) == count
    # the third search is queued and has not run
    assert _command(test_map, "stop").success
    await asyncio.wait_for(_finish_tasks(test_map), 5)
    assert len(_failed(test_map)) == 2


@pytest.mark.parametrize("form", ["goto", "resume stopped"])
def test_the_stored_targets_are_as_before(test_map: Harness, form: str) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    seen: list[tuple[object, object, object]] = []
    _listen(test_map, lambda: seen.append((p.last_destination, p.stopped_goto, p.goto_target)))
    runs = p.runs
    before = dict(vars(runs))
    expected: tuple[GotoTarget | None, GotoTarget | None, None]
    if form == "goto":
        assert p._api_goto_start("nowhere")
        expected = (GotoTarget("nowhere"), None, None)
    else:
        p.stopped_goto = GotoTarget("nowhere")
        assert _command(test_map, "resume").success
        expected = (None, GotoTarget("nowhere"), None)
    assert seen == [expected]
    assert (p.last_destination, p.stopped_goto, p.goto_target) == expected
    assert dict(vars(runs)) == before
