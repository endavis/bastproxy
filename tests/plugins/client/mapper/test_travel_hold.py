"""A game plugin holds a new goto or walk until the old run has stopped (#1237)."""

import asyncio
import threading
from collections.abc import Callable
from typing import Any

import pytest

from bastproxy.plugins.client.mapper.libs._walk import GotoTarget
from bastproxy.plugins.client.mapper.plugin import _mapper as mapper_module
from bastproxy.plugins.client.mapper.plugin._mapper import MapperPlugin
from bastproxy.plugins.core.commands import CommandResult
from bastproxy.plugins.core.web.libs._request import RequestTable

from .conftest import Harness

GAME = "plugins.test.game"
OTHER = "plugins.test.other"


class Holder:
    """A hold callback that records what it is asked."""

    def __init__(self, h: Harness, owner: str = GAME, answer: Any = True) -> None:
        self.h = h
        self.owner = owner
        self.answer = answer
        self.requests: list[dict[str, Any]] = []
        self.on_ask: Callable[[dict[str, Any]], object] | None = None
        h.plugin._api_travel_hold_register(owner, self)

    def __call__(self, request: dict[str, Any]) -> Any:
        self.requests.append(dict(request))
        if self.on_ask is not None:
            action, self.on_ask = self.on_ask, None
            action(request)
        return self.answer

    def asked(self) -> list[tuple[str, str]]:
        return [(r["kind"], r["target"]) for r in self.requests]

    def finish(self, go: bool = True, index: int = -1, owner: str | None = None) -> bool:
        hold_id = self.requests[index]["hold_id"]
        result: bool = self.h.plugin._api_travel_hold_finish(owner or self.owner, hold_id, go)
        return result


def _command(h: Harness, name: str, **args: Any) -> CommandResult:
    defaults: dict[str, dict[str, Any]] = {
        "goto": {"noportals": False},
        "walkto": {"noportals": False},
        "next": {"noportals": False, "index": None},
    }
    h.args = {**defaults.get(name, {}), **args}
    result = getattr(h.plugin, f"_command_{name}")()
    assert isinstance(result, CommandResult)
    return result


def _goto(h: Harness, uid: str, **args: Any) -> CommandResult:
    return _command(h, "goto", uid=uid, **args)


def _walkto(h: Harness, uid: str, **args: Any) -> CommandResult:
    return _command(h, "walkto", uid=uid, **args)


def _start(h: Harness, kind: str, uid: str) -> CommandResult:
    return _goto(h, uid) if kind == "goto" else _walkto(h, uid)


def _web(h: Harness, name: str, **data: Any) -> dict[str, Any]:
    table = RequestTable()

    def add(owner: str, request: str, handler: Any, *, view_only: bool = False) -> str:
        return table.add(owner, request, handler, view_only=view_only)

    h.plugin.api.table["plugins.core.web:web.request.add"] = add
    MapperPlugin._phook_add_web_requests(h.plugin)
    handler: Any = table.get(f"client.mapper.{name}").handler  # type: ignore[union-attr]
    result: dict[str, Any] = handler(data, {"view_only": False, "connection": "c1"})
    return result


def _at(h: Harness, uid: str) -> None:
    """Arrive in a room and forget what was sent and raised before."""
    h.plugin._api_room_current_set(uid)
    _forget(h)


def _forget(h: Harness) -> None:
    h.mud.clear()
    h.client.clear()
    h.events.clear()


def _told(h: Harness) -> str:
    return "\n".join(line for msg in h.client for line in ([msg] if isinstance(msg, str) else msg))


def _failures(h: Harness) -> list[tuple[str, str, bool]]:
    return [
        (args["target"], args["reason"], args["reported"])
        for name, args in h.events
        if name.endswith("_walk_failed")
    ]


def _listen(h: Harness, event: str, callback: Callable[[], object]) -> None:
    """Call ``callback`` once, inside the next raise of an event."""
    real = h.plugin.api.table["plugins.core.events:event.raise"]
    pending = [callback]

    def raise_event(name: str, event_args: dict[str, Any] | None = None) -> None:
        real(name, event_args)
        if name.endswith(f"_{event}") and pending:
            pending.pop()()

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


# no owner


def test_without_an_owner_nothing_changes(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    assert _goto(test_map, "C").message == ["finding a path to C"]
    assert test_map.mud == ["n", "n"]
    assert test_map.names() == ["goto_started"]
    assert _told(test_map) == "going to C: n, n"
    _forget(test_map)
    assert _walkto(test_map, "C").message == ["finding a path to C"]
    assert test_map.mud == ["n"]
    assert test_map.names() == ["walk_started", "walk_step"]
    assert _command(test_map, "stop").success is True
    _forget(test_map)
    assert _command(test_map, "resume").message == ["finding a path to C"]
    assert test_map.mud == ["n"]
    assert test_map.names() == ["walk_started", "walk_step"]
    assert p._hold is None
    assert p._hold_id == 0


# who is asked


def test_goto_command_and_walkto_and_next_are_asked(test_map: Harness) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    _goto(test_map, "C")
    _walkto(test_map, "D")
    test_map.plugin.last_find = ["B"]
    assert _command(test_map, "next").success is True
    assert holder.asked() == [("goto", "C"), ("walk", "D"), ("walk", "B")]
    assert [r["hold_id"] for r in holder.requests] == [1, 2, 3]
    assert set(holder.requests[0]) == {"hold_id", "kind", "target"}
    assert test_map.mud == []


@pytest.mark.parametrize("form", ["goto", "walk", "walking", "last"])
def test_resume_is_asked_once(test_map: Harness, form: str) -> None:
    _at(test_map, "A")
    if form == "goto":
        _goto(test_map, "C")
        _command(test_map, "stop")
    elif form == "walk":
        _walkto(test_map, "C")
        _command(test_map, "stop")
    elif form == "walking":
        _walkto(test_map, "C")
    else:
        _goto(test_map, "C")
        _at(test_map, "C")
        _at(test_map, "A")
    _forget(test_map)
    holder = Holder(test_map)
    assert _command(test_map, "resume").success is True
    kind = "walk" if form in ("walk", "walking") else "goto"
    assert holder.asked() == [(kind, "C")]
    assert test_map.mud == []
    assert holder.finish() is True
    assert test_map.mud


@pytest.mark.parametrize(("name", "kind"), [("goto", "goto"), ("walkto", "walk")])
def test_web_requests_are_asked(test_map: Harness, name: str, kind: str) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    assert _web(test_map, name, uid="C")["ok"] is True
    assert holder.asked() == [(kind, "C")]
    assert test_map.mud == []


def test_apis_are_asked(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    holder = Holder(test_map)
    assert p._api_goto_start("C") is True
    assert p._api_walk_start("D") is True
    assert holder.finish() is True
    assert p._api_walk_clear() is True
    assert p._api_walk_restart() is True
    assert holder.asked() == [("goto", "C"), ("walk", "D"), ("walk", "D")]


def test_a_reroute_and_a_detour_are_not_asked(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    holder = Holder(test_map)
    _walkto(test_map, "D")
    holder.finish()
    p._api_room_current_set("F")  # unexpected room: reroute
    assert p.walk.reroutes == 1
    _at(test_map, "A")
    assert p._api_walk_refusal_set("blocked") is True  # detour
    assert len(holder.requests) == 1


# held and released


def test_a_held_goto_sends_nothing_and_starts_from_the_new_room(test_map: Harness) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    result = _goto(test_map, "C")
    assert result.success is True
    assert result.message == ["finding a path to C"]
    assert test_map.mud == []
    assert test_map.events == []
    assert test_map.client == []
    assert test_map.plugin.last_destination == GotoTarget("C")
    assert test_map.plugin._api_walk_get()["state"] == "idle"
    _at(test_map, "B")
    assert holder.finish() is True
    assert test_map.mud == ["n"]
    assert test_map.names() == ["goto_started"]
    assert test_map.event("goto_started")["start"] == "B"


def test_a_held_walk_is_searching_and_starts_from_the_new_room(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    holder = Holder(test_map)
    assert _walkto(test_map, "C").message == ["finding a path to C"]
    assert (p.walk.state, p.walk.target) == ("searching", "C")
    _at(test_map, "B")
    assert test_map.mud == []
    assert holder.finish() is True
    assert test_map.mud == ["n"]
    assert test_map.names() == ["walk_started", "walk_step"]
    assert _told(test_map) == "walking to C"


@pytest.mark.parametrize("kind", ["goto", "walk"])
def test_no_portals_survives_the_hold(test_map: Harness, kind: str) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    if kind == "goto":
        _goto(test_map, "F", noportals=True)
    else:
        _walkto(test_map, "F", noportals=True)
    holder.finish()
    assert test_map.mud == []
    assert "no path" in _told(test_map)


def test_api_options_survive_the_hold(test_map: Harness) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    test_map.plugin._api_goto_start("F", portals=False)
    holder.finish()
    assert test_map.mud == []
    assert _told(test_map) == "no path to F"


@pytest.mark.parametrize("answer", [False, None, 1, "raise"])
def test_other_answers_search_at_once(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    logged: list[str] = []
    monkeypatch.setattr(mapper_module, "log_to", lambda *args, **_k: logged.append(args[2]))
    _at(test_map, "A")
    holder = Holder(test_map, answer=answer)
    if answer == "raise":

        def boom(_request: dict[str, Any]) -> None:
            raise RuntimeError("boom")

        holder.on_ask = boom
    _goto(test_map, "C")
    assert test_map.mud == ["n", "n"]
    assert test_map.plugin._hold is None
    assert holder.finish() is False
    assert bool(logged) is (answer is not False)


def test_the_walk_is_unchanged_while_the_callback_runs(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _walkto(test_map, "D")
    before = p._api_walk_get()
    seen: list[dict[str, Any]] = []
    holder = Holder(test_map)
    holder.on_ask = lambda _r: seen.append(p._api_walk_get())
    _walkto(test_map, "C")
    assert seen == [before]
    assert p.walk.target == "C"


def test_the_walk_is_unchanged_during_the_callback_of_a_resume(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _walkto(test_map, "C")
    seen: list[str] = []
    holder = Holder(test_map)
    holder.on_ask = lambda _r: seen.append(p.walk.state)
    _command(test_map, "resume")
    assert seen == ["walking"]
    assert p.walk.state == "searching"


def test_clear_in_the_callback_of_a_goto_ends_the_old_walk(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _walkto(test_map, "D")
    holder = Holder(test_map)
    holder.on_ask = lambda _r: p._api_walk_clear("a new goto")
    _forget(test_map)
    _goto(test_map, "C")
    assert p.walk.state == "stopped"
    assert test_map.names() == ["walk_failed", "travel_stopped"]
    assert holder.finish() is True
    assert test_map.mud == ["n", "n"]


def test_without_clear_the_old_walk_goes_on_during_a_held_goto(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _walkto(test_map, "D")
    Holder(test_map)
    _goto(test_map, "C")
    _forget(test_map)
    p._api_room_current_set("B")
    assert test_map.mud == ["n"]


# newest wins


@pytest.mark.parametrize("first", ["goto", "walk"])
@pytest.mark.parametrize("second", ["goto", "walk"])
def test_the_newest_request_wins(test_map: Harness, first: str, second: str) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    holder = Holder(test_map)
    _start(test_map, first, "D")
    _start(test_map, second, "B")
    assert holder.finish(index=0) is False
    assert test_map.mud == []
    replaced = [("D", "replaced", False)] if (first, second) == ("walk", "goto") else []
    assert _failures(test_map) == replaced
    assert holder.finish(index=1) is True
    assert test_map.mud == ["n"]
    if (first, second) == ("walk", "goto"):
        assert p.walk.state == "stopped"


async def test_a_new_walk_cancels_a_goto_still_searching(
    test_map: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _at(test_map, "A")
    gate = _gate(monkeypatch)
    Holder(test_map, answer=False)
    _goto(test_map, "D")
    _walkto(test_map, "B")
    gate.set()
    await asyncio.wait_for(_finish_tasks(test_map), 5)
    assert test_map.mud == ["n"]
    assert "goto_started" not in test_map.names()


def test_a_goto_started_from_the_replaced_handler_wins(test_map: Harness) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    _walkto(test_map, "D")
    _listen(test_map, "walk_failed", lambda: _goto(test_map, "B"))
    _goto(test_map, "C")
    assert holder.asked() == [("walk", "D"), ("goto", "B")]
    assert test_map.plugin.last_destination == GotoTarget("B")
    assert holder.finish() is True
    assert test_map.mud == ["n"]


def test_stop_in_the_replaced_handler_drops_the_goto(test_map: Harness) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    _walkto(test_map, "D")
    _listen(test_map, "walk_failed", lambda: _command(test_map, "stop"))
    _goto(test_map, "C")
    assert holder.asked() == [("walk", "D")]
    assert test_map.plugin._hold is None
    assert test_map.plugin.stopped_goto == GotoTarget("C")
    assert test_map.mud == []


@pytest.mark.parametrize("kind", ["goto", "walk"])
def test_a_request_made_inside_the_callback_wins(test_map: Harness, kind: str) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    holder.on_ask = lambda _r: _start(test_map, kind, "B")
    _start(test_map, kind, "D")
    assert holder.asked() == [(kind, "D"), (kind, "B")]
    assert holder.finish(index=0) is False
    assert holder.finish(index=1) is True
    assert test_map.mud == ["n"]
    assert test_map.plugin.last_destination == GotoTarget("B")


# stop, clear, disconnect, unregister


@pytest.mark.parametrize("web", [False, True])
@pytest.mark.parametrize("kind", ["goto", "walk"])
def test_stop_ends_a_held_request(test_map: Harness, kind: str, web: bool) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    holder = Holder(test_map)
    _start(test_map, kind, "C")
    line = f"{kind} search stopped" if kind == "goto" else "walk stopped"
    if web:
        assert _web(test_map, "stop")["data"] == {"stopped": [line]}
    else:
        assert _command(test_map, "stop").message == [line]
    stopped = test_map.event("travel_stopped")
    assert stopped[f"{kind}_search"] == "C"
    assert holder.finish() is False
    assert test_map.mud == []
    assert p._hold is None
    holder.answer = False
    assert _command(test_map, "resume").success is True
    assert test_map.mud


@pytest.mark.parametrize("kind", ["goto", "walk"])
def test_stop_inside_the_callback(test_map: Harness, kind: str) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    holder.on_ask = lambda _r: _command(test_map, "stop")
    _start(test_map, kind, "C")
    assert holder.finish() is False
    assert test_map.mud == []
    assert test_map.plugin.walk.state == "idle"


def test_clear_ends_a_held_walk(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    holder = Holder(test_map)
    _walkto(test_map, "C")
    assert p._api_walk_clear("enough") is True
    assert _failures(test_map) == [("C", "enough", False)]
    assert test_map.event("travel_stopped")["walk_search"] == "C"
    assert holder.finish() is False


def test_clear_leaves_a_held_goto(test_map: Harness) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    _goto(test_map, "C")
    assert test_map.plugin._api_walk_clear() is False
    assert holder.finish() is True


@pytest.mark.parametrize("kind", ["goto", "walk"])
@pytest.mark.parametrize("how", ["disconnect", "unregister", "unload"])
def test_a_dropped_request_sends_nothing(test_map: Harness, kind: str, how: str) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    holder = Holder(test_map)
    _start(test_map, kind, "C")
    if how == "disconnect":
        p._eventcb_disconnect()
    elif how == "unregister":
        p._api_travel_hold_unregister(GAME)
    else:
        _unload(test_map, GAME)
    assert holder.finish() is False
    assert test_map.mud == []
    assert p._hold is None
    assert p.walk.state != "searching"
    assert p._goto_pending is None
    if how == "disconnect":
        assert "hold ended" not in _told(test_map)
        return
    if kind == "goto":
        assert _told(test_map) == "not going to C: hold ended"
    else:
        assert _told(test_map) == "could not walk to C: hold ended"
        assert _failures(test_map) == [("C", "hold ended", True)]


def test_an_api_walk_is_not_told_when_its_hold_ends(test_map: Harness) -> None:
    _at(test_map, "A")
    Holder(test_map)
    test_map.plugin._api_walk_start("C")
    test_map.plugin._api_travel_hold_unregister(GAME)
    assert _failures(test_map) == [("C", "hold ended", False)]
    assert test_map.client == []


def test_unloading_another_plugin_keeps_the_hold(test_map: Harness) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    _goto(test_map, "C")
    _unload(test_map, OTHER)
    assert holder.finish() is True


def test_unregister_inside_the_callback(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _walkto(test_map, "D")
    holder = Holder(test_map)
    holder.on_ask = lambda _r: p._api_travel_hold_unregister(GAME)
    _walkto(test_map, "C")
    assert holder.finish() is False
    # the walk before the dropped request goes on
    assert (p.walk.state, p.walk.target) == ("walking", "D")


def test_a_walk_started_when_a_hold_ends_is_kept(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    Holder(test_map)
    _walkto(test_map, "C")
    _forget(test_map)
    _listen(test_map, "walk_failed", lambda: _walkto(test_map, "B"))
    p._api_travel_hold_unregister(GAME)
    assert (p.walk.state, p.walk.target) == ("walking", "B")
    assert test_map.mud == ["n"]


@pytest.mark.parametrize("kind", ["goto", "walk"])
def test_finish_without_go_drops_the_request(test_map: Harness, kind: str) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    holder = Holder(test_map)
    _start(test_map, kind, "C")
    assert holder.finish(go=False) is True
    assert holder.finish() is False
    assert test_map.mud == []
    assert test_map.client == []
    assert p._goto_pending is None
    assert p.walk.state != "searching"
    assert _failures(test_map) == ([("C", "dropped", False)] if kind == "walk" else [])


def test_drop_inside_the_callback_after_a_held_walk(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    holder = Holder(test_map)
    _walkto(test_map, "D")
    holder.on_ask = lambda _r: holder.finish(go=False)
    _walkto(test_map, "C")
    assert p.walk.state == "stopped"
    assert _failures(test_map) == [("C", "dropped", False)]
    assert p._hold is None


def test_finish_refuses_a_second_call_a_wrong_owner_and_a_wrong_id(test_map: Harness) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    _goto(test_map, "C")
    assert holder.finish(owner=OTHER) is False
    assert test_map.plugin._api_travel_hold_finish(GAME, 99) is False
    assert holder.finish() is True
    assert holder.finish() is False
    assert test_map.mud == ["n", "n"]


@pytest.mark.parametrize("answer", [True, False])
@pytest.mark.parametrize("kind", ["goto", "walk"])
def test_finish_inside_the_callback_searches_once(
    test_map: Harness, kind: str, answer: bool
) -> None:
    _at(test_map, "A")
    holder = Holder(test_map, answer=answer)
    holder.on_ask = lambda _r: holder.finish()
    _start(test_map, kind, "C")
    assert test_map.mud == (["n", "n"] if kind == "goto" else ["n"])
    assert test_map.names().count(f"{kind}_started") == 1
    assert test_map.plugin._hold is None


def test_the_newest_owner_is_asked(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    first = Holder(test_map)
    second = Holder(test_map, OTHER)
    _goto(test_map, "C")
    assert (len(first.requests), len(second.requests)) == (0, 1)
    p._api_travel_hold_unregister(OTHER)
    _goto(test_map, "B")
    assert (len(first.requests), len(second.requests)) == (1, 1)


def test_an_earlier_owner_keeps_its_hold(test_map: Harness) -> None:
    _at(test_map, "A")
    first = Holder(test_map)
    _goto(test_map, "C")
    Holder(test_map, OTHER)
    assert first.finish() is True


# unknown room and the current room


@pytest.mark.parametrize("kind", ["goto", "walk"])
def test_an_unknown_room_at_the_request_is_not_asked(test_map: Harness, kind: str) -> None:
    holder = Holder(test_map)
    assert _start(test_map, kind, "C").success is False
    assert holder.requests == []


def test_goto_released_in_an_unknown_room(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    holder = Holder(test_map)
    _goto(test_map, "C")
    p._api_room_current_clear()
    assert holder.finish() is True
    assert test_map.mud == []
    assert p._goto_pending is None
    assert _told(test_map) == "not going to C: the current room is not known"


@pytest.mark.parametrize("reported", [True, False])
def test_walk_released_in_an_unknown_room(test_map: Harness, reported: bool) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    holder = Holder(test_map)
    if reported:
        _walkto(test_map, "C")
    else:
        p._api_walk_start("C")
    p._api_room_current_clear()
    assert holder.finish() is True
    assert (p.walk.state, p.walk.target) == ("stopped", "C")
    assert _failures(test_map) == [("C", "current room unknown", reported)]
    expected = "could not walk to C: current room unknown" if reported else ""
    assert _told(test_map) == expected


def test_goto_released_in_the_target_room(test_map: Harness) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    _goto(test_map, "C")
    _at(test_map, "C")
    holder.finish()
    assert test_map.mud == []
    assert _told(test_map) == "going to C: already there"
    assert test_map.plugin.runs.id is None


def test_walk_released_in_the_target_room(test_map: Harness) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    _walkto(test_map, "C")
    _at(test_map, "C")
    holder.finish()
    assert test_map.mud == []
    assert test_map.names() == ["walk_started", "walk_done"]
    assert test_map.event("walk_started")["steps"] == []
    assert test_map.plugin.runs.id is None


def test_arrival_at_the_target_of_a_held_resume(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    _goto(test_map, "C")
    holder = Holder(test_map)
    _command(test_map, "resume")
    assert p.goto_target == GotoTarget("C")
    _at(test_map, "C")
    assert p.goto_target is None
    assert p.stopped_goto is None
    assert holder.finish() is True
    assert test_map.mud == []
    assert _told(test_map) == "going to C: already there"


# runs


@pytest.mark.parametrize("kind", ["goto", "walk"])
def test_a_held_run_counts_when_its_path_is_sent(test_map: Harness, kind: str) -> None:
    _at(test_map, "A")
    holder = Holder(test_map)
    _start(test_map, kind, "C")
    assert test_map.plugin.runs.id is None
    holder.finish()
    assert test_map.plugin.runs.id is not None


def test_ending_the_old_goto_then_releasing_is_one_new_run(test_map: Harness) -> None:
    p = test_map.plugin
    _at(test_map, "A")
    p._api_goto_end_register(GAME)
    _goto(test_map, "C")
    walk_id = test_map.event("goto_started")["walk_id"]
    first = p.runs.id
    holder = Holder(test_map)
    _goto(test_map, "D")
    assert p.runs.id == first
    assert p._api_goto_end_set(GAME, walk_id) is True
    holder.finish()
    second = p.runs.id
    assert second != first
    assert p._api_character_running_set(GAME, True) is False
    assert p.runs.id == second
